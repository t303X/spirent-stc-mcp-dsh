"""In-memory session and traffic records shared by the thin tools."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Traffic:
    """A traffic configuration created by ``stc_apply``."""

    traffic_id: str
    session_id: str
    reservation_id: str
    status: str
    capture_ports: list[str] = field(default_factory=list)
    burst_size: int | None = None


@dataclass
class Session:
    """One connected chassis session plus its reservations and traffics.

    ``backend`` is typed loosely so this module never imports the backend layer;
    the server owns the only session dictionary and its lock.
    """

    session_id: str
    chassis: str
    backend: Any
    reservations: dict[str, list[str]] = field(default_factory=dict)
    traffics: dict[str, Traffic] = field(default_factory=dict)
