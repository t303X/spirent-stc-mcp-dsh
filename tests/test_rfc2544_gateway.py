"""RFC 2544 custom IPv4 streams must use the transmitting side's next hop."""

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from docx import Document

from spirent_mcp import benchmark_xml, runs, server
from spirent_mcp.bench_models import RFC2544
from spirent_mcp.vendor_runtime import VendorRuntimeError, discover_runtime


def routed_pair():
    return dict(
        test_type="throughput", ports=["1/1", "1/2"], direction="bidirectional",
        frame_sizes=[128], duration_sec=3, learning="l3",
        search={"min_pct": 10, "start_pct": 10, "max_pct": 10},
        stream={
            "src_mac": "02:00:00:00:01:05", "src_ip": "192.0.2.5",
            "dst_mac": "02:00:00:00:02:05", "dst_ip": "198.51.100.5",
            "src_gateway": {"mac": "02:00:00:00:01:01", "ip": "192.0.2.1"},
            "dst_gateway": {"mac": "02:00:00:00:02:01", "ip": "198.51.100.1"},
        },
    )


def test_routed_pair_needs_two_unicast_next_hops():
    args = routed_pair()
    args["stream"].pop("dst_gateway")
    with pytest.raises(ValueError, match="gateway for each transmitting port"):
        RFC2544(**args)
    args["direction"] = "unidirectional"
    with pytest.raises(ValueError, match="requires both hosts"):
        RFC2544(**args)
    args["learning"] = "none"
    RFC2544(**args)
    args["stream"]["src_gateway"]["mac"] = "ff:ff:ff:ff:ff:ff"
    with pytest.raises(ValueError, match="unicast"):
        RFC2544(**args)


def test_throughput_search_resolution_matches_518_wizard():
    args = routed_pair()
    args["search"] = dict(min_pct=0.0064, start_pct=0.0512, max_pct=0.2048,
                          resolution_pct=0.001, step_pct=0.001)
    request = RFC2544(**args)
    assert request.search.model_dump() == {"mode": "binary", **args["search"]}
    saved = request.model_dump(mode="json", exclude_none=True)
    assert "vlan_pcp" not in saved["stream"]
    assert RFC2544.model_validate(saved) == request
    saved["stream"]["vlan_id"] = 100
    assert RFC2544.model_validate(saved).stream.vlan_pcp == 0
    args["search"]["resolution_pct"] = 0.0001
    with pytest.raises(ValueError, match=r"resolution_pct >= 0\.001.*rate_bps"):
        RFC2544(**args)


def one_way():
    params = RFC2544(**routed_pair()).model_dump(mode="json", exclude_none=True)
    params["direction"] = "unidirectional"
    stream = params["stream"]
    stream.pop("dst_gateway")
    stream["dst_mac"] = stream["src_gateway"]["mac"]
    return params


@pytest.mark.parametrize(("field", "bad"), [
    ("port", "1/2"), ("ip_addr", "192.0.2.3"), ("mac_addr", "02:00:00:00:01:09"),
    ("gateway", "192.0.2.2"), ("prefix_length", 32), ("vlan_id", 10),
])
def test_custom_host_must_match_rfc_stream(field, bad):
    args = one_way()
    assert RFC2544(**args).hosts[1].mac_addr != args["stream"]["dst_mac"]
    args["hosts"][0][field] = bad
    with pytest.raises(ValueError, match="host|VLAN"):
        RFC2544(**args)


@pytest.mark.parametrize("fault", ["none", "port", "mac", "cache", "failed"])
def test_arp_evidence_required_before_start(fault, tmp_path):
    params = one_way()
    ports = params["ports"]
    arp = {"arp_resolved": True, "failed": 0,
           "ports": [dict(port=p, attempted=1, successful=1, failed=0) for p in ports],
           "cache": [dict(port=h["port"], ip=h["ip_addr"], gateway_ip=h["gateway"],
                          resolved_mac=f"02:00:00:00:0{i}:01")
                     for i, h in enumerate(params["hosts"], 1)]}
    if fault == "port":
        arp["ports"].pop()
    if fault == "mac":
        arp["cache"][0]["resolved_mac"] = "02:00:00:00:01:07"
    if fault == "cache":
        arp["cache"].pop()
    if fault == "failed":
        arp.update(arp_resolved=False, failed=1)
    bridge = Mock()
    links = [dict(port=p, online=True, link_status="UP") for p in ports]
    bridge.eval.side_effect = [json.dumps(links), json.dumps(arp), "", '{"running":false}', "[]"]
    job, sanity = runs.Job(), {"traffic_sent": False}
    args = (bridge, job, "rfc2544", params, sanity, tmp_path / "log")
    if fault == "none":
        runs._run_live_execution(*args)
        assert sanity["arp_verified"] and sanity["sequencer_started"]
    else:
        with pytest.raises(ValueError, match="ARP"):
            runs._run_live_execution(*args)
        assert not sanity["arp_verified"] and not sanity["traffic_sent"]
        assert bridge.eval.call_count == 2 and job.stage == "arp"
    assert sanity["arp"] == arp


def test_one_way_l3_xml_matches_host_gateway_even_on_receiving_port(tmp_path, monkeypatch):
    try:
        discover_runtime()
    except VendorRuntimeError as exc:
        pytest.skip(f"TestCenter 5.18 unavailable: {exc}")
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    args = one_way()
    args["hosts"][1]["prefix_length"] = 28
    args["hosts"][1]["enable_ping_response"] = True
    result = asyncio.run(server.stc_rfc2544("offline-demo", RFC2544(**args), mode="offline"))
    assert result["state"] == "exported", result.get("error")
    report = Document(result["docx"])
    text = " ".join(c.text for t in report.tables for row in t.rows for c in row.cells)
    assert "198.51.100.5/28" in text and "下一跳 192.0.2.1" in text
    assert "两端 ARP" in text
    xml = Path(result["xml"]).read_bytes()
    changed = tmp_path / "changed.xml"
    changed.write_bytes(xml.replace(b'Gateway="198.51.100.1"', b'Gateway="198.51.100.9"'))
    with pytest.raises(ValueError, match="Ipv4If.Gateway"):
        benchmark_xml.check_export(changed, args)


def test_routed_offline_wizard_verifies_both_gateways(tmp_path, monkeypatch):
    try:
        discover_runtime()
    except VendorRuntimeError as exc:
        pytest.skip(f"TestCenter 5.18 unavailable: {exc}")
    monkeypatch.setattr(runs, "RUNS", tmp_path / "中文 目录" / "runs")
    params = RFC2544(**routed_pair())
    result = asyncio.run(server.stc_rfc2544("offline-demo", params, mode="offline"))
    assert result["state"] == "exported", result.get("error")
    assert Path(result["xml"]).is_relative_to(runs.RUNS)
    assert "ipv4_next_hops" in result["sanity"]["verified_scope"]
    assert "l3_hosts" in result["sanity"]["verified_scope"]
    xml = Path(result["xml"]).read_bytes()
    changed = tmp_path / "changed.xml"
    for expected, wrong, reason in (
        (b"02:00:00:00:01:01", b"02:00:00:00:02:05", "dstMac"),
        (b"198.51.100.1", b"192.0.2.1", "gateway"),
    ):
        changed.write_bytes(xml.replace(expected, wrong))
        with pytest.raises(ValueError, match=reason):
            benchmark_xml.check_export(changed, params.model_dump(mode="json", exclude_none=True))
