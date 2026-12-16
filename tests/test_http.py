"""Classic HTTP configuration acceptance and XML binding checks, always offline."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from spirent_mcp import runs
from spirent_mcp.http_test import HttpTest, check_export
from spirent_mcp.vendor_runtime import VendorRuntimeError, discover_runtime


def _request():
    profiles = []
    for i, metric in enumerate(("cps", "concurrent", "tps"), 2):
        profiles.append({
            "metric": metric,
            "client": {
                "ip_addr": f"192.0.2.{i}", "gateway": "192.0.2.1",
                "mac_addr": f"02:00:00:00:01:0{i}",
            },
            "server": {
                "ip_addr": f"198.51.100.{i}", "gateway": "198.51.100.1",
                "mac_addr": f"02:00:00:00:02:0{i}",
            },
            "phases": [
                {"target": i, "steady_sec": 10},
                {"target": i + 2, "steady_sec": 12, "ramp_sec": 1},
            ],
            "max_open_connections": 40 + i,
            "response_bytes": 128 + i,
            "server_port": 8000 + i,
        })
    return {"protocol": "http", "ports": ["1/1", "1/2"], "profiles": profiles}


def test_http_model_limits_and_defaults():
    request = _request()
    profile = request["profiles"][0]
    for key in ("max_open_connections", "response_bytes", "server_port"):
        del profile[key]
    parsed = HttpTest.model_validate(request).profiles[0]
    assert parsed.max_open_connections == 4096
    assert (parsed.server_port, parsed.response_bytes) == (80, 64)
    assert parsed.client.prefix_length == 24
    assert parsed.phases[0].ramp_sec == 0
    with pytest.raises(ValidationError, match="distinct"):
        HttpTest.model_validate({**request, "ports": ["1/1", "1/1"]})
    with pytest.raises(ValidationError, match="unique"):
        HttpTest.model_validate({**request, "profiles": [profile, profile]})
    for change in (
        {"metric": "rfc3511"},
        {"metric": "concurrent", "max_open_connections": 1},
        {"phases": profile["phases"] * 5},
        {"phases": [{"target": True, "steady_sec": 1}]},
        {"phases": [{"target": 1, "steady_sec": 0}]},
        {"client": {**profile["client"], "gateway": "198.51.100.1"}},
        {"server": {**profile["server"], "mac_addr": "FF:FF:FF:FF:FF:FF"}},
    ):
        with pytest.raises(ValidationError):
            HttpTest.model_validate({**request, "profiles": [{**profile, **change}]})


def test_http_real_offline_profiles_and_xml_drift(tmp_path, monkeypatch):
    try:
        discover_runtime()
    except VendorRuntimeError as exc:
        pytest.skip(f"TestCenter 5.18 unavailable: {exc}")
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    params = HttpTest.model_validate(_request()).model_dump(mode="json")
    result = runs.run("http", "offline-demo", params, "offline")
    assert result["state"] == "exported", result.get("error")
    assert result["mode"] == "offline" and result["verdict"] == "NOT_EVALUATED"
    assert result["rows"] == [] and result["sanity"]["traffic_sent"] is False
    assert result["sanity"]["http_load_types"] == [
        "CONNECTIONS_PER_TIME_UNIT", "CONNECTIONS", "TRANSACTIONS_PER_TIME_UNIT",
    ]
    original = Path(result["xml"]).read_bytes().decode("gbk")
    changed = tmp_path / "changed.xml"
    for before, after, message in (
        ('Height="2"', 'Height="3"', "Height"),
        ('FixedBodySize="130"', 'FixedBodySize="131"', "FixedBodySize"),
        ('type="ConnectionDestination"', 'type="Other"', "HTTP destination"),
        ('type="AffiliatedClientLoadProfile"', 'type="Other"', "AffiliatedClientLoadProfile"),
        ('type="AffiliationPort"', 'type="Other"', "HTTP endpoints"),
        ('Address="192.0.2.2"', 'Address="192.0.2.99"', "Address"),
    ):
        assert before in original
        changed.write_bytes(original.replace(before, after).encode("gbk"))
        with pytest.raises(ValueError, match=message):
            check_export(changed, params)
