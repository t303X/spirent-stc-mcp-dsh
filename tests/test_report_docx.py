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

from spirent_mcp import methodology_models, report_docx, runs, server
from spirent_mcp.bridge.tcl_bridge import TclBridge
from spirent_mcp.traffic_models import Protocol, Traffic
from spirent_mcp.verdict import build_wiring_summary


def test_portless_template_reports_dependencies_instead_of_dut_wiring(tmp_path):
    record = report_docx.build_case_record({
        "method": "methodology", "mode": "offline", "state": "exported",
        "params": {"methodology": "NFVI_ANALYTICS", "settings": {}, "ports": [],
                   "port_groups": {}},
    })
    doc = Document(report_docx.write_cases_docx(tmp_path / "nfvi.docx", [record]))
    text = " ".join(c.text for row in doc.tables[0].rows for c in row.cells)
    assert "无测试端口" in text and "指标服务" in text
    assert "1/1 初始化" in text and "按第 5 行测试拓扑接线" not in text
    assert "未采集数据" in text and not doc.inline_shapes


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
    # Topology diagram PNGs (2) + live result chart PNG for rec2 (1)
    assert len(doc.inline_shapes) == 3
    # Nested result table inside row 9 must not inflate top-level doc.tables
    assert len(t2.rows[9].cells[1].tables) == 1
    assert t2.rows[9].cells[1].tables[0].rows[0].cells[0].text == "端口"

    # include_charts=False disables nested result tables and result chart screenshots
    out_no_charts = report_docx.write_cases_docx(
        tmp_path / "no_charts.docx", [rec1, rec2], include_charts=False,
    )
    doc_no_charts = Document(str(out_no_charts))
    assert len(doc_no_charts.inline_shapes) == 2
    assert len(doc_no_charts.tables[1].rows[9].cells[1].tables) == 0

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


def test_methodology_docx_distinguishes_rate_count_and_route_search(tmp_path):
    def case(key, **settings):
        return report_docx.build_case_record({
            "method": "methodology", "mode": "offline", "state": "exported",
            "params": {"kind": "methodology", "methodology": key,
                       "ports": ["1/3", "1/1"], "settings": settings},
            "sanity": {"traffic_sent": False, "xml_fields_verified": True},
        })

    rate = case("DHCPRATE", DhcpSessionCount=10000, MinRequestRate=100, MaxRequestRate=1000,
                BenchmarkStabilityIteratorStepValue=50, ExpectedSessionRate=500,
                ConfiguredBindRateToleranceForResults=0, EnableDhcpServerEmulation=True,
                EnableTraffic=True, TrafficDuration=30, TrafficLoad=10,
                TrafficLoadUnit="Percent (%)")
    scale = case("DHCPSCALE", DhcpPortRequestRate=100, MinDeviceCount=200, MaxDeviceCount=5000,
                 BenchmarkStabilityIteratorStepValue=100, ExpectedSessionCount=3000,
                 EnableDhcpServerEmulation=False, EnableTraffic=False)
    bgp = case("RTRSCALEBGP", SessionsSearchMode="Fixed Minimum", MinSessions=1, MaxSessions=20,
               ExpectedSessionsPerPort=1, RoutesSearchMode="Binary Search", MinRoutes=1000,
               MaxRoutes=5000, RoutesBinarySearchStepValue=500, ExpectedRoutesPerPort=3000,
               WestEnableTraffic=False, EastEnableTraffic=False)
    path = report_docx.write_cases_docx(tmp_path / "methods.docx", [rate, scale, bgp])
    tables = ["\n".join(row.cells[1].text for row in t.rows) for t in Document(path).tables]
    assert all("未执行原厂测试序列" in t and "NOT_EVALUATED" in t for t in tables)
    assert "1/3 为 DHCP 客户端，1/1 为仿真服务器" in tables[0]
    assert "固定 10000 个会话" in tables[0] and "100–1000 二分搜索，步长 50" in tables[0]
    assert "搜索收敛速率 ≥ 500 会话/秒" in tables[0] and "最多可比尝试速率低 0%" in tables[0]
    assert "10 %，时长 30 秒" in tables[0]
    assert "1/1 为流量主机" in tables[1] and "固定为 100 会话/秒" in tables[1]
    assert "200–5000 二分搜索，步长 100" in tables[1] and "会话数 ≥ 3000" in tables[1]
    assert "1/3 为西侧，1/1 为东侧" in tables[2] and "未启用业务流" in tables[2]
    assert "会话数固定为 1" in tables[2] and "1000–5000 二分搜索，步长 500" in tables[2]
    assert "会话数 ≥ 1，路由数 ≥ 3000" in tables[2] and "另行核实" in tables[2]


def test_generic_methodology_docx_port_groups_and_partial_readback(tmp_path):
    if not (methodology_models.PACKAGES / "DSCPQOSV4/meta.json").is_file():
        pytest.skip("TestCenter 5.18 QoS package not installed")
    params = methodology_models.MethodologyPlan(
        kind="methodology", methodology="DSCPQOSV4",
        ports=["1/6", "1/5", "1/1", "1/2", "1/4", "1/3"],
        settings={"FrameSizeList": [128, 512], "IterationDuration": 20},
    ).model_dump(mode="json")
    result = {
        "method": "methodology", "state": "exported", "mode": "offline", "params": params,
        "sanity": {"verified_scope": ["port_group_tags", "active_sequence"],
                   "verified_settings": ["IterationDuration"],
                   "unverified_settings": ["FrameSizeList"]},
    }
    case = report_docx.build_case_record(result)
    assert [p["roles"] for p in case["wiring"]["ports"]] == [
        ["Rx Port Group"], ["Rx Port Group"], ["Tx Load Port Group"], ["Tx Load Port Group"],
        ["Tx Test Port Group"], ["Tx Test Port Group"],
    ]
    doc = Document(report_docx.write_cases_docx(tmp_path / "qos.docx", [case]))
    text = "\n".join(row.cells[1].text for row in doc.tables[0].rows)
    assert "L3 QoS DSCP IPv4 Validation" in text and "1/6: Rx Port Group" in text
    assert "FrameSizeList=[128, 512] bytes" in text and "IterationDuration=20 seconds" in text
    assert "XML 已核对 IterationDuration" in text and "XML 尚未核对 FrameSizeList" in text
    assert "未执行原厂测试序列" in text and "NOT_EVALUATED" in text
    assert "DHCP" not in text and "BGP" not in text


def test_generic_methodology_archive_no_metadata_or_secret_leak(monkeypatch, tmp_path):
    monkeypatch.setattr(methodology_models, "PACKAGES", tmp_path)
    params = {"kind": "methodology", "methodology": "RFC6349", "settings": {},
              "ports": ["1/4", "1/1"], "port_groups": {"PortPool": ["1/4", "1/1"]}}
    result = {"method": "methodology", "params": params, "mode": "offline", "state": "exported"}
    case = report_docx.build_case_record(result)
    assert "测试参数沿用原厂默认值" in case["steps"]
    assert all(p["roles"] == ["PortPool"] for p in case["wiring"]["ports"])
    params["settings"] = {"Password": "do-not-print"}
    case = report_docx.build_case_record(result)
    assert "do-not-print" not in str(case) and "值已隐藏" in case["steps"]
    assert "尚未核对 Password" in case["actual"]


def test_result_chart_distinguishes_missing_measurements_from_zero(monkeypatch):
    labels = []
    draw_text = report_docx.ImageDraw.ImageDraw.text

    def record_text(draw, xy, text, *args, **kwargs):
        labels.append(text)
        return draw_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(report_docx.ImageDraw.ImageDraw, "text", record_text)
    report_docx.render_results_png({
        "method": "traffic", "verdict": "NOT_EVALUATED",
        "expect": {"1/2": "silent", "1/3": "silent", "1/4": "silent"},
        "rows": [
            {"row_type": "port", "port": "1/2", "tx_total_frames": 0, "rx_sig_frames": 0},
            {"row_type": "port", "port": "1/3", "tx_total_frames": 0, "rx_sig_frames": None},
        ],
    })
    assert labels.count("缺测") == 1
    assert "静默口 1/2 RX签名=0 | 静默口 1/3 RX签名=缺测 | 静默口 1/4 RX签名=缺测" in labels
    labels.clear()
    report_docx.render_results_png({
        "method": "rfc2544", "test_type": "throughput", "verdict": "NOT_EVALUATED",
        "rows": [{"frame_size": 64, "throughput_pct": None}],
        "missing_point": {"frame_size": 1518, "trial": 2},
    })
    assert "缺测" in labels
    assert any("缺测 1518 B，第 2 次" in text for text in labels)


def test_render_results_png_variants_and_raw_csv_db_switches(monkeypatch, tmp_path):
    import sqlite3

    assert report_docx.render_results_png({"rows": []}) is None

    bench_png = report_docx.render_results_png({
        "case_name": "RFC 2544 吞吐量",
        "method": "rfc2544",
        "test_type": "throughput",
        "verdict": "PASS",
        "threshold": {"metric": "throughput_pct", "comparison": "at_least", "value": 95},
        "rows": [
            {"frame_size": 64, "throughput_pct": 100, "frame_loss_pct": 0, "avg_latency_us": 12.4},
            {"frame_size": 512, "throughput_pct": 100, "frame_loss_pct": 0, "avg_latency_us": 15.1},
        ],
    })
    assert bench_png is not None and bench_png.startswith(b"\x89PNG\r\n\x1a\n")

    traffic_png = report_docx.render_results_png({
        "case_name": "三口隔离流",
        "method": "traffic",
        "verdict": "FAIL",
        "expect": {"1/2": "receive", "1/3": "silent"},
        "rows": [
            {"row_type": "port", "port": "1/2", "tx_total_frames": 0, "rx_sig_frames": 500},
            {"row_type": "port", "port": "1/3", "tx_total_frames": 0, "rx_sig_frames": 12},
            {"row_type": "stream", "name": "s1", "tx_port": "1/1", "rx_ports": ["1/2"],
             "tx_frames": 500, "rx_frames": 500, "frame_loss_pct": 0.0},
        ],
    })
    assert traffic_png is not None and traffic_png.startswith(b"\x89PNG\r\n\x1a\n")

    err_png = report_docx.render_results_png({
        "case_name": "错帧过滤",
        "method": "native",
        "kind": "errored_frames_filtering",
        "verdict": "PASS",
        "rows": [
            {"error_type": "0", "frame_size": 64, "tx_frames": 1000, "rx_frames": 0},
            {"error_type": "1", "frame_size": 63, "tx_frames": 1000, "rx_frames": 0},
            {"error_type": "2", "frame_size": 1523, "tx_frames": 500, "rx_frames": 0},
        ],
    })
    assert err_png is not None and err_png.startswith(b"\x89PNG\r\n\x1a\n")

    igmp_png = report_docx.render_results_png({
        "case_name": "IGMPv2 入离组",
        "method": "native",
        "kind": "igmpv2_join_leave",
        "verdict": "OBSERVED",
        "rows": [{
            "group_count": 2, "load_pct": 10,
            "max_join_latency_us": 120.5, "max_leave_latency_us": 85.2, "failed_joins": 0,
        }],
    })
    assert igmp_png is not None and igmp_png.startswith(b"\x89PNG\r\n\x1a\n")

    edge_png = report_docx.render_results_png({
        "case_name": "异常值边界",
        "method": "rfc2544",
        "test_type": "throughput",
        "verdict": "OBSERVED",
        "threshold": {"metric": "throughput_pct", "comparison": "at_least", "value": float("inf")},
        "rows": [
            {"frame_size": 64, "throughput_pct": float("nan"), "frame_loss_pct": "bad"},
            {"frame_size": 128, "throughput_pct": -5.0, "avg_latency_us": float("inf")},
        ],
    })
    assert edge_png is not None and edge_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert report_docx._fmt_metric_num(float("nan")) == "-"
    assert report_docx._fmt_metric_num(float("inf")) == "-"

    # Verify live run defaults: save_raw_results=True preserves Summary.db & results.csv,
    # include_charts=True writes result_chart.png & embeds screenshot in testcase.docx.
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    with runs._lock:
        runs._jobs.clear()
        runs._inflight.clear()
    (tmp_path / "runs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(runs, "resolve_lab_profile", lambda lab, ports, mode="offline": (
        {"chassis": "10.0.0.10", "ports": list(ports), "mode": "live",
         "port_speed_bps": dict.fromkeys(ports)},
        "10.0.0.10",
    ))
    monkeypatch.setattr(runs, "_verify_export", Mock(return_value={
        "traffic_sent": False, "xml_fields_verified": True,
        "traffic_paths": ["1/1 -> 1/2"], "verified_scope": ["ports", "sequencer"],
    }))

    def make_bridge():
        bridge = Mock(spec=TclBridge)

        def eval_live(cmd: str, **_kwargs):
            if "stage2_save" in cmd:
                manifest = max(runs.RUNS.glob("*/params.json"), key=lambda p: p.stat().st_mtime_ns)
                manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
                return "SaveAsXml COMPLETED"
            if "stage2_live_attach_and_status" in cmd:
                return json.dumps([
                    {"port": "1/1", "online": "true", "link_status": "UP",
                     "line_speed_status": "SPEED_100M"},
                    {"port": "1/2", "online": "true", "link_status": "UP",
                     "line_speed_status": "SPEED_100M"},
                ])
            if "stage2_sequencer_live_poll" in cmd:
                return json.dumps({"running": False, "state": "IDLE"})
            if "stage2_live_release" in cmd:
                return json.dumps({
                    "stop": {"stopped_observed": True, "errors": []},
                    "release": {"ports_released": True, "errors": []},
                })
            return "OK"

        bridge.eval.side_effect = eval_live
        return bridge

    import json
    import tempfile

    scratch_dirs: list[Path] = []
    real_tempdir = tempfile.TemporaryDirectory

    class SpyTempDir(real_tempdir):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            db = Path(self.name) / "Result_Summary.db"
            with sqlite3.connect(db) as con:
                con.execute(
                    "CREATE TABLE Rfc2544ThroughputPerFrameSizeResult ("
                    "TrialNum INT, FrameSize INT, IntendedLoad REAL, OfferedLoad REAL, "
                    "ThroughputRate REAL, ForwardingRate REAL, MbpsLineRate REAL, "
                    "PercentLoss REAL, MinLatency REAL, AvgLatency REAL, MaxLatency REAL)"
                )
                con.execute(
                    "INSERT INTO Rfc2544ThroughputPerFrameSizeResult VALUES "
                    "(1, 64, 100.0, 100.0, 100.0, 297619.0, 200.0, 0.0, 11.2, 12.5, 14.0)"
                )
            scratch_dirs.append(Path(self.name))

    runtime = Mock(lib_paths=(), environment=lambda _: {})
    monkeypatch.setattr(runs, "discover_runtime", lambda: runtime)
    monkeypatch.setattr(runs, "TclBridge", lambda *_a, **_kw: make_bridge())
    monkeypatch.setattr(runs.tempfile, "TemporaryDirectory", SpyTempDir)

    bench_params = {
        "test_type": "throughput",
        "ports": ["1/1", "1/2"],
        "frame_sizes": [64],
        "duration_sec": 3,
        "trials": 1,
        "direction": "bidirectional",
        "threshold": {"metric": "throughput_pct", "comparison": "at_least", "value": 95},
    }
    res_on = runs.run("rfc2544", "10.0.0.10", bench_params, "live")
    assert res_on["verdict"] == "PASS"
    assert Path(res_on["raw_db"]).is_file() and Path(res_on["raw_db"]).name == "Result_Summary.db"
    assert Path(res_on["csv"]).is_file() and Path(res_on["csv"]).name == "results.csv"
    assert Path(res_on["result_chart"]).is_file()
    csv_text = Path(res_on["csv"]).read_text(encoding="utf-8-sig")
    assert "throughput_pct" in csv_text and "297619" in csv_text
    doc_on = Document(res_on["docx"])
    assert len(doc_on.inline_shapes) == 2
    assert len(doc_on.tables[0].rows[9].cells[1].tables) == 1

    # Opt-out switches: include_charts=False and save_raw_results=False
    res_off = runs.run(
        "rfc2544", "10.0.0.10", bench_params, "live",
        include_charts=False, save_raw_results=False,
    )
    assert "raw_db" not in res_off
    assert "csv" not in res_off
    assert "result_chart" not in res_off
    doc_off = Document(res_off["docx"])
    assert len(doc_off.inline_shapes) == 1
    assert len(doc_off.tables[0].rows[9].cells[1].tables) == 0


@pytest.mark.anyio
async def test_mcp_export_docx_include_charts_false_forwarded(monkeypatch, tmp_path):
    fake_bundle = {
        "action": "export_docx",
        "state": "exported",
        "docx": str(tmp_path / "reports" / "plain.docx"),
        "case_count": 1,
        "run_ids": ["20261201T131457Z-86cca119d3ff"],
    }
    mock_export = Mock(return_value=fake_bundle)
    monkeypatch.setattr(runs, "export_docx_bundle", mock_export)

    async with create_connected_server_and_client_session(server.mcp) as client:
        resp = await client.call_tool("stc_api", {
            "request": {
                "action": "export_docx",
                "cases": [{"run_id": "20261201T131457Z-86cca119d3ff"}],
                "filename": "plain.docx",
                "include_charts": False,
            },
        })
        assert not resp.isError
        assert mock_export.call_args.kwargs == {"include_charts": False}


def test_qos_multi_stream_chart_uses_stream_names_and_loss_latency_panels(tmp_path):
    labels = report_docx._stream_chart_labels([
        {"name": "High", "tx_port": "2/5", "rx_ports": ["2/6"]},
        {"name": "Medium", "tx_port": "2/5", "rx_ports": ["2/6"]},
        {"name": "Low", "tx_port": "2/5", "rx_ports": ["2/6"]},
    ])
    assert labels == ["High", "Medium", "Low"]

    auto_distinct = report_docx._stream_chart_labels([
        {"name": "StreamBlock 1", "tx_port": "1/1", "rx_ports": ["1/2"]},
        {"name": "StreamBlock 2", "tx_port": "1/2", "rx_ports": ["1/1"]},
    ])
    assert auto_distinct == ["1/1->1/2", "1/2->1/1"]

    auto_dup = report_docx._stream_chart_labels([
        {"name": "StreamBlock 1", "tx_port": "1/1", "rx_ports": ["1/2"]},
        {"name": "StreamBlock 2", "tx_port": "1/1", "rx_ports": ["1/2"]},
    ])
    assert auto_dup == ["StreamBlock 1", "StreamBlock 2"]

    qos_params = Traffic.model_validate({
        "ports": ["2/5", "2/6"],
        "hosts": [
            {"port": "2/5", "ip_addr": "192.168.10.2", "gateway": "192.168.10.1",
             "mac_addr": "00:10:94:00:00:11", "vlan_id": 10},
            {"port": "2/6", "ip_addr": "192.168.20.2", "gateway": "192.168.20.1",
             "mac_addr": "00:10:94:00:00:22", "vlan_id": 20},
        ],
        "streams": [
            {"name": "High", "tx_port": "2/5", "rx_ports": ["2/6"], "frame_size": 128,
             "rate_percent": 40, "mac_src": "00:10:94:00:00:11", "l3_protocol": "ipv4",
             "ip_src_addr": "192.168.10.2", "ip_dst_addr": "192.168.20.2",
             "gateway": "192.168.10.1", "ip_dscp": 46},
            {"name": "Medium", "tx_port": "2/5", "rx_ports": ["2/6"], "frame_size": 128,
             "rate_percent": 40, "mac_src": "00:10:94:00:00:11", "l3_protocol": "ipv4",
             "ip_src_addr": "192.168.10.2", "ip_dst_addr": "192.168.20.2",
             "gateway": "192.168.10.1", "ip_dscp": 26},
            {"name": "Low", "tx_port": "2/5", "rx_ports": ["2/6"], "frame_size": 128,
             "rate_percent": 40, "mac_src": "00:10:94:00:00:11", "l3_protocol": "ipv4",
             "ip_src_addr": "192.168.10.2", "ip_dst_addr": "192.168.20.2",
             "gateway": "192.168.10.1", "ip_dscp": 0},
        ],
        "expect": {"2/6": "receive"},
        "max_loss_pct": 1.0,
        "duration_sec": 10,
    }).model_dump(mode="json", exclude_none=True)

    rec = report_docx.build_case_record({
        "run_id": "20261204T020000Z-a1b2c3d4e5f6",
        "mode": "live",
        "method": "traffic",
        "lab": "10.132.238.189",
        "state": "completed",
        "verdict": "FAIL",
        "xml": r"D:\qos\config.xml",
        "params": qos_params,
        "rows": [
            {"row_type": "port", "port": "2/5", "tx_total_frames": 120000, "rx_sig_frames": 0},
            {"row_type": "port", "port": "2/6", "tx_total_frames": 0, "rx_sig_frames": 102000},
            {"row_type": "stream", "name": "High", "tx_port": "2/5", "rx_ports": ["2/6"],
             "tx_frames": 40000, "rx_frames": 40000, "frame_loss_pct": 0.0,
             "avg_latency_us": 18.5, "max_latency_us": 32.0},
            {"row_type": "stream", "name": "Medium", "tx_port": "2/5", "rx_ports": ["2/6"],
             "tx_frames": 40000, "rx_frames": 38000, "frame_loss_pct": 5.0,
             "avg_latency_us": 125.0, "max_latency_us": 260.0},
            {"row_type": "stream", "name": "Low", "tx_port": "2/5", "rx_ports": ["2/6"],
             "tx_frames": 40000, "rx_frames": 24000, "frame_loss_pct": 40.0,
             "avg_latency_us": 850.0, "max_latency_us": 1420.0},
        ],
        "sanity": {
            "traffic_sent": True, "xml_fields_verified": True,
            "verified_scope": [
                "ports", "l2_ethernet", "ipv4", "gateway_mac_resolution", "l3_hosts",
            ],
            "arp": {"arp_resolved": True, "attempted": 5, "successful": 5, "failed": 0},
            "stopped_observed": True, "ports_released": True,
        },
    })
    assert "三层 Host" in rec["steps"]
    assert "ARP 解析：arp_resolved=true" in rec["actual"]
    assert "下一跳网关 192.168.10.1" in rec["steps"]

    png = report_docx.render_results_png(rec)
    assert png is not None and png.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(png)) as img:
        assert img.width == 960
        assert img.height == 740

    out_docx = report_docx.write_cases_docx(tmp_path / "qos.docx", [rec])
    doc = Document(str(out_docx))
    nested = doc.tables[0].rows[9].cells[1].tables[0]
    assert nested.rows[0].cells[0].text == "流名称"
    assert nested.rows[0].cells[-1].text == "最大延(µs)"
    assert nested.rows[1].cells[0].text == "High"


