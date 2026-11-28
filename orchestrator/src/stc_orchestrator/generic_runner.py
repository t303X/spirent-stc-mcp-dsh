"""Run a prepared HLTAPI or catalog case with bounded waits and scoped cleanup."""
from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime, timezone
from typing import Any

from .caching_plan import RECIPE as CACHING_RECIPE
from .caching_plan import caching_acceptance
from .case import CaseError
from .catalog_plan import check_catalog_plan
from .learning_rate_plan import RECIPE as LEARNING_RECIPE
from .learning_rate_plan import learning_rate_acceptance
from .mcp_client import (
    McpClientError,
    McpStdioClient,
    default_toolkit_command,
    default_toolkit_env,
)
from .search import BisectionSearch, Trial
from .toolkit_case import result_stub, run_offline
from .traffic_evidence import check_offered_load
from .vlan_plan import NATIVE_GAP
from .vlan_plan import RECIPE as VLAN_RECIPE

_DRY_RENDER = frozenset({
    "stc_api_create", "stc_api_config", "stc_api_delete", "stc_api_apply",
    "stc_api_perform", "stc_api_subscribe",
})


def _lookup(value: Any, path: list[str | int]) -> Any:
    try:
        for key in path:
            value = value[key]
    except (TypeError, KeyError, IndexError) as exc:
        raise CaseError(f"回执不存在指定字段 {path!r}", code="E_API_EVIDENCE") from exc
    return value


def _resolve(value: Any, replies: dict[str, dict[str, Any]]) -> Any:
    if isinstance(value, dict):
        if "ref" in value:
            return _lookup(replies, value["ref"])
        return {key: _resolve(item, replies) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve(item, replies) for item in value]
    return value


def _error(name: str, exc: CaseError | McpClientError) -> dict[str, Any]:
    return {"step": name, "tool": getattr(exc, "tool", ""), "code": exc.code,
            "message": str(exc), "envelope": getattr(exc, "envelope", None)}


def _vlan_native_block(case: dict[str, Any]) -> dict[str, Any]:
    return {
        "case_id": case["case_id"], "requirement": case["requirement"],
        "route": case["route"], "recipe": VLAN_RECIPE,
        "status": "INCONCLUSIVE", "mode": "native",
        "execution_status": "NOT_RUN", "measurement_status": "NOT_MEASURED",
        "acceptance_status": "NOT_EVALUATED", "receipts": [], "executed_steps": [],
        "errors": [{"step": "plan", "tool": "", "code": "E_NOT_IMPLEMENTED",
                    "message": NATIVE_GAP}],
    }


async def run_live(case: dict[str, Any], client: Any,
                   cancel: asyncio.Event | None = None) -> dict[str, Any]:
    """Execute only the resolved plan stored in a native case."""
    plan = case.get("execution")
    if plan is None:
        return result_stub(case, {
            "step": "plan", "code": "E_METHOD_GAP", "tool": "",
            "message": "当前需求尚未选出可执行的高层配方或具体目录步骤。",
        })
    if plan["recipe"] == VLAN_RECIPE:
        return _vlan_native_block(case)
    cancel = cancel or asyncio.Event()
    receipts: list[dict[str, Any]] = []
    replies: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, Any]] = []
    completed: set[str] = set()
    active: set[str] = set()
    connected = attach_attempted = hlt_connect_attempted = False
    combined = bool(plan.get("trial_steps"))
    cleanup_ok = False
    hlt = plan["recipe"] != "catalog"
    catalog_evidence: dict[str, set[str]] = {}
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    began = time.monotonic()

    async def pause(seconds: float, *, cleanup: bool) -> None:
        if cleanup:
            await asyncio.sleep(seconds)
        else:
            try:
                await asyncio.wait_for(cancel.wait(), seconds)
            except asyncio.TimeoutError:
                pass

    async def call(name: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        began_call = time.monotonic()
        receipt: dict[str, Any] = {"step": name, "tool": tool, "args": args}
        try:
            payload = await client.call(tool, **args)
        except McpClientError as exc:
            receipt.update(ok=False, error=_error(name, exc))
            raise
        else:
            receipt.update(ok=True, payload=payload)
            return payload
        finally:
            receipt["elapsed_sec"] = round(time.monotonic() - began_call, 3)
            receipts.append(receipt)

    async def execute(step: dict[str, Any], *, cleanup: bool = False) -> None:
        name, tool = step["id"], step["tool"]
        if name in plan["stop_targets"] and not (active & set(plan["stop_targets"][name])):
            return
        args = _resolve(step["args"], replies)
        if (name == "stop" and tool == "stc_hlt_action" and args.get("action") == "traffic_control"
                and not cleanup and not cancel.is_set()):
            # A timed HLT run can already be stopped before the final host poll.
            state = await call("timed_stop_state", "stc_hlt_action",
                               {"action": "traffic_state", "params": {}})
            if state.get("state") == "STOPPED":
                completed.add(name)
                return
        if tool == "delay":
            await pause(float(args["seconds"]), cleanup=cleanup)
            completed.add(name)
            return
        if tool in _DRY_RENDER:
            rendered = await call(name + ".dry_run", tool, {**args, "dry_run": True})
            if any(item.get("severity") == "error" for item in rendered.get("lint", [])):
                raise CaseError(f"{name} 的目录调用未通过 Tcl lint", code="E_API_LINT")
        if cancel.is_set() and not cleanup:
            return
        if name in plan["starts"]:
            completed.difference_update(
                stop for stop, starts in plan["stop_targets"].items() if name in starts)
            active.add(name)
        until = step.get("until")
        deadline = time.monotonic() + until["timeout_sec"] if until else 0.0
        accepts_partial = bool(until and until.get("accept_last_sample") is True)
        last_timely: dict[str, Any] | None = None
        while True:
            if accepts_partial and time.monotonic() >= deadline:
                if last_timely is None:
                    raise CaseError(f"{name} 未在观察窗口内取得有效样本",
                                    code="E_INSUFFICIENT_SAMPLES")
                replies[name] = {**last_timely, "observation_window_expired": True}
                completed.add(name)
                return
            try:
                payload = await call(name, tool, args)
            except McpClientError as exc:
                detail = exc.envelope.get("error") or {}
                if name in plan["starts"] and detail.get("state_changed") == "no":
                    active.discard(name)
                raise
            observed_at = time.monotonic() if accepts_partial else None
            if observed_at is not None:
                if observed_at > deadline:
                    # The raw reply is already recorded by call(), outside measurement.
                    continue
                last_timely = payload
            replies[name] = payload
            if until is None or _lookup(payload, until["path"]) == until["equals"]:
                completed.add(name)
                if (hlt and (name == "configure" or args.get("action") == "vendor_config")
                        and payload.get("initial_state", {}).get("stopped") is True):
                    active.discard("configure")
                active.difference_update(
                    start for start, checks in plan["stop_checks"].items()
                    if start in active and name in checks and set(checks) <= completed)
                return
            if cancel.is_set() and not cleanup:
                return
            remaining = deadline - (time.monotonic() if observed_at is None else observed_at)
            if remaining <= 0:
                if accepts_partial:
                    continue
                raise CaseError(f"{name} 在规定时间内未达到目标状态",
                                code="E_STATE_TIMEOUT")
            await pause(min(0.5, remaining), cleanup=cleanup)
            if cancel.is_set() and not cleanup:
                return

    search_trials: list[dict[str, Any]] = []
    search_outcome: dict[str, Any] = {}

    async def observe_ready() -> None:
        payload = await call("protocol_ready", "stc_hlt_action", {
            "action": "protocol_state", "params": {"port": plan["protocol_port"]},
        })
        if payload.get("ready") is not True:
            raise CaseError("流量测量期间邻居状态不再就绪", code="E_PROTOCOL_NOT_READY")

    async def run_trial(duration: int | float, rate_percent: float | None = None) -> dict:
        await observe_ready()
        for step in plan["trial_steps"]:
            if cancel.is_set():
                return {}
            if step["id"] == "start":
                params = {**step["args"]["params"], "duration": int(duration)}
                await execute({**step, "args": {**step["args"], "params": params}})
            elif step["id"] == "measure":
                deadline = time.monotonic() + duration
                while not cancel.is_set():
                    await observe_ready()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    await pause(min(remaining, 1.0), cleanup=False)
            else:
                await execute(step)
        if cancel.is_set():
            return {}
        await observe_ready()
        result = check_offered_load(
            replies["stream_1_result"], plan["steps"][-1]["args"]["params"],
            replies["stream_1"].get("stream"), duration, rate_percent,
        )
        replies["stream_1_result"] = result
        if gap := result.get("measurement_gap"):
            raise CaseError(gap, code="E_HLT_EVIDENCE")
        return result

    async def run_combined() -> None:
        template = next(step for step in plan["trial_steps"] if step["id"] == "measure")
        duration = template["args"]["seconds"]
        search_spec = plan.get("search")
        if search_spec is None:
            await run_trial(duration)
            return
        bounds = {key: value for key, value in search_spec.items() if key != "final_duration_sec"}
        search = BisectionSearch(**bounds)
        flow = replies["stream_1"]
        configured = plan["steps"][-1]["args"]["params"]
        rate = configured["attrs"]["rate_percent"]

        async def trial(candidate: float, seconds: float) -> dict:
            nonlocal rate
            if cancel.is_set():
                return {}
            if candidate != rate:
                await call("set_rate", "stc_hlt_action", {
                    "action": "traffic_rate",
                    "params": {"tx": configured["tx"], "stream": flow["stream"],
                               "rate_percent": candidate},
                })
                rate = candidate
            return await run_trial(seconds, candidate)

        while not search.done and not cancel.is_set():
            candidate = search.propose()
            result = await trial(candidate, duration)
            if not result:
                return
            if result["rx_duplicate_frames"]:
                raise CaseError("吞吐搜索收到重复帧，工作点未确认", code="E_HLT_EVIDENCE")
            passed = result["tx_frames"] == result["rx_unique_frames"]
            loss = result["loss_pct"]
            search.record(Trial(candidate, passed, loss))
            search_trials.append({"rate_pct": candidate, "duration_sec": duration,
                                  "passed": passed, "result": result})
        best = search.best_rate
        if cancel.is_set():
            return
        failed = [trial.rate for trial in search.trials if not trial.passed]
        gap = min(failed) - best if failed and best is not None else None
        termination = ("no_working_point" if best is None else "upper_bound" if not failed
                       else "resolution" if gap <= best * search_spec["tolerance_pct"] / 100
                       else "round_budget")
        search_outcome.update(termination=termination, resolution_pct_points=gap,
                              verified_offered_pct=None)
        if best is None:
            raise CaseError("搜索范围内没有已验证的零丢包工作点", code="E_NO_WORKING_POINT")
        final = await trial(best, search_spec["final_duration_sec"])
        if not final:
            return
        if final["tx_frames"] != final["rx_unique_frames"] or final["rx_duplicate_frames"]:
            raise CaseError("最终复测有丢帧或重复帧，工作点未确认", code="E_FINAL_RECHECK")
        search_outcome["verified_offered_pct"] = final["observed_load"]
        replies["stream_1_result"] = {**final, "verified_offered_pct": final["observed_load"]}

    name = "preflight"
    try:
        if not cancel.is_set() and not hlt:
            catalog_evidence = await check_catalog_plan(plan, call)
        name = "connect"
        if not cancel.is_set():
            if hlt:
                hlt_connect_attempted = True
                args = {"chassis": plan["chassis"], "ports": plan["ports"],
                        "recipe": plan["recipe"]}
                if "recipe_definition" in plan:
                    args["recipe_definition"] = plan["recipe_definition"]
                if "vendor_params" in plan:
                    args["vendor_params"] = plan["vendor_params"]
                await call(name, "stc_hlt_connect", args)
            else:
                await call(name, "stc_api_connect", {"chassis": plan["chassis"],
                                                      "ports": plan["ports"]})
            connected = True
        for step in plan["steps"]:
            if cancel.is_set():
                break
            name = step["id"]
            if name == "attach":
                attach_attempted = True
            await execute(step)
        if combined and not cancel.is_set():
            name = "combined"
            await run_combined()
        if not cancel.is_set() and active:
            for step in plan["stop"]:
                name = step["id"]
                await execute(step)
        if not cancel.is_set() and not active:
            for step in plan.get("collect", []):
                name = step["id"]
                await execute(step)
    except (CaseError, McpClientError) as exc:
        errors.append(_error(name, exc))
    finally:
        if active:
            for step in plan["stop"]:
                if step["id"] in completed:
                    continue
                try:
                    await execute(step, cleanup=True)
                except (CaseError, McpClientError) as exc:
                    errors.append(_error(step["id"], exc))
        if active:
            errors.append({"step": "cleanup", "code": "E_STOP_UNCONFIRMED",
                           "message": "尚未观察到停止状态。请在 TestCenter 界面检查活动和预约。"})
        elif hlt_connect_attempted:
            # The connect call may reserve some ports before returning an error.
            try:
                cleaned = await call("cleanup", "stc_hlt_cleanup", {})
                cleanup_ok = connected and cleaned.get("released") is True
            except McpClientError as exc:
                errors.append(_error("cleanup", exc))
        elif connected:
            cleanup_count = len(errors)
            for step in plan["cleanup"]:
                if step["id"] == "detach" and not attach_attempted:
                    continue
                if step["id"] == "delete_project" and "project" not in replies:
                    continue
                try:
                    await execute(step, cleanup=True)
                except (CaseError, McpClientError) as exc:
                    errors.append(_error(step["id"], exc))
            try:
                disconnected = await call("disconnect", "stc_api_disconnect", {})
                cleanup_ok = (len(errors) == cleanup_count
                              and disconnected.get("disconnected") is True)
            except McpClientError as exc:
                errors.append(_error("disconnect", exc))

    measurements = {key: replies[key] for key in plan["result_ids"] if key in completed}
    if plan["recipe"] == "traffic" and measurements:
        seconds = next(step["args"]["seconds"] for step in plan["steps"] if step["tool"] == "delay")
        for step in plan["steps"]:
            if step["args"].get("action") != "traffic_config":
                continue
            name = step["id"]
            key = f"{name}_result"
            if key in measurements:
                measurements[key] = replies[key] = check_offered_load(
                    replies[key], step["args"]["params"], replies[name].get("stream"), seconds)
    for key, payload in measurements.items():
        if gap := payload.get("measurement_gap"):
            errors.append({"step": key, "code": "E_HLT_EVIDENCE", "message": gap})
    for key, fields in catalog_evidence.items():
        payload = measurements.get(key)
        if payload is None:
            continue
        rows = payload.get("rows", [payload])
        if not isinstance(rows, list) or not rows or any(
                not isinstance(row, dict) or not isinstance(row.get("attrs"), dict)
                or any(field not in row["attrs"] or row["attrs"][field] in (None, "")
                       for field in fields)
                for row in rows):
            errors.append({"step": key, "code": "E_API_EVIDENCE",
                           "message": "设备只读回执为空或缺少预检确认的测量字段。"})
    measurements_valid = (not cancel.is_set() and not errors and cleanup_ok
                          and len(measurements) == len(plan["result_ids"]))
    acceptance = "NOT_EVALUATED"
    checks: list[dict[str, Any]] = []
    minimum_capacity = plan.get("address_capacity_min")
    minimum_learning_rate = plan.get("learning_rate_fps_min")
    if measurements_valid and plan["recipe"] == CACHING_RECIPE and minimum_capacity is not None:
        check = caching_acceptance(measurements["caching_result"], minimum_capacity)
        checks.append(check)
        if check["passed"] is not None:
            acceptance = "PASS" if check["passed"] else "FAIL"
    elif (measurements_valid and plan["recipe"] == LEARNING_RECIPE
          and minimum_learning_rate is not None):
        check = learning_rate_acceptance(
            measurements["learning_rate_result"], minimum_learning_rate)
        checks.append(check)
        if check["passed"] is not None:
            acceptance = "PASS" if check["passed"] else "FAIL"
    elif measurements_valid and plan["criteria"]:
        try:
            for criterion in plan["criteria"]:
                value = _lookup(replies, criterion["ref"])
                if isinstance(value, bool):
                    raise ValueError("boolean is not a numeric measurement")
                actual = float(value)
                if not math.isfinite(actual):
                    raise ValueError("non-finite")
                passed = criterion.get("min", -math.inf) <= actual <= criterion.get("max", math.inf)
                checks.append({**criterion, "actual": actual, "passed": passed})
        except (CaseError, ValueError, TypeError) as exc:
            errors.append({"step": "criteria", "code": "E_API_EVIDENCE", "message": str(exc)})
            measurements_valid = False
        else:
            acceptance = "PASS" if all(check["passed"] for check in checks) else "FAIL"
    execution = "FAILED" if errors else "CANCELLED" if cancel.is_set() else "COMPLETED"
    status = (execution if execution == "CANCELLED" else "INCONCLUSIVE"
              if not measurements_valid else "COMPLETED"
              if acceptance == "NOT_EVALUATED" else acceptance)
    return {
        "case_id": case["case_id"], "revision": case["revision"],
        "requirement": case["requirement"], "mode": "native",
        "route": case["route"], "recipe": plan["recipe"], "ports": plan["ports"],
        "chassis": plan["chassis"], "generated_at": timestamp,
        "elapsed_sec": round(time.monotonic() - began, 3),
        "status": status, "execution_status": execution,
        "measurement_status": "VALID" if measurements_valid else "INCONCLUSIVE",
        "acceptance_status": acceptance, "receipts": receipts, "errors": errors,
        "released": cleanup_ok, "executed_steps": [key for key in replies if key in completed],
        "measurements": measurements, "checks": checks,
        "search_trials": search_trials, "search_outcome": search_outcome,
        "active_unconfirmed": sorted(active),
    }


async def run_generic(case: dict[str, Any], *, fake: bool, timeout: float,
                      cancel: asyncio.Event | None = None) -> dict[str, Any]:
    """Open the existing toolkit stdio client and choose read-only discovery or native."""
    if fake and case.get("execution") is not None:
        plan = case["execution"]
        result = {"case_id": case["case_id"], "requirement": case["requirement"],
                  "route": case["route"], "recipe": plan["recipe"],
                  "status": "PLAN_PREVIEW", "mode": "dry-run",
                  "execution_status": "NOT_RUN", "measurement_status": "NOT_MEASURED",
                  "acceptance_status": "NOT_EVALUATED", "receipts": [], "errors": [],
                  "steps": plan["steps"], "executed_steps": []}
        if plan["recipe"] == VLAN_RECIPE:
            result["functional_plan"] = plan
        return result
    if (case.get("execution") or {}).get("recipe") == VLAN_RECIPE:
        return _vlan_native_block(case)
    result = None
    try:
        async with McpStdioClient(default_toolkit_command(), env=default_toolkit_env(),
                                 call_timeout_sec=timeout) as client:
            if case.get("execution") is None:
                result = await run_offline(case, client)
                result.update(execution_status="NOT_RUN",
                              measurement_status="NOT_MEASURED",
                              acceptance_status="NOT_EVALUATED")
            else:
                result = await run_live(case, client, cancel)
    except (McpClientError, OSError) as exc:
        error = (_error("toolkit", exc) if isinstance(exc, McpClientError) else
                 {"step": "toolkit", "tool": "", "code": "E_TOOLKIT_UNREACHABLE",
                  "message": str(exc)})
        if result is None:
            return result_stub(case, error)
        result["errors"].append(error)
        result.update(status="INCONCLUSIVE", execution_status="FAILED",
                      measurement_status="INCONCLUSIVE", acceptance_status="NOT_EVALUATED")
    return result
