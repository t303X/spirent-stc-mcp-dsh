"""Load RFC method cards (machine-readable test methods) from ``catalog/*.json``.

A method card keeps the RFC provenance (source URL, section, errata, confidence)
and carries an ``execution`` block that the planner can actually run with the
eight thin MCP tools.  Cards without ``execution`` are documentation-only and
must be refused, never faked.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

METHOD_ID_RE = re.compile(r"^[a-z0-9]+\.[a-z0-9_]+$")
FRAME_LOSS_CURVE = "rfc2544.frame_loss_curve"
FEASIBILITIES = ("supported", "partial", "missing")
SEARCH_KINDS = ("binary", "step_down", "none", "sweep")
SEARCH_VARIABLES = ("rate", "burst")
RATE_KEYS = ("rate_pct", "rate_fps", "rate_l2_bps")
MIN_FRAME_SIZE = 64
MAX_FRAME_SIZE = 9216
MAX_FRAME_SIZES = 8
MAX_DURATION_SEC = 86400.0


class CatalogError(ValueError):
    """Raised when a method card is missing fields or out of bounds."""


def default_catalog_dir() -> Path:
    """Resolve the catalog directory: env var, packaged catalog, then repo layout."""
    configured = os.environ.get("STC_ORCHESTRATOR_CATALOG", "").strip()
    if configured:
        return Path(configured)
    packaged = Path(__file__).resolve().parents[2] / "catalog"
    if packaged.is_dir():
        return packaged
    return Path.cwd() / "orchestrator" / "catalog"


@dataclass(frozen=True)
class Execution:
    """The subset of a method card the executor can drive with the 8 tools."""

    rate_key: str
    rate_min: float
    rate_max: float
    tolerance_pct: float
    max_rounds: int
    frame_sizes_bytes: tuple[int, ...]
    trial_duration_sec: float
    loss_threshold_pct: float
    search_kind: str
    step_pct: float = 10.0
    latency_samples: int = 0
    search_variable: str = "rate"
    burst_min: int = 1
    burst_max: int = 100
    load_points: tuple[float, ...] | None = None
    warmup_sec: float = 0.0


@dataclass(frozen=True)
class CatalogEntry:
    """One RFC method card."""

    method_id: str
    title: str
    test_type: str
    feasibility: str
    rfc: dict[str, Any]
    parameters: dict[str, Any]
    search_algorithm: dict[str, Any]
    pass_criteria: tuple[dict[str, Any], ...]
    procedure_steps: tuple[dict[str, Any], ...]
    preconditions: tuple[str, ...]
    required_mcp_calls: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    provenance: dict[str, Any]
    execution: Execution | None
    source_path: Path


def load_catalog(directory: str | Path) -> dict[str, CatalogEntry]:
    """Load every ``*.json`` card in *directory*, keyed by ``method_id``."""
    root = Path(directory)
    if not root.is_dir():
        raise CatalogError(f"catalog 目录不存在: {root}")
    entries: dict[str, CatalogEntry] = {}
    for path in sorted(root.glob("*.json")):
        entry = load_entry(path)
        if entry.method_id in entries:
            raise CatalogError(f"method_id 重复: {entry.method_id} ({path})")
        entries[entry.method_id] = entry
    if not entries:
        raise CatalogError(f"catalog 目录为空: {root}")
    return entries


def load_entry(path: str | Path) -> CatalogEntry:
    """Parse and validate one method card file."""
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CatalogError(f"无法读取方法卡 {target}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CatalogError(f"方法卡不是合法 JSON ({target}): {exc}") from exc
    if not isinstance(raw, dict):
        raise CatalogError(f"方法卡必须是 JSON 对象: {target}")

    method_id = _require_str(raw, "method_id", target)
    if not METHOD_ID_RE.match(method_id):
        raise CatalogError(f"{target}: method_id 必须形如 rfc2544.throughput，实际 {method_id!r}")
    feasibility = _require_str(raw, "feasibility", target)
    if feasibility not in FEASIBILITIES:
        raise CatalogError(f"{target}: feasibility 必须是 {list(FEASIBILITIES)} 之一")
    execution = None
    if raw.get("execution") is not None:
        execution = _parse_execution(raw["execution"], target, method_id)
    elif feasibility == "supported":
        raise CatalogError(f"{target}: feasibility=supported 的方法卡必须有 execution 块")
    parameters = _dict(raw, "parameters", target)
    if execution and execution.search_variable == "burst":
        repetitions = parameters.get("repetitions", 1)
        if type(repetitions) is not int or not 1 <= repetitions <= 100:
            raise CatalogError(f"{target}: 突发 repetitions 必须是 1..100 的整数")

    return CatalogEntry(
        method_id=method_id,
        title=_require_str(raw, "title", target),
        test_type=_require_str(raw, "test_type", target),
        feasibility=feasibility,
        rfc=_dict(raw, "rfc", target),
        parameters=parameters,
        search_algorithm=_dict(raw, "search_algorithm", target),
        pass_criteria=tuple(_dict_list(raw, "pass_criteria", target)),
        procedure_steps=tuple(_dict_list(raw, "procedure_steps", target)),
        preconditions=tuple(_str_list(raw, "preconditions", target)),
        required_mcp_calls=tuple(_dict_list(raw, "required_mcp_calls", target)),
        warnings=tuple(_str_list(raw, "warnings", target)),
        provenance=_dict(raw, "provenance", target),
        execution=execution,
        source_path=target,
    )


def _parse_execution(raw: Any, path: Path, method_id: str) -> Execution:
    if not isinstance(raw, dict):
        raise CatalogError(f"{path}: execution 必须是对象")
    rate_key = _require_str(raw, "rate_key", path)
    if rate_key not in RATE_KEYS:
        raise CatalogError(f"{path}: execution.rate_key 必须是 {list(RATE_KEYS)} 之一")
    rate_min = _number(raw, "rate_min", path)
    rate_max = _number(raw, "rate_max", path)
    search_variable = "rate"
    if raw.get("search_variable") is not None:
        search_variable = _require_str(raw, "search_variable", path)
        if search_variable not in SEARCH_VARIABLES:
            raise CatalogError(
                f"{path}: search_variable 必须是 {list(SEARCH_VARIABLES)} 之一")
    if search_variable == "burst":
        if rate_min <= 0 or rate_max != rate_min:
            raise CatalogError(
                f"{path}: burst 模式下要求 rate_min == rate_max > 0")
    elif rate_min <= 0 or (rate_max <= rate_min
                           and raw.get("search_kind") != "sweep"):
        raise CatalogError(f"{path}: 要求 0 < rate_min < rate_max")
    if rate_key == "rate_pct" and rate_max > 100.0:
        raise CatalogError(f"{path}: rate_pct 的 rate_max 不能超过 100")
    tolerance_pct = _number(raw, "tolerance_pct", path)
    if not 0 < tolerance_pct <= 100:
        raise CatalogError(f"{path}: tolerance_pct 必须在 (0, 100]")
    max_rounds = _integer(raw, "max_rounds", path)
    if not 1 <= max_rounds <= 100:
        raise CatalogError(f"{path}: max_rounds 必须在 1..100")
    frame_sizes = _frame_sizes(raw.get("frame_sizes_bytes"), path)
    trial_duration_sec = _number(raw, "trial_duration_sec", path)
    if not 0 < trial_duration_sec <= MAX_DURATION_SEC:
        raise CatalogError(f"{path}: trial_duration_sec 必须在 (0, {MAX_DURATION_SEC:g}]")
    loss_threshold_pct = _number(raw, "loss_threshold_pct", path)
    if not 0 <= loss_threshold_pct <= 100:
        raise CatalogError(f"{path}: loss_threshold_pct 必须在 0..100")
    search_kind = _require_str(raw, "search_kind", path)
    if search_kind not in SEARCH_KINDS:
        raise CatalogError(f"{path}: search_kind 必须是 {list(SEARCH_KINDS)} 之一")
    load_points = None
    if search_kind == "sweep":
        if rate_key != "rate_pct":
            raise CatalogError(f"{path}: sweep 模式目前只支持 rate_key=rate_pct")
        if rate_min <= 0 or rate_max != rate_min:
            raise CatalogError(f"{path}: sweep 模式要求 rate_min == rate_max > 0")
        load_points = _load_points(raw.get("load_points"), path)
        if method_id != FRAME_LOSS_CURVE:
            load_points = tuple(sorted(load_points))
    elif raw.get("load_points") is not None:
        raise CatalogError(f"{path}: load_points 只在 search_kind=sweep 时使用")
    if method_id == FRAME_LOSS_CURVE and (
            load_points != tuple(range(100, 0, -10)) or loss_threshold_pct != 0
            or rate_min != 100 or max_rounds != len(load_points)):
        raise CatalogError(f"{path}: 丢帧率曲线须使用 100% 至 10% 递减档位及零丢帧终止")
    step_pct = _number(raw, "step_pct", path) if raw.get("step_pct") is not None else 10.0
    if not 0 < step_pct <= 100:
        raise CatalogError(f"{path}: step_pct 必须在 (0, 100]")
    latency_samples = 0
    if raw.get("latency_samples") is not None:
        latency_samples = _integer(raw, "latency_samples", path)
    if not 0 <= latency_samples <= 100:
        raise CatalogError(f"{path}: latency_samples 必须在 0..100")
    warmup_sec = 0.0
    if raw.get("warmup_sec") is not None:
        warmup_sec = _number(raw, "warmup_sec", path)
    if not 0 <= warmup_sec <= 60:
        raise CatalogError(f"{path}: warmup_sec 必须在 0..60")
    burst_min, burst_max = 1, 100
    if search_variable == "burst":
        if raw.get("burst_min") is None or raw.get("burst_max") is None:
            raise CatalogError(f"{path}: burst 模式必须显式给出 burst_min 和 burst_max")
        if raw.get("search_kind") != "binary":
            raise CatalogError(f"{path}: burst 模式只支持 search_kind=binary")
        if latency_samples:
            raise CatalogError(f"{path}: burst 模式不支持 latency_samples")
        burst_min = _integer(raw, "burst_min", path)
        burst_max = _integer(raw, "burst_max", path)
        if not 1 <= burst_min <= burst_max <= 10000:
            raise CatalogError(f"{path}: 要求 1 <= burst_min <= burst_max <= 10000")
    return Execution(
        rate_key=rate_key,
        rate_min=rate_min,
        rate_max=rate_max,
        tolerance_pct=tolerance_pct,
        max_rounds=max_rounds,
        frame_sizes_bytes=frame_sizes,
        trial_duration_sec=trial_duration_sec,
        loss_threshold_pct=loss_threshold_pct,
        search_kind=search_kind,
        step_pct=step_pct,
        latency_samples=latency_samples,
        warmup_sec=warmup_sec,
        search_variable=search_variable,
        burst_min=burst_min,
        burst_max=burst_max,
        load_points=load_points,
    )


def _load_points(value: Any, path: Path) -> tuple[float, ...]:
    """Validate an explicit offered-load sweep (percent of line rate)."""
    if not isinstance(value, (list, tuple)) or not value:
        raise CatalogError(f"{path}: sweep 模式必须提供非空 load_points 数组")
    if len(value) > 20:
        raise CatalogError(f"{path}: load_points 最多 20 个点")
    points: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise CatalogError(f"{path}: load_points 必须都是数字")
        point = float(item)
        if not 0 < point <= 100:
            raise CatalogError(f"{path}: load_points 必须在 (0, 100]")
        points.append(point)
    return tuple(points)


def _frame_sizes(value: Any, path: Path) -> tuple[int, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise CatalogError(f"{path}: frame_sizes_bytes 必须是非空数组")
    if len(value) > MAX_FRAME_SIZES:
        raise CatalogError(f"{path}: frame_sizes_bytes 最多 {MAX_FRAME_SIZES} 个")
    sizes: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            raise CatalogError(f"{path}: frame_sizes_bytes 必须都是整数")
        if not MIN_FRAME_SIZE <= item <= MAX_FRAME_SIZE:
            raise CatalogError(f"{path}: frame_size 必须在 {MIN_FRAME_SIZE}..{MAX_FRAME_SIZE}")
        sizes.append(item)
    if len(set(sizes)) != len(sizes):
        raise CatalogError(f"{path}: frame_sizes_bytes 含重复值")
    return tuple(sorted(sizes))


def _require_str(raw: dict[str, Any], key: str, path: Path) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{path}: {key} 必须是非空字符串")
    return value.strip()


def _number(raw: dict[str, Any], key: str, path: Path) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CatalogError(f"{path}: {key} 必须是数字")
    number = float(value)
    if not math.isfinite(number):
        raise CatalogError(f"{path}: {key} 必须是有限数字")
    return number


def _integer(raw: dict[str, Any], key: str, path: Path) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CatalogError(f"{path}: {key} 必须是整数")
    return value


def _dict(raw: dict[str, Any], key: str, path: Path) -> dict[str, Any]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise CatalogError(f"{path}: {key} 必须是对象")
    return value


def _dict_list(raw: dict[str, Any], key: str, path: Path) -> list[dict[str, Any]]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise CatalogError(f"{path}: {key} 必须是对象数组")
    return value


def _str_list(raw: dict[str, Any], key: str, path: Path) -> list[str]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise CatalogError(f"{path}: {key} 必须是字符串数组")
    return value
