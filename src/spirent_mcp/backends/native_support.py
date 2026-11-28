"""Shared literals and helpers for the native TestCenter backend."""
from __future__ import annotations

import json
import math
from pathlib import Path

RATE_KEYS = ("rate_pct", "rate_fps", "rate_l2_bps")
EVIDENCE = {
    "inventory": "physical port hierarchy observed on a live chassis",
    "licenses": "GetChassisLicenseInfo FeatureList observed on a live chassis",
    "reserve": "ReservePort command COMPLETED on a live chassis",
    "release": "release accepted for a reservation made on a live chassis",
    "apply": "stc::apply accepted a traffic configuration on a live chassis",
    "start": "Generator.State transition observed after GeneratorStart",
    "burst": "BURSTS mode observed with the requested BurstSize and a "
             "completed burst on a live chassis",
    "stop": "Generator.State=STOPPED observed after GeneratorStop",
    "stats": "TxStreamResults/RxStreamSummaryResults counters plus "
             "AnalyzerPortResults/GeneratorPortResults per-port rows observed "
             "on a live chassis (handle-to-port mapping resolved)",
    "directional_stats": "stream index, destination port and generator TX duration "
                         "verified for single and unequal two-direction traffic on live hardware",
    "directional_burst": "both generators sent the requested burst, each verified per stream",
    "capture": "CaptureStart/CaptureStop/CaptureDataSave observed on a live "
               "chassis with a written PCAP file",
}
DIRECTIONAL_EVIDENCE_VERSION = 3
STOP_STEPS = (
    "GUI: check Generator.State for every generator",
    "If RUNNING: Stop All Traffic, then verify STOPPED",
    "If the state cannot be observed: disconnect and re-open the session",
)
PANIC_STEPS = (
    "GUI: Stop All Traffic",
    "TestCenter Session Manager: disconnect stale session",
    "If unresolved: power-cycle the module and contact the lab owner",
)


def nonempty_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def latency_fields(fields: list[str]) -> tuple[float | None, float | None, float | None]:
    """Parse "<avg>\t<min>\t<max>" latency fields (microseconds) from Tcl."""
    return _float_triplet(fields)


def jitter_fields(fields: list[str]) -> tuple[float | None, float | None, float | None]:
    """Parse "<avg>\t<min>\t<max>" jitter fields (microseconds) from Tcl."""
    return _float_triplet(fields)


def _float_triplet(fields: list[str]) -> tuple[float | None, float | None, float | None]:
    values: list[float | None] = []
    for field in fields[:3]:
        try:
            value = float(field) if field else None
            values.append(round(value, 3) if value is not None and 0 <= value < math.inf else None)
        except ValueError:
            values.append(None)
    while len(values) < 3:
        values.append(None)
    return values[0], values[1], values[2]


def load_verification(path: str | Path) -> set[str]:
    """Return operation names recorded as ``passed`` in the verification file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    ops = data.get("ops") if isinstance(data, dict) else {}
    if not isinstance(ops, dict):
        return set()
    verified = {name for name, info in ops.items()
                if isinstance(info, dict) and info.get("status") == "passed"}
    if "directional_stats" in verified and tx_duration_scale(Path(path)) is None:
        verified.remove("directional_stats")
    return verified


def tx_duration_scale(path: Path) -> float | None:
    """Read the instrument unit established by native verification."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        evidence = data["ops"]["directional_stats"]["evidence"]
        if evidence["version"] != DIRECTIONAL_EVIDENCE_VERSION:
            return None
        scale = evidence["tx_duration_units_per_second"]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return float(scale) if scale in (1, 1000, 1000000, 1000000000) else None


def zero_rx_states(path: Path) -> set[str]:
    """Only accept missing RX rows in states observed in a controlled zero-RX trial."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        states = data["ops"]["directional_stats"]["evidence"]["zero_rx_states"]
    except (OSError, ValueError, TypeError, KeyError):
        return set()
    return {state for state in states if isinstance(state, str)} if isinstance(states, list) \
        else set()
