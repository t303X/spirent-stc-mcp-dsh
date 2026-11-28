"""Turn an intent plus a method card into a concrete, executable plan."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .catalog import FRAME_LOSS_CURVE, CatalogEntry, Execution
from .intent import LATENCY_ACCEPTANCE_KEYS, MAX_DURATION_SEC, TestIntent

CURVE_DRAIN_SEC = 2.0
CURVE_RESTABILIZE_SEC = 5.0
CURVE_RECOMMENDED_DURATION_SEC = 60.0


class PlanError(ValueError):
    """Raised when the intent and the method card cannot form a runnable plan."""

    def __init__(self, message: str, code: str = "E_PLAN_INVALID") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TestPlan:
    """A resolved plan: concrete bounds, frame sizes and flow templates."""

    intent: TestIntent
    entry: CatalogEntry
    execution: Execution
    frame_sizes: tuple[int, ...]
    duration_sec: float
    rate_key: str
    rate_min: float
    rate_max: float
    tolerance_pct: float
    max_rounds: int
    step_pct: float
    loss_threshold_pct: float
    search_kind: str
    latency_samples: int
    search_variable: str
    burst_min: int
    burst_max: int
    load_points: tuple[float, ...] | None
    flows: tuple[dict[str, Any], ...]
    final_check: bool = True
    warmup_sec: float = 0.0
    final_duration_sec: float = 60.0
    burst_repetitions: int = 1

    @property
    def ports(self) -> tuple[str, ...]:
        return self.intent.ports

    def flow_at(self, frame_size: int, rate: float) -> dict[str, Any]:
        """Return the flow template for *frame_size* with *rate* filled in."""
        for flow in self.flows:
            if flow["frame_size_bytes"] == frame_size:
                concrete = dict(flow)
                concrete[self.rate_key] = rate
                return concrete
        raise PlanError(f"plan 中没有帧长 {frame_size} 的 flow 模板")

    @property
    def bidirectional(self) -> bool:
        return (self.intent.direction == "bidirectional"
                or self.intent.topology == "two_port_bidirectional")

    @property
    def unicast(self) -> bool:
        """A missing destination defaults to broadcast in thin."""
        dst_mac = self.intent.dst_mac
        return bool(dst_mac and not int(dst_mac[:2], 16) & 1)

    @property
    def frame_loss_curve(self) -> bool:
        return self.entry.method_id == FRAME_LOSS_CURVE

    def flows_at(self, frame_size: int, rate: float) -> list[dict[str, Any]]:
        forward = self.flow_at(frame_size, rate)
        if not self.bidirectional:
            return [forward]
        reverse = {
            **forward, "name": forward["name"] + "-reverse",
            "tx_port": forward["rx_ports"][0], "rx_ports": [forward["tx_port"]],
            "src_mac": forward["dst_mac"], "dst_mac": forward["src_mac"],
        }
        if self.intent.reverse_src_mac:
            reverse.update(src_mac=self.intent.reverse_src_mac, dst_mac=self.intent.reverse_dst_mac)
        if "src_ip" in forward:
            reverse.update(src_ip=forward["dst_ip"], dst_ip=forward["src_ip"])
        return [forward, reverse]

    def summary(self) -> str:
        """Human-readable plan description used by ``--dry-run``."""
        entry = self.entry
        rfc = entry.rfc.get("number", "?")
        section = entry.rfc.get("section", "?")
        lines = [
            f"方法: {entry.method_id} — {entry.title}",
            f"方法参考 RFC {rfc} §{section}（feasibility={entry.feasibility}）",
            f"机箱: {self.intent.chassis}",
            f"端口: {self.intent.tx_port} {'↔' if self.bidirectional else '→'} "
            f"{', '.join(self.intent.rx_ports)}",
            f"帧长: {', '.join(str(size) for size in self.frame_sizes)} 字节",
            *(
                [f"最大提供负载探测: 每端口 {self.intent.mol_fps or '100%'} "
                 f"{'fps' if self.intent.mol_fps else ''}；报告实际发送和接收 fps",
                 *([f"MFR: 先搜索零丢包吞吐，以每端口 {self.intent.mfr_step_fps} fps "
                    "步进扫描至最大提供负载，选择实测转发 fps 最高的点"]
                   if self.intent.metric == "mfr" else [])]
                if self.intent.metric in {"mfr", "frmol"} else
                [f"递减配置负载: {', '.join(f'{point:g}%' for point in self.load_points)}"
                 "（连续两档零丢帧时结束）"]
                if self.frame_loss_curve else
                [f"配置负载点（Iload）: "
                 f"{', '.join(f'{point:g}%' for point in self.load_points)}"
                 f"（每点以 rate_pct=该负载提供流量，RFC2889 §5.1.4.2）"]
                if self.search_kind == "sweep" else
                [f"速率: 固定 {self.rate_key}={self.rate_min:g}（线速突发）",
                 f"突发帧数: [{self.burst_min}, {self.burst_max}]，"
                 f"搜索={self.search_kind}，最多 {self.max_rounds} 轮"]
                if self.search_variable == "burst" else
                [f"固定负载: {self.rate_key}={self.rate_max:g}（单点）"]
                if self.search_kind == "none" else
                [f"速率: {self.rate_key} ∈ [{self.rate_min:g}, {self.rate_max:g}]，"
                 f"搜索={self.search_kind}，分辨率={self.tolerance_pct:g}%，"
                 f"最多 {self.max_rounds} 轮"]
            ),
            f"单轮时长: {self.duration_sec:g}s，丢包阈值: {self.loss_threshold_pct:g}%",
            *([f"排空: {CURVE_DRAIN_SEC:g}s，轮间恢复等待: {CURVE_RESTABILIZE_SEC:g}s"]
              if self.frame_loss_curve else []),
            f"最终复测: {self.final_duration_sec:g}s" if self.final_check else "最终复测: 关闭",
            *([f"学习帧: {self.warmup_sec:g}s（源地址取对应端口 MAC）"]
              if self.warmup_sec else []),
            f"flow 模板数: {len(self.flows)}",
        ]
        if self.latency_samples:
            lines.append(f"仪表时延采样: 每个帧长 {self.latency_samples} 次")
        if self.search_variable == "burst":
            lines.append(f"每帧长独立突发搜索次数: {self.burst_repetitions}")
        if entry.warnings:
            lines.append("方法卡警告: " + "；".join(entry.warnings))
        return "\n".join(lines)


def build_plan(intent: TestIntent, catalog: dict[str, CatalogEntry]) -> TestPlan:
    """Resolve defaults from the method card and validate the execution bounds."""
    entry = catalog.get(intent.test_type)
    if entry is None:
        available = ", ".join(sorted(catalog))
        raise PlanError(f"未知测试类型 {intent.test_type!r}；可用方法: {available}")
    if entry.execution is None:
        detail = "；".join(entry.warnings) or "方法卡未提供可执行参数"
        raise PlanError(
            f"{entry.method_id} 当前不可执行（feasibility={entry.feasibility}）：{detail}")
    execution = entry.execution
    if intent.burst_repetitions is not None and execution.search_variable != "burst":
        raise PlanError("burst_repetitions 只适用于背靠背突发测量")
    if (set(intent.acceptance or {}) & set(LATENCY_ACCEPTANCE_KEYS)
            and not execution.latency_samples):
        raise PlanError("仪表时延验收阈值需要选择时延测量方法")
    if len(intent.rx_ports) != 1:
        raise PlanError("当前方法仅支持一个接收端口", code="E_UNSUPPORTED")
    if (intent.acceptance and "throughput_min_pct" in intent.acceptance
            and (entry.method_id not in {"rfc2544.throughput", "rfc2544.latency"}
                 or (intent.rate_key or execution.rate_key) != "rate_pct")):
        raise PlanError("throughput_min_pct 仅适用于以百分比负载执行的吞吐量测量")
    bidirectional = (intent.direction == "bidirectional"
                     or intent.topology == "two_port_bidirectional")
    if bidirectional and (not intent.src_mac or not intent.dst_mac
                          or intent.src_mac == intent.dst_mac
                          or any(int(mac[:2], 16) & 1 for mac in (intent.src_mac, intent.dst_mac))):
        raise PlanError("双向测试需要两个不同的显式单播 MAC")
    if bidirectional and intent.src_ip and not intent.reverse_src_mac:
        raise PlanError("三层双向测试需要 reverse_src_mac 和 reverse_dst_mac")
    if intent.metric in {"mfr", "frmol"} and entry.method_id != "rfc2889.forwarding_rate":
        raise PlanError("MFR 和 FRMOL 必须选择 RFC2889 转发速率方法")
    if intent.metric in {"mfr", "frmol"} and (
            not intent.src_mac or not intent.dst_mac or intent.src_mac == intent.dst_mac
            or any(int(mac[:2], 16) & 1 for mac in (intent.src_mac, intent.dst_mac))
            or intent.src_ip is not None):
        raise PlanError("当前 MFR/FRMOL 测量需要两个不同的二层单播 MAC")
    if intent.metric == "mfr" and intent.mfr_step_fps is None:
        raise PlanError("MFR 需要明确 mfr_step_fps", code="E_INTAKE_INCOMPLETE")
    frame_sizes = intent.frame_sizes or execution.frame_sizes_bytes
    duration_sec = intent.duration_sec if intent.duration_sec is not None \
        else execution.trial_duration_sec
    rate_key = intent.rate_key or execution.rate_key
    rate_min = intent.rate_min if intent.rate_min is not None else execution.rate_min
    rate_max = intent.rate_max if intent.rate_max is not None else execution.rate_max
    loss_threshold_pct = intent.loss_threshold_pct if intent.loss_threshold_pct is not None \
        else execution.loss_threshold_pct

    if rate_key != execution.rate_key and intent.rate_min is None and intent.rate_max is None:
        # A different unit without explicit bounds is ambiguous: refuse instead of guessing.
        raise PlanError(
            f"rate_key={rate_key} 与方法卡默认单位 {execution.rate_key} 不同；"
            "请同时显式给出 rate_min 和 rate_max")
    search_variable = execution.search_variable
    load_points = execution.load_points
    if execution.search_kind == "sweep":
        if load_points is None:
            raise PlanError("sweep 模式缺少 load_points")
        if intent.rate_min is not None or intent.rate_max is not None:
            if entry.method_id == FRAME_LOSS_CURVE:
                raise PlanError(
                    "丢帧率曲线使用方法卡指定的递减负载点，不能指定固定速率或覆盖上下界")
            raise PlanError(
                "sweep 模式不接受 rate_min/rate_max 覆盖：提供负载点由方法卡 "
                "load_points 固定（10%..100%），rate_min/rate_max 只是占位")
        if rate_min != rate_max:
            raise PlanError(
                f"sweep 模式要求固定速率：rate_min 必须等于 rate_max，实际 "
                f"{rate_min:g} / {rate_max:g}")
        if rate_key != "rate_pct":
            raise PlanError("负载扫描按 rate_pct 执行；MFR 步进与可选 MOL 分别使用 "
                            "mfr_step_fps 和 mol_fps")
    elif search_variable == "burst":
        if rate_min != rate_max:
            raise PlanError(
                f"burst 模式下速率固定：rate_min 必须等于 rate_max，实际 "
                f"{rate_min:g} / {rate_max:g}")
    elif execution.search_kind == "none":
        if intent.rate_min is not None and intent.rate_max is None:
            rate_max = intent.rate_min
        rate_min = rate_max
    elif rate_min >= rate_max:
        raise PlanError(f"rate_min ({rate_min:g}) 必须小于 rate_max ({rate_max:g})")
    if rate_key == "rate_pct" and rate_max > 100.0:
        raise PlanError(f"rate_pct 的 rate_max 不能超过 100，实际 {rate_max:g}")
    if not 0 < duration_sec <= MAX_DURATION_SEC:
        raise PlanError(f"duration_sec 必须在 (0, {MAX_DURATION_SEC:g}]")
    if not 0 <= loss_threshold_pct <= 100:
        raise PlanError(f"loss_threshold_pct 必须在 0..100，实际 {loss_threshold_pct:g}")

    if loss_threshold_pct != 0 and (
            entry.method_id in {"rfc2544.throughput", FRAME_LOSS_CURVE}
            or execution.latency_samples or search_variable == "burst"):
        raise PlanError(
            f"{entry.title}的工作点要求零丢包，loss_threshold_pct 必须为 0%；"
            "产品丢包限值使用 acceptance.loss_pct_max，固定负载容损测量使用丢帧率方法")

    flows = tuple(
        _flow_template(entry.test_type, intent, size)
        for size in frame_sizes
    )
    l2_unicast = (
        len(intent.rx_ports) == 1 and intent.dst_mac is not None
        and not int(intent.dst_mac[:2], 16) & 1
        and intent.src_ip is None and intent.dst_ip is None
    )
    burst_repetitions = (intent.burst_repetitions or entry.parameters.get("repetitions", 1)
                         if search_variable == "burst" else 1)
    return TestPlan(
        intent=intent,
        entry=entry,
        execution=execution,
        frame_sizes=tuple(frame_sizes),
        duration_sec=float(duration_sec),
        rate_key=rate_key,
        rate_min=float(rate_min),
        rate_max=float(rate_max),
        tolerance_pct=execution.tolerance_pct,
        max_rounds=execution.max_rounds,
        step_pct=execution.step_pct,
        loss_threshold_pct=float(loss_threshold_pct),
        search_kind=execution.search_kind,
        latency_samples=execution.latency_samples,
        search_variable=search_variable,
        burst_min=execution.burst_min,
        burst_max=execution.burst_max,
        burst_repetitions=burst_repetitions,
        load_points=load_points,
        flows=flows,
        final_check=(execution.search_kind != "none" and intent.metric not in {"mfr", "frmol"}
                     and entry.method_id != FRAME_LOSS_CURVE),
        warmup_sec=(max(execution.warmup_sec, 1.0)
                    if l2_unicast and (bidirectional or burst_repetitions > 1
                                       or intent.metric in {"mfr", "frmol"})
                    else execution.warmup_sec if l2_unicast else 0.0),
        final_duration_sec=(max(duration_sec, 60.0)
                            if entry.method_id == "rfc2544.throughput" else duration_sec),
    )


def _flow_template(
        test_type: str, intent: TestIntent, frame_size: int) -> dict[str, Any]:
    """Build one flow template, copying any optional L2/L3 fields from the intent."""
    flow: dict[str, Any] = {
        "name": f"{test_type}-{frame_size}B",
        "tx_port": intent.tx_port,
        "rx_ports": list(intent.rx_ports),
        "frame_size_bytes": frame_size,
    }
    for field_name in ("src_mac", "dst_mac", "vlan_id",
                       "src_ip", "dst_ip", "ip_ttl"):
        value = getattr(intent, field_name)
        if value is not None:
            flow[field_name] = value
    return flow
