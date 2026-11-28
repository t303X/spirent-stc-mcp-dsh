"""Observe the native layer on a live TestCenter chassis and record evidence.

Only run this inside an approved chassis window: it connects to ``STC_DEVICE``,
reserves two free ports, starts a short low-rate trial, stops it and releases the
ports again.  A successful run writes ``output/native_verification.json``; the
backend then stops returning ``E_NOT_IMPLEMENTED`` for the observed operations.

Usage::

    python scripts/verify_native.py [--chassis 10.132.238.189] [--duration 2]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from spirent_mcp.backends.native_stats import _stream_rows  # noqa: E402
from spirent_mcp.backends.native_support import DIRECTIONAL_EVIDENCE_VERSION, EVIDENCE  # noqa: E402
from spirent_mcp.backends.native_tcl import NativeTclBackend  # noqa: E402
from spirent_mcp.config import CONFIG, verification_path  # noqa: E402
from spirent_mcp.core.errors import MCPError  # noqa: E402
from spirent_mcp.core.safety import allowlisted, validate_locations  # noqa: E402

OUTPUT = verification_path("native_verification.json")


def _record(ops: dict, name: str, status: str, detail) -> None:
    ops[name] = {"status": status, "evidence": detail, "observed_at": time.time()}


def verify(chassis: str, duration_sec: float, locations: list[str] | None = None,
           directional: bool = False) -> dict:
    backend = NativeTclBackend(CONFIG.tclsh, CONFIG.tcl_lib_dir)
    # Verification mode: the whole point is to observe operations the gate would
    # otherwise refuse, so enable every operation for this run only.
    backend.verified = set(EVIDENCE) - {"directional_stats", "directional_burst"}
    ops: dict = {}
    reservation = ""
    traffic = ""
    capture_ports: list[str] = []
    capture_dir = str(CONFIG.output_dir / "verify_captures")
    can_release = True
    try:
        connected = backend.connect(chassis)
        _record(ops, "connect", "passed", connected)
        ports = [port for port in backend.inventory() if not port["reserved_by"]]
        _record(ops, "inventory", "passed", {"free_ports": ports[:4]})
        if len(ports) < 2:
            raise MCPError("E_VERIFY_PORTS", "need two free ports", stage="verify")
        licenses = backend.licenses()
        _record(ops, "licenses", "passed", {"features": licenses[:5]})
        free = {port["location"] for port in ports}
        locations = validate_locations(locations or [port["location"] for port in ports[:2]])
        allowlisted(locations, CONFIG.port_allowlist)
        if len(locations) != 2 or set(locations) - free:
            raise MCPError("E_VERIFY_PORTS", "both selected ports must be free", stage="verify")
        reservation = backend.reserve(locations)
        _record(ops, "reserve", "passed", {"reservation_id": reservation,
                                           "ports": locations})
        flow = {"id": "verify-64B", "tx_port": locations[0],
                "rx_ports": [locations[1]], "frame_size_bytes": 64,
                "rate_pct": 10.0, "src_ip": "198.51.100.1",
                "dst_ip": "198.51.100.2", "ip_ttl": 64}
        traffic = backend.apply([flow])
        _record(ops, "apply", "passed", {"traffic_id": traffic, "flow": flow})
        capture_ports = [locations[1]]
        _record(ops, "capture_start", "passed",
                backend.capture_start(capture_ports))
        can_release = False
        started = backend.start(traffic, duration_sec)
        _record(ops, "start", "passed", started)
        time.sleep(duration_sec + 0.5)
        stats = backend.stats(traffic)
        if not stats["tx_frames"]:
            raise MCPError("E_VERIFY_STATS", "no tx frames observed", stage="verify")
        if not stats.get("per_port"):
            raise MCPError("E_VERIFY_STATS", "per_port counters are missing",
                           stage="verify")
        if stats.get("per_port_unmapped"):
            raise MCPError(
                "E_VERIFY_STATS",
                f"{stats['per_port_unmapped']} result handles could not be mapped "
                "back to a port", stage="verify")
        if not any(row["rx_frames"] for row in stats["per_port"]):
            raise MCPError("E_VERIFY_STATS", "no per-port rx frames observed",
                           stage="verify")
        _record(ops, "stats", "passed", stats)
        stopped = backend.stop(traffic)
        if stopped.get("stopped") != "confirmed":
            raise MCPError(
                "E_VERIFY_STOP",
                f"Generator.State was not observed STOPPED: {stopped}",
                stage="verify", state_changed="unknown")
        _record(ops, "stop", "passed", stopped)
        can_release = True
        captured = backend.capture_stop(capture_ports, capture_dir, "verify")
        capture_ports = []
        missing = [path for path in captured.get("files", [])
                   if not Path(path).exists()]
        if not captured.get("files") or missing:
            raise MCPError("E_VERIFY_CAPTURE",
                           f"capture files are missing: {missing}",
                           stage="verify")
        _record(ops, "capture", "passed", captured)
        burst_size = 16
        can_release = False
        traffic = backend.apply([flow])
        burst_started = backend.start(traffic, 1.0, burst_size=burst_size)
        _record(ops, "burst_start", "passed", burst_started)
        time.sleep(1.5)
        burst_stats = backend.stats(traffic)
        if burst_stats.get("tx_frames") != burst_size:
            raise MCPError(
                "E_VERIFY_BURST",
                f"burst tx_frames={burst_stats.get('tx_frames')} != {burst_size}",
                stage="verify")
        burst_stopped = backend.stop(traffic)
        if burst_stopped.get("stopped") != "confirmed":
            raise MCPError("E_VERIFY_BURST",
                           f"burst stop not confirmed: {burst_stopped}",
                           stage="verify")
        _record(ops, "burst", "passed",
                {"start": burst_started, "stats": burst_stats})
        can_release = True
        if directional:
            can_release = False
            _verify_directional(backend, locations, ops)
            can_release = True
    except (MCPError, OSError) as exc:
        failed = getattr(exc, "code", type(exc).__name__)
        _record(ops, "run", "failed", {"code": failed, "message": str(exc)})
    finally:
        def cleanup(name, action, *args):
            try:
                return True, action(*args)
            except (MCPError, OSError) as exc:
                _record(ops, f"{name}_cleanup", "failed",
                        {"code": getattr(exc, "code", ""), "message": str(exc)})
                return False, None

        if capture_ports:
            cleanup("capture", backend.capture_stop, capture_ports, capture_dir, "verify_cleanup")
        if reservation and not can_release:
            _, receipt = cleanup("stop", backend.panic)
            if receipt is not None:
                can_release = receipt.get("stopped") == "confirmed"
                _record(ops, "emergency_stop", "passed" if can_release else "failed", receipt)
        if reservation and can_release:
            released, _ = cleanup("release", backend.release, reservation)
            if released:
                _record(ops, "release", "passed", {"reservation_id": reservation})
        if can_release:
            cleanup("disconnect", backend.disconnect)
        else:
            _record(ops, "reservation_held", "failed", {
                "ports": locations, "reservation_id": reservation,
                "manual_steps": ["在 TestCenter GUI 停流并确认每个发生器 STOPPED，再释放端口"],
            })
    return {"chassis": chassis, "generated_at": time.time(), "ops": ops}


def _verify_directional(backend: NativeTclBackend, locations: list[str], ops: dict) -> None:
    """Verify single and paired stream paths and calibrate instrument duration."""
    backend.verified.add("directional_stats")
    backend.tx_duration_units_per_second = None
    backend.zero_rx_states.clear()
    flows = [
        {"id": "verify-forward", "tx_port": locations[0], "rx_ports": [locations[1]],
         "frame_size_bytes": 128, "rate_fps": 1000,
         "src_mac": "02:11:22:33:44:01", "dst_mac": "02:11:22:33:44:02"},
        {"id": "verify-reverse", "tx_port": locations[1], "rx_ports": [locations[0]],
         "frame_size_bytes": 128, "rate_fps": 2300,
         "src_mac": "02:11:22:33:44:02", "dst_mac": "02:11:22:33:44:01"},
    ]

    def trial(seconds: float, trial_flows: list[dict]) -> dict:
        traffic = backend.apply(trial_flows)
        started = backend.start(traffic, seconds)
        time.sleep(seconds + 0.5)
        stopped = backend.stop(traffic)
        if stopped.get("stopped") != "confirmed":
            raise MCPError("E_VERIFY_STOP", "directional STOPPED was not confirmed",
                           stage="directional_stats")
        stats = backend.stats(traffic)
        return {"seconds": seconds, "start": started, "stop": stopped, "stats": stats}

    single = trial(2.0, flows[:1])
    proofs = [trial(seconds, flows) for seconds in (2.0, 5.0)]
    ratios = []
    for proof, expected_flows in [(single, flows[:1]), *((proof, flows) for proof in proofs)]:
        seconds = proof["seconds"]
        rows = proof["stats"].get("per_flow")
        if rows is None or len(rows) != len(expected_flows):
            raise MCPError("E_VERIFY_DIRECTION_MAPPING",
                           f"stream data could not be mapped: {proof['stats']}",
                           stage="directional_stats")
        for row, flow in zip(rows, expected_flows, strict=True):
            expected = flow["rate_fps"] * seconds
            if (row["tx_port"] != flow["tx_port"] or row["rx_port"] != flow["rx_ports"][0]
                    or not math.isclose(row["tx_frames"], expected, rel_tol=0.02)
                    or row["rx_frames"] != row["tx_frames"] or row["duplicate_frames"]
                    or row["wrong_port_sig_frames"]):
                raise MCPError("E_VERIFY_DIRECTION_MAPPING",
                               f"directional counts do not match the physical paths: {rows}",
                               stage="directional_stats")
            ratios.append(row["tx_duration_raw"] / seconds)
    candidates = [unit for unit in (1, 1000, 1000000, 1000000000)
                  if all(math.isclose(ratio, unit, rel_tol=0.02) for ratio in ratios)]
    if len(candidates) != 1:
        raise MCPError("E_VERIFY_DURATION_UNIT",
                       f"independent 2s/5s hardware durations gave inconsistent units: {ratios}",
                       stage="directional_stats")

    # Re-map genuine direct-cable receipts against a controlled wrong expectation.
    negative = [dict(flows[0], rx_ports=[locations[0]]), flows[1]]
    proof = proofs[0]
    raw = proof["stats"]["directional_evidence"]
    state = raw.get("rx_result_state") if isinstance(raw, dict) else None
    if not state or raw.get("rx_pages") not in (0, 1):
        raise MCPError("E_VERIFY_ZERO_RX", f"no complete RX subscription state: {raw}",
                       stage="directional_stats")
    rows, _ = _stream_rows(
        ["\t".join(row) for row in raw["rows"]], negative,
        float(candidates[0]), {state})
    if (not rows or rows[0]["rx_frames"] != 0
            or rows[0]["wrong_port_sig_frames"] != rows[0]["tx_frames"]
            or rows[1]["rx_frames"] != rows[1]["tx_frames"]):
        raise MCPError("E_VERIFY_ZERO_RX", f"zero and positive RX controls did not separate: {raw}",
                       stage="directional_stats")
    raw_single = single["stats"]["directional_evidence"]
    single_state = raw_single.get("rx_result_state")
    single_rows, _ = _stream_rows(
        ["\t".join(row) for row in raw_single["rows"]], negative[:1],
        float(candidates[0]), {single_state})
    if (not single_rows or single_rows[0]["rx_frames"] != 0
            or single_rows[0]["wrong_port_sig_frames"] != single_rows[0]["tx_frames"]):
        raise MCPError("E_VERIFY_ZERO_RX", f"single RX control did not separate: {raw_single}",
                       stage="directional_stats")
    _record(ops, "directional_stats", "passed", {
        "version": DIRECTIONAL_EVIDENCE_VERSION,
        "tx_duration_units_per_second": candidates[0],
        "zero_rx_states": sorted({state, single_state}),
        "single_trial": single,
        "single_wrong_port_control": {"expected_paths": negative[:1], "per_flow": single_rows},
        "calibration_trials": proofs,
        "wrong_port_control": {"expected_paths": negative, "per_flow": rows},
    })
    backend.verified.add("directional_burst")
    backend.tx_duration_units_per_second = float(candidates[0])
    backend.zero_rx_states.update({state, single_state})
    burst_flows = [dict(flow, rate_fps=16_000) for flow in flows]
    traffic = backend.apply(burst_flows)
    started = backend.start(traffic, 1.0, burst_size=16)
    time.sleep(0.5)
    stopped = backend.stop(traffic)
    stats = backend.stats(traffic)
    if (stopped.get("stopped") != "confirmed"
            or not stats["per_flow"]
            or any(row["tx_frames"] != 16 or row["rx_frames"] != 16
                   for row in stats["per_flow"])):
        raise MCPError("E_VERIFY_DIRECTIONAL_BURST",
                       f"expected 16 test frames on both directions: {stats}",
                       stage="directional_burst")
    _record(ops, "directional_burst", "passed", {"start": started, "stop": stopped, "stats": stats})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chassis", default=CONFIG.chassis)
    parser.add_argument("--duration", type=float, default=2.0)
    parser.add_argument("--tx", help="authorized first port in slot/port/index form")
    parser.add_argument("--rx", help="authorized second port, connected directly to --tx")
    parser.add_argument("--directional", action="store_true",
                        help="verify single and reciprocal evidence on two selected direct ports")
    args = parser.parse_args()
    if bool(args.tx) != bool(args.rx) or (args.directional and not args.tx):
        parser.error("--tx and --rx are required together, and for --directional")
    result = verify(args.chassis, args.duration,
                    [args.tx, args.rx] if args.tx else None, args.directional)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    passed = sorted(name for name, info in result["ops"].items()
                    if info["status"] == "passed")
    print(f"verification written to {OUTPUT}")
    print(f"passed: {', '.join(passed) or 'none'}")
    for name, info in result["ops"].items():
        if info["status"] != "passed":
            print(f"failed: {name}: {info['evidence']}")
    directional_ops = {"directional_stats", "directional_burst"}
    required = set(EVIDENCE) if args.directional else set(EVIDENCE) - directional_ops
    failed = any(entry["status"] != "passed" for entry in result["ops"].values())
    return 0 if required <= set(passed) and not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
