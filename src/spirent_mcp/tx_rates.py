"""Per-stream TestCenter rate observations. No host-clock rate estimates."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field


def _number(value) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


@dataclass
class _Metric:
    count: int = 0
    mean: float | None = None
    low: float | None = None
    high: float | None = None

    def add(self, value: float) -> None:
        self.count += 1
        if self.mean is None:
            self.low = self.high = self.mean = value
        else:
            self.mean += (value - self.mean) / self.count
            self.low = min(self.low, value)
            self.high = max(self.high, value)


@dataclass
class TxRates:
    """One fixed stream in one measurement round, independent of prelearning."""

    timestamp: int | float | None = None
    snapshots: int = 0
    updates: int = 0
    metrics: dict[str, _Metric] = field(default_factory=lambda: defaultdict(_Metric))

    def observe(self, result: dict) -> None:
        self.snapshots += 1
        stamp = result.get("CounterTimestamp")
        if not _number(stamp) or stamp <= (self.timestamp or 0):
            return
        previous, self.timestamp = self.timestamp, stamp
        self.updates += 1
        if previous is None:
            return  # First update can include startup or a previous round.
        for name in ("FrameRate", "BitRate", "L1BitRate"):
            value = result.get(name)
            if _number(value):
                self.metrics[name].add(value)

    def summary(self, stream: dict, line_bps: int | None) -> dict:
        # BITS_PER_SECOND and PERCENT_LINE_RATE use the Ethernet wire rate.
        # BitRate excludes L1 overhead and must never substitute for L1BitRate.
        target = stream.get("rate_bps")
        if "rate_percent" in stream and line_bps:
            target = line_bps * stream["rate_percent"] / 100
        pps = stream.get("rate_pps")
        metric = self.metrics["FrameRate" if pps is not None else "L1BitRate"]
        requested = pps if pps is not None else target
        error = None
        if not requested:
            status = "missing_line_speed"
        elif metric.count < 2:
            status = "insufficient_samples"
        else:
            status = "measured"
            error = (metric.mean - requested) * 100 / requested
        summary = {
            "tx_rate_source": "TxStreamResults", "tx_rate_status": status,
            "tx_rate_samples": metric.count, "tx_counter_timestamp": self.timestamp,
            "tx_rate_unit": "pps" if pps is not None else "bps",
            "tx_rate_min": metric.low, "tx_rate_max": metric.high,
            "tx_target_pps": pps, "tx_target_bps": target,
            "tx_pps": self.metrics["FrameRate"].mean, "tx_bps": self.metrics["BitRate"].mean,
            "tx_l1_bps": self.metrics["L1BitRate"].mean, "tx_rate_error_pct": error,
        }
        if status == "insufficient_samples":
            summary.update(
                tx_rate_samples_required=2, tx_fresh_updates=self.updates,
                tx_rate_reason=("no_stream_snapshot" if not self.snapshots else
                                "no_counter_timestamp" if not self.updates else
                                "too_few_fresh_updates" if self.updates < 3 else
                                "missing_rate_values"),
            )
        return summary


def attach_rates(
    rows: list[dict], samples: dict[str, TxRates], streams: list, speeds: dict,
    duration_sec: float | None = None,
) -> list[dict]:
    for row in rows:
        if row.get("row_type") != "stream":
            continue
        # HLT returns handles in creation order, but results are grouped by port.
        index = row.pop("request_index", None)
        if type(index) is not int or not 0 <= index < len(streams):
            continue
        stream = streams[index]
        if stream["tx_port"] != row["tx_port"]:
            continue
        rates = samples.get(row["stream_id"], TxRates())
        row.update(rates.summary(stream, speeds.get(row["tx_port"])))
        if (row["tx_rate_status"] == "insufficient_samples" and duration_sec
                and duration_sec > 0 and _number(row.get("tx_frames"))):
            # The requested duration excludes start/stop overhead. Never feed
            # this estimate into TxStreamResults or a measurement threshold.
            row["tx_estimate_source"] = "tx_frames/configured_duration"
            row["tx_estimate_pps"] = row["tx_frames"] / duration_sec
            if stream.get("frame_size"):
                row["tx_estimate_l1_bps"] = row["tx_estimate_pps"] * (stream["frame_size"] + 20) * 8
    return rows
