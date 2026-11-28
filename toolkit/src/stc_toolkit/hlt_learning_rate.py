"""Fixed RFC2889 address learning rate sequence and result measurements."""
from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any

from . import gate, tclgen
from .hlt_benchmark import _one, _perform, benchmark_result_table, prepare_benchmark
from .hlt_caching import (
    _LEARNING,
    _ROLE_MACS,
    _arm_role_counters,
    _role_counter_results,
    benchmark_device,
)
from .hlt_errors import _error

if TYPE_CHECKING:
    from .hltapi import HltSession

RECIPE = "vendor_rfc2889_address_learning_rate"
RESULT_VIEW = "RFC2889AddressLearningRateTestResultDetailedSummaryView"
SETUP_COMMAND = "Rfc2889SetupAddressLearningRateTest"
READBACK_REVISION = 1
_CONFIG = "children-Rfc2889AddrLearningRateConfig"
_UINT32_MAX = 4294967295
_BOUNDS = {
    "AgingTime": (1, 3600), "FrameSize": (64, 9216), "MacAddrCount": (1, 16777216),
    "InitialLearningRate": (1, _UINT32_MAX), "MinLearningRate": (1, _UINT32_MAX),
    "MaxLearningRate": (1, _UINT32_MAX), "Resolution": (1, 16777216), "NumOfTrials": (1, 60),
}
_FLOOD_FIELDS = ("test_flood_frames", "learning_flood_frames", "monitor_flood_frames")
_ITERATION_FIELDS = {"trial", "iteration", "configured_learning_fps", "offered_learning_fps",
                     "test_tx_frames", "learning_rx_frames", *_FLOOD_FIELDS}
_TIMING_FIELD = "first_learning_to_last_verification_sec"
_NUMERIC_FIELDS = {"offered_learning_fps", "reported_learning_fps", _TIMING_FIELD}


def learning_rate_readback_valid(contract: Any) -> bool:
    """Validate the fixed view's site-qualified column layout and rate semantics."""
    if not isinstance(contract, dict) or contract.get("layout") not in {
            "iterations", "trial_summary"}:
        return False
    iterative = contract["layout"] == "iterations"
    columns = contract.get("columns")
    if not isinstance(columns, dict):
        return False
    with_timing = iterative and _TIMING_FIELD in columns
    if iterative:
        fields = _ITERATION_FIELDS | ({_TIMING_FIELD} if with_timing else set())
        scope_valid = (
            contract.get("offered_rate_scope") == "learning_port_measured_tx_fps"
            and contract.get("verification_scope") == "test_to_learning_fixed_mac_count"
            and contract.get("flood_scope") == "verification_traffic_by_role"
            and (not with_timing or contract.get("timing_scope") == "observed_learning_to_verify")
        )
    else:
        fields = {"reported_learning_fps"}
        if "configured_learning_fps" in columns:
            fields.add("configured_learning_fps")
        if contract.get("single_trial_summary") is not True:
            fields.add("trial")
        scope_valid = contract.get("summary_scope") in {
            "vendor_final_configured_learning_fps", "vendor_final_measured_learning_tx_fps",
        }
    return (
        type(contract.get("revision")) is int
        and contract["revision"] == READBACK_REVISION
        and all(type(contract.get(key)) is int and contract[key] in (0, 1)
                for key in (("trial_base", "iteration_base") if iterative else ("trial_base",)))
        and contract.get("generator_counter_scope") in {"terminal_snapshot", "whole_run"}
        and scope_valid and columns.keys() == fields
        and all(isinstance(name, str) and name.strip() for name in columns.values())
        and len(set(columns.values())) == len(fields)
    )


def learning_rate_config(self: HltSession, test_port: str, learning_port: str, monitor_port: str,
                         settings: dict[str, Any]) -> dict[str, Any]:
    """Generate the address learning sequence with a fixed number of addresses."""
    ports = [test_port, learning_port, monitor_port]
    if (self.recipe != RECIPE or self.active or self.benchmark_setup
            or any(not isinstance(port, str) for port in ports) or len(set(ports)) != 3
            or not isinstance(settings, dict) or settings.keys() != _BOUNDS.keys()
            or any(type(settings[key]) is not int or not low <= settings[key] <= high
                   for key, (low, high) in _BOUNDS.items())):
        raise _error("E_HLT_ARGS", "地址学习速率需要三个不同端口及明确的仪表参数")
    low, initial, high = (settings["MinLearningRate"], settings["InitialLearningRate"],
                          settings["MaxLearningRate"])
    if (not low <= initial <= high or settings["Resolution"] > high - low
            or settings["MacAddrCount"] >= settings["AgingTime"] * low):
        raise _error("E_HLT_ARGS", "学习速率范围、分辨率与固定地址数/老化时间不相容")
    if self.verify and not any(profile.get("ports") == ports for profile in self.profiles):
        gate.require_verified(set(), f"hlt_{RECIPE}")
    if self.readback.get("single_trial_summary") is True and settings["NumOfTrials"] != 1:
        raise _error("E_HLT_ARGS", "现场摘要没有试次编号，目前仅验证了单试次")
    project = prepare_benchmark(self, ports)
    if self._get(self.benchmark_sequencer, "children") or self._get(project, _CONFIG):
        raise _error("E_HLT_EVIDENCE", "配置前序列或项目已有测试，无法限定本次作用域",
                     state_changed="unknown")
    test, learning = [benchmark_device(self, project, self._port(port), mac)
                      for port, mac in zip(ports[:2], _ROLE_MACS, strict=True)]
    if test["device"] == learning["device"] or test["eth_mac"] == learning["eth_mac"]:
        raise _error("E_HLT_EVIDENCE", "测试与学习设备或其 MAC 重复", state_changed="unknown")
    setup = _perform(
        self, SETUP_COMMAND, **settings, LearningFreqMode=_LEARNING,
        SrcDeviceList=[test["device"]], DstDeviceList=[learning["device"]],
        MonitorPortList=[self._port(monitor_port)],
    )
    self._eval(tclgen.render_apply())
    config = _one(self, project, _CONFIG)
    applied = {key: self._get(config, key) for key in settings if key != "FrameSize"}
    applied["FrameSize"] = _one(self, config, "CustomFrameSizeList")
    operation = {key: self._get(config, key).upper() for key in (
        "LearningFreqMode", "LearningMode", "FrameSizeIterationMode", "ResultsOption",
        "EnableLearning", "L2LearningRepeatCount", "DelayAfterTransmission",
    )}
    if (any(str(value) != applied[key] for key, value in settings.items())
            or operation["LearningFreqMode"] != _LEARNING
            or operation["LearningMode"] != "L2_LEARNING"
            or operation["FrameSizeIterationMode"] != "CUSTOM"
            or operation["EnableLearning"] not in {"TRUE", "1"}
            or operation["ResultsOption"] != "CLASSIC"):
        raise _error("E_HLT_EVIDENCE", "地址学习序列未读回计划参数与逐轮二层学习模式",
                     raw=str({"settings": applied, "operation": operation}),
                     state_changed="unknown")
    fixed = (test, learning) if settings["MacAddrCount"] == 1 else None
    roles = _arm_role_counters(self, project, ports, "learning-rate-sequence.xml",
                               fixed_devices=fixed)
    self.benchmark_before_file = self._get(self.benchmark_result_setting, "CurrentResultFileName")
    self.benchmark_setup = settings
    return {"settings": applied, "operation": operation, "test": test, "learning": learning,
            "monitor_port": monitor_port, "monitor_handle": self._port(monitor_port),
            "config": config, "setup": setup, **roles}


def learning_rate_results(self: HltSession) -> dict[str, Any]:
    """Preserve the table, observed roles and independently calibrated rate interpretation."""
    result = benchmark_result_table(self, RESULT_VIEW)
    result.update(_role_counter_results(self))
    if "measurement_gap" in result:
        return result
    if not learning_rate_readback_valid(self.readback):
        return {**result, "measurement_gap": "缺少已验证的学习帧率及试次结果列合同"}
    try:
        iterations, trials = normalize_learning_rate_table(
            result, self.readback, self.benchmark_setup)
    except ValueError as exc:
        return {**result, "measurement_gap": str(exc)}
    timely = bool(iterations) and _TIMING_FIELD in iterations[0]
    return {**result, "iterations": iterations, "trials": trials,
            "configured_mac_addr_count": self.benchmark_setup["MacAddrCount"],
            "configured_aging_time_sec": self.benchmark_setup["AgingTime"],
            "configured_resolution_fps": self.benchmark_setup["Resolution"],
            "rate_unit": "learning_frames_per_second",
            "aging_timing": "verified_iterations" if timely else "per_iteration_timing_unobserved"}


def normalize_learning_rate_table(result: dict[str, Any], readback: dict[str, Any],
                                  settings: dict[str, int]
                                  ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Interpret a calibrated rate summary or iteration table without inventing endpoints."""
    columns, rows = result["columns"], result["rows"]
    if not rows or len(set(columns)) != len(columns) or any(
            name not in columns for name in readback["columns"].values()):
        raise ValueError("学习速率结果为空或缺少已确认的唯一列")
    indexes = {key: columns.index(name) for key, name in readback["columns"].items()}
    points = []
    for row in rows:
        if len(row) != len(columns):
            raise ValueError("学习速率结果行列数不符")
        point = {}
        for key, pos in indexes.items():
            raw = row[pos]
            if key in _NUMERIC_FIELDS:
                rate = float(raw)
                if not math.isfinite(rate) or rate <= 0:
                    raise ValueError("学习速率或经过时长非有限正值")
                point[key] = rate
            else:
                if not re.fullmatch(r"[0-9]+", raw):
                    raise ValueError("学习速率结果的计数、设置速率或编号无效")
                point[key] = int(raw)
        points.append(point)
    trial_base = readback["trial_base"]
    trial_numbers = set(range(trial_base, trial_base + settings["NumOfTrials"]))
    if readback["layout"] == "trial_summary" and readback.get("single_trial_summary") is True:
        if settings["NumOfTrials"] != 1 or len(points) != 1:
            raise ValueError("无试次编号摘要只适用于本次唯一试次")
        points[0]["trial"] = trial_base
    if {point["trial"] for point in points} != trial_numbers:
        raise ValueError("学习速率结果试次遗漏或越界")
    low, high = settings["MinLearningRate"], settings["MaxLearningRate"]
    if any(not low <= point["configured_learning_fps"] <= high
           for point in points if "configured_learning_fps" in point):
        raise ValueError("学习速率结果中的配置档位超出搜索范围")

    trials = []
    if readback["layout"] == "trial_summary":
        if len(points) != len(trial_numbers):
            raise ValueError("学习速率摘要有重复试次")
        measured = readback["summary_scope"] == "vendor_final_measured_learning_tx_fps"
        for point in sorted(points, key=lambda row: row["trial"]):
            rate = point["reported_learning_fps"]
            configured = point.get("configured_learning_fps", None if measured else rate)
            if not measured and (rate != configured or not low <= rate <= high):
                raise ValueError("学习速率摘要报告值与已验证的配置档位口径不符")
            trials.append({"trial": point["trial"] - trial_base + 1,
                           "reported_learning_fps": rate, "configured_learning_fps": configured,
                           "reported_rate_basis": "measured" if measured else "configured",
                           "verified_lower": rate if measured else None, "known_failed_upper": None,
                           "outcome": "upper_bound" if configured == high else "vendor_reported"})
        return [], trials

    iterations = []
    groups: dict[int, list[dict[str, Any]]] = {}
    seen: set[tuple[int, int]] = set()
    for point in sorted(points, key=lambda row: (row["trial"], row["iteration"])):
        trial = point["trial"] - trial_base + 1
        iteration = point["iteration"] - readback["iteration_base"] + 1
        if iteration < 1 or (trial, iteration) in seen:
            raise ValueError("学习速率迭代编号越界或重复")
        seen.add((trial, iteration))
        tx, rx = point["test_tx_frames"], point["learning_rx_frames"]
        if tx != settings["MacAddrCount"] or rx > tx:
            raise ValueError("验证流计数与固定地址数/转发口径不符")
        if _TIMING_FIELD in point and point[_TIMING_FIELD] >= settings["AgingTime"]:
            raise ValueError("实际学习到验证的时窗达到 DUT 老化时间")
        observed = {**point, "trial": trial, "iteration": iteration,
                    "passed_search_point": rx == tx and not any(point[k] for k in _FLOOD_FIELDS)}
        groups.setdefault(trial, []).append(observed)
        iterations.append(observed)

    for trial, rows in groups.items():
        passed = [row for row in rows if row["passed_search_point"]]
        failed = [row for row in rows if not row["passed_search_point"]]
        lower = max((row["offered_learning_fps"] for row in passed), default=None)
        upper = min((row["offered_learning_fps"] for row in failed), default=None)
        configured_lower = max((row["configured_learning_fps"] for row in passed), default=None)
        configured_upper = min((row["configured_learning_fps"] for row in failed), default=None)
        if ((lower is not None and upper is not None and lower >= upper)
                or (configured_lower is not None and configured_upper is not None
                    and configured_lower >= configured_upper)):
            raise ValueError("学习速率已观察通过/失败点冲突")
        outcome = "bounded"
        if configured_lower == high:
            outcome = "upper_bound"
        elif configured_upper == low:
            outcome = "no_working_point"
        elif (configured_lower is not None and configured_upper is not None
              and configured_upper - configured_lower <= settings["Resolution"]):
            outcome = "converged"
        trials.append({"trial": trial, "verified_lower": lower, "known_failed_upper": upper,
                       "configured_pass_fps": configured_lower,
                       "configured_fail_fps": configured_upper, "outcome": outcome})
    return iterations, trials
