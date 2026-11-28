"""Contract tests for the thin v0 Spirent MCP tool surface.

Everything runs against the in-memory ``FakeBackend``: no chassis is contacted
and no test sleeps.  The cases pin the envelopes frozen in ``.team_contract.md``
(server.py spec and Tests spec).
"""
import asyncio
import time
from pathlib import Path

import pytest

import spirent_mcp
from spirent_mcp import server
from spirent_mcp.backends.fake import FakeBackend, FakeScenario
from spirent_mcp.backends.native_tcl import NativeTclBackend
from spirent_mcp.core.errors import MCPError
from spirent_mcp.core.flows import normalize_flows

CHASSIS = "10.1.1.1"
PORTS = ["1/1/1", "1/1/2"]
FLOW = {
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "rate_pct": 10.0,
    "frame_size_bytes": 64,
}
EXPECTED_TOOLS = {
    "stc_env",
    "stc_discover",
    "stc_reserve",
    "stc_apply",
    "stc_start",
    "stc_stop",
    "stc_stats",
    "stc_panic",
}
RATE_CASES = [
    ({"tx_port": "1/1/1", "rx_ports": ["1/1/2"]}, "E_RATE_REQUIRED"),
    (
        {"tx_port": "1/1/1", "rx_ports": ["1/1/2"],
         "rate_pct": 10.0, "rate_fps": 100.0},
        "E_RATE_CONFLICT",
    ),
    ({"tx_port": "1/1/1", "rx_ports": ["1/1/2"], "rate_pct": 0}, "E_RATE_INVALID"),
    ({"tx_port": "1/1/1", "rx_ports": ["1/1/2"], "rate_fps": "fast"},
     "E_RATE_INVALID"),
]


def _ok(result: dict) -> dict:
    """Assert a tool envelope is a success and return it."""
    assert result.get("ok") is True, result
    return result


def _error_code(result: dict) -> str:
    """Assert a tool envelope is an error and return its code."""
    assert result.get("ok") is False, result
    return result["error"]["code"]


def _discover(chassis: str = CHASSIS) -> dict:
    return _ok(server.stc_discover(chassis))


def _reserve(session_id: str) -> dict:
    return _ok(server.stc_reserve(session_id, PORTS))


def _apply(session_id: str, flow: dict | None = None) -> dict:
    return _ok(server.stc_apply(session_id, [flow or FLOW]))


def _running(duration_sec: float = 30) -> tuple[str, dict]:
    """Discover, reserve, apply and start one flow; return (session_id, traffic)."""
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic = _apply(session_id)
    _ok(server.stc_start(traffic["traffic_id"], duration_sec))
    return session_id, traffic


def test_stc_env(monkeypatch):
    """stc_env reports local config without touching a backend or chassis."""
    monkeypatch.setattr(
        server, "_new_backend",
        lambda: pytest.fail("stc_env must not create a backend"),
    )

    result = _ok(server.stc_env())

    assert result["backend"] == "fake"
    assert result["server"]["name"] == "spirent-stc"
    assert result["server"]["version"] == spirent_mcp.__version__
    assert result["server"]["python"].startswith("3.")
    assert result["tclsh"]["path"] == server.CONFIG.tclsh
    assert result["tcl_lib_dir"]["path"] == server.CONFIG.tcl_lib_dir
    assert isinstance(result["tclsh"]["exists"], bool)
    assert isinstance(result["tcl_lib_dir"]["exists"], bool)
    assert isinstance(result["native_ready"], bool)
    assert result["chassis_default"] == server.CONFIG.chassis
    assert result["port_allowlist"] == []
    assert server._SESSIONS == {}


def test_stc_discover():
    """stc_discover connects through the fake backend and registers a session."""
    result = _discover()

    assert result["session_id"].startswith("sess-")
    assert result["chassis"] == CHASSIS
    assert result["backend"] == "fake"
    assert result["version"] == "5.18-fake"
    assert [port["location"] for port in result["ports"]] == PORTS
    assert result["port_count"] == len(PORTS)
    assert result["licenses"]

    session = server._SESSIONS[result["session_id"]]
    assert session.chassis == CHASSIS
    assert _error_code(
        server.stc_discover("bad chassis; exit 1")) == "E_CHASSIS_INVALID"


def test_stc_reserve_reserve_and_release():
    """stc_reserve covers the reserve, release and error branches."""
    session_id = _discover()["session_id"]

    reserved = _ok(server.stc_reserve(session_id, PORTS))
    assert reserved["action"] == "reserve"
    assert reserved["session_id"] == session_id
    assert reserved["reservation_id"].startswith("resv-")
    assert reserved["ports"] == PORTS
    assert reserved["state"] == "RESERVED"

    released = _ok(server.stc_reserve(session_id, PORTS, action="release"))
    assert released["action"] == "release"
    assert released["reservation_id"] == reserved["reservation_id"]
    assert server._SESSIONS[session_id].reservations == {}

    assert _error_code(
        server.stc_reserve(session_id, PORTS, action="release")) == "E_NOT_RESERVED"
    assert _error_code(
        server.stc_reserve("sess-missing", PORTS)) == "E_SESSION_NOT_FOUND"


def test_release_refused_while_traffic_running():
    """release must fail closed when a traffic is still RUNNING."""
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic = _apply(session_id)
    _ok(server.stc_start(traffic["traffic_id"], 30))

    result = server.stc_reserve(session_id, PORTS, action="release")
    assert _error_code(result) == "E_TRAFFIC_RUNNING"

    _ok(server.stc_stop(traffic["traffic_id"]))
    released = _ok(server.stc_reserve(session_id, PORTS, action="release"))
    assert released["action"] == "release"


def test_stc_apply():
    """stc_apply validates flows, needs a covering reservation, returns traffic_id."""
    session_id = _discover()["session_id"]
    reserved = _reserve(session_id)

    applied = _ok(server.stc_apply(session_id, [FLOW]))
    assert applied["session_id"] == session_id
    assert applied["traffic_id"].startswith("traffic-")
    assert applied["reservation_id"] == reserved["reservation_id"]
    assert applied["flow_count"] == 1
    assert applied["status"] == "APPLIED"
    assert applied["traffic_id"] in server._SESSIONS[session_id].traffics

    uncovered = [{"tx_port": "1/1/3", "rx_ports": ["1/1/4"], "rate_pct": 10.0}]
    assert _error_code(
        server.stc_apply(session_id, uncovered)) == "E_PORT_NOT_RESERVED"


def test_stc_start():
    """stc_start runs the traffic and rejects non-positive/infinite durations."""
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(session_id)["traffic_id"]

    started = _ok(server.stc_start(traffic_id, 60))
    assert started["traffic_id"] == traffic_id
    assert started["session_id"] == session_id
    assert started["status"] == "RUNNING"
    assert started["duration_sec"] == 60

    for bad in (0, -1, 86_401, float("inf"), float("nan")):
        assert _error_code(server.stc_start(traffic_id, bad)) == "E_DURATION_INVALID"
    assert _error_code(
        server.stc_start("traffic-missing", 10)) == "E_TRAFFIC_NOT_FOUND"


def test_stc_stop_confirmed():
    """stc_stop returns confirmed only when the generator is observed stopped."""
    session_id, traffic = _running()
    traffic_id = traffic["traffic_id"]

    stopped = _ok(server.stc_stop(traffic_id))
    assert stopped["traffic_id"] == traffic_id
    assert stopped["session_id"] == session_id
    assert stopped["stopped"] == "confirmed"
    assert "STOPPED" in stopped["evidence"]
    assert stopped["manual_steps"] == []
    assert server._SESSIONS[session_id].traffics[traffic_id].status == "STOPPED"


def test_stc_stop_unconfirmed(monkeypatch):
    """A stop that cannot observe Generator.State must never report confirmed."""
    backend = FakeBackend(FakeScenario(stop_unconfirmed=True))
    monkeypatch.setattr(server, "_new_backend", lambda: backend)

    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(session_id)["traffic_id"]
    _ok(server.stc_start(traffic_id, 30))

    stopped = _ok(server.stc_stop(traffic_id))
    assert stopped["stopped"] == "unconfirmed"
    assert "could not be observed" in stopped["evidence"]
    assert stopped["manual_steps"]
    assert server._SESSIONS[session_id].traffics[traffic_id].status == "RUNNING"

    stats = _ok(server.stc_stats(traffic_id))
    assert stats["generator_state"] == "RUNNING"


def test_stc_stats():
    """stc_stats returns raw fake counters without any pass/fail verdict."""
    session_id, traffic = _running()
    traffic_id = traffic["traffic_id"]

    stats = _ok(server.stc_stats(traffic_id))
    assert stats["traffic_id"] == traffic_id
    assert stats["session_id"] == session_id
    assert stats["source"] == "fake"
    assert stats["generator_state"] == "RUNNING"
    for key in ("elapsed_sec", "tx_frames", "rx_frames", "loss_frames", "loss_pct"):
        assert key in stats
    assert stats["loss_frames"] == stats["tx_frames"] - stats["rx_frames"]
    assert stats["per_flow"][0]["id"] == "flow-1"
    assert stats["per_flow"][0]["frame_size_bytes"] == 64
    per_port = {row["port"]: row for row in stats["per_port"]}
    assert set(per_port) == set(PORTS)
    assert sum(row["tx_frames"] for row in per_port.values()) == stats["tx_frames"]
    assert sum(row["rx_frames"] for row in per_port.values()) == stats["rx_frames"]
    if stats["tx_frames"]:
        assert per_port["1/1/1"]["tx_frames"] > 0
    if stats["rx_frames"]:
        assert per_port["1/1/2"]["rx_frames"] > 0
    if stats["rx_frames"]:
        assert stats["latency_avg_us"] is not None
        assert stats["latency_min_us"] <= stats["latency_avg_us"] <= stats["latency_max_us"]
        assert stats["per_flow"][0]["latency_avg_us"] == stats["latency_avg_us"]
        assert stats["jitter_avg_us"] is not None
        assert stats["jitter_min_us"] <= stats["jitter_avg_us"] <= stats["jitter_max_us"]
    else:
        assert stats["latency_avg_us"] is None
        assert stats["jitter_avg_us"] is None


def test_stc_panic_keeps_ports_by_default():
    """stc_panic stops traffic but keeps reservations unless asked to release."""
    session_id, traffic = _running()
    traffic_id = traffic["traffic_id"]

    result = _ok(server.stc_panic(session_id))
    assert result["session_id"] == session_id
    assert result["stopped"] == "confirmed"
    assert result["ports_released"] is False
    assert result["released_ports"] == []
    assert server._SESSIONS[session_id].reservations
    assert server._SESSIONS[session_id].traffics[traffic_id].status == "STOPPED"

    released = _ok(server.stc_reserve(session_id, PORTS, action="release"))
    assert released["action"] == "release"


def test_stc_panic_release_ports_true():
    """stc_panic(release_ports=True) releases the ports and clears the session."""
    session_id = _running()[0]

    result = _ok(server.stc_panic(session_id, release_ports=True))
    assert result["ports_released"] is True
    assert sorted(result["released_ports"]) == PORTS
    assert server._SESSIONS[session_id].reservations == {}
    assert _error_code(
        server.stc_reserve(session_id, PORTS, action="release")) == "E_NOT_RESERVED"


def test_fake_end_to_end():
    """discover -> reserve -> apply -> start -> stats -> stop -> release, offline."""
    discovered = _discover()
    session_id = discovered["session_id"]
    assert discovered["port_count"] == len(PORTS)

    reserved = _reserve(session_id)
    assert reserved["state"] == "RESERVED"
    applied = _apply(session_id)
    traffic_id = applied["traffic_id"]
    started = _ok(server.stc_start(traffic_id, 5))
    assert started["status"] == "RUNNING"

    stats = _ok(server.stc_stats(traffic_id))
    assert stats["source"] == "fake"
    assert stats["generator_state"] == "RUNNING"

    stopped = _ok(server.stc_stop(traffic_id))
    assert stopped["stopped"] == "confirmed"
    released = _ok(server.stc_reserve(session_id, PORTS, action="release"))
    assert released["action"] == "release"
    assert server._SESSIONS[session_id].reservations == {}
    assert server._SESSIONS[session_id].traffics[traffic_id].status == "STOPPED"


def test_tool_surface_has_exactly_eight_tools():
    """A stdio client sees exactly the eight THIN_V0 tools."""
    tools = asyncio.run(server.mcp.list_tools())
    names = [tool.name for tool in tools]
    assert len(names) == 8, names
    assert set(names) == EXPECTED_TOOLS


@pytest.mark.parametrize(("flow", "expected_code"), RATE_CASES)
def test_rate_rules_are_explicit(flow, expected_code):
    """Rates are mandatory and exclusive; 10% is never defaulted."""
    session_id = _discover()["session_id"]
    _reserve(session_id)

    assert _error_code(server.stc_apply(session_id, [flow])) == expected_code
    assert server._SESSIONS[session_id].traffics == {}


def test_native_unverified_path_returns_not_implemented(monkeypatch):
    """Native operations that were never verified on a chassis stay honest."""
    backend = NativeTclBackend("missing-tclsh.exe", "missing-lib-dir")
    calls = (
        backend.inventory,
        backend.licenses,
        lambda: backend.reserve(["1/1/1"]),
        lambda: backend.release("resv-x"),
        lambda: backend.apply([FLOW]),
        lambda: backend.capture_start(["1/1/1"]),
        lambda: backend.capture_stop(["1/1/1"], "out", "x"),
        lambda: backend.start("traffic-x", 5),
        lambda: backend.stop("traffic-x"),
        lambda: backend.stats("traffic-x"),
    )
    for call in calls:
        with pytest.raises(MCPError) as excinfo:
            call()
        assert excinfo.value.code == "E_NOT_IMPLEMENTED"

    monkeypatch.setattr(
        backend, "connect",
        lambda chassis: {"chassis": chassis, "version": "5.18-native"})
    monkeypatch.setattr(server, "_new_backend", lambda: backend)
    assert _error_code(server.stc_discover(CHASSIS)) == "E_NOT_IMPLEMENTED"

    panic = backend.panic()
    assert panic["stopped"] == "unconfirmed"
    assert panic["ports_released"] is False
    assert panic["manual_steps"]


def test_stc_capture(tmp_path, monkeypatch):
    """Capture runs only inside the start->stop window and yields PCAP files."""
    monkeypatch.setattr(server.CONFIG, "output_dir", tmp_path)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(session_id)["traffic_id"]

    started = _ok(server.stc_start(traffic_id, 0.05, capture_ports=["1/1/2"]))
    assert started["capture"] == {"ports": ["1/1/2"], "state": "CAPTURING"}

    stopped = _ok(server.stc_stop(traffic_id))
    capture = stopped["capture"]
    assert capture["source"] == "fake"
    assert capture["ports"] == ["1/1/2"]
    assert capture["pkt_count"] > 0
    assert capture["files"]
    for name in capture["files"]:
        data = Path(name).read_bytes()
        assert data[:4] == b"\xd4\xc3\xb2\xa1"
        assert len(data) > 24

    assert _error_code(
        server.stc_start(traffic_id, 1, capture_ports=["bad"])) == "E_PORT_INVALID"

    _ok(server.stc_start(traffic_id, 0.05, capture_ports=["1/1/2"]))
    panic = _ok(server.stc_panic(session_id))
    assert panic["captures"][traffic_id]["source"] == "fake"
    assert panic["ports_released"] is False


def test_flow_mac_and_vlan_fields():
    """Optional L2 fields are validated and normalised for the native apply."""
    flows = normalize_flows([{
        **FLOW,
        "src_mac": "11.11.11.11.11.11",
        "dst_mac": "22-22-22-22-22-22",
        "vlan_id": 100,
    }])
    assert flows[0]["src_mac"] == "11:11:11:11:11:11"
    assert flows[0]["dst_mac"] == "22:22:22:22:22:22"
    assert flows[0]["vlan_id"] == 100
    assert normalize_flows([FLOW])[0]["src_mac"] == "00:00:20:00:00:00"

    for bad in ({"src_mac": "zz"}, {"dst_mac": "00:00:00:00:00"},
                {"vlan_id": 0}, {"vlan_id": 4095}, {"vlan_id": "100"}):
        with pytest.raises(MCPError) as excinfo:
            normalize_flows([{**FLOW, **bad}])
        assert excinfo.value.code == "E_FLOW_INVALID"


def test_stc_apply_accepts_l2_fields():
    """MAC/VLAN flow fields flow through the thin tool surface."""
    session_id = _discover()["session_id"]
    _reserve(session_id)
    result = _ok(server.stc_apply(session_id, [{
        **FLOW,
        "src_mac": "00:11:22:33:44:55",
        "dst_mac": "66:77:88:99:aa:bb",
        "vlan_id": 100,
    }]))
    assert result["status"] == "APPLIED"


def test_flow_ip_fields():
    """Optional IPv4 fields must be set together and are validated."""
    flows = normalize_flows([{**FLOW, "src_ip": "198.51.100.1",
                              "dst_ip": "198.51.100.2"}])
    assert flows[0]["src_ip"] == "198.51.100.1"
    assert flows[0]["dst_ip"] == "198.51.100.2"
    assert flows[0]["ip_ttl"] == 64
    flows = normalize_flows([{**FLOW, "src_ip": "10.0.0.1",
                              "dst_ip": "10.0.0.2", "ip_ttl": 128}])
    assert flows[0]["ip_ttl"] == 128
    for bad in ({"src_ip": "198.51.100.1"}, {"dst_ip": "198.51.100.2"},
                {"src_ip": "300.1.1.1", "dst_ip": "10.0.0.2"},
                {"src_ip": "10.0.0.1", "dst_ip": "10.0.0.2", "ip_ttl": 0},
                {"ip_ttl": 64}):
        with pytest.raises(MCPError) as excinfo:
            normalize_flows([{**FLOW, **bad}])
        assert excinfo.value.code == "E_FLOW_INVALID"


def test_stc_apply_accepts_ip_fields():
    """IPv4 flow fields flow through the thin tool surface."""
    session_id = _discover()["session_id"]
    _reserve(session_id)
    result = _ok(server.stc_apply(session_id, [{
        **FLOW, "src_ip": "198.51.100.1", "dst_ip": "198.51.100.2"}]))
    assert result["status"] == "APPLIED"


def test_stc_apply_replaces_previous_traffic():
    """A second apply rebuilds the project, so old traffic ids are dropped."""
    session_id = _discover()["session_id"]
    _reserve(session_id)
    first = _apply(session_id)
    second = _apply(session_id, {**FLOW, "rate_pct": 20.0})
    assert first["traffic_id"] != second["traffic_id"]
    assert _error_code(server.stc_stats(first["traffic_id"])) == "E_TRAFFIC_NOT_FOUND"
    assert _error_code(server.stc_stats(second["traffic_id"])) == "E_TRAFFIC_NOT_STARTED"


def test_stc_apply_rejected_while_traffic_running():
    """Applying over a running generator would delete its project: refuse."""
    session_id, traffic = _running()
    result = server.stc_apply(session_id, [FLOW])
    assert _error_code(result) == "E_TRAFFIC_RUNNING"
    assert _ok(server.stc_stats(traffic["traffic_id"]))["generator_state"] == "RUNNING"


def test_unknown_flow_key_lists_allowed_keys():
    session_id = _discover()["session_id"]
    _reserve(session_id)
    result = server.stc_apply(session_id, [{**FLOW, "no_such_key": 1}])
    assert _error_code(result) == "E_FLOW_INVALID"
    message = result["error"]["message"]
    assert "no_such_key" in message
    assert "allowed keys" in message
    assert "rate_pct" in message


def test_apply_allowed_after_traffic_stopped_itself():
    """A time-limited fake traffic stops on its own; apply must not see RUNNING."""
    session_id, traffic = _running(duration_sec=0.02)
    time.sleep(0.05)
    result = server.stc_apply(session_id, [FLOW])
    assert _ok(result)["status"] == "APPLIED"
    assert result["traffic_id"] != traffic["traffic_id"]


@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "10", 10001])
def test_stc_start_rejects_bad_burst_size(bad):
    """burst_size must be an integer in [1, 10000]."""
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(session_id)["traffic_id"]

    result = server.stc_start(traffic_id, 1, burst_size=bad)
    assert _error_code(result) == "E_BURST_INVALID"


def test_stc_start_burst_mode_uses_one_burst_per_flow(monkeypatch):
    """Burst mode sends exactly burst_size frames per flow (fake capacity 20)."""
    backend = FakeBackend(FakeScenario(max_burst_frames=20))
    monkeypatch.setattr(server, "_new_backend", lambda: backend)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(session_id, {**FLOW, "rate_pct": 100.0})["traffic_id"]

    started = _ok(server.stc_start(traffic_id, 5, burst_size=10))
    assert started["burst_size"] == 10
    stats = _ok(server.stc_stats(traffic_id))
    assert stats["generator_state"] == "STOPPED"
    assert stats["tx_frames"] == 10
    assert stats["rx_frames"] == 10
    assert stats["loss_frames"] == 0
    assert stats["loss_pct"] == 0.0
    assert sum(row["tx_frames"] for row in stats["per_port"]) == 10


def test_stc_start_burst_above_capacity_loses_frames(monkeypatch):
    """A burst larger than the fake capacity loses the excess frames."""
    backend = FakeBackend(FakeScenario(max_burst_frames=20))
    monkeypatch.setattr(server, "_new_backend", lambda: backend)
    session_id = _discover()["session_id"]
    _reserve(session_id)
    traffic_id = _apply(session_id, {**FLOW, "rate_pct": 100.0})["traffic_id"]

    _ok(server.stc_start(traffic_id, 5, burst_size=50))
    stats = _ok(server.stc_stats(traffic_id))
    assert stats["tx_frames"] == 50
    assert stats["rx_frames"] == 20
    assert stats["loss_frames"] == 30
    assert stats["loss_pct"] == 60.0
    assert _ok(server.stc_stop(traffic_id))["stopped"] == "confirmed"


def test_fake_loss_above_rate_threshold() -> None:
    backend = FakeBackend(FakeScenario(loss_above_rate_pct=50.0))
    backend.connect(CHASSIS)
    backend.reserve(PORTS)
    high = backend.apply(normalize_flows([dict(FLOW, rate_pct=100.0)]))
    backend.start(high, 0.05)
    time.sleep(0.08)
    assert backend.stats(high)["loss_frames"] > 0
    backend.stop(high)
    low = backend.apply(normalize_flows([dict(FLOW, rate_pct=40.0)]))
    backend.start(low, 0.05)
    time.sleep(0.08)
    assert backend.stats(low)["loss_frames"] == 0
