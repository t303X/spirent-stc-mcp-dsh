"""Tests for course-template .docx test case generation and multi-case report export."""
from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import Mock

import pytest
from docx import Document
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image
from pydantic import ValidationError

from spirent_mcp import report_docx, runs, server
from spirent_mcp.bridge.tcl_bridge import TclBridge
from spirent_mcp.traffic_models import Protocol, Traffic
from spirent_mcp.verdict import build_wiring_summary


def test_render_topology_png_handles_roles_and_paths():
    lab = {
        "chassis": "10.0.0.10",
        "ports": ["1/1", "1/2", "1/3", "1/4"],
        "mode": "live",
        "port_speed_bps": {"1/1": 1_000_000_000, "1/2": 1_000_000_000},
        "media": {"1/1": "COPPER"},
    }
    wiring = build_wiring_summary(lab, "protocol", {
        "ports": ["1/1", "1/2", "1/3", "1/4"],
        "sessions": [{"protocol": "ospf", "port": "1/1"}],
        "streams": [{"tx_port": "1/2", "rx_ports": ["1/3"]}],
        "expect": {"1/3": "receive", "1/4": "silent"},
    })
    png = report_docx.render_topology_png(
        wiring, ["1/2 -> 1/3"], subtitle="被测设备 DUT（OSPF + 隔离验证）",
    )
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(png)) as img:
        assert img.width >= 920
        assert img.height == 520


def test_write_cases_docx_single_and_multi_case(tmp_path):
    offline_res = {
        "run_id": "20261201T131457Z-86cca119d3ff",
        "mode": "offline",
        "method": "rfc2544",
        "lab": "offline-demo",
        "state": "exported",
        "verdict": "NOT_EVALUATED",
        "xml": r"D:\demo\config.xml",
        "params": {
            "test_type": "throughput",
            "ports": ["1/1", "1/2"],
            "direction": "bidirectional",
            "learning": "l3",
            "frame_sizes": [64, 512, 1518],
            "duration_sec": 60,
            "trials": 1,
            "search": {"mode": "binary", "min_pct": 1, "start_pct": 10, "max_pct": 100,
                       "resolution_pct": 1, "step_pct": 10},
            "threshold": {"metric": "throughput_pct", "comparison": "at_least", "value": 95},
            "stream": {
                "src_mac": "00:10:94:00:00:01", "dst_mac": "00:10:94:00:00:02",
                "src_ip": "192.168.11.5", "dst_ip": "192.168.22.5",
            },
        },
        "sanity": {
            "traffic_sent": False,
            "xml_fields_verified": True,
            "traffic_paths": ["1/1 -> 1/2", "1/2 -> 1/1"],
            "verified_scope": ["ports", "topology", "stream_headers", "sequencer"],
            "thresholds_in_xml": False,
        },
    }
    live_proto_params = Protocol.model_validate({
        "ports": ["1/1", "1/2"],
        "sessions": [
            {
                "protocol": "ospf", "port": "1/1",
                "intf_ip_addr": "10.0.1.2", "gateway_ip_addr": "10.0.1.1",
                "intf_prefix_length": 24, "router_id": "10.0.1.2",
                "area_id": "0.0.0.0", "network_type": "broadcast",
            },
            {
                "protocol": "ospf", "port": "1/2",
                "intf_ip_addr": "10.0.2.2", "gateway_ip_addr": "10.0.2.1",
                "intf_prefix_length": 24, "router_id": "10.0.2.2",
                "area_id": "0.0.0.0", "network_type": "ptop",
            },
        ],
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 100,
            "mac_src": "00:10:94:00:01:02", "mac_dst": "00:10:94:00:02:02",
            "l3_protocol": "ipv4", "ip_src_addr": "10.0.1.2", "ip_dst_addr": "10.0.2.2",
        }],
        "expect": {"1/2": "receive"},
        "duration_sec": 10,
    }).model_dump(mode="json", exclude_none=True)
    live_res = {
        "run_id": "20261201T140000Z-abcdef123456",
        "mode": "live",
        "method": "protocol",
        "lab": "live-demo",
        "state": "completed",
        "verdict": "PASS",
        "xml": r"D:\live\config.xml",
        "params": live_proto_params,
        "rows": [
            {"row_type": "protocol", "protocol": "ospf", "port": "1/1", "adjacency_status": "FULL"},
            {"row_type": "protocol", "protocol": "ospf", "port": "1/2", "adjacency_status": "FULL"},
            {"row_type": "port", "port": "1/2", "rx_sig_frames": 1000},
        ],
        "verdict_details": {"require_protocol_up": True, "failures": []},
        "sanity": {
            "traffic_sent": True,
            "xml_fields_verified": True,
            "traffic_paths": ["1/1 -> 1/2"],
            "verified_scope": ["ports", "l2_ethernet", "ipv4", "ospf"],
            "stopped_observed": True,
            "ports_released": True,
        },
    }

    rec1 = report_docx.build_case_record(
        offline_res,
        {"chassis": "192.0.2.10", "ports": ["1/1", "1/2"], "mode": "offline"},
        override={"case_id": "EXP3-TC-01", "case_name": "自定义吞吐量名称"},
    )
    rec2 = report_docx.build_case_record(
        live_res,
        {"chassis": "10.0.0.10", "ports": ["1/1", "1/2"], "mode": "live",
         "port_speed_bps": {"1/1": 1_000_000_000, "1/2": 1_000_000_000}},
    )
    out = report_docx.write_cases_docx(
        tmp_path / "merged.docx", [rec1, rec2], title="24网工实验合集",
    )
    assert out.is_file() and out.stat().st_size > 15_000

    doc = Document(str(out))
    assert any("24网工实验合集" in p.text for p in doc.paragraphs)
    assert len(doc.tables) == 2
    t1, t2 = doc.tables
    assert len(t1.rows) == 10 and len(t2.rows) == 10
    assert t1.rows[0].cells[0].text == "用例ID："
    assert t1.rows[0].cells[1].text == "EXP3-TC-01"
    assert t1.rows[1].cells[1].text == "自定义吞吐量名称"
    assert "95" in t1.rows[8].cells[1].text
    assert "traffic_sent=false" in t1.rows[9].cells[1].text
    assert "PASS" in t2.rows[9].cells[1].text
    assert "ports_released=true" in t2.rows[9].cells[1].text
    assert "xml_fields_verified=true" in t1.rows[9].cells[1].text
    # Topology diagram PNG embedded in row 4
    assert len(doc.inline_shapes) == 2

    # Combined multi-role TX+RX and PROTO+TX badges/arrows must render cleanly
    txrx_png = report_docx.render_topology_png({
        "ports": [
            {"port": "1/1", "roles": ["TX (发流口)", "RX (收流口)"]},
            {"port": "1/2", "roles": ["Protocol:OSPF", "TX (发流口)"]},
            {"port": "1/3", "roles": ["Silent (静默隔离观察口)"]},
        ],
    })
    assert txrx_png.startswith(b"\x89PNG")
    assert report_docx._role_palette(["TX (发流口)", "RX (收流口)"])[0] == "TX/RX"
    assert report_docx._role_palette(["Protocol:BGP", "TX (发流口)"])[0] == "PROTO+TX"
    assert report_docx._role_palette(
        ["Protocol:OSPF", "TX (发流口)", "RX (收流口)"],
    )[0] == "PROTO+TX/RX"

    four_port_bcast = report_docx.build_case_record({
        "run_id": "20261202T120000Z-111122223333",
        "mode": "offline",
        "method": "native",
        "state": "exported",
        "verdict": "NOT_EVALUATED",
        "xml": r"D:\bcast4\config.xml",
        "params": {
            "kind": "broadcast_forwarding",
            "ports": ["1/1", "1/2", "1/3", "1/4"],
            "frame_sizes": [64, 512],
            "duration_sec": 30,
            "min_pct": 10.0,
            "initial_pct": 50.0,
            "max_pct": 100.0,
        },
        "sanity": {"traffic_sent": False, "xml_fields_verified": True},
    })
    assert "展开 17 步" in four_port_bcast["steps"]

    vlan_traffic_rec = report_docx.build_case_record({
        "run_id": "20261202T120001Z-111122223333",
        "mode": "offline",
        "method": "traffic",
        "state": "exported",
        "verdict": "NOT_EVALUATED",
        "xml": r"D:\vlan_t\config.xml",
        "params": {
            "ports": ["1/1", "1/2"],
            "streams": [{
                "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 10,
                "mac_src": "00:10:94:00:01:01", "mac_dst": "00:10:94:00:01:02", "vlan_id": 120,
            }],
        },
        "sanity": {"traffic_sent": False, "xml_fields_verified": True},
    })
    assert "Trunk/Tagged 放行 VLAN 120" in vlan_traffic_rec["preconditions"]

    with pytest.raises(ValueError, match="must not be empty"):
        report_docx.write_cases_docx(tmp_path / "empty.docx", [])


def test_runs_auto_creates_docx_and_bundle_validation(monkeypatch, tmp_path, vlan_broadcast):
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    with runs._lock:
        runs._jobs.clear()
        runs._inflight.clear()

    bridge = Mock(spec=TclBridge)
    runtime = Mock(lib_paths=(), environment=lambda _: {})
    monkeypatch.setattr(runs, "discover_runtime", lambda: runtime)
    monkeypatch.setattr(runs, "TclBridge", Mock(return_value=bridge))

    def save_vendor_export(*_args, **_kwargs):
        manifest = max(runs.RUNS.glob("*/params.json"), key=lambda p: p.stat().st_mtime_ns)
        manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
        return "SaveAsXml COMPLETED"

    bridge.eval.side_effect = save_vendor_export
    monkeypatch.setattr(runs, "_verify_export", Mock(return_value={
        "traffic_sent": False, "xml_fields_verified": True,
        "traffic_paths": ["1/1 -> 1/2"], "verified_scope": ["ports", "l2_ethernet"],
    }))

    params = Traffic.model_validate(vlan_broadcast).model_dump(mode="json", exclude_none=True)
    res = runs.run("traffic", "offline-demo", params, "offline")
    assert res["state"] == "exported"
    docx_file = Path(res["docx"])
    assert docx_file.is_file() and docx_file.name == "testcase.docx"
    assert runs.status(res["run_id"])["docx"] == str(docx_file)

    # Error runs must not publish testcase.docx
    bridge.eval.side_effect = RuntimeError("tcl failure")
    err_res = runs.run("traffic", "offline-demo", params, "offline")
    assert err_res["state"] == "error"
    assert "docx" not in err_res

    with pytest.raises(ValueError, match="cannot be added"):
        runs.export_docx_bundle([{"run_id": err_res["run_id"]}])

    bundle = runs.export_docx_bundle(
        [{"run_id": res["run_id"], "case_id": "EXP1-01", "objective": "验证 VLAN 120 广播流"}],
        title="实验1报告",
        filename="2412345678901张三.docx",
    )
    assert bundle["state"] == "exported"
    assert bundle["case_count"] == 1
    out_bundle = Path(bundle["docx"])
    assert out_bundle.is_file()
    assert out_bundle.parent == tmp_path / "reports"
    doc = Document(str(out_bundle))
    assert doc.tables[0].rows[0].cells[1].text == "EXP1-01"
    assert "验证 VLAN 120 广播流" in doc.tables[0].rows[2].cells[1].text

    # Second verified run + multi-case bundle with auto filename=None + error guards
    bridge.eval.side_effect = save_vendor_export
    p2 = {**params, "ports": ["1/1", "1/2"], "streams": [{
        "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 256, "rate_pps": 50,
        "mac_src": "00:10:94:00:01:01", "mac_dst": "00:10:94:00:01:02",
    }], "expect": {"1/2": "receive"}}
    res2 = runs.run("traffic", "offline-demo", p2, "offline")
    auto_bundle = runs.export_docx_bundle(
        [{"run_id": res["run_id"]}, {"run_id": res2["run_id"], "complexity": "高"}],
    )
    assert auto_bundle["case_count"] == 2
    auto_path = Path(auto_bundle["docx"])
    assert auto_path.is_file() and auto_path.name.startswith("report-")
    assert len(Document(str(auto_path)).tables) == 2

    with pytest.raises(ValueError, match="At least one"):
        runs.export_docx_bundle([])
    with pytest.raises(ValueError):
        runs.export_docx_bundle([{"run_id": "20261201T000000Z-ffffffffffff"}])
    with pytest.raises(ValidationError):
        server.ExportDocx(
            action="export_docx",
            cases=[{"run_id": "20261201T131457Z-86cca119d3ff", "complexity": "超高"}],
        )
    with pytest.raises(ValidationError):
        server.ExportDocx(
            action="export_docx",
            cases=[{"run_id": f"20261201T131457Z-86cca119d3{i:02x}"} for i in range(21)],
        )


@pytest.mark.anyio
async def test_mcp_export_docx_action_and_filename_guard(monkeypatch, tmp_path):
    with pytest.raises(ValidationError):
        server.ExportDocx(
            action="export_docx",
            cases=[{"run_id": "20261201T131457Z-86cca119d3ff"}],
            filename="../escape.docx",
        )
    for bad_name in ("CON.docx", "nul.docx", "bad\x07.docx"):
        with pytest.raises(ValidationError):
            server.ExportDocx(
                action="export_docx",
                cases=[{"run_id": "20261201T131457Z-86cca119d3ff"}],
                filename=bad_name,
            )
    with pytest.raises(ValueError, match="reserved Windows"):
        runs.export_docx_bundle(
            [{"run_id": "20261201T131457Z-86cca119d3ff"}], filename="CON.docx",
        )

    fake_bundle = {
        "action": "export_docx",
        "state": "exported",
        "docx": str(tmp_path / "reports" / "custom.docx"),
        "case_count": 1,
        "run_ids": ["20261201T131457Z-86cca119d3ff"],
    }
    mock_export = Mock(return_value=fake_bundle)
    monkeypatch.setattr(runs, "export_docx_bundle", mock_export)

    async with create_connected_server_and_client_session(server.mcp) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert len(tools) == 10
        resp = await client.call_tool("stc_api", {
            "request": {
                "action": "export_docx",
                "cases": [{"run_id": "20261201T131457Z-86cca119d3ff", "case_id": "TC-01"}],
                "title": "实验1报告",
                "filename": "custom.docx",
            },
        })
        assert not resp.isError
        assert resp.structuredContent == fake_bundle
        mock_export.assert_called_once()
        # Verify exact call args
        assert mock_export.call_args.args == (
            [{"run_id": "20261201T131457Z-86cca119d3ff", "case_id": "TC-01"}],
            "实验1报告",
            "custom.docx",
        )


def test_docx_handles_ipv6_ether_type_directed_bcast_b2b_and_protocol_details(tmp_path):
    ipv6_and_raw = Traffic.model_validate({
        "ports": ["1/1", "1/2", "1/3"],
        "streams": [
            {
                "tx_port": "1/1", "rx_ports": ["1/2", "1/3"], "frame_size": 256, "rate_pps": 1000,
                "mac_src": "00:10:94:00:01:01", "mac_dst": "33:33:00:00:00:01",
                "l3_protocol": "ipv6", "ipv6_src_addr": "2001:db8:1::2", "ipv6_dst_addr": "ff02::1",
            },
            {
                "tx_port": "1/3", "rx_ports": ["1/1", "1/2"], "frame_size": 64, "rate_percent": 50,
                "mac_src": "00:10:94:00:13:02", "mac_dst": "FF:FF:FF:FF:FF:FF",
                "ether_type": "0806",
            },
            {
                "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 256, "rate_pps": 100,
                "mac_src": "00:10:94:00:01:01", "mac_dst": "FF:FF:FF:FF:FF:FF",
                "l3_protocol": "ipv4", "ip_src_addr": "192.168.10.2",
                "ip_dst_addr": "192.168.10.255", "ip_dst_prefix_length": 24,
            },
        ],
        "expect": {"1/1": "receive", "1/2": "receive", "1/3": "receive"},
    }).model_dump(mode="json", exclude_none=True)
    rec_mix = report_docx.build_case_record({
        "run_id": "20261202T052854Z-6e21344152b4", "mode": "offline", "method": "traffic",
        "state": "exported", "verdict": "NOT_EVALUATED", "xml": r"D:\mix\config.xml",
        "params": ipv6_and_raw,
        "sanity": {"traffic_sent": False, "xml_fields_verified": True,
                   "traffic_paths": ["1/1 -> 1/2", "1/1 -> 1/3"]},
    })
    assert "IPv6 2001:db8:1::2 -> ff02::1" in rec_mix["steps"]
    assert "EtherType 0x0806" in rec_mix["steps"]
    assert "192.168.10.255/24" in rec_mix["steps"]

    rec_b2b = report_docx.build_case_record({
        "run_id": "20261201T140412Z-f792abb08eb6", "mode": "offline", "method": "rfc2544",
        "state": "exported", "verdict": "NOT_EVALUATED", "xml": r"D:\b2b\config.xml",
        "params": {
            "test_type": "back_to_back", "ports": ["1/1", "1/2"],
            "frame_sizes": [64, 128], "rate_pct": 100.0, "duration_sec": 10, "trials": 1,
        },
        "sanity": {
            "traffic_sent": False, "xml_fields_verified": True, "traffic_paths": ["1/1 -> 1/2"],
        },
    })
    assert "突发负载 100.0%" in rec_b2b["steps"]

    rec_bgp = report_docx.build_case_record({
        "run_id": "20261202T054059Z-b82a017a5d1d", "mode": "offline", "method": "protocol",
        "state": "exported", "verdict": "NOT_EVALUATED", "xml": r"D:\bgp\config.xml",
        "params": {
            "protocol": "bgp", "ports": ["1/1"], "port": "1/1",
            "local_as": 65001, "remote_as": 65002,
            "local_ip_addr": "10.1.1.2", "remote_ip_addr": "10.1.1.1",
            "next_hop_ip": "10.1.1.2", "netmask": 30, "local_router_id": "10.1.1.2",
        },
        "sanity": {
            "traffic_sent": False, "xml_fields_verified": True, "verified_scope": ["ports", "bgp"],
        },
    })
    assert "BGP 达 ESTABLISHED" in rec_bgp["expected"]
    assert "OSPFv2" not in rec_bgp["expected"]
    assert "DHCPv4" not in rec_bgp["preconditions"]

    rec_obj = report_docx.build_case_record({
        "run_id": "20261202T055048Z-ca0c7629396e", "mode": "offline", "method": "native",
        "state": "exported", "verdict": "NOT_EVALUATED", "xml": r"D:\obj\config.xml",
        "params": {
            "kind": "objects", "ports": ["1/1"],
            "steps": [{"object_type": "EmulatedDevice"}, {"object_type": "EthIIIf"},
                      {"object_type": "VlanIf"}, {"object_type": "Ipv4If"}],
        },
        "sanity": {"traffic_sent": False, "xml_fields_verified": True},
    })
    assert "EmulatedDevice -> EthIIIf -> VlanIf -> Ipv4If" in rec_obj["steps"]

    out = report_docx.write_cases_docx(
        tmp_path / "edge_cases.docx", [rec_mix, rec_b2b, rec_bgp, rec_obj],
    )
    assert out.is_file()
    doc = Document(str(out))
    assert len(doc.tables) == 4

