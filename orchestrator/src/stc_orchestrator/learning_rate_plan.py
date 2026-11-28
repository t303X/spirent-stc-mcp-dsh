"""Compile the fixed three-port vendor address learning rate benchmark."""
from __future__ import annotations

import re
from typing import Any

from .benchmark_plan import TIMEOUT_MAX_SEC, benchmark_sequence
from .caching_plan import (
    PORT_ROLES,
    _integer,
    _three_port_questions,
    address_test_text_fields,
    role_preview,
)
from .case import CaseError
from .intake import Question

RECIPE = "vendor_rfc2889_address_learning_rate"
METHOD = "rfc2889.address_learning_rate"
METRIC = "address_learning_rate"
_MAX_RATE = 4294967295
_REQUIRED = {
    "aging_time_sec": ("AgingTime", 3600, "DUT 实际 MAC 表老化秒数", "300"),
    "mac_addr_count": ("MacAddrCount", 16777216, "每轮固定待学习 MAC 地址数", "1000"),
    "initial_learning_rate_fps": ("InitialLearningRate", _MAX_RATE, "起始学习帧率", "1000"),
    "min_learning_rate_fps": ("MinLearningRate", _MAX_RATE, "搜索最低学习帧率", "100"),
    "max_learning_rate_fps": ("MaxLearningRate", _MAX_RATE, "搜索最高学习帧率", "10000"),
}
ANSWERS = frozenset({
    *PORT_ROLES, *_REQUIRED, "ports", "learning_rate_resolution_fps", "num_trials",
    "benchmark_timeout_sec", "frame_size", "frame_sizes", "acceptance", "test_type", "metric",
})
_RATE_UNIT = r"(?:fps\b|帧\s*[/／]\s*秒|frames?\s+per\s+second\b)"
_PRODUCT_LIMIT = (
    r"(?:(?:学习(?:速率|帧率)|learning rate)\s*(?:至少|最少|不低于|不得低于|>=|≥|at least)"
    r"|最低(?:地址)?学习(?:速率|帧率)|minimum (?:address )?learning rate)"
)
_MINIMUM_TEXT = re.compile(rf"{_PRODUCT_LIMIT}\s*[:：]?\s*(\d+)\s*{_RATE_UNIT}", re.I)
_PRODUCT_TEXT = re.compile(
    r"(?:产品(?:要求|验收|门槛)|要求|must|acceptance).{0,12}" + _PRODUCT_LIMIT
    + r"|(?:学习(?:速率|帧率)|learning rate)\s*(?:至少|不低于|>=|≥|at least)", re.I)
_ADDRESS_RATE = re.compile(
    r"(?:个?\s*(?:MAC\s*)?地址\s*(?:[/／]\s*秒|每秒)"
    r"|每秒\s*(?:新增|学习)?\s*\d*\s*个?\s*(?:MAC\s*)?地址"
    r"|addresses\s*(?:/|per\s+)\s*(?:s\b|second))", re.I)
_RATE_PREFIX = {
    "initial_learning_rate_fps": r"初始(?:学习(?:速率|帧率))?|initial learning rate",
    "min_learning_rate_fps": r"搜索最低(?:学习(?:速率|帧率))?|minimum search rate",
    "max_learning_rate_fps": r"搜索最高(?:学习(?:速率|帧率))?|maximum search rate",
    "learning_rate_resolution_fps": r"(?:学习速率)?分辨率|resolution",
}
_EXPLICIT_FIELDS = {
    key: re.compile(rf"(?:{label})\s*[:：=]?\s*(\d+)\s*{_RATE_UNIT}", re.I)
    for key, label in _RATE_PREFIX.items()
}
_EXPLICIT_FIELDS["mac_addr_count"] = re.compile(
    r"(?:固定(?:学习)?(?:\s*MAC)?地址数(?:量)?|fixed (?:MAC )?address count)\s*[:：=]?\s*(\d+)",
    re.I)


def learning_rate_text_fields(requirement: str) -> tuple[dict[str, Any], str]:
    """Extract explicitly labelled search values without reusing a product threshold."""
    fields, remaining = address_test_text_fields(requirement)
    for key, pattern in _EXPLICIT_FIELDS.items():
        if match := pattern.search(remaining):
            fields[key] = int(match[1])
            remaining = pattern.sub("", remaining, count=1)
    return fields, remaining


def learning_rate_plan(values: dict[str, Any], requirement: str
                       ) -> tuple[dict[str, Any] | None, list[Question]]:
    """Resolve explicit frames/s and compile the existing benchmark sequence."""
    questions: list[Question] = []
    chassis, ports = _three_port_questions(values, questions)
    settings: dict[str, int] = {}
    for field, (option, maximum, label, example) in _REQUIRED.items():
        if field not in values:
            questions.append(Question(field, f"本次{label}是多少？",
                                      "用于每个试次的厂商学习速率搜索", example))
        else:
            settings[option] = _integer(values[field], field, 1, maximum)
    settings["NumOfTrials"] = _integer(values.get("num_trials", 1), "num_trials", 1, 60)
    frame = values.get("frame_size", 64)
    if "frame_sizes" in values:
        frames = values["frame_sizes"]
        if not isinstance(frames, list) or not frames:
            raise CaseError("frame_sizes 必须是帧长数组", code="E_INPUT_INVALID")
        if len(frames) != 1:
            raise CaseError("地址学习速率配方每个用例只覆盖一个帧长", code="E_METHOD_GAP")
        if "frame_size" in values and frame != frames[0]:
            raise CaseError("frame_size 与 frame_sizes 不一致", code="E_INPUT_INVALID")
        frame = frames[0]
    settings["FrameSize"] = _integer(frame, "frame_size", 64, 9216)
    if _ADDRESS_RATE.search(requirement):
        raise CaseError("此配方测量学习帧/秒，未验证换算为每秒新增地址数", code="E_METHOD_GAP")
    acceptance = values.get("acceptance", {})
    if not isinstance(acceptance, dict):
        raise CaseError("acceptance 必须是对象", code="E_INPUT_INVALID")
    if acceptance.keys() - {"learning_rate_fps_min"}:
        raise CaseError("地址学习速率配方仅覆盖 learning_rate_fps_min 产品门槛",
                        code="E_METHOD_GAP")
    minimum = None
    if "learning_rate_fps_min" in acceptance:
        minimum = _integer(acceptance["learning_rate_fps_min"], "learning_rate_fps_min",
                           1, _MAX_RATE)
    if match := _MINIMUM_TEXT.search(requirement):
        requested = _integer(int(match[1]), "learning_rate_fps_min", 1, _MAX_RATE)
        if minimum is not None and minimum != requested:
            raise CaseError("需求与回答的最低学习帧率不一致", code="E_METHOD_CONFLICT")
        minimum = requested
    elif minimum is None and _PRODUCT_TEXT.search(requirement):
        questions.append(Question("acceptance", "产品最低学习速率是多少帧/秒？",
                                  "区分产品门槛和搜索最低档",
                                  '{"learning_rate_fps_min":1000}'))
    resolution = values.get("learning_rate_resolution_fps")
    if "learning_rate_resolution_fps" in values:
        resolution = _integer(resolution, "learning_rate_resolution_fps", 1, 16777216)
    timeout = values.get("benchmark_timeout_sec")
    if "benchmark_timeout_sec" in values:
        timeout = _integer(timeout, "benchmark_timeout_sec", 1, TIMEOUT_MAX_SEC)
    if questions:
        return None, questions
    low, initial, high = (settings["MinLearningRate"], settings["InitialLearningRate"],
                          settings["MaxLearningRate"])
    settings["Resolution"] = resolution if resolution is not None else min(2, high - low)
    if not low <= initial <= high or not 0 < settings["Resolution"] <= high - low:
        raise CaseError("学习帧率范围应包含初始值，且分辨率不得超出范围宽度",
                        code="E_INPUT_INVALID")
    age, count, trials = settings["AgingTime"], settings["MacAddrCount"], settings["NumOfTrials"]
    if count >= age * low:
        raise CaseError("学习最低档即使每地址只发一帧也无法在 DUT 老化前发完",
                        code="E_INPUT_INVALID")
    if timeout is None:
        timeout = min(TIMEOUT_MAX_SEC, trials * age * 30 + 120)
    if timeout <= trials * count / initial:
        raise CaseError("序列等待上限不足以覆盖各试次的首次学习发送",
                        code="E_INPUT_INVALID")
    plan = benchmark_sequence(
        config_action="learning_rate_config",
        config_params={**dict(zip(PORT_ROLES, ports, strict=True)), "settings": settings},
        result_action="learning_rate_results", result_id="learning_rate_result",
        timeout=timeout, criteria=[],
        reason="RFC2889 §5.8 厂商三端口序列，在固定 MAC 地址数下搜索学习帧率",
    )
    plan.update(recipe=RECIPE, chassis=chassis.strip(), ports=ports,
                address_learning_roles=role_preview(ports))
    if minimum is not None:
        plan["learning_rate_fps_min"] = minimum
    return plan, []


def learning_rate_acceptance(measurement: dict[str, Any], minimum: int) -> dict[str, Any]:
    """Compare the product threshold with measured rates in each trial."""
    trials = measurement.get("trials", [])
    timing_verified = measurement.get("aging_timing") == "verified_iterations"
    outcomes = []
    for trial in trials:
        lower, upper = trial["verified_lower"], trial["known_failed_upper"]
        if lower is not None and lower >= minimum:
            outcomes.append(True)
        elif timing_verified and upper is not None and upper <= minimum:
            outcomes.append(False)
        else:
            outcomes.append(None)
    passed = False if False in outcomes else None if not outcomes or None in outcomes else True
    return {"ref": ["learning_rate_result", "trials"], "min": minimum, "passed": passed,
            "actual": trials,
            "note": "采用各试次实测学习帧率。判为不合格还需证实失败点在 MAC 老化前完成验证。"}
