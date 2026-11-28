"""TestCenter RFC2544 frame-loss and latency sequence configuration and results."""
from __future__ import annotations

import math
from collections.abc import Callable
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from . import tclgen
from .hlt_errors import _error
from .tclparse import split_tcl_list

if TYPE_CHECKING:
    from .hltapi import HltSession

FRAME_LOSS = "vendor_rfc2544_frame_loss"
LATENCY = "vendor_rfc2544_latency"
SETUPS = {
    FRAME_LOSS: "Rfc2544SetupFrameLossTest",
    LATENCY: "Rfc2544SetupLatencyTest",
}
CONFIG_TYPES = {
    FRAME_LOSS: "Rfc2544FrameLoss",
    LATENCY: "Rfc2544Latency",
}
LATENCY_TYPES = {"FIFO", "FILO", "LIFO", "LILO"}
LATENCY_SCALE_US = {"ns": 0.001, "us": 1.0, "ms": 1000.0}
MATRIX_FIELDS = ("frame_size_bytes", "trial", "configured_load_pct", "offered_load_pct",
                 "tx_frames", "rx_frames")
LATENCY_FIELDS = ("latency_min", "latency_avg", "latency_max")
_ROUNDING_PCT = 0.001


def matrix_fields(recipe: str) -> tuple[str, ...]:
    """Only the latency view requires timestamp statistics."""
    return MATRIX_FIELDS + (LATENCY_FIELDS if recipe == LATENCY else ())


def valid_loads(loads: Any) -> bool:
    """Require ordered distinct percentages with resolvable result rows."""
    return (isinstance(loads, list) and bool(loads)
            and all(type(load) in (float, int) and 0.001 <= load <= 100 for load in loads)
            and all(right - left > 2 * _ROUNDING_PCT for left, right in pairwise(sorted(loads))))


def _verify_attrs(read: Callable[[str, str], str], handle: str, expected: dict) -> dict:
    """Compare actual wizard configuration against the requested Tcl values."""
    observed = {key: read(handle, key) for key in expected}
    for key, want in expected.items():
        value = observed[key]
        try:
            if isinstance(want, list):
                same = [float(item) for item in split_tcl_list(value)] == want
            elif isinstance(want, bool):
                same = value.upper() in ({"1", "TRUE"} if want else {"0", "FALSE"})
            elif isinstance(want, (int, float)):
                same = float(value) == want
            else:
                same = value.upper() == want
        except ValueError:
            same = False
        if not same:
            raise _error("E_HLT_EVIDENCE", f"生成序列 {handle}.{key} 与用例不一致",
                         raw=str({"expected": want, "observed": value}), state_changed="unknown")
    return observed


def configure_matrix(self: HltSession, project: str, stream: str, settings: dict,
                     perform: Callable[..., dict], one: Callable[..., str],
                     original_children: set[str]) -> dict:
    """Expand the updated method config and verify the generated private sequence."""
    method = CONFIG_TYPES[self.recipe]
    config = one(self, project, f"children-{method}Config")
    old_root = one(self, config, "BenchmarkingTestCaseRootCommand-targets")
    roots = f"children-{method}SequencerGroupCommand"
    if old_root in original_children or one(self, self.benchmark_sequencer, roots) != old_root:
        raise _error("E_HLT_EVIDENCE", "无法确认配置与本次序列根命令的关系",
                     state_changed="unknown")
    requested = {
        "LoadType": "CUSTOM", "CustomLoadList": settings["LoadList"],
        "FrameSizeIterationMode": "CUSTOM", "CustomFrameSizeList": settings["FrameSizeList"],
        "NumOfTrials": settings["NumOfTrials"], "DurationSeconds": settings["Duration"],
        "DurationMode": "SECONDS", "LoadUnits": "PERCENT_LINE_RATE",
        "UseThroughputRates": False, "UseExistingStreamBlocks": True,
        "EnableFrameSizeOnTest": True, "EnableDetailedResultsCollection": True,
        "ResultsOption": "CLASSIC",
    }
    if self.recipe == FRAME_LOSS:
        requested["EnableLoadLoopShortCircuit"] = False
    else:
        requested["LatencyType"] = settings["LatencyType"]
    self._eval(tclgen.render_config(config, requested))
    _verify_attrs(self._get, config, requested)

    # Expand first so the active configuration remains associated with its wizard root.
    # Remove at most the old root returned by the scoped wizard, never an arbitrary command.
    expansion = perform(self, "ExpandBenchmarkConfig", Config=config)
    new_root = one(self, config, "BenchmarkingTestCaseRootCommand-targets")
    current_roots = set(split_tcl_list(self._get(self.benchmark_sequencer, roots)))
    if new_root not in current_roots or current_roots - {new_root, old_root}:
        raise _error("E_HLT_EVIDENCE", "重展开未生成可确认的本次序列根命令",
                     state_changed="unknown")
    if old_root != new_root and old_root in current_roots:
        perform(self, "SequencerRemove", CommandList=[old_root], DoDestroy=True)
    self._eval(tclgen.render_apply())
    all_children = set(split_tcl_list(self._get(self.benchmark_sequencer, "children")))
    metadata = set(split_tcl_list(self._get(
        self.benchmark_sequencer, "children-BenchmarkSequenceableCommandProperties")))
    if (all_children - original_children - metadata != {new_root}
            or one(self, self.benchmark_sequencer, roots) != new_root
            or one(self, config, "BenchmarkingTestCaseRootCommand-targets") != new_root):
        raise _error("E_HLT_EVIDENCE", "重展开后未确认序列只有本次方法根命令",
                     state_changed="unknown")

    command = one(self, new_root, f"children-{method}Command")
    sequence_config = one(self, command, f"children-{method}Config")
    if sequence_config == config:
        raise _error("E_HLT_EVIDENCE", "未观察到独立的执行序列配置", state_changed="unknown")
    observed = _verify_attrs(self._get, sequence_config, requested)
    for scoped_config in (config, sequence_config):
        profiles = split_tcl_list(self._get(scoped_config, f"children-{method}Profile"))
        binding_field = "StreamBlockBinding-targets"
        if not profiles:
            profiles = split_tcl_list(self._get(
                scoped_config, "children-Rfc2544StreamBlockProfile"))
            # Older vendor export puts the stream list on this concrete class.
            binding_field = "StreamBlockList"
        bindings = [handle for profile in profiles
                    for handle in split_tcl_list(self._get(profile, binding_field))]
        if bindings != [stream]:
            raise _error("E_HLT_EVIDENCE", "生成配置未绑定本次唯一测试流", raw=str(bindings),
                         state_changed="unknown")
    trial_loop = one(self, new_root, "children-SequencerLoopCommand")
    trial = one(self, trial_loop, "children-BenchmarkIterateTrialCommand")
    frame = one(self, trial_loop, "children-BenchmarkIterateFrameSizeCommand")
    trial_readback = _verify_attrs(self._get, trial, {"NumTrials": settings["NumOfTrials"]})
    _verify_attrs(self._get, trial_loop, {"IterationCount": settings["NumOfTrials"]})
    frame_readback = _verify_attrs(self._get, frame, {
        "FrameSizeType": "CUSTOM", "CustomFrameSizeList": settings["FrameSizeList"],
    })
    load_loop = trial_loop
    # The exported sequence nests frame-size, weight and load loops.
    for _ in range(3):
        load_loop = one(self, load_loop, "children-SequencerLoopCommand")
    load = one(self, load_loop, "children-BenchmarkIterateWeightedLoadSizeCommand")
    traffic_group = one(self, load, "TrafficGroupList")
    if split_tcl_list(self._get(traffic_group, "AffiliationTrafficGroup-targets")) != [stream]:
        raise _error("E_HLT_EVIDENCE", "负载循环未关联本次唯一测试流", state_changed="unknown")
    duration = one(self, load_loop, "children-SetDurationCommand")
    load_readback = _verify_attrs(self._get, load, {
        "LoadType": "CUSTOM", "CustomLoadList": settings["LoadList"],
        "LoadUnits": "PERCENT_LINE_RATE",
    })
    duration_readback = _verify_attrs(self._get, duration, {
        "DurationMode": "SECONDS", "DurationSeconds": settings["Duration"],
    })
    return {"config": config, "sequence_root": new_root, "sequence_config": sequence_config,
            "observed": observed, "stream_binding": bindings, "expansion": expansion,
            "trial_loop": trial_readback, "frame_loop": frame_readback,
            "load_loop": load_readback, "traffic_group": traffic_group,
            "duration": duration_readback}


def read_matrix(recipe: str, settings: dict, contract: dict,
                rows: list[dict[str, str]]) -> tuple[list[dict], list[str]]:
    """Bind each row to its requested load, size and trial and use actual counters."""
    loads = settings["LoadList"]
    expected = {(frame, trial, load) for frame in settings["FrameSizeList"]
                for trial in range(1, settings["NumOfTrials"] + 1) for load in loads}
    by_point = {}
    gaps = []
    for row in rows:
        frame, trial = int(row["frame_size_bytes"]), int(row["trial"]) - contract["trial_base"] + 1
        configured, offered = float(row["configured_load_pct"]), float(row["offered_load_pct"])
        tx, rx = int(row["tx_frames"]), int(row["rx_frames"])
        matches = [load for load in loads if abs(configured - load) <= _ROUNDING_PCT]
        point = (frame, trial, matches[0]) if len(matches) == 1 else None
        if point not in expected or point in by_point:
            raise ValueError("结果表包含外来或重复的帧长/试次/负载行")
        if not 0 < offered <= 100 or abs(offered - matches[0]) > contract["offered_tolerance_pp"]:
            raise ValueError("实际发流负载与本次请求负载不一致")
        if tx <= 0 or not 0 <= rx <= tx:
            raise ValueError("逐点发送及预期接收口帧计数无效")
        sample = {"frame_size_bytes": frame, "trial": trial, "configured_load_pct": matches[0],
                  "offered_load_pct": offered, "tx_frames": tx, "rx_frames": rx,
                  "loss_pct": 100 * (tx - rx) / tx}
        if recipe == LATENCY:
            latencies = ([float(row[key]) * LATENCY_SCALE_US[contract["latency_unit"]]
                          for key in LATENCY_FIELDS] if rx else [])
            if not latencies:
                gaps.append(f"{frame} B 第 {trial} 次 {matches[0]}% 未收到帧，无法测量时延")
            elif (not all(math.isfinite(value) for value in latencies)
                  or not 0 <= latencies[0] <= latencies[1] <= latencies[2]):
                raise ValueError("厂商时延统计的数值或最小/平均/最大顺序无效")
            sample.update(dict(zip(("latency_min_us", "latency_avg_us", "latency_max_us"),
                                   latencies or [None] * 3, strict=True)))
        by_point[point] = sample
    if by_point.keys() != expected:
        gaps.append("结果表未覆盖本次全部帧长、试次和负载")
    return [by_point[key] for key in sorted(by_point)], gaps
