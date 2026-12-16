"""Exercise the real 5.18 routing wizard and active withdrawal sequence."""
from pathlib import Path

import pytest
from pydantic import ValidationError

from spirent_mcp import runs
from spirent_mcp.convergence import ConvergenceTest, check_export
from spirent_mcp.vendor_runtime import VendorRuntimeError, discover_runtime


def request():
    return {
        "protocol": "ospf_convergence", "ports": ["1/1", "1/2", "1/3"],
        "prefix_start": "100.0.0.0", "prefix_length": 24, "route_count": 5000,
        "sessions": [
            dict(protocol="ospf", port=f"1/{i}", intf_ip_addr=f"192.168.1{i}.2",
                 gateway_ip_addr=f"192.168.1{i}.1", intf_prefix_length=24,
                 router_id=f"192.0.0.{i}", area_id="0.0.0.0", network_type="broadcast")
            for i in range(1, 4)
        ],
    }


def test_wizard_preserves_port_order_and_single_ospf_area():
    data = request()
    assert ConvergenceTest(**data).load_pct == 10
    with pytest.raises(ValidationError, match="port order|supplied order"):
        ConvergenceTest(**{**data, "ports": list(reversed(data["ports"]))})
    data["sessions"][2]["area_id"] = "0.0.0.1"
    with pytest.raises(ValidationError, match="common OSPF"):
        ConvergenceTest(**data)
    with pytest.raises(ValueError, match="offline configuration only"):
        runs.run("http", "offline-demo", data, "live")
    for method in ("fib", "convergence"):
        with pytest.raises(ValueError, match="configured for mode='offline'"):
            runs.run(method, "offline-demo", data, "live")


def test_ospf_withdrawal_command_and_prefix_bindings(tmp_path, monkeypatch):
    try:
        discover_runtime()
    except VendorRuntimeError as exc:
        pytest.skip(f"TestCenter 5.18 unavailable: {exc}")
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    params = ConvergenceTest(**request()).model_dump(mode="json")
    result = runs.run("convergence", "offline-demo", params, "offline")
    assert result["state"] == "exported", result.get("error")
    assert result["sanity"]["secondary_egress"] is True
    assert result["sanity"]["traffic_paths"] == ["1/1 -> 1/2", "1/1 -> 1/3"]
    assert result["sanity"]["traffic_sent"] is False and not result["rows"]
    assert result["verdict"] == "NOT_EVALUATED"
    xml = Path(result["xml"]).read_bytes()
    for original, replacement in (
        (b'NetworkCount="5000"', b'NetworkCount="500"'),
        (b'TestType="WITHDRAW_ROUTE"', b'TestType="READVERTISE_ROUTE"'),
        (b'type="DstBinding"', b'type="Other"'),
        (b'SecondaryEgressRouterList="', b'SecondaryEgressRouterList="0'),
    ):
        assert original in xml
        changed = tmp_path / "changed.xml"
        changed.write_bytes(xml.replace(original, replacement))
        with pytest.raises(ValueError):
            check_export(changed, params)
