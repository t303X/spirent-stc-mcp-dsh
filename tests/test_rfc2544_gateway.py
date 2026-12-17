"""RFC 2544 custom IPv4 streams must use the transmitting side's next hop."""

import asyncio
from pathlib import Path

import pytest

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
    xml = Path(result["xml"]).read_bytes()
    changed = tmp_path / "changed.xml"
    for expected, wrong, reason in (
        (b"02:00:00:00:01:01", b"02:00:00:00:02:05", "dstMac"),
        (b"198.51.100.1", b"192.0.2.1", "gateway"),
    ):
        changed.write_bytes(xml.replace(expected, wrong))
        with pytest.raises(ValueError, match=reason):
            benchmark_xml.check_export(changed, params.model_dump(mode="json", exclude_none=True))
