"""Record TestCenter 5.18 HLTAPI observations during an authorized chassis window."""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLKIT = Path(__file__).resolve().parents[1]
for path in (TOOLKIT.parent / "src", TOOLKIT / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from stc_toolkit import gate  # noqa: E402
from stc_toolkit.hlt_benchmark import (  # noqa: E402
    READBACK_REVISION as BENCHMARK_READBACK_REVISION,
)
from stc_toolkit.hlt_benchmark import (  # noqa: E402
    RECIPE as BENCHMARK_RECIPE,
)
from stc_toolkit.hlt_benchmark import RESULT_FIELDS, SETUPS, benchmark_readback_valid  # noqa: E402
from stc_toolkit.hlt_caching import RECIPE as CACHING_RECIPE  # noqa: E402
from stc_toolkit.hlt_caching import caching_readback_valid  # noqa: E402
from stc_toolkit.hlt_dhcp import READBACK_REVISION, RESULTS_RELATIONS  # noqa: E402
from stc_toolkit.hlt_forwarding import RECIPE as FORWARDING_RECIPE  # noqa: E402
from stc_toolkit.hlt_forwarding import forwarding_readback_valid  # noqa: E402
from stc_toolkit.hlt_learning_rate import RECIPE as LEARNING_RECIPE  # noqa: E402
from stc_toolkit.hlt_learning_rate import learning_rate_readback_valid  # noqa: E402
from stc_toolkit.hlt_load_matrix import FRAME_LOSS, LATENCY, LATENCY_SCALE_US  # noqa: E402
from stc_toolkit.hltapi import HltSession, traffic_profile  # noqa: E402

from spirent_mcp.core.errors import MCPError  # noqa: E402


def _mapping(values: list[str]) -> dict[str, str]:
    """Parse explicit site mappings without deriving one port form from another."""
    mapped = {}
    for value in values:
        location, separator, name = value.partition("=")
        if not separator or not name or location in mapped:
            raise ValueError(f"expected unique location=value pair, received {value!r}")
        mapped[location] = name
    return mapped


def _config(path: Path) -> dict[str, Any]:
    attrs = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(attrs, dict):
        raise ValueError(f"{path} must contain an object")
    return attrs


def _wait(step: Any, field: str, value: Any, seconds: float) -> dict[str, Any]:
    deadline = time.monotonic() + seconds
    while True:
        raw = step()
        if raw.get(field) == value:
            return raw
        if time.monotonic() >= deadline:
            raise ValueError(f"{field} did not reach {value!r}; last receipt {raw!r}")
        time.sleep(0.5)


def _record(chassis: str, recipe: str, evidence: dict[str, Any]) -> None:
    filename = gate.verification_path()
    record = gate.load_metadata(filename)
    record.setdefault("schema_version", gate.SCHEMA_VERSION)
    recipes = record.setdefault("ops", {})
    group = recipes.setdefault(_gate_name(recipe), {"status": "passed", "sites": {}})
    group["status"] = "passed"
    group["sites"][chassis] = evidence
    filename.parent.mkdir(parents=True, exist_ok=True)
    temporary = filename.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(filename)
    print(f"Verified {recipe} on {chassis}; wrote {filename}")


def _gate_name(recipe: str) -> str:
    return "hlt_" + recipe.replace(":", "_", 1)


def _stop_benchmark(session: HltSession, observations: dict[str, Any]) -> None:
    for name, step in (("sequencer_stop", session.benchmark_stop_sequence),
                       ("sequencer_idle", lambda: _wait(session.benchmark_state, "idle", True, 60)),
                       ("generators_stop", session.benchmark_stop_generators),
                       ("generators_stopped",
                        lambda: _wait(session.benchmark_stopped, "stopped", True, 10))):
        try:
            observations[name] = step()
        except MCPError as exc:
            observations[name] = exc.envelope()
            if name not in {"sequencer_stop", "generators_stop"}:
                raise
    if any(observations[name].get("ok") is False for name in ("sequencer_stop", "generators_stop")):
        raise ValueError("a scoped stop command returned an error despite the final stop readback")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chassis", required=True)
    parser.add_argument("--recipe", required=True,
                        help="traffic, bgp, ospf, dhcpv4, bgp_traffic, ospf_traffic, "
                             + ", ".join((*SETUPS, CACHING_RECIPE, LEARNING_RECIPE,
                                          FORWARDING_RECIPE)) + " or vendor:<name>")
    parser.add_argument("--port", action="append", required=True, metavar="LOCATION=HLT_ADDRESS")
    parser.add_argument("--location", action="append", required=True, metavar="LOCATION=READBACK")
    config = parser.add_mutually_exclusive_group(required=True)
    config.add_argument("--config", type=Path, help="JSON built-in traffic or protocol options")
    config.add_argument("--protocol-params", type=Path, help="JSON installed vendor recipe inputs")
    parser.add_argument("--reverse-config", type=Path,
                        help="traffic option snapshot for the reverse stream")
    parser.add_argument("--traffic-config", type=Path,
                        help="fixed traffic options for bgp_traffic/ospf_traffic")
    parser.add_argument("--protocol-port", help="protocol port from --port in a combined recipe")
    parser.add_argument("--modified-rate-percent", type=float,
                        help="second percentage load for in-session throughput search validation")
    parser.add_argument("--state-field", help="observed BGP/OSPF router state field")
    parser.add_argument("--ready", help="observed established/full value")
    parser.add_argument("--stopped", help="observed admin-stopped value")
    parser.add_argument("--dhcp-results-relation", choices=RESULTS_RELATIONS,
                        help="DHCPv4BlockConfig relation observed to its live block results")
    parser.add_argument("--dhcp-idle-state", help="observed DHCPv4BlockConfig.BlockState when idle")
    parser.add_argument("--throughput-column", action="append", metavar="FIELD=OBSERVED_COLUMN",
                        help="verified data columns: " + ", ".join(RESULT_FIELDS)
                        + "; throughput_pct is percent line rate and rx_frames is expected RX only")
    parser.add_argument("--throughput-trial-base", type=int, choices=(0, 1),
                        help="observed numbering base of the trial column")
    parser.add_argument("--benchmark-column", action="append", metavar="FIELD=OBSERVED_COLUMN",
                        help="observed column for frame-loss or latency matrix")
    parser.add_argument("--benchmark-trial-base", type=int, choices=(0, 1))
    parser.add_argument("--offered-tolerance-pp", type=float,
                        help="site-measured load accuracy in percentage points for matrix recipes")
    parser.add_argument("--latency-unit", choices=LATENCY_SCALE_US,
                        help="observed latency column unit for the vendor latency matrix")
    parser.add_argument("--frame-loss-completes-failed", action="store_true",
                        help="require a complete matrix ending FAILED due only to measured loss")
    parser.add_argument("--caching-readback", type=Path,
                        help="observed RFC2889 caching result columns and role/age contract")
    parser.add_argument("--learning-rate-readback", type=Path,
                        help="observed RFC2889 MAC learning rate result columns and role contract")
    parser.add_argument("--forwarding-readback", type=Path,
                        help="observed mesh aggregate columns, link states and duration unit")
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()

    session = HltSession(verify=False)
    observations: dict[str, Any] = {}
    readback = None
    profiles: list[str] = []
    error = None
    combined = args.recipe in {"bgp_traffic", "ospf_traffic"}
    vendor = args.recipe.startswith("vendor:")
    is_dhcp = args.recipe == "dhcpv4"
    is_caching = args.recipe == CACHING_RECIPE
    is_learning = args.recipe == LEARNING_RECIPE
    is_forwarding = args.recipe == FORWARDING_RECIPE
    is_benchmark = args.recipe in SETUPS
    is_matrix = is_benchmark and args.recipe != BENCHMARK_RECIPE
    is_sequence = is_benchmark or is_caching or is_learning or is_forwarding
    is_traffic = args.recipe == "traffic" or combined
    is_protocol = args.recipe in {"bgp", "ospf"} or combined or vendor
    protocol_port = None
    try:
        ports = _mapping(args.port)
        expected_locations = _mapping(args.location)
        if ports.keys() != expected_locations.keys():
            raise ValueError("--location must cover every requested --port")
        if not (is_traffic or is_protocol or is_dhcp or is_sequence):
            raise ValueError(f"unknown recipe {args.recipe!r}")
        if vendor != (args.protocol_params is not None):
            raise ValueError("provide --protocol-params for vendor recipes; use --config otherwise")
        attrs = _config(args.protocol_params if vendor else args.config)
        for supplied, matched in ((args.caching_readback, is_caching),
                                  (args.learning_rate_readback, is_learning),
                                  (args.forwarding_readback, is_forwarding)):
            if supplied is not None and not matched:
                raise ValueError("the provided readback option does not match the RFC2889 recipe")
        if is_caching or is_learning:
            if (len(ports) != 3 or attrs.keys() != {"settings"}
                    or not isinstance(attrs["settings"], dict)
                    or any((args.state_field, args.ready, args.stopped, args.reverse_config))):
                raise ValueError("the address benchmark uses ports in test/learning/monitor order"
                                 " and --config with settings only")
            path = args.caching_readback if is_caching else args.learning_rate_readback
            validate = caching_readback_valid if is_caching else learning_rate_readback_valid
            if path is not None:
                readback = _config(path)
                if not validate(readback):
                    raise ValueError("address benchmark readback does not match its site contract")
        if is_forwarding:
            if (len(ports) < 3 or attrs.keys() != {"mac_addresses", "settings"}
                    or not isinstance(attrs["settings"], dict)
                    or args.forwarding_readback is None):
                raise ValueError("forwarding uses at least three ports, --config with settings "
                                 "and mac_addresses, and --forwarding-readback")
            readback = _config(args.forwarding_readback)
            if not forwarding_readback_valid(readback):
                raise ValueError("forwarding readback does not satisfy the site evidence contract")
            settings = attrs["settings"]
            loads, frames = settings.get("LoadList"), settings.get("FrameSizeList")
            if (not isinstance(loads, list) or not loads or not isinstance(frames, list)
                    or not frames or type(loads[0]) not in (int, float) or not 0 < loads[0] < 100
                    or not readback["single_load"] and len(loads) < 2
                    or not readback["single_trial"] and (
                        type(settings.get("NumOfTrials")) is not int
                        or settings["NumOfTrials"] < 2)):
                raise ValueError("use an interior first load; qualify at least two points/trials "
                                 "whenever the corresponding column is supplied")
        matrix_flags = (args.benchmark_column, args.benchmark_trial_base,
                        args.offered_tolerance_pp, args.latency_unit)
        if not is_matrix and (any(value is not None for value in matrix_flags)
                              or args.frame_loss_completes_failed):
            raise ValueError("benchmark matrix readback options require frame-loss or latency")
        if args.recipe != BENCHMARK_RECIPE and (
                args.throughput_column is not None or args.throughput_trial_base is not None):
            raise ValueError(f"throughput column options require --recipe {BENCHMARK_RECIPE}")
        if args.recipe != LATENCY and args.latency_unit is not None:
            raise ValueError("--latency-unit requires the vendor latency recipe")
        if args.recipe != FRAME_LOSS and args.frame_loss_completes_failed:
            raise ValueError("--frame-loss-completes-failed requires vendor frame loss")
        if is_benchmark:
            if (attrs.keys() != {"traffic", "settings"}
                    or not all(isinstance(attrs[key], dict) for key in ("traffic", "settings"))):
                raise ValueError("benchmark --config requires traffic and settings objects")
            if len(ports) != 2:
                raise ValueError("give exactly two --port mappings in TX then RX order")
            if any((args.state_field, args.ready, args.stopped, args.reverse_config)):
                raise ValueError("benchmark uses fixed sequencer state readback and one direction")
            if args.throughput_column is not None or args.throughput_trial_base is not None:
                readback = {"revision": BENCHMARK_READBACK_REVISION,
                            "trial_base": args.throughput_trial_base,
                            "columns": _mapping(args.throughput_column or []),
                            "throughput_unit": "percent_line_rate",
                            "rx_scope": "expected_rx_port"}
            if is_matrix and (any(value is not None for value in matrix_flags)
                              or args.frame_loss_completes_failed):
                readback = {"revision": BENCHMARK_READBACK_REVISION,
                            "trial_base": args.benchmark_trial_base,
                            "columns": _mapping(args.benchmark_column or []),
                            "load_unit": "percent_line_rate", "rx_scope": "expected_rx_port",
                            "offered_tolerance_pp": args.offered_tolerance_pp}
                if args.recipe == LATENCY:
                    readback["latency_unit"] = args.latency_unit
                elif args.recipe == FRAME_LOSS:
                    readback["complete_test_states"] = (
                        ["PASSED", "FAILED"] if args.frame_loss_completes_failed else ["PASSED"])
            if readback is not None:
                if not benchmark_readback_valid(readback, args.recipe):
                    raise ValueError("give all observed benchmark columns, units and trial base")
                frames = attrs["settings"].get("FrameSizeList")
                loads = attrs["settings"].get("LoadList")
                if (not isinstance(frames, list) or len(frames) < 2
                        or type(attrs["settings"].get("NumOfTrials")) is not int
                        or attrs["settings"]["NumOfTrials"] < 2):
                    raise ValueError("qualification needs at least two frame sizes and two trials")
                if is_matrix and (not isinstance(loads, list) or len(loads) < 2):
                    raise ValueError("matrix qualification needs at least two load points")
        if is_dhcp:
            if (not args.dhcp_results_relation or not args.dhcp_idle_state
                    or any((args.state_field, args.ready, args.stopped, args.reverse_config))):
                raise ValueError("use --dhcp-results-relation and --dhcp-idle-state for DHCPv4")
            if attrs.keys() != {"mac_addr", "num_sessions", "request_rate", "release_rate"}:
                raise ValueError("DHCPv4 --config requires mac_addr, num_sessions, "
                                 "request_rate and release_rate")
            readback = {"revision": READBACK_REVISION,
                        "results_relation": args.dhcp_results_relation,
                        "idle_state": args.dhcp_idle_state}
        elif args.dhcp_results_relation or args.dhcp_idle_state:
            raise ValueError("DHCP readback options require --recipe dhcpv4")
        if is_protocol:
            states = (args.state_field, args.ready, args.stopped)
            if args.reverse_config or (vendor and args.state_field):
                raise ValueError("reverse traffic or vendor state field override is unavailable")
            if not vendor and not all(states):
                raise ValueError("provide --state-field, --ready and --stopped for protocol tests")
            if not vendor:
                if args.ready == args.stopped:
                    raise ValueError("ready and stopped values must differ")
                readback = {"field": args.state_field, "ready": args.ready, "stopped": args.stopped}
            elif args.ready or args.stopped:
                readback = {"ready": args.ready, "stopped": args.stopped}
            protocol_port = args.protocol_port if combined else next(iter(ports))
            if protocol_port not in ports:
                raise ValueError("--protocol-port must match a port supplied by --port")
        if (combined and args.traffic_config is None or not combined and any(
                value is not None for value in (args.traffic_config, args.protocol_port,
                                                args.modified_rate_percent))):
            raise ValueError("--traffic-config and --protocol-port specify the combined recipe")
        traffic_attrs = _config(args.traffic_config) if combined else attrs
        modified_rate = args.modified_rate_percent
        if modified_rate is not None and (
                "rate_percent" not in traffic_attrs or not 0 < modified_rate <= 100
                or modified_rate == traffic_attrs["rate_percent"]):
            raise ValueError("rate modification requires a different explicit percentage load")
        observations["connect"] = session.connect(
            args.chassis, list(ports), args.recipe, port_map=ports, readback=readback,
            vendor_params=attrs if vendor else None)
        if session.locations != expected_locations:
            raise ValueError(f"mapped Port.Location mismatch: observed {session.locations!r}")
        if not session.version_stc.startswith("5.18"):
            raise ValueError(f"expected TestCenter 5.18; observed {session.version_stc}")
        if is_sequence:
            def configure(current: HltSession) -> dict[str, Any]:
                if is_caching:
                    return current.caching_config(*ports, attrs["settings"])
                if is_learning:
                    return current.learning_rate_config(*ports, attrs["settings"])
                if is_forwarding:
                    return current.forwarding_config(list(ports), **attrs)
                return current.benchmark_config(*ports, attrs["traffic"], attrs["settings"])

            observations["benchmark_config"] = configure(session)
            observations["benchmark_start"] = session.benchmark_start()
            observations["benchmark_completed"] = _wait(
                lambda: session.benchmark_state(completion=True), "finished", True, args.timeout)
            _stop_benchmark(session, observations)
            collect = {CACHING_RECIPE: session.caching_results,
                       LEARNING_RECIPE: session.learning_rate_results,
                       FORWARDING_RECIPE: session.forwarding_results}
            result = observations["benchmark_result"] = collect.get(
                args.recipe, session.benchmark_results)()
            if gap := result.get("measurement_gap"):
                raise ValueError(f"benchmark did not yield qualified measurements: {gap}")
            if is_caching:
                observed_include = observations["benchmark_config"]["include_test_port"]
                if observed_include is not readback["include_test_port"]:
                    raise ValueError("observed include-test-port value differs from calibration")
            if args.frame_loss_completes_failed and (
                    result["sequence"]["test_state"] != "FAILED" or result["max_loss_pct"] <= 0):
                raise ValueError("calibration must observe complete FAILED sequence and loss")
            observations["benchmark_normal_cleanup"] = session.close()
            if not observations["benchmark_normal_cleanup"]["released"]:
                raise ValueError("benchmark normal cleanup failed to verify release")
            if is_forwarding:
                session = HltSession(verify=False)
                observations["probe_connect"] = session.connect(
                    args.chassis, list(ports), args.recipe, port_map=ports, readback=readback)
                if session.locations != expected_locations:
                    raise ValueError(f"probe setup Port.Location mismatch: {session.locations!r}")
                settings = attrs["settings"]
                probe_settings = {**settings, "FrameSizeList": settings["FrameSizeList"][:1],
                                  "LoadList": settings["LoadList"][:1], "NumOfTrials": 1}
                observations["probe_config"] = session.forwarding_config(
                    list(ports), attrs["mac_addresses"], probe_settings, calibration_probe=True)
                observations["probe_start"] = session.benchmark_start()
                observations["probe_completed"] = _wait(
                    lambda: session.benchmark_state(completion=True),
                    "finished", True, args.timeout)
                observations["probe_stop"] = {}
                _stop_benchmark(session, observations["probe_stop"])
                probe = observations["probe_result"] = session.forwarding_results()
                if gap := probe.get("measurement_gap"):
                    raise ValueError(f"independent mesh calibration failed: {gap}")
                observations["probe_cleanup"] = session.close()
                if not observations["probe_cleanup"]["released"]:
                    raise ValueError("mesh calibration cleanup failed to verify release")
            session = HltSession(verify=False)
            observations["abort_connect"] = session.connect(
                args.chassis, list(ports), args.recipe, port_map=ports, readback=readback)
            if session.locations != expected_locations:
                raise ValueError(f"abort setup Port.Location mismatch: {session.locations!r}")
            observations["abort_config"] = configure(session)
            observations["abort_start"] = session.benchmark_start()
            observations["abort_running"] = _wait(
                lambda: session.benchmark_state(completion=True), "state", "RUNNING", args.timeout)
            aborted: dict[str, Any] = {}
            observations["abort"] = aborted
            _stop_benchmark(session, aborted)
            if not aborted["sequencer_stop"].get("raw"):
                raise ValueError("abort calibration did not exercise SequencerStop while active")
        if is_dhcp:
            observations["dhcp_config"] = session.dhcp_config(next(iter(ports)), **attrs)
            observations["dhcp_bind"] = session.dhcp_control("bind")
            observations["dhcp_acquisition"] = _wait(
                session.dhcp_stats, "all_bound", True, args.timeout)
            active_state = observations["dhcp_active"] = _wait(
                session.dhcp_state, "current_bound", attrs["num_sessions"], args.timeout)
            if active_state["state"] == readback["idle_state"] or active_state["current_idle"] != 0:
                raise ValueError("DHCPv4 readback does not distinguish fully bound and idle")
            observations["dhcp_release"] = session.dhcp_control("release")
            released = observations["dhcp_released"] = _wait(
                session.dhcp_state, "stopped", True, args.timeout)
            if released["tx_release"] - active_state["tx_release"] < attrs["num_sessions"]:
                raise ValueError("DHCPv4 did not show a transmitted release per bound session")
        if is_protocol:
            if session.vendor_options:
                readback = session.readback
                configured: dict[str, Any] = {}
                observations["configuration"] = configured
                for step_id in session.vendor_options:
                    configured[step_id] = session.vendor_config(protocol_port, step_id)
            else:
                observations["router"] = session.protocol_config(protocol_port, attrs)
            observations["initial"] = session.protocol_state(protocol_port)
            if observations["initial"]["ready"] or not observations["initial"]["stopped"]:
                raise ValueError("initial router must read as stopped before start")
            observations["protocol_start"] = session.protocol_control("start")
            observations["ready"] = _wait(
                lambda: session.protocol_state(protocol_port), "ready", True, args.timeout)
        if is_traffic:
            tx, rx = ports
            flows = [(tx, rx, traffic_attrs)]
            if args.reverse_config:
                reverse = _config(args.reverse_config)
                if reverse.get("rate_pps") == attrs.get("rate_pps") and (
                        reverse.get("rate_percent") == attrs.get("rate_percent")):
                    raise ValueError("bidirectional verification needs unequal test rates")
                flows.append((rx, tx, reverse))
            observations["streams"] = [session.traffic_config(a, b, cfg) for a, b, cfg in flows]
            profiles = list(dict.fromkeys(traffic_profile(cfg) for _, _, cfg in flows))
            requested_duration = 8
            timed_run: dict[str, Any] = {"duration_sec": requested_duration}
            observations["timed_run"] = timed_run
            began = time.monotonic()
            deadline = began + requested_duration + 3
            timed_run["start"] = session.traffic_control("run", duration=requested_duration)
            timed_run["started_call_return_sec"] = time.monotonic() - began
            timed_run["running"] = _wait(session.traffic_state, "state", "RUNNING", 4)
            timed_run["running_observed_sec"] = time.monotonic() - began
            if combined:
                timed_run["protocol_running"] = session.protocol_state(protocol_port)
                if not timed_run["protocol_running"]["ready"]:
                    raise ValueError("protocol adjacency was lost during timed traffic")
            try:
                timed_run["stopped"] = _wait(
                    session.traffic_state, "state", "STOPPED",
                    max(0.0, deadline - time.monotonic()),
                )
            except ValueError as exc:
                raise ValueError("HLTAPI timed run did not stop without a stop command") from exc
            timed_run["stopped_observed_sec"] = time.monotonic() - began
            if not (requested_duration - 2 <= timed_run["stopped_observed_sec"]
                    <= requested_duration + 3):
                raise ValueError("HLTAPI timed run did not match the requested stop window")
            observations["restart"] = session.traffic_control("run", duration=15)
            observations["running_again"] = _wait(session.traffic_state, "state", "RUNNING", 5)
            if combined:
                observations["protocol_running_again"] = session.protocol_state(protocol_port)
                if not observations["protocol_running_again"]["ready"]:
                    raise ValueError("protocol adjacency was lost during traffic")
            time.sleep(3)
            observations["stop"] = session.traffic_control("stop")
            observations["stopped"] = _wait(session.traffic_state, "state", "STOPPED", 10)
            observations["measurements"] = [
                session.traffic_stats(a, b, stream["stream"])
                for (a, b, _), stream in zip(flows, observations["streams"], strict=True)
            ]
            if any(row["loss_pct"] != 0 for row in observations["measurements"]):
                raise ValueError("verification needs zero loss on the isolated forwarding path")
            if any(row.get("measurement_gap") for row in observations["measurements"]):
                raise ValueError("verification did not confirm the received IPv6 frame length")
            if len(flows) == 2:
                rows = observations["measurements"]
                if rows[0]["tx_frames"] == rows[1]["tx_frames"]:
                    raise ValueError("bidirectional verification must distinguish the two streams")
            if combined:
                observations["protocol_after_traffic"] = session.protocol_state(protocol_port)
                if not observations["protocol_after_traffic"]["ready"]:
                    raise ValueError("protocol adjacency was lost after traffic")
            if modified_rate is not None:
                stream_id = observations["streams"][0]["stream"]
                observations["rate_modify"] = session.traffic_rate(tx, stream_id, modified_rate)
                observations["modified_start"] = session.traffic_control("run", duration=15)
                observations["modified_running"] = _wait(
                    session.traffic_state, "state", "RUNNING", 5)
                observations["modified_protocol"] = session.protocol_state(protocol_port)
                if not observations["modified_protocol"]["ready"]:
                    raise ValueError("protocol adjacency was lost during the second load")
                time.sleep(3)
                observations["modified_stop"] = session.traffic_control("stop")
                observations["modified_stopped"] = _wait(
                    session.traffic_state, "state", "STOPPED", 10)
                observations["modified_measurements"] = session.traffic_stats(tx, rx, stream_id)
                after = observations["modified_measurements"]
                before = observations["measurements"][0]
                if after["loss_pct"] != 0 or (
                        (after["tx_frames"] - before["tx_frames"])
                        * (modified_rate - traffic_attrs["rate_percent"]) <= 0):
                    raise ValueError("rate modification did not produce the expected count change")
                observations["protocol_after_modified"] = session.protocol_state(protocol_port)
                if not observations["protocol_after_modified"]["ready"]:
                    raise ValueError("protocol adjacency was lost after the second load")
        if is_protocol:
            observations["protocol_stop"] = session.protocol_control("stop")
            observations["protocol_stopped"] = _wait(
                lambda: session.protocol_state(protocol_port), "stopped", True, 20)
    except (MCPError, OSError, ValueError, TypeError) as exc:
        error = exc
    finally:
        try:
            if is_sequence and args.recipe in session.active:
                cleanup: dict[str, Any] = {}
                observations["benchmark_cleanup"] = cleanup
                try:
                    _stop_benchmark(session, cleanup)
                except (MCPError, ValueError) as exc:
                    if error is None:
                        error = exc
            if "traffic" in session.active:
                observations["cleanup_traffic_stop"] = session.traffic_control("stop")
                observations["cleanup_traffic_stopped"] = _wait(
                    session.traffic_state, "state", "STOPPED", 10)
            if session.active and session.routers:
                port = next(iter(session.routers))
                observations["cleanup_protocol_stop"] = session.protocol_control("stop")
                observations["cleanup_protocol_stopped"] = _wait(
                    lambda: session.protocol_state(port), "stopped", True, 20)
            if is_dhcp and "dhcpv4" in session.active:
                if not session.dhcp_group:
                    raise ValueError("DHCPv4 group handle missing; confirm state in TestCenter")
                try:
                    if not session.dhcp_release_attempted:
                        observations["cleanup_dhcp_release"] = session.dhcp_control("release")
                except MCPError as exc:
                    observations["cleanup_dhcp_release_error"] = exc.envelope()
                    if error is None:
                        error = exc
                observations["cleanup_dhcp_stopped"] = _wait(
                    session.dhcp_state, "stopped", True, args.timeout)
            observations["cleanup"] = session.close()
        except (MCPError, OSError, ValueError) as exc:
            if error is None:
                error = exc
            else:
                print(f"Cleanup failed: {exc}", file=sys.stderr)

    if error is not None:
        print(f"Verification failed: {error}", file=sys.stderr)
        if session.active:
            print(f"Reservations retained for {args.chassis} {list(session.ports)}; "
                  "confirm traffic/protocol stopped in TestCenter before release.", file=sys.stderr)
        print(json.dumps(observations, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    if not observations["cleanup"].get("released"):
        raise SystemExit("cleanup_session did not return evidence of release")
    prior = gate.load_metadata().get("ops", {}).get(_gate_name(args.recipe), {}).get("sites", {})
    previous = prior.get(args.chassis, {})
    vendor_evidence = ({"recipe_revision": session.vendor_recipe["revision"],
                        "recipe_definition": session.vendor_recipe["steps"],
                        "recipe_coverage": session.vendor_recipe["coverage"],
                        "verified_params": attrs} if vendor else {})
    if (previous.get("stc_version") != session.version_stc
            or previous.get("hlt_version") != session.version
            or previous.get("readback") != readback
            or any(previous.get(key) != value for key, value in vendor_evidence.items())):
        previous = {}
    verified_ports = {**previous.get("port_map", {}), **ports}
    verified_locations = {**previous.get("locations", {}), **session.locations}
    if is_caching or is_learning:
        profile = {"ports": list(ports)}
        traffic_profiles = [item for item in previous.get("traffic_profiles", [])
                            if item != profile] + [profile]
    elif is_forwarding:
        profile = {"ports": sorted(ports),
                   "aggregate_calibration": observations["probe_result"]["aggregate_calibration"]}
        traffic_profiles = [item for item in previous.get("traffic_profiles", [])
                            if item["ports"] != profile["ports"]] + [profile]
    elif is_benchmark:
        profile = {"ports": list(ports), "profile": traffic_profile(attrs["traffic"])}
        if args.recipe == BENCHMARK_RECIPE:
            profile["search_mode"] = attrs["settings"]["SearchMode"]
        elif args.recipe == LATENCY:
            profile["latency_type"] = attrs["settings"]["LatencyType"]
        traffic_profiles = [item for item in previous.get("traffic_profiles", [])
                            if item != profile] + [profile]
    elif is_traffic:
        topology_key = sorted(ports)
        identity = ({"protocol_port": protocol_port, "tx_port": flows[0][0],
                     "counter_profile": "stream+signature-port"}
                    if combined else {})
        prior_trials = [trial for trial in previous.get("traffic_profiles", [])
                        if trial["ports"] != topology_key or trial["streams"] != len(flows)
                        or (combined and any(trial.get(key) != value
                                             for key, value in identity.items()))
                        or (trial.get("rate_modify_verified") and modified_rate is None)
                        or not set(trial["profiles"]) <= set(profiles)]
        traffic_profiles = [*prior_trials, {"ports": topology_key, "streams": len(flows),
                                          "profiles": profiles, **identity,
                                          "timed_run": observations["timed_run"],
                                          "rate_modify_verified": modified_rate is not None}]
    else:
        traffic_profiles = []
    _record(args.chassis, args.recipe, {
        "status": "passed", "verified_at": datetime.now(timezone.utc).isoformat(),
        "stc_version": session.version_stc, "hlt_version": session.version,
        "port_map": verified_ports, "locations": verified_locations, "readback": readback,
        "traffic_profiles": traffic_profiles, "observations": observations,
        **vendor_evidence,
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
