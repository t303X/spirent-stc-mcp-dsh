"""Fixed vendor RFC2544 sequences on a reserved HLT port pair."""
from __future__ import annotations

import math
from pathlib import Path
from tempfile import mkdtemp
from typing import TYPE_CHECKING, Any

from spirent_mcp.config import CONFIG

from . import gate, tclgen
from .hlt_errors import _error
from .hlt_load_matrix import (
    FRAME_LOSS,
    LATENCY,
    LATENCY_SCALE_US,
    LATENCY_TYPES,
    configure_matrix,
    matrix_fields,
    read_matrix,
    valid_loads,
)
from .hlt_load_matrix import SETUPS as MATRIX_SETUPS
from .hlt_traffic import observe_ipv6_stream, traffic_profile
from .tclparse import parse_command_reply, split_tcl_list

if TYPE_CHECKING:
    from .hltapi import HltSession

RECIPE = "vendor_rfc2544_throughput"
RESULT_VIEW = "RFC2544ThroughputTestResultDetailedSummaryView"
RESULT_FIELDS = ("frame_size_bytes", "trial", "throughput_pct", "tx_frames", "rx_frames")
SETUPS = {RECIPE: "Rfc2544SetupThroughputTest", **MATRIX_SETUPS}
RESULT_VIEWS = {RECIPE: RESULT_VIEW,
                FRAME_LOSS: "RFC2544FrameLossTestResultDetailedSummaryView",
                LATENCY: "RFC2544LatencyTestResultDetailedSummaryView"}
READBACK_REVISION = 1
SEARCH_MODES = {"BINARY", "STEP", "COMBO"}
METHOD_OPTIONS = {
    "DurationMode": "SECONDS", "LearningMode": "L2_LEARNING",
    "LearningFreqMode": "LEARN_EVERY_ITERATION", "TrafficPattern": "PAIR",
    "LoadUnits": "PERCENT_LINE_RATE", "EnableBidirectionalTraffic": False,
}


def benchmark_readback_valid(contract: Any, recipe: str = RECIPE) -> bool:
    """Require the site-observed summary column and measurement-unit contract."""
    fields = RESULT_FIELDS if recipe == RECIPE else matrix_fields(recipe)
    return (isinstance(contract, dict)
            and type(contract.get("revision")) is int
            and contract["revision"] == READBACK_REVISION
            and type(contract.get("trial_base")) is int
            and contract["trial_base"] in (0, 1)
            and (contract.get("throughput_unit") == "percent_line_rate" if recipe == RECIPE
                 else (contract.get("load_unit") == "percent_line_rate"
                       and type(contract.get("offered_tolerance_pp")) in (int, float)
                       and 0.001 <= contract["offered_tolerance_pp"] <= 1
                       and (recipe != FRAME_LOSS
                            or contract.get("complete_test_states") in (
                                ["PASSED"], ["PASSED", "FAILED"]))
                       and (recipe != LATENCY
                            or contract.get("latency_unit") in LATENCY_SCALE_US)))
            and contract.get("rx_scope") == "expected_rx_port"
            and isinstance(columns := contract.get("columns"), dict)
            and columns.keys() == set(fields)
            and all(isinstance(name, str) and name.strip() for name in columns.values())
            and len(set(columns.values())) == len(fields))


def _one(self: HltSession, handle: str, attr: str) -> str:
    values = split_tcl_list(self._get(handle, attr))
    if len(values) != 1:
        raise _error("E_HLT_EVIDENCE", f"{handle}.{attr} 未返回唯一对象", raw=str(values),
                     state_changed="unknown")
    return values[0]


def _perform(self: HltSession, command: str, **attrs: Any) -> dict[str, Any]:
    raw = self._eval(tclgen.render_perform(command, attrs))
    reply = parse_command_reply(raw)
    # The wizard command need not expose a State property in 5.18.
    if (reply["state"] and reply["state"] != "COMPLETED") or (
            not reply["state"] and command not in {
                *SETUPS.values(), "Rfc2889SetupAddressCachingCapacityTest",
                "Rfc2889SetupAddressLearningRateTest", "Rfc2889SetupMaxForwardingRateTest",
                "QueryResult",
            }):
        raise _error("E_HLT_EVIDENCE", f"{command} 完成状态无法确认", raw=raw,
                     state_changed="unknown")
    return {"raw": raw, **reply}


def benchmark_config(self: HltSession, tx: str, rx: str, attrs: dict[str, Any],
                     settings: dict[str, Any]) -> dict[str, Any]:
    """Create a scoped signed stream and generate a fixed sequencer benchmark."""
    tx_handle, rx_handle = self._port(tx), self._port(rx)
    frames = settings.get("FrameSizeList")
    mode = settings.get("SearchMode")
    common = {"Duration", "NumOfTrials", "FrameSizeList"}
    search = {"RateLowerLimit", "RateUpperLimit", "RateInitial", "Resolution", "RateStep",
              "Backoff"}
    if (self.recipe not in SETUPS or self.active or self.benchmark_setup or tx == rx
            or not isinstance(frames, list) or not frames
            or not all(type(item) is int and 64 <= item <= 9216 for item in frames)
            or len(set(frames)) != len(frames)
            or type(settings.get("Duration")) is not int or not 1 <= settings["Duration"] <= 3600
            or type(settings.get("NumOfTrials")) is not int
            or not 1 <= settings["NumOfTrials"] <= 60
            or attrs.get("frame_size") != frames[0] or "rate_pps" in attrs):
        raise _error("E_HLT_ARGS", "厂商基准需要两端口、明确百分比负载和合法的帧长/试次矩阵")
    method_options = dict(METHOD_OPTIONS)
    if self.recipe == RECIPE:
        if (settings.keys() != common | search | {"SearchMode"}
                or not isinstance(mode, str) or mode not in SEARCH_MODES
                or any(type(settings[key]) not in (int, float)
                       or not 0.001 <= settings[key] <= 100 for key in search)
                or not (settings["RateLowerLimit"] <= settings["RateInitial"]
                        <= settings["RateUpperLimit"])
                or not settings["RateLowerLimit"] < settings["RateUpperLimit"]
                or settings["Backoff"] >= 100
                or attrs.get("rate_percent") != settings["RateInitial"]):
            raise _error("E_HLT_ARGS", "厂商吞吐搜索边界、初始负载或步进不合法")
        method_options["AcceptableFrameLoss"] = 0
    else:
        latency = {"LatencyType"} if self.recipe == LATENCY else set()
        if (settings.keys() != common | {"LoadList"} | latency
                or not valid_loads(settings["LoadList"])
                or attrs.get("rate_percent") != settings["LoadList"][0]
                or (latency and (not isinstance(settings["LatencyType"], str)
                                 or settings["LatencyType"] not in LATENCY_TYPES))):
            raise _error("E_HLT_ARGS", "厂商矩阵负载列表、初始负载或时延口径不合法")
    profile = traffic_profile(attrs)
    profile_mode = ({"search_mode": mode} if self.recipe == RECIPE else
                    {"latency_type": settings["LatencyType"]} if self.recipe == LATENCY else {})
    if self.verify and not any(
            item.get("ports") == [tx, rx] and item.get("profile") == profile
            and all(item.get(key) == value for key, value in profile_mode.items())
            for item in self.profiles):
        gate.require_verified(set(), f"hlt_{self.recipe}")

    project = prepare_benchmark(self, [tx, rx])
    stream = self.traffic_config(tx, rx, attrs)["stream"]
    self._eval(tclgen.render_config(stream, {"ExpectedRx-targets": [rx_handle]}))
    original_children = set()
    if self.recipe in MATRIX_SETUPS:
        original_children = set(split_tcl_list(self._get(self.benchmark_sequencer, "children")))
        metadata = set(split_tcl_list(self._get(
            self.benchmark_sequencer, "children-BenchmarkSequenceableCommandProperties")))
        if original_children - metadata:
            raise _error("E_HLT_EVIDENCE", "项目已有序列命令，无法验证独立的本次基准",
                         state_changed="unknown")
    setup = _perform(self, SETUPS[self.recipe], **settings, **method_options, TrafficList=[stream])
    if self.recipe in MATRIX_SETUPS:
        readback = configure_matrix(self, project, stream, settings, _perform, _one,
                                    original_children)
    else:
        self._eval(tclgen.render_apply())
        readback = {}
    if (split_tcl_list(self._get(stream, "ExpectedRx-targets")) != [rx_handle]
            or split_tcl_list(self._get(tx_handle, "children-StreamBlock")) != [stream]
            or split_tcl_list(self._get(rx_handle, "children-StreamBlock"))):
        raise _error("E_HLT_EVIDENCE", "应用后测试流方向或预期接收端口无法确认",
                     state_changed="unknown")
    headers = ({"ipv6_readback": observe_ipv6_stream(self, stream, attrs)}
               if attrs.get("l3_protocol") == "ipv6" else {})
    self.benchmark_before_file = self._get(self.benchmark_result_setting, "CurrentResultFileName")
    self.benchmark_setup = settings
    return {"settings": {**settings, **method_options}, **headers,
            "config_readback": readback, "stream": stream, "tx_port": tx, "rx_port": rx,
            "generator_handles": self.benchmark_generators, "setup": setup}


def prepare_benchmark(self: HltSession, ports: list[str]) -> str:
    """Confirm isolated project and instrument idle state before sequence configuration."""
    handles = {self._port(port) for port in ports}
    self.active.add(self.recipe)

    project = _one(self, "system1", "children-Project")
    mapped_ports = split_tcl_list(self._get(project, "children-Port"))
    if len(mapped_ports) != len(ports) or set(mapped_ports) != handles:
        raise _error("E_HLT_EVIDENCE", "厂商基准需要仅含本次预约端口的项目",
                     raw=str(mapped_ports), state_changed="unknown")
    self.benchmark_sequencer = _one(self, "system1", "children-Sequencer")
    self.benchmark_result_setting = _one(self, project, "children-TestResultSetting")
    generators = {port: _one(self, handle, "children-Generator")
                  for port, handle in self.ports.items()}
    initial = benchmark_state(self)
    idle = initial["idle"] and all(self._get(handle, "State").upper() == "STOPPED"
                                  for handle in generators.values())
    if not idle:
        # Existing activity is outside this recipe. Do not stop it or release its ports.
        raise _error("E_STOP_UNCONFIRMED", "执行前已发现其他或未知活动，请现场检查",
                     raw=str(initial), state_changed="unknown")
    self.benchmark_generators = generators
    self.benchmark_configuring = True
    family = "vendor-rfc2889" if self.recipe.startswith("vendor_rfc2889_") else "vendor-rfc2544"
    folder = CONFIG.output_dir / family
    folder.mkdir(parents=True, exist_ok=True)
    self.benchmark_result_dir = Path(mkdtemp(dir=folder)).resolve()
    self._eval(tclgen.render_config(self.benchmark_result_setting, {
        "ResultsDirectory": str(self.benchmark_result_dir), "SaveResultsRelativeTo": "NONE",
        "SaveOutputFilesInCwd": False,
    }))
    return project


def benchmark_start(self: HltSession) -> dict[str, Any]:
    """Issue one sequencer start for the configured benchmark."""
    if not self.benchmark_setup or self.benchmark_started:
        raise _error("E_HLT_ARGS", "仅可启动已配置的厂商基准序列一次")
    self.active.add(self.recipe)
    self.benchmark_started = True
    return _perform(self, "SequencerStart")


def benchmark_state(self: HltSession, completion: bool = False) -> dict[str, Any]:
    """Poll sequence state and require observed activity before accepting IDLE."""
    if not self.benchmark_sequencer:
        raise _error("E_STOP_UNCONFIRMED", "未取得本次专用序列句柄")
    getters = [tclgen.render_get(self.benchmark_sequencer, name).strip()
               for name in ("State", "Status", "TestState")]
    snapshot = self._eval("list " + " ".join(f"[{getter}]" for getter in getters))
    values = split_tcl_list(snapshot)
    if len(values) != 3:
        raise _error("E_HLT_EVIDENCE", "序列状态回执不完整", raw=snapshot,
                     state_changed="unknown")
    state, status, test_state = values
    state = state.upper()
    test_state = test_state.upper()
    if self.benchmark_started and state == "RUNNING":
        self.benchmark_saw_running = True
    if completion and state == "PAUSE":
        raise _error("E_HLT_SEQUENCE_PAUSED", "厂商测试序列暂停，测试未完成",
                     raw=snapshot, state_changed="unknown")
    return {"state": state, "status": status, "test_state": test_state,
            "observed_running": self.benchmark_saw_running,
            "finished": self.benchmark_saw_running and state == "IDLE",
            "idle": state == "IDLE"}


def benchmark_stop_sequence(self: HltSession) -> dict[str, Any]:
    """Request stop without letting the command set TestState to PASSED."""
    state = benchmark_state(self)
    if (not state["idle"] and self.benchmark_configuring
            and "sequencer" not in self.benchmark_stop_attempted):
        self.benchmark_stop_attempted.add("sequencer")
        return {**state, **_perform(self, "SequencerStop", SequencerTestState="NO_CHANGE")}
    return state


def benchmark_stop_generators(self: HltSession) -> dict[str, Any]:
    """Stop the mapped generators only after the sequencer is observed idle."""
    state = benchmark_stopped(self)
    if not state["idle"] or not self.benchmark_configuring:
        return state
    running = [self.benchmark_generators[port] for port, value in state["generators"].items()
               if value != "STOPPED"]
    if running and "generators" not in self.benchmark_stop_attempted:
        self.benchmark_stop_attempted.add("generators")
        return {**state, **_perform(self, "GeneratorStop", GeneratorList=running)}
    return state


def benchmark_stopped(self: HltSession) -> dict[str, Any]:
    """Independently require sequence IDLE and all scoped generators STOPPED."""
    sequence = benchmark_state(self)
    generators = {port: self._get(handle, "State").upper()
                  for port, handle in self.benchmark_generators.items()}
    stopped = (sequence["idle"] and generators.keys() == self.ports.keys()
               and set(generators.values()) == {"STOPPED"})
    if stopped:
        self.active.discard(self.recipe)
    return {**sequence, "generators": generators, "stopped": stopped}


def _read_table(self: HltSession, result: dict[str, Any]) -> list[dict[str, Any]]:
    columns, rows = result["columns"], result["rows"]
    mapping = self.readback["columns"]
    indexes = _column_indexes(columns, mapping, RESULT_FIELDS)
    by_point: dict[tuple[int, int], dict[str, Any]] = {}
    trial_base = self.readback["trial_base"]
    settings = self.benchmark_setup
    expected = {(frame, trial) for frame in settings["FrameSizeList"]
                for trial in range(1, settings["NumOfTrials"] + 1)}
    for row in rows:
        if len(row) != len(columns):
            raise ValueError("结果表行列数量不匹配")
        f, t, pct, tx, rx = (row[index] for index in indexes)
        frame, trial = int(f), int(t) - trial_base + 1
        rate, sent, received = float(pct), int(tx), int(rx)
        point = (frame, trial)
        if point not in expected or point in by_point:
            raise ValueError("结果表包含不属于本次帧长/试次矩阵的行或重复行")
        if sent <= 0 or sent != received or not math.isfinite(rate) or not 0 < rate <= 100:
            raise ValueError("结果行未证实正吞吐率和预期接收口零丢帧")
        if not settings["RateLowerLimit"] - 0.001 <= rate <= settings["RateUpperLimit"] + 0.001:
            raise ValueError("结果吞吐超出本次搜索负载范围")
        sample = (frame, trial, rate, sent, received)
        by_point[point] = dict(zip(RESULT_FIELDS, sample, strict=True))
    if by_point.keys() != expected:
        raise ValueError("结果表未覆盖本次全部帧长和试次")
    return [by_point[key] for key in sorted(by_point)]


def benchmark_results(self: HltSession) -> dict[str, Any]:
    """Read the current run's summary and retain raw rows if interpretation fails."""
    result = benchmark_result_table(self, RESULT_VIEWS[self.recipe])
    if "measurement_gap" in result:
        return result
    if not benchmark_readback_valid(self.readback, self.recipe):
        return {**result, "measurement_gap": "缺少已校验的结果列、单位和接收端口计数合同"}
    try:
        if self.recipe == RECIPE:
            normalized = _read_table(self, result)
            values = {"min_throughput_pct": min(row["throughput_pct"] for row in normalized),
                      "max_loss_pct": 0.0}
        else:
            fields = matrix_fields(self.recipe)
            indexes = _column_indexes(result["columns"], self.readback["columns"], fields)
            rows = []
            for row in result["rows"]:
                if len(row) != len(result["columns"]):
                    raise ValueError("结果表行列数量不匹配")
                rows.append({key: row[index] for key, index in zip(fields, indexes, strict=True)})
            normalized, gaps = read_matrix(self.recipe, self.benchmark_setup, self.readback, rows)
            if gaps:
                return {**result, "samples": normalized, "measurement_gap": "；".join(gaps)}
            values = {"max_loss_pct": max(row["loss_pct"] for row in normalized)}
            if (self.recipe == FRAME_LOSS and result["sequence"]["test_state"] == "FAILED"
                    and values["max_loss_pct"] == 0):
                return {**result, "samples": normalized,
                        "measurement_gap": "序列 FAILED 且没有证实丢帧，无法解释执行状态"}
            if self.recipe == LATENCY:
                values.update({field: max(row[field] for row in normalized)
                               for field in ("latency_avg_us", "latency_max_us")})
    except ValueError as exc:
        return {**result, "measurement_gap": str(exc)}
    return {**result, "samples": normalized, **values}


def benchmark_result_table(self: HltSession, result_view: str, *,
                           allowed_states: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Query a fixed view of the newly completed run within its own result folder."""
    terminal = benchmark_stopped(self)
    if not terminal["finished"] or not terminal["stopped"]:
        raise _error("E_HLT_EVIDENCE", "厂商基准缺少本次运行至停止的证据")
    filename = self._get(self.benchmark_result_setting, "CurrentResultFileName")
    if not filename or filename == self.benchmark_before_file:
        return {"sequence": terminal, "measurement_gap": "本次序列没有新的结果文件"}
    source = Path(filename)
    if (self.benchmark_result_dir is None or not source.is_absolute()
            or not source.resolve().is_relative_to(self.benchmark_result_dir)):
        return {"sequence": terminal, "result_file": filename,
                "measurement_gap": "仪表结果文件不属于本次项目的专用目录"}
    reply = _perform(self, "QueryResult", DatabaseConnectionString=filename, ResultPath=result_view)
    raw_columns, raw_output = (reply["attrs"].get(name, "") for name in ("Columns", "Output"))
    result = {"result_file": filename, "result_view": result_view, "sequence": terminal,
              "raw_columns": raw_columns, "raw_output": raw_output,
              "columns": split_tcl_list(raw_columns),
              "rows": [split_tcl_list(row) for row in split_tcl_list(raw_output)]}
    allowed = allowed_states or (self.readback.get("complete_test_states", ["PASSED"])
                                 if self.recipe == FRAME_LOSS else ["PASSED"])
    if terminal["test_state"] not in allowed:
        return {**result, "measurement_gap": "厂商序列未报告完整成功状态"}
    return result


def _column_indexes(columns: list[str], mapping: dict, fields: tuple[str, ...]) -> list[int]:
    if len(set(columns)) != len(columns) or any(name not in columns for name in mapping.values()):
        raise ValueError("结果表缺少现场确认的列名，或列名重复")
    return [columns.index(mapping[name]) for name in fields]
