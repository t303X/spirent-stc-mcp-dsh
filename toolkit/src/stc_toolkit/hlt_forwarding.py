"""Fixed TestCenter RFC2889 fully meshed engineering forwarding measurement."""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Iterator
from itertools import product
from typing import TYPE_CHECKING, Any

from . import gate, tclgen
from .hlt_benchmark import (
    _column_indexes,
    _one,
    _perform,
    benchmark_result_table,
    prepare_benchmark,
)
from .hlt_caching import benchmark_device
from .hlt_errors import _error
from .hlt_load_matrix import valid_loads
from .hlt_traffic import line_speed_bps
from .tclparse import split_tcl_list

if TYPE_CHECKING:
    from .hltapi import HltSession

RECIPE = "vendor_rfc2889_forwarding"
SETUP_COMMAND = "Rfc2889SetupMaxForwardingRateTest"
RESULT_VIEW = "RFC2889MaxForwardingRateTestResultDetailedSummaryView"
_CONFIG_TYPE = "Rfc2889MaxForwardingRateConfig"
_METHOD_OPTIONS = {"TrafficPattern": "MESH", "EnableBidirectionalTraffic": True,
                   "LoadUnits": "PERCENT_LINE_RATE", "DurationMode": "SECONDS",
                   "LearningFreqMode": "LEARN_EVERY_ITERATION",
                   "TrafficVerificationFreqMode": "NONE"}
_MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")
_FIELDS = ("frame_size_bytes", "tx_frames", "rx_frames", "offered_fps", "forwarding_fps")
_TIME_SCALES = {"seconds": 1.0, "milliseconds": 0.001, "microseconds": 0.000001}
_DATASETS = {
    "tx": ("StreamBlock", "TxStreamBlockResults", ["FrameCount"]),
    "rx": ("StreamBlock", "RxStreamBlockResults", ["SigFrameCount", "DuplicateFrameCount"]),
    "window": ("Generator", "GeneratorPortResults", ["TxDuration"]),
}


def forwarding_readback_valid(contract: Any) -> bool:
    """Check the site-proven aggregate column contract and physical link readback."""
    fields = set(_FIELDS)
    if isinstance(contract, dict):
        if contract.get("single_trial") is not True:
            fields.add("trial")
        if contract.get("single_load") is not True:
            fields.add("intended_load_pct")
    return (isinstance(contract, dict) and type(contract.get("revision")) is int
            and contract["revision"] == 1
            and type(contract.get("trial_base")) is int and contract["trial_base"] in (0, 1)
            and all(type(contract.get(key)) is bool for key in ("single_trial", "single_load"))
            and contract.get("tx_duration_unit") in tuple(_TIME_SCALES)
            and all(isinstance(contract.get(key), str) and contract[key].strip()
                    for key in ("link_up", "full_duplex"))
            and isinstance(columns := contract.get("columns"), dict)
            and columns.keys() == fields
            and all(isinstance(value, str) and value.strip() for value in columns.values())
            and len(set(columns.values())) == len(fields))


def forwarding_profile_valid(profile: dict, locations: list[str]) -> bool:
    """Require successful counter and wrong-egress comparison for this port set."""
    proof = profile.get("aggregate_calibration")
    return (len(profile.get("ports", [])) == len(locations)
            and set(profile["ports"]) == set(locations)
            and isinstance(proof, dict) and proof.get("matched_counts_and_window") is True
            and type(proof.get("wrong_egress_frames")) is int and proof["wrong_egress_frames"] > 0)


def _link_readback(self: HltSession, ports: list[str]) -> dict[str, dict[str, str]]:
    states = {}
    for port in ports:
        phy = _one(self, self._port(port), "ActivePhy-targets")
        states[port] = {field: self._get(phy, field)
                        for field in ("LineSpeedStatus", "DuplexStatus", "LinkStatus")}
    if (len({item["LineSpeedStatus"] for item in states.values()}) != 1
            or any(not item["LineSpeedStatus"] for item in states.values())
            or any(item["LinkStatus"] != self.readback.get("link_up")
                   or item["DuplexStatus"] != self.readback.get("full_duplex")
                   for item in states.values())):
        raise _error("E_HLT_EVIDENCE", "全互联要求所有端口回读同速、链路就绪且实际全双工",
                     raw=str(states), state_changed="unknown")
    return states


def _observe_paths(self: HltSession, devices: dict[str, dict]) -> dict[str, dict[str, list[str]]]:
    """Validate all directed paths independently of how the wizard groups its flows."""
    bindings = {}
    for port, device in devices.items():
        for handle in (device["device"], device["eth"], *split_tcl_list(
                self._get(device["device"], "children-Ipv4If"))):
            bindings[handle] = port
    port_handles = {value: key for key, value in self.ports.items()}
    verified = {}
    for tx, handle in self.ports.items():
        verified[tx] = {}
        for stream in split_tcl_list(self._get(handle, "children-StreamBlock")):
            source = bindings.get(_one(self, stream, "SrcBinding-targets"))
            endpoints = split_tcl_list(self._get(stream, "DstBinding-targets"))
            destinations = {bindings.get(endpoint) for endpoint in endpoints}
            expected = {port_handles.get(port) for port in
                        split_tcl_list(self._get(stream, "ExpectedRx-targets"))}
            if (source != tx or not destinations or None in destinations or tx in destinations
                    or expected != destinations or len(endpoints) != len(destinations)
                    or self._get(stream, "InsertSig").upper() not in {"1", "TRUE"}
                    or self._get(stream, "Active").upper() not in {"1", "TRUE"}
                    or self._get(stream, "FlowCount") != str(len(destinations))):
                raise _error("E_HLT_EVIDENCE", f"本次生成流 {stream} 的签名方向/流数不受支持",
                             state_changed="unknown")
            if len(destinations) > 1:
                info = _perform(self, "StreamBlockGetInfo", StreamBlock=stream,
                                IncludePathDescriptor=True)
                paths = split_tcl_list(info["attrs"].get("TrafficPathInfoList", ""))
                actual = [(bindings.get(self._get(path, "SrcEndpoint")),
                           bindings.get(self._get(path, "DstEndpoint")),
                           self._get(path, "FlowCount")) for path in paths]
                if len(actual) != len(destinations) or set(actual) != {
                        (tx, dst, "1") for dst in destinations}:
                    raise _error("E_HLT_EVIDENCE", f"分组流 {stream} 缺少明确的逐路径方向读回",
                                 raw=str(actual), state_changed="unknown")
            for destination in destinations:
                if destination in verified[tx]:
                    raise _error("E_HLT_EVIDENCE", f"生成了重复路径 {tx} → {destination}",
                                 state_changed="unknown")
                verified[tx][destination] = [stream]
        if set(verified[tx]) != set(self.ports) - {tx}:
            raise _error("E_HLT_EVIDENCE", f"生成流未覆盖 {tx} 到其它端口的完整方向集合",
                         raw=str(verified[tx]), state_changed="unknown")
    return verified


def _settings_match(observed: dict[str, str], expected: dict[str, Any]) -> bool:
    try:
        for key, value in expected.items():
            field = observed.get(key, "")
            if isinstance(value, list):
                if [float(item) for item in split_tcl_list(field)] != value:
                    return False
            elif isinstance(value, bool):
                if field.upper() not in ({"1", "TRUE"} if value else {"0", "FALSE"}):
                    return False
            elif isinstance(value, int):
                if float(field) != value:
                    return False
            elif field.upper() != value:
                return False
    except ValueError:
        return False
    return True


def _burst_matches(observed: dict[str, str]) -> bool:
    common = {"CUSTOM": {"CustomBurstSizeList": [1]},
              "STEP": {"BurstSizeStart": 1, "BurstSizeEnd": 1}}
    fields = common.get(observed.get("BurstSizeIterationMode", "").upper())
    return fields is not None and _settings_match(observed, fields)


def _observe_sequence(self: HltSession, project: str, settings: dict) -> dict:
    """Verify the generated sequence snapshot separately from Project settings."""
    config = _one(self, project, f"children-{_CONFIG_TYPE}")
    expected = {"CustomFrameSizeList": settings["FrameSizeList"],
                "FrameSizeIterationMode": "CUSTOM",
                "CustomLoadList": settings["LoadList"], "LoadType": "CUSTOM",
                "NumOfTrials": settings["NumOfTrials"], "DurationSeconds": settings["Duration"],
                "DurationMode": "SECONDS", "EnableLearning": True, "LearningMode": "L2_LEARNING",
                "LearningFreqMode": _METHOD_OPTIONS["LearningFreqMode"],
                "EnableTrafficVerification": False,
                "LoadUnits": _METHOD_OPTIONS["LoadUnits"], "ResultsOption": "CLASSIC"}
    config_fields = (*expected, "CustomBurstSizeList", "BurstSizeIterationMode",
                     "BurstSizeStart", "BurstSizeEnd")
    project_config = {key: self._get(config, key) for key in config_fields}
    export = self.benchmark_result_dir / "forwarding-sequence.xml"
    _perform(self, "SaveAsXml", Config="system1", FileName=str(export), SaveDefault=True)
    try:
        exported = ET.parse(export).getroot()
    except (ET.ParseError, OSError) as exc:
        raise _error("E_HLT_EVIDENCE", "无法读回本次生成序列配置快照",
                     raw=str(exc), state_changed="unknown") from exc
    sequences = list(exported.iter("Sequencer"))
    sequencer = sequences[0] if len(sequences) == 1 else None
    properties = {"Relation", "SequenceableCommandProperties",
                  "BenchmarkSequenceableCommandProperties"}
    roots = ([item for item in sequencer if item.tag not in properties]
             if sequencer is not None else [])
    method = list(roots[0].iter("Rfc2889MaxForwardingRateCommand")) if len(roots) == 1 else []
    copies = list(method[0].iter(_CONFIG_TYPE)) if len(method) == 1 else []
    if (not _settings_match(project_config, expected) or len(copies) != 1
            or not _settings_match(copies[0].attrib, expected)
            or not _burst_matches(project_config) or not _burst_matches(copies[0].attrib)):
        raise _error("E_HLT_EVIDENCE", "生成序列未确认唯一方法根和相匹配的执行参数",
                     raw=str({"config": project_config, "sequence_file": str(export)}),
                     state_changed="unknown")
    return {"project_config": project_config, "sequence_file": str(export),
            "sequence_config": {key: copies[0].get(key) for key in config_fields}}


def forwarding_config(self: HltSession, ports: list[str], mac_addresses: dict[str, str],
                      settings: dict[str, Any], *, calibration_probe: bool = False
                      ) -> dict[str, Any]:
    """Prepare one fully meshed TestCenter forwarding sequence."""
    if (self.recipe != RECIPE or self.active or self.benchmark_setup or len(ports) < 3
            or len(set(ports)) != len(ports) or set(ports) != self.ports.keys()
            or set(mac_addresses) != self.ports.keys()
            or settings.keys() != {"FrameSizeList", "LoadList", "BurstSizeList", "NumOfTrials",
                                   "Duration"}):
        raise _error("E_HLT_ARGS", "全互联转发需要至少三个明确端口及各端口 MAC")
    frames = settings["FrameSizeList"]
    if (not isinstance(frames, list) or not frames
            or any(type(frame) is not int or not 64 <= frame <= 9216 for frame in frames)
            or len(set(frames)) != len(frames) or not valid_loads(settings["LoadList"])
            or settings["BurstSizeList"] != [1]
            or type(settings["NumOfTrials"]) is not int or not 1 <= settings["NumOfTrials"] <= 60
            or type(settings["Duration"]) is not int or not 1 <= settings["Duration"] <= 300
            or any(not isinstance(mac, str) or not _MAC.fullmatch(mac) or int(mac[:2], 16) & 1
                   for mac in mac_addresses.values())
            or len(set(mac_addresses.values())) != len(ports)):
        raise _error("E_HLT_ARGS", "全互联的帧、负载、试次或唯一单播 MAC 不合法")
    if self.verify and (calibration_probe or not any(
            forwarding_profile_valid(item, ports) for item in self.profiles)):
        gate.require_verified(set(), f"hlt_{RECIPE}")
    if (self.readback["single_trial"] and settings["NumOfTrials"] != 1
            or self.readback["single_load"] and len(settings["LoadList"]) != 1):
        raise _error("E_HLT_ARGS", "现场汇总缺少试次/配置负载字段，尚未验证指定矩阵")
    if calibration_probe and (len(frames) != 1 or settings["NumOfTrials"] != 1
                            or len(settings["LoadList"]) != 1):
        raise _error("E_HLT_ARGS", "转发率现场对账必须为单帧长、单负载、单试次")
    project = prepare_benchmark(self, ports)
    if (self._get(self.benchmark_sequencer, "children")
            or self._get(project, f"children-{_CONFIG_TYPE}")):
        raise _error("E_HLT_EVIDENCE", "项目已有序列或转发配置，无法证明本次基准作用域",
                     state_changed="unknown")
    devices = {port: benchmark_device(self, project, self._port(port), mac_addresses[port])
               for port in ports}
    endpoints = [device["device"] for device in devices.values()]
    setup = _perform(self, SETUP_COMMAND, **settings, **_METHOD_OPTIONS,
                     SrcDeviceList=endpoints, DstDeviceList=endpoints)
    self._eval(tclgen.render_apply())
    link_states = _link_readback(self, ports)
    try:
        self.forwarding_line_bps = line_speed_bps(link_states[ports[0]]["LineSpeedStatus"])
    except ValueError as exc:
        raise _error("E_HLT_EVIDENCE", str(exc), state_changed="unknown") from exc
    config_readback = _observe_sequence(self, project, settings)
    paths = _observe_paths(self, devices)
    unique_streams = set(handles[0] for destinations in paths.values()
                         for handles in destinations.values())
    if len(unique_streams) != len(ports) * (len(ports) - 1):
        raise _error("E_HLT_EVIDENCE", "本次向导生成多目的分组流。现有计数不能独立证明"
                     "分组内部每条路径的正确出口。"
                     f"生成序列见 {config_readback['sequence_file']}", raw=str(paths),
                     state_changed="unknown")
    if calibration_probe:
        source, destination, probe_port = ports[:3]
        probe_stream = paths[source][destination][0]
        old_binding = self._get(probe_stream, "DstBinding-targets")
        self._eval(tclgen.render_config(probe_stream, {
            "ExpectedRx-targets": [self._port(probe_port)],
        }))
        self._eval(tclgen.render_apply())
        if (_one(self, probe_stream, "ExpectedRx-targets") != self._port(probe_port)
                or self._get(probe_stream, "DstBinding-targets") != old_binding):
            raise _error("E_HLT_EVIDENCE", "错口校准未保持原目的设备或未读回新预期口",
                         state_changed="unknown")
        datasets = {role: self._eval(tclgen.render_subscribe(
            project, source, result_type, attrs, 1)).strip()
                    for role, (source, result_type, attrs) in _DATASETS.items()}
        if not all(datasets.values()):
            raise _error("E_HLT_EVIDENCE", "未能订阅本次校准的独立端口与逐流计数")
        _perform(self, "ResultsClearAll", PortList=list(self.ports.values()))
        self.forwarding_calibration = {"datasets": datasets, "paths": paths,
                                      "probe": (probe_stream, destination, probe_port, old_binding)}
    self.benchmark_before_file = self._get(self.benchmark_result_setting, "CurrentResultFileName")
    self.benchmark_setup = settings
    return {"settings": {**settings, **_METHOD_OPTIONS}, "links": link_states, "devices": devices,
            "paths": paths, "config_readback": config_readback, "setup": setup}


def _count(value: str) -> int:
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError(f"非整数帧计数 {value!r}")
    return int(value)


def _same_rate(reported: float, derived: float) -> bool:
    return math.isclose(reported, derived, rel_tol=0.005, abs_tol=0.5)


def normalize_forwarding_table(result: dict, settings: dict, contract: dict, *, ports: int,
                               line_bps: float) -> list[dict]:
    """Read the complete frame/load/trial matrix of aggregate signed forwarding."""
    mapping = contract["columns"]
    fields = tuple(mapping)
    indexes = _column_indexes(result["columns"], mapping, fields)
    expected = set(product(settings["FrameSizeList"], settings["LoadList"],
                           range(1, settings["NumOfTrials"] + 1)))
    rows = {}
    for raw in result["rows"]:
        if len(raw) != len(result["columns"]):
            raise ValueError("详细结果存在截断行")
        row = dict(zip(fields, (raw[i] for i in indexes), strict=True))
        size = _count(row["frame_size_bytes"])
        load = settings["LoadList"][0]
        if "intended_load_pct" in row:
            actual = float(row["intended_load_pct"])
            matched = [point for point in settings["LoadList"] if abs(actual - point) <= 0.001]
            if len(matched) != 1:
                raise ValueError("配置负载证据与执行矩阵不一致")
            load = matched[0]
        trial = (_count(row["trial"]) - contract["trial_base"] + 1) if "trial" in row else 1
        key = size, load, trial
        if key not in expected or key in rows:
            raise ValueError(f"结果点外来或重复 {key}")
        tx, rx = _count(row["tx_frames"]), _count(row["rx_frames"])
        offered, forwarded = float(row["offered_fps"]), float(row["forwarding_fps"])
        if (not tx or rx > tx or not math.isfinite(offered) or offered <= 0
                or not math.isfinite(forwarded) or forwarded < 0 or (rx == 0 and forwarded != 0)):
            raise ValueError(f"结果点计数或实际帧率无效 {key}")
        window = tx / offered
        if (not math.isclose(window, settings["Duration"], rel_tol=0.005)
                or not _same_rate(forwarded, rx / window)):
            raise ValueError(f"结果点帧率、计数与试次发流时长不一致 {key}")
        capacity = ports * line_bps / ((size + 20) * 8)
        measured_pct = offered / capacity * 100
        if offered > capacity * load / 100 and not _same_rate(offered, capacity * load / 100):
            raise ValueError(f"实际聚合提供负载超过本档配置的线速份额 {key}")
        rows[key] = {"frame_size_bytes": size, "trial": trial, "intended_load_per_port_pct": load,
                     "tx_frames": tx, "correct_rx_frames": rx, "aggregate_offered_fps": offered,
                     "aggregate_forwarding_fps": rx / window,
                     "vendor_forwarding_fps": forwarded, "aggregate_offered_capacity_pct":
                     measured_pct, "effective_tx_sec": window, "loss_pct": 100 * (tx - rx) / tx}
    if set(rows) != expected:
        raise ValueError(f"试次矩阵不完整，缺少 {len(expected - rows.keys())} 个试验点")
    return list(rows.values())


def _independent_counts(self: HltSession) -> dict:
    """Collect live one-trial counts and actual TxDuration independent of the database."""
    calibration = self.forwarding_calibration
    paths = {handles[0]: (src, dst) for src, destinations in calibration["paths"].items()
             for dst, handles in destinations.items()}
    ports = {handle: location for location, handle in self.ports.items()}
    generators = {handle: location for location, handle in self.benchmark_generators.items()}
    datasets = calibration["datasets"]

    def results(dataset: str) -> Iterator[str]:
        # Consume this page's objects before activating the next page. Handles can be reused.
        _perform(self, "RefreshResultView", ResultDataSet=dataset, ExecuteSynchronous=True)
        pages = _count(self._get(dataset, "TotalPageCount"))
        for page in range(1, pages + 1):
            if self._get(dataset, "PageNumber") != str(page):
                self._eval(tclgen.render_config(dataset, {"PageNumber": page}))
                self._eval(tclgen.render_apply())
                _perform(self, "RefreshResultView", ResultDataSet=dataset,
                         ExecuteSynchronous=True)
                if self._get(dataset, "PageNumber") != str(page):
                    raise ValueError("独立计数结果无法确认切换到指定页")
            yield from split_tcl_list(self._get(dataset, "ResultHandleList"))

    tx, rx, windows = {}, {}, {}
    for result in results(datasets["tx"]):
        stream = _one(self, result, "parent")
        if stream not in paths:
            continue
        if stream in tx:
            raise ValueError("独立发送计数的流归属未知或重复")
        tx[stream] = _count(self._get(result, "FrameCount"))
    for result in results(datasets["rx"]):
        stream = _one(self, result, "parent")
        if stream not in paths:
            continue
        for child in split_tcl_list(self._get(result, "SummaryResultChild-targets")):
            analyzer = _one(self, child, "parent")
            destination = ports.get(_one(self, analyzer, "parent"))
            if destination is None or (stream, destination) in rx:
                raise ValueError("独立接收计数的实际分析器端口归属未知或重复")
            signatures, duplicate = (_count(self._get(child, name)) for name in
                                     ("SigFrameCount", "DuplicateFrameCount"))
            if duplicate > signatures:
                raise ValueError("独立接收计数的重复签名帧数无效")
            rx[stream, destination] = signatures - duplicate
    for result in split_tcl_list(self._get(datasets["window"], "ResultHandleList")):
        port = generators.get(_one(self, result, "ResultChild-sources"))
        if port is None or port in windows:
            raise ValueError("独立发流时长的端口归属未知或重复")
        windows[port] = float(self._get(result, "TxDuration")) * (
            _TIME_SCALES[self.readback["tx_duration_unit"]])
    if tx.keys() != paths.keys() or not all(tx.values()) or windows.keys() != self.ports.keys():
        raise ValueError("独立校准未观测到全部路径发送及各源端口窗口")
    probe_stream, destination, expected, original_dst_binding = calibration["probe"]
    if (_one(self, probe_stream, "ExpectedRx-targets") != self._port(expected)
            or self._get(probe_stream, "DstBinding-targets") != original_dst_binding):
        raise ValueError("错口校准的绑定在实际序列运行后改变")
    paths[probe_stream] = paths[probe_stream][0], expected
    if not rx.get((probe_stream, destination)) or rx.get((probe_stream, expected), 0):
        raise ValueError("未实际观测到固定校准流抵达原目的口并偏离临时预期口")
    for stream, (_, dst) in paths.items():
        if stream == probe_stream:
            continue
        if (stream, dst) not in rx or rx[stream, dst] > tx[stream]:
            raise ValueError("独立校准缺少实际预期出口计数")
    return {"paths": paths, "tx": tx, "probe": calibration["probe"], "rx": [
        {"stream": stream, "port": port, "unique_signatures": frames}
        for (stream, port), frames in rx.items()], "tx_windows_sec": windows}


def _match_calibration(row: dict, independent: dict, duration: int) -> dict:
    paths, tx = independent["paths"], independent["tx"]
    right = sum(item["unique_signatures"] for item in independent["rx"]
                if paths[item["stream"]][1] == item["port"])
    wrong = sum(item["unique_signatures"] for item in independent["rx"]
                if paths[item["stream"]][1] != item["port"])
    tx_by_port: dict[str, int] = defaultdict(int)
    for stream, frames in tx.items():
        tx_by_port[paths[stream][0]] += frames
    windows = independent["tx_windows_sec"]
    if any(not math.isfinite(window) or not math.isclose(window, duration, rel_tol=0.005)
           for window in windows.values()):
        raise ValueError("独立源端口发流窗口与本次计划不一致")
    independent_fps = sum(frames / windows[port] for port, frames in tx_by_port.items())
    if (row["tx_frames"] != sum(tx.values()) or row["correct_rx_frames"] != right
            or not _same_rate(row["aggregate_offered_fps"], independent_fps)
            or not _same_rate(row["vendor_forwarding_fps"], right / duration)):
        raise ValueError("独立签名计数或实测窗口与厂商汇总不一致")
    if not right or not wrong:
        raise ValueError("校准须同时观测正确出口和错口签名帧，以区分厂商汇总的接收口径")
    return {"matched_counts_and_window": True, "wrong_egress_frames": wrong,
            "correct_egress_frames": right, "offered_fps": independent_fps}


def forwarding_results(self: HltSession) -> dict:
    """Collect current aggregate results, preserving raw data when a proof is missing."""
    states = ("PASSED", "FAILED") if self.forwarding_calibration else None
    result = benchmark_result_table(self, RESULT_VIEW, allowed_states=states)
    if "measurement_gap" in result:
        return result
    settings = self.benchmark_setup
    try:
        rows = normalize_forwarding_table(result, settings, self.readback, ports=len(self.ports),
                                          line_bps=self.forwarding_line_bps)
        if self.forwarding_calibration:
            result["independent"] = _independent_counts(self)
            result["aggregate_calibration"] = _match_calibration(
                rows[0], result["independent"], settings["Duration"])
    except ValueError as exc:
        return {**result, "measurement_gap": str(exc)}
    peaks: dict[tuple[int, int], float] = defaultdict(float)
    for row in rows:
        key = row["frame_size_bytes"], row["trial"]
        peaks[key] = max(peaks[key], row["aggregate_forwarding_fps"])
    return {**result, "points": rows, "min_aggregate_sample_peak_fps": min(peaks.values()),
            "sample_peaks": [{"frame_size_bytes": size, "trial": trial, "aggregate_fps": peak}
                             for (size, trial), peak in peaks.items()],
            "max_loss_pct": max(row["loss_pct"] for row in rows)}
