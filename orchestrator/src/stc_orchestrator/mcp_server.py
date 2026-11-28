"""Chat-native FastMCP surface for the orchestration layer (no CLI needed).

The thin ``spirent-stc`` server exposes facts and actions (8 tools).  This server
exposes the workflow around it — clarify → case/method/topology → plan → execute
→ verdict → report — so an agent can drive everything from a conversation.

Honesty rules are the same as the CLI: missing information is asked, never
defaulted; fake runs end as ``DRY-RUN``; a requested/observed backend mismatch is
``INCONCLUSIVE``; capabilities the API supports but the 8-tool orchestration
cannot card are routed to the toolkit, never silently dropped or faked.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ContentBlock

from .benchmark_plan import FRAME_LOSS as BENCHMARK_FRAME_LOSS
from .benchmark_plan import LATENCY as BENCHMARK_LATENCY
from .benchmark_plan import RECIPE as BENCHMARK_RECIPE
from .caching_plan import METHOD as CACHING_METHOD
from .caching_plan import RECIPE as CACHING_RECIPE
from .case import (
    CaseError,
    load_case,
    plan_from_case,
    validate_case,
    write_case,
)
from .catalog import CatalogError, default_catalog_dir, load_catalog
from .forwarding_plan import RECIPE as FORWARDING_RECIPE
from .generic_plan import (
    MAC_LEARNING_CLARIFICATION,
    UnknownAnswerFields,
    generic_plan,
    select_generic,
    validate_rfc_answers,
)
from .generic_runner import run_generic
from .intake import (
    FORWARDING_CARD_LOAD_ASSUMPTION,
    BenchmarkInProtocols,
    Draft,
    IncompleteDraft,
    Question,
    filter_assumptions,
    parse_requirement,
    render_questions_md,
    requirement_scope,
)
from .intent import IntentError, TestIntent
from .labs import configured_labs, wiring_answers
from .learning_rate_plan import METHOD as LEARNING_METHOD
from .learning_rate_plan import RECIPE as LEARNING_RECIPE
from .mcp_client import (
    McpClientError,
    McpStdioClient,
    default_server_command,
    default_server_env,
)
from .pipeline import finalize, run_with_client
from .planner import PlanError, build_plan
from .report import product_status_text
from .toolkit_case import (
    build_toolkit_case,
    custom_method_brief,
    is_toolkit_case,
    load_toolkit_case,
    render_discovery_case,
    render_generic_case,
    render_toolkit_report,
    validate_toolkit_case,
    write_toolkit_outputs,
)
from .vlan_evidence import parse_vlan_evidence, write_vlan_replay
from .vlan_plan import RECIPE as VLAN_RECIPE


class _OrchestratorMcp(FastMCP):
    async def call_tool(
        self, name: str, arguments: dict[str, Any],
    ) -> Sequence[ContentBlock] | dict[str, Any]:
        """Validate replay JSON before FastMCP coerces JSON-shaped arguments."""
        if name == "stc_orch_run" and isinstance(text := arguments.get("synthetic_evidence"), str):
            try:
                evidence = parse_vlan_evidence(text)
            except CaseError as exc:
                return _error_payload(exc)
            arguments = {**arguments, "synthetic_evidence": evidence}
        return await super().call_tool(name, arguments)


mcp = _OrchestratorMcp("stc-orchestrator")

# Background runs (minimal run/status/stop): one entry per stc_orch_run(background=True).
_RUNS: dict[str, dict[str, Any]] = {}
_ACTIVE_RUN: str | None = None


def _result_payload(result: Any, verdict: Any, paths: dict[str, Path],
                    case_payload: dict[str, Any],
                    case_paths: dict[str, Path]) -> dict[str, Any]:
    message = [result.plan.entry.title]
    if verdict.measurement_status == "DRY_RUN":
        message.append("离线演练已完成。以下读数来自模拟仪表。")
    elif verdict.measurement_status == "INCONCLUSIVE":
        message.append("本次测量证据不足。")
    message.extend([
        verdict.summary, f"产品验收：{product_status_text(verdict.acceptance_status)}。",
        f"报告：{paths['report']}",
    ])
    return {
        "ok": True,
        "status": verdict.status,
        "execution_status": verdict.execution_status,
        "measurement_status": verdict.measurement_status,
        "acceptance_status": verdict.acceptance_status,
        "summary": verdict.summary,
        "user_message": "\n".join(message),
        "per_frame": [item.to_dict() for item in verdict.per_frame],
        "notes": verdict.notes,
        "manual_steps": verdict.manual_steps,
        "case": case_payload,
        "files": {
            **{key: str(path) for key, path in case_paths.items()},
            **{key: str(path) for key, path in paths.items()},
        },
    }


async def _execute_run(plan: Any, mode: str, target: Path, margin: float,
                       cancel_event: asyncio.Event) -> Any:
    client = McpStdioClient(default_server_command(), env=default_server_env(mode),
                           call_timeout_sec=120.0)
    return await run_with_client(client, plan, mode=mode, margin=margin,
                                 cancel_event=cancel_event)


async def _background_run(run_id: str, plan: Any, mode: str, target: Path,
                          margin: float, cancel_event: asyncio.Event,
                          case_payload: dict[str, Any],
                          case_paths: dict[str, Path]) -> None:
    global _ACTIVE_RUN
    entry = _RUNS[run_id]
    try:
        payload = await _run_selected(
            plan, mode, target, margin, cancel_event, case_payload, case_paths)
        entry.update({"status": "DONE", "finished_at": time.monotonic(),
                      "payload": payload})
    except Exception as exc:  # noqa: BLE001 - a background task must not leak
        entry.update({"status": "FAILED", "finished_at": time.monotonic(),
                      "payload": _error_payload(exc)})
    finally:
        _ACTIVE_RUN = None


def _catalog() -> dict[str, Any]:
    return load_catalog(default_catalog_dir())


def _out_dir(kind: str) -> Path:
    root = default_catalog_dir().parent.parent
    return root / "output" / kind / datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _draft_payload(draft: Draft) -> dict[str, Any]:
    return {
        "requirement": draft.requirement,
        "recognized_fields": draft.fields,
        "complete": draft.complete,
        "questions": [asdict(question) for question in draft.questions],
        "assumptions": list(draft.assumptions),
        "unsupported": list(draft.unsupported),
        "toolkit_routes": [dict(item) for item in draft.toolkit_routes],
        "questions_md": render_questions_md(draft),
    }


def _question_message(questions: Iterable[Question]) -> str:
    return "请补充本次测试缺少的信息。\n\n" + "\n".join(
        f"- {question.question}" for question in questions)


def _error_payload(exc: Exception, requirement: str = "",
                   answers: dict[str, Any] | None = None) -> dict[str, Any]:
    """Map an orchestration exception to a stable error code."""
    if isinstance(exc, IntentError):
        code = "E_INTAKE_INCOMPLETE" if isinstance(exc, IncompleteDraft) else "E_INPUT_INVALID"
    elif isinstance(exc, PlanError):
        code = exc.code
    elif isinstance(exc, McpClientError):
        code = exc.code
    else:
        code = getattr(exc, "code", "E_CATALOG")
    result = {"ok": False, "error": {"code": code, "message": str(exc)}}
    if isinstance(exc, IncompleteDraft) and exc.questions:
        result["questions"] = [asdict(question) for question in exc.questions]
        result["user_message"] = _question_message(exc.questions)
    if requirement and code == "E_METHOD_GAP":
        result["custom_method"] = custom_method_brief(requirement, answers, str(exc))
    return result


def _with_lab(lab: str, requirement: str, answers: dict[str, Any] | None) -> dict[str, Any] | None:
    if not lab:
        return answers
    draft = parse_requirement(requirement, _catalog())
    if select_generic(draft, answers) == VLAN_RECIPE:
        supplied = answers or {}
        fixture_fields = {"chassis", "src_mac"}
        fixture_draft = replace(draft, fields={key: draft.fields[key]
                                               for key in fixture_fields & draft.fields.keys()})
        wiring = wiring_answers(lab, fixture_draft, {key: supplied[key]
                                                     for key in fixture_fields & supplied.keys()})
        return {**supplied, "chassis": wiring["chassis"], "src_mac": wiring["src_mac"],
                "lab_fixture": {"tx_port": wiring["tx_port"], "rx_port": wiring["rx_ports"][0],
                                "src_mac": wiring["src_mac"]}}
    merged = wiring_answers(lab, draft, answers)
    if select_generic(draft, merged) not in {"", "discover"}:
        raise IntentError("已命名的两口接线仅供两口方法卡使用；其他拓扑需给出实际端口角色")
    return merged


def _resolve(requirement: str, answers: dict[str, Any] | None, *,
             require_link_speed: bool = True) -> tuple[
        TestIntent | None, dict[str, Any], Draft]:
    """Return ``(intent, payload, draft)``; ``intent`` is None when input is missing."""
    draft = parse_requirement(requirement, _catalog())
    draft.assumptions = tuple(filter_assumptions(list(draft.assumptions), answers))
    recipe = select_generic(draft, answers)
    if recipe == FORWARDING_RECIPE:
        draft.assumptions = tuple(item for item in draft.assumptions
                                  if item != FORWARDING_CARD_LOAD_ASSUMPTION)
    if recipe == VLAN_RECIPE:
        draft.assumptions = ()
    if recipe:
        execution, questions = generic_plan(draft, answers, recipe)
        payload = _draft_payload(draft)
        payload["requirements"] = requirement_scope(requirement, answers)
        payload.pop("questions_md")
        payload.update({
            "ok": not questions,
            "route": {"discover": "toolkit", VLAN_RECIPE: "functional", "catalog": "catalog",
                      MAC_LEARNING_CLARIFICATION: "clarify"}.get(recipe, "hltapi"),
            "recipe": recipe,
            "complete": execution is not None,
            "questions": [asdict(question) for question in questions],
        })
        if recipe == "discover":
            discovery = build_toolkit_case(draft, answers)
            payload.update(search_terms=discovery["queries"],
                           next=("调用 stc_orch_run(requirement, answers, fake=true)"
                                 " 做一轮只读能力查找"),
                           capability_gap=discovery.get(
                               "capability_gap", "没有与完整需求匹配的已内置方法。"))
            if brief := discovery.get("custom_method"):
                payload["custom_method"] = brief
                payload["next"] = brief["next"]
            elif _requires_prepare_only(requirement, True):
                payload["next"] = "用户只要求看方案。调用 prepare 保存当前草案，并说明能力缺口。"
        else:
            payload["toolkit_routes"] = []
        if questions:
            payload["error"] = {"code": "E_INTAKE_INCOMPLETE", "message": "需要补齐用例参数"}
            payload["user_message"] = _question_message(questions)
            payload["next"] = "将 user_message 原样转给用户。收到补答后继续当前用例。"
            if recipe == VLAN_RECIPE:
                payload["next"] = (
                    "将 user_message 原样转给用户并等待补答。帧长、速率、时长都需要用户明确确认。"
                    "复杂字段的 example 只说明结构。"
                    "收到明确的单流广播补答后，保持原始 requirement，"
                    "将补答逐字放进 answers.vlan_reply；多流或复杂场景用 vlan_broadcast_flows。"
                    "原话已指明广播时只问广播场景。禁收口的 VLAN 编号可选。")
        return None, payload, draft
    if draft.unsupported:
        return None, {
            "ok": False,
            "error": {
                "code": "E_UNSUPPORTED",
                "message": "当前 8 个 MCP 工具不具备该能力：" + "；".join(draft.unsupported),
            },
            "unsupported": list(draft.unsupported),
        }, draft
    validate_rfc_answers(answers)
    try:
        intent = draft.to_intent(answers, require_link_speed=require_link_speed)
    except IncompleteDraft as exc:
        payload = _draft_payload(replace(draft, questions=exc.questions))
        payload["requirements"] = requirement_scope(requirement, answers)
        payload.update({
            "ok": False, "complete": False,
            "error": {"code": "E_INTAKE_INCOMPLETE", "message": str(exc)},
            "user_message": _question_message(exc.questions),
            "next": "将 user_message 原样转给用户，保留原话与已有答案。"
                    "收到新信息后再调用；方法卡允许的默认值留给工具。",
        })
        return None, payload, draft
    return intent, {}, draft


def _prepare_toolkit(draft: Draft, answers: dict[str, Any] | None,
                     target: Path) -> tuple[dict[str, Any], dict[str, str]]:
    """Write the structured toolkit case + plan; return (case, file map)."""
    target.mkdir(parents=True, exist_ok=True)
    case_path = target / "toolkit-case.json"
    previous = load_toolkit_case(case_path) if is_toolkit_case(case_path) else {}
    case = build_toolkit_case(draft, answers, revision=int(previous.get("revision", 0)) + 1)
    case_path.write_text(json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
    plan_path = target / "toolkit-plan.md"
    execution = case.get("execution")
    if execution is None:
        plan_text = render_discovery_case(case)
    else:
        plan_text = render_generic_case(case)
    plan_path.write_text(plan_text, encoding="utf-8")
    return case, {"toolkit_plan": str(plan_path), "toolkit_case": str(case_path)}


async def _run_selected(plan: Any, mode: str, target: Path, margin: float,
                        cancel_event: asyncio.Event, case_payload: dict[str, Any],
                        case_paths: dict[str, Path]) -> dict[str, Any]:
    if case_payload.get("case_kind") == "toolkit":
        result = await run_generic(case_payload, fake=mode == "fake", timeout=120,
                                   cancel=cancel_event)
        paths = write_toolkit_outputs(case_payload, result, target)
        return {
            "ok": True, "status": result["status"],
            "route": case_payload["route"], "case": case_payload,
            **{key: result[key] for key in ("execution_status", "measurement_status",
                                           "acceptance_status") if key in result},
            "report_md": render_toolkit_report(result),
            **({"user_message": ("已生成离线操作计划，设备尚未测量。"
                                 f"\n计划报告：{paths['toolkit_report']}")}
               if result["status"] == "PLAN_PREVIEW" else {}),
            **{key: result[key] for key in (
                "knowledge", "capability_gap", "continuation", "errors", "active_unconfirmed",
                "search_outcome", "custom_method",
            ) if key in result},
            "summary": ("离线不出 DUT 结论" if mode == "fake" else
                        f"{result['status']} · {case_payload['route']}"),
            "files": {key: str(value) for key, value in {**case_paths, **paths}.items()},
        }
    result = await _execute_run(plan, mode, target, margin, cancel_event)
    verdict, paths = finalize(result, target)
    return _result_payload(result, verdict, paths, case_payload, case_paths)


@mcp.tool()
def stc_orch_list_methods() -> dict[str, Any]:
    """列出已内置的 RFC 方法卡与厂商 HLTAPI 配方。

    同时列出本版 HLTAPI 配方。其他需求用 ask/prepare 核对能力；
    native 配方按当前现场的验证证据放行。
    """
    try:
        rows = []
        vendor_methods = {CACHING_METHOD: CACHING_RECIPE, LEARNING_METHOD: LEARNING_RECIPE}
        for entry in _catalog().values():
            rfc = entry.rfc
            rows.append({
                "method_id": entry.method_id,
                "title": entry.title,
                "feasibility": entry.feasibility,
                "rfc": f"RFC {rfc.get('number')} §{rfc.get('section')}",
                "source_url": rfc.get("html_anchor"),
                "coverage": rfc.get("coverage", ""),
                **({"update_url": rfc["update_url"]} if "update_url" in rfc else {}),
                "executable": entry.execution is not None,
                **({"vendor_recipe": vendor_methods[entry.method_id]}
                   if entry.method_id in vendor_methods else {}),
            })
        try:
            lab_info = {"labs": sorted(configured_labs())}
        except IntentError as exc:
            lab_info = {"labs": [], "lab_error": str(exc)}
        return {"ok": True, **lab_info, "methods": rows, "vendor_recipes": [
            {"recipe": "traffic", "title": "固定帧长与显式负载的逐流收发测量",
             "ipv6_scope": "Ethernet II 两端口单向基础 IPv6，需现场验证"},
            {"recipe": BENCHMARK_RECIPE, "title": "厂商 RFC2544 零丢帧吞吐序列",
             "ipv6_scope": "Ethernet II 两端口单向基础 IPv6，需现场验证"},
            {"recipe": BENCHMARK_FRAME_LOSS, "title": "厂商丢帧率工程负载矩阵",
             "ipv6_scope": "Ethernet II 两端口单向基础 IPv6，需现场验证"},
            {"recipe": BENCHMARK_LATENCY, "title": "厂商全窗工程时延负载矩阵",
             "ipv6_scope": "Ethernet II 两端口单向基础 IPv6，需现场验证"},
            {"recipe": CACHING_RECIPE, "title": "厂商 RFC2889 §5.7 三端口地址缓存容量"},
            {"recipe": LEARNING_RECIPE, "title": "厂商 RFC2889 §5.8 三端口地址学习帧率"},
            {"recipe": FORWARDING_RECIPE, "title": "全互联工程转发率曲线与聚合样本峰值",
             "scope": "三个以上同速全双工端口，显式每口负载，经现场校准后可执行"},
            {"recipe": VLAN_RECIPE, "title": "VLAN 广播与已知单播转发、隔离功能方案",
             "scope": "标签与无标签；逐流逐端口核对；离线方案，真机执行待验证"},
            {"recipe": "bgp", "title": "IPv4 BGP 单邻居建立与关闭观测"},
            {"recipe": "ospf", "title": "OSPFv2 单邻居建立与关闭观测"},
            {"recipe": "dhcpv4", "title": "DHCPv4 客户端单组地址获取与释放观测"},
            {"recipe": "bgp/ospf + measurement", "title": "保持邻居期间固定流量或工程吞吐"},
            {"recipe": "vendor", "title": "通过能力查找使用已安装并现场验证的 HLT 配方"},
        ]}
    except (CatalogError, IntentError) as exc:
        return _error_payload(exc)


@mcp.tool()
def stc_orch_ask(requirement: str, answers: dict[str, Any] | None = None,
                 lab: str = "") -> dict[str, Any]:
    """解析完整测试需求，把仍缺的条件集中列在 questions 中。

    requirement 必须逐字传入用户的原始完整需求；首次调用和补答时均不要重述、删减或替换。
    首次解析只传 requirement。RFC2544 等测试标准留在原文，protocols 只填明确的数据协议。
    answers 仅传实际确认的补答。protocols、metrics、constraints 必须放在
    answers.requirements 对象内，且各自是字符串数组。示例结构：
    {"requirements":{"protocols":[],"metrics":["throughput"],"constraints":[]}}。
    link_speed_bps、duration_sec 等数值填 JSON 数字；端口、MAC、机箱地址填字符串，
    rx_ports 填端口字符串数组。

    VLAN 功能测试的帧长、速率、时长须从原始需求或用户明确补答取得。
    返回 user_message 时，将该文字原样转给用户并等待补答。
    单流 VLAN 广播的明确中文补答可逐字传入 answers.vlan_reply，保留原始 requirement。
    若因助手推断的 requirements 返回 E_METHOD_GAP，使用仅含 vlan_reply 的 answers 重试。
    用户确实提出的额外条件应保留，并告知工具返回的能力缺口。

    优先匹配 RFC 方法，其次厂商高层配方，特殊场景再查看能覆盖需求的具体目录方案。
    lab 可选择 list_methods 列出的常用两口台架。返回 questions 时将问题一次转述给用户，
    等待补答。example 仅用于说明格式，不能作为实际配置。
    """
    try:
        answers = _with_lab(lab, requirement, answers)
        intent, payload, draft = _resolve(requirement, answers)
        if intent is not None:
            resolved = replace(draft, fields=intent.to_dict(), questions=())
            return {**_draft_payload(resolved), "ok": True, "complete": True,
                    "requirements": requirement_scope(requirement, answers)}
        if payload.get("error", {}).get("code") == "E_INTAKE_INCOMPLETE":
            payload["ok"] = True
        return payload
    except (CatalogError, CaseError, IntentError) as exc:
        result = _error_payload(exc, requirement, answers)
        if isinstance(exc, (BenchmarkInProtocols, UnknownAnswerFields)):
            result["error"]["message"] += " 首次调用 ask 时只传用户原始 requirement。"
            try:
                _, raw_only, _ = _resolve(requirement, None)
            except (CatalogError, CaseError, IntentError):
                return result
            questions = raw_only.get("questions", [])
            if [question["field"] for question in questions] == ["link_speed_bps"]:
                result["raw_only_diagnostic"] = {"requirement": requirement, "questions": questions}
        return result

@mcp.tool()
def stc_orch_prepare(requirement: str, answers: dict[str, Any] | None = None,
                     out_dir: str = "", lab: str = "") -> dict[str, Any]:
    """需求 + 回答 → 用例（case.md）、方法卡、拓扑（mermaid）、执行计划（不连机箱）。

    requirement 必须逐字传入用户的原始完整需求；不要用摘要或补答替换。
    首次解析使用 stc_orch_ask，只传 requirement。RFC2544 等测试标准留在原文。
    ask 已返回 complete 时，prepare 沿用相同的 requirement 和 answers。
    若只补时延单位，如用户说“毫秒”，传 answers={"latency_unit":"ms"}，由工具换算。
    方法卡明确声明的默认参数由工具填写。answers 仅传实际确认的补答。
    protocols、metrics、constraints 是 answers.requirements 内的字符串数组，示例：
    {"requirements":{"protocols":[],"metrics":["throughput"],"constraints":[]}}。
    link_speed_bps、duration_sec 等数值填 JSON 数字；端口、MAC、机箱地址填字符串，
    rx_ports 填端口字符串数组。输入仍缺项时返回 E_INTAKE_INCOMPLETE 和剩余问题。
    VLAN 功能测试的帧长、速率、时长须由用户明确确认。单流 VLAN 广播可使用 answers.vlan_reply
    传用户逐字补答，并沿用原始 requirement。
    额外字段仅由模型推断且导致 E_METHOD_GAP 时，使用仅含 vlan_reply 的 answers 重试。
    ``out_dir`` 留空时，默认写入发布目录下的 ``output/mcp-cases/<时间戳>``。
    """
    try:
        answers = _with_lab(lab, requirement, answers)
        intent, ask_payload, draft = _resolve(requirement, answers)
        if intent is None:
            if ask_payload.get("route") and ask_payload["ok"]:
                target = Path(out_dir) if out_dir else _out_dir("mcp-cases")
                generic_case, files = _prepare_toolkit(draft, answers, target)
                if generic_case.get("custom_method"):
                    message = "已保存专用测试草案。适用方法和可执行性有待验证，测试尚未运行。"
                elif ask_payload["recipe"] == "discover":
                    message = "已保存能力查找草案。可用方法有待核实，测试尚未运行。"
                else:
                    message = "已保存测试用例和计划预览。测试尚未运行。"
                message += (f"\n\n- 方案文件 `{files['toolkit_plan']}`"
                            f"\n- 用例文件 `{files['toolkit_case']}`")
                ask_payload.update(case=generic_case, files=files,
                                   case_md=Path(files["toolkit_plan"]).read_text(encoding="utf-8"),
                                   user_message=message)
            return ask_payload
        assumptions = filter_assumptions(list(draft.assumptions), answers)
        plan = build_plan(intent, _catalog())
        target = Path(out_dir) if out_dir else _out_dir("mcp-cases")
        paths = write_case(intent, plan.entry, plan, target, assumptions=assumptions,
                           requirement=draft.requirement, answers=answers)
        return {
            "ok": True,
            "intent": intent.to_dict(),
            "case": load_case(paths["case_json"]),
            "case_md": paths["case_md"].read_text(encoding="utf-8"),
            "plan_summary": plan.summary(),
            "files": {key: str(path) for key, path in paths.items()},
            "user_message": ("已保存测试用例和计划预览。测试尚未运行。\n\n"
                             f"- 用例文档 `{paths['case_md']}`\n"
                             f"- 用例文件 `{paths['case_json']}`\n"
                             f"- 拓扑文件 `{paths['topology']}`"),
        }
    except (IntentError, PlanError, CatalogError, CaseError) as exc:
        return _error_payload(exc, requirement, answers)


_PLAN_ARTIFACT = r"(?:测试)?(?:用例|方案|计划)"
_PLAN_ACTION = rf"(?:生成|编写|准备|制定|展示|查看)\s*(?:一[份个套]\s*)?{_PLAN_ARTIFACT}"
_PREPARE_REQUEST = re.compile(
    rf"{_PLAN_ACTION}"
    rf"|(?:给我|先|想|只想)\s*(?:看一看|看看|看下|看一下|看)\s*"
    rf"(?:[^，。；;！!？?\n]{{0,38}}?的\s*)?(?:这[个份]|一[个份])?\s*{_PLAN_ARTIFACT}"
    rf"|(?:把\s*)?{_PLAN_ARTIFACT}\s*给我看|(?:给我|给出)\s*(?:一[份个套])?\s*{_PLAN_ARTIFACT}"
    rf"|(?:只(?:需|要)?|仅(?:需|要)?)\s*{_PLAN_ARTIFACT}"
    r"|\b(?:generate|prepare|draft|show)\s+(?:me\s+)?(?:a\s+|the\s+)?(?:test case|test plan)\b",
    re.I,
)
_NO_EXECUTION = re.compile(
    r"(?:别|不要|不必|不用|无需|不需要|暂不|先不)\s*(?:实际|现在|真的)?\s*"
    r"(?:执行|运行|发流|跑)(?!\s*(?:真机|实机))"
    rf"|(?:只|仅)(?:需|要)?\s*{_PLAN_ACTION}"
    r"|(?:^|[，,。；;])\s*不(?:执行|运行|发流)"
    r"|\b(?:do not|don't|no need to)\s+(?:run|execute)\b|\b(?:test case|test plan)\s+only\b",
    re.I,
)
_NO_NATIVE_EXECUTION = re.compile(
    r"(?:别|不要|不必|不用|无需|不需要|暂不|先不|不)\s*"
    r"(?:真机\s*(?:执行|运行|发流|测试)|(?:连|接|执行|运行|发流|跑)\s*(?:真机|实机))")
_OFFLINE_EXECUTION = re.compile(r"(?:离线|模拟)\s*(?:演练|执行|运行|跑|开测)")
_RUN_REQUEST = re.compile(
    r"(?:^|[，,。；;！!\n]|并且?|然后|接着|随后)\s*"
    r"(?:请|帮我)?\s*(?:(?:现在|直接|立即|开始|实际|先)\s*)*"
    r"(?:(?:就)?按(?:这个|该|此|本次)?(?:测试)?用例\s*)?"
    r"(?:(?:离线|模拟)\s*(?:演练|执行|运行|跑(?:一下|一遍|一次|吧)|开测)"
    r"|执行|运行|跑(?:一下|一遍|一次|吧)|开跑|开测)"
    r"(?!\s*(?:(?:这个|该|此|本次)?(?:测试|用例)\s*)?前|\s*条件|\s*步骤|\s*计划)"
    r"|(?:^|[，,。；;！!\n]|\band\b|\bthen\b)\s*"
    r"(?:please\s+)?(?:run|execute)\b(?!\s+(?:before|if|steps|plan)\b)",
    re.I,
)
_CONDITIONAL_RUN = re.compile(r"如果|如需|等我|待我|确认后|准备好后|\bif\b|\bwhen\b", re.I)


def _requires_offline(text: str) -> bool:
    return bool(_NO_NATIVE_EXECUTION.search(text) or any(
        _OFFLINE_EXECUTION.search(match[0]) for match in _RUN_REQUEST.finditer(text)))


def _explicit_run_request(text: str, fake: bool) -> bool:
    if _NO_EXECUTION.search(text) or (not fake and _requires_offline(text)):
        return False
    return any(not _CONDITIONAL_RUN.search(sentence[:match.end()])
               for sentence in re.split(r"[。；;！!？?\n]", text)
               for match in _RUN_REQUEST.finditer(sentence))


def _requires_prepare_only(text: str, fake: bool) -> bool:
    return bool(_NO_EXECUTION.search(text) or (
        _PREPARE_REQUEST.search(text) and not _explicit_run_request(text, fake)))


@mcp.tool()
async def stc_orch_run(requirement: str = "",
                       answers: dict[str, Any] | None = None,
                       fake: bool = True, out_dir: str = "",
                       margin_sec: float = 0.3,
                       case: str = "",
                       background: bool = False, lab: str = "",
                       execution_request: str = "",
                       synthetic_evidence: dict[str, Any] | str | None = None) -> dict[str, Any]:
    """需求 → 用例 → 计划 → 执行 → 证据 → 判定 → 中文报告（一条链跑完）。

    默认 fake=True，离线执行无设备副作用。用户已授权的真机测试显式传 fake=false。
    可传已保存 case，或传 requirement/answers，由本工具保存用例后立即执行。
    用户只要求生成或查看用例时使用 stc_orch_prepare。若用户后来明确要求运行这种
    已保存用例，传 case，并在 execution_request 逐字传入用户后续的执行指令。
    只读发现匹配完整厂商高层配方时，返回 continuation.arguments 供继续调用本工具，
    如有缺参，先集中补齐 continuation.questions。
    用户要求离线回放 VLAN 合成观测时，传已保存 case、fake=true 和 synthetic_evidence。
    有原始 JSON 时，将全文逐字传为字符串，由工具检查重复键。已有结构化观测可传对象。
    回放仅同步完成，输出逐口聚合计数结果、证据和报告，产品验收为 NOT_EVALUATED。
    以 background=True 启动耗时任务，通过 status/stop 查询和取消。
    返回 ``status``（COMPLETED/PASS/DRY-RUN/FAIL/INCONCLUSIVE）、逐帧结果、报告/证据/用例路径。
    """
    global _ACTIVE_RUN
    try:
        if synthetic_evidence is not None and (not fake or not case or background):
            raise CaseError("合成观测回放需要已保存的 VLAN 用例、fake=true 和同步调用",
                            code="E_VLAN_REPLAY_SCOPE")
        if not fake and os.environ.get("STC_OFFLINE_ONLY") == "1":
            raise CaseError("当前会话仅允许离线验证，请使用 fake=true", code="E_OFFLINE_ONLY")
        if _ACTIVE_RUN is not None:
            raise CaseError("已有测试运行，请待其完成或停止后再启动", code="E_RUN_BUSY")
        if case and (requirement or answers or lab):
            raise CaseError("使用已保存的 case 时不能同时指定新需求、台架或补答",
                            code="E_CASE_ARG_CONFLICT")
        if not fake and (_requires_offline(requirement) or _requires_offline(execution_request)):
            raise CaseError("当前需求仅允许离线运行，请使用 fake=true。", code="E_OFFLINE_ONLY")
        if _requires_prepare_only(requirement, fake):
            raise CaseError("本次需求只要求准备或查看用例，请调用 stc_orch_prepare。",
                            code="E_PREPARE_ONLY")
        target = Path(out_dir) if out_dir else _out_dir("mcp-runs")
        plan = None
        if case and is_toolkit_case(case):
            case_payload = load_toolkit_case(case)
            validate_toolkit_case(case_payload)
            draft = parse_requirement(case_payload["requirement"], _catalog())
            validate_toolkit_case(case_payload, draft)
            if case_payload.get("questions"):
                if select_generic(draft, case_payload["answers"]) == VLAN_RECIPE:
                    _, ask_payload, _ = _resolve(draft.requirement, case_payload["answers"])
                    if "user_message" in ask_payload:
                        return ask_payload
                return {"ok": False, "questions": case_payload["questions"],
                        "error": {"code": "E_INTAKE_INCOMPLETE", "message": "需要补齐用例参数"}}
            case_path = Path(case)
            if case_path.is_dir():
                case_path = case_path / "toolkit-case.json"
            case_paths = {"case": case_path}
        elif case:
            case_payload = load_case(case)
            validate_case(case_payload)
            _, plan = plan_from_case(case_payload, _catalog())
            case_path = Path(case)
            if case_path.is_dir():
                case_path = case_path / "case.json"
            case_paths = {"case": case_path}
        elif requirement:
            answers = _with_lab(lab, requirement, answers)
            resolved, ask_payload, draft = _resolve(
                requirement, answers, require_link_speed=not fake)
            if resolved is None:
                if not ask_payload.get("route") or not ask_payload["ok"]:
                    return ask_payload
                case_payload, files = _prepare_toolkit(draft, answers, target)
                case_paths = {name: Path(path) for name, path in files.items()}
            else:
                plan = build_plan(resolved, _catalog())
                case_paths = write_case(
                    resolved, plan.entry, plan, target,
                    assumptions=filter_assumptions(list(draft.assumptions), answers),
                    requirement=draft.requirement, answers=answers)
                case_payload = load_case(case_paths["case_json"])
        else:
            raise CaseError("需要 requirement 或 case", code="E_CASE_REQUIRED")
        if case:
            saved_requirement = case_payload.get("requirement", "")
            if not fake and _requires_offline(saved_requirement):
                raise CaseError("保存的需求仅允许离线运行，请使用 fake=true。",
                                code="E_OFFLINE_ONLY")
            if (synthetic_evidence is None and _requires_prepare_only(saved_requirement, fake)
                    and not _explicit_run_request(execution_request, fake)):
                raise CaseError("此用例只要求准备或查看。用户之后明确要求运行时，"
                                "请在 execution_request 逐字提供该指令。", code="E_PREPARE_ONLY")
        if synthetic_evidence is not None:
            evidence = synthetic_evidence
            if isinstance(evidence, str):
                evidence = parse_vlan_evidence(evidence)
            try:
                result, report, paths = write_vlan_replay(case_payload, evidence, target)
            except OSError as exc:
                raise CaseError(f"无法保存合成观测回放产物：{exc}") from exc
            return {
                "ok": True, "status": "SYNTHETIC_REPLAY", **result,
                "user_message": (f"合成逐口计数结果为 {result['synthetic_status']}。"
                                 f"{result['count_scope']}"
                                 f"产品验收：{product_status_text(result['acceptance_status'])}。"
                                 f"\n回放报告：{paths['report']}"),
                "report_md": report,
                "files": {**{key: str(path) for key, path in case_paths.items()}, **paths},
            }
        mode = "fake" if fake else "native"
        cancel_event = asyncio.Event()
        if background:
            run_id = "run-" + uuid.uuid4().hex[:10]
            target.mkdir(parents=True, exist_ok=True)
            files = {key: str(path) for key, path in case_paths.items()}
            _RUNS[run_id] = {
                "cancel": cancel_event, "target": str(target),
                "case": case_payload, "case_files": files,
                "status": "RUNNING", "started_at": time.monotonic(),
            }
            _ACTIVE_RUN = run_id
            _RUNS[run_id]["task"] = asyncio.create_task(_background_run(
                run_id, plan, mode, target, margin_sec, cancel_event,
                case_payload, case_paths))
            return {
                "ok": True, "run_id": run_id, "status": "RUNNING",
                "case": case_payload, "files": files,
                "next": [f"stc_orch_status(run_id='{run_id}', wait_sec=45)",
                         f"stc_orch_stop(run_id='{run_id}')"],
            }
        _ACTIVE_RUN = "synchronous"
        try:
            return await _run_selected(
                plan, mode, target, margin_sec, cancel_event, case_payload, case_paths)
        finally:
            _ACTIVE_RUN = None
    except (IntentError, PlanError, CatalogError, CaseError,
            McpClientError) as exc:
        return _error_payload(exc, requirement, answers)


@mcp.tool()
async def stc_orch_status(run_id: str, wait_sec: float = 0) -> dict[str, Any]:
    """查询后台运行（``stc_orch_run(background=True)``）的状态与产物。

    finished=false 时任务仍在进行，等待报告可传 wait_sec=45。finished=true 时
    本次任务已经结束，直接向用户报告返回的判定、产物或错误。成功产出报告时
    status 表示该测试的结果（例如 DRY-RUN），文件路径在 files 中。
    wait_sec=0 立即查询，允许范围 0..60 秒。
    """
    entry = _RUNS.get(run_id)
    if entry is None:
        return {"ok": False,
                "error": {"code": "E_RUN_NOT_FOUND",
                          "message": f"未知 run_id：{run_id}"}}
    if not 0 <= wait_sec <= 60:
        return {"ok": False, "error": {"code": "E_INPUT_INVALID",
                                       "message": "wait_sec 需在 0 到 60 秒之间"}}
    task = entry.get("task")
    if wait_sec and task is not None and "payload" not in entry:
        await asyncio.wait({task}, timeout=wait_sec)
    elapsed = round(entry.get("finished_at", time.monotonic()) - entry["started_at"], 1)
    if "payload" in entry:
        return {"ok": True, "run_id": run_id, **entry["payload"],
                "elapsed_sec": elapsed, "finished": True}
    return {"ok": True, "run_id": run_id, "finished": False,
            "status": "STOPPING" if entry["cancel"].is_set() else "RUNNING",
            "elapsed_sec": elapsed,
            "next": [f"stc_orch_status(run_id='{run_id}', wait_sec=45)",
                     f"stc_orch_stop(run_id='{run_id}')"]}


@mcp.tool()
async def stc_orch_stop(run_id: str, timeout_sec: float = 90.0) -> dict[str, Any]:
    """请求停止后台运行：置取消标记 → 当前轮结束后停流、确认、释放端口。

    停止不是立即中断：执行器在每次 apply/start/停止之间检查取消标记；
    已确认停止后返回最终判定；超时则返回 ``STOPPING`` 供继续查询。
    """
    entry = _RUNS.get(run_id)
    if entry is None:
        return {"ok": False,
                "error": {"code": "E_RUN_NOT_FOUND",
                          "message": f"未知 run_id：{run_id}"}}
    if "payload" in entry:
        return await stc_orch_status(run_id)
    entry["cancel"].set()
    task = entry.get("task")
    if task is not None:
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout_sec)
        except asyncio.TimeoutError:
            return {"ok": True, "run_id": run_id, "status": "STOPPING",
                    "next": [f"stc_orch_status(run_id='{run_id}')"]}
    return {**await stc_orch_status(run_id), "stop_requested": True}


def main() -> None:
    """Run the orchestrator MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
