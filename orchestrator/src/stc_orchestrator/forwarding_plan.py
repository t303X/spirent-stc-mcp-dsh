"""Compile the fixed untagged whole-mesh engineering forwarding rate curve."""
from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from .benchmark_plan import TIMEOUT_MAX_SEC, benchmark_sequence, matrix_load_text, matrix_settings
from .case import CaseError
from .intake import (
    _LOSS_MAX_RE,
    _LOSS_NUMBER,
    _LOSS_STRICT_RE,
    RFC_FRAME_SIZES,
    Question,
    _parse_rate,
)

RECIPE = "vendor_rfc2889_forwarding"
METRIC = "forwarding_rate_curve"
ANSWERS = {
    "recipe", "requirements", "metric", "test_type", "chassis", "ports", "topology",
    "address_family", "direction", "frame_sizes", "frame_size", "duration_sec", "load_points_pct",
    "rate_percent", "num_trials", "benchmark_timeout_sec", "port_macs", "acceptance", "notes",
}
_MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", re.I)
_PORT = re.compile(r"\d+/\d+/\d+")
_FR_MIN = re.compile(
    r"(?:转发(?:速率|率)|\bforwarding rate)\s*"
    r"(?:至少|不低于|大于|高于|最少|>=|≥|>|at least|minimum)"
    r"(?:\s*\d+(?:\.\d+)?\s*(?:fps|pps|帧\s*[/／]\s*秒))?", re.I)
_SAMPLE_PEAK = re.compile(
    r"(?:聚合|aggregate)\s*(?:样本峰值|sample peak)(?:\s*转发(?:速率|率))?"
    r"\s*(?:至少|不低于|最少|>=|≥|at least)\s*(\d+(?:\.\d+)?)\s*(?:fps|帧[/／]秒)", re.I)
_STRICT_LOSS_VALUE = re.compile(_LOSS_STRICT_RE.pattern + _LOSS_NUMBER, re.I)


def forwarding_plan(values: dict, answers: dict, requirement: str,
                    valid_number: Callable[..., bool]
                    ) -> tuple[dict[str, Any] | None, list[Question]]:
    """Use explicit mesh ports and loads and display the authorized defaults."""
    questions = []
    chassis = values.get("chassis")
    if chassis is None:
        questions.append(Question("chassis", "使用哪台 TestCenter 机箱？", "", "192.0.2.10"))
    elif not isinstance(chassis, str) or not chassis.strip():
        raise CaseError("chassis 必须是非空设备地址", code="E_INPUT_INVALID")
    ports = values.get("ports")
    if ports is None:
        ports = _PORT.findall(requirement) or None
    if ports is None:
        questions.append(Question("ports", "哪三个或更多仪表端口参加全互联？",
                                  "同速全双工、同一个无标签广播域", '["1/1/1","1/1/2","1/1/3"]'))
    elif (not isinstance(ports, list) or len(ports) < 3
          or any(not isinstance(port, str) or not _PORT.fullmatch(port) for port in ports)
          or len(set(ports)) != len(ports)):
        raise CaseError("全互联配方需要至少三个不同仪表端口", code="E_METHOD_GAP")
    frames = values.get("frame_sizes", [values["frame_size"]] if "frame_size" in values
                        else list(RFC_FRAME_SIZES))
    if "frame_size" in answers and "frame_sizes" not in answers:
        frames = [answers["frame_size"]]
    if (not isinstance(frames, list) or not frames
            or any(type(item) is not int or not 64 <= item <= 9216 for item in frames)
            or len(frames) != len(set(frames))
            or "frame_size" in answers and "frame_sizes" in answers
            and frames != [answers["frame_size"]]):
        raise CaseError("帧长需要在 64..9216 内，且须唯一并与 frame_size 一致",
                        code="E_INPUT_INVALID")
    duration = values.get("duration_sec", 30)
    if not valid_number(duration, 1, 300) or int(duration) != duration:
        raise CaseError("每试次 duration_sec 须为 1..300 的整数秒", code="E_INPUT_INVALID")
    loads, ambiguous = matrix_load_text(requirement)
    if "load_points_pct" in answers:
        loads = answers["load_points_pct"]
    if "rate_percent" in answers:
        if loads is not None and loads != [answers["rate_percent"]]:
            raise CaseError("rate_percent 与给定离散负载冲突", code="E_METHOD_CONFLICT")
        loads = [answers["rate_percent"]]
    if not ambiguous and loads is None:
        offered_text = _FR_MIN.sub("", _SAMPLE_PEAK.sub("", requirement))
        rate = _parse_rate(offered_text)
        if rate is not None and rate[0] == "rate_pct":
            loads = [rate[1]]
        elif rate is not None:
            raise CaseError("全互联负载请明确为每口线速百分比", code="E_METHOD_GAP")
    matrix_inputs = {key: values[key] for key in ("num_trials", "benchmark_timeout_sec")
                     if key in values}
    matrix_inputs["load_points_pct"] = loads
    settings, load_questions = matrix_settings(RECIPE, matrix_inputs, valid_number)
    questions.extend(load_questions)
    acceptance = values.get("acceptance", {})
    if not isinstance(acceptance, dict):
        raise CaseError("acceptance 必须是对象", code="E_INPUT_INVALID")
    if acceptance.keys() - {"aggregate_sample_peak_fps_min", "loss_pct_max"}:
        raise CaseError("全互联配方仅覆盖聚合样本峰值下限与全矩阵最差丢帧率上限",
                        code="E_METHOD_GAP")
    limits = dict(acceptance)
    for key, pattern in (("aggregate_sample_peak_fps_min", _SAMPLE_PEAK),
                         ("loss_pct_max", _LOSS_MAX_RE)):
        if match := pattern.search(requirement):
            threshold = float(match[1])
            if key in limits and limits[key] != threshold:
                raise CaseError(f"需求与显式 {key} 不一致", code="E_METHOD_CONFLICT")
            limits[key] = threshold
    for key, maximum in (("aggregate_sample_peak_fps_min", math.inf), ("loss_pct_max", 100)):
        if key in limits and not valid_number(limits[key], 0, maximum):
            raise CaseError(f"{key} 数值无效", code="E_INPUT_INVALID")
    strict_limit = _STRICT_LOSS_VALUE.search(requirement)
    explicit_acceptance = answers.get("acceptance", {})
    clarify_loss = bool(_LOSS_STRICT_RE.search(requirement))
    example_loss = 1.0
    if strict_limit:
        bound = float(strict_limit[1])
        if not 0 < bound <= 100:
            raise CaseError("严格丢帧上限必须大于 0 且不超过 100%", code="E_INPUT_INVALID")
        example_loss = bound / 2
        if "loss_pct_max" in explicit_acceptance:
            if limits["loss_pct_max"] >= bound:
                raise CaseError("loss_pct_max 必须低于需求中的严格丢帧上限",
                                code="E_METHOD_CONFLICT")
            clarify_loss = False
    elif "loss_pct_max" in explicit_acceptance:
        clarify_loss = False
    if clarify_loss or (_FR_MIN.search(requirement)
                        and "aggregate_sample_peak_fps_min" not in limits):
        questions.append(Question(
            "acceptance", "请明确聚合样本峰值和丢帧的验收范围与边界。",
            "丢帧率上限采用 ≤。若原要求为严格 <，请补答一个低于该边界的上限。",
            f'{{"aggregate_sample_peak_fps_min":100000,"loss_pct_max":{example_loss:g}}}'))
    if questions:
        return None, questions
    default_macs = {port: bytes([2, *i.to_bytes(5, "big")]).hex(":")
                    for i, port in enumerate(ports, 1)}
    macs = values.get("port_macs", default_macs)
    if (not isinstance(macs, dict) or macs.keys() != default_macs.keys() or any(
            not isinstance(mac, str) or not _MAC.fullmatch(mac) or int(mac[:2], 16) & 1
            for mac in macs.values()) or len({mac.lower() for mac in macs.values()}) != len(ports)):
        raise CaseError("port_macs 必须覆盖所有端口且使用不同的单播 MAC", code="E_INPUT_INVALID")
    points = len(frames) * len(loads) * settings["NumOfTrials"]
    timeout = values.get("benchmark_timeout_sec",
                         min(TIMEOUT_MAX_SEC, 120 + (duration + 30) * points))
    if timeout <= duration * points:
        raise CaseError("序列等待上限不足以执行指定矩阵", code="E_INPUT_INVALID"
                        if "benchmark_timeout_sec" in values else "E_METHOD_GAP")
    result_id = "forwarding_result"
    criteria = []
    if "aggregate_sample_peak_fps_min" in limits:
        criteria.append({"ref": [result_id, "min_aggregate_sample_peak_fps"],
                         "min": limits["aggregate_sample_peak_fps_min"]})
    if "loss_pct_max" in limits:
        criteria.append({"ref": [result_id, "max_loss_pct"], "max": limits["loss_pct_max"]})
    plan = benchmark_sequence(
        "forwarding_config", {"ports": ports, "mac_addresses": {
            port: macs[port].lower() for port in ports},
            "settings": {**settings, "FrameSizeList": frames, "Duration": int(duration),
                         "BurstSizeList": [1]}},
        "forwarding_results", result_id, timeout, criteria,
        "全互联工程转发率曲线。每个端口应用指定的线速百分比。"
        "聚合样本峰值以每个帧长和试次分别取峰值，再按其中最小值验收，丢帧按全矩阵最差点验收。",
    )
    plan.update(recipe=RECIPE, chassis=chassis.strip(), ports=ports)
    return plan, []
