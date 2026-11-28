"""Shared fixtures for the offline backend: scenario, line-rate maths, metrics."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

LINE_RATE_BPS = 1_000_000_000.0
L2_OVERHEAD_BYTES = 20


@dataclass
class FakeScenario:
    """Faults the offline backend can inject."""

    ports: list[str] = field(default_factory=lambda: ["1/1/1", "1/1/2"])
    bus_ports: set[str] = field(default_factory=set)
    license_missing: bool = False
    loss_pct: float = 0.0
    stop_unconfirmed: bool = False
    latency_us: float = 100.0
    max_burst_frames: int = 20
    loss_above_rate_pct: float | None = None


def flow_fps(flow: dict[str, Any]) -> float:
    """Frames per second for a normalised flow (fake line rate 1 Gbps)."""
    bits_per_frame = (flow["frame_size_bytes"] + L2_OVERHEAD_BYTES) * 8
    if "rate_fps" in flow:
        return float(flow["rate_fps"])
    if "rate_l2_bps" in flow:
        return float(flow["rate_l2_bps"]) / bits_per_frame
    return float(flow["rate_pct"]) / 100.0 * LINE_RATE_BPS / bits_per_frame


def flow_latency(
        scenario: FakeScenario, flow: dict[str, Any],
        rx_frames: int) -> tuple[float | None, float | None, float | None]:
    """Deterministic simulated latency in microseconds (None before rx)."""
    if not rx_frames:
        return None, None, None
    avg = round(scenario.latency_us + flow["frame_size_bytes"] / 32.0, 3)
    return avg, round(avg - 10.0, 3), round(avg + 20.0, 3)



def flow_jitter(
        flow: dict[str, Any],
        rx_frames: int) -> tuple[float | None, float | None, float | None]:
    """Deterministic simulated jitter in microseconds (None before rx)."""
    if not rx_frames:
        return None, None, None
    avg = round(2.0 + flow["frame_size_bytes"] / 256.0, 3)
    return avg, round(avg * 0.5, 3), round(avg * 2.0, 3)


def traffic_stats(
    scenario: FakeScenario, flows: list[dict[str, Any]], elapsed: float,
    generator_state: str, burst: int | None,
) -> dict[str, Any]:
    """Compute simulated exact-path, port and aggregate statistics."""
    per_flow: list[dict[str, Any]] = []
    per_port: dict[str, dict[str, Any]] = {}
    total_tx = 0
    total_rx = 0
    latency_total = 0.0
    latency_min: float | None = None
    latency_max: float | None = None
    jitter_total = 0.0
    jitter_min: float | None = None
    jitter_max: float | None = None
    for flow in flows:
        if burst is not None:
            tx_frames = burst
            rx_frames = min(tx_frames, scenario.max_burst_frames)
            if scenario.loss_pct:
                rx_frames = int(rx_frames * (1.0 - scenario.loss_pct / 100.0))
        else:
            tx_frames = int(flow_fps(flow) * elapsed)
            rx_frames = int(tx_frames * (1.0 - scenario.loss_pct / 100.0))
            threshold = scenario.loss_above_rate_pct
            if (threshold is not None and flow.get("rate_pct") is not None
                    and flow["rate_pct"] > threshold):
                rx_frames = 0
        avg_us, min_us, max_us = flow_latency(scenario, flow, rx_frames)
        jit_avg, jit_min, jit_max = flow_jitter(flow, rx_frames)
        per_flow.append({
            "id": flow["id"], "tx_frames": tx_frames,
            "tx_port": flow["tx_port"],
            "rx_port": flow["rx_ports"][0] if len(flow["rx_ports"]) == 1 else None,
            "tx_duration_sec": elapsed,
            "tx_fps": tx_frames / elapsed if elapsed else None,
            "rx_fps": rx_frames / elapsed if elapsed else None,
            "rx_frames": rx_frames, "loss_frames": tx_frames - rx_frames,
            "duplicate_frames": 0, "wrong_port_sig_frames": 0,
            "frame_size_bytes": flow["frame_size_bytes"],
            "elapsed_sec": round(elapsed, 6),
            "latency_avg_us": avg_us, "latency_min_us": min_us,
            "latency_max_us": max_us,
            "jitter_avg_us": jit_avg, "jitter_min_us": jit_min,
            "jitter_max_us": jit_max})
        tx_row = per_port.setdefault(
            flow["tx_port"], {"port": flow["tx_port"],
                              "tx_frames": 0, "rx_frames": 0})
        tx_row["tx_frames"] += tx_frames
        rx_ports = flow["rx_ports"]
        base, extra = divmod(rx_frames, len(rx_ports))
        for position, port in enumerate(rx_ports):
            rx_row = per_port.setdefault(
                port, {"port": port, "tx_frames": 0, "rx_frames": 0})
            rx_row["rx_frames"] += base + (1 if position < extra else 0)
        total_tx += tx_frames
        total_rx += rx_frames
        if rx_frames:
            latency_total += avg_us * rx_frames
            latency_min = min_us if latency_min is None else min(latency_min, min_us)
            latency_max = max_us if latency_max is None else max(latency_max, max_us)
            jitter_total += jit_avg * rx_frames
            jitter_min = jit_min if jitter_min is None else min(jitter_min, jit_min)
            jitter_max = jit_max if jitter_max is None else max(jitter_max, jit_max)
    loss_frames = total_tx - total_rx
    loss_pct = (round(loss_frames / total_tx * 100.0, 6)
                if total_tx else None)
    return {
        "generator_state": generator_state, "elapsed_sec": round(elapsed, 6),
        "tx_frames": total_tx, "rx_frames": total_rx,
        "loss_frames": loss_frames, "loss_pct": loss_pct,
        "latency_avg_us": round(latency_total / total_rx, 3) if total_rx else None,
        "latency_min_us": latency_min, "latency_max_us": latency_max,
        "jitter_avg_us": round(jitter_total / total_rx, 3) if total_rx else None,
        "jitter_min_us": jitter_min, "jitter_max_us": jitter_max,
        "per_port": [per_port[key] for key in sorted(
            per_port, key=lambda item: tuple(
                int(part) for part in item.split("/")))],
        "per_port_level": "port",
        "per_port_unmapped": 0,
        "per_flow": per_flow, "source": "fake"}
