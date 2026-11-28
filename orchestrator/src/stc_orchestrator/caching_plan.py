"""Inputs and fixed execution for the vendor RFC2889 address caching test."""
from __future__ import annotations

import re
from typing import Any

from .benchmark_plan import TIMEOUT_MAX_SEC, benchmark_sequence
from .case import CaseError
from .intake import Question

RECIPE = "vendor_rfc2889_address_caching_capacity"
METHOD = "rfc2889.address_caching_capacity"
METRIC = "address_caching_capacity"
PORT_ROLES = ("test_port", "learning_port", "monitor_port")
ANSWERS = frozenset({
    *PORT_ROLES, "ports", "aging_time_sec", "learning_rate_fps", "initial_addresses",
    "min_addresses", "max_addresses", "resolution_addresses", "num_trials", "benchmark_timeout_sec",
    "frame_size", "frame_sizes", "acceptance", "test_type", "metric",
})
_REQUIRED = {
    "aging_time_sec": ("AgingTime", 3600, "DUT 实际 MAC 表老化秒数", "300"),
    "learning_rate_fps": ("LearningRate", 4294967295, "学习帧每秒帧数", "50"),
    "initial_addresses": ("InitialNumAddrs", 16777215, "首次迭代地址数量", "2000"),
    "min_addresses": ("MinNumAddrs", 16777216, "搜索最低地址数", "100"),
    "max_addresses": ("MaxNumAddrs", 16777216, "搜索最高地址数", "4096"),
}
_LEARNING_RATE_TEXT = re.compile(r"(?:学习(?:速率|帧率)|learning rate)\s*[:：=]?\s*(\d+)"
                                r"\s*(?:fps|pps|帧/秒)", re.I)
_AGE_TEXT = re.compile(r"(?:老化(?:时间)?|ag(?:e|ing) time)\s*[:：=]?\s*(\d+)\s*(?:秒|s\b)",
                       re.I)
_ROLE_LABELS = ("测试口", "学习口", "监视口")
_MINIMUM_TEXT = re.compile(
    r"(?:(?:容量|capacity)\s*(?:至少|最少|不得低于|不低于|>=|≥|at least|minimum)"
    r"|最低容量|最小容量|minimum capacity)\s*[:：]?\s*"
    r"(\d+)\s*(?:个?\s*(?:地址|mac)|addresses?)", re.I)
_PRODUCT_TEXT = re.compile(
    r"(?:容量|capacity).{0,12}(?:至少|最少|最低|不低于|>=|≥|at least|minimum)"
    r"|最低容量|最小容量|minimum capacity", re.I)


def caching_text_fields(requirement: str) -> tuple[dict[str, Any], str]:
    """Consume explicitly labelled roles and quantities and retain other text."""
    fields, remaining = address_test_text_fields(requirement)
    if match := _LEARNING_RATE_TEXT.search(remaining):
        fields["learning_rate_fps"] = int(match[1])
        remaining = _LEARNING_RATE_TEXT.sub("", remaining, count=1)
    return fields, remaining


def address_test_text_fields(requirement: str) -> tuple[dict[str, Any], str]:
    """Consume roles and time shared by the RFC2889 address tests."""
    fields: dict[str, Any] = {}
    remaining = requirement
    for role, label in zip(PORT_ROLES, _ROLE_LABELS, strict=True):
        pattern = re.compile(rf"(?:{label}|\b{role}\b)\s*[:：=]?\s*(\d+/\d+/\d+)")
        if match := pattern.search(remaining):
            fields[role] = match[1]
            remaining = pattern.sub("", remaining, count=1)
    if match := _AGE_TEXT.search(remaining):
        fields["aging_time_sec"] = int(match[1])
        remaining = _AGE_TEXT.sub("", remaining, count=1)
    return fields, remaining


def caching_plan(values: dict[str, Any], requirement: str
                 ) -> tuple[dict[str, Any] | None, list[Question]]:
    """Compile a named three-port plan, or collect only missing inputs."""
    questions: list[Question] = []
    chassis, ports = _three_port_questions(values, questions)
    settings: dict[str, int] = {}
    for field, (option, maximum, label, example) in _REQUIRED.items():
        if field not in values:
            questions.append(Question(field, f"本次{label}是多少？",
                                      "用于厂商序列的每次地址缓存搜索", example))
            continue
        settings[option] = _integer(values[field], field, 1, maximum)
    settings["Resolution"] = _integer(
        values.get("resolution_addresses", 1), "resolution_addresses", 1, 16777216)
    settings["NumOfTrials"] = _integer(values.get("num_trials", 1), "num_trials", 1, 60)
    frame = values.get("frame_size", 64)
    if "frame_sizes" in values:
        frames = values["frame_sizes"]
        if not isinstance(frames, list) or not frames:
            raise CaseError("frame_sizes 必须是帧长数组", code="E_INPUT_INVALID")
        if len(frames) != 1:
            raise CaseError("地址缓存容量配方每个用例只覆盖一个帧长", code="E_METHOD_GAP")
        if "frame_size" in values and frame != frames[0]:
            raise CaseError("frame_size 与 frame_sizes 不一致", code="E_INPUT_INVALID")
        frame = frames[0]
    settings["FrameSize"] = _integer(frame, "frame_size", 64, 9216)
    acceptance = values.get("acceptance", {})
    if not isinstance(acceptance, dict):
        raise CaseError("acceptance 必须是对象", code="E_INPUT_INVALID")
    if acceptance.keys() - {"address_capacity_min"}:
        raise CaseError("地址缓存容量配方仅覆盖 address_capacity_min 产品门槛", code="E_METHOD_GAP")
    minimum = acceptance.get("address_capacity_min")
    if "address_capacity_min" in acceptance:
        minimum = _integer(minimum, "address_capacity_min", 1, 4294967295)
    if match := _MINIMUM_TEXT.search(requirement):
        requested = _integer(int(match[1]), "address_capacity_min", 1, 4294967295)
        if minimum is not None and minimum != requested:
            raise CaseError("需求和回答的最低地址容量不一致", code="E_METHOD_CONFLICT")
        minimum = requested
    elif minimum is None and _PRODUCT_TEXT.search(requirement):
        questions.append(Question("acceptance", "产品最低容量是多少个地址？",
                                  "区分产品门槛和搜索最低地址数", '{"address_capacity_min":70}'))
    if questions:
        return None, questions
    low, initial, high = (settings["MinNumAddrs"], settings["InitialNumAddrs"],
                          settings["MaxNumAddrs"])
    if not low <= initial <= high or not 0 < settings["Resolution"] <= high - low:
        raise CaseError("地址范围应包含初始值，且分辨率不得超出范围宽度", code="E_INPUT_INVALID")
    age = settings["AgingTime"]
    if high >= age * settings["LearningRate"]:
        raise CaseError("按学习速率发完最高地址数必须早于 DUT 老化时间", code="E_INPUT_INVALID")
    # A definite minimum based on one age interval per trial plus initial learning.
    minimum_window = settings["NumOfTrials"] * (age + initial / settings["LearningRate"])
    timeout = values.get(
        "benchmark_timeout_sec", min(TIMEOUT_MAX_SEC, age * settings["NumOfTrials"] * 30 + 120))
    timeout = _integer(timeout, "benchmark_timeout_sec", 1, TIMEOUT_MAX_SEC)
    if timeout <= minimum_window:
        raise CaseError("序列等待上限不足以覆盖各试次的老化与首轮学习",
                        code="E_INPUT_INVALID" if "benchmark_timeout_sec" in values
                        else "E_METHOD_GAP")
    config = {role: values[role] for role in PORT_ROLES}
    plan = benchmark_sequence(
        config_action="caching_config", config_params={**config, "settings": settings},
        result_id="caching_result", result_action="caching_results",
        timeout=timeout, criteria=[],
        reason="RFC2889 §5.7 厂商序列，单广播域三端口，按测试流计数验证容量",
    )
    plan.update(recipe=RECIPE, chassis=chassis.strip(), ports=ports)
    plan["address_caching_roles"] = role_preview(ports)
    if minimum is not None:
        plan["address_capacity_min"] = minimum
    return plan, []


def caching_acceptance(measurement: dict[str, Any], minimum: int) -> dict[str, Any]:
    """Compare the product minimum with every observed capacity interval."""
    trials = measurement.get("trials", [])
    outcomes = []
    for trial in trials:
        lower, upper = trial["verified_lower"], trial["known_failed_upper"]
        if lower is not None and lower >= minimum:
            outcomes.append(True)
        elif upper is not None and upper <= minimum:
            outcomes.append(False)
        else:
            outcomes.append(None)
    passed = False if False in outcomes else None if not outcomes or None in outcomes else True
    return {"ref": ["caching_result", "trials"], "min": minimum, "passed": passed,
            "actual": trials,
            "note": "各试次验证通过的下界达到门槛才为通过。失败边界在门槛以内则不合格。"}


def _integer(value: Any, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise CaseError(f"{name} 必须是 {low}..{high} 的整数", code="E_INPUT_INVALID")
    return value


def _three_port_questions(values: dict[str, Any], questions: list[Question]
                          ) -> tuple[str | None, list[str]]:
    """Resolve a TestCenter chassis and the ordered RFC2889 address-test ports."""
    chassis = values.get("chassis")
    if chassis is None:
        questions.append(Question("chassis", "使用哪台 TestCenter 机箱？",
                                  "三端口必须属于已验证的仪表拓扑", "192.0.2.10"))
    elif not isinstance(chassis, str) or not chassis.strip():
        raise CaseError("chassis 必须是非空设备地址", code="E_INPUT_INVALID")
    for role, label in zip(PORT_ROLES, _ROLE_LABELS, strict=True):
        if role not in values:
            questions.append(Question(role, f"哪个仪表端口用作{label}？",
                                      "三端口角色决定验证路径和泛洪的计数范围", "1/1/1"))
        elif not isinstance(values[role], str) or not re.fullmatch(r"\d+/\d+/\d+", values[role]):
            raise CaseError(f"{role} 必须是三段数字端口标识，如 1/1/1", code="E_INPUT_INVALID")
    ports = [values[role] for role in PORT_ROLES if role in values]
    if len(set(ports)) != len(ports):
        raise CaseError("测试口、学习口和监视口必须各不相同", code="E_INPUT_INVALID")
    if "ports" in values:
        given = values["ports"]
        if (not isinstance(given, list) or len(given) != 3
                or any(not isinstance(port, str) or not re.fullmatch(r"\d+/\d+/\d+", port)
                       for port in given) or len(set(given)) != 3):
            raise CaseError("ports 必须有三个不同的三段数字端口标识", code="E_INPUT_INVALID")
        if any(role in values and values[role] != port
               for role, port in zip(PORT_ROLES, given, strict=True)):
            raise CaseError("ports 必须按测试、学习、监视顺序匹配已明确的角色",
                            code="E_INPUT_INVALID")
    return chassis, ports


def role_preview(ports: list[str]) -> dict[str, dict[str, str]]:
    """Display the three address-test roles used during device generation."""
    return {"test": {"port": ports[0], "device_mac": "02:00:00:00:00:01"},
            "learning": {"port": ports[1], "device_mac": "02:00:00:00:00:02"},
            "monitor": {"port": ports[2]}}
