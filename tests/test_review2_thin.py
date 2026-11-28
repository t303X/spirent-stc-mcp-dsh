"""Review tests for the thin layer: IPv4 flow fields and per-port counters.

Every case runs offline against ``FakeBackend``.  The fake flips a RUNNING
traffic to STOPPED once ``time.monotonic`` passes its scheduled end; the
``clock`` fixture swaps that module reference for a controllable object, so the
auto-stop path is exercised deterministically without sleeping.
"""
import re
from pathlib import Path

import pytest

from spirent_mcp import server
from spirent_mcp.backends import fake as fake_mod
from spirent_mcp.backends.fake import FakeBackend, FakeScenario
from spirent_mcp.core.errors import MCPError
from spirent_mcp.core.flows import normalize_flows

CHASSIS = "10.1.1.1"
PORTS = ["1/1/1", "1/1/2"]
FOUR_PORTS = ["1/1/1", "1/1/2", "1/1/3", "1/1/4"]
FLOW = {
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "rate_pct": 10.0,
    "frame_size_bytes": 64,
}
IP_FLOW = {**FLOW, "src_ip": "198.51.100.1", "dst_ip": "198.51.100.2"}
PORT_RE = re.compile(r"^\d+/\d+/\d+$")
STATS_KEYS = {
    "ok", "traffic_id", "session_id", "generator_state", "elapsed_sec",
    "tx_frames", "rx_frames", "loss_frames", "loss_pct", "latency_avg_us",
    "latency_min_us", "latency_max_us", "jitter_avg_us", "jitter_min_us",
    "jitter_max_us", "per_port", "per_port_level", "per_port_unmapped",
    "per_flow", "source",
}
PER_FLOW_KEYS = {
    "id", "tx_frames", "rx_frames", "loss_frames", "frame_size_bytes",
    "elapsed_sec", "latency_avg_us", "latency_min_us", "latency_max_us",
    "jitter_avg_us", "jitter_min_us", "jitter_max_us",
    "tx_port", "rx_port", "tx_duration_sec", "tx_fps", "rx_fps",
    "duplicate_frames", "wrong_port_sig_frames",
}
PER_PORT_KEYS = {"port", "tx_frames", "rx_frames"}


class _Clock:
    """Controllable stand-in for the fake backend's ``time`` module."""

    def __init__(self, now: float = 1_000.0):
        self.now = now

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    """Replace ``fake.time`` so auto-stop advances without sleeping."""
    fake_clock = _Clock()
    monkeypatch.setattr(fake_mod, "time", fake_clock)
    return fake_clock


def _ok(result: dict) -> dict:
    """Assert a tool envelope is a success and return it."""
    assert result.get("ok") is True, result
    return result


def _error_code(result: dict) -> str:
    """Assert a tool envelope is an error and return its code."""
    assert result.get("ok") is False, result
    return result["error"]["code"]


def _flow_error(flow: dict) -> MCPError:
    """Assert ``normalize_flows`` rejects *flow* with E_FLOW_INVALID."""
    with pytest.raises(MCPError) as excinfo:
        normalize_flows([flow])
    assert excinfo.value.code == "E_FLOW_INVALID", excinfo.value
    return excinfo.value


def _use_ports(monkeypatch, ports: list[str], **scenario) -> FakeScenario:
    """Point the server backend factory at fake backends with *ports*."""
    fake_scenario = FakeScenario(ports=list(ports), **scenario)
    monkeypatch.setattr(
        server, "_new_backend", lambda: FakeBackend(fake_scenario))
    return fake_scenario


def _discover() -> dict:
    return _ok(server.stc_discover(CHASSIS))


def _reserve(session_id: str, ports: list[str] | None = None) -> dict:
    return _ok(server.stc_reserve(session_id, ports or PORTS))


def _apply(session_id: str, flow: dict | None = None) -> dict:
    return _ok(server.stc_apply(session_id, [flow or FLOW]))


def _flow_with_rate(**overrides) -> dict:
    """FLOW with its single rate key replaced by *overrides*."""
    flow = {key: value for key, value in FLOW.items() if key != "rate_pct"}
    flow.update(overrides)
    return flow


def _check_per_port(stats: dict) -> dict[str, dict]:
    """Pin the per-port row contract and index the rows by port."""
    rows = stats["per_port"]
    assert isinstance(rows, list) and rows, stats
    for row in rows:
        assert set(row) == PER_PORT_KEYS, row
        assert isinstance(row["port"], str), row
        assert PORT_RE.match(row["port"]), row
        for key in ("tx_frames", "rx_frames"):
            assert type(row[key]) is int, (key, row)
            assert row[key] >= 0, row
    indexed = {row["port"]: row for row in rows}
    assert len(indexed) == len(rows), rows
    assert sum(row["tx_frames"] for row in rows) == stats["tx_frames"]
    assert sum(row["rx_frames"] for row in rows) == stats["rx_frames"]
    return indexed


@pytest.mark.parametrize("field", ["src_ip", "dst_ip"])
@pytest.mark.parametrize(
    "value", ["256.1.1.1", "10.256.0.1", "10.0.0.256", "10.0.0.1000"])
def test_ip_octet_above_255_is_rejected(field, value):
    """Every octet is range-checked, not just the first one."""
    flow = {**FLOW, "src_ip": "10.0.0.1", "dst_ip": "10.0.0.2", field: value}
    error = _flow_error(flow)
    assert error.object == f"flows[0].{field}"
    assert field in error.message


@pytest.mark.parametrize(
    "value", ["0.0.0.0", "255.255.255.255", " 192.0.2.1 "])
def test_ip_boundaries_and_surrounding_space_are_accepted(value):
    """Octet boundaries pass; surrounding whitespace is stripped."""
    flows = normalize_flows(
        [{**FLOW, "src_ip": value, "dst_ip": "192.0.2.2"}])
    assert flows[0]["src_ip"] == value.strip()


@pytest.mark.parametrize(
    "value",
    ["1.2.3", "1.2.3.4.5", "1.2.3.", ".1.2.3", "1..2.3", "abc", "10.0.0.1x"])
def test_ip_requires_exactly_four_numeric_parts(value):
    """Three parts, five parts or trailing junk are rejected."""
    error = _flow_error({**FLOW, "src_ip": value, "dst_ip": "10.0.0.2"})
    assert error.object == "flows[0].src_ip"
    assert "must be an IPv4 address like" in error.message


@pytest.mark.parametrize(
    "value", [167772161, 1.5, True, ["10.0.0.1"], b"10.0.0.1"])
def test_ip_must_be_a_string(value):
    """Non-string IPs never reach the backend, including bools and bytes."""
    error = _flow_error({**FLOW, "src_ip": value, "dst_ip": "10.0.0.2"})
    assert error.object == "flows[0].src_ip"
    assert "must be an IPv4 address string" in error.message


@pytest.mark.parametrize(
    "flow",
    [
        {"src_ip": "10.0.0.1"},
        {"dst_ip": "10.0.0.2"},
        {"src_ip": "10.0.0.1", "dst_ip": None},
        {"src_ip": None, "dst_ip": "10.0.0.2"},
    ],
)
def test_src_and_dst_ip_must_be_paired(flow):
    """One-sided IP configuration is rejected with the flow-level object."""
    error = _flow_error({**FLOW, **flow})
    assert error.object == "flows[0]"
    assert "must set src_ip and dst_ip together" in error.message


@pytest.mark.parametrize(
    ("flow", "object_", "message"),
    [
        ({"ip_ttl": 64}, "flows[0].ip_ttl",
         "requires src_ip and dst_ip"),
        ({"src_ip": "10.0.0.1", "ip_ttl": 64}, "flows[0]",
         "must set src_ip and dst_ip together"),
    ],
)
def test_ip_ttl_requires_the_ip_pair(flow, object_, message):
    """TTL alone is invalid; with half an IP pair the pair error wins."""
    error = _flow_error({**FLOW, **flow})
    assert error.object == object_
    assert message in error.message


@pytest.mark.parametrize(
    "ttl", [True, False, "64", 64.0, 1.5, 0, -1, 256, 1_000_000])
def test_ip_ttl_type_and_range_are_enforced(ttl):
    """TTL must be an int in [1, 255]; bools, floats and strings fail."""
    error = _flow_error({**IP_FLOW, "ip_ttl": ttl})
    assert error.object == "flows[0].ip_ttl"
    assert "ip_ttl must be an integer in [1, 255]" in error.message


def test_ip_ttl_defaults_to_64_only_when_ips_are_given():
    """Defaulted TTL is 64, explicit TTL 1/128/255 survive normalisation."""
    assert normalize_flows([IP_FLOW])[0]["ip_ttl"] == 64
    plain = normalize_flows([FLOW])[0]
    assert "src_ip" not in plain
    assert "dst_ip" not in plain
    assert "ip_ttl" not in plain
    assert normalize_flows([{**IP_FLOW, "ip_ttl": 128}])[0]["ip_ttl"] == 128
    for ttl in (1, 255):
        assert normalize_flows([{**IP_FLOW, "ip_ttl": ttl}])[0]["ip_ttl"] == ttl


def test_mac_dot_and_dash_normalisation_with_ip_fields():
    """L2 normalisation is unchanged when IPv4 fields are also present."""
    flow = normalize_flows([{
        **FLOW,
        "src_mac": "1111.2222.3333",
        "dst_mac": "AA-BB-CC-DD-EE-FF",
        "vlan_id": 4094,
        "src_ip": "203.0.113.9",
        "dst_ip": "203.0.113.10",
        "ip_ttl": 128,
    }])[0]
    assert flow["src_mac"] == "11:11:22:22:33:33"
    assert flow["dst_mac"] == "aa:bb:cc:dd:ee:ff"
    assert flow["vlan_id"] == 4094
    assert flow["src_ip"] == "203.0.113.9"
    assert flow["dst_ip"] == "203.0.113.10"
    assert flow["ip_ttl"] == 128

    defaulted = normalize_flows([IP_FLOW])[0]
    assert defaulted["src_mac"] == "00:00:20:00:00:00"
    assert defaulted["dst_mac"] == "ff:ff:ff:ff:ff:ff"


def test_unknown_key_is_named_while_all_documented_keys_are_accepted():
    """The key whitelist matches the documented flow schema exactly."""
    documented = {
        "name", "tx_port", "rx_ports", "frame_size_bytes", "src_mac",
        "dst_mac", "vlan_id", "src_ip", "dst_ip", "ip_ttl",
        "rate_pct", "rate_fps", "rate_l2_bps",
    }
    full = {
        **IP_FLOW,
        "name": "review-flow",
        "src_mac": "00:11:22:33:44:55",
        "dst_mac": "66:77:88:99:aa:bb",
        "vlan_id": 100,
        "ip_ttl": 64,
    }
    assert set(full) <= documented
    assert documented - set(full) == {"rate_fps", "rate_l2_bps"}
    normalized = normalize_flows([full])[0]
    assert normalized["id"] == "review-flow"
    assert set(normalized) == {
        "id", "tx_port", "rx_ports", "rate_pct", "frame_size_bytes",
        "src_mac", "dst_mac", "vlan_id", "src_ip", "dst_ip", "ip_ttl",
    }
    for rate_key in ("rate_pct", "rate_fps", "rate_l2_bps"):
        variant = {key: value for key, value in full.items()
                   if key not in ("rate_pct", "rate_fps", "rate_l2_bps")}
        variant[rate_key] = 1.0
        assert normalize_flows([variant])[0][rate_key] == 1.0

    error = _flow_error({**IP_FLOW, "src_ip_ttl": 64})
    assert error.object == "flows[0]"
    assert "unknown keys" in error.message
    assert "'src_ip_ttl'" in error.message


def test_stc_apply_rejects_bad_ip_without_creating_traffic(monkeypatch):
    """An invalid octet fails before the backend builds any traffic."""
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id)

    result = server.stc_apply(
        session_id, [{**FLOW, "src_ip": "256.1.1.1", "dst_ip": "10.0.0.2"}])
    assert _error_code(result) == "E_FLOW_INVALID"
    assert result["stage"] == "apply"
    assert result["error"]["object"] == "flows[0].src_ip"
    assert server._SESSIONS[session_id].traffics == {}
    assert server._SESSIONS[session_id].backend.traffics == {}


def test_stc_apply_with_ip_mac_vlan_end_to_end(monkeypatch, clock):
    """IP + MAC + VLAN flow reaches the backend and stats keep their shape."""
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    reserved = _reserve(session_id)
    applied = _apply(session_id, {
        **FLOW,
        "src_mac": "1111.2222.3333",
        "dst_mac": "aa-bb-cc-dd-ee-ff",
        "vlan_id": 100,
        "src_ip": "198.51.100.1",
        "dst_ip": "198.51.100.2",
        "ip_ttl": 128,
    })
    assert set(applied) == {
        "ok", "session_id", "traffic_id", "reservation_id", "flow_count",
        "status",
    }
    assert applied["flow_count"] == 1
    assert applied["status"] == "APPLIED"
    assert applied["reservation_id"] == reserved["reservation_id"]
    traffic_id = applied["traffic_id"]

    stored = server._SESSIONS[session_id].backend.traffics[traffic_id]
    stored_flow = stored["flows"][0]
    assert stored_flow["src_mac"] == "11:11:22:22:33:33"
    assert stored_flow["dst_mac"] == "aa:bb:cc:dd:ee:ff"
    assert stored_flow["vlan_id"] == 100
    assert stored_flow["src_ip"] == "198.51.100.1"
    assert stored_flow["dst_ip"] == "198.51.100.2"
    assert stored_flow["ip_ttl"] == 128

    started = _ok(server.stc_start(traffic_id, 30))
    assert set(started) == {
        "ok", "traffic_id", "session_id", "status", "duration_sec", "capture",
    }
    assert started["capture"] is None
    clock.advance(1.0)

    stats = _ok(server.stc_stats(traffic_id))
    assert set(stats) == STATS_KEYS
    assert stats["source"] == "fake"
    assert stats["generator_state"] == "RUNNING"
    assert stats["elapsed_sec"] == 1.0
    assert stats["tx_frames"] > 0
    assert stats["loss_frames"] == stats["tx_frames"] - stats["rx_frames"]
    assert len(stats["per_flow"]) == 1
    assert set(stats["per_flow"][0]) == PER_FLOW_KEYS
    assert stats["per_flow"][0]["id"] == "flow-1"
    assert stats["per_flow"][0]["frame_size_bytes"] == 64

    stopped = _ok(server.stc_stop(traffic_id))
    assert set(stopped) == {
        "ok", "traffic_id", "session_id", "stopped", "evidence",
        "manual_steps", "capture",
    }
    assert stopped["stopped"] == "confirmed"
    assert stopped["capture"] is None
    released = _ok(server.stc_reserve(session_id, PORTS, action="release"))
    assert released["action"] == "release"


def test_per_port_single_flow_counts_only_tx_and_rx_ports(monkeypatch, clock):
    """One flow: tx only on the tx port, rx only on the rx port."""
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(
        session_id, _flow_with_rate(rate_fps=1000.0))["traffic_id"]
    _ok(server.stc_start(traffic_id, 60))
    clock.advance(2.0)

    stats = _ok(server.stc_stats(traffic_id))
    per_port = _check_per_port(stats)
    assert set(per_port) == set(PORTS)
    assert [row["port"] for row in stats["per_port"]] == sorted(PORTS)
    assert per_port["1/1/1"] == {
        "port": "1/1/1", "tx_frames": 2000, "rx_frames": 0}
    assert per_port["1/1/2"] == {
        "port": "1/1/2", "tx_frames": 0, "rx_frames": 2000}
    assert stats["tx_frames"] == 2000
    assert stats["rx_frames"] == 2000
    assert stats["per_flow"][0]["tx_frames"] == 2000


def test_per_port_is_zero_before_the_first_interval(monkeypatch, clock):
    """Immediately after start every port row exists with zero counters."""
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(session_id)["traffic_id"]
    _ok(server.stc_start(traffic_id, 60))

    stats = _ok(server.stc_stats(traffic_id))
    per_port = _check_per_port(stats)
    assert set(per_port) == set(PORTS)
    assert stats["tx_frames"] == 0
    assert stats["rx_frames"] == 0
    assert stats["loss_pct"] is None
    assert stats["per_port_level"] == "port"
    assert stats["per_port_unmapped"] == 0
    assert stats["latency_avg_us"] is None
    for row in per_port.values():
        assert row["tx_frames"] == 0
        assert row["rx_frames"] == 0


def test_per_port_multi_flow_sums_and_remainder(monkeypatch, clock):
    """Two flows: tx ports differ, rx is shared, remainder is split by one."""
    _use_ports(monkeypatch, FOUR_PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id, FOUR_PORTS)
    applied = _ok(server.stc_apply(session_id, [
        _flow_with_rate(rate_fps=1000.0),
        {"tx_port": "1/1/3", "rx_ports": ["1/1/2", "1/1/4"],
         "rate_fps": 501.0, "frame_size_bytes": 128},
    ]))
    assert applied["flow_count"] == 2
    _ok(server.stc_start(applied["traffic_id"], 60))
    clock.advance(1.0)

    stats = _ok(server.stc_stats(applied["traffic_id"]))
    per_port = _check_per_port(stats)
    assert set(per_port) == set(FOUR_PORTS)
    assert per_port["1/1/1"] == {
        "port": "1/1/1", "tx_frames": 1000, "rx_frames": 0}
    assert per_port["1/1/3"] == {
        "port": "1/1/3", "tx_frames": 501, "rx_frames": 0}
    assert per_port["1/1/2"]["rx_frames"] == 1000 + 251
    assert per_port["1/1/4"]["rx_frames"] == 250
    assert per_port["1/1/2"]["tx_frames"] == 0
    assert per_port["1/1/4"]["tx_frames"] == 0
    assert stats["tx_frames"] == 1501
    assert stats["rx_frames"] == 1501
    assert [row["frame_size_bytes"] for row in stats["per_flow"]] == [64, 128]


def test_per_port_accumulates_tx_and_rx_on_the_same_port(monkeypatch, clock):
    """A port that sends in one flow and receives in another gets both rows."""
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    applied = _ok(server.stc_apply(session_id, [
        _flow_with_rate(rate_fps=1000.0),
        {"tx_port": "1/1/2", "rx_ports": ["1/1/1"], "rate_fps": 500.0},
    ]))
    _ok(server.stc_start(applied["traffic_id"], 60))
    clock.advance(1.0)

    stats = _ok(server.stc_stats(applied["traffic_id"]))
    per_port = _check_per_port(stats)
    assert per_port["1/1/1"] == {
        "port": "1/1/1", "tx_frames": 1000, "rx_frames": 500}
    assert per_port["1/1/2"] == {
        "port": "1/1/2", "tx_frames": 500, "rx_frames": 1000}
    assert stats["tx_frames"] == 1500
    assert stats["rx_frames"] == 1500


def test_per_port_reflects_loss_and_splits_the_remainder(monkeypatch, clock):
    """Loss reduces per-port rx; the odd frame goes to the first rx port."""
    ports = ["1/1/1", "1/1/2", "1/1/3"]
    _use_ports(monkeypatch, ports, loss_pct=0.5)
    session_id = _discover()["session_id"]
    _reserve(session_id, ports)
    flow = {"tx_port": "1/1/1", "rx_ports": ["1/1/2", "1/1/3"],
            "rate_fps": 1000.0, "frame_size_bytes": 64}
    traffic_id = _apply(session_id, flow)["traffic_id"]
    _ok(server.stc_start(traffic_id, 60))
    clock.advance(1.0)

    stats = _ok(server.stc_stats(traffic_id))
    per_port = _check_per_port(stats)
    assert stats["tx_frames"] == 1000
    assert stats["rx_frames"] == 995
    assert stats["loss_frames"] == 5
    assert stats["loss_pct"] == 0.5
    assert per_port["1/1/1"] == {
        "port": "1/1/1", "tx_frames": 1000, "rx_frames": 0}
    assert per_port["1/1/2"]["rx_frames"] == 498
    assert per_port["1/1/3"]["rx_frames"] == 497


def test_per_port_is_stable_after_auto_stop(monkeypatch, clock):
    """Once the fake auto-stops, later stats calls keep the same counters."""
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(
        session_id, _flow_with_rate(rate_fps=1000.0))["traffic_id"]
    _ok(server.stc_start(traffic_id, 10))
    clock.advance(10.0)

    stopped_stats = _ok(server.stc_stats(traffic_id))
    assert stopped_stats["generator_state"] == "STOPPED"
    assert stopped_stats["elapsed_sec"] == 10.0
    per_port = _check_per_port(stopped_stats)
    assert per_port["1/1/1"]["tx_frames"] == 10_000
    assert per_port["1/1/2"]["rx_frames"] == 10_000

    clock.advance(90.0)
    later = _ok(server.stc_stats(traffic_id))
    assert later["generator_state"] == "STOPPED"
    assert later["elapsed_sec"] == 10.0
    assert later["per_port"] == stopped_stats["per_port"]
    assert later["tx_frames"] == stopped_stats["tx_frames"]

    assert _ok(server.stc_stop(traffic_id))["stopped"] == "confirmed"
    after_stop = _ok(server.stc_stats(traffic_id))
    assert after_stop["generator_state"] == "STOPPED"
    assert after_stop["per_port"] == stopped_stats["per_port"]


def test_stats_before_start_has_no_per_port(monkeypatch):
    """A never-started traffic fails with E_TRAFFIC_NOT_STARTED, no counters."""
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(session_id)["traffic_id"]

    result = server.stc_stats(traffic_id)
    assert _error_code(result) == "E_TRAFFIC_NOT_STARTED"
    assert set(result) == {"ok", "envelope_version", "stage", "error"}
    assert result["stage"] == "traffic"
    assert "per_port" not in result
    assert "per_port" not in result["error"]
    assert "tx_frames" not in result
    assert server._SESSIONS[session_id].traffics[traffic_id].status == "APPLIED"


def test_capture_and_per_port_coexist(monkeypatch, clock, tmp_path):
    """Capture files and per-port counters do not interfere with each other."""
    monkeypatch.setattr(server.CONFIG, "output_dir", tmp_path)
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(
        session_id, _flow_with_rate(rate_fps=1000.0))["traffic_id"]

    started = _ok(server.stc_start(traffic_id, 60, capture_ports=PORTS))
    assert started["capture"] == {"ports": PORTS, "state": "CAPTURING"}
    clock.advance(1.0)
    running = _ok(server.stc_stats(traffic_id))
    assert running["generator_state"] == "RUNNING"
    running_per_port = _check_per_port(running)

    stopped = _ok(server.stc_stop(traffic_id))
    capture = stopped["capture"]
    assert capture["source"] == "fake"
    assert capture["ports"] == PORTS
    assert capture["pkt_count"] > 0
    assert len(capture["files"]) == len(PORTS)
    for name in capture["files"]:
        path = Path(name)
        assert path.is_file()
        assert path.parent == tmp_path / "captures"
        assert path.name.startswith(traffic_id)
        assert path.read_bytes()[:4] == b"\xd4\xc3\xb2\xa1"

    after = _ok(server.stc_stats(traffic_id))
    assert after["generator_state"] == "STOPPED"
    assert after["per_port"] == running["per_port"]
    assert _check_per_port(after) == running_per_port
    assert server._SESSIONS[session_id].traffics[traffic_id].capture_ports == []


def test_panic_while_running_after_per_port(monkeypatch, clock):
    """Panic keeps ports, stops the generator and leaves per_port consistent."""
    _use_ports(monkeypatch, PORTS)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(
        session_id, _flow_with_rate(rate_fps=1000.0))["traffic_id"]
    _ok(server.stc_start(traffic_id, 60))
    clock.advance(1.0)
    before = _ok(server.stc_stats(traffic_id))
    assert before["generator_state"] == "RUNNING"

    result = _ok(server.stc_panic(session_id, release_ports=False))
    assert set(result) == {
        "ok", "session_id", "stopped", "ports_released", "released_ports",
        "evidence", "manual_steps",
    }
    assert result["stopped"] == "confirmed"
    assert result["ports_released"] is False
    assert result["released_ports"] == []
    assert server._SESSIONS[session_id].reservations
    assert server._SESSIONS[session_id].traffics[traffic_id].status == "STOPPED"

    after = _ok(server.stc_stats(traffic_id))
    assert after["generator_state"] == "STOPPED"
    assert after["per_port"] == before["per_port"]
    per_port = _check_per_port(after)
    assert per_port["1/1/1"]["tx_frames"] == 1000
    assert per_port["1/1/2"]["rx_frames"] == 1000
