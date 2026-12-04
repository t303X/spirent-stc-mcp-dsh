"""Evaluate live TestCenter measurements against thresholds and build wiring summaries."""
from __future__ import annotations

import math
from typing import Any

_METRIC_KEYS: dict[str, tuple[str, ...]] = {
    "throughput_pct": ("throughput_pct",),
    "latency_us": ("max_latency_us", "latency_max_us", "avg_latency_us", "latency_avg_us"),
    "frame_loss_pct": ("frame_loss_pct", "percent_loss", "dropped_frame_pct"),
    "burst_frames": ("burst_frames", "burst_size"),
    "forwarding_fps": ("forwarding_fps", "forwarding_rate"),
    "address_count": ("address_count", "caching_capacity"),
    "learning_fps": ("learning_fps", "learning_rate"),
    "rx_error_frames": ("rx_error_frames", "rx_sig_frames", "rx_frames"),
    "join_latency_us": ("max_join_latency_us", "avg_join_latency_us"),
    "leave_latency_us": ("max_leave_latency_us", "avg_leave_latency_us"),
}


def _extract_numeric(row: dict[str, Any], candidates: tuple[str, ...]) -> float | None:
    for key in candidates:
        if key in row and row[key] is not None:
            value = row[key]
            num: float | None = None
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                num = float(value)
            elif isinstance(value, str):
                try:
                    num = float(value)
                except ValueError:
                    continue
            if num is not None and math.isfinite(num):
                return num
    return None


def _evaluate_threshold(threshold: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[str, dict]:
    metric = threshold["metric"]
    comparison = threshold["comparison"]
    target = float(threshold["value"])
    candidates = _METRIC_KEYS.get(metric, (metric,))
    observed: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    missing_rows: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        raw_fj = row.get("failed_joins")
        fj_num = _extract_numeric({"failed_joins": raw_fj}, ("failed_joins",))
        if (isinstance(raw_fj, bool) and raw_fj) or (fj_num is not None and fj_num > 0):
            failures.append({
                "row": index,
                "failed_joins": raw_fj,
                "reason": "IGMP failed joins > 0",
            })
        value = _extract_numeric(row, candidates)
        if value is None:
            missing_rows.append({
                "row": index,
                "metric": metric,
                "reason": f"metric {metric!r} missing from measured row",
            })
            continue
        passed = value >= 0 and (value >= target if comparison == "at_least" else value <= target)
        entry: dict[str, Any] = {"row": index, "value": value, "passed": passed}
        if value < 0:
            entry["reason"] = "negative measurement"
        for tag in ("frame_size", "load_pct", "error_type", "group_count"):
            if tag in row:
                entry[tag] = row[tag]
        observed.append(entry)
        if not passed:
            failures.append(entry)
    if not observed:
        if failures:
            return "FAIL", {
                "metric": metric,
                "comparison": comparison,
                "target": target,
                "checked_rows": 0,
                "failures": failures,
            }
        return "NOT_EVALUATED", {
            "metric": metric,
            "reason": f"metric {metric!r} missing from measured rows",
        }
    failures.extend(missing_rows)
    verdict = "PASS" if not failures else "FAIL"
    return verdict, {
        "metric": metric,
        "comparison": comparison,
        "target": target,
        "checked_rows": len(observed),
        "failures": failures,
    }


def _evaluate_traffic(params: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[str, dict]:
    expect = params.get("expect") or {}
    max_loss = params.get("max_loss_pct")
    if not expect and max_loss is None:
        return "OBSERVED", {"evaluated": False, "reason": "no expect or max_loss_pct configured"}

    port_rows = {
        row["port"]: row for row in rows if row.get("row_type") == "port" and "port" in row
    }
    stream_rows = [row for row in rows if row.get("row_type") == "stream"]
    failures: list[dict[str, Any]] = []

    for port, role in expect.items():
        prow = port_rows.get(port)
        if prow is None:
            failures.append({"port": port, "role": role, "reason": "missing port statistics"})
            continue
        rx_sig = float(prow.get("rx_sig_frames", 0) or 0)
        rx_total = float(prow.get("rx_total_frames", rx_sig) or 0)
        if role == "receive" and rx_sig <= 0:
            failures.append({
                "port": port,
                "role": role,
                "rx_sig_frames": rx_sig,
                "rx_total_frames": rx_total,
                "reason": "expected signature frames on receive port, got 0",
            })
        elif role == "silent" and rx_sig > 0:
            failures.append({
                "port": port,
                "role": role,
                "rx_sig_frames": rx_sig,
                "rx_total_frames": rx_total,
                "reason": "unexpected signature frames received on silent port",
            })

    expected_streams = [row for row in stream_rows if row.get("rx_ports")]
    for srow in expected_streams:
        tx_frames = float(srow.get("tx_frames", 0) or 0)
        rx_ports = srow.get("rx_ports") or ()
        if (
            "tx_frames" in srow
            and tx_frames <= 0
            and any(expect.get(rp) == "receive" for rp in rx_ports)
        ):
            failures.append({
                "stream": srow.get("name") or srow.get("stream_id"),
                "tx_port": srow.get("tx_port"),
                "reason": "tx_frames is 0 for expected receive stream",
            })
        rx_by_port = srow.get("rx_by_port")
        if isinstance(rx_by_port, dict) and rx_by_port and tx_frames > 0:
            for rx_port in rx_ports:
                if expect.get(rx_port) == "receive" and float(rx_by_port.get(rx_port, 0) or 0) <= 0:
                    failures.append({
                        "stream": srow.get("name") or srow.get("stream_id"),
                        "tx_port": srow.get("tx_port"),
                        "rx_port": rx_port,
                        "rx_frames": float(rx_by_port.get(rx_port, 0) or 0),
                        "reason": "expected receiver port received 0 frames on stream",
                    })

    if max_loss is not None:
        if not expected_streams:
            failures.append({"reason": "max_loss_pct set but no receiving stream rows collected"})
        for srow in expected_streams:
            tx_frames = float(srow.get("tx_frames", 0) or 0)
            loss_pct = _extract_numeric(srow, ("frame_loss_pct", "percent_loss"))
            if tx_frames <= 0:
                failures.append({
                    "stream": srow.get("name") or srow.get("stream_id"),
                    "tx_port": srow.get("tx_port"),
                    "reason": "tx_frames is 0 for expected stream",
                })
            elif loss_pct is None or loss_pct > float(max_loss):
                failures.append({
                    "stream": srow.get("name") or srow.get("stream_id"),
                    "tx_port": srow.get("tx_port"),
                    "frame_loss_pct": loss_pct,
                    "max_loss_pct": float(max_loss),
                    "reason": "frame loss exceeded max_loss_pct",
                })
            else:
                rx_by_port = srow.get("rx_by_port")
                if isinstance(rx_by_port, dict) and rx_by_port:
                    for rx_port in srow.get("rx_ports") or ():
                        rx_raw = rx_by_port.get(rx_port, 0)
                        rx_val = float(rx_raw if rx_raw is not None else 0)
                        per_loss = max(0.0, tx_frames - rx_val) * 100.0 / tx_frames
                        if per_loss > float(max_loss):
                            failures.append({
                                "stream": srow.get("name") or srow.get("stream_id"),
                                "tx_port": srow.get("tx_port"),
                                "rx_port": rx_port,
                                "frame_loss_pct": per_loss,
                                "max_loss_pct": float(max_loss),
                                "reason": "per-port stream frame loss exceeded max_loss_pct",
                            })

    return ("PASS" if not failures else "FAIL"), {
        "expect": expect,
        "max_loss_pct": max_loss,
        "failures": failures,
    }


def _evaluate_protocol(params: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[str, dict]:
    require_up = params.get("require_protocol_up")
    if require_up is None:
        require_up = True
    has_streams = bool(params.get("streams"))
    has_traffic_criteria = bool(params.get("expect") or params.get("max_loss_pct") is not None)
    if not require_up and not (has_streams and has_traffic_criteria):
        return "OBSERVED", {
            "evaluated": False,
            "reason": "require_protocol_up=false and no stream thresholds",
        }

    protocol_rows = [row for row in rows if row.get("row_type") == "protocol"]
    failures: list[dict[str, Any]] = []
    if require_up:
        if not protocol_rows:
            failures.append({"reason": "no protocol session rows collected"})
        for prow in protocol_rows:
            proto = prow.get("protocol")
            port = prow.get("port")
            if proto == "bgp":
                state = str(prow.get("router_state", "")).upper()
                up = state == "ESTABLISHED"
                if not up:
                    failures.append({"protocol": proto, "port": port, "router_state": state,
                                     "expected": "ESTABLISHED"})
            elif proto == "ospf":
                adj = str(prow.get("adjacency_status", "")).upper()
                up = adj == "FULL"
                if not up:
                    failures.append({"protocol": proto, "port": port, "adjacency_status": adj,
                                     "expected": "FULL"})
            elif proto == "dhcp":
                bound = int(prow.get("currently_bound", 0) or 0)
                target = int(prow.get("num_sessions", 0) or 0)
                if target <= 0 or bound != target:
                    failures.append({"protocol": proto, "port": port, "currently_bound": bound,
                                     "num_sessions": target})

    traffic_detail: dict[str, Any] = {}
    if has_streams and has_traffic_criteria:
        t_verdict, traffic_detail = _evaluate_traffic(params, rows)
        if t_verdict == "FAIL":
            failures.extend(traffic_detail.get("failures", []))

    return ("PASS" if not failures else "FAIL"), {
        "require_protocol_up": require_up,
        "protocol_sessions_checked": len(protocol_rows),
        "traffic": traffic_detail or None,
        "failures": failures,
    }


def evaluate_verdict(
    method: str, params: dict[str, Any], rows: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Evaluate measured rows against criteria into PASS, FAIL, OBSERVED, or NOT_EVALUATED."""
    if not rows:
        return "NOT_EVALUATED", {"reason": "no measured rows collected"}

    if method in {"rfc2544", "rfc2889"}:
        threshold = params.get("threshold")
        if threshold is None:
            return "OBSERVED", {"evaluated": False, "reason": "no threshold configured"}
        return _evaluate_threshold(threshold, rows)

    if method == "traffic":
        return _evaluate_traffic(params, rows)

    if method == "protocol":
        return _evaluate_protocol(params, rows)

    if method == "native":
        threshold = params.get("threshold")
        if threshold is not None:
            return _evaluate_threshold(threshold, rows)
        if params.get("expect") or params.get("max_loss_pct") is not None:
            return _evaluate_traffic(params, rows)
        return "OBSERVED", {"evaluated": False, "reason": "no threshold configured"}

    return "OBSERVED", {"evaluated": False, "reason": f"unrecognized method {method!r}"}


def build_wiring_summary(
    lab_profile: dict[str, Any], method: str, params: dict[str, Any],
) -> dict[str, Any]:
    """Build deterministic physical port role and DUT wiring instructions for user confirmation."""
    ports = list(params.get("ports") or [])
    speeds = lab_profile.get("port_speed_bps") or {}
    media = lab_profile.get("media") or {}
    roles: dict[str, list[str]] = {port: [] for port in ports}

    def add_role(port: str, label: str) -> None:
        if port in roles and label not in roles[port]:
            roles[port].append(label)

    if method == "rfc2544":
        direction = params.get("direction", "unidirectional")
        if len(ports) >= 2:
            add_role(ports[0], "TX/RX (测试口)" if direction == "bidirectional" else "TX (发送口)")
            add_role(ports[1], "TX/RX (测试口)" if direction == "bidirectional" else "RX (接收口)")
    elif method == "rfc2889":
        topology = params.get("topology", "pair")
        monitor = params.get("monitor_port") or (
            ports[2] if topology == "pair" and len(ports) == 3 else None
        )
        active = [port for port in ports if port != monitor]
        if topology == "mesh":
            for port in active:
                add_role(port, "TX/RX (全网格互发)")
        elif active:
            direction = params.get("direction", "unidirectional")
            role_a = "TX/RX (测试主口)" if direction == "bidirectional" else "TX (发送口)"
            role_b = "TX/RX (测试口)" if direction == "bidirectional" else "RX (接收口)"
            add_role(active[0], role_a)
            for port in active[1:]:
                add_role(port, role_b)
        if monitor:
            add_role(monitor, "Monitor (泛洪监听口)")
    elif method in {"traffic", "protocol"}:
        sessions = (
            params["sessions"]
            if "sessions" in params
            else ([params] if "protocol" in params else [])
        )
        for session in sessions:
            add_role(session["port"], f"Protocol:{session['protocol'].upper()}")
        for stream in params.get("streams", []):
            add_role(stream["tx_port"], "TX (发流口)")
            for rx_port in stream.get("rx_ports", []):
                add_role(rx_port, "RX (收流口)")
        for host in params.get("hosts") or []:
            if not roles.get(host["port"]):
                add_role(host["port"], "Host (三层主机口)")
        for port, expected in (params.get("expect") or {}).items():
            if expected == "silent":
                add_role(port, "Silent (静默隔离观察口)")
    elif method == "native":
        kind = params.get("kind")
        if kind == "broadcast_forwarding" and ports:
            add_role(ports[0], "TX (广播发送口)")
            for port in ports[1:]:
                add_role(port, "RX (广播接收口)")
        elif kind == "errored_frames_filtering" and ports:
            pattern = params.get("traffic_pattern", "MESH")
            if pattern == "MESH":
                for port in ports:
                    add_role(port, "TX/RX (错帧全网格口)")
            else:
                add_role(ports[0], "TX (错帧发送口)")
                for port in ports[1:]:
                    add_role(port, "RX (错帧接收/过滤口)")
        elif kind == "igmpv2_join_leave" and ports:
            add_role(ports[0], "TX (组播源口)")
            for port in ports[1:]:
                add_role(port, "IGMPv2 Host (入组/离组接收口)")
        else:
            for index, port in enumerate(ports, 1):
                add_role(port, f"Native:{f'port{index}'}")

    port_rows = [
        {
            "port": port,
            "chassis_location": f"{lab_profile.get('chassis')}/{port}",
            "roles": roles[port] or ["Active"],
            "port_speed_bps": speeds.get(port),
            **({"media": media[port]} if port in media else {}),
        }
        for port in ports
    ]
    return {
        "chassis": lab_profile.get("chassis"),
        "ports": port_rows,
        "dut_connection_note": "请按各仪表口角色接入被测设备（DUT）对应接口并确认链路 UP。",
    }
