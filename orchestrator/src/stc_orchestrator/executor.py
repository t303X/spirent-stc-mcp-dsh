"""Execute a resolved plan against the thin MCP tools and collect raw evidence."""
from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from statistics import fmean, pstdev
from typing import Any

from .mcp_client import McpClientError, McpStdioClient
from .planner import CURVE_DRAIN_SEC, CURVE_RESTABILIZE_SEC, TestPlan
from .search import Trial, make_search

DEFAULT_DRAIN_MARGIN_SEC = 0.3
CURVE_TX_DURATION_REL_TOL = 0.02
STOP_MANUAL_STEPS = ["在 TestCenter GUI 停流并逐一确认 Generator.State=STOPPED，再释放端口"]


@dataclass
class TrialEvidence:
    """Everything the server returned for one rate trial."""

    rate: float
    passed: bool
    loss_pct: float
    apply: dict[str, Any]
    start: dict[str, Any]
    stats: dict[str, Any]
    stop: dict[str, Any]
    stats_before_stop: dict[str, Any] | None = None
    stats_source: str = "post_stop"
    wait_sec: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rate": self.rate,
            "passed": self.passed,
            "loss_pct": self.loss_pct,
            "apply": self.apply,
            "start": self.start,
            "stats": self.stats,
            "stats_before_stop": self.stats_before_stop,
            "stats_source": self.stats_source,
            "wait_sec": self.wait_sec,
            "stop": self.stop,
        }


@dataclass
class FrameSeries:
    """All trials for one frame size plus the resulting best rate."""

    frame_size: int
    best_rate: float | None
    stop_confirmed: bool
    trials: list[TrialEvidence] = field(default_factory=list)
    latency_samples: list[dict[str, Any]] = field(default_factory=list)
    final_check: dict[str, Any] | None = None
    note: str = ""
    forwarding: dict[str, Any] | None = None
    curve: dict[str, Any] | None = None
    burst_runs: list[FrameSeries] = field(default_factory=list)
    burst_summary: dict[str, Any] | None = None
    burst_outcome: str | None = None
    latency_summary: list[dict[str, Any]] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        if self.curve is not None:
            return self.stop_confirmed and self.curve["complete"]
        if self.burst_summary is not None:
            return self.stop_confirmed and self.burst_summary["complete"]
        if self.best_rate is None or not self.stop_confirmed:
            return False
        if self.final_check is not None and not self.final_check.get("passed"):
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_size": self.frame_size,
            "best_rate": self.best_rate,
            "stop_confirmed": self.stop_confirmed,
            "note": self.note,
            "trials": [
                {**trial.to_dict(), "loss_pct": None}
                if self.curve is not None and index >= self.curve["valid_points"]
                else trial.to_dict()
                for index, trial in enumerate(self.trials)
            ],
            "latency_samples": list(self.latency_samples),
            "final_check": dict(self.final_check) if self.final_check else None,
            "forwarding": self.forwarding,
            **({"curve": dict(self.curve)} if self.curve is not None else {}),
            **({"burst_outcome": self.burst_outcome} if self.burst_outcome else {}),
            **({"burst_runs": [run.to_dict() for run in self.burst_runs],
                "burst_summary": self.burst_summary} if self.burst_summary is not None else {}),
            **({"latency_summary": self.latency_summary} if self.latency_summary else {}),
        }


@dataclass
class RunResult:
    """One orchestration run: plan, raw tool envelopes and collected series."""

    plan: TestPlan
    mode: str
    env: dict[str, Any]
    discover: dict[str, Any]
    reserve: dict[str, Any]
    series: list[FrameSeries]
    errors: list[dict[str, Any]]
    started_at: str
    finished_at: str
    reservation_id: str | None = None
    released: bool = False
    cancelled: bool = False
    aborted: bool = False
    warmup: dict[str, Any] | None = None
    learning_trials: list[dict[str, Any]] = field(default_factory=list)
    panic: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "method_id": self.plan.entry.method_id,
            "title": self.plan.entry.title,
            "mode": self.mode,
            "intent": self.plan.intent.to_dict(),
            "plan": {
                "frame_sizes": list(self.plan.frame_sizes),
                "duration_sec": self.plan.duration_sec,
                "final_duration_sec": self.plan.final_duration_sec,
                "rate_key": self.plan.rate_key,
                "rate_min": self.plan.rate_min,
                "rate_max": self.plan.rate_max,
                "tolerance_pct": self.plan.tolerance_pct,
                "max_rounds": self.plan.max_rounds,
                "search_kind": self.plan.search_kind,
                "loss_threshold_pct": self.plan.loss_threshold_pct,
                "latency_samples": self.plan.latency_samples,
                "search_variable": self.plan.search_variable,
                "burst_min": self.plan.burst_min,
                "burst_max": self.plan.burst_max,
                **({"burst_repetitions": self.plan.burst_repetitions}
                   if self.plan.search_variable == "burst" else {}),
                "mfr_step_fps": self.plan.intent.mfr_step_fps,
                "mol_fps": self.plan.intent.mol_fps,
                "bidirectional": self.plan.bidirectional,
                "load_points": (list(self.plan.load_points)
                                if self.plan.load_points else None),
            },
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "released": self.released,
            "reservation_id": self.reservation_id,
            "cancelled": self.cancelled,
            "aborted": self.aborted,
            "warmup": dict(self.warmup) if self.warmup else None,
            "learning_trials": list(self.learning_trials),
            "panic": self.panic,
            "env": self.env,
            "discover": self.discover,
            "reserve": self.reserve,
            "series": [item.to_dict() for item in self.series],
            "errors": self.errors,
        }


class Executor:
    """Drive discover → reserve → (apply → start → stop → final stats)* → release."""

    def __init__(
        self,
        client: McpStdioClient,
        *,
        mode: str = "fake",
        drain_margin_sec: float = DEFAULT_DRAIN_MARGIN_SEC,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        cancel_event: Any = None,
    ):
        self.client = client
        self.mode = mode
        self.drain_margin_sec = drain_margin_sec
        self._sleep = sleep
        self._cancel_event = cancel_event
        self._panic_result: dict[str, Any] | None = None

    def _cancel_requested(self) -> bool:
        return bool(self._cancel_event is not None and self._cancel_event.is_set())

    async def _wait_trial(self, duration: float) -> None:
        """Wait through the trial unless the background stop event is set."""
        if isinstance(self._cancel_event, asyncio.Event) and self._sleep is asyncio.sleep:
            try:
                await asyncio.wait_for(self._cancel_event.wait(), duration)
            except asyncio.TimeoutError:
                pass
        elif not self._cancel_requested():
            await self._sleep(duration)

    async def run(self, plan: TestPlan) -> RunResult:
        """Run the plan and release the reservation after confirmed stop."""
        self._panic_result = None
        started_at = _now_iso()
        errors: list[dict[str, Any]] = []
        series: list[FrameSeries] = []
        env: dict[str, Any] = {}
        discover: dict[str, Any] = {}
        reserve: dict[str, Any] = {}
        reservation_id: str | None = None
        released = False
        session_id = ""
        try:
            if (self.mode == "native" and "throughput_min_pct" in (plan.intent.acceptance or {})
                    and plan.intent.link_speed_bps is None):
                raise McpClientError(
                    "链路速率缺失。请确认实际端口速率 link_speed_bps 并重新 prepare。",
                    envelope={"error": {"code": "E_INTAKE_INCOMPLETE"}},
                )
            env = await self.client.call("stc_env")
            if self.mode == "native" and env.get("backend") != "native":
                raise McpClientError(
                    "MCP 服务未确认使用 native 后端，已停止运行。",
                    envelope={"error": {"code": "E_BACKEND_UNCONFIRMED"}}, tool="stc_env",
                )
            verified_ops = env.get("native_verified_ops")
            if not isinstance(verified_ops, (list, tuple)):
                verified_ops = ()
            if self.mode == "native" and "directional_stats" not in verified_ops:
                raise McpClientError(
                    "缺少实机目的口流计数及硬件计时验证，"
                    "请先运行 verify_native.py --tx … --rx … --directional",
                    envelope={"error": {"code": "E_NOT_IMPLEMENTED"}}, tool="stc_env",
                )
            if (self.mode == "native" and plan.bidirectional and plan.search_variable == "burst"
                    and "directional_burst" not in verified_ops):
                raise McpClientError(
                    "缺少双向突发验证，请先运行 verify_native.py --directional",
                    envelope={"error": {"code": "E_NOT_IMPLEMENTED"}}, tool="stc_env",
                )
            discover = await self.client.call("stc_discover", chassis=plan.intent.chassis)
            session_id = str(discover["session_id"])
            reserve = await self.client.call(
                "stc_reserve", session_id=session_id, ports=list(plan.ports),
                action="reserve")
            reservation_id = str(reserve.get("reservation_id") or "") or None
        except McpClientError as exc:
            # No session means nothing to clean up; still return evidence, not a crash.
            errors.append(_error("setup", exc))
            return RunResult(
                plan=plan, mode=self.mode, env=env, discover=discover,
                reserve=reserve, series=series, errors=errors,
                started_at=started_at, finished_at=_now_iso(),
                reservation_id=reservation_id, released=released)
        try:
            cancelled = False
            aborted = False
            learning_trials: list[dict[str, Any]] = []
            for frame_size in plan.frame_sizes:
                if series and plan.frame_loss_curve and not self._cancel_requested():
                    await self._wait_trial(CURVE_RESTABILIZE_SEC)
                if self._cancel_requested():
                    break
                if (plan.warmup_sec > 0 and plan.intent.metric not in {"mfr", "frmol"}
                        and not plan.frame_loss_curve and plan.burst_repetitions == 1):
                    warmup = await self._warmup(plan, session_id, frame_size, errors)
                    learning_trials.append(warmup)
                    if warmup.get("stop_confirmed") is False:
                        aborted = True
                    if aborted or warmup.get("error") or self._cancel_requested():
                        break
                if plan.intent.metric in {"mfr", "frmol"}:
                    frame = await self._run_forwarding_metric(
                        plan, session_id, frame_size, errors, learning_trials)
                elif plan.burst_repetitions > 1:
                    frame = await self._repeat_burst(
                        plan, session_id, frame_size, errors, learning_trials)
                else:
                    frame = await self._run_frame(
                        plan, session_id, frame_size, errors, learning_trials=learning_trials)
                series.append(frame)
                if self._panic_result is not None:
                    aborted = not frame.stop_confirmed
                    break
                if not series[-1].stop_confirmed:
                    # Stop is unconfirmed: continuing would stack traffic on a
                    # generator whose state we cannot observe. End the run.
                    aborted = True
                    break
                if errors or (frame.burst_summary
                              and frame.burst_summary["interrupted"]):
                    break
        finally:
            if aborted and self._panic_result is None and not any(
                    error["stage"] == "panic" for error in errors):
                await self._emergency(session_id, errors)
            cancelled = self._cancel_requested()
            try:
                if not aborted:
                    await self.client.call(
                        "stc_reserve", session_id=session_id,
                        ports=list(plan.ports), action="release")
                    released = True
            except McpClientError as exc:
                errors.append(_error("release", exc))
                aborted = not await self._emergency(session_id, errors)
        return RunResult(
            plan=plan,
            mode=self.mode,
            env=env,
            discover=discover,
            reserve=reserve,
            series=series,
            errors=errors,
            started_at=started_at,
            finished_at=_now_iso(),
            reservation_id=reservation_id,
            released=released,
            cancelled=cancelled,
            aborted=aborted,
            warmup=learning_trials[0] if learning_trials else None,
            learning_trials=learning_trials,
            panic=self._panic_result,
        )

    async def _warmup(
        self,
        plan: TestPlan,
        session_id: str,
        frame_size: int,
        errors: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Send reverse broadcast frames sourced from the measurement destination MAC."""
        flows = []
        sources = [(plan.intent.rx_ports[0], plan.intent.tx_port, plan.intent.dst_mac)]
        if plan.bidirectional:
            sources.append((plan.intent.tx_port, plan.intent.rx_ports[0], plan.intent.src_mac))
        learning_rate = ({"rate_fps": 100.0} if plan.intent.metric in {"mfr", "frmol"}
                         else {plan.rate_key: plan.rate_min})
        for tx, rx, mac in sources:
            flow = {"name": f"learning-{len(flows) + 1}", "tx_port": tx, "rx_ports": [rx],
                    "frame_size_bytes": frame_size, **learning_rate,
                    "dst_mac": "FF:FF:FF:FF:FF:FF"}
            if mac:
                flow["src_mac"] = mac
            if plan.intent.vlan_id is not None:
                flow["vlan_id"] = plan.intent.vlan_id
            flows.append(flow)
        result: dict[str, Any] = {
            "frame_size": frame_size,
            "flow": flows[0],
            "flows": flows,
            "rate": next(iter(learning_rate.values())),
            "duration_sec": plan.warmup_sec,
            "stop_confirmed": True,
        }
        if self._cancel_requested():
            return result
        try:
            applied = await self.client.call(
                "stc_apply", session_id=session_id, flows=flows)
            traffic_id = str(applied["traffic_id"])
            if self._cancel_requested():
                return result
            started = await self.client.call(
                "stc_start", traffic_id=traffic_id,
                duration_sec=plan.warmup_sec)
            await self._wait_trial(plan.warmup_sec + self.drain_margin_sec)
            stop = await self.client.call("stc_stop", traffic_id=traffic_id)
            stats = (await self.client.call("stc_stats", traffic_id=traffic_id)
                     if stop.get("stopped") == "confirmed" else {})
        except McpClientError as exc:
            errors.append(_error("warmup", exc))
            stopped = await self._emergency(session_id, errors)
            result.update({"stop_confirmed": stopped, "error": True})
            return result
        result.update({
            "apply": applied, "start": started,
            "stats": stats, "stop": stop,
        })
        if stop.get("stopped") != "confirmed":
            result["stop_confirmed"] = False
            errors.append({
                "stage": "warmup",
                "tool": "stc_stop",
                "code": "E_STOP_UNCONFIRMED",
                "message": "预热流量停流未被观测为 STOPPED，整次运行终止",
                "manual_steps": stop.get("manual_steps", []),
            })
        elif not self._cancel_requested() and (
                _as_int(stats.get("tx_frames")) <= 0 or
                (plan.bidirectional and not _checked_rows(stats, flows))):
            errors.append({"stage": "warmup", "code": "E_LEARNING_NO_TX",
                           "message": "反向学习流量没有发送帧"})
            result["error"] = True
        return result

    async def _repeat_burst(
        self, plan: TestPlan, session_id: str, frame_size: int,
        errors: list[dict[str, Any]], learning_trials: list[dict[str, Any]],
    ) -> FrameSeries:
        """Run and retain independent searches at one frame size."""
        runs: list[FrameSeries] = []
        stop_confirmed = True
        interrupted = False
        for index in range(1, plan.burst_repetitions + 1):
            if self._cancel_requested():
                interrupted = True
                break
            if plan.warmup_sec:
                warmup = await self._warmup(plan, session_id, frame_size, errors)
                warmup["burst_repetition"] = index
                learning_trials.append(warmup)
                stop_confirmed = warmup["stop_confirmed"]
                if not stop_confirmed or warmup.get("error") or self._cancel_requested():
                    interrupted = True
                    break
            run = await self._run_frame(plan, session_id, frame_size, errors)
            runs.append(run)
            stop_confirmed = run.stop_confirmed
            if run.burst_outcome in {"cancelled", "invalid_evidence", "recheck_failed"}:
                interrupted = True
                break

        valid = [int(run.best_rate) for run in runs
                 if run.burst_outcome == "converged" and run.best_rate is not None]
        completed = sum(run.burst_outcome in {
            "converged", "upper_bound", "budget_exhausted", "no_zero_loss",
        } for run in runs)
        return FrameSeries(
            frame_size=frame_size, best_rate=None, stop_confirmed=stop_confirmed, burst_runs=runs,
            burst_summary={
                "planned": plan.burst_repetitions, "completed": completed, "valid": len(valid),
                "upper_bound": sum(run.burst_outcome == "upper_bound" for run in runs),
                "budget_exhausted": sum(run.burst_outcome == "budget_exhausted" for run in runs),
                "interrupted": interrupted, "complete": len(valid) == plan.burst_repetitions,
                "statistics": _summary_statistics(valid) if valid else None,
            },
        )

    async def _run_frame(
        self,
        plan: TestPlan,
        session_id: str,
        frame_size: int,
        errors: list[dict[str, Any]],
        learning_trials: list[dict[str, Any]] | None = None,
        *,
        learning: list[dict[str, Any]] | None = None,
    ) -> FrameSeries:
        if plan.search_kind == "sweep":
            return await self._run_frame_sweep(
                plan, session_id, frame_size, errors, learning_trials=learning_trials)
        burst_mode = plan.search_variable == "burst"
        search = make_search(
            plan.search_kind,
            low=plan.burst_min if burst_mode else plan.rate_min,
            high=plan.burst_max if burst_mode else plan.rate_max,
            tolerance_pct=0.0 if burst_mode else plan.tolerance_pct,
            max_rounds=plan.max_rounds,
            step_pct=plan.step_pct,
            min_span=1.0 if burst_mode else 0.0,
        )
        trials: list[TrialEvidence] = []
        tried: set[float] = set()
        stop_confirmed = True
        while not search.done:
            if self._cancel_requested():
                break
            error_count = len(errors)
            if learning is not None:
                warmup = await self._warmup(plan, session_id, frame_size, errors)
                learning.append(warmup)
                stop_confirmed = warmup["stop_confirmed"]
                if not stop_confirmed or warmup.get("error") or self._cancel_requested():
                    break
            proposed = search.propose()
            if burst_mode:
                rate = float(math.floor(proposed))
                burst_size: int | None = int(rate)
                flow_rate = plan.rate_min
                if rate in tried:
                    break
                tried.add(rate)
            else:
                rate = proposed
                burst_size = None
                flow_rate = proposed
            flows = plan.flows_at(frame_size, flow_rate)
            try:
                applied = await self.client.call(
                    "stc_apply", session_id=session_id, flows=flows)
                traffic_id = str(applied["traffic_id"])
            except McpClientError as exc:
                errors.append(_error("apply", exc, frame_size=frame_size, rate=rate))
                stop_confirmed = await self._emergency(session_id, errors)
                break
            if self._cancel_requested():
                break
            try:
                capture = plan.intent.capture_ports
                started = await self.client.call(
                    "stc_start", traffic_id=traffic_id,
                    duration_sec=plan.duration_sec,
                    capture_ports=list(capture) if capture else None,
                    **({"burst_size": burst_size} if burst_size else {}))
                wait_sec = plan.duration_sec + self.drain_margin_sec
                await self._wait_trial(wait_sec)
                stats_source = "pre_stop"
                stats_before_stop = await self.client.call(
                    "stc_stats", traffic_id=traffic_id)
                stop = await self.client.call("stc_stop", traffic_id=traffic_id)
                stats = stats_before_stop
                if stop.get("stopped") == "confirmed":
                    try:
                        stats = await self.client.call(
                            "stc_stats", traffic_id=traffic_id)
                        stats_source = "post_stop"
                    except McpClientError as exc:
                        errors.append(_error(
                            "stats-final", exc, frame_size=frame_size, rate=rate))
                        stats_source = "pre_stop_fallback"
            except McpClientError as exc:
                errors.append(_error("trial", exc, frame_size=frame_size, rate=rate))
                stop_confirmed = await self._emergency(session_id, errors)
                break

            if stop.get("stopped") != "confirmed":
                stop_confirmed = False
                errors.append({
                    "stage": "stop",
                    "tool": "stc_stop",
                    "code": "E_STOP_UNCONFIRMED",
                    "frame_size": frame_size,
                    "rate": rate,
                    "message": "Generator.State 未被观测为 STOPPED，本帧结果不可用于 PASS",
                    "manual_steps": stop.get("manual_steps", []),
                })
            passed, loss_pct = (self._judge_stats(stats, plan, frame_size, rate, errors)
                                if stats_source == "post_stop" else (False, 0.0))
            search.record(Trial(rate=rate, passed=passed, loss_pct=loss_pct))
            trials.append(TrialEvidence(
                rate=rate,
                passed=passed,
                loss_pct=loss_pct,
                apply=applied,
                start=started,
                stats=stats,
                stop=stop,
                stats_before_stop=stats_before_stop,
                stats_source=stats_source,
                wait_sec=wait_sec,
            ))
            if not stop_confirmed or len(errors) != error_count:
                break
        final_check: dict[str, Any] | None = None
        if (plan.final_check and search.best_rate is not None and stop_confirmed
                and self._panic_result is None and not errors
                and not self._cancel_requested()):
            final_check = await self._final_recheck(
                plan, session_id, frame_size,
                plan.rate_min if burst_mode else search.best_rate,
                errors,
                burst_size=(int(search.best_rate) if burst_mode else None),
                rate_label=search.best_rate)
            if final_check.get("stop_confirmed") is False:
                stop_confirmed = False
        latency_samples: list[dict[str, Any]] = []
        if (not burst_mode and plan.latency_samples and self._panic_result is None
                and search.best_rate is not None and stop_confirmed and not errors
                and not self._cancel_requested()
                and (final_check is None or final_check.get("passed"))):
            latency_samples, latency_stop = await self._sample_latency(
                plan, session_id, frame_size, search.best_rate,
                plan.latency_samples, errors)
            if not latency_stop:
                stop_confirmed = False
        note = "" if stop_confirmed else "stop 未确认，禁止据此判定 PASS"
        if final_check is not None and not final_check.get("passed"):
            note = (note + "；" if note else "") + \
                "最终复测未通过：选定工作点复跑不一致，结果不可复现"
        best_rate = search.best_rate
        burst_outcome = None
        if plan.search_kind == "binary" and trials and not burst_mode:
            passing = [trial.rate for trial in trials if trial.passed]
            failing = [trial.rate for trial in trials if not trial.passed]
            if passing and not failing:
                reason = "达到配置的负载上限"
            elif passing and min(failing) - max(passing) <= max(
                    max(passing) * plan.tolerance_pct / 100, 1e-9):
                reason = "达到搜索分辨率"
            elif not passing and not errors and min(failing) == plan.rate_min:
                reason = "实测负载下界未达到判据，未发现工作点"
            elif len(trials) >= plan.max_rounds:
                reason = "达到轮次上限；只报告验证过的工作点"
            else:
                reason = "搜索提前停止"
            note = "；".join(filter(None, (note, reason)))
        if burst_mode:
            passing = [trial.rate for trial in trials if trial.passed]
            failing = [trial.rate for trial in trials if not trial.passed]
            if failing:
                limit = min(failing)
                passing = [rate for rate in passing if rate < limit]
            best_rate = max(passing) if passing else None
            if best_rate is not None and best_rate == plan.burst_max and not failing:
                note = f"达到方法卡上限 {plan.burst_max} 帧，真实上限可能更高"
                if not stop_confirmed:
                    note += "；stop 未确认，禁止据此判定 PASS"
            if self._cancel_requested():
                burst_outcome = "cancelled"
            elif not stop_confirmed or errors:
                burst_outcome = "invalid_evidence"
            elif plan.final_check and (best_rate is not None and (
                    final_check is None or not final_check.get("passed"))):
                burst_outcome = "recheck_failed"
            elif best_rate == plan.burst_max and not failing:
                burst_outcome = "upper_bound"
            elif best_rate is not None and failing and min(failing) - best_rate == 1:
                burst_outcome = "converged"
            elif best_rate is None and plan.burst_min in failing:
                burst_outcome = "no_zero_loss"
            else:
                burst_outcome = "budget_exhausted"
                if best_rate is not None:
                    note = "轮次预算用尽，只报告最高已验证工作点"
        return FrameSeries(
            frame_size=frame_size,
            best_rate=best_rate,
            stop_confirmed=stop_confirmed,
            trials=trials,
            latency_samples=latency_samples,
            final_check=final_check,
            note=note,
            burst_outcome=burst_outcome,
            latency_summary=_latency_summary(latency_samples, plan, frame_size)
            if plan.latency_samples else [],
        )

    async def _final_recheck(
        self,
        plan: TestPlan,
        session_id: str,
        frame_size: int,
        rate: float,
        errors: list[dict[str, Any]],
        *,
        burst_size: int | None = None,
        rate_label: float | None = None,
        capture: bool = False,
    ) -> dict[str, Any]:
        """Re-run the selected working point once to check reproducibility."""
        # Fake smoke runs need not spend a minute per frame to validate the chain.
        duration = (min(plan.final_duration_sec, plan.duration_sec)
                    if self.mode == "fake" else plan.final_duration_sec)
        flows = plan.flows_at(frame_size, rate)
        result: dict[str, Any] = {
            "rate": rate_label if rate_label is not None else rate,
            "passed": False,
            "duration_sec": duration,
            "stop_confirmed": True,
        }
        try:
            applied = await self.client.call(
                "stc_apply", session_id=session_id, flows=flows)
            traffic_id = str(applied["traffic_id"])
            if self._cancel_requested():
                return result
            started = await self.client.call(
                "stc_start", traffic_id=traffic_id,
                duration_sec=duration,
                **({"capture_ports": list(plan.intent.capture_ports)}
                   if capture and plan.intent.capture_ports else {}),
                **({"burst_size": burst_size} if burst_size else {}))
            wait_sec = duration + self.drain_margin_sec
            await self._wait_trial(wait_sec)
            stats_before_stop = ({}
                                 if self._cancel_requested() else await self.client.call(
                                     "stc_stats", traffic_id=traffic_id))
            stop = await self.client.call("stc_stop", traffic_id=traffic_id)
            stats = stats_before_stop
            stats_source = "pre_stop"
            if stop.get("stopped") == "confirmed":
                try:
                    stats = await self.client.call(
                        "stc_stats", traffic_id=traffic_id)
                    stats_source = "post_stop"
                except McpClientError as exc:
                    errors.append(_error(
                        "stats-final", exc, frame_size=frame_size, rate=rate))
                    stats_source = "pre_stop_fallback"
        except McpClientError as exc:
            errors.append(_error(
                "final-recheck", exc, frame_size=frame_size, rate=rate))
            result["stop_confirmed"] = await self._emergency(session_id, errors)
            result["error"] = True
            return result
        result.update({
            "apply": applied,
            "start": started,
            "stats": stats,
            "stats_before_stop": stats_before_stop,
            "stop": stop,
            "stats_source": stats_source,
            "wait_sec": wait_sec,
        })
        if stop.get("stopped") != "confirmed":
            result["stop_confirmed"] = False
            result["passed"] = False
            errors.append({
                "stage": "final-recheck",
                "tool": "stc_stop",
                "code": "E_STOP_UNCONFIRMED",
                "frame_size": frame_size,
                "rate": rate,
                "message": "最终复测的 Generator.State 未被观测为 STOPPED，"
                           "本次运行结果不可用于 PASS",
                "manual_steps": stop.get("manual_steps", []),
            })
            return result
        judge_rate = rate_label if burst_size else rate
        passed, loss_pct = (self._judge_stats(stats, plan, frame_size, judge_rate, errors)
                            if stats_source == "post_stop" else (False, 0.0))
        result.update({"passed": passed, "loss_pct": loss_pct})
        return result

    def _judge_stats(
        self,
        stats: dict[str, Any],
        plan: TestPlan,
        frame_size: int,
        rate: float,
        errors: list[dict[str, Any]],
    ) -> tuple[bool, float]:
        """Check confirmed counters for the planned receiving path(s)."""
        rows, code, message = check_stats(stats, plan, frame_size)
        if rows is None:
            errors.append({"stage": "stats", "tool": "stc_stats", "code": code,
                           "frame_size": frame_size, "rate": rate, "message": message})
            return False, 0.0

        loss_pct = max(100 * row["loss_frames"] / row["tx_frames"] for row in rows)
        passed = loss_pct <= plan.loss_threshold_pct
        if plan.search_variable != "burst":
            return passed, loss_pct
        expected_tx = int(rate) * (2 if plan.bidirectional else 1)
        tx_frames = stats["tx_frames"]
        burst_totals_ok = all(row["tx_frames"] == int(rate) for row in rows)
        if not burst_totals_ok:
            errors.append({
                "stage": "stats",
                "tool": "stc_stats",
                "code": "E_STATS_BURST_MISMATCH",
                "frame_size": frame_size,
                "rate": rate,
                "expected": expected_tx,
                "actual": tx_frames,
                "message": f"请求突发 {int(rate)} 帧但统计 "
                           f"tx_frames={tx_frames} 或分向突发计数不匹配，本帧结果不可用于 PASS",
            })
            passed = False
        return passed, loss_pct

    async def _run_frame_sweep(
        self,
        plan: TestPlan,
        session_id: str,
        frame_size: int,
        errors: list[dict[str, Any]],
        learning_trials: list[dict[str, Any]] | None = None,
    ) -> FrameSeries:
        """Run explicit load points in method order, with early termination for a loss curve."""
        trials: list[TrialEvidence] = []
        stop_confirmed = True
        best_rate: float | None = None
        zero_streak = valid_points = 0
        curve_reason = "load_points_exhausted"
        wait_sec = plan.duration_sec + (
            CURVE_DRAIN_SEC if plan.frame_loss_curve else self.drain_margin_sec)
        for load in plan.load_points or ():
            if plan.frame_loss_curve and trials and not self._cancel_requested():
                await self._wait_trial(CURVE_RESTABILIZE_SEC)
            if self._cancel_requested():
                break
            if plan.frame_loss_curve and plan.warmup_sec > 0:
                warmup = await self._warmup(plan, session_id, frame_size, errors)
                warmup["measurement_load_pct"] = load
                if learning_trials is not None:
                    learning_trials.append(warmup)
                stop_confirmed = warmup["stop_confirmed"]
                if not stop_confirmed or warmup.get("error") or self._cancel_requested():
                    break
                await self._wait_trial(CURVE_DRAIN_SEC)
                if self._cancel_requested():
                    break
            error_count = len(errors)
            flows = plan.flows_at(frame_size, load)
            try:
                applied = await self.client.call(
                    "stc_apply", session_id=session_id, flows=flows)
                if plan.frame_loss_curve and not applied.get("traffic_id"):
                    errors.append({
                        "stage": "apply", "tool": "stc_apply", "code": "E_APPLY_UNCONFIRMED",
                        "frame_size": frame_size, "rate": load,
                        "message": "下发回执缺少流量标识",
                    })
                    stop_confirmed = await self._emergency(session_id, errors)
                    break
                traffic_id = str(applied["traffic_id"])
                if self._cancel_requested():
                    break
            except McpClientError as exc:
                errors.append(_error("apply", exc, frame_size=frame_size, rate=load))
                stop_confirmed = await self._emergency(session_id, errors)
                break
            try:
                started = await self.client.call(
                    "stc_start", traffic_id=traffic_id,
                    duration_sec=plan.duration_sec,
                    capture_ports=(list(plan.intent.capture_ports)
                                   if plan.intent.capture_ports else None))
                await self._wait_trial(wait_sec)
                stats_source = "pre_stop"
                stats_before_stop = await self.client.call(
                    "stc_stats", traffic_id=traffic_id)
                stop = await self.client.call("stc_stop", traffic_id=traffic_id)
                stats = stats_before_stop
                if stop.get("stopped") == "confirmed":
                    try:
                        stats = await self.client.call(
                            "stc_stats", traffic_id=traffic_id)
                        stats_source = "post_stop"
                    except McpClientError as exc:
                        errors.append(_error(
                            "stats-final", exc, frame_size=frame_size, rate=load))
                        stats_source = "pre_stop_fallback"
            except McpClientError as exc:
                errors.append(_error("trial", exc, frame_size=frame_size, rate=load))
                stop_confirmed = await self._emergency(session_id, errors)
                break
            if stop.get("stopped") != "confirmed" or (
                    plan.frame_loss_curve and stop.get("traffic_id") != traffic_id):
                stop_confirmed = False
                errors.append({
                    "stage": "stop",
                    "tool": "stc_stop",
                    "code": "E_STOP_UNCONFIRMED",
                    "frame_size": frame_size,
                    "rate": load,
                    "message": "Generator.State 未被观测为 STOPPED，本帧结果不可用于 PASS",
                    "manual_steps": stop.get("manual_steps", []),
                })
            judgement_ready = stats_source == "post_stop"
            if plan.frame_loss_curve:
                judgement_ready = (judgement_ready and stop_confirmed
                                   and not self._cancel_requested())
                if judgement_ready and (
                        started.get("traffic_id") != traffic_id
                        or started.get("status") != "RUNNING"
                        or started.get("duration_sec") != plan.duration_sec
                        or stats.get("traffic_id") != traffic_id):
                    judgement_ready = False
                    errors.append({
                        "stage": "trial", "code": "E_TRIAL_RECEIPT",
                        "frame_size": frame_size, "rate": load,
                        "message": "启流及最终统计回执未确认本轮流量标识、状态及试验时长",
                    })
            passed, loss_pct = (self._judge_stats(stats, plan, frame_size, load, errors)
                                if judgement_ready else (False, 0.0))
            if plan.frame_loss_curve and judgement_ready and len(errors) == error_count:
                measured = [row.get("tx_duration_sec") for row in stats["per_flow"]]
                if not all(_finite_numeric(elapsed) and elapsed > 0 and
                           math.isclose(elapsed, plan.duration_sec,
                                        rel_tol=CURVE_TX_DURATION_REL_TOL)
                           for elapsed in measured):
                    passed = False
                    errors.append({
                        "stage": "stats", "tool": "stc_stats", "code": "E_TRIAL_DURATION",
                        "frame_size": frame_size, "rate": load, "observed": measured,
                        "message": "仪表分向发送时长缺失或与本轮计划时长不符（容差约 2%）",
                    })
            trials.append(TrialEvidence(
                rate=load,
                passed=passed,
                loss_pct=loss_pct,
                apply=applied,
                start=started,
                stats=stats,
                stop=stop,
                stats_before_stop=stats_before_stop,
                stats_source=stats_source,
                wait_sec=wait_sec if plan.frame_loss_curve else None,
            ))
            if not plan.frame_loss_curve and passed:
                best_rate = load
            if not stop_confirmed or len(errors) != error_count or (
                    plan.frame_loss_curve and self._cancel_requested()):
                break
            if plan.frame_loss_curve:
                valid_points += 1
                zero_streak = zero_streak + 1 if loss_pct == 0 else 0
                if zero_streak == 2:
                    curve_reason = "two_consecutive_zero_loss"
                    break
        final_check: dict[str, Any] | None = None
        if (plan.final_check and best_rate is not None and stop_confirmed
                and self._panic_result is None and not errors
                and not self._cancel_requested()):
            final_check = await self._final_recheck(
                plan, session_id, frame_size, best_rate, errors)
            if final_check.get("stop_confirmed") is False:
                stop_confirmed = False
        note = "" if stop_confirmed else "stop 未确认，禁止据此判定 PASS"
        if final_check is not None and not final_check.get("passed"):
            note = (note + "；" if note else "") + \
                "最终复测未通过：最高零丢包负载复跑不一致，结果不可复现"
        curve = None
        if plan.frame_loss_curve:
            if not stop_confirmed:
                curve_reason = "stop_unconfirmed"
            elif self._cancel_requested():
                curve_reason = "cancelled"
            elif errors:
                curve_reason = "invalid_evidence"
            curve = {
                "complete": curve_reason == "two_consecutive_zero_loss",
                "reason": curve_reason,
                "valid_points": valid_points,
                "consecutive_zero_loss": zero_streak,
            }
        return FrameSeries(
            frame_size=frame_size,
            best_rate=best_rate,
            stop_confirmed=stop_confirmed,
            trials=trials,
            final_check=final_check,
            note=note,
            curve=curve,
        )

    async def _run_forwarding_metric(
        self, plan: TestPlan, session_id: str, frame_size: int,
        errors: list[dict[str, Any]], learning: list[dict[str, Any]],
    ) -> FrameSeries:
        """Measure FR at MOL or select the peak from a complete MFR scan."""
        metric = plan.intent.metric
        points: list[dict[str, Any]] = []
        data: dict[str, Any] = {"metric": metric, "points": points, "selected": None,
                                "mol": None, "baseline": None}
        series = FrameSeries(frame_size, None, True, forwarding=data)
        point_plan = replace(plan, final_duration_sec=plan.duration_sec)
        starting_errors = len(errors)

        async def measure(key: str, load: float) -> dict[str, Any] | None:
            if self._cancel_requested():
                return None
            warmup = await self._warmup(plan, session_id, frame_size, errors)
            learning.append(warmup)
            series.stop_confirmed = warmup["stop_confirmed"]
            if not series.stop_confirmed or warmup.get("error") or self._cancel_requested():
                return None
            record = await self._final_recheck(
                replace(point_plan, rate_key=key), session_id, frame_size, load,
                errors, capture=True)
            series.stop_confirmed = record["stop_confirmed"]
            if (not series.stop_confirmed or len(errors) != starting_errors
                    or self._cancel_requested()):
                return None
            values = _forwarding_rates(record, plan, frame_size, key, load)
            if values is None:
                errors.append({"stage": "forwarding", "code": "E_FPS_EVIDENCE",
                               "message": "分向流计数或硬件发送时长缺失",
                               "frame_size": frame_size})
            return values

        def finish(reason: str) -> FrameSeries:
            series.note = reason
            data["stop_reason"] = reason
            return series

        mol_requested = plan.intent.mol_fps
        mol = await measure("rate_fps" if mol_requested else "rate_pct", mol_requested or 100)
        if mol is None:
            return finish("未取得最大负载试验的仪表证据")
        data["mol"] = mol
        if metric == "frmol":
            data["selected"] = 0
            points.append(mol)
            series.best_rate = mol["forwarding_fps"]
            return finish("完成最大提供负载点测量")

        # The symmetric applied rate must fit both directions; record both measured maxima.
        cap = min(math.floor(row["tx_fps"]) for row in mol["directions"])
        minimum_rate = max(1, math.ceil(1 / plan.duration_sec))
        if cap < minimum_rate:
            return finish("最大负载的实测发送速率不足以在本轮时长内发送 1 帧")
        data["symmetric_cap_fps"] = cap
        baseline_plan = replace(
            point_plan, search_kind="binary", rate_key="rate_fps", rate_min=float(minimum_rate),
            rate_max=float(cap), loss_threshold_pct=0.0, final_check=False,
            max_rounds=max(20, plan.max_rounds), latency_samples=0,
        )
        # The MOL trial has a fresh learning phase and is already the baseline if lossless.
        baseline = None
        if mol["loss_pct"] > 0:
            baseline = await self._run_frame(
                baseline_plan, session_id, frame_size, errors, learning=learning)
            series.stop_confirmed = baseline.stop_confirmed
            data["baseline"] = baseline.to_dict()
            if (not baseline.stop_confirmed or len(errors) != starting_errors
                    or self._cancel_requested()):
                return finish("零丢包吞吐搜索中止")
        if mol["loss_pct"] == 0:
            start = cap
            data["baseline"] = {"source": "mol", "rate_fps": start}
        elif baseline is not None and baseline.best_rate is not None:
            trial = next(item for item in baseline.trials
                         if item.rate == baseline.best_rate and item.passed)
            measured = _forwarding_rates(trial.to_dict(), plan, frame_size,
                                         "rate_fps", trial.rate)
            if measured is None:
                return finish("零丢包吞吐点缺少仪表计时")
            start = min(math.floor(row["tx_fps"]) for row in measured["directions"])
            data["baseline"]["rate_fps"] = start
        else:
            return finish("在实测最大负载范围内未找到零丢包吞吐点")
        if start < 1 or start > cap:
            return finish("实测吞吐点超出可扫描范围")
        step = plan.intent.mfr_step_fps
        count = (cap - start + step - 1) // step + 1
        if count > 300:
            errors.append({"stage": "forwarding", "code": "E_MFR_POINT_BUDGET",
                           "message": f"FPS 步进需采集 {count} 点，请增大 mfr_step_fps"
                                      "（上限 300 点）"})
            return finish("步进超出试验点上限")
        data.update({"start_fps": start, "step_fps": step})
        for load in range(start, cap, step):
            point = await measure("rate_fps", load)
            if point is None:
                return finish("扫描未完成，未确定 MFR")
            points.append(point)
            if load == start and point["loss_pct"] > 0:
                return finish("零丢包吞吐起点复测不一致，未确定 MFR")
        if not points and mol["loss_pct"] == 0:
            points.append(mol)
        else:
            endpoint = await measure("rate_fps", cap)
            if endpoint is None:
                return finish("未完成 MOL 端点测量，未确定 MFR")
            points.append(endpoint)
            # For unequal clocks or port speeds, retain the simultaneous physical MOL probe.
            points.append(mol)
        selected = max(range(len(points)), key=lambda index: points[index]["forwarding_fps"])
        data["selected"] = selected
        series.best_rate = points[selected]["forwarding_fps"]
        return finish("已扫描至最大提供负载，取同轮分向转发速率之和的最高值")

    async def _sample_latency(
        self,
        plan: TestPlan,
        session_id: str,
        frame_size: int,
        rate: float,
        count: int,
        errors: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], bool]:
        """Repeat trials at the throughput rate and collect latency evidence."""
        samples: list[dict[str, Any]] = []
        stop_ok = True
        for index in range(count):
            if self._cancel_requested():
                break
            flows = plan.flows_at(frame_size, rate)
            try:
                applied = await self.client.call(
                    "stc_apply", session_id=session_id, flows=flows)
                traffic_id = str(applied["traffic_id"])
                if self._cancel_requested():
                    break
                started = await self.client.call(
                    "stc_start", traffic_id=traffic_id,
                    duration_sec=plan.duration_sec, capture_ports=None)
                await self._wait_trial(plan.duration_sec + self.drain_margin_sec)
                stop = await self.client.call("stc_stop", traffic_id=traffic_id)
                stats = (await self.client.call("stc_stats", traffic_id=traffic_id)
                         if stop.get("stopped") == "confirmed" else {})
            except McpClientError as exc:
                errors.append(_error("latency", exc, frame_size=frame_size, rate=rate))
                stop_ok = await self._emergency(session_id, errors)
                break
            confirmed = stop.get("stopped") == "confirmed"
            if not confirmed:
                stop_ok = False
                errors.append({
                    "stage": "latency-stop",
                    "tool": "stc_stop",
                    "code": "E_STOP_UNCONFIRMED",
                    "frame_size": frame_size,
                    "rate": rate,
                    "message": "时延采样停流未被观测为 STOPPED，采样结果不可用",
                    "manual_steps": stop.get("manual_steps", []),
                })
            passed, loss_pct = (self._judge_stats(stats, plan, frame_size, rate, errors)
                                if confirmed and not self._cancel_requested() else (False, 0.0))
            directions = _direction_rows(stats, plan, frame_size) if passed else None
            if directions and all(
                    row["rx_frames"] > 0 and _finite_numeric(row.get("latency_avg_us"))
                    and row["latency_avg_us"] >= 0 for row in directions):
                rx = sum(row["rx_frames"] for row in directions)
                avg_us = sum(
                    row["latency_avg_us"] * (row["rx_frames"] / rx) for row in directions)
            else:
                avg_us = None
            if confirmed and avg_us is None and not self._cancel_requested():
                errors.append({
                    "stage": "latency-stats", "tool": "stc_stats", "code": "E_LATENCY_MISSING",
                    "frame_size": frame_size, "rate": rate,
                    "message": "采样缺少目标口正收包、零丢包或有效仪表时延证据",
                })
            minimums = [row.get("latency_min_us") for row in directions or ()]
            maximums = [row.get("latency_max_us") for row in directions or ()]
            samples.append({
                "sample": index + 1,
                "rate": rate,
                "avg_us": avg_us,
                "min_us": min(minimums) if avg_us is not None and all(
                    _finite_numeric(value) and value >= 0 for value in minimums) else None,
                "max_us": max(maximums) if avg_us is not None and all(
                    _finite_numeric(value) and value >= 0 for value in maximums) else None,
                "loss_pct": loss_pct if confirmed else None,
                "stop_confirmed": confirmed,
                "per_flow": directions,
                "apply": applied,
                "start": started,
                "stats": stats,
                "stop": stop,
            })
            if avg_us is None:
                break
        return samples, stop_ok

    async def _emergency(self, session_id: str, errors: list[dict[str, Any]]) -> bool:
        """Best-effort emergency stop that never releases ports implicitly."""
        try:
            panic = await self.client.call(
                "stc_panic", session_id=session_id, release_ports=False)
        except McpClientError as exc:
            errors.append(_error("panic", exc))
            errors.append({
                "stage": "panic", "tool": "stc_panic", "code": "E_STOP_UNCONFIRMED",
                "message": "急停回执无法获取", "manual_steps": STOP_MANUAL_STEPS,
            })
            return False
        self._panic_result = panic
        if panic.get("stopped") == "confirmed":
            return True
        errors.append({
            "stage": "panic", "tool": "stc_panic", "code": "E_STOP_UNCONFIRMED",
            "message": "急停未确认", "manual_steps": panic.get("manual_steps", []),
        })
        return False


def _summary_statistics(values: list[float] | list[int]) -> dict[str, float]:
    """Summarize the observed values using population standard deviation."""
    return {"mean": fmean(values), "min": min(values), "max": max(values),
            "population_stddev": pstdev(values)}


def _latency_summary(samples: list[dict[str, Any]], plan: TestPlan,
                     frame_size: int) -> list[dict[str, Any]]:
    by_direction: dict[tuple[str, str], list[float]] = {
        (flow["tx_port"], flow["rx_ports"][0]): []
        for flow in plan.flows_at(frame_size, plan.rate_min)
    }
    for sample in samples:
        if not sample["stop_confirmed"] or sample["avg_us"] is None:
            continue
        for row in sample["per_flow"]:
            by_direction[(row["tx_port"], row["rx_port"])].append(row["latency_avg_us"])
    return [
        {"tx_port": tx, "rx_port": rx, "planned": plan.latency_samples,
         "valid": len(values), "window_mean_us": _summary_statistics(values) if values else None}
        for (tx, rx), values in by_direction.items()
    ]


def check_stats(stats: dict[str, Any], plan: TestPlan, frame_size: int
                ) -> tuple[list[dict] | None, str, str]:
    """Validate stopped aggregate and exact direction counters from an instrument reply."""
    counters = tuple(stats.get(field) for field in ("tx_frames", "rx_frames", "loss_frames"))
    tx, rx, loss = counters
    raw_loss = stats.get("loss_pct")
    if type(tx) is int and tx == 0:
        return None, "E_STATS_EMPTY", "发送计数为 0"
    if (any(type(value) is not int or value < 0 for value in counters)
            or not _finite_numeric(raw_loss) or not 0 <= raw_loss <= 100):
        return None, "E_STATS_INCOMPLETE", "原始统计缺少有效收发或丢包计数"
    if stats.get("generator_state") != "STOPPED":
        return None, "E_STATS_STATE", "最终统计缺少一致的 Generator.State=STOPPED"
    rows = _direction_rows(stats, plan, frame_size)
    if not rows:
        return None, "E_DIRECTIONAL_STATS", "缺少与计划流和目的口对应的收发计数"
    if (sum(row["tx_frames"] for row in rows) != tx
            or (plan.unicast and sum(row["rx_frames"] for row in rows) != rx)
            or loss != max(0, tx - rx)
            or not math.isclose(raw_loss, 100 * loss / tx, rel_tol=0, abs_tol=1e-6)):
        return None, "E_DIRECTIONAL_STATS", "汇总统计与分向收发或丢包计数不一致"
    if any(row["duplicate_frames"] or (plan.unicast and row["wrong_port_sig_frames"])
           for row in rows):
        return None, "E_DIRECTIONAL_ANOMALY", "观测到重复接收或单播帧到达错误端口"
    return rows, "", ""


def _direction_rows(stats: dict[str, Any], plan: TestPlan,
                    frame_size: int) -> list[dict[str, Any]] | None:
    """Require unique positive-TX rows for the exact test path and stream name."""
    return _checked_rows(stats, plan.flows_at(frame_size, plan.rate_min))


def _checked_rows(stats: dict[str, Any], flows: list[dict[str, Any]]) -> list[dict] | None:
    rows = stats.get("per_flow")
    if not isinstance(rows, list) or len(rows) != len(flows):
        return None
    paths = {(flow["name"], flow["tx_port"], flow["rx_ports"][0])
             for flow in flows}
    for row in rows:
        if not isinstance(row, dict):
            return None
        path = row.get("id"), row.get("tx_port"), row.get("rx_port")
        if not all(isinstance(value, str) for value in path) or path not in paths:
            return None
        paths.remove(path)
        tx, rx = row.get("tx_frames"), row.get("rx_frames")
        if type(tx) is not int or type(rx) is not int or not 0 <= rx <= tx or tx == 0:
            return None
        anomaly_counts = (row.get("duplicate_frames"), row.get("wrong_port_sig_frames"))
        loss = row.get("loss_frames")
        if (type(loss) is not int or loss != tx - rx
                or any(type(value) is not int or value < 0 for value in anomaly_counts)):
            return None
    return rows


def _forwarding_rates(record: dict[str, Any], plan: TestPlan, frame_size: int,
                      rate_key: str, load: float) -> dict[str, Any] | None:
    """Summarise measured Oload and correct-direction FR in frames per second."""
    if record.get("stats_source") != "post_stop":
        return None
    rows = _direction_rows(record.get("stats", {}), plan, frame_size)
    if not rows or any(not isinstance(row.get("tx_duration_sec"), (float, int))
                       or not math.isfinite(row["tx_duration_sec"])
                       or row["tx_duration_sec"] <= 0 for row in rows):
        return None
    directions = [
        {**row, "tx_fps": row["tx_frames"] / row["tx_duration_sec"],
         "rx_fps": row["rx_frames"] / row["tx_duration_sec"]}
        for row in rows
    ]
    return {
        "intended_load": {"unit": rate_key, "value_per_port": load},
        "offered_fps": sum(row["tx_fps"] for row in directions),
        "forwarding_fps": sum(row["rx_fps"] for row in directions),
        "loss_pct": max(100 * row["loss_frames"] / row["tx_frames"] for row in rows),
        "directions": directions,
        "trial": record,
    }


def _error(stage: str, exc: McpClientError, **context: Any) -> dict[str, Any]:
    payload = {
        "stage": stage,
        "tool": exc.tool,
        "code": exc.code,
        "message": str(exc),
        "envelope": exc.envelope,
    }
    payload.update(context)
    return payload


def _as_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _finite_numeric(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
