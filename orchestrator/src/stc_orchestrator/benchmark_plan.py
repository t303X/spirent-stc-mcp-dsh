"""Inputs and bounded execution for fixed TestCenter benchmark sequences."""
from __future__ import annotations

import re
from collections.abc import Callable
from fractions import Fraction
from itertools import pairwise
from typing import Any

from .case import CaseError
from .intake import _LOSS_CEILING_RE, Question

RECIPE = "vendor_rfc2544_throughput"
METHOD = "rfc2544.throughput"
FRAME_LOSS = "vendor_rfc2544_frame_loss"
LATENCY = "vendor_rfc2544_latency"
METHODS = {RECIPE: METHOD, FRAME_LOSS: "rfc2544.frame_loss_rate", LATENCY: "rfc2544.latency"}
ANSWERS = {
    "rate_initial", "search_mode", "num_trials", "resolution_pct", "rate_step",
    "backoff_pct", "benchmark_timeout_sec", "min_throughput_pct", "test_type", "metric",
}
TIMEOUT_MAX_SEC = 86400
_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_PERCENT = rf"{_NUMBER}\s*%"
_LOAD_WORD = r"(?:负载|\bloads?\b)"
_RANGE_SEPARATOR = r"(?:到|至|[-~～—－]|\bto\b)"
_LOAD_POINTS = re.compile(
    rf"{_LOAD_WORD}\s*[:：=]?\s*("
    rf"{_PERCENT}(?:\s*(?:[、,，/]|以及|和|与|及|\band\b)\s*{_PERCENT})+)",
    re.ASCII | re.I)
_LOAD_RANGE = re.compile(
    rf"{_NUMBER}\s*%?\s*{_RANGE_SEPARATOR}\s*{_PERCENT}", re.I | re.ASCII)
_STEPPED_LOAD_RANGE = re.compile(
    rf"{_LOAD_WORD}\s*[:：=]?\s*(?:从|\bfrom\s+)?\s*(?P<start>{_PERCENT})\s*"
    rf"{_RANGE_SEPARATOR}\s*(?P<end>{_PERCENT})\s*[,，、]?\s*"
    rf"(?:每步|每档|步长|\b(?:in )?steps?(?: of)?\b)\s*[:：=]?\s*(?P<step>{_PERCENT})",
    re.I | re.ASCII)


def matrix_load_text(text: str) -> tuple[list[float] | None, bool]:
    """Resolve an explicit load list or request clarification for an ambiguous sweep."""
    offered = _LOSS_CEILING_RE.sub("", text)
    percentages = re.findall(_PERCENT, offered)
    if _LOAD_RANGE.search(offered):
        sweep = _STEPPED_LOAD_RANGE.search(offered)
        if sweep is not None and list(sweep.groups()) == percentages:
            start, end, step = (Fraction(value.removesuffix("%").strip())
                                for value in sweep.groups())
            if step > 0:
                count = abs(end - start) / step
                # Each point needs at least a second, before any frame or trial multiplication.
                if count.denominator == 1 and count < TIMEOUT_MAX_SEC:
                    signed_step = step if start <= end else -step
                    return [float(start + i * signed_step) for i in range(int(count) + 1)], True
        return None, True
    if len(percentages) < 2:
        return None, False
    listing = _LOAD_POINTS.search(offered)
    if listing is None or re.findall(_PERCENT, listing[1]) != percentages:
        return None, True
    return [float(value.removesuffix("%")) for value in percentages], True


def benchmark_settings(values: dict, valid_number: Callable[..., bool]
                       ) -> tuple[dict, list[Question]]:
    """Resolve a previewable search and distinguish missing bounds from invalid ones."""
    questions = []
    for field in ("rate_min", "rate_max"):
        if field not in values:
            questions.append(Question(field, "给出厂商吞吐搜索的百分比负载边界。",
                                      "下发实际试验负载", "1 或 100"))
        elif not valid_number(values[field], 0.001, 100):
            raise CaseError(f"{field} 必须在 0.001..100 内", code="E_INPUT_INVALID")
    if values.get("rate_key", "rate_pct") != "rate_pct":
        raise CaseError("厂商吞吐搜索仅覆盖百分比线速", code="E_METHOD_GAP")
    if not valid_number(values.get("loss_threshold_pct", 0), 0, 0):
        raise CaseError("厂商吞吐的试验判据为零丢帧", code="E_METHOD_GAP")
    mode = values.get("search_mode", "BINARY")
    if not isinstance(mode, str) or mode.upper() not in {"BINARY", "STEP", "COMBO"}:
        raise CaseError("search_mode 必须是 BINARY、STEP 或 COMBO", code="E_INPUT_INVALID")
    mode = mode.upper()
    if (mode == "BINARY" and "rate_step" in values
            or mode == "STEP" and ({"rate_initial", "backoff_pct"} & values.keys())):
        raise CaseError(f"{mode} 不使用给出的搜索参数", code="E_METHOD_GAP")
    for key, maximum in (("rate_initial", 100), ("rate_step", 100), ("backoff_pct", 99.999),
                         ("resolution_pct", 100)):
        if key in values and not valid_number(values[key], 0.001, maximum):
            raise CaseError(f"{key} 必须在 0.001..{maximum:g} 内", code="E_INPUT_INVALID")
    trials = values.get("num_trials", 1)
    if type(trials) is not int or not 1 <= trials <= 60:
        raise CaseError("num_trials 必须在 1..60 内", code="E_INPUT_INVALID")
    timeout = values.get("benchmark_timeout_sec")
    if "benchmark_timeout_sec" in values and not valid_number(timeout, 1, TIMEOUT_MAX_SEC):
        raise CaseError("benchmark_timeout_sec 必须在 1..86400 内", code="E_INPUT_INVALID")
    if questions:
        return {}, questions
    lower, upper = values["rate_min"], values["rate_max"]
    initial = values.get("rate_initial", lower if mode == "STEP" else upper)
    if lower >= upper or not lower <= initial <= upper:
        raise CaseError("厂商吞吐需要下界 < 上界且初始负载位于该范围内",
                        code="E_INPUT_INVALID")
    return {
        "RateLowerLimit": lower, "RateUpperLimit": upper, "RateInitial": initial,
        "SearchMode": mode, "RateStep": values.get("rate_step", 10),
        "Backoff": values.get("backoff_pct", 50), "Resolution": values.get("resolution_pct", 1),
        "NumOfTrials": trials,
    }, []


def matrix_settings(recipe: str, values: dict, valid_number: Callable[..., bool]
                    ) -> tuple[dict, list[Question]]:
    """Resolve explicit wire-rate load points for a vendor measurement matrix."""
    if values.get("rate_key", "rate_pct") != "rate_pct":
        raise CaseError("厂商矩阵只覆盖百分比线速", code="E_METHOD_GAP")
    loads = values.get("load_points_pct")
    bounds = values.keys() & {"rate_min", "rate_max"}
    if bounds:
        if (bounds == {"rate_min", "rate_max"} and values["rate_min"] != values["rate_max"]):
            raise CaseError("矩阵需要每档离散负载，不能只给范围", code="E_METHOD_GAP")
        rate = values.get("rate_min", values.get("rate_max"))
        if loads is not None and loads != [rate]:
            raise CaseError("显式单点负载与 load_points_pct 不一致", code="E_METHOD_CONFLICT")
        loads = [rate]
    trials = values.get("num_trials", 1)
    if type(trials) is not int or not 1 <= trials <= 60:
        raise CaseError("num_trials 必须在 1..60 内", code="E_INPUT_INVALID")
    timeout = values.get("benchmark_timeout_sec")
    if "benchmark_timeout_sec" in values and not valid_number(timeout, 1, TIMEOUT_MAX_SEC):
        raise CaseError("benchmark_timeout_sec 必须在 1..86400 内", code="E_INPUT_INVALID")
    options = {}
    if recipe == LATENCY:
        latency_type = values.get("latency_type", "LILO")
        if not isinstance(latency_type, str) or latency_type.upper() not in {
                "FIFO", "FILO", "LIFO", "LILO"}:
            raise CaseError("latency_type 必须是 FIFO、FILO、LIFO 或 LILO",
                            code="E_INPUT_INVALID")
        options["LatencyType"] = latency_type.upper()
    if loads is None:
        return {}, [Question("load_points_pct", "逐档发流需要哪些百分比线速？",
                            "执行所列每个试验点", "[10, 50, 90]")]
    if (not isinstance(loads, list) or not loads
            or not all(valid_number(load, 0.001, 100) for load in loads)
            or any(right - left <= 0.002 for left, right in pairwise(sorted(loads)))):
        raise CaseError("load_points_pct 需要 0.001..100 的可区分百分比点，间隔大于 0.002",
                        code="E_INPUT_INVALID")
    return {"LoadList": loads, "NumOfTrials": trials, **options}, []


def benchmark_plan(recipe: str, values: dict, attrs: dict, settings: dict, *,
                   minimum: float | None, loss_ceiling: float | None,
                   latency_ceilings: dict[str, float]) -> dict:
    """Compile existing generic runner steps, including cancellation cleanup."""
    tx, rx = values["ports"]
    frames = values["frame_sizes"]
    duration = values["duration_sec"]
    settings = {**settings, "FrameSizeList": frames, "Duration": int(duration)}
    points = len(frames) * settings["NumOfTrials"] * len(settings.get("LoadList", [0]))
    shortest = duration * points
    expected_runtime = 25 * shortest if recipe == RECIPE else (duration + 30) * points
    timeout = values.get("benchmark_timeout_sec", min(TIMEOUT_MAX_SEC, 120 + expected_runtime))
    if timeout <= shortest:
        raise CaseError("benchmark_timeout_sec 必须大于每个帧长/试次仅测一次的总时长",
                        code="E_INPUT_INVALID" if "benchmark_timeout_sec" in values
                        else "E_METHOD_GAP")

    result_id = {RECIPE: "throughput_result", FRAME_LOSS: "frame_loss_result",
                 LATENCY: "latency_result"}[recipe]
    criteria = []
    if minimum is not None:
        criteria.append({"ref": [result_id, "min_throughput_pct"], "min": minimum})
    if loss_ceiling is not None:
        criteria.append({"ref": [result_id, "max_loss_pct"], "max": loss_ceiling})
    criteria.extend({"ref": [result_id, key.removesuffix("_max")], "max": value}
                    for key, value in latency_ceilings.items())
    reason = {
        RECIPE: "TestCenter RFC2544 厂商序列，单向两端口，逐迭代刷新二层学习，零丢帧吞吐",
        FRAME_LOSS: "TestCenter 厂商丢帧率工程矩阵，单向两端口，执行全部指定负载",
        LATENCY: "TestCenter 厂商全窗工程时延矩阵，单向两端口，执行全部指定负载",
    }[recipe]
    return benchmark_sequence(
        "benchmark_config", {"tx": tx, "rx": rx, "attrs": attrs, "settings": settings},
        "benchmark_results", result_id, timeout, criteria, reason,
    )


def benchmark_sequence(config_action: str, config_params: dict, result_action: str, result_id: str,
                       timeout: float, criteria: list[dict], reason: str) -> dict:
    """Reuse the common lifecycle while keeping method setup and results fixed."""
    def step(name: str, action: str, **params: Any) -> dict:
        return {"id": name, "tool": "stc_hlt_action", "args": {"action": action, "params": params}}

    stop = [
        step("sequencer_stop", "benchmark_stop_sequence"),
        {**step("sequencer_idle", "benchmark_state"),
         "until": {"path": ["idle"], "equals": True, "timeout_sec": 60}},
        step("generators_stop", "benchmark_stop_generators"),
        {**step("generators_stopped", "benchmark_stopped"),
         "until": {"path": ["stopped"], "equals": True, "timeout_sec": 10}},
    ]
    active = ["configure_benchmark", "start_benchmark"]
    return {
        "steps": [
            step("configure_benchmark", config_action, **config_params),
            step("start_benchmark", "benchmark_start"),
            {**step("sequence_complete", "benchmark_state", completion=True),
             "until": {"path": ["finished"], "equals": True, "timeout_sec": timeout}},
            *stop,
            step(result_id, result_action),
        ],
        "starts": active, "stop": stop, "cleanup": [],
        "stop_checks": {name: ["sequencer_idle", "generators_stopped"] for name in active},
        "stop_targets": {item["id"]: active for item in stop},
        "result_ids": [result_id],
        "criteria": criteria,
        "reason": reason,
    }
