"""Check lab port scope and vendor chassis identifiers."""
from __future__ import annotations

import re

from .errors import MCPError

_CHASSIS_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62})(?::\d{1,5})?")


def allowlisted(locations: list[str], allowlist: list[str]) -> None:
    allowed = set(allowlist)
    bad = [port for port in locations if port not in allowed]
    if bad:
        raise MCPError("E_PORT_NOT_ALLOWLISTED", f"ports not in lab allowlist: {bad}")


def validate_chassis(chassis: str) -> str:
    target = chassis.strip() if isinstance(chassis, str) else ""
    if not _CHASSIS_RE.fullmatch(target):
        raise MCPError("E_CHASSIS_INVALID", f"Invalid lab chassis: {chassis!r}")
    return target
