"""Native backend tests with a stub bridge; no chassis and no tclsh needed."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from spirent_mcp.backends.native_tcl import NativeTclBackend
from spirent_mcp.config import CONFIG
from spirent_mcp.core.errors import MCPError
from spirent_mcp.core.tcl import tcl_value

FLOW = {"id": "f1", "tx_port": "1/1/1", "rx_ports": ["1/1/2"],
        "frame_size_bytes": 64, "rate_pct": 100.0}


class StubBridge:
    """Stands in for TclBridge and replays canned replies."""

    def __init__(self, outputs=()):
        self.outputs = list(outputs)
        self.scripts: list[str] = []

    def start(self):
        return None

    def eval(self, script: str, timeout: float = 30.0) -> str:
        self.scripts.append(script)
        return self.outputs.pop(0) if self.outputs else "OK"

    def close(self):
        return None

    def kill(self):
        return None


def make_backend(tmp_path: Path, ops=(), outputs=()):
    tclsh = tmp_path / "tclsh.exe"
    tclsh.write_text("", encoding="utf-8")
    lib = tmp_path / "lib"
    lib.mkdir()
    verification = tmp_path / "native_verification.json"
    if ops:
        payload = {"ops": {op: {"status": "passed"} for op in ops}}
        verification.write_text(json.dumps(payload), encoding="utf-8")
    backend = NativeTclBackend(str(tclsh), str(lib), verification_file=verification)
    backend.bridge = StubBridge(outputs)
    backend.chassis = "10.0.0.1"
    backend.connected = True
    return backend


@pytest.mark.parametrize("op,call", [
    ("inventory", lambda b: b.inventory()),
    ("licenses", lambda b: b.licenses()),
    ("reserve", lambda b: b.reserve(["1/1/1"])),
    ("release", lambda b: b.release("resv-x")),
    ("apply", lambda b: b.apply([FLOW])),
    ("start", lambda b: b.start("traffic-x", 1.0)),
    ("stop", lambda b: b.stop("traffic-x")),
    ("stats", lambda b: b.stats("traffic-x")),
])
def test_unverified_operation_is_not_implemented(tmp_path, op, call):
    backend = make_backend(tmp_path)
    with pytest.raises(MCPError) as excinfo:
        call(backend)
    assert excinfo.value.code == "E_NOT_IMPLEMENTED"
    assert "verify_native.py" in excinfo.value.message


def test_inventory_parses_reservation_owner(tmp_path):
    backend = make_backend(tmp_path, ops=("inventory",),
                           outputs=["1/1/1\t\n1/1/2\tother\n"])
    assert backend.inventory() == [
        {"location": "1/1/1", "reserved_by": None, "link": "unknown"},
        {"location": "1/1/2", "reserved_by": "other", "link": "unknown"},
    ]


def test_reserve_renders_csp_list_and_force_flag(tmp_path):
    backend = make_backend(tmp_path, ops=("reserve",), outputs=["OK"])
    resv_id = backend.reserve(["1/1/1", "1/1/2"], force=True)
    assert resv_id.startswith("resv-")
    assert backend.reservations[resv_id] == ["1/1/1", "1/1/2"]
    script = backend.bridge.scripts[-1]
    assert 'set ::mcp_csps [list "10.0.0.1/1/1/1" "10.0.0.1/1/1/2"]' in script
    assert "set ::mcp_force TRUE" in script


def test_apply_start_stats_stop_round_trip(tmp_path):
    backend = make_backend(
        tmp_path, ops=("reserve", "apply", "start", "stats", "stop"),
        outputs=["OK", "OK", "RUNNING,",
                 "1000\t990\tSTOPPED,\t123.456\t110\t150\t7.5\t5\t12",
                 "STOPPED,"])
    backend.reserve(["1/1/1", "1/1/2"])
    traffic_id = backend.apply([FLOW])
    assert traffic_id.startswith("traffic-")
    assert backend.start(traffic_id, 1.0)["status"] == "RUNNING"
    stats = backend.stats(traffic_id)
    assert (stats["tx_frames"], stats["rx_frames"]) == (1000, 990)
    assert (stats["loss_frames"], stats["loss_pct"]) == (10, 1.0)
    assert stats["generator_state"] == "STOPPED"
    assert (stats["latency_avg_us"], stats["latency_min_us"],
            stats["latency_max_us"]) == (123.456, 110.0, 150.0)
    assert (stats["jitter_avg_us"], stats["jitter_min_us"],
            stats["jitter_max_us"]) == (7.5, 5.0, 12.0)
    assert stats["per_flow"] is None
    assert stats["source"] == "native"
    assert backend.stop(traffic_id)["stopped"] == "confirmed"


def test_stop_unconfirmed_keeps_running_and_manual_steps(tmp_path):
    backend = make_backend(tmp_path, ops=("apply", "start", "stop"),
                           outputs=["OK", "RUNNING,", "RUNNING,"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW])
    backend.start(traffic_id, 1.0)
    result = backend.stop(traffic_id)
    assert result["stopped"] == "unconfirmed"
    assert result["manual_steps"]
    assert backend.traffics[traffic_id]["status"] == "RUNNING"


def test_apply_rejects_unreserved_port(tmp_path):
    backend = make_backend(tmp_path, ops=("apply",))
    with pytest.raises(MCPError) as excinfo:
        backend.apply([FLOW])
    assert excinfo.value.code == "E_PORT_NOT_RESERVED"


def test_panic_default_keeps_ports_and_reports_unconfirmed(tmp_path):
    backend = make_backend(tmp_path, outputs=["unconfirmed\tGenerator.State=RUNNING"])
    backend.reservations["resv-x"] = ["1/1/1"]
    result = backend.panic()
    assert result["stopped"] == "unconfirmed"
    assert result["ports_released"] is False
    assert result["released_ports"] == []
    assert result["manual_steps"]
    assert backend.reservations


def test_panic_release_reports_ports_only_when_observed(tmp_path):
    backend = make_backend(
        tmp_path, ops=("panic",),
        outputs=["confirmed\tTRUE\tGenerator.State=STOPPED; released 2 CSPs"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    result = backend.panic(release_ports=True)
    assert result["stopped"] == "confirmed"
    assert result["ports_released"] is True
    assert result["released_ports"] == ["1/1/1", "1/1/2"]
    assert not backend.reservations
    script = backend.bridge.scripts[-1]
    assert "set ::mcp_release_ports TRUE" in script
    assert 'set ::mcp_csps [list "10.0.0.1/1/1/1" "10.0.0.1/1/1/2"]' in script


def test_panic_keeps_ports_when_release_fails(tmp_path):
    backend = make_backend(
        tmp_path, ops=("panic",),
        outputs=["confirmed\tFALSE\tGenerator.State=STOPPED; release failed"])
    backend.reservations["resv-x"] = ["1/1/1"]
    result = backend.panic(release_ports=True)
    assert result["ports_released"] is False
    assert result["released_ports"] == []
    assert backend.reservations


def test_stop_observes_state_every_time(tmp_path):
    backend = make_backend(tmp_path, ops=("apply", "start", "stop"),
                           outputs=["OK", "RUNNING,", "STOPPED,", "RUNNING,"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW])
    backend.start(traffic_id, 1.0)
    assert backend.stop(traffic_id)["stopped"] == "confirmed"
    second = backend.stop(traffic_id)
    assert second["stopped"] == "unconfirmed"
    assert backend.traffics[traffic_id]["status"] == "RUNNING"


def test_start_requires_observed_running_state(tmp_path):
    backend = make_backend(tmp_path, ops=("apply", "start"),
                           outputs=["OK", "PENDING_START,"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW])
    with pytest.raises(MCPError) as excinfo:
        backend.start(traffic_id, 1.0)
    assert excinfo.value.code == "E_TRAFFIC_STATE"


def test_stats_zero_tx_has_no_loss_pct(tmp_path):
    backend = make_backend(tmp_path, ops=("apply", "start", "stats"),
                           outputs=["OK", "RUNNING,", "0\t0\tSTOPPED,"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW])
    backend.start(traffic_id, 1.0)
    stats = backend.stats(traffic_id)
    assert (stats["tx_frames"], stats["rx_frames"]) == (0, 0)
    assert stats["loss_frames"] == 0
    assert stats["loss_pct"] is None
    assert stats["per_flow"] is None
    assert stats["latency_avg_us"] is None


def test_native_multi_flow_requires_directional_verification(tmp_path):
    second = dict(FLOW, id="f2")
    backend = make_backend(tmp_path, ops=("apply", "start", "stats"),
                           outputs=["OK", "RUNNING,", "1000\t990\tSTOPPED,"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    with pytest.raises(MCPError, match="directional_stats"):
        backend.apply([FLOW, second])
    assert not backend.bridge.scripts


def test_stats_resolves_equal_stream_indexes_and_requires_evidence_for_missing_rx(tmp_path):
    reverse = dict(FLOW, id="f2", tx_port="1/1/2", rx_ports=["1/1/1"])
    lines = [
        "3000\t2000\tSTOPPED,STOPPED",
        "T\t0\t0\t131072\t1000",
        "T\t1\t0\t196608\t2000",
        "R\t1\t0\t196608\t1/1/1\t2000\t0\t20\t10\t30",
        "A\t1/1/1\t2000",
        "A\t1/1/2\t0",
        "D\t1/1/1\t1000000\t1000",
        "D\t1/1/2\t1000000\t2000",
        "E\t1\tTEST_RESULT_READY",
    ]
    result = "\n".join(lines)
    backend = make_backend(tmp_path, ops=("apply", "start", "stats"),
                           outputs=["OK", "RUNNING,RUNNING", result, result])
    backend.verified.add("directional_stats")
    backend.tx_duration_units_per_second = 1_000_000
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW, reverse])
    backend.start(traffic_id, 1.0)
    assert backend.stats(traffic_id)["per_flow"] is None
    backend.zero_rx_states.add("TEST_RESULT_READY")
    forward, reverse = backend.stats(traffic_id)["per_flow"]
    assert (forward["rx_frames"], reverse["rx_frames"]) == (0, 2000)
    assert (forward["tx_fps"], reverse["rx_fps"]) == (1000, 2000)


def test_stats_parses_per_port_lines(tmp_path):
    backend = make_backend(
        tmp_path, ops=("apply", "start", "stats"),
        outputs=["OK", "RUNNING,",
                 "1000\t990\tSTOPPED,\nU\t2\n"
                 "P\t1/1/1\t1000\t0\nP\t1/1/2\t\t990\n"
                 "P\t1/1/3\t-1\tinvalid\nP\t1/1/4\t12\t"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW])
    backend.start(traffic_id, 1.0)
    stats = backend.stats(traffic_id)
    assert stats["per_port"] == [
        {"port": "1/1/1", "tx_frames": 1000, "rx_frames": 0},
        {"port": "1/1/2", "tx_frames": None, "rx_frames": 990},
        {"port": "1/1/3", "tx_frames": None, "rx_frames": None},
        {"port": "1/1/4", "tx_frames": 12, "rx_frames": None}]
    assert stats["per_port_level"] == "port"
    assert stats["per_port_unmapped"] == 2


def test_stats_tcl_preserves_unknown_and_zero_port_counts():
    tkinter = pytest.importorskip("tkinter")
    tcl = tkinter.Tcl()
    script = Path(__file__).resolve().parents[1] / (
        "src/spirent_mcp/backends/tcl_scripts/stats.tcl"
    )
    block = script.read_text(encoding="utf-8").split("# Per-port counters:", 1)[1]
    block = block.split("set ::mcp_head", 1)[0]
    tcl.eval(r"""
        set ::mcp_locations {1/1/1 1/1/2 1/1/3 1/1/4}
        set ::mcp_directional 0
        set ::mcp_anads anads
        set ::mcp_gends gends
        array set ::mcp_an_loc {ana1 1/1/1 ana2 1/1/2}
        array set ::mcp_gen_loc {gen2 1/1/2 gen3 1/1/3}
        namespace eval stc {}
        proc stc::get {handle field} {
            switch -- "$handle,$field" {
                anads,-ResultHandleList { return {a1 a2 a2_missing} }
                gends,-ResultHandleList { return {g2 g3} }
                a1,-resultchild-Sources { return ana1 }
                a2,-resultchild-Sources -
                a2_missing,-resultchild-Sources { return ana2 }
                g2,-resultchild-Sources { return gen2 }
                g3,-resultchild-Sources { return gen3 }
                a1,-TotalFrameCount { return 0 }
                a2,-TotalFrameCount { return 42 }
                g2,-GeneratorFrameCount { return 21 }
                g3,-GeneratorFrameCount { return -1 }
                default { error "missing result attribute" }
            }
        }
    """)
    tcl.eval("# Per-port counters:" + block)
    assert tcl.splitlist(tcl.eval("set ::mcp_pp_lines")) == (
        "P\t1/1/1\t\t0", "P\t1/1/2\t21\t", "P\t1/1/3\t\t", "P\t1/1/4\t\t",
    )


def test_tcl_rows_are_parsed_by_real_tclsh(tmp_path):
    """The rendered flow rows must survive a real Tcl ``lassign``."""
    tclsh = Path(CONFIG.tclsh)
    if not tclsh.exists():
        pytest.skip("tclsh is not installed")
    rows = [["sb_1", 0, 64, "rate_pct", 10.0, "00:00:20:00:00:00",
             "FF:FF:FF:FF:FF:FF", "", "198.51.100.1", "198.51.100.2", 64]]
    script = tmp_path / "rows.tcl"
    script.write_text(
        f"set ::rows {tcl_value(rows)}\n"
        "foreach row $::rows {\n"
        "    lassign $row name txidx size rate_key rate_value rest\n"
        "    puts \"$name|$txidx|$size|$rate_key|$rate_value\"\n"
        "}\n", encoding="utf-8")
    completed = subprocess.run(
        [str(tclsh), str(script)], capture_output=True, text=True, timeout=30,
        encoding="utf-8", errors="replace")
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "sb_1|0|64|rate_pct|10.0"


def test_apply_renders_ipv4_header(tmp_path):
    backend = make_backend(tmp_path, ops=("apply",), outputs=["OK"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    flow = dict(FLOW, src_ip="198.51.100.1", dst_ip="198.51.100.2", ip_ttl=64)
    backend.apply([flow])
    script = backend.bridge.scripts[-1]
    assert "stc::create ipv4:IPv4 -under $sb" in script
    assert "198.51.100.1" in script
    assert "198.51.100.2" in script


def test_tcl_value_renders_nested_lists():
    assert tcl_value([["a", 1], ["b", 2]]) == '[list [list "a" 1] [list "b" 2]]'
    assert tcl_value([]) == "[list]"


def test_apply_renders_flow_rows_as_tcl_lists(tmp_path):
    backend = make_backend(tmp_path, ops=("apply",), outputs=["OK"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    backend.apply([FLOW])
    script = backend.bridge.scripts[-1]
    assert "set ::mcp_flows [list [list " in script
    assert "['" not in script


def test_start_renders_burst_config(tmp_path):
    backend = make_backend(tmp_path, ops=("apply", "start", "burst"),
                           outputs=["OK", "STOPPED,"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW])

    result = backend.start(traffic_id, 1.0, burst_size=10)

    assert result["burst_size"] == 10
    assert result["status"] == "BURST"
    script = backend.bridge.scripts[-1]
    assert "set ::mcp_burst 10" in script
    assert "-DurationMode BURSTS" in script
    assert "-BurstSize $::mcp_burst" in script


def test_start_burst_requires_its_own_verification(tmp_path):
    backend = make_backend(tmp_path, ops=("apply", "start"),
                           outputs=["OK", "RUNNING,"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW])

    with pytest.raises(MCPError) as excinfo:
        backend.start(traffic_id, 1.0, burst_size=10)

    assert excinfo.value.code == "E_NOT_IMPLEMENTED"
    assert "burst" in excinfo.value.message


def test_start_renders_seconds_config_without_burst(tmp_path):
    backend = make_backend(tmp_path, ops=("apply", "start"),
                           outputs=["OK", "RUNNING,"])
    backend.reservations["resv-x"] = ["1/1/1", "1/1/2"]
    traffic_id = backend.apply([FLOW])

    backend.start(traffic_id, 2.5)

    script = backend.bridge.scripts[-1]
    assert "-DurationMode SECONDS" in script
    assert "set ::mcp_burst 10" not in script
