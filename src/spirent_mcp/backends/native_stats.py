"""Native TestCenter statistics: counters, latency/jitter and per-port rows."""
from __future__ import annotations

import math
import time
from typing import Any

from ..core.errors import MCPError
from .native_support import jitter_fields, latency_fields


class NativeStatsMixin:
    """``stats()`` for :class:`NativeTclBackend` (kept separate for the line budget)."""

    def stats(self, traffic_id: str) -> dict[str, Any]:
        self._require_verified("stats")
        traffic = self._traffic(traffic_id)
        if traffic["status"] == "APPLIED":
            raise MCPError("E_TRAFFIC_NOT_STARTED",
                           f"traffic {traffic_id} has not been started",
                           stage="traffic", object=traffic_id)
        directional = traffic.get("directional", False)
        lines = self._eval("stats", locations=traffic["locations"],
                           directional=int(directional)).splitlines()
        parts = lines[0].split("\t") if lines else []
        if len(parts) < 3:
            raise MCPError("E_TCL_ERROR", f"unexpected stats result: {lines!r}",
                           stage="stats")
        per_port: list[dict[str, Any]] = []
        unmapped = 0
        for line in lines[1:]:
            fields = line.split("\t")
            if len(fields) == 2 and fields[0] == "U":
                try:
                    unmapped = int(fields[1])
                except ValueError:
                    unmapped = 0
                continue
            if len(fields) != 4 or fields[0] != "P":
                continue
            per_port.append({"port": fields[1],
                             "tx_frames": _port_count(fields[2]),
                             "rx_frames": _port_count(fields[3])})
        tx, rx = int(parts[0]), int(parts[1])
        states = [state for state in parts[2].split(",") if state]
        expected_states = {flow["tx_port"] for flow in traffic["flows"]}
        stopped = (len(states) == len(expected_states)
                   and all(state == "STOPPED" for state in states))
        if traffic["status"] == "RUNNING" and stopped:
            traffic.update(status="STOPPED", stopped_at=time.monotonic())
        elapsed = (traffic["stopped_at"] or time.monotonic()) - traffic["started_at"]
        latency_avg, latency_min, latency_max = latency_fields(parts[3:6])
        jitter_avg, jitter_min, jitter_max = jitter_fields(parts[6:9])
        if not rx:
            latency_avg = latency_min = latency_max = None
            jitter_avg = jitter_min = jitter_max = None
        flows = traffic["flows"]
        loss = max(0, tx - rx)
        per_flow = None
        directional_state = None
        if directional:
            per_flow, directional_state = _stream_rows(
                lines[1:], flows, self.tx_duration_units_per_second,
                self.zero_rx_states)
        return {
            "generator_state": "STOPPED" if stopped else "RUNNING",
            "elapsed_sec": round(elapsed, 6), "tx_frames": tx, "rx_frames": rx,
            "loss_frames": loss,
            "loss_pct": round(loss / tx * 100.0, 6) if tx else None,
            "latency_avg_us": latency_avg, "latency_min_us": latency_min,
            "latency_max_us": latency_max,
            "jitter_avg_us": jitter_avg, "jitter_min_us": jitter_min,
            "jitter_max_us": jitter_max,
            "per_port": per_port,
            "per_port_level": "port",
            "per_port_unmapped": unmapped,
            "per_flow": per_flow, "per_flow_unavailable": per_flow is None,
            "directional_evidence": directional_state,
            "source": "native"}


def _port_count(value: str) -> int | None:
    """Parse a hardware counter without substituting a zero."""
    try:
        count = int(value)
    except ValueError:
        return None
    return count if count >= 0 else None


def _stream_rows(lines: list[str], flows: list[dict[str, Any]],
                 units_per_second: float | None,
                 zero_rx_states: set[str]) -> tuple[list[dict[str, Any]] | None, dict]:
    """Resolve exact StreamBlock rows, signed frames and physical output ports."""
    tx_rows: dict[int, tuple[int, int, int]] = {}
    rx_rows: dict[tuple[int, str], tuple] = {}
    generator_rows: dict[str, tuple[float, int]] = {}
    analyzer_rows: dict[str, int] = {}
    state = ""
    pages = None
    evidence: dict[str, Any] = {"rows": [line.split("\t") for line in lines]}
    try:
        for row in evidence["rows"]:
            kind, *fields = row
            if kind == "T":
                position, index, stream_id, count = map(int, fields)
                if position in tx_rows or not 0 <= position < len(flows) or count < 0:
                    return None, evidence
                tx_rows[position] = (index, stream_id, count)
            elif kind == "R":
                position, index, sig_id, port, count, duplicate, *latency = fields
                key = int(position), port
                if (key in rx_rows or not 0 <= key[0] < len(flows) or not port
                        or not 0 <= int(duplicate) <= int(count)):
                    return None, evidence
                rx_rows[key] = (int(index), int(sig_id), int(count), int(duplicate), latency)
            elif kind == "D":
                port, duration, count = fields
                if port in generator_rows or not math.isfinite(float(duration)):
                    return None, evidence
                generator_rows[port] = (float(duration), int(count))
            elif kind == "A":
                port, count = fields
                if port in analyzer_rows or int(count) < 0:
                    return None, evidence
                analyzer_rows[port] = int(count)
            elif kind == "E":
                page_count, state = fields
                pages = int(page_count)
            elif kind == "X":
                return None, evidence
    except ValueError:
        return None, evidence
    evidence.update({"rx_pages": pages, "rx_result_state": state})
    if len(tx_rows) != len(flows) or pages not in (0, 1) or not state:
        return None, evidence

    for (position, _port), (index, sig_id, _count, _duplicate, _latency) in rx_rows.items():
        tx_index, stream_id, _ = tx_rows[position]
        if (sig_id and sig_id != stream_id) or (not sig_id and index != tx_index):
            return None, evidence
    expected_ports = {port for flow in flows for port in flow["rx_ports"]}
    observed_ports = expected_ports | analyzer_rows.keys() | {port for _, port in rx_rows}
    for port in observed_ports:
        mapped = sum(row[2] for (_, receiver), row in rx_rows.items() if receiver == port)
        if analyzer_rows.get(port) != mapped:
            return None, evidence

    output = []
    for position, flow in enumerate(flows):
        index, stream_id, tx = tx_rows[position]
        tx_port = flow["tx_port"]
        generator = generator_rows.get(tx_port)
        if generator is None:
            return None, evidence
        raw_duration, gen_tx = generator
        if raw_duration < 0 or gen_tx != sum(
                tx_rows[i][2] for i, item in enumerate(flows) if item["tx_port"] == tx_port):
            return None, evidence
        duration = raw_duration / units_per_second if raw_duration and units_per_second else None
        for port in flow["rx_ports"]:
            rx_row = rx_rows.get((position, port))
            if rx_row is None:
                # Missing stream rows count as zero only when the validated
                # subscription state and independent analyzer counters support it.
                if state not in zero_rx_states:
                    return None, evidence
                signed = duplicate = rx = 0
                avg, low, high = None, None, None
            else:
                signed, duplicate = rx_row[2:4]
                rx = signed - duplicate
                avg, low, high = latency_fields(rx_row[4]) if rx else (None, None, None)
            wrong_port = sum(row[2] for (idx, receiver), row in rx_rows.items()
                             if idx == position and receiver not in flow["rx_ports"])
            output.append({
                "id": flow["id"], "tx_port": tx_port, "rx_port": port,
                "frame_size_bytes": flow["frame_size_bytes"], "stream_index": index,
                "stream_id": stream_id, "tx_frames": tx, "rx_frames": rx,
                "rx_sig_frames": signed, "duplicate_frames": duplicate,
                "wrong_port_sig_frames": wrong_port, "loss_frames": max(0, tx - rx),
                "tx_duration_raw": raw_duration, "tx_duration_sec": duration,
                "tx_fps": tx / duration if duration else None,
                "rx_fps": rx / duration if duration else None,
                "latency_avg_us": avg, "latency_min_us": low, "latency_max_us": high,
            })
    return output, evidence
