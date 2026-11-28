"""Fixed RFC2889 address caching sequence and result measurements."""
from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

from . import gate, tclgen
from .hlt_benchmark import _one, _perform, benchmark_result_table, prepare_benchmark
from .hlt_errors import _error
from .tclparse import split_tcl_list

if TYPE_CHECKING:
    from .hltapi import HltSession

RECIPE = "vendor_rfc2889_address_caching_capacity"
RESULT_VIEW = "RFC2889AddressCachingCapacityTestResultDetailedSummaryView"
SETUP_COMMAND = "Rfc2889SetupAddressCachingCapacityTest"
READBACK_REVISION = 1
RESULT_FIELDS = ("trial", "iteration", "offered_addresses", "test_tx_frames",
                 "learning_rx_frames", "monitor_flood_frames")
SUMMARY_FIELDS = ("trial", "verified_addresses")
_BOUNDS = {
    "AgingTime": (1, 3600), "LearningRate": (1, 4294967295), "FrameSize": (64, 9216),
    "InitialNumAddrs": (1, 16777215), "MinNumAddrs": (1, 16777216),
    "MaxNumAddrs": (1, 16777216), "Resolution": (1, 16777216), "NumOfTrials": (1, 60),
}
_LEARNING = "LEARN_EVERY_ITERATION"
_ROLE_MACS = ("02:00:00:00:00:01", "02:00:00:00:00:02")
_MAC_FIELD = re.compile(r"(?:^|[./:])(srcMac|dstMac)$", re.I)
_COUNTER_OBSERVE_SEC = 5.0


def caching_readback_valid(contract: Any) -> bool:
    """Check the explicit site evidence for iteration columns and their scope."""
    if not isinstance(contract, dict) or contract.get("layout") not in (
            "iterations", "trial_summary"):
        return False
    iterative = contract["layout"] == "iterations"
    fields = (RESULT_FIELDS if iterative else ("verified_addresses",)
              if contract.get("single_trial_summary") is True else SUMMARY_FIELDS)
    return (
            type(contract.get("revision")) is int
            and contract["revision"] == READBACK_REVISION
            and all(type(contract.get(key)) is int and contract[key] in (0, 1)
                    for key in (("trial_base", "iteration_base") if iterative else ("trial_base",)))
            and type(contract.get("include_test_port")) is bool
            and contract.get("address_scope") in ("varying_only", "including_fixed")
            and type(contract.get("fixed_addresses")) is int
            and (contract["fixed_addresses"] == 0 if contract["address_scope"] == "varying_only"
                 else contract["fixed_addresses"] > 0)
            and contract.get("test_tx_scope") == "test_port_verification"
            and contract.get("learning_rx_scope") == "learning_port_correct_verification"
            and contract.get("monitor_scope") == "monitor_port_verification_flood"
            and contract.get("configured_address_scope") in ("varying_only", "including_fixed")
            and (contract["configured_address_scope"] == "varying_only"
                 or contract["address_scope"] == "including_fixed")
            and contract.get("generator_counter_scope") in ("terminal_snapshot", "whole_run")
            and (iterative or contract.get("summary_scope") == "vendor_final_capacity")
            and isinstance(columns := contract.get("columns"), dict)
            and columns.keys() == set(fields)
            and all(isinstance(name, str) and name.strip() for name in columns.values())
            and len(set(columns.values())) == len(fields))


def caching_config(self: HltSession, test_port: str, learning_port: str, monitor_port: str,
                   settings: dict[str, Any]) -> dict[str, Any]:
    """Create two scoped emulated devices and install the fixed three-port sequence."""
    ports = [test_port, learning_port, monitor_port]
    if (self.recipe != RECIPE or self.active or self.benchmark_setup
            or any(not isinstance(port, str) for port in ports) or len(set(ports)) != 3
            or not isinstance(settings, dict)
            or settings.keys() != _BOUNDS.keys()
            or any(type(settings[key]) is not int or not low <= settings[key] <= high
                   for key, (low, high) in _BOUNDS.items())):
        raise _error("E_HLT_ARGS", "地址缓存容量需要三个不同端口及明确的仪表参数")
    low, initial, high = (settings["MinNumAddrs"], settings["InitialNumAddrs"],
                          settings["MaxNumAddrs"])
    if (not low <= initial <= high or not 0 < settings["Resolution"] <= high - low
            or high >= settings["AgingTime"] * settings["LearningRate"]):
        raise _error("E_HLT_ARGS", "地址搜索范围、分辨率与学习/老化参数不相容")
    if self.verify and not any(profile.get("ports") == ports for profile in self.profiles):
        gate.require_verified(set(), f"hlt_{RECIPE}")
    if self.readback.get("single_trial_summary") is True and settings["NumOfTrials"] != 1:
        raise _error("E_HLT_ARGS", "现场摘要不包含试次编号，目前仅验证了单试次")
    project = prepare_benchmark(self, ports)
    if self._get(self.benchmark_sequencer, "children"):
        raise _error("E_HLT_EVIDENCE", "启动前序列含其它命令，无法限定本次作用域",
                     state_changed="unknown")
    if self._get(project, "children-Rfc2889AddrCachingCapacityConfig"):
        raise _error("E_HLT_EVIDENCE", "本次项目已有地址缓存配置，无法辨别新序列",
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
    config = _one(self, project, "children-Rfc2889AddrCachingCapacityConfig")
    applied = {key: self._get(config, key) for key in settings if key != "FrameSize"}
    # FrameSize is deprecated on the config object; check the active custom list instead.
    applied["FrameSize"] = _one(self, config, "CustomFrameSizeList")
    if (any(str(value) != applied[key] for key, value in settings.items())
            or self._get(config, "LearningFreqMode").upper() != _LEARNING
            or self._get(config, "LearningMode").upper() != "L2_LEARNING"
            or self._get(config, "LearningRateMode").upper() != "FPS"
            or self._get(config, "FrameSizeIterationMode").upper() != "CUSTOM"
            or self._get(config, "EnableLearning").upper() not in {"TRUE", "1"}
            or self._get(config, "ResultsOption").upper() != "CLASSIC"):
        raise _error("E_HLT_EVIDENCE", "地址缓存序列没有读回所需参数和二层学习档位",
                     raw=str(applied), state_changed="unknown")
    include_test = self._get(config, "EnableIncludeTestPortAddr").upper()
    if include_test not in {"TRUE", "FALSE", "0", "1"}:
        raise _error("E_HLT_EVIDENCE", "无法读回是否计入测试端口地址", state_changed="unknown")
    if self.verify and (include_test in {"TRUE", "1"}) is not self.readback["include_test_port"]:
        raise _error("E_HLT_EVIDENCE", "实际是否计入测试端口地址与已验证口径不一致",
                     state_changed="unknown")
    counters = _arm_role_counters(self, project, ports, "caching-sequence.xml")
    self.benchmark_before_file = self._get(self.benchmark_result_setting, "CurrentResultFileName")
    self.benchmark_setup = settings
    return {"settings": applied, "test": test, "learning": learning, "monitor_port": monitor_port,
            "monitor_handle": self._port(monitor_port),
            "include_test_port": include_test in {"TRUE", "1"},
            **counters,
            "config": config, "setup": setup}


def benchmark_device(self: HltSession, project: str, port: str, mac: str) -> dict[str, Any]:
    params = self._eval(tclgen.render_create("EmulatedDeviceGenParams", project, {
        "Count": 1, "SelectedPort-targets": [port],
    })).strip()
    if _one(self, params, "SelectedPort-targets") != port:
        raise _error("E_HLT_EVIDENCE", "设备生成向导没有绑定指定仪表端口", state_changed="unknown")
    self._eval(tclgen.render_create("DeviceGenEthIIIfParams", params, {
        "SrcMac": mac, "UseDefaultPhyMac": False,
    }))
    self._eval(tclgen.render_create("DeviceGenIpv4IfParams", params, {}))
    expanded = _perform(self, "DeviceGenConfigExpand", DeleteExisting="NO", GenParams=[params])
    returned = expanded["return_list"]
    if len(returned) != 1 or _one(self, returned[0], "AffiliationPort-targets") != port:
        raise _error("E_HLT_EVIDENCE", "设备扩展回执缺少唯一、可确认归属的设备",
                     raw=str(returned), state_changed="unknown")
    device = returned[0]
    eth = _one(self, device, "children-EthIIIf")
    if self._get(eth, "SourceMac").lower() != mac:
        raise _error("E_HLT_EVIDENCE", "本次生成设备的源 MAC 与计划不一致", state_changed="unknown")
    return {"device": device, "port_handle": port, "eth": eth, "eth_mac": mac, "expand": expanded}


def _arm_role_counters(self: HltSession, project: str, ports: list[str], snapshot_name: str,
                       *, fixed_devices: tuple[dict, dict] | None = None) -> dict[str, Any]:
    self.caching_role_evidence, self.caching_counter_dataset = _observe_roles(
        self, project, ports, snapshot_name, fixed_devices=fixed_devices)
    try:
        before_clear = _wait_generator_counts(self, "清零前")
        clear = _perform(self, "ResultsClearAll", PortList=[self._port(port) for port in ports])
        self.caching_counter_baseline = _wait_generator_counts(
            self, "清零后", previous=before_clear, zero=True)
    except ValueError as exc:
        raise _error("E_HLT_EVIDENCE", str(exc), state_changed="unknown") from exc
    return {"role_evidence": self.caching_role_evidence, "generator_before_clear": before_clear,
            "generator_clear": clear, "generator_baseline": self.caching_counter_baseline}


def _observe_roles(self: HltSession, project: str, ports: list[str], snapshot_name: str,
                   *, fixed_devices: tuple[dict, dict] | None = None
                   ) -> tuple[dict[str, Any], str]:
    """Read generated traffic and arm generator counters scoped by their result relations."""
    evidence = {}
    for role, port in zip(("test", "learning", "monitor"), ports, strict=True):
        handle = self._port(port)
        streams = split_tcl_list(self._get(handle, "children-StreamBlock"))
        if role == "monitor" and streams:
            raise _error("E_HLT_EVIDENCE", "监视端口被配置了发送流",
                         raw=str(streams), state_changed="unknown")
        observed = []
        for stream in streams:
            variations = []
            for kind in ("RangeModifier", "TableModifier"):
                for modifier in split_tcl_list(self._get(stream, f"children-{kind}")):
                    ref = self._get(modifier, "OffsetReference")
                    active = self._get(modifier, "Active").upper() in {"TRUE", "1"}
                    data = self._get(modifier, "Data")
                    count = self._get(modifier, "RecycleCount") if kind == "RangeModifier" else ""
                    step = self._get(modifier, "StepValue") if kind == "RangeModifier" else ""
                    variations.append({"handle": modifier, "kind": kind, "offset_reference": ref,
                                       "active": active, "data": data, "recycle_count": count,
                                       "step": step})
            observed.append({"stream": stream, "frame_config": self._get(stream, "FrameConfig"),
                             "src": self._get(stream, "SrcBinding-targets"),
                             "dst": self._get(stream, "DstBinding-targets"),
                             "expected_rx": self._get(stream, "ExpectedRx-targets"),
                             "variations": variations})
        evidence[role] = {"port": port, "port_handle": handle, "streams": observed}
    if fixed_devices is None:
        matched = all(_varies_mac(evidence[role]["streams"], field, evidence[peer]["port_handle"])
                      for role, field, peer in (("test", "dstmac", "learning"),
                                                ("learning", "srcmac", "test")))
    else:
        matched = all(not any(
            _MAC_FIELD.search(item["offset_reference"]) and _changes_value(item)
            for stream in evidence[role]["streams"] for item in stream["variations"])
            and any(
            evidence[peer]["port_handle"] in split_tcl_list(stream["expected_rx"])
            and set(split_tcl_list(stream["src"])) & {src["device"], src["eth"]}
            and set(split_tcl_list(stream["dst"])) & {dst["device"], dst["eth"]}
            for stream in evidence[role]["streams"])
            for role, peer, (src, dst) in (("test", "learning", fixed_devices),
                                          ("learning", "test", fixed_devices[::-1])))
    if not matched:
        export = self.benchmark_result_dir / snapshot_name
        receipt = _perform(self, "SaveAsXml", Config="system1", FileName=str(export),
                           SaveDefault=True)
        scope = "MAC 方向及单地址配置" if fixed_devices is not None else "MAC 方向"
        raise _error("E_HLT_EVIDENCE", f"实际生成流未证明测试口与学习口的{scope}；"
                     f"配置快照 {export} 可供核对",
                     raw=str({"streams": evidence, "export": receipt}), state_changed="unknown")
    dataset = self._eval(tclgen.render_subscribe(
        project, "Generator", "GeneratorPortResults",
        ["GeneratorFrameCount", "CounterTimestamp"], 1)).strip()
    if not dataset:
        raise _error("E_HLT_EVIDENCE", "未取得本次发生器计数订阅", state_changed="unknown")
    return evidence, dataset


def _varies_mac(streams: list[dict[str, Any]], field: str, peer: str) -> bool:
    for stream in streams:
        if peer not in split_tcl_list(stream["expected_rx"]):
            continue
        for item in stream["variations"]:
            ref = _MAC_FIELD.search(item["offset_reference"])
            if ref and ref[1].lower() == field and _changes_value(item):
                return True
    return False


def _changes_value(item: dict[str, Any]) -> bool:
    if not item["active"]:
        return False
    if item["kind"] == "RangeModifier":
        return (item["recycle_count"].isdigit() and int(item["recycle_count"]) > 1
                and bool(re.search(r"[1-9a-f]", item["step"].lower().removeprefix("0x"))))
    return len(set(split_tcl_list(item["data"]))) > 1


def _generator_counts(self: HltSession) -> tuple[dict[str, dict[str, Any]], list[dict]]:
    """Read unique rows with actual generator-to-port linkage."""
    counts: dict[str, dict[str, Any]] = {}
    raw = []
    generators = {handle: port for port, handle in self.benchmark_generators.items()}
    for handle in split_tcl_list(self._get(self.caching_counter_dataset, "ResultHandleList")):
        sources = split_tcl_list(self._get(handle, "ResultChild-sources"))
        getters = (tclgen.render_get(handle, attr).strip()
                   for attr in ("GeneratorFrameCount", "CounterTimestamp"))
        receipt = self._eval("list " + " ".join(f"[{getter}]" for getter in getters))
        raw.append({"result": handle, "sources": sources, "reading": receipt})
        values = split_tcl_list(receipt)
        if len(sources) != 1 or sources[0] not in generators:
            continue
        port = generators[sources[0]]
        if (port in counts or len(values) != 2 or not re.fullmatch(r"[0-9]+", values[0])
                or not values[1].strip()):
            return {}, raw
        counts[port] = {"result": handle, "generator": sources[0],
                        "tx_frames": int(values[0]), "timestamp": values[1]}
    return counts, raw


def _wait_generator_counts(self: HltSession, stage: str, *,
                           previous: dict[str, dict[str, Any]] | None = None,
                           zero: bool = False) -> dict[str, dict[str, Any]]:
    """Observe one complete current sample; timestamps are opaque update markers."""
    deadline = time.monotonic() + _COUNTER_OBSERVE_SEC
    while True:
        counts, raw = _generator_counts(self)
        if (counts.keys() == self.benchmark_generators.keys()
                and all((previous is None or row["timestamp"] != previous[port]["timestamp"])
                        and (not zero or row["tx_frames"] == 0) for port, row in counts.items())):
            return counts
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError(f"{stage}未在 {_COUNTER_OBSERVE_SEC:g}s 内取得全部发生器新鲜计数，"
                             f"前一快照 {previous}；最近原始回执 {raw}")
        time.sleep(min(0.2, remaining))


def caching_results(self: HltSession) -> dict[str, Any]:
    """Return the raw table and only evidence-backed per-trial bounds."""
    result = benchmark_result_table(self, RESULT_VIEW)
    result.update(_role_counter_results(self))
    result["configured_address_scope"] = self.readback.get("configured_address_scope")
    if "measurement_gap" in result:
        return result
    if not caching_readback_valid(self.readback):
        return {**result, "measurement_gap": "缺少已验证的地址范围及三端口计数列合同"}
    try:
        iterations, trials = normalize_caching_table(result, self.readback, self.benchmark_setup)
    except ValueError as exc:
        return {**result, "measurement_gap": str(exc)}
    return {**result, "iterations": iterations, "trials": trials,
            "address_scope": self.readback["address_scope"],
            "fixed_addresses": self.readback["fixed_addresses"]}


def _role_counter_results(self: HltSession) -> dict[str, Any]:
    result = {"generator_counter_scope": self.readback.get("generator_counter_scope")}
    try:
        stopped = _wait_generator_counts(self, "停流后首读")
        counts = _wait_generator_counts(self, "停流后刷新", previous=stopped)
    except ValueError as exc:
        return {**result, "measurement_gap": str(exc)}
    result.update(generator_counts=counts, generator_baseline=self.caching_counter_baseline,
                  generator_at_stop=stopped)
    monitor = self.caching_role_evidence["monitor"]["port"]
    if counts[monitor]["tx_frames"] != 0:
        return {**result, "measurement_gap": "监视端口实际发送了帧"}
    if (self.readback.get("generator_counter_scope") == "whole_run"
            and any(counts[self.caching_role_evidence[role]["port"]]["tx_frames"] <= 0
                    for role in ("test", "learning"))):
        return {**result, "measurement_gap": "未观察到测试口及学习口实际发帧"}
    return result


def normalize_caching_table(result: dict[str, Any], readback: dict[str, Any],
                            settings: dict[str, int]
                            ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate iteration identities and recover bounds from the observed counts."""
    columns, rows = result["columns"], result["rows"]
    if not rows or len(set(columns)) != len(columns) or any(
            name not in columns for name in readback["columns"].values()):
        raise ValueError("地址缓存结果为空，或缺少已确认的唯一计数列")
    index = {key: columns.index(name) for key, name in readback["columns"].items()}
    values = []
    for row in rows:
        if len(row) != len(columns) or not all(
                re.fullmatch(r"[0-9]+", row[pos]) for pos in index.values()):
            raise ValueError("地址缓存结果行的计数或编号无效")
        values.append({key: int(row[pos]) for key, pos in index.items()})
    trial_base = readback["trial_base"]
    lo, hi = settings["MinNumAddrs"], settings["MaxNumAddrs"]
    fixed = readback["fixed_addresses"]
    # A reported total and a configured variable-address limit may use different origins.
    configured_offset = fixed if readback["configured_address_scope"] == "varying_only" else 0
    lo += configured_offset
    hi += configured_offset
    expected_trials = set(range(trial_base, trial_base + settings["NumOfTrials"]))
    if readback["layout"] == "trial_summary":
        if readback.get("single_trial_summary") is True:
            if settings["NumOfTrials"] != 1 or len(values) != 1:
                raise ValueError("无试次编号的摘要只适用于唯一一个本次试次")
            values[0]["trial"] = trial_base
        if (len(values) != len(expected_trials)
                or {row["trial"] for row in values} != expected_trials
                or any(not lo <= row["verified_addresses"] <= hi for row in values)):
            raise ValueError("试次摘要未证明每次搜索的一个有效通过点")
        return [], [
            {"trial": row["trial"] - trial_base + 1,
             "verified_lower": row["verified_addresses"], "known_failed_upper": None,
             "reported_capacity": row["verified_addresses"], "resolution": settings["Resolution"],
             "outcome": "upper_bound" if row["verified_addresses"] == hi else "vendor_measured"}
            for row in sorted(values, key=lambda row: row["trial"])
        ]
    groups: dict[int, list[dict[str, Any]]] = {}
    points: set[tuple[int, int]] = set()
    iteration_base = readback["iteration_base"]
    for point in values:
        trial, iteration = point["trial"] - trial_base, point["iteration"] - iteration_base
        if (not 0 <= trial < settings["NumOfTrials"] or iteration < 0
                or (trial, iteration) in points):
            raise ValueError("地址缓存试次/迭代编号越界或重复")
        points.add((trial, iteration))
        n, tx = point["offered_addresses"], point["test_tx_frames"]
        rx, flood = point["learning_rx_frames"], point["monitor_flood_frames"]
        if not lo <= n <= hi or not 0 < tx == n - fixed or not 0 <= rx <= tx:
            raise ValueError("地址、测试口发送和学习口正确接收计数不满足已验证口径")
        groups.setdefault(trial, []).append({
            **point, "trial": trial + 1, "iteration": iteration + 1,
            "varying_addresses": n - fixed, "passed_search_point": rx == tx and flood == 0,
        })
    if groups.keys() != set(range(settings["NumOfTrials"])):
        raise ValueError("缺少本次地址缓存计划的试次")

    trials = []
    all_iterations: list[dict[str, Any]] = []
    for trial, iterations in sorted(groups.items()):
        iterations.sort(key=lambda item: item["iteration"])
        all_iterations.extend(iterations)
        lower = max((row["offered_addresses"] for row in iterations if row["passed_search_point"]),
                    default=None)
        upper = min((row["offered_addresses"] for row in iterations
                     if not row["passed_search_point"]), default=None)
        if lower is not None and upper is not None and lower >= upper:
            raise ValueError("已观测通过/失败点冲突，无法确定地址缓存容量")
        if lower == hi:
            outcome = "upper_bound"
        elif upper == lo:
            outcome = "no_working_point"
        elif lower is not None and upper is not None and upper - lower <= settings["Resolution"]:
            outcome = "converged"
        else:
            outcome = "bounded"
        trials.append({"trial": trial + 1, "verified_lower": lower,
                       "known_failed_upper": upper, "outcome": outcome})
    return all_iterations, trials
