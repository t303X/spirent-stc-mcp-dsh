"""Thin v0 MCP server: eight Spirent TestCenter call tools (see THIN_V0.md)."""
from __future__ import annotations

import atexit
import os
import platform
import threading
import uuid
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from . import __version__
from .backends.base import Backend
from .backends.native_support import load_verification
from .config import CONFIG, verification_path
from .core.errors import MCPError
from .core.flows import normalize_flows
from .core.models import Session, Traffic
from .core.runtime import apply_preflight, close_sessions, guard, new_backend, stop_capture
from .core.safety import allowlisted, validate_chassis, validate_locations, validate_start

mcp = FastMCP("spirent-stc")


_LOCK = threading.Lock()
_SESSIONS: dict[str, Session] = {}


def _new_backend() -> Backend:
    """Build the backend selected by config; tests monkeypatch this factory."""
    return new_backend(CONFIG)


def _get_session(session_id: str) -> Session:
    with _LOCK:
        session = _SESSIONS.get(session_id)
    if session is None:
        raise MCPError("E_SESSION_NOT_FOUND", f"unknown session: {session_id!r}",
                       stage="session", object=session_id,
                       next_actions=[{"tool": "stc_discover", "args": {}}])
    return session


def _get_traffic(traffic_id: str) -> Traffic:
    with _LOCK:
        for session in _SESSIONS.values():
            traffic = session.traffics.get(traffic_id)
            if traffic is not None:
                return traffic
    raise MCPError("E_TRAFFIC_NOT_FOUND", f"unknown traffic: {traffic_id!r}",
                   stage="traffic", object=traffic_id)


def _stop_capture(session: Session, traffic: Traffic) -> dict[str, Any]:
    """Stop an active capture and return its evidence; never raises."""
    return stop_capture(session, traffic, CONFIG.output_dir, _LOCK)


atexit.register(close_sessions, _SESSIONS, _LOCK)


@mcp.tool()
@guard
def stc_env() -> dict[str, Any]:
    """Return local version, tclsh/lib paths and backend name (no chassis)."""
    tclsh_exists = os.path.isfile(CONFIG.tclsh)
    lib_exists = os.path.isdir(CONFIG.tcl_lib_dir)
    return {
        "ok": True,
        "server": {"name": "spirent-stc", "version": __version__,
                   "python": platform.python_version()},
        "backend": CONFIG.backend,
        "tclsh": {"path": CONFIG.tclsh, "exists": tclsh_exists},
        "tcl_lib_dir": {"path": CONFIG.tcl_lib_dir, "exists": lib_exists},
        "native_ready": tclsh_exists and lib_exists,
        "native_verified_ops": sorted(load_verification(
            verification_path("native_verification.json"))) if CONFIG.backend == "native" else [],
        "chassis_default": CONFIG.chassis,
        "port_allowlist": CONFIG.port_allowlist,
    }


@mcp.tool()
@guard
def stc_discover(chassis: str) -> dict[str, Any]:
    """Connect to *chassis* and return session_id, ports and licenses."""
    target = validate_chassis(chassis)
    backend = _new_backend()
    try:
        info = backend.connect(target)
        ports = backend.inventory()
        licenses = backend.licenses()
    except MCPError:
        try:
            backend.disconnect()
        except Exception:  # noqa: BLE001 - keep the original failure
            pass
        raise
    session_id = "sess-" + uuid.uuid4().hex[:12]
    stale: list[Session] = []
    with _LOCK:
        for old_id, existing in list(_SESSIONS.items()):
            if existing.chassis == target:
                stale.append(_SESSIONS.pop(old_id))
    for old in stale:
        try:
            old.backend.disconnect()
        except Exception:  # noqa: BLE001 - keep the new session usable
            pass
    with _LOCK:
        _SESSIONS[session_id] = Session(
            session_id=session_id, chassis=target, backend=backend)
    return {"ok": True, "session_id": session_id, "chassis": target,
            "backend": CONFIG.backend, "version": info.get("version"),
            "ports": ports, "licenses": licenses, "port_count": len(ports)}


@mcp.tool()
@guard
def stc_reserve(
    session_id: str,
    ports: list[str],
    action: Literal["reserve", "release"] = "reserve",
) -> dict[str, Any]:
    """Reserve or release ports for a discovered session."""
    session = _get_session(session_id)
    locations = validate_locations(ports)
    allowlisted(locations, CONFIG.port_allowlist)
    if action == "reserve":
        resv_id = session.backend.reserve(locations)
        with _LOCK:
            session.reservations[resv_id] = list(locations)
        return {"ok": True, "action": "reserve", "session_id": session_id,
                "reservation_id": resv_id, "ports": locations, "state": "RESERVED"}
    if action == "release":
        wanted = set(locations)
        with _LOCK:
            resv_id = next((rid for rid, held in session.reservations.items()
                            if set(held) == wanted), None)
        if resv_id is None:
            raise MCPError("E_NOT_RESERVED",
                           f"no reservation for ports {locations} in {session_id}",
                           stage="preflight", object=",".join(locations))
        if any(item.status == "RUNNING" for item in session.traffics.values()):
            raise MCPError("E_TRAFFIC_RUNNING",
                           "release refused: a traffic is still RUNNING; stop it first",
                           stage="preflight", object=",".join(locations),
                           state_changed="no",
                           next_actions=[{"tool": "stc_stop", "args": {}}])
        session.backend.release(resv_id)
        with _LOCK:
            session.reservations.pop(resv_id, None)
        return {"ok": True, "action": "release", "session_id": session_id,
                "reservation_id": resv_id, "ports": locations}
    raise MCPError("E_INVALID_ARGUMENT",
                   f"action must be 'reserve' or 'release', got {action!r}",
                   stage="preflight", object=str(action))


@mcp.tool()
@guard
def stc_apply(session_id: str, flows: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply flows (rate_pct/rate_fps/rate_l2_bps required) -> traffic_id."""
    session = _get_session(session_id)
    normalized = normalize_flows(flows)
    resv_id = apply_preflight(session_id, session, normalized, CONFIG.port_allowlist, _LOCK)
    traffic_id = session.backend.apply(normalized)
    with _LOCK:
        # The backend rebuilds its project on every apply, so earlier traffic
        # ids no longer exist on the instrument: drop them instead of keeping
        # stale handles that would hit a different project.
        session.traffics.clear()
        session.traffics[traffic_id] = Traffic(
            traffic_id=traffic_id, session_id=session_id,
            reservation_id=resv_id, status="APPLIED")
    return {"ok": True, "session_id": session_id, "traffic_id": traffic_id,
            "reservation_id": resv_id, "flow_count": len(normalized),
            "status": "APPLIED"}


@mcp.tool()
@guard
def stc_start(traffic_id: str, duration_sec: float,
              capture_ports: list[str] | None = None,
              burst_size: int | None = None) -> dict[str, Any]:
    """Start traffic for *duration_sec* seconds, optionally capturing ports.

    With *burst_size* the generator sends one burst of that many frames per
    flow (duration_sec is kept as the API contract value).
    """
    traffic = _get_traffic(traffic_id)
    duration, burst, capture = validate_start(duration_sec, burst_size, capture_ports)
    session = _get_session(traffic.session_id)
    if capture:
        session.backend.capture_start(capture)
        with _LOCK:
            traffic.capture_ports = capture
    try:
        session.backend.start(traffic_id, duration, burst_size=burst)
    except MCPError:
        if capture:
            _stop_capture(session, traffic)
        raise
    with _LOCK:
        traffic.status = "RUNNING"
        traffic.burst_size = burst
    result: dict[str, Any] = {
        "ok": True, "traffic_id": traffic_id, "session_id": traffic.session_id,
        "status": "RUNNING", "duration_sec": duration,
        "capture": {"ports": capture, "state": "CAPTURING"} if capture else None}
    if burst is not None:
        result["burst_size"] = burst
    return result


@mcp.tool()
@guard
def stc_stop(traffic_id: str) -> dict[str, Any]:
    """Stop traffic and return stopped=confirmed|unconfirmed."""
    traffic = _get_traffic(traffic_id)
    session = _get_session(traffic.session_id)
    result = session.backend.stop(traffic_id)
    stopped = result.get("stopped")
    if stopped not in ("confirmed", "unconfirmed"):
        raise MCPError(
            "E_INTERNAL",
            f"backend.stop returned invalid stopped={stopped!r}; "
            "expected confirmed or unconfirmed",
            stage="traffic",
            object=traffic_id,
            state_changed="unknown",
            next_actions=["检查 backend.stop 实现，并人工确认 Generator.State"],
        )
    if stopped == "confirmed":
        with _LOCK:
            traffic.status = "STOPPED"
    capture = _stop_capture(session, traffic) if traffic.capture_ports else None
    return {"ok": True, "traffic_id": traffic_id, "session_id": traffic.session_id,
            "stopped": stopped, "evidence": result.get("evidence"),
            "manual_steps": result.get("manual_steps", []), "capture": capture}


@mcp.tool()
@guard
def stc_stats(traffic_id: str) -> dict[str, Any]:
    """Return raw tx/rx/loss counters, latency/jitter (us) and per-port rows."""
    traffic = _get_traffic(traffic_id)
    session = _get_session(traffic.session_id)
    data = session.backend.stats(traffic_id)
    return {"ok": True, "traffic_id": traffic_id, "session_id": traffic.session_id,
            **data}


@mcp.tool()
@guard
def stc_panic(session_id: str, release_ports: bool = False) -> dict[str, Any]:
    """Independent emergency stop; release ports only when explicitly asked."""
    session = _get_session(session_id)
    captures = {traffic_id: _stop_capture(session, traffic)
                for traffic_id, traffic in list(session.traffics.items())
                if traffic.capture_ports}
    result = session.backend.panic(release_ports)
    stopped = result.get("stopped")
    released = list(result.get("released_ports") or [])
    with _LOCK:
        if released:
            session.reservations.clear()
        if stopped == "confirmed":
            for traffic in session.traffics.values():
                if traffic.status == "RUNNING":
                    traffic.status = "STOPPED"
    payload = {"ok": True, "session_id": session_id, "stopped": stopped,
               "ports_released": result.get("ports_released", False),
               "released_ports": result.get("released_ports", []),
               "evidence": result.get("evidence"),
               "manual_steps": result.get("manual_steps", [])}
    if captures:
        payload["captures"] = captures
    return payload


def main() -> None:
    """Run the stdio MCP server."""
    mcp.run()


if __name__ == "__main__":
    main()
