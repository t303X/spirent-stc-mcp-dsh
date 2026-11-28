"""Judge a run strictly from the evidence the MCP tools returned.

Rules: a PASS requires a passing rate for every frame size *and* a confirmed
stop for every trial.  Missing evidence can only ever produce INCONCLUSIVE,
never PASS.  A clean fake-backend run is DRY-RUN, never PASS: it validates the
orchestration chain, not the DUT.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .executor import CURVE_TX_DURATION_REL_TOL, FrameSeries, RunResult, check_stats
from .planner import TestPlan

PASS = "PASS"
FAIL = "FAIL"
INCONCLUSIVE = "INCONCLUSIVE"
DRY_RUN = "DRY-RUN"

# P1 result model: three orthogonal dimensions.  ``status`` stays as the
# human/CLI-facing rollup so existing callers keep working.
EXEC_COMPLETED = "COMPLETED"
EXEC_FAILED = "FAILED"
EXEC_CANCELLED = "CANCELLED"
MEAS_VALID = "VALID"
MEAS_INCONCLUSIVE = "INCONCLUSIVE"
MEAS_DRY_RUN = "DRY_RUN"
ACCEPT_PASS = "PASS"
ACCEPT_FAIL = "FAIL"
ACCEPT_NOT_EVALUATED = "NOT_EVALUATED"
ETHERNET_WIRE_OVERHEAD_BYTES = 20  # Preamble, SFD and minimum interframe gap.
_THROUGHPUT_TX_RATE_REL_TOL = 0.02
_CURVE_REASONS = {
    "two_consecutive_zero_loss": "达到连续两档零丢帧",
    "load_points_exhausted": "已到最低配置负载，未达到连续两档零丢帧",
    "cancelled": "运行取消，最后一次中断的发流不计入曲线",
    "stop_unconfirmed": "停流未确认，后续负载未执行",
    "invalid_evidence": "试验回执或统计证据不完整，后续负载未执行",
}
BURST_OUTCOME_LABELS = {
    "converged": "搜索收敛并复测确认",
    "upper_bound": "配置上限仍零丢帧，只确认下界",
    "budget_exhausted": "轮次预算用尽，未收敛",
    "no_zero_loss": "配置下界已丢帧，未找到零丢帧工作点",
    "cancelled": "取消",
    "invalid_evidence": "停流或计数证据不完整",
    "recheck_failed": "复测与搜索结果不一致",
}


@dataclass
class FrameVerdict:
    """Per-frame-size judgement with the evidence it is based on."""

    frame_size: int
    status: str
    best_rate: float | None
    rate_key: str
    reason: str
    evidence: str
    trials: int
    stop_confirmed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_size": self.frame_size,
            "status": self.status,
            "best_rate": self.best_rate,
            "rate_key": self.rate_key,
            "reason": self.reason,
            "evidence": self.evidence,
            "trials": self.trials,
            "stop_confirmed": self.stop_confirmed,
        }


@dataclass
class Verdict:
    """Overall judgement plus human-facing summary and next steps."""

    status: str
    summary: str
    per_frame: list[FrameVerdict] = field(default_factory=list)
    evidence_refs: list[str] = field(default_factory=list)
    manual_steps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    execution_status: str = EXEC_COMPLETED
    measurement_status: str = MEAS_VALID
    acceptance_status: str = ACCEPT_NOT_EVALUATED

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "execution_status": self.execution_status,
            "measurement_status": self.measurement_status,
            "acceptance_status": self.acceptance_status,
            "summary": self.summary,
            "per_frame": [item.to_dict() for item in self.per_frame],
            "evidence_refs": self.evidence_refs,
            "manual_steps": self.manual_steps,
            "notes": self.notes,
        }


def evaluate(result: RunResult) -> Verdict:
    """Derive PASS / FAIL / INCONCLUSIVE from *result* only."""
    per_frame: list[FrameVerdict] = []
    evidence_refs: list[str] = []
    manual_steps: list[str] = []
    sweep = result.plan.search_kind == "sweep"
    throughput = result.plan.entry.method_id == "rfc2544.throughput"
    for index, series in enumerate(result.series):
        measured_rate = None
        if result.mode == "native":
            gap = _frame_evidence_gap(series, result.plan)
            if (gap is None and throughput and result.plan.final_check
                    and series.best_rate is not None and series.final_check is not None):
                measured_rate, gap = _verified_trial_rate(
                    series.final_check["stats"], series.frame_size, series.best_rate,
                    result.plan, result.plan.final_duration_sec, "最终复测")
            if gap is not None:
                ref = f"evidence.json:series[{index}]"
                per_frame.append(FrameVerdict(
                    series.frame_size, INCONCLUSIVE, None if throughput else series.best_rate,
                    result.plan.rate_key, gap, ref, len(series.trials), series.stop_confirmed,
                ))
                evidence_refs.append(ref)
                continue
        if series.burst_summary is not None:
            summary = series.burst_summary
            ref = f"evidence.json:series[{index}].burst_runs"
            reason = (f"计划 {summary['planned']} 次，完成 {summary['completed']} 次，"
                      f"有效收敛 {summary['valid']} 次，上界截断 {summary['upper_bound']} 次")
            per_frame.append(FrameVerdict(
                series.frame_size, PASS if series.passed else INCONCLUSIVE,
                None, "burst", reason, ref,
                sum(len(run.trials) for run in series.burst_runs), series.stop_confirmed,
            ))
            evidence_refs.append(ref)
            continue
        if result.plan.frame_loss_curve:
            curve = series.curve or {}
            status = PASS if series.stop_confirmed and curve.get("complete") else INCONCLUSIVE
            ref = f"evidence.json:series[{index}]"
            valid_points = curve.get("valid_points", 0)
            reason = _CURVE_REASONS.get(curve.get("reason"), "缺少曲线终止记录")
            per_frame.append(FrameVerdict(
                series.frame_size, status, None, "load_pct",
                f"{reason}，有效测量点 {valid_points} 个",
                f"{ref}.curve + trials[*].stats.per_flow + stop.stopped",
                len(series.trials), series.stop_confirmed,
            ))
            evidence_refs.append(f"{ref}.curve")
            evidence_refs.extend(f"{ref}.trials[{pos}].stats.per_flow"
                                 for pos in range(valid_points))
            continue
        if series.forwarding is not None:
            point = series.forwarding["selected"]
            status = (PASS if point is not None and series.stop_confirmed else INCONCLUSIVE)
            ref = f"evidence.json:series[{index}].forwarding"
            per_frame.append(FrameVerdict(
                series.frame_size, status, series.best_rate, "fps", series.note,
                ref, len(series.forwarding["points"]), series.stop_confirmed,
            ))
            if point is not None:
                evidence_refs.append(f"{ref}.points[{point}].directions")
            continue
        if sweep:
            unit = "load_pct"
        elif result.plan.search_variable == "burst":
            unit = "burst"
        else:
            unit = result.plan.rate_key
        per_frame.append(_judge_frame(
            series, unit, index, sweep=sweep,
            fixed_load=result.plan.search_kind == "none",
            latency_samples=result.plan.latency_samples,
        ))
        if measured_rate is not None:
            ref = f"evidence.json:series[{index}].final_check.stats.per_flow"
            per_frame[-1].best_rate = measured_rate
            per_frame[-1].reason = "最终复测全部方向零丢帧，仪表发送速率符合配置点"
            per_frame[-1].evidence = ref
            evidence_refs.append(ref)
        if series.burst_outcome in {"upper_bound", "budget_exhausted"}:
            per_frame[-1].reason = BURST_OUTCOME_LABELS[series.burst_outcome]
        if series.trials:
            if series.best_rate is not None:
                chosen = next(
                    (pos for pos, trial in enumerate(series.trials)
                     if trial.passed and trial.rate == series.best_rate),
                    len(series.trials) - 1)
            else:
                chosen = len(series.trials) - 1
            ref = f"evidence.json:series[{index}].trials[{chosen}]"
            evidence_refs.append(ref + ".stats.per_flow")
            if series.trials[chosen].stop.get("evidence"):
                evidence_refs.append(ref + ".stop.evidence")
        if series.latency_samples:
            evidence_refs.append(f"evidence.json:series[{index}].latency_samples")
        if series.latency_summary:
            evidence_refs.append(f"evidence.json:series[{index}].latency_summary")
    for error in result.errors:
        for step in error.get("manual_steps", []) or []:
            if step not in manual_steps:
                manual_steps.append(str(step))

    observed_backend = str(result.env.get("backend") or "")
    requested_backend = result.mode
    mismatch = observed_backend != requested_backend and (
        bool(observed_backend) or requested_backend == "native")
    frames_complete = bool(result.plan.frame_sizes) and (
        Counter(series.frame_size for series in result.series)
        == Counter(result.plan.frame_sizes))
    fake = observed_backend == "fake" or (
        not observed_backend and requested_backend == "fake")
    if fake:
        # FakeBackend never touches the DUT: a clean frame is a dry run frame.
        for item in per_frame:
            if item.status == PASS:
                item.status = DRY_RUN
    statuses = [item.status for item in per_frame]

    # -- execution ------------------------------------------------------
    if result.cancelled:
        execution_status = EXEC_CANCELLED
    elif result.aborted or result.errors:
        execution_status = EXEC_FAILED
    else:
        execution_status = EXEC_COMPLETED

    # -- measurement ----------------------------------------------------
    if mismatch or execution_status == EXEC_CANCELLED:
        measurement_status = MEAS_INCONCLUSIVE
    elif (result.aborted or result.errors or INCONCLUSIVE in statuses
          or not frames_complete):
        measurement_status = MEAS_INCONCLUSIVE
    elif fake:
        measurement_status = MEAS_DRY_RUN
    else:
        measurement_status = MEAS_VALID

    # -- acceptance -----------------------------------------------------
    if measurement_status == MEAS_INCONCLUSIVE:
        acceptance_status = ACCEPT_NOT_EVALUATED
        acceptance_reason = "测量状态不是 VALID（INCONCLUSIVE），不能给出验收结论"
    elif measurement_status == MEAS_DRY_RUN:
        acceptance_status = ACCEPT_NOT_EVALUATED
        acceptance_reason = "本次为 DRY-RUN（fake 后端），不给出验收结论"
    else:
        acceptance_status, acceptance_reason = _acceptance(result, per_frame)
    if execution_status == EXEC_CANCELLED:
        status = INCONCLUSIVE
    elif measurement_status == MEAS_INCONCLUSIVE:
        status = INCONCLUSIVE
    elif acceptance_status == ACCEPT_FAIL:
        status = FAIL
    elif measurement_status == MEAS_DRY_RUN:
        status = DRY_RUN
    elif acceptance_status == ACCEPT_PASS:
        status = PASS
    else:
        status = EXEC_COMPLETED

    notes: list[str] = []
    notes.extend(result.plan.entry.warnings)
    notes.append(
        f"三态：execution={execution_status}，measurement={measurement_status}，"
        f"acceptance={acceptance_status}"
        + (f"（{acceptance_reason}）" if acceptance_reason else ""))
    if mismatch:
        notes.append(
            f"请求 backend={requested_backend}，"
            f"MCP server 回报 backend={observed_backend or '缺失'}。"
            "证据与请求的后端不符，拒绝按请求的后端出结论。")
    if not frames_complete:
        notes.append("实测帧长与计划帧长未逐项对应。")
    if fake:
        notes.append("本次运行使用 FakeBackend，仅验证编排链路，不代表真机性能。")
    if result.cancelled:
        notes.append("运行被取消，未完成的帧没有结论；停流和端口状态见执行证据。")
    if result.aborted:
        notes.append("stop 未确认，整次运行提前终止；后续帧未执行，避免在不可观测的"
                     "发生器上继续叠加流量。")
    if not result.released and result.reserve is not None:
        notes.append("端口预留未确认释放，请人工检查。")
    if result.errors and observed_backend != "fake" and requested_backend == "native":
        notes.append(
            "native 侧失败：确认机箱在线、地址/端口正确；窗口期运行 scripts/verify_native.py "
            "解锁被门控的 native 操作，再重跑本用例。")
    dst_mac = result.plan.intent.dst_mac
    if not result.plan.unicast:
        notes.append(
            f"组地址目的 MAC（{dst_mac or '默认广播'}）：只统计指定接收口的测试流，"
            "其他出口可能收到合法副本。")
    latency_count = sum(len(series.latency_samples) for series in result.series)
    if latency_count:
        notes.append(
            f"在零丢包吞吐工作点记录了 {latency_count} 轮仪表时延采样，"
            "每轮结果以目标口的有效收包为依据。")
    summary = _summary(status, result, per_frame)
    return Verdict(
        status=status,
        summary=summary,
        per_frame=per_frame,
        evidence_refs=evidence_refs,
        manual_steps=manual_steps,
        notes=notes,
        execution_status=execution_status,
        measurement_status=measurement_status,
        acceptance_status=acceptance_status,
    )


def _finite_reading(value: Any, maximum: float = math.inf) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum


def _confirmed_loss(stats: dict, stop: dict, plan: TestPlan, frame_size: int
                    ) -> float | None:
    if (not isinstance(stats, dict) or not isinstance(stop, dict)
            or stop.get("stopped") != "confirmed"
            or stats.get("source", "native") != "native"):
        return None
    rows, _, _ = check_stats(stats, plan, frame_size)
    if rows is None:
        return None
    return max(100 * row["loss_frames"] / row["tx_frames"] for row in rows)


def _confirmed_trial(record: dict, plan: TestPlan, frame_size: int) -> bool:
    return (record.get("stats_source") == "post_stop"
            and _finite_reading(record.get("loss_pct"), 100)
            and record["loss_pct"] == _confirmed_loss(
                record.get("stats", {}), record.get("stop", {}), plan, frame_size))


def _trial_coverage(series: FrameSeries, plan: TestPlan) -> bool:
    if not series.stop_confirmed or not series.trials or any(
            trial.stats_source != "post_stop" or not _finite_reading(trial.loss_pct, 100)
            or not _finite_reading(trial.rate) or trial.loss_pct != _confirmed_loss(
                trial.stats, trial.stop, plan, series.frame_size)
            or trial.passed != (trial.loss_pct <= plan.loss_threshold_pct)
            for trial in series.trials):
        return False
    if series.best_rate is not None and not any(
            trial.rate == series.best_rate and trial.passed is True for trial in series.trials):
        return False
    if plan.final_check and series.best_rate is not None:
        final = series.final_check or {}
        if (final.get("rate") != series.best_rate or final.get("passed") is not True
                or not _confirmed_trial(final, plan, series.frame_size)
                or final["loss_pct"] > plan.loss_threshold_pct):
            return False
    return True


def _frame_evidence_gap(series: FrameSeries, plan: TestPlan) -> str | None:
    if plan.burst_repetitions > 1:
        if (not series.stop_confirmed or not series.burst_summary
                or len(series.burst_runs) != plan.burst_repetitions
                or any(run.frame_size != series.frame_size or not _trial_coverage(run, plan)
                       for run in series.burst_runs)):
            return "独立突发试验或停流后统计证据不完整"
        return None
    if series.forwarding is not None or plan.intent.metric in {"mfr", "frmol"}:
        forwarding = series.forwarding or {}
        points = forwarding.get("points", [])
        selected = forwarding.get("selected")
        if (not series.stop_confirmed or type(selected) is not int
                or not 0 <= selected < len(points)
                or any(not _confirmed_trial(point.get("trial", {}), plan, series.frame_size)
                       or not _finite_reading(point.get("loss_pct"), 100)
                       or point["loss_pct"] != point["trial"]["loss_pct"]
                       or not _finite_reading(point.get("forwarding_fps"))
                       for point in points)):
            return "转发测量点或停流后统计证据不完整"
        return None
    if not _trial_coverage(series, plan):
        return "测量试次、停流后统计或最终复测不完整"
    rates = tuple(trial.rate for trial in series.trials)
    if plan.frame_loss_curve:
        planned = tuple(plan.load_points or ())
        if (rates != planned[:len(rates)] or len(rates) < 2 or
                any(trial.loss_pct != 0 for trial in series.trials[-2:])):
            return "丢帧曲线缺少连续两个零丢包负载点"
    elif plan.search_kind == "sweep" and rates != tuple(plan.load_points or ()):
        return "实际测量负载点与计划不符"
    elif plan.search_kind == "none" and rates != (plan.rate_max,):
        return "缺少计划固定负载的测量"
    method = plan.entry.method_id
    throughput = method == "rfc2544.throughput"
    if throughput or method in {"rfc2544.frame_loss_rate", "rfc2544.frame_loss_curve"}:
        phase = "吞吐搜索" if throughput else "丢帧测量"
        for trial in series.trials:
            _, gap = _verified_trial_rate(trial.stats, series.frame_size, trial.rate, plan,
                                          plan.duration_sec, phase)
            if gap:
                return gap
        if (not throughput and plan.final_check and series.best_rate is not None
                and series.final_check is not None):
            _, gap = _verified_trial_rate(series.final_check["stats"], series.frame_size,
                                          series.final_check["rate"], plan, plan.final_duration_sec,
                                          "丢帧复测")
            if gap:
                return gap
    if plan.latency_samples:
        if (len(series.latency_samples) != plan.latency_samples
                or any(_confirmed_loss(sample.get("stats", {}), sample.get("stop", {}),
                                       plan, series.frame_size) != sample.get("loss_pct")
                       or not _finite_reading(sample.get("loss_pct"), plan.loss_threshold_pct)
                       or sample.get("rate") != series.best_rate
                       for sample in series.latency_samples)):
            return "时延样本或停流后的统计证据不完整"
    return None


def _tx_duration_matches(duration: Any, expected_duration: float) -> bool:
    tolerance = expected_duration * CURVE_TX_DURATION_REL_TOL
    return (_finite_reading(duration) and duration > 0
            and expected_duration - tolerance <= duration <= expected_duration + tolerance)


def _verified_trial_rate(stats: dict, frame_size: int, configured_rate: float,
                         plan: TestPlan, seconds: float, phase: str,
                         ) -> tuple[float | None, str | None]:
    """Validate the configured working point against every direction's observed load."""
    rows = stats["per_flow"]
    if any(not _tx_duration_matches(row.get("tx_duration_sec"), seconds) for row in rows):
        return None, f"{phase}的仪表分向发送时长缺失或偏离计划 {seconds:g}s"

    units_per_frame = 1.0
    if plan.rate_key == "rate_pct":
        speed = plan.intent.link_speed_bps
        if not speed:
            return None, "缺少已确认的链路速率 link_speed_bps，无法验证配置的负载百分比"
        units_per_frame = 100 * (frame_size + ETHERNET_WIRE_OVERHEAD_BYTES) * 8 / speed
    elif plan.rate_key == "rate_l2_bps":
        units_per_frame = frame_size * 8

    forwarding_rates = []
    for row in rows:
        duration = row["tx_duration_sec"]
        rate_per_frame = units_per_frame / duration
        offered_rate = row["tx_frames"] * rate_per_frame
        # A finite counting window resolves only whole frames.
        tolerance = max(configured_rate * _THROUGHPUT_TX_RATE_REL_TOL, rate_per_frame)
        if (not _finite_reading(offered_rate)
                or (plan.rate_key == "rate_pct" and offered_rate > 100
                    and not math.isclose(offered_rate, 100))
                or abs(configured_rate - offered_rate) > tolerance):
            return None, (f"{phase} {row['tx_port']} → {row['rx_port']} 实测发送速率 "
                          f"{offered_rate:g} {plan.rate_key} 偏离配置 {configured_rate:g}")
        forwarding_rates.append(row["rx_frames"] * rate_per_frame)
    return min(forwarding_rates), None


def _throughput_percentages(stats: dict, frame_size: int, speed: float, expected_duration: float
                            ) -> list[tuple[float, float]]:
    rows = stats.get("per_flow") or []
    wire_bits = (frame_size + ETHERNET_WIRE_OVERHEAD_BYTES) * 8
    percentages = []
    for row in rows:
        duration = row.get("tx_duration_sec")
        if not _tx_duration_matches(duration, expected_duration):
            return []
        rate_denominator = speed * duration
        if not _finite_reading(rate_denominator) or rate_denominator <= 0:
            return []
        factor = 100 * wire_bits / rate_denominator
        tx, rx = factor * row["tx_frames"], factor * row["rx_frames"]
        if not _finite_reading(tx) or tx > 100 and not math.isclose(tx, 100):
            return []
        percentages.append((tx, rx))
    return percentages


def _acceptance(result: RunResult, per_frame: list[FrameVerdict]) -> tuple[str, str]:
    """Acceptance is separate from measurement: method criteria + user limits."""
    acceptance = result.plan.intent.acceptance or {}
    latency_criteria = {
        "latency_avg_us_max": ("latency_avg_us", "各轮各方向平均时延"),
        "latency_max_us_max": ("latency_max_us", "各轮各方向最大时延"),
    }
    if not {"loss_pct_max", "throughput_min_pct", *latency_criteria} & acceptance.keys():
        return ACCEPT_NOT_EVALUATED, "未提供产品验收阈值"
    if not per_frame:
        return ACCEPT_NOT_EVALUATED, "没有任何帧结果"
    issues: list[str] = []
    throughput_evidence = ""
    for criterion, (measurement_key, label) in latency_criteria.items():
        if criterion not in acceptance:
            continue
        if not result.plan.latency_samples:
            return ACCEPT_NOT_EVALUATED, f"{label}仪表读数不完整"
        samples = [sample for series in result.series for sample in series.latency_samples]
        values = [row.get(measurement_key) for sample in samples
                  for row in sample["stats"]["per_flow"]]
        if not values or any(not _finite_reading(value) for value in values):
            return ACCEPT_NOT_EVALUATED, f"{label}仪表读数不完整"
        limit = acceptance[criterion]
        if max(values) > limit:
            issues.append(f"{label}最高值 {max(values):g}us 超过阈值 {limit:g}us")
    loss_max = acceptance.get("loss_pct_max")
    if loss_max is not None:
        if result.plan.search_kind not in {"sweep", "none"} and any(
                series.final_check is None and series.burst_summary is None
                for series in result.series):
            if result.plan.intent.metric not in {"mfr", "frmol"}:
                return ACCEPT_NOT_EVALUATED, "缺少可用于丢包验收的最终复测"
        worst = 0.0
        for series in result.series:
            if series.burst_summary is not None:
                if not series.burst_summary["complete"]:
                    return ACCEPT_NOT_EVALUATED, "独立突发搜索不完整"
                worst = max(worst, *(run.final_check["loss_pct"] for run in series.burst_runs))
            elif series.forwarding is not None:
                index = series.forwarding["selected"]
                if index is None:
                    return ACCEPT_NOT_EVALUATED, "缺少选定的转发速率测量点"
                worst = max(worst, series.forwarding["points"][index]["loss_pct"])
            elif series.final_check is not None and result.plan.search_kind != "sweep":
                worst = max(worst, float(series.final_check["loss_pct"]))
            else:
                for trial in series.trials:
                    worst = max(worst, float(trial.loss_pct))
        if worst > float(loss_max):
            issues.append(f"最差丢包 {worst:g}% 超过验收阈值 {float(loss_max):g}%")
    tput = acceptance.get("throughput_min_pct")
    if tput is not None:
        speed = result.plan.intent.link_speed_bps
        if not speed:
            return ACCEPT_NOT_EVALUATED, "缺少已确认的链路速率 link_speed_bps，无法计算吞吐百分比"
        if (not result.plan.final_check or result.plan.search_kind in {"none", "sweep"}
                or any(item.rate_key != "rate_pct" for item in per_frame)):
            return ACCEPT_NOT_EVALUATED, "throughput_min_pct 缺少适用的百分比吞吐量测量"
        actuals = []
        for series in result.series:
            final = series.final_check or {}
            final_rates = _throughput_percentages(
                final.get("stats", {}), series.frame_size, speed, result.plan.final_duration_sec)
            if series.best_rate is not None and not final_rates:
                return ACCEPT_NOT_EVALUATED, f"{series.frame_size}B 最终复测缺少有效分向吞吐证据"
            if final_rates:
                forwarded = min(rx for _, rx in final_rates)
                if forwarded >= tput or math.isclose(forwarded, tput):
                    actuals.append(f"{series.frame_size}B 最低分向实测转发 {forwarded:g}%")
                    continue
            for trial in series.trials:
                trial_rates = _throughput_percentages(
                    trial.stats, series.frame_size, speed, result.plan.duration_sec)
                if (trial_rates and all(tx >= tput or math.isclose(tx, tput)
                                        for tx, _ in trial_rates)
                        and any(math.isclose(tx, tput) and rx < tput
                                and not math.isclose(rx, tput) for tx, rx in trial_rates)):
                    issues.append(f"{series.frame_size}B 在实测验收负载 {tput:g}% 下未达到转发阈值")
                    break
            else:
                return ACCEPT_NOT_EVALUATED, (
                    f"{series.frame_size}B 缺少达到验收负载 {tput:g}% 的有效分向吞吐证据")
        throughput_evidence = "，" + "；".join(actuals)
    if issues:
        return ACCEPT_FAIL, "；".join(issues)
    return ACCEPT_PASS, "方法判据与需求方验收阈值均满足" + throughput_evidence


def _judge_frame(
    series: FrameSeries, rate_key: str, index: int, *, sweep: bool = False,
    fixed_load: bool = False, latency_samples: int = 0,
) -> FrameVerdict:
    evidence = f"evidence.json:series[{index}].trials[*].stats.per_flow + stop.stopped"
    if not series.stop_confirmed:
        return FrameVerdict(
            frame_size=series.frame_size,
            status=INCONCLUSIVE,
            best_rate=series.best_rate,
            rate_key=rate_key,
            reason="stop 未被观测为 STOPPED（unconfirmed），按契约不得判定通过",
            evidence=evidence,
            trials=len(series.trials),
            stop_confirmed=False,
        )
    fallback = [trial for trial in series.trials
                if getattr(trial, "stats_source", "post_stop")
                == "pre_stop_fallback"]
    if fallback:
        return FrameVerdict(
            frame_size=series.frame_size,
            status=INCONCLUSIVE,
            best_rate=series.best_rate,
            rate_key=rate_key,
            reason="停流后的最终统计读取失败，只剩停流前快照；证据不完整，"
                   "按契约记 INCONCLUSIVE",
            evidence=evidence,
            trials=len(series.trials),
            stop_confirmed=True,
        )
    if series.final_check is not None and not series.final_check.get("passed"):
        return FrameVerdict(
            frame_size=series.frame_size,
            status=INCONCLUSIVE,
            best_rate=series.best_rate,
            rate_key=rate_key,
            reason="最终复测未通过：选定工作点复跑不一致（丢包或统计缺失），"
                   "结果不可复现，按契约记 INCONCLUSIVE",
            evidence=(f"evidence.json:series[{index}].final_check "
                      f"(rate/tx/rx/loss) + stop.stopped"),
            trials=len(series.trials),
            stop_confirmed=True,
        )
    if latency_samples and (len(series.latency_samples) != latency_samples or any(
            sample.get("avg_us") is None for sample in series.latency_samples)):
        return FrameVerdict(
            series.frame_size, INCONCLUSIVE, series.best_rate, rate_key,
            "目标口有效时延样本不足",
            f"evidence.json:series[{index}].latency_samples",
            len(series.trials), True,
        )
    if fixed_load and series.trials:
        trial = series.trials[0]
        return FrameVerdict(
            series.frame_size, PASS if trial.passed else FAIL, trial.rate, rate_key,
            f"固定负载实测最差方向丢包 {trial.loss_pct:g}%",
            evidence, len(series.trials), True,
        )
    if sweep:
        failing = [f"{trial.rate:g}%" for trial in series.trials if not trial.passed]
        if not series.trials:
            reason = "没有采集到任何负载点"
            status = FAIL
            best_rate = None
        elif failing:
            reason = f"以下负载点出现丢包：{', '.join(failing)}"
            status = FAIL
            # Keep the highest passing Oload so §5 and §6 report the same number.
            best_rate = series.best_rate
        else:
            reason = "所有负载点零丢包（转发速率等于提供负载），且 stop=confirmed"
            status = PASS
            best_rate = max(trial.rate for trial in series.trials)
        return FrameVerdict(
            frame_size=series.frame_size,
            status=status,
            best_rate=best_rate,
            rate_key=rate_key,
            reason=reason,
            evidence=evidence,
            trials=len(series.trials),
            stop_confirmed=True,
        )
    if series.best_rate is None:
        reason = ("未发现达到试验判据的突发帧数"
                  if rate_key == "burst" else
                  "未发现达到试验丢包判据的速率")
        return FrameVerdict(
            frame_size=series.frame_size,
            status=FAIL,
            best_rate=None,
            rate_key=rate_key,
            reason=reason,
            evidence=evidence,
            trials=len(series.trials),
            stop_confirmed=True,
        )
    reason = ("存在零丢包突发点，且 stop=confirmed"
              if rate_key == "burst" else "存在零丢包工作点，且 stop=confirmed")
    return FrameVerdict(
        frame_size=series.frame_size,
        status=PASS,
        best_rate=series.best_rate,
        rate_key=rate_key,
        reason=reason,
        evidence=evidence,
        trials=len(series.trials),
        stop_confirmed=True,
    )


def _summary(status: str, result: RunResult, per_frame: list[FrameVerdict]) -> str:
    entry = result.plan.entry
    rates = "；".join(f"{item.frame_size}B: {item.reason}" for item in per_frame) \
        if result.plan.frame_loss_curve or result.plan.burst_repetitions > 1 else "；".join(
        f"{item.frame_size}B: "
        + (item.reason if entry.method_id == "rfc2544.throughput" and item.status == INCONCLUSIVE
           else
           "未达标" if item.best_rate is None else
           f"{item.best_rate:g} 帧" if item.rate_key == "burst" else
           f"{item.best_rate:g}% 负载" if item.rate_key == "load_pct" else
           f"{item.best_rate:g} {item.rate_key}")
        for item in per_frame
    )
    return (f"{status} — {entry.method_id}（{entry.title}）；"
            f"机箱 {result.plan.intent.chassis}；"
            f"后端 {result.env.get('backend') or result.mode}；{rates}")
