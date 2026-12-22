"""Read live TestCenter benchmark/native SQLite result databases via Python sqlite3.

WHY Python sqlite3 instead of Tcl:
TestCenter 5.18's bundled 64-bit ``tclsqlite3_64.dll`` has a 64-bit ABI defect under
``tclsh86.exe`` that corrupts SQLite REAL columns (returning ``0.0`` or garbage floats
such as ``7.0597e+274``, and turning ``CAST(col AS TEXT)`` into an empty string).
Keep live result database parsing in Python and do not revert to Tcl ``sqlite3``.
"""
from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

# The 5.18 summaries report wire load across all transmitters. In particular
# a two-way 10% trial on 1 Gbps ports has IntendedBpsLoad=200_000_000.
_RFC2544_TX = {
    "IntendedBpsLoad": ("tx_target_bps", "num"),
    "OfferedBpsLoad": ("tx_l1_bps", "num"),
    "OfferedFPSLoad": ("tx_pps", "num"),
}

_BENCH_SPECS: dict[tuple[str, str], tuple[tuple[str, ...], dict[str, tuple[str, str]]]] = {
    ("rfc2544", "throughput"): (
        ("Rfc2544ThroughputPerFrameSizeResult",),
        {
            "TrialNum": ("trial", "num"),
            "FrameSize": ("frame_size", "num"),
            "IntendedLoad": ("intended_load", "num"),
            "OfferedLoad": ("offered_load", "num"),
            "OfferedPCTLoad": ("offered_pct", "num"),
            **_RFC2544_TX,
            "ThroughputRate": ("throughput_pct", "num"),
            "ForwardingRate": ("throughput_fps", "num"),
            "MbpsLineRate": ("throughput_mbps", "num"),
            "PercentLoss": ("frame_loss_pct", "num"),
            "MinLatency": ("min_latency_us", "num"),
            "AvgLatency": ("avg_latency_us", "num"),
            "MaxLatency": ("max_latency_us", "num"),
        },
    ),
    ("rfc2544", "latency"): (
        ("Rfc2544LatencyPerLoadResult",),
        {
            **_RFC2544_TX,
            "TrialNum": ("trial", "num"),
            "FrameSize": ("frame_size", "num"),
            "IntendedLoad": ("load_pct", "num"),
            "MinLatency": ("min_latency_us", "num"),
            "AvgLatency": ("avg_latency_us", "num"),
            "MaxLatency": ("max_latency_us", "num"),
            "TxSigFrameCount": ("tx_frames", "num"),
            "RxSigFrameCount": ("rx_frames", "num"),
        },
    ),
    ("rfc2544", "frame_loss"): (
        ("Rfc2544FrameLossPerLoadResult",),
        {
            **_RFC2544_TX,
            "TrialNum": ("trial", "num"),
            "FrameSize": ("frame_size", "num"),
            "IntendedLoad": ("load_pct", "num"),
            "TxSigFrameCount": ("tx_frames", "num"),
            "RxSigFrameCount": ("rx_frames", "num"),
            "FrameLoss": ("frame_lost", "num"),
            "PercentLoss": ("frame_loss_pct", "num"),
        },
    ),
    ("rfc2544", "back_to_back"): (
        ("Rfc2544Back2BackPerFrameSizeResult",),
        {
            "TrialNum": ("trial", "num"),
            "FrameSize": ("frame_size", "num"),
            "IntendedLoad": ("intended_load", "num"),
            "OfferedLoad": ("offered_load", "num"),
            "BurstSize": ("burst_frames", "num"),
            "DurationInSec": ("burst_duration_sec", "num"),
            "TxSigFrameCount": ("tx_frames", "num"),
            "RxSigFrameCount": ("rx_frames", "num"),
            "FrameLoss": ("frame_lost", "num"),
            "MinLatency": ("min_latency_us", "num"),
            "AvgLatency": ("avg_latency_us", "num"),
            "MaxLatency": ("max_latency_us", "num"),
        },
    ),
    ("rfc2889", "forwarding"): (
        ("Rfc2889ForwardingPerFrameSizeResult",),
        {
            "IterationNum": ("iteration", "num"),
            "FrameSize": ("frame_size", "num"),
            "OfferedPCTLoad": ("offered_pct", "num"),
            "ForwardingRate": ("forwarding_fps", "num"),
            "Throughput": ("throughput_pct", "num"),
            "TxFrameCount": ("tx_frames", "num"),
            "RxFrameCount": ("rx_frames", "num"),
            "FrameLoss": ("frame_lost", "num"),
            "PercentLoss": ("frame_loss_pct", "num"),
            "FloodedFrameCount": ("flooded_frames", "num"),
            "MinLatency": ("min_latency_us", "num"),
            "AvgLatency": ("avg_latency_us", "num"),
            "MaxLatency": ("max_latency_us", "num"),
            "Result": ("vendor_result", "str"),
        },
    ),
    ("rfc2889", "max_forwarding"): (
        ("Rfc2889MaxForwardingRatePerLoadResult", "Rfc2889MaxForwardingRatePerFrameSizeResult"),
        {
            "IterationNum": ("iteration", "num"),
            "FrameSize": ("frame_size", "num"),
            "OfferedPCTLoad": ("load_pct", "num"),
            "ForwardingRate": ("forwarding_fps", "num"),
            "Throughput": ("throughput_pct", "num"),
            "TxFrameCount": ("tx_frames", "num"),
            "RxFrameCount": ("rx_frames", "num"),
            "FrameLoss": ("frame_lost", "num"),
            "PercentLoss": ("frame_loss_pct", "num"),
            "FloodedFrameCount": ("flooded_frames", "num"),
            "MinLatency": ("min_latency_us", "num"),
            "AvgLatency": ("avg_latency_us", "num"),
            "MaxLatency": ("max_latency_us", "num"),
            "Result": ("vendor_result", "str"),
        },
    ),
    ("rfc2889", "addr_caching"): (
        ("Rfc2889AddrCachingPerFrameSizeResult",),
        {
            "IterationNum": ("iteration", "num"),
            "FrameSize": ("frame_size", "num"),
            "CachingCapacityPerIteration": ("address_count", "num"),
            "TxFrameCount": ("tx_frames", "num"),
            "RxFrameCount": ("rx_frames", "num"),
            "FrameLoss": ("frame_lost", "num"),
            "PercentLoss": ("frame_loss_pct", "num"),
            "FloodedFrameCount": ("flooded_frames", "num"),
            "Passed": ("vendor_passed", "bool"),
        },
    ),
    ("rfc2889", "addr_learning"): (
        ("Rfc2889AddrLearningPerFrameSizeResult",),
        {
            "IterationNum": ("iteration", "num"),
            "FrameSize": ("frame_size", "num"),
            "LearningRate": ("learning_fps", "num"),
            "TxFrameCount": ("tx_frames", "num"),
            "RxFrameCount": ("rx_frames", "num"),
            "FrameLoss": ("frame_lost", "num"),
            "PercentLoss": ("frame_loss_pct", "num"),
            "FloodedFrameCount": ("flooded_frames", "num"),
            "Passed": ("vendor_passed", "bool"),
        },
    ),
}

_NATIVE_SPECS: dict[str, tuple[str, dict[str, tuple[str, str]]]] = {
    "broadcast_forwarding": (
        "Rfc2889BroadcastFrameForwardingPerFrameSizeResult",
        {
            "IterationNum": ("iteration", "num"),
            "FrameSize": ("frame_size", "num"),
            "OfferedPCTLoad": ("offered_pct", "num"),
            "ForwardingRate": ("forwarding_fps", "num"),
            "Throughput": ("throughput_pct", "num"),
            "TxFrameCount": ("tx_frames", "num"),
            "RxFrameCount": ("rx_frames", "num"),
            "FrameLoss": ("frame_lost", "num"),
            "PercentLoss": ("frame_loss_pct", "num"),
            "FloodedFrameCount": ("flooded_frames", "num"),
            "MinLatency": ("min_latency_us", "num"),
            "AvgLatency": ("avg_latency_us", "num"),
            "MaxLatency": ("max_latency_us", "num"),
            "Result": ("vendor_result", "str"),
        },
    ),
    "errored_frames_filtering": (
        "Rfc2889ErroredFramesFilteringPerErrorTypeResult",
        {
            "IterationNum": ("iteration", "num"),
            "ErrorType": ("error_type", "str"),
            "FrameSize": ("frame_size", "num"),
            "OfferedPCTLoad": ("load_pct", "num"),
            "TxFrameCount": ("tx_frames", "num"),
            "RxFrameCount": ("rx_frames", "num"),
            "RxSigFrameCount": ("rx_sig_frames", "num"),
            "CrcErrorCount": ("crc_error_count", "num"),
            "UndersizeCount": ("undersize_count", "num"),
            "OversizeCount": ("oversize_count", "num"),
            "Passed": ("vendor_passed", "bool"),
        },
    ),
    "igmpv2_join_leave": (
        "Rfc3918JoinLeaveLatencyPerIterationResult",
        {
            "TrialNum": ("trial", "num"),
            "MulticastGroupCount": ("group_count", "num"),
            "MulticastAvgFrameSize": ("frame_size", "num"),
            "MulticastIntendedPCTLoad": ("load_pct", "num"),
            "MulticastRxGroupCount": ("rx_group_count", "num"),
            "MinJoinLatency": ("min_join_latency_us", "num"),
            "AvgJoinLatency": ("avg_join_latency_us", "num"),
            "MaxJoinLatency": ("max_join_latency_us", "num"),
            "MinLeaveLatency": ("min_leave_latency_us", "num"),
            "AvgLeaveLatency": ("avg_leave_latency_us", "num"),
            "MaxLeaveLatency": ("max_leave_latency_us", "num"),
            "TxFrameCount": ("tx_frames", "num"),
            "ExpectedRxFrameCount": ("expected_rx_frames", "num"),
            "RxFrameCount": ("rx_frames", "num"),
            "DroppedFrameCount": ("frame_lost", "num"),
            "DroppedFramePct": ("frame_loss_pct", "num"),
            "FailedJoins": ("failed_joins", "num"),
            "Result": ("vendor_result", "str"),
        },
    ),
}


def find_summary_db(cwd: Path | None) -> Path | None:
    """Locate the newest non-empty TestCenter summary SQLite DB under ``cwd``."""
    if cwd is None or not cwd.is_dir():
        return None
    for pattern in ("*Summary*.db", "*.db"):
        candidates = [
            path for path in cwd.rglob(pattern)
            if path.is_file() and path.stat().st_size > 0
        ]
        if candidates:
            return max(candidates, key=lambda item: item.stat().st_mtime)
    return None


def _coerce_value(raw: Any, kind: str) -> Any:
    if raw is None:
        return None
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().upper()
        return text in {"1", "TRUE", "PASSED", "YES"}
    if kind == "num":
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            num = float(raw)
        else:
            try:
                num = float(str(raw).strip())
            except ValueError:
                return None
        if not math.isfinite(num):
            return None
        return int(num) if num.is_integer() else num
    return str(raw)


def _query_mapped_table(
    con: sqlite3.Connection, table: str, col_map: dict[str, tuple[str, str]],
    *, ordered: bool = False,
) -> list[dict[str, Any]]:
    info = con.execute(f'PRAGMA table_info("{table}")').fetchall()
    existing = {row[1] for row in info}
    selected = [(col, out_key, kind) for col, (out_key, kind) in col_map.items() if col in existing]
    if not selected:
        return []
    cols_sql = ", ".join(f'"{col}"' for col, _, _ in selected)
    rows: list[dict[str, Any]] = []
    order = " ORDER BY rowid" if ordered else ""
    for raw_row in con.execute(f'SELECT {cols_sql} FROM "{table}"{order}'):
        item: dict[str, Any] = {}
        for idx, (_col, out_key, kind) in enumerate(selected):
            val = _coerce_value(raw_row[idx], kind)
            if val is not None:
                item[out_key] = val
        rows.append(item)
    return rows


# TestCenter 5.18 writes these tables as individual loads finish. They are
# diagnostics, never a substitute for the wizard's final per-frame verdict.
def load_observations(db_path: Path, method: str, kind: str) -> list[dict]:
    spec = _BENCH_SPECS.get((method, kind))
    if not spec:
        return []
    table = spec[0][0].replace("PerFrameSizeResult", {
        "addr_caching": "PerAddrResult",
        "addr_learning": "PerLearningRateResult",
    }.get(kind, "PerLoadResult"))
    columns = {
        "TrialNum": ("trial", "num"), "IterationNum": ("iteration", "num"),
        "FrameSize": ("frame_size", "num"), "DurationInSec": ("duration_sec", "num"),
        "OfferedPCTLoad": ("offered_pct", "num"), **_RFC2544_TX,
        "TxFrameCount": ("tx_frames", "num"), "RxFrameCount": ("rx_frames", "num"),
        "TxSigFrameCount": ("tx_sig_frames", "num"), "RxSigFrameCount": ("rx_sig_frames", "num"),
        "PercentLoss": ("frame_loss_pct", "num"), "MinLatency": ("min_latency_us", "num"),
        "AvgLatency": ("avg_latency_us", "num"),
        "MaxLatency": ("max_latency_us", "num"), "ForwardingRate": ("forwarding_fps", "num"),
        "Result": ("vendor_result", "str"), "Passed": ("passed", "bool"),
        "LearningRate": ("learning_rate", "num"), "AddrCount": ("address_count", "num"),
    }
    if kind not in {"throughput", "forwarding", "max_forwarding"}:
        columns.pop("ForwardingRate")  # placeholder zero in 5.18 latency/loss tables
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=0.05)) as con:
        return _query_mapped_table(con, table, columns, ordered=True)


def rfc2544_analysis(params: dict, rows: list[dict]) -> dict:
    """Annotate the wizard's throughput rows without changing its measurements or verdict."""
    if params.get("test_type") != "throughput" or not rows:
        return {}
    duration = params.get("duration_sec")
    stream = params.get("stream") or {}
    untagged_ipv4 = bool(stream.get("src_ip") and "vlan_id" not in stream)
    warnings = []
    if duration and duration < 60:
        warnings.append("short_duration")
    derived = []
    for row in rows:
        data = {key: row[key] for key in ("trial", "frame_size") if key in row}
        derived.append(data)
        fps, size = row.get("throughput_fps"), row.get("frame_size")
        if fps is None or fps < 0 or not size or size < 64:
            continue
        data.update(frame_fps=fps, effective_l1_bps_from_fps=fps * (size + 20) * 8)
        if untagged_ipv4:
            data["ip_datagram_bps_estimate"] = fps * (size - 18) * 8
        # A local diagnostic, not an RFC threshold. Require *both* delayed
        # delivery and a material TX/forwarding gap on a zero-loss load.
        tx = row.get("tx_pps")
        low, high = row.get("min_latency_us"), row.get("max_latency_us")
        if (duration and tx and tx > 0 and 0 < fps <= 0.95 * tx
                and row.get("frame_loss_pct") == 0 and low is not None and high is not None
                and 0 <= low < high and high - low >= duration * 1_000_000 * 0.05):
            data["buffer_suspected"] = True
            if "buffer_suspected" not in warnings:
                warnings.append("buffer_suspected")
    return {
        "duration_sec": duration, "trials": params.get("trials"), "warnings": warnings,
        "basis": ("Aggregate Ethernet TX. MbpsLineRate is a vendor load field. "
                  "Derived rates use ForwardingRate, not serial link speed. "
                  "Short or buffered trials do not establish sustained throughput."),
        "derived": derived,
    }


def _add_rate_error(row: dict[str, Any]) -> None:
    for field, _ in _RFC2544_TX.values():
        if field in row:
            if row[field] < 0:
                del row[field]
            else:
                row["tx_rate_source"] = "rfc2544_aggregate"
    target = row.get("tx_target_bps")
    offered = row.get("tx_l1_bps")
    if target and offered is not None:
        row["tx_rate_error_pct"] = (offered - target) * 100 / target


def collect_bench_rows(db_path: Path, method: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Read RFC 2544 / 2889 rows from ``db_path`` using Python sqlite3."""
    test_type = str(params.get("test_type", ""))
    spec = _BENCH_SPECS.get((method, test_type))
    if spec is None:
        raise ValueError(f"Unsupported benchmark collection target {method}:{test_type}")
    tables, col_map = spec
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        available = {
            row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for table in tables:
            if table in available:
                rows = _query_mapped_table(con, table, col_map)
                if "IntendedBpsLoad" in col_map:
                    for row in rows:
                        _add_rate_error(row)
                if rows or table == tables[-1]:
                    return rows
    raise ValueError(f"Expected benchmark result table {tables} not found in {db_path.name}")


def collect_native_rows(db_path: Path, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Read native sequencer result rows from ``db_path`` using Python sqlite3."""
    kind = str(params.get("kind") or "objects")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        available = [
            row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        if kind in _NATIVE_SPECS:
            table, col_map = _NATIVE_SPECS[kind]
            if table not in available:
                raise ValueError(
                    f"Expected native result table {table!r} not found in {db_path.name}"
                )
            return _query_mapped_table(con, table, col_map)
        tables = [t for t in available if t.startswith("Rfc") and t.endswith("Result")]
        per_tables = [t for t in tables if "Per" in t]
        chosen = per_tables or [t for t in tables if t.endswith("TestResult")] or tables
        rows: list[dict[str, Any]] = []
        for table in chosen:
            cur = con.execute(f'SELECT * FROM "{table}"')
            names = [desc[0] for desc in (cur.description or [])]
            for raw_row in cur.fetchall():
                item: dict[str, Any] = {"table": table}
                for col, raw_val in zip(names, raw_row, strict=True):
                    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                        if math.isfinite(raw_val):
                            item[col] = int(raw_val) if float(raw_val).is_integer() else raw_val
                    elif raw_val is not None:
                        item[col] = raw_val
                rows.append(item)
        return rows
