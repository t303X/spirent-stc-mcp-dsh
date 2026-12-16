"""Evaluate live TestCenter measurements against thresholds and build wiring summaries."""
from __future__ import annotations

import math
from collections import Counter
from typing import Any

from .methodology_models import FIELDS, metadata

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


def _missing_benchmark_point(params: dict, rows: list[dict]) -> dict | None:
    """Check the requested matrix, including combinations missing from the result table."""
    if not params.get("frame_sizes"):
        return None
    loads = params.get("loads_pct")
    trials = params.get("trials", 1)
    measured = {
        (
            _extract_numeric(row, ("frame_size",)),
            _extract_numeric(row, ("load_pct",)) if loads else None,
            _extract_numeric(row, ("trial", "iteration")) if trials > 1 else 1,
        )
        for row in rows
    }
    for size in params["frame_sizes"]:
        for load in loads or (None,):
            for trial in range(1, trials + 1):
                if (size, load, trial) not in measured:
                    point = {"frame_size": size, "trial": trial}
                    if loads:
                        point["load_pct"] = load
                    return point
    return None


def _evaluate_threshold(params: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[str, dict]:
    threshold = params["threshold"]
    metric = threshold["metric"]
    comparison = threshold["comparison"]
    target = float(threshold["value"])
    candidates = _METRIC_KEYS.get(metric, (metric,))
    checked = 0
    failures: list[dict[str, Any]] = []
    missing_rows: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        raw_fj = row.get("failed_joins")
        fj_num = _extract_numeric(row, ("failed_joins",))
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
        checked += 1
        if value >= 0 and (value >= target if comparison == "at_least" else value <= target):
            continue
        entry = {"row": index, "value": value, "passed": False}
        if value < 0:
            entry["reason"] = "negative measurement"
        for tag in ("frame_size", "load_pct", "error_type", "group_count"):
            if tag in row:
                entry[tag] = row[tag]
        failures.append(entry)
    details = {
        "metric": metric,
        "comparison": comparison,
        "target": target,
        "checked_rows": checked,
        "failures": failures,
    }
    if metric == "learning_fps" and params.get("learning_rate", {}).get("mac_count") == 1:
        details["scope"] = (
            "Single-address baseline. The vendor search setting does not demonstrate "
            "sustained learning of distinct MAC addresses."
        )
    if missing_rows:
        details.update(reason=f"missing metric {metric!r}", missing=missing_rows)
    if failures:
        return "FAIL", details
    if missing_rows:
        return "NOT_EVALUATED", details
    missing = _missing_benchmark_point(params, rows)
    if missing:
        details.update(reason="missing requested benchmark result", missing_point=missing)
        return "NOT_EVALUATED", details
    return "PASS", details


def _evaluate_traffic(params: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[str, dict]:
    expect = params.get("expect") or {}
    max_loss = params.get("max_loss_pct")
    max_latency = params.get("max_latency_us")
    if not expect and max_loss is None and max_latency is None:
        return "OBSERVED", {"evaluated": False, "reason": "no traffic criteria configured"}

    port_rows = {
        row["port"]: row for row in rows if row.get("row_type") == "port" and "port" in row
    }
    stream_rows = [row for row in rows if row.get("row_type") == "stream"]
    failures: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for port, role in expect.items():
        prow = port_rows.get(port, {})
        rx_sig = _extract_numeric(prow, ("rx_sig_frames",))
        if rx_sig is None or rx_sig < 0:
            missing.append({
                "port": port, "role": role, "reason": "invalid or missing rx_sig_frames",
            })
        elif (role == "receive") != (rx_sig > 0):
            failures.append({
                "port": port,
                "role": role,
                "rx_sig_frames": rx_sig,
                "rx_total_frames": _extract_numeric(prow, ("rx_total_frames",)),
                "reason": ("expected signature frames on receive port, got 0"
                           if role == "receive"
                           else "unexpected signature frames received on silent port"),
            })

    def paths(streams: list[dict]) -> Counter:
        return Counter((s.get("tx_port"), tuple(sorted(s.get("rx_ports") or ()))) for s in streams)

    # A silent receiver proves nothing unless every test stream was actually transmitted.
    configured = params.get("streams")
    if not stream_rows or (configured and paths(configured) != paths(stream_rows)):
        missing.append({"reason": "stream statistics do not cover the configured paths"})
    if (max_loss is not None or max_latency is not None) and not any(
        s.get("rx_ports") for s in stream_rows
    ):
        missing.append({"reason": "no receiving stream rows collected for stream thresholds"})
    aggregate = params.get("loss_scope") == "aggregate" and max_loss is not None
    missing_latency: list[dict[str, Any]] = []
    expected_total = lost_total = 0.0
    for srow in stream_rows:
        stream = {
            "stream": srow.get("name") or srow.get("stream_id"),
            "tx_port": srow.get("tx_port"),
        }
        rx_ports = srow.get("rx_ports") or ()
        tx_frames = _extract_numeric(srow, ("tx_frames",))
        if tx_frames is None or tx_frames < 0:
            missing.append({**stream, "reason": "invalid or missing tx_frames"})
            continue
        if tx_frames == 0:
            target = failures if rx_ports else missing
            target.append({**stream, "reason": "tx_frames is 0 for test stream"})
            continue

        if not rx_ports:
            continue
        if max_latency is not None:
            latency = _extract_numeric(srow, ("max_latency_us",))
            received = _extract_numeric(srow, ("rx_frames",))
            if received is None or received <= 0 or latency is None or latency < 0:
                missing_latency.append({
                    **stream, "reason": "max_latency_us needs received frames and a valid maximum",
                })
            elif latency > max_latency:
                failures.append({
                    **stream, "max_latency_us": latency, "limit_us": max_latency,
                    "reason": "stream latency exceeded max_latency_us",
                })
        if max_loss is not None and not aggregate:
            loss = _extract_numeric(srow, ("frame_loss_pct", "percent_loss"))
            if loss is None or loss < 0:
                missing.append({**stream, "reason": "invalid or missing frame_loss_pct"})
            elif loss > max_loss:
                failures.append({
                    **stream, "frame_loss_pct": loss, "max_loss_pct": max_loss,
                    "reason": "frame loss exceeded max_loss_pct",
                })
        rx_by_port = srow.get("rx_by_port")
        if not isinstance(rx_by_port, dict) or not rx_by_port:
            # Port totals cannot prove which stream arrived, or that every copy arrived.
            rx_total = _extract_numeric(srow, ("rx_frames",))
            if rx_total == 0 and any(expect.get(p) == "receive" for p in rx_ports):
                failures.append({**stream, "reason": "expected stream received 0 frames"})
                continue
            if len(rx_ports) == 1 and rx_total is not None:
                rx_by_port = {rx_ports[0]: rx_total}
            elif len(rx_ports) > 1 or len(stream_rows) > 1 or aggregate:
                if max_loss is not None or any(expect.get(p) == "receive" for p in rx_ports):
                    missing.append({**stream, "reason": "missing stream receiver statistics"})
                continue
            else:
                continue
        lost_copies = 0.0
        for port in rx_ports:
            if max_loss is None and expect.get(port) != "receive":
                continue
            rx = _extract_numeric(rx_by_port, (port,))
            if rx is None or rx < 0:
                issue = {**stream, "rx_port": port, "reason": "missing stream receiver statistics"}
                # A missing receiver in a populated map fails coverage. A null count is unknown.
                target = failures if port not in rx_by_port else missing
                target.append(issue)
                continue
            if expect.get(port) == "receive" and rx == 0:
                failures.append({
                    **stream, "rx_port": port, "rx_frames": rx,
                    "reason": "expected receiver port received 0 frames on stream",
                })
            if aggregate:
                lost_copies += max(0.0, tx_frames - rx)
            elif max_loss is not None:
                per_loss = max(0.0, tx_frames - rx) * 100.0 / tx_frames
                if per_loss > max_loss:
                    failures.append({
                        **stream, "rx_port": port, "frame_loss_pct": per_loss,
                        "max_loss_pct": max_loss,
                        "reason": "per-port stream frame loss exceeded max_loss_pct",
                    })

        if aggregate:
            # Count one expected copy per destination. Extra copies cannot offset losses.
            lost = _extract_numeric(srow, ("frame_lost",))
            expected = tx_frames * len(rx_ports)
            if lost is None or not 0 <= lost <= expected:
                missing.append({**stream, "reason": "invalid or missing frame_lost"})
                continue
            expected_total += expected
            lost_total += max(lost, lost_copies)

    details = {"expect": expect, "max_loss_pct": max_loss, "failures": failures}
    if aggregate and not missing and expected_total:
        pct = 100.0 * lost_total / expected_total
        details.update(loss_scope="aggregate", expected_rx_frames=expected_total,
                       frame_lost=lost_total, frame_loss_pct=pct)
        if pct > max_loss:
            failures.append({"reason": "aggregate frame loss exceeded max_loss_pct",
                             "frame_loss_pct": pct, "max_loss_pct": max_loss})
    if max_latency is not None:
        details["max_latency_us"] = max_latency
        missing.extend(missing_latency)
    if missing:
        details["missing"] = missing
    return ("FAIL" if failures else "NOT_EVALUATED" if missing else "PASS"), details


def _evaluate_protocol(params: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[str, dict]:
    require_up = params.get("require_protocol_up")
    if require_up is None:
        require_up = True
    has_streams = bool(params.get("streams"))
    has_traffic_criteria = bool(
        params.get("expect") or params.get("max_loss_pct") is not None
        or params.get("max_latency_us") is not None
    )
    if not require_up and not (has_streams and has_traffic_criteria):
        return "OBSERVED", {
            "evaluated": False,
            "reason": "require_protocol_up=false and no stream thresholds",
        }

    protocol_rows = [row for row in rows if row.get("row_type") == "protocol"]
    failures: list[dict[str, Any]] = []
    missing = []
    if require_up:
        requested = params.get("sessions") or ([params] if params.get("protocol") else [])
        measured = {(row.get("protocol"), row.get("port")) for row in protocol_rows}
        for session in requested:
            if (session["protocol"], session["port"]) not in measured:
                missing.append({"protocol": session["protocol"], "port": session["port"]})
        if not protocol_rows and not requested:
            missing.append({"reason": "no protocol session rows collected"})
        for row in protocol_rows:
            proto = row.get("protocol")
            session = {"protocol": proto, "port": row.get("port")}
            if proto == "dhcp":
                field, expected = "currently_bound", row.get("num_sessions")
                observed = _extract_numeric(row, (field,))
            elif proto in ("bgp", "ospf"):
                field, expected = (("router_state", "ESTABLISHED") if proto == "bgp"
                                   else ("adjacency_status", "FULL"))
                observed = (row.get(field) or "").upper()
            else:
                missing.append(session)
                continue
            if not expected or observed in (None, ""):
                missing.append({**session, "field": field})
            elif observed != expected:
                failures.append({**session, field: observed, "expected": expected})

    traffic_detail: dict[str, Any] = {}
    t_verdict = "PASS"
    if has_streams and has_traffic_criteria:
        t_verdict, traffic_detail = _evaluate_traffic(params, rows)
        if t_verdict == "FAIL":
            failures.extend(traffic_detail.get("failures", []))

    if missing:
        t_verdict = "NOT_EVALUATED"
    return ("FAIL" if failures else t_verdict), {
        "missing": missing,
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

    if method in {"rfc2544", "rfc2889", "native"} and params.get("threshold") is not None:
        return _evaluate_threshold(params, rows)
    if method in {"traffic", "native"}:
        return _evaluate_traffic(params, rows)
    if method == "protocol":
        return _evaluate_protocol(params, rows)
    if method == "fib":
        from . import fib

        return fib.evaluate(params, rows)
    if method in {"rfc2544", "rfc2889", "convergence"}:
        return "OBSERVED", {"evaluated": False, "reason": "no threshold configured"}

    return "OBSERVED", {"evaluated": False, "reason": f"unrecognized method {method!r}"}


def build_wiring_summary(
    lab_profile: dict[str, Any], method: str, params: dict[str, Any],
) -> dict[str, Any]:
    """Build deterministic physical port role and DUT wiring instructions for user confirmation."""
    ports = list(params.get("ports") or [])
    speeds = lab_profile.get("port_speed_bps") or {}
    media = lab_profile.get("media") or {}
    peers = lab_profile.get("expected_peers") or {}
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
    elif method == "methodology":
        key = params["methodology"]
        if key in FIELDS:
            labels = (("BGP 西侧", "BGP 东侧") if key == "RTRSCALEBGP"
                      else ("DHCPv4 客户端", "DHCPv4 服务器"))
            for port, role in zip(ports, labels, strict=True):
                add_role(port, role)
        else:
            # Archived receipts retain group keys even if the package was later removed.
            try:
                groups = metadata(key)["port_groups"]
            except (OSError, ValueError):
                groups = []
            names = {g["property"]: g["display_name"] for g in groups}
            tags = {g["property"]: [p["tag_name"] for p in g["ports"]]
                    for g in groups if g.get("enable_unique_tags")}
            for name, members in params["port_groups"].items():
                for i, port in enumerate(members):
                    role = names.get(name) or name
                    if i < len(tags.get(name, [])):
                        role += " / " + tags[name][i]
                    add_role(port, role)
    elif method in {"convergence", "fib", "http"}:
        labels = (("TX/RX (HTTP 客户端)", "TX/RX (HTTP 服务端)") if method == "http"
                  else ("TX (业务入口)", "RX (主出口)", "RX (备用出口)"))
        for port, label in zip(ports, labels, strict=False):
            add_role(port, label)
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
            **({"expected_peer": peers[port]} if port in peers else {}),
            **({"media": media[port]} if port in media else {}),
        }
        for port in ports
    ]
    return {
        "chassis": lab_profile.get("chassis"),
        "ports": port_rows,
        "dut_connection_note": "请按各仪表口角色接入被测设备（DUT）对应接口并确认链路 UP。",
    }
