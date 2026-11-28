"""Test intent: the single, human-authored input of the orchestrator."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RATE_KEYS = ("rate_pct", "rate_fps", "rate_l2_bps")
METRICS = ("throughput", "frmol", "mfr", "frame_loss", "latency", "back_to_back")
TOPOLOGIES = ("two_port_unidirectional", "two_port_bidirectional")
DIRECTIONS = ("unidirectional", "bidirectional")
MAX_DURATION_SEC = 86400.0
MIN_FRAME_SIZE = 64
MAX_FRAME_SIZE = 9216
MAX_FRAME_SIZES = 8
_MAX_CHASSIS_LEN = 255
_LOCATION_RE = re.compile(r"^\d+/\d+/\d+$")
_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
_MAC_DOT_RE = re.compile(
    r"^(?:[0-9A-Fa-f]{2}(?:\.[0-9A-Fa-f]{2}){5}|[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2})$")
_IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_VLAN_MIN = 1
_VLAN_MAX = 4094
_TTL_MIN = 1
_TTL_MAX = 255
_ALLOWED_KEYS = {
    "test_type",
    "chassis",
    "tx_port",
    "rx_ports",
    "frame_sizes",
    "duration_sec",
    "rate_key",
    "rate_min",
    "rate_max",
    "loss_threshold_pct",
    "capture_ports",
    "src_mac",
    "dst_mac",
    "reverse_src_mac",
    "reverse_dst_mac",
    "vlan_id",
    "src_ip",
    "dst_ip",
    "ip_ttl",
    "metric",
    "topology",
    "direction",
    "link_speed_bps",
    "mfr_step_fps",
    "mol_fps",
    "burst_repetitions",
    "acceptance",
    "notes",
}


class IntentError(ValueError):
    """Raised when a test intent is missing, malformed or out of bounds."""


@dataclass(frozen=True)
class TestIntent:
    """What to measure, on which ports, with which limits.

    ``None`` means "let the RFC method card decide"; explicit values always win.
    """

    test_type: str
    chassis: str
    tx_port: str
    rx_ports: tuple[str, ...]
    frame_sizes: tuple[int, ...] | None = None
    duration_sec: float | None = None
    rate_key: str | None = None
    rate_min: float | None = None
    rate_max: float | None = None
    loss_threshold_pct: float | None = None
    capture_ports: tuple[str, ...] | None = None
    src_mac: str | None = None
    dst_mac: str | None = None
    reverse_src_mac: str | None = None
    reverse_dst_mac: str | None = None
    vlan_id: int | None = None
    src_ip: str | None = None
    dst_ip: str | None = None
    ip_ttl: int | None = None
    metric: str | None = None
    topology: str | None = None
    direction: str | None = None
    link_speed_bps: float | None = None
    mfr_step_fps: int | None = None
    mol_fps: int | None = None
    burst_repetitions: int | None = None
    acceptance: dict[str, Any] | None = None
    notes: str = ""

    @property
    def ports(self) -> tuple[str, ...]:
        """All ports touched by the test (tx first, then rx)."""
        return (self.tx_port, *self.rx_ports)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable copy (``None`` fields omitted)."""
        data: dict[str, Any] = {
            "test_type": self.test_type,
            "chassis": self.chassis,
            "tx_port": self.tx_port,
            "rx_ports": list(self.rx_ports),
        }
        if self.frame_sizes is not None:
            data["frame_sizes"] = list(self.frame_sizes)
        if self.duration_sec is not None:
            data["duration_sec"] = self.duration_sec
        if self.rate_key is not None:
            data["rate_key"] = self.rate_key
        if self.rate_min is not None:
            data["rate_min"] = self.rate_min
        if self.rate_max is not None:
            data["rate_max"] = self.rate_max
        if self.loss_threshold_pct is not None:
            data["loss_threshold_pct"] = self.loss_threshold_pct
        if self.capture_ports is not None:
            data["capture_ports"] = list(self.capture_ports)
        if self.src_mac is not None:
            data["src_mac"] = self.src_mac
        if self.dst_mac is not None:
            data["dst_mac"] = self.dst_mac
        if self.reverse_src_mac is not None:
            data["reverse_src_mac"] = self.reverse_src_mac
        if self.reverse_dst_mac is not None:
            data["reverse_dst_mac"] = self.reverse_dst_mac
        if self.vlan_id is not None:
            data["vlan_id"] = self.vlan_id
        if self.src_ip is not None:
            data["src_ip"] = self.src_ip
        if self.dst_ip is not None:
            data["dst_ip"] = self.dst_ip
        if self.ip_ttl is not None:
            data["ip_ttl"] = self.ip_ttl
        if self.metric is not None:
            data["metric"] = self.metric
        if self.topology is not None:
            data["topology"] = self.topology
        if self.direction is not None:
            data["direction"] = self.direction
        if self.link_speed_bps is not None:
            data["link_speed_bps"] = self.link_speed_bps
        if self.mfr_step_fps is not None:
            data["mfr_step_fps"] = self.mfr_step_fps
        if self.mol_fps is not None:
            data["mol_fps"] = self.mol_fps
        if self.burst_repetitions is not None:
            data["burst_repetitions"] = self.burst_repetitions
        if self.acceptance is not None:
            data["acceptance"] = dict(self.acceptance)
        if self.notes:
            data["notes"] = self.notes
        return data


def load_intent(path: str | Path) -> TestIntent:
    """Read and validate an intent JSON file."""
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise IntentError(f"无法读取 intent 文件 {target}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise IntentError(f"intent 文件不是合法 JSON ({target}): {exc}") from exc
    return intent_from_dict(raw)


def intent_from_dict(data: Any) -> TestIntent:
    """Validate a decoded JSON object and return a :class:`TestIntent`."""
    if not isinstance(data, dict):
        raise IntentError("intent 必须是 JSON 对象")
    unknown = sorted(set(data) - _ALLOWED_KEYS)
    if unknown:
        raise IntentError(f"intent 含未知字段: {unknown}")

    test_type = _require_str(data, "test_type")
    chassis = _require_str(data, "chassis")
    if len(chassis) > _MAX_CHASSIS_LEN:
        raise IntentError(f"chassis 过长（>{_MAX_CHASSIS_LEN} 字符）")
    if any(ch.isspace() for ch in chassis):
        raise IntentError(f"chassis 不能包含空白字符: {chassis!r}")

    tx_port = _validate_port(_require_str(data, "tx_port"), "tx_port")
    rx_raw = data.get("rx_ports")
    if not isinstance(rx_raw, (list, tuple)) or not rx_raw:
        raise IntentError("rx_ports 必须是非空数组")
    rx_ports = tuple(_validate_port(_require_str_value(value, "rx_ports"), "rx_ports")
                     for value in rx_raw)
    if len(set(rx_ports)) != len(rx_ports):
        raise IntentError(f"rx_ports 含重复端口: {list(rx_ports)}")
    if tx_port in rx_ports:
        raise IntentError(f"tx_port {tx_port!r} 不能同时出现在 rx_ports 中")

    frame_sizes = _validate_frame_sizes(data.get("frame_sizes"))
    duration_sec = _validate_duration(data.get("duration_sec"))
    rate_key = _validate_rate_key(data.get("rate_key"))
    rate_min = _validate_positive_optional(data.get("rate_min"), "rate_min")
    rate_max = _validate_positive_optional(data.get("rate_max"), "rate_max")
    if rate_min is not None and rate_max is not None:
        if rate_min > rate_max:
            raise IntentError(f"rate_min ({rate_min}) 不能大于 rate_max ({rate_max})")
        if rate_key == "rate_pct" and rate_max > 100.0:
            raise IntentError(f"rate_pct 的 rate_max 不能超过 100，实际 {rate_max}")
    loss_threshold_pct = _validate_loss_threshold(data.get("loss_threshold_pct"))
    capture_ports = _validate_capture_ports(
        data.get("capture_ports"), (tx_port, *rx_ports))
    src_mac = _validate_mac(data.get("src_mac"), "src_mac")
    dst_mac = _validate_mac(data.get("dst_mac"), "dst_mac")
    reverse_src_mac = _validate_mac(data.get("reverse_src_mac"), "reverse_src_mac")
    reverse_dst_mac = _validate_mac(data.get("reverse_dst_mac"), "reverse_dst_mac")
    vlan_id = _validate_int_range(
        data.get("vlan_id"), "vlan_id", _VLAN_MIN, _VLAN_MAX)
    src_ip = _validate_ipv4(data.get("src_ip"), "src_ip")
    dst_ip = _validate_ipv4(data.get("dst_ip"), "dst_ip")
    if (src_ip is None) != (dst_ip is None):
        raise IntentError("src_ip 与 dst_ip 必须同时给出（或都不给）")
    ip_ttl = _validate_int_range(data.get("ip_ttl"), "ip_ttl", _TTL_MIN, _TTL_MAX)
    if ip_ttl is not None and src_ip is None:
        raise IntentError("ip_ttl 需要同时给出 src_ip 和 dst_ip")
    metric = _validate_enum(data.get("metric"), "metric", METRICS)
    topology = _validate_enum(data.get("topology"), "topology", TOPOLOGIES)
    direction = _validate_enum(data.get("direction"), "direction", DIRECTIONS)
    link_speed_bps = _validate_positive_optional(
        data.get("link_speed_bps"), "link_speed_bps")
    acceptance = _validate_acceptance(data.get("acceptance"))
    if direction is not None and topology is not None and topology != f"two_port_{direction}":
        raise IntentError("topology 与 direction 的单双向声明不一致")
    if reverse_src_mac or reverse_dst_mac:
        if (direction != "bidirectional" and topology != "two_port_bidirectional") or not src_ip:
            raise IntentError("反向独立 MAC 仅用于三层双向")
        if not reverse_src_mac or not reverse_dst_mac or reverse_src_mac == reverse_dst_mac:
            raise IntentError("反向流需要两个不同的 MAC")
        if any(int(mac[:2], 16) & 1 for mac in (reverse_src_mac, reverse_dst_mac)):
            raise IntentError("反向流需要单播 MAC")
    mfr_step_fps = _validate_int_range(data.get("mfr_step_fps"), "mfr_step_fps", 1, 10**9)
    mol_fps = _validate_int_range(data.get("mol_fps"), "mol_fps", 1, 10**9)
    if mfr_step_fps is not None and metric != "mfr":
        raise IntentError("mfr_step_fps 只用于 MFR")
    if mol_fps is not None and metric not in {"mfr", "frmol"}:
        raise IntentError("mol_fps 只用于 MFR/FRMOL")
    notes = data.get("notes", "")
    if not isinstance(notes, str):
        raise IntentError("notes 必须是字符串")

    return TestIntent(
        test_type=test_type,
        chassis=chassis,
        tx_port=tx_port,
        rx_ports=rx_ports,
        frame_sizes=frame_sizes,
        duration_sec=duration_sec,
        rate_key=rate_key,
        rate_min=rate_min,
        rate_max=rate_max,
        loss_threshold_pct=loss_threshold_pct,
        capture_ports=capture_ports,
        src_mac=src_mac,
        dst_mac=dst_mac,
        reverse_src_mac=reverse_src_mac,
        reverse_dst_mac=reverse_dst_mac,
        vlan_id=vlan_id,
        src_ip=src_ip,
        dst_ip=dst_ip,
        ip_ttl=ip_ttl,
        metric=metric,
        topology=topology,
        direction=direction,
        link_speed_bps=link_speed_bps,
        mfr_step_fps=mfr_step_fps,
        mol_fps=mol_fps,
        burst_repetitions=_validate_int_range(
            data.get("burst_repetitions"), "burst_repetitions", 1, 100),
        acceptance=acceptance,
        notes=notes,
    )


def _require_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise IntentError(f"{key} 必须是非空字符串")
    return value.strip()


def _require_str_value(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise IntentError(f"{field_name} 的每个元素都必须是非空字符串")
    return value.strip()


def _validate_port(value: str, field_name: str) -> str:
    if not _LOCATION_RE.match(value):
        raise IntentError(f"{field_name} 端口格式必须为 slot/port/index，实际 {value!r}")
    return value


def _validate_frame_sizes(value: Any) -> tuple[int, ...] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not value:
        raise IntentError("frame_sizes 必须是非空数组")
    if len(value) > MAX_FRAME_SIZES:
        raise IntentError(f"frame_sizes 最多 {MAX_FRAME_SIZES} 个，实际 {len(value)}")
    sizes: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            raise IntentError(f"frame_sizes 必须都是整数，实际 {item!r}")
        if not MIN_FRAME_SIZE <= item <= MAX_FRAME_SIZE:
            raise IntentError(f"frame_size 必须在 {MIN_FRAME_SIZE}..{MAX_FRAME_SIZE}，实际 {item}")
        sizes.append(item)
    if len(set(sizes)) != len(sizes):
        raise IntentError(f"frame_sizes 含重复值: {sizes}")
    return tuple(sorted(sizes))


def _validate_duration(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IntentError(f"duration_sec 必须是数字，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or not 0 < number <= MAX_DURATION_SEC:
        raise IntentError(f"duration_sec 必须在 (0, {MAX_DURATION_SEC:g}]，实际 {value!r}")
    return number


def _validate_rate_key(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in RATE_KEYS:
        raise IntentError(f"rate_key 必须是 {list(RATE_KEYS)} 之一，实际 {value!r}")
    return value


def _validate_positive_optional(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IntentError(f"{field_name} 必须是数字，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise IntentError(f"{field_name} 必须是有限正数，实际 {value!r}")
    return number


def _validate_loss_threshold(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IntentError(f"loss_threshold_pct 必须是数字，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= 100:
        raise IntentError(f"loss_threshold_pct 必须在 0..100，实际 {value!r}")
    return number


def _validate_capture_ports(
        value: Any, ports: tuple[str, ...]) -> tuple[str, ...] | None:
    """Validate optional capture ports; they must belong to this test."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not value:
        raise IntentError("capture_ports 必须是非空数组")
    locations = tuple(
        _validate_port(_require_str_value(item, "capture_ports"), "capture_ports")
        for item in value)
    if len(set(locations)) != len(locations):
        raise IntentError(f"capture_ports 含重复端口: {list(locations)}")
    unknown = [port for port in locations if port not in ports]
    if unknown:
        raise IntentError(
            f"capture_ports 只能使用本用例端口 {list(ports)}，未知 {unknown}")
    return locations


def _validate_mac(value: Any, field_name: str) -> str | None:
    """Accept colon, dash and dot MAC forms; normalise to lower-case colon form."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise IntentError(f"{field_name} 必须是字符串")
    text = value.strip()
    if _MAC_RE.match(text):
        return text.lower().replace("-", ":")
    if _MAC_DOT_RE.match(text):
        groups = text.split(".")
        if len(groups) == 6:
            return ":".join(part.lower() for part in groups)
        return ":".join(f"{part[0:2]}:{part[2:4]}".lower() for part in groups)
    raise IntentError(f"{field_name} 必须是 MAC 地址，实际 {value!r}")


def _validate_ipv4(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _IPV4_RE.match(value.strip()):
        raise IntentError(f"{field_name} 必须是点分 IPv4 地址，实际 {value!r}")
    text = value.strip()
    if any(int(part) > 255 for part in text.split(".")):
        raise IntentError(f"{field_name} 的每个字段必须在 0..255，实际 {value!r}")
    return text


def _validate_int_range(
        value: Any, field_name: str, low: int, high: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise IntentError(f"{field_name} 必须是整数，实际 {value!r}")
    if not low <= value <= high:
        raise IntentError(f"{field_name} 必须在 {low}..{high}，实际 {value}")
    return value


def _validate_enum(value: Any, field_name: str,
                   allowed: tuple[str, ...]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in allowed:
        raise IntentError(f"{field_name} 必须是 {list(allowed)} 之一，实际 {value!r}")
    return value


LATENCY_ACCEPTANCE_KEYS = ("latency_avg_us_max", "latency_max_us_max")
_ACCEPTANCE_KEYS = {"loss_pct_max", "throughput_min_pct", "note", *LATENCY_ACCEPTANCE_KEYS}


def _validate_acceptance(value: Any) -> dict[str, Any] | None:
    """Validate the optional product-acceptance criteria (measurement != acceptance)."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise IntentError("acceptance 必须是 JSON 对象")
    unknown = sorted(set(value) - _ACCEPTANCE_KEYS)
    if unknown:
        raise IntentError(f"acceptance 含未知字段: {unknown}")
    result: dict[str, Any] = dict(value)
    for key in ("loss_pct_max", "throughput_min_pct", *LATENCY_ACCEPTANCE_KEYS):
        if key not in result:
            continue
        number = result[key]
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            raise IntentError(f"acceptance.{key} 必须是数字，实际 {number!r}")
        if key in LATENCY_ACCEPTANCE_KEYS:
            if not math.isfinite(float(number)) or number < 0:
                raise IntentError(f"acceptance.{key} 必须为有限非负微秒数，实际 {number!r}")
        elif not math.isfinite(float(number)) or not 0 <= float(number) <= 100:
            raise IntentError(f"acceptance.{key} 必须在 0..100，实际 {number!r}")
        result[key] = float(number)
    if "note" in result and not isinstance(result["note"], str):
        raise IntentError("acceptance.note 必须是字符串")
    return result
