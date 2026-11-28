"""Flow and rate validation for ``stc_apply`` (single source of truth).

A flow is a plain dict::

    {
        "name": "flow-1",            # optional, defaults to "flow-<n>", unique
        "tx_port": "1/1/1",          # required
        "rx_ports": ["1/1/2"],       # required, non-empty, no duplicates
        "rate_pct": 10.0,            # exactly one of the three rate keys
        "frame_size_bytes": 64,      # optional, 64..9216
        "src_mac": "00:00:20:00:00:00",   # optional, L2 source
        "dst_mac": "FF:FF:FF:FF:FF:FF",   # optional, L2 destination
        "vlan_id": 100,              # optional, 1..4094, adds one 802.1Q tag
        "src_ip": "198.51.100.1",    # optional, adds an IPv4 header (with dst_ip)
        "dst_ip": "198.51.100.2",
        "ip_ttl": 64                 # optional, 1..255, only with src_ip/dst_ip
    }

No rate is ever defaulted: THIN_V0 requires an explicit rate choice, so a flow
without one is rejected with ``E_RATE_REQUIRED`` instead of silently using 10%.
"""
from __future__ import annotations

import math
import re
from typing import Any

from .errors import MCPError
from .safety import validate_location, validate_locations

RATE_KEYS = ("rate_pct", "rate_fps", "rate_l2_bps")
DEFAULT_FRAME_SIZE = 64
MIN_FRAME_SIZE = 64
MAX_FRAME_SIZE = 9216
MAX_FLOWS = 256
MAX_RATE_PCT = 100.0
MAX_RATE_FPS = 1_000_000_000.0
MAX_RATE_L2_BPS = 1_000_000_000_000.0
DEFAULT_SRC_MAC = "00:00:20:00:00:00"
DEFAULT_DST_MAC = "FF:FF:FF:FF:FF:FF"
VLAN_MIN = 1
VLAN_MAX = 4094
TTL_MIN = 1
TTL_MAX = 255
DEFAULT_TTL = 64

_RATE_LIMITS = {
    "rate_pct": MAX_RATE_PCT,
    "rate_fps": MAX_RATE_FPS,
    "rate_l2_bps": MAX_RATE_L2_BPS,
}
_FLOW_KEYS = frozenset({
    "name", "tx_port", "rx_ports", "frame_size_bytes", "src_mac", "dst_mac",
    "vlan_id", "src_ip", "dst_ip", "ip_ttl", *RATE_KEYS,
})
_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
_MAC_DOT_RE = re.compile(
    r"^(?:[0-9A-Fa-f]{2}(?:\.[0-9A-Fa-f]{2}){5}|[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2})$")
_IPV4_RE = re.compile(
    r"^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$")


def _rate_error(code: str, message: str, key: str) -> MCPError:
    return MCPError(code, message, stage="apply", object=key)


def _number(value: Any, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _rate_error(
            "E_RATE_INVALID",
            f"{key} must be a number, got {type(value).__name__}", key)
    number = float(value)
    if not math.isfinite(number):
        raise _rate_error("E_RATE_INVALID", f"{key} must be finite", key)
    return number


def validate_rate(flow: dict[str, Any]) -> tuple[str, float]:
    """Return the single explicit ``(rate_key, value)`` of *flow*."""
    present = [key for key in RATE_KEYS if key in flow]
    if not present:
        raise _rate_error(
            "E_RATE_REQUIRED",
            "flow must set exactly one of rate_pct/rate_fps/rate_l2_bps; "
            "no default rate is applied", "rate")
    if len(present) > 1:
        raise _rate_error(
            "E_RATE_CONFLICT",
            f"flow sets multiple rates {present}; set exactly one",
            ",".join(present))
    key = present[0]
    value = _number(flow[key], key)
    if value <= 0:
        raise _rate_error("E_RATE_INVALID", f"{key} must be > 0, got {value:g}", key)
    limit = _RATE_LIMITS[key]
    if value > limit:
        raise _rate_error(
            "E_RATE_INVALID", f"{key} must be <= {limit:g}, got {value:g}", key)
    return key, value


def _mac(value: Any, field: str, index: int) -> str:
    """Validate and normalise one MAC address to ``aa:bb:cc:dd:ee:ff``."""
    if not isinstance(value, str):
        raise MCPError(
            "E_FLOW_INVALID",
            f"flows[{index}].{field} must be a MAC address string",
            stage="apply", object=f"flows[{index}].{field}")
    text = value.strip()
    if _MAC_DOT_RE.match(text):
        text = text.replace(".", "")
        text = ":".join(text[i:i + 2] for i in range(0, 12, 2))
    if not _MAC_RE.match(text):
        raise MCPError(
            "E_FLOW_INVALID",
            f"flows[{index}].{field} must be a MAC address like "
            "00:00:20:00:00:00",
            stage="apply", object=f"flows[{index}].{field}")
    return text.replace("-", ":").lower()


def _ipv4(value: Any, field: str, index: int) -> str:
    """Validate one dotted-quad IPv4 address (no leading zeros)."""
    if not isinstance(value, str):
        raise MCPError(
            "E_FLOW_INVALID",
            f"flows[{index}].{field} must be an IPv4 address string",
            stage="apply", object=f"flows[{index}].{field}")
    text = value.strip()
    if not _IPV4_RE.match(text):
        raise MCPError(
            "E_FLOW_INVALID",
            f"flows[{index}].{field} must be an IPv4 address like 198.51.100.1",
            stage="apply", object=f"flows[{index}].{field}")
    return text


def normalize_flows(flows: Any) -> list[dict[str, Any]]:
    """Validate and normalise a ``stc_apply`` flow list.

    The result keeps exactly the documented keys plus the resolved ``id``; the
    backend never sees unvalidated user text.
    """
    if not isinstance(flows, list) or not flows:
        raise MCPError("E_FLOW_INVALID", "flows must be a non-empty list of objects",
                       stage="apply")
    if len(flows) > MAX_FLOWS:
        raise MCPError("E_FLOW_INVALID",
                       f"at most {MAX_FLOWS} flows are allowed, got {len(flows)}",
                       stage="apply")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(flows):
        if not isinstance(raw, dict):
            raise MCPError("E_FLOW_INVALID", f"flows[{index}] must be an object",
                           stage="apply", object=f"flows[{index}]")
        unknown = sorted(set(raw) - _FLOW_KEYS)
        if unknown:
            raise MCPError("E_FLOW_INVALID",
                           f"flows[{index}] has unknown keys {unknown}; "
                           f"allowed keys: {sorted(_FLOW_KEYS)}",
                           stage="apply", object=f"flows[{index}]")
        name = raw.get("name", f"flow-{index + 1}")
        if not isinstance(name, str) or not name.strip():
            raise MCPError("E_FLOW_INVALID",
                           f"flows[{index}].name must be a non-empty string",
                           stage="apply", object=f"flows[{index}].name")
        name = name.strip()
        if name in seen:
            raise MCPError("E_FLOW_INVALID", f"duplicate flow name: {name}",
                           stage="apply", object=name)
        seen.add(name)
        tx_port = validate_location(raw.get("tx_port"),
                                    field=f"flows[{index}].tx_port", stage="apply")
        rx_ports = validate_locations(raw.get("rx_ports"),
                                      field=f"flows[{index}].rx_ports", stage="apply")
        if tx_port in rx_ports:
            raise MCPError("E_FLOW_INVALID",
                           f"flows[{index}].tx_port {tx_port} must not also be an "
                           "rx_port", stage="apply", object=tx_port)
        rate_key, rate_value = validate_rate(raw)
        frame_size = raw.get("frame_size_bytes", DEFAULT_FRAME_SIZE)
        if (isinstance(frame_size, bool) or not isinstance(frame_size, int)
                or not MIN_FRAME_SIZE <= frame_size <= MAX_FRAME_SIZE):
            raise MCPError(
                "E_FLOW_INVALID",
                f"flows[{index}].frame_size_bytes must be an integer in "
                f"[{MIN_FRAME_SIZE}, {MAX_FRAME_SIZE}]",
                stage="apply", object=f"flows[{index}].frame_size_bytes")
        src_mac = _mac(raw.get("src_mac", DEFAULT_SRC_MAC), "src_mac", index)
        dst_mac = _mac(raw.get("dst_mac", DEFAULT_DST_MAC), "dst_mac", index)
        vlan_id = raw.get("vlan_id")
        if vlan_id is not None and (
                isinstance(vlan_id, bool) or not isinstance(vlan_id, int)
                or not VLAN_MIN <= vlan_id <= VLAN_MAX):
            raise MCPError(
                "E_FLOW_INVALID",
                f"flows[{index}].vlan_id must be an integer in "
                f"[{VLAN_MIN}, {VLAN_MAX}]",
                stage="apply", object=f"flows[{index}].vlan_id")
        ip_fields: dict[str, Any] = {}
        has_src = "src_ip" in raw
        has_dst = "dst_ip" in raw
        if (has_src != has_dst
                or (has_src and (raw["src_ip"] is None or raw["dst_ip"] is None))):
            raise MCPError(
                "E_FLOW_INVALID",
                f"flows[{index}] must set src_ip and dst_ip together",
                stage="apply", object=f"flows[{index}]")
        if has_src:
            ip_fields["src_ip"] = _ipv4(raw["src_ip"], "src_ip", index)
            ip_fields["dst_ip"] = _ipv4(raw["dst_ip"], "dst_ip", index)
            ip_ttl = raw["ip_ttl"] if "ip_ttl" in raw else DEFAULT_TTL
            if (isinstance(ip_ttl, bool) or not isinstance(ip_ttl, int)
                    or not TTL_MIN <= ip_ttl <= TTL_MAX):
                raise MCPError(
                    "E_FLOW_INVALID",
                    f"flows[{index}].ip_ttl must be an integer in "
                    f"[{TTL_MIN}, {TTL_MAX}]",
                    stage="apply", object=f"flows[{index}].ip_ttl")
            ip_fields["ip_ttl"] = ip_ttl
        elif "ip_ttl" in raw:
            raise MCPError(
                "E_FLOW_INVALID",
                f"flows[{index}].ip_ttl requires src_ip and dst_ip",
                stage="apply", object=f"flows[{index}].ip_ttl")
        normalized.append({
            "id": name,
            "tx_port": tx_port,
            "rx_ports": rx_ports,
            rate_key: rate_value,
            "frame_size_bytes": frame_size,
            "src_mac": src_mac,
            "dst_mac": dst_mac,
            **({"vlan_id": vlan_id} if vlan_id is not None else {}),
            **ip_fields,
        })
    return normalized
