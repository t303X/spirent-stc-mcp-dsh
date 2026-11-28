"""Safety helpers: port allowlist and chassis/location validation."""
from __future__ import annotations

import math
import os
import re
from typing import Any

from .errors import MCPError


def allowlisted(locations: list[str],
                allowlist: list[str] | None = None) -> None:
    """Reject ports outside the allowlist with E_PORT_NOT_ALLOWLISTED.

    ``allowlist=None`` reads STC_PORT_ALLOWLIST at call time (comma separated).
    An explicitly supplied list, including ``[]``, takes precedence. An empty
    or blank-only allowlist allows every location.
    """
    if allowlist is None:
        raw = os.environ.get("STC_PORT_ALLOWLIST", "").strip()
        allowed = {x.strip() for x in raw.split(",") if x.strip()}
    else:
        allowed = {x.strip() for x in allowlist if isinstance(x, str) and x.strip()}
    if not allowed:
        return
    bad = [x for x in locations if x not in allowed]
    if bad:
        raise MCPError("E_PORT_NOT_ALLOWLISTED",
                       f"ports not in allowlist: {bad}",
                       stage="preflight", object=",".join(bad))


_LOCATION_RE = re.compile(r"^\d+/\d+/\d+$")
# A chassis is a hostname or IPv4 literal, optionally with a port.  The pattern
# is deliberately strict because the native backend embeds the value in a Tcl
# command: braces, spaces, semicolons and backslashes must never get through.
_CHASSIS_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62})(?::\d{1,5})?$")


def validate_location(value: Any, *, field: str = "port",
                      stage: str = "preflight") -> str:
    """Validate one TestCenter port location (``<slot>/<port>/<subport>``)."""
    if not isinstance(value, str) or not _LOCATION_RE.match(value):
        raise MCPError("E_PORT_INVALID",
                       f"{field} must match ^\\d+/\\d+/\\d+$, got {value!r}",
                       stage=stage, object=str(value))
    return value


def validate_locations(values: Any, *, field: str = "ports",
                       stage: str = "preflight") -> list[str]:
    """Validate a non-empty list of port locations and reject duplicates."""
    if not isinstance(values, list) or not values:
        raise MCPError("E_PORT_INVALID",
                       f"{field} must be a non-empty list of port locations",
                       stage=stage, object=field)
    locations = [validate_location(value, field=f"{field}[{index}]", stage=stage)
                 for index, value in enumerate(values)]
    duplicates = sorted({loc for loc in locations if locations.count(loc) > 1})
    if duplicates:
        raise MCPError("E_PORT_INVALID",
                       f"{field} contains duplicate ports {duplicates}",
                       stage=stage, object=",".join(duplicates))
    return locations


def validate_start(duration_sec: float, burst_size: int | None,
                   capture_ports: list[str] | None) -> tuple[float, int | None, list[str]]:
    """Validate and normalize the duration, burst, and capture options for stc_start."""
    if (isinstance(duration_sec, bool) or not isinstance(duration_sec, (int, float))
            or not math.isfinite(float(duration_sec))
            or not 0 < float(duration_sec) <= 86400):
        raise MCPError("E_DURATION_INVALID",
                       f"duration_sec must be a finite number in (0, 86400], "
                       f"got {duration_sec!r}",
                       stage="start", object=str(duration_sec))
    duration = float(duration_sec)
    burst: int | None = None
    if burst_size is not None:
        if (isinstance(burst_size, bool) or not isinstance(burst_size, int)
                or not 1 <= burst_size <= 10000):
            raise MCPError("E_BURST_INVALID",
                           f"burst_size must be an integer in [1, 10000], "
                           f"got {burst_size!r}",
                           stage="start", object=str(burst_size))
        burst = int(burst_size)
    capture = validate_locations(capture_ports) if capture_ports else []
    return duration, burst, capture


def validate_chassis(chassis: Any) -> str:
    """Validate a chassis hostname/IP; never splice user text into Tcl."""
    target = chassis.strip() if isinstance(chassis, str) else ""
    if not _CHASSIS_RE.match(target):
        raise MCPError("E_CHASSIS_INVALID",
                       f"chassis must be a hostname or IPv4 address, got {chassis!r}",
                       stage="discover", object=str(chassis))
    return target

