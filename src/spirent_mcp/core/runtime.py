"""Process-level helpers shared by the thin MCP server (tool boundary, sessions).

Keeping these out of ``server.py`` keeps the tool surface file inside the
300-line budget; they are operations, not a new abstraction layer.
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any

from ..backends.base import Backend
from ..backends.fake import FakeBackend
from ..backends.native_tcl import NativeTclBackend
from ..config import Config
from .errors import MCPError
from .models import Session, Traffic
from .safety import allowlisted


def guard(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Convert MCPError to its envelope; never leak a traceback to the client."""
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except MCPError as exc:
            return exc.envelope()
        except Exception as exc:  # noqa: BLE001 - last-resort tool boundary
            return MCPError("E_INTERNAL", f"{type(exc).__name__}: {exc}",
                            stage="internal",
                            state_changed="unknown").envelope()

    return wrapper


def new_backend(config: Config) -> Backend:
    """Build the backend selected by config; tests monkeypatch the server factory."""
    if config.backend == "native":
        return NativeTclBackend(config.tclsh, config.tcl_lib_dir)
    return FakeBackend()


def apply_preflight(session_id: str, session: Session, normalized: list[dict[str, Any]],
                    allowlist: list[str], lock: threading.Lock) -> str:
    """Find a covering reservation and verify no existing traffic is running."""
    ports = {flow["tx_port"] for flow in normalized}
    for flow in normalized:
        ports.update(flow["rx_ports"])
    allowlisted(sorted(ports), allowlist)
    with lock:
        resv_id = next((rid for rid, held in session.reservations.items()
                        if ports <= set(held)), None)
    if resv_id is None:
        raise MCPError("E_PORT_NOT_RESERVED",
                       f"no reservation covers ports {sorted(ports)}",
                       stage="preflight", object=",".join(sorted(ports)),
                       next_actions=[{"tool": "stc_reserve",
                                      "args": {"session_id": session_id,
                                               "ports": sorted(ports)}}])
    if session.traffics:
        # A time-limited traffic may have stopped on its own; refresh our view
        # from the backend before refusing the apply.
        if session.backend.stop_evidence().get("traffic_stopped") is True:
            with lock:
                for item in session.traffics.values():
                    if item.status == "RUNNING":
                        item.status = "STOPPED"
    running = [item for item in session.traffics.values()
               if item.status == "RUNNING"]
    if running:
        raise MCPError("E_TRAFFIC_RUNNING",
                       f"session already runs traffic {running[0].traffic_id}; "
                       "stop it before applying a new one",
                       stage="apply", object=running[0].traffic_id,
                       state_changed="no",
                       next_actions=[{"tool": "stc_stop",
                                      "args": {"traffic_id": running[0].traffic_id}}])
    return resv_id


def stop_capture(session: Session, traffic: Traffic, output_dir: Path,
                 lock: threading.Lock) -> dict[str, Any]:
    """Stop an active capture and return its evidence; never raises."""
    try:
        result = session.backend.capture_stop(
            list(traffic.capture_ports), str(output_dir / "captures"),
            traffic.traffic_id)
    except MCPError as exc:
        return {"ok": False, "code": exc.code, "message": exc.message}
    with lock:
        traffic.capture_ports = []
    return result


def close_sessions(sessions: dict[str, Session], lock: threading.Lock) -> None:
    """Best-effort teardown so a stdio server exit does not leak tclsh children."""
    with lock:
        pending = list(sessions.values())
        sessions.clear()
    for session in pending:
        try:
            session.backend.disconnect()
        except Exception:  # noqa: BLE001 - shutdown must not raise
            pass
