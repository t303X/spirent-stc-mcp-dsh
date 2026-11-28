"""Toolkit case snapshots, bounded offline discovery and evidence reports."""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from .case import CASE_JSON_FILENAME, CaseError
from .custom_design import IP_FORWARDING, course_design, relative_loss_design
from .generic_plan import (
    HLT_DURATION_MAX,
    discovery_hlt_match,
    generic_plan,
    rfc_method_gap,
    scope_gap,
    select_generic,
)
from .intake import (
    Draft,
    filter_assumptions,
    parse_requirement,
    relative_load_design_note,
    relative_load_increase_pct,
    requirement_scope,
    saved_scope_matches,
)
from .intent import IntentError
from .mcp_client import McpClientError
from .vlan_plan import COUNT_SCOPE

TOOLKIT_CASE_SCHEMA_VERSION = "2.0"
TOOLKIT_CASE_FILENAME = "toolkit-case.json"
TOOLKIT_RESULT_FILENAME = "toolkit-result.json"
TOOLKIT_REPORT_FILENAME = "toolkit-report.md"

OFFLINE_STATUS = "TOOLKIT-DRY-RUN"
INCONCLUSIVE = "INCONCLUSIVE"
TOOLKIT_CASE_KIND = "toolkit"
REVISION_START = 1
_REQUIRED_FIELDS: tuple[str, ...] = (
    "case_kind", "schema_version", "case_id", "revision", "created_at",
    "requirement", "answers", "routes", "queries", "steps", "assertions",
    "evidence", "verdict_policy",
)

_ASSERTIONS: tuple[str, ...] = (
    "A1 需要目录检索时，每个检索词至少命中一个 catalog 条目；"
    "零命中记为 E_ENV_UNSUPPORTED",
    "A2 对象、关系和属性语义必须与需求一致（方向、单播/广播、速率单位、时长、阈值）",
    "A3 仅在准备了明确可执行方案后验证其实际写操作",
    "A4 真机执行前须有对应验证证据。HLTAPI 核对已安装配方和现场记录；目录执行核对 "
    "api_verification.json 的六组状态和 catalog 绑定",
    "A5 结论只能引用仪表原始读数；离线只能 "
    "TOOLKIT-DRY-RUN，缺证据记 INCONCLUSIVE，不得声称 PASS",
)

_EVIDENCE: tuple[dict[str, str], ...] = (
    {"field": "receipts", "source": "本文件 receipts[]",
     "meaning": "每次 tool 调用的参数与 ok/错误码，可逐条复核"},
    {"field": "knowledge.describe", "source": "目录元数据",
     "meaning": "对象类型、可写属性、父子关系与 executable 状态"},
    {"field": "knowledge.examples", "source": "厂商样例索引",
     "meaning": "官方 Tcl 样例中的真实调用序列"},
    {"field": "knowledge.recipes", "source": "已安装配方",
     "meaning": "已安装 HLT 执行定义或目录操作参考"},
    {"field": "result_rows", "source": "仪表读数（真机阶段）",
     "meaning": "计数/状态原始行；没有它就不能出结论"},
)


def _case_id(requirement: str, answers: dict[str, Any] | None) -> str:
    payload = json.dumps({"requirement": requirement, "answers": answers or {}},
                         sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:6].upper()
    return f"TC-TOOLKIT-{digest}"


def _queries(routes: list[dict[str, Any]]) -> list[str]:
    queries: list[str] = []
    for route in routes:
        for term in route.get("searches", []):
            if term not in queries:
                queries.append(str(term))
    return queries


def validate_toolkit_case(case: dict[str, Any], draft: Draft | None = None) -> None:
    """Validate a prepared toolkit case (schema v2, revision and snapshot)."""
    if not isinstance(case, dict):
        raise CaseError("toolkit 用例必须是 JSON 对象")
    if case.get("schema_version") == "1.0" or "spec_hash" in case:
        raise CaseError(
            "旧版 toolkit 用例（schema 1.0 / spec_hash）；"
            "请重新运行 prepare 生成新版用例")
    if case.get("case_kind") != TOOLKIT_CASE_KIND:
        raise CaseError("不是 toolkit 用例：case_kind 缺失或不为 toolkit")
    if case.get("schema_version") != TOOLKIT_CASE_SCHEMA_VERSION:
        raise CaseError(
            f"toolkit 用例 schema_version={case.get('schema_version')!r} "
            f"与当前 {TOOLKIT_CASE_SCHEMA_VERSION!r} 不一致，请重新 prepare")
    missing = [key for key in _REQUIRED_FIELDS if key not in case]
    if missing:
        raise CaseError(f"toolkit 用例缺少字段：{missing}")
    revision = case.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise CaseError(f"toolkit 用例 revision 必须是 >=1 的整数，实际 {revision!r}")

    if not isinstance(case["requirement"], str) or not isinstance(case["answers"], dict):
        raise CaseError("通用用例的原始需求与输入参数字段格式不正确")
    if draft is not None:
        answers = case["answers"]
        try:
            recipe = select_generic(draft, answers)
            if not recipe:
                raise IntentError("当前需求重新解析不再匹配已保存用例")
            scope = requirement_scope(draft.requirement, answers)
            resolved, _ = generic_plan(draft, answers, recipe)
        except (CaseError, IntentError) as exc:
            raise CaseError(f"保存需求无法按当前规则重建，请重新 prepare：{exc}",
                            code="E_CASE_STALE") from exc
        if "requirements" in case and not saved_scope_matches(
                case["requirements"], scope, ipv4_plan=resolved is not None):
            raise CaseError("保存的需求约束已改变，请重新 prepare", code="E_CASE_STALE")
        if resolved != case.get("execution"):
            # R8 used a 15-second guard above the planned hardware window. Only
            # accept that exact historical plan and execute the rebuilt timing.
            previous = deepcopy(resolved)
            if previous and previous["recipe"] in {"traffic", "bgp_traffic", "ospf_traffic"}:
                for step in previous.get("trial_steps", previous["steps"]):
                    if step["id"] == "start" and step["args"].get("action") == "traffic_control":
                        params = step["args"]["params"]
                        params["duration"] = min(params["duration"] + 15, HLT_DURATION_MAX)
            if previous != case.get("execution"):
                raise CaseError("执行计划与保存需求及参数不一致，请重新 prepare",
                                code="E_CASE_STALE")
            case["execution"] = resolved


def is_toolkit_case(path: str | Path) -> bool:
    """True when *path* points at a toolkit-case document/directory."""
    candidate = Path(path)
    if candidate.is_dir():
        case_filenames = (CASE_JSON_FILENAME, TOOLKIT_CASE_FILENAME)
        if all((candidate / name).is_file() for name in case_filenames):
            raise CaseError("此目录保存了两种用例，请使用 prepare 返回的具体 case.json "
                            "或 toolkit-case.json 路径。", code="E_CASE_AMBIGUOUS")
        candidate = candidate / TOOLKIT_CASE_FILENAME
    if not candidate.is_file():
        return False
    try:
        data = json.loads(candidate.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and data.get("case_kind") == TOOLKIT_CASE_KIND


def load_toolkit_case(path: str | Path) -> dict[str, Any]:
    """Load a toolkit case from a directory or a JSON file."""
    candidate = Path(path)
    if candidate.is_dir():
        candidate = candidate / TOOLKIT_CASE_FILENAME
    try:
        data = json.loads(candidate.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise CaseError(f"无法读取 toolkit 用例 {candidate}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CaseError(
            f"toolkit 用例不是合法 JSON {candidate}: {exc}") from exc
    return data


def build_toolkit_case(draft: Draft, answers: dict[str, Any] | None = None,
                       revision: int = REVISION_START) -> dict[str, Any]:
    """Build the structured generic-API case for a routed requirement."""
    routes = [dict(item) for item in draft.toolkit_routes]
    scope = requirement_scope(draft.requirement, answers)
    queries = scope["protocols"] or _queries(routes)
    extra_terms = (answers or {}).get("search_terms", [])
    if (not isinstance(extra_terms, list) or len(extra_terms) > 5
            or not all(isinstance(term, str) and 0 < len(term.strip()) <= 80
                       for term in extra_terms)):
        raise CaseError("search_terms 必须是最多五个短检索词的数组")
    if extra_terms:
        queries = list(dict.fromkeys(term.strip() for term in extra_terms))
    elif not queries and select_generic(draft, answers) == "discover":
        text = draft.requirement
        terms = re.findall(r"\b[A-Za-z][A-Za-z0-9_.-]{1,63}\b", text)
        excluded = {"test", "check", "with", "whether", "using", "run", "packets"}
        queries = list(dict.fromkeys(term for term in terms if term.lower() not in excluded))[:3]
        if not queries:
            queries = [text[:80]]
    gap = rfc_method_gap(draft, answers) or scope_gap(draft, answers)
    if rfc_method_gap(draft, answers) and not extra_terms:
        numbers = re.findall(r"rfc[\s-]*(\d{3,5})(?!\d)", draft.requirement, re.I)
        numbers = numbers or ["2544"]
        queries = list(dict.fromkeys([*(f"RFC{n}" for n in numbers), *queries]))[:5]
    queries = queries[:5]
    steps: list[dict[str, Any]] = []
    for index, query in enumerate(queries, 1):
        steps.append({"id": f"K{index}", "phase": "discover", "query": query,
                      "requires_gate": False})
    case: dict[str, Any] = {
        "schema_version": TOOLKIT_CASE_SCHEMA_VERSION,
        "case_id": _case_id(draft.requirement, answers),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "requirement": draft.requirement,
        "route": "toolkit",
        "routes": routes,
        "queries": queries,
        "assumptions": filter_assumptions(list(draft.assumptions), answers or {}),
        "requirements": scope,
        "steps": steps,
        "assertions": list(_ASSERTIONS),
        "evidence": [dict(item) for item in _EVIDENCE],
        "verdict_policy": [
            "离线：TOOLKIT-DRY-RUN（不建议任何 DUT 结论）",
            "真机但闸门未解锁：INCONCLUSIVE",
            "真机且闸门已解锁、断言与证据齐全：按断言 PASS/FAIL",
        ],
        "note": "结构化用例不是执行授权：写操作仍受 toolkit 闸门与 dry_run 约束",
    }
    case["case_kind"] = TOOLKIT_CASE_KIND
    case["answers"] = dict(answers or {})
    case["revision"] = revision
    recipe = select_generic(draft, answers) or "discover"
    execution, questions = generic_plan(draft, answers, recipe)
    if execution is not None:
        case["execution"] = execution
        case["route"] = ("functional" if "vlan_broadcast_flows" in execution else
                         "catalog" if recipe == "catalog" else "hltapi")
        case["routes"] = [{"label": case["route"], "searches": [],
                           "why": execution.get("reason", "命中厂商高层配方")}]
        case["queries"] = []
        case["steps"] = execution["steps"]
        case["assertions"] = execution["criteria"]
        case["evidence"] = [{"field": "measurements", "source": "实际调用回执",
                             "meaning": ", ".join(execution["result_ids"])}]
        case["verdict_policy"] = ["只以配置的产品验收判据与实际回执得出结论"]
        if "vlan_broadcast_flows" in execution:
            case["assumptions"] = []
            case["assertions"] = [execution["functional_criteria"]]
            case["evidence"] = [{"field": "measurements", "source": "独立同窗逐流逐口观测",
                                 "meaning": execution["evidence_contract"]}]
            case["verdict_policy"] = ["计划预览不评价 DUT；真机计划待现场证据验证", COUNT_SCOPE]
    else:
        case["questions"] = [question.__dict__ for question in questions]
        if gap:
            case["capability_gap"] = gap
        if recipe == "discover" and (design := _custom_design(draft.requirement, answers)):
            case["capability_gap"] = gap or "现有已安装高层配方尚未覆盖完整需求。"
            case["custom_method"] = custom_method_brief(
                draft.requirement, answers, case["capability_gap"], design)
    return case


def _custom_design(requirement: str, answers: dict[str, Any] | None) -> dict[str, Any]:
    if note := relative_load_design_note(requirement, answers):
        return relative_loss_design(relative_load_increase_pct(requirement, answers), note)
    return course_design(requirement, answers)


def custom_method_brief(requirement: str, answers: dict[str, Any] | None,
                        gap: str, design: dict[str, Any] | None = None) -> dict[str, Any]:
    """Give the DSH agent the original inputs and a draft-only extension task."""
    numbers = dict.fromkeys(re.findall(r"rfc[\s-]*(\d{3,5})(?!\d)", requirement, re.I))
    note = relative_load_design_note(requirement, answers)
    return {
        "status": "DESIGN_REQUIRED",
        "requirement": requirement,
        "answers": answers or {},
        "capability_gap": gap,
        **(design or _custom_design(requirement, answers)),
        **({"design_note": note} if note else {}),
        "requested_rfc_sources": [f"https://www.rfc-editor.org/rfc/rfc{n}.html" for n in numbers],
        "deliverables": [
            "按原话逐项写出待测指标、单位、门槛和拓扑。列出适用 RFC 的条款与偏离项。",
            "给出厂商方法或已有操作、采样窗口、逐项判定和停止清理步骤。保留未解决的缺口。",
            "用达标、不达标和缺证据三组输入检查判定。方案、模拟结果与真机证据分别记录。",
        ],
    }


def render_discovery_case(case: dict[str, Any]) -> str:
    """Describe the bounded discovery plan using the normal entry point."""
    terms = "、".join(case["queries"]) or "待明确"
    gap = case.get("capability_gap", "还没有找到覆盖完整需求的方法。")
    scope = json.dumps(case.get("requirements", {}), ensure_ascii=False)
    if brief := case.get("custom_method"):
        return (f"# 测试设计草案\n\n{case['requirement']}\n\n{brief['capability_gap']}\n\n"
                f"需求条件：`{scope}`\n\n"
                + _render_course_design(brief))
    return (f"# 能力查找\n\n{case['requirement']}\n\n{gap}\n\n检索词：{terms}。\n\n"
            f"需求条件：`{scope}`\n\n"
            "通过编排入口先查找已安装高层配方和厂商样例；本次查找不连接设备。\n")


def _render_course_design(brief: dict[str, Any]) -> str:
    """Render the draft questions, measurement procedure and illustrative outcomes."""
    return "\n".join([
        "## 需确认的设计条件", "",
        *(f"- {item}" for item in brief["design_questions"]), "",
        "## 拓扑、步骤和证据", "",
        *(f"- {item}" for item in brief["topology_and_evidence"]), "",
        "## 模拟判定示例", "",
        *(f"- {label}：{brief['simulated_examples'][key]}"
          for key, label in (("pass", "达标"), ("fail", "不达标"), ("insufficient", "证据不足"))),
        "", "仅为设计示例，尚未执行和测量。", "",
        *(f"- 协议参考 {url}" for url in brief.get("protocol_references", [])),
    ])


def _summarize_hits(payload: dict[str, Any]) -> list[dict[str, Any]]:
    rows = payload.get("results") or []
    return [{"name": row.get("name"), "kind": row.get("kind"),
             "summary": row.get("description") or row.get("summary", "")}
            for row in rows[:5]]


async def run_offline(case: dict[str, Any], client: Any) -> dict[str, Any]:
    """Execute the offline steps deterministically and record every receipt."""
    receipts: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    knowledge: dict[str, Any] = {"search": [], "describe": [], "help": [],
                                 "examples": [], "recipes": []}
    candidates: list[dict[str, Any]] = []
    executed: list[str] = []

    async def attempt(step_id: str, tool: str, **args: Any) -> dict[str, Any] | None:
        try:
            payload = await client.call(tool, **args)
        except McpClientError as exc:
            error = {"step": step_id, "tool": tool, "code": exc.code,
                     "message": str(exc)}
            errors.append(error)
            receipts.append({"step": step_id, "tool": tool, "args": args,
                             "ok": False, "error": error})
            return None
        receipts.append({"step": step_id, "tool": tool, "args": args, "ok": True})
        return payload

    recipe_names: set[str] = set()
    queries = case["queries"][:5]
    requirement, answers = case["requirement"], case.get("answers", {})
    scope = case.get("requirements") or requirement_scope(requirement, answers)
    draft = parse_requirement(requirement, {})
    matched_hlt = None
    for index, query in enumerate(queries, 1):
        recipe = await attempt(f"K{index}.recipe", "stc_api_recipe", query=query)
        if recipe is not None:
            executed.append(f"K{index}.recipe")
            recipes = []
            for hit_index, row in enumerate((recipe.get("results") or [])[:2], 1):
                name = row.get("name")
                if name and name not in recipe_names:
                    recipe_names.add(name)
                    detail = await attempt(f"K{index}.r{hit_index}.recipe", "stc_api_recipe",
                                           name=name)
                    definition = detail.get("recipe") if detail else None
                    if isinstance(definition, dict):
                        recipes.append(definition)
                        if (definition.get("name") == name
                                and discovery_hlt_match(requirement, scope, answers,
                                                        definition, draft.fields)):
                            matched_hlt = definition
                            executed.append(f"K{index}")
                            break
            knowledge["recipes"].append({"query": query, "results": recipes})
        if matched_hlt:
            knowledge["matched_hlt"] = matched_hlt["name"]
            break

    remaining_queries = [] if matched_hlt else queries
    for index, query in enumerate(remaining_queries, 1):
        examples = await attempt(f"K{index}.examples", "stc_api_examples", query=query, limit=2)
        if examples is not None:
            executed.append(f"K{index}.examples")
            knowledge["examples"].append({
                "query": query, "results": (examples.get("results") or [])[:2],
            })
    descriptions: set[tuple[str, str]] = set()
    for index, query in enumerate(remaining_queries, 1):
        payload = await attempt(f"K{index}.search", "stc_api_search",
                                query=query, kind="any", limit=20)
        if payload is not None:
            executed.append(f"K{index}")
            executed.append(f"K{index}.search")
            knowledge["search"].append({"query": query, "count": payload.get("count", 0),
                                        "hits": _summarize_hits(payload)})
            if not payload.get("count"):
                errors.append({"step": f"K{index}.search", "tool": "stc_api_search",
                               "code": "E_ENV_UNSUPPORTED",
                               "message": (f"{query} 在当前目录无命中。"
                                           "继续检查厂商高层样例和配方。")})
            for hit_index, hit in enumerate(
                    (payload.get("results") or [])[:2], 1):
                name = str(hit.get("name", ""))
                if not name:
                    continue
                kind = str(hit.get("kind", "any"))
                if (kind, name) in descriptions:
                    continue
                descriptions.add((kind, name))
                desc = await attempt(
                    f"K{index}.h{hit_index}.describe", "stc_api_describe",
                    name=name, kind=kind)
                if desc is not None:
                    executed.append(f"K{index}.describe")
                    required_op = str(desc.get("required_op", "objects"))
                    executable = bool(desc.get("executable"))
                    candidates.append({"name": name, "kind": kind, "required_op": required_op,
                                       "executable": executable})
                    knowledge["describe"].append(desc)

    assertion_results = _assertion_results(knowledge, errors)
    capability_gap = case.get("capability_gap") or (
        "当前完整需求尚未选定可执行方法。可依据已安装高层配方、厂商样例与目录结果核对范围。")
    next_steps = [
        "先核对厂商高层配方，由编排器在当前已授权用例内执行。",
        "如果厂商高层无法覆盖，保留缺口，由专家入口评估明确的目录方案。",
        "编排器根据实测回执与显式验收判据出报告。",
    ]
    gate = {
        "closed": not any(item["executable"] for item in candidates),
        "candidates": candidates,
        "note": "executable=false 表示 toolkit 闸门未解锁：先跑 "
                "toolkit/scripts/verify_api.py（真机窗口期）",
    }
    continuation = {}
    if matched_hlt:
        recipe_id = f"vendor:{matched_hlt['name']}"
        capability_gap = f"已匹配已安装 HLT 配方 {recipe_id}，真机运行时核对对应现场记录。"
        gate = {"status": "not_checked", "note": (
            f"现场验证使用 toolkit/scripts/verify_hlt.py --recipe {recipe_id}。"
            "现场证据由执行时的 HLT 入口核对。")}
        recipe_answers = {key: value for key, value in answers.items() if key != "search_terms"}
        recipe_answers.update(recipe="vendor", vendor_recipe=matched_hlt)
        continuation = {"arguments": {"requirement": requirement, "answers": recipe_answers}}
        try:
            prepared = build_toolkit_case(draft, recipe_answers)
        except CaseError as exc:
            continuation.update(status="blocked",
                                error={"code": exc.code, "message": str(exc)})
            next_steps = [str(exc)]
        else:
            questions = prepared.get("questions", [])
            ready = "execution" in prepared
            continuation.update(status="ready" if ready else "needs_input", questions=questions)
            next_steps = (["直接使用 continuation.arguments 调用 stc_orch_run；"
                           "按已有授权明确选择运行模式。"] if ready else
                          ["一次补齐 continuation.questions，再使用 continuation.arguments 继续。"])
        next_steps.append(gate["note"])
    status = INCONCLUSIVE if errors else OFFLINE_STATUS
    return {
        "schema_version": case.get("schema_version", TOOLKIT_CASE_SCHEMA_VERSION),
        "case_id": case.get("case_id", ""),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "requirement": case.get("requirement", ""),
        "routes": case.get("routes", []),
        "queries": case.get("queries", []),
        "status": status,
        "measurement_status": "NOT_MEASURED",
        "acceptance_status": "NOT_EVALUATED",
        "capability_gap": capability_gap,
        "gate": gate,
        "knowledge": knowledge,
        "steps": case.get("steps", []),
        "executed_steps": executed,
        "pending_steps": [],
        "receipts": receipts,
        "errors": errors,
        "assertions": case.get("assertions", []),
        "assertion_results": assertion_results,
        "evidence": case.get("evidence", []),
        "next_steps": next_steps,
        **({"custom_method": custom_method_brief(requirement, answers, capability_gap)}
           if not matched_hlt and all(e["code"] == "E_ENV_UNSUPPORTED" for e in errors) else {}),
        **({"continuation": continuation} if continuation else {}),
    }


def _assertion_results(knowledge: dict[str, Any],
                       errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Record which contract assertions the offline runner could evaluate."""
    search = knowledge.get("search", [])
    counts = [int(item.get("count", 0) or 0) for item in search]
    a1 = "passed" if counts and all(count > 0 for count in counts) else "failed"
    detail = ", ".join(
        f"{item.get('query')}={item.get('count')}" for item in search)
    catalog = {"id": "A1", "status": a1,
               "detail": f"检索命中数：{detail}" if detail else "没有检索步骤"}
    if matched_hlt := knowledge.get("matched_hlt"):
        catalog.update(status="not_applicable", detail=f"已匹配已安装高层配方 {matched_hlt}")
    return [
        catalog,
        {"id": "A2", "status": "not_evaluated",
         "detail": "属性语义需在真机执行前由执行者逐条核对"},
        {"id": "A3", "status": "not_evaluated",
         "detail": "目录操作在执行时检查 dry_run 和 lint"},
        {"id": "A4", "status": "not_evaluated",
         "detail": "闸门在真机执行阶段检查；离线不解锁"},
        {"id": "A5", "status": "passed" if not errors else "failed",
         "detail": f"离线步骤错误数：{len(errors)}"},
    ]


def result_stub(case: dict[str, Any], error: dict[str, Any]) -> dict[str, Any]:
    """Minimal INCONCLUSIVE result when the toolkit server is unreachable."""
    pending = [step["id"] for step in case.get("steps", [])
               if step.get("requires_gate")]
    return {
        "schema_version": case.get("schema_version", TOOLKIT_CASE_SCHEMA_VERSION),
        "case_id": case.get("case_id", ""),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "requirement": case.get("requirement", ""),
        "routes": case.get("routes", []),
        "queries": case.get("queries", []),
        "status": INCONCLUSIVE,
        "gate": {"closed": True, "candidates": [],
                 "note": "toolkit server 不可达，未执行任何离线步骤"},
        "knowledge": {"search": [], "describe": [], "help": [],
                      "examples": [], "recipes": []},
        "steps": case.get("steps", []),
        "executed_steps": [],
        "pending_steps": pending,
        "receipts": [],
        "errors": [error],
        "assertions": case.get("assertions", []),
        "assertion_results": [],
        "evidence": case.get("evidence", []),
        "next_steps": ["检查 toolkit 安装与 PYTHONPATH 后重试"],
    }



def render_generic_case(case: dict[str, Any]) -> str:
    """Render the readable method, topology, execution and acceptance from the snapshot."""
    plan = case["execution"]
    if "vlan_broadcast_flows" in plan:
        return _render_vlan_case(case, plan)
    recipe = plan["recipe"]
    roles = plan.get("address_caching_roles") or plan.get("address_learning_roles")
    lines = [f"# 测试用例 {case['case_id']} · r{case['revision']}", "",
             case["requirement"], "", "## 方法与适用范围", ""]
    if plan.get("reason"):
        lines.append(plan["reason"])
    elif recipe == "traffic":
        lines.append("厂商 HLTAPI 固定负载逐流收发测量，逐流结果与预期收包端口核对。")
    elif recipe == "dhcpv4":
        lines.append("厂商 HLTAPI DHCPv4 单客户端组地址获取与释放观察。")
    else:
        lines.append(f"厂商 HLTAPI {recipe.upper()} 邻居建立及关闭状态读取。")
    ip_forwarding = (recipe == "traffic"
                     and IP_FORWARDING.search(case["requirement"].lower()) is not None)
    if ip_forwarding:
        lines.append("两端位于不同三层子网，入方向以 DUT 网关 MAC 为目的 MAC。"
                     "通过指定出口的逐流接收观测定向可达性。")
    if plan.get("search"):
        spec = plan["search"]
        lines.extend(["", f"工程吞吐搜索验证 {spec['low']}..{spec['high']}% 的零丢包工作点，"
                      f"最多 {spec['max_rounds']} 轮，终验 {spec['final_duration_sec']} 秒。"])
    lines.extend(["", "## 拓扑", "", "```text"])
    if plan.get("protocol_port"):
        lines.append(f"TestCenter {plan['protocol_port']} ↔ DUT 协议邻居")
    streams = [step["args"]["params"] for step in plan["steps"]
               if step["tool"] == "stc_hlt_action" and step["args"]["action"] == "traffic_config"]
    if roles:
        test, learning, monitor = (roles[key] for key in ("test", "learning", "monitor"))
        lines.append(f"学习：{learning['port']} → DUT → {test['port']}")
        lines.append(f"验证：{test['port']} → DUT → {learning['port']}")
        lines.append(f"泛洪监视：DUT → {monitor['port']}")
        lines.append(f"设备 MAC：测试 {test['device_mac']}，学习 {learning['device_mac']}")
    elif streams:
        for stream in streams:
            lines.append(f"TestCenter {stream['tx']} → DUT → TestCenter {stream['rx']}")
            if ip_forwarding:
                attrs = stream["attrs"]
                family = attrs["l3_protocol"]
                source, target = (("ipv6_src_addr", "ipv6_dst_addr") if family == "ipv6"
                                  else ("ip_src_addr", "ip_dst_addr"))
                lines.append(f"{family.upper()} {attrs[source]} → {attrs[target]}，"
                             f"入方向网关 MAC {attrs['mac_dst']}")
    else:
        for port in plan["ports"]:
            lines.append(f"TestCenter {port} ↔ DUT 对应端口")
    dut = ("DUT 对端已配置 DHCPv4 服务，客户端经无 VLAN 标签的以太网连接。"
           if recipe == "dhcpv4" else "DUT 已具备本次转发或建邻配置。")
    lines.extend(["```", "", "## 前置条件", "",
                  f"- 指定机箱 {plan['chassis']}，接线与端口范围一致。",
                  "- 对应操作、端口映射和状态字段已有现场验证记录。",
                  f"- 用户授权本次具体用例。{dut}",
                  "", "## 执行步骤", ""])
    if recipe == "dhcpv4":
        lines.append("- 固定采用 DHCPoE、广播标志、重试 4 次、"
                     "并发待解析会话数 1000，客户端 MAC 逐个递增 1。")
    if roles:
        lines.append("- 三端口接入同一隔离的无标签广播域。变动学习地址由仪表序列生成。")
        if "address_learning_roles" in plan:
            lines.append("- 学习帧率按用例搜索范围逐档测量，验证帧负载由仪表序列产生。")
        else:
            lines.append("- 学习帧率由用例设置，验证帧负载由仪表序列产生。")
        lines.append("- 用例中的老化时间供仪表安排等待；DUT 实际 MAC 表老化设置需已核实。")
    trial = plan["steps"] + plan.get("trial_steps", [])
    steps = trial + [step for step in plan["stop"] if step not in trial] + plan.get("collect", [])
    for step in steps:
        args = step["args"]
        if step["tool"] == "stc_hlt_action":
            label, args = args["action"], args["params"]
        else:
            label = args.get("command", step["tool"])
        encoded = json.dumps(args, ensure_ascii=False)
        wait = step.get("until")
        observe = (f"；{wait['timeout_sec']} 秒内观测 {wait['path']} = {wait['equals']}"
                   if wait else "")
        if wait and wait.get("accept_last_sample"):
            observe += "；到达窗口时记录最后有效的绑定计数"
        lines.append(f"- {step['id']} · {label} `{encoded}`{observe}")
    lines.extend(["", "## 测量与产品验收条件", "",
                  f"- 实际测量证据步骤：{', '.join(plan['result_ids'])}。"])
    if "address_capacity_min" in plan:
        lines.append(f"- 产品最低容量：{plan['address_capacity_min']} 个地址"
                     "（按现场验证的结果表地址口径）。以每试次有效通过点与已知失败边界核对。")
    elif "learning_rate_fps_min" in plan:
        lines.append(f"- 产品最低学习帧率：{plan['learning_rate_fps_min']} fps。"
                     "各试次都需有经现场验证的实测通过证据。")
    elif plan["criteria"]:
        for criterion in plan["criteria"]:
            bounds = ", ".join(f"{key} {criterion[key]}" for key in ("min", "max")
                               if key in criterion)
            lines.append(f"- {' / '.join(map(str, criterion['ref']))} 满足 {bounds}。")
    else:
        lines.append("- 本用例报告实测结果，产品验收为 NOT_EVALUATED。")
    for start, reads in plan["stop_checks"].items():
        lines.append(f"- {start} 的停止证据包括 {', '.join(reads)}，全部确认后才释放预约。")
    return "\n".join(lines) + "\n"


def _render_vlan_case(case: dict[str, Any], plan: dict[str, Any]) -> str:
    def tag(value: int | None) -> str:
        return "无标签" if value is None else f"VLAN {value}"

    lines = [f"# VLAN 转发功能方案 {case['case_id']} · r{case['revision']}", "",
             case["requirement"], "", f"{plan['reason']}（[IEEE 802.1Q]({plan['source_url']})）。",
             f"机箱 {plan['chassis']}，每流 {plan['frame_size']} 字节（含 FCS），"
             f"{plan['rate_fps']} 帧/秒，独立发送 {plan['duration_sec']:g} 秒。", "",
             "核实 DUT 各观察口的 VLAN 成员关系、入口 PVID 与出口标签设置。"
             "已知单播须在送流前核实目的 MAC 的静态或已学习 FDB 条目。", "",
             "## 逐流接线及观察", ""]
    for flow in plan["vlan_broadcast_flows"]:
        kind = "广播" if flow["frame_kind"] == "broadcast" else "已知单播"
        bridge_vlan = ""
        if flow.get("bridge_vlan_id") is not None and flow["vlan_id"] is None:
            bridge_vlan = f"，DUT 入口 PVID {flow['bridge_vlan_id']}"
        lines.append(f"- `{flow['flow_id']}` {kind}，发口 {flow['tx_port']}，"
                     f"{tag(flow['vlan_id'])}{bridge_vlan}，"
                     f"{flow['src_mac']} → {flow['dst_mac']}。")
        for port, role in flow["receivers"].items():
            expectation = (f"必收（{tag(role['vlan_id'])}）" if role["role"] == "required"
                           else "禁收（核对所有标签状态）")
            if role.get("member_vlan_id") is not None:
                expectation += f"，成员 VLAN {role['member_vlan_id']}"
            lines.append(f"  - {port} {expectation}。")
    lines.extend(["", "## 证据及判据", "", plan["evidence_contract"],
                  plan["functional_criteria"], "", COUNT_SCOPE, "",
                  f"真机执行待验证。{plan['native_gap']}"])
    return "\n".join(lines) + "\n"


def render_toolkit_report(result: dict[str, Any]) -> str:
    """Render discovery or a native generic test evidence report."""
    if result.get("mode") in {"native", "dry-run"}:
        lines = [f"# {result.get('route')} 测试报告", "",
                 f"- 需求：{result.get('requirement')}",
                 f"- 用例：{result.get('case_id')}",
                 f"- 执行状态：{result.get('execution_status')}",
                 f"- 测量状态：{result.get('measurement_status')}",
                 f"- 产品验收：{result.get('acceptance_status')}",
                 f"- 已释放：{result.get('released', '不适用')}", ""]
        for name, receipt in result.get("measurements", {}).items():
            if "requested_load" in receipt:
                unit = "fps" if receipt["load_unit"] == "rate_pps" else "% 线速"
                direction = f"{receipt.get('tx_port', '未知')} → {receipt.get('rx_port', '未知')}"
                lines.append(f"- {direction}，计划 {receipt['requested_load']} {unit}、"
                             f"{receipt['requested_duration_sec']} 秒。")
                if "observed_load" in receipt:
                    lines.append(f"  - 仪表读数换算为 {receipt['observed_load']:.6g} {unit}，"
                                 f"实发 {receipt['tx_duration_sec']} 秒。")
                if gap := receipt.get("measurement_gap"):
                    lines.append(f"  - 测量缺口：{gap}。")
            summary = {key: val for key, val in receipt.items() if key not in {"raw", "ok"}}
            lines.append(f"- {name}：`{json.dumps(summary, ensure_ascii=False)}`")
        for check in result.get("checks", []):
            if "note" in check:
                outcome = {True: "通过", False: "不通过", None: "边界不足以判定"}[check["passed"]]
                lines.append(f"- 最低容量 {check['min']} 个地址：{outcome}。{check['note']}")
            else:
                lines.append(f"- 判据 {check['ref']}：实测 {check['actual']}，"
                             f"通过={check['passed']}")
        search = result.get("search_outcome")
        if search:
            lines.append(f"- 吞吐搜索结束原因 {search['termination']}，剩余分辨率区间 "
                         f"{search['resolution_pct_points']} 个百分点，"
                         f"复测负载 {search['verified_offered_pct']}%。")
        for error in result.get("errors", []):
            lines.append(f"- {error.get('step')} `{error['code']}` {error['message']}")
        if result.get("mode") == "dry-run":
            lines.extend(["", "已生成计划预览。执行步骤数为 0，未产生实测数据。"])
            if plan := result.get("functional_plan"):
                lines.extend([f"方案包含 {len(plan['vlan_broadcast_flows'])} 条独立流。",
                              plan["evidence_contract"], plan["functional_criteria"], COUNT_SCOPE])
        else:
            lines.extend(["", "调用、耗时、计数和状态原始回执见 toolkit-result.json。"])
        return "\n".join(lines) + "\n"
    lines = [
        "# 通用 API 层（toolkit）测试报告",
        "",
        f"- 用例：`{result.get('case_id', '')}`",
        f"- 结论：**{result.get('status', '')}**",
        f"- 生成时间：{result.get('generated_at', '')}",
        "",
        "## 1. 需求与路线",
        "",
        f"{result.get('requirement', '')}",
        "",
        "| 路线 | 说明 | 检索词 |",
        "| --- | --- | --- |",
    ]
    for route in result.get("routes", []):
        lines.append(f"| {route.get('label', '')} | {route.get('why', '')} | "
                     f"{', '.join(str(item) for item in route.get('searches', []))} |")
    lines += ["", "## 2. 离线检索证据", ""]
    if brief := result.get("custom_method"):
        lines.append(brief["capability_gap"])
        if note := brief.get("design_note"):
            lines.append(note)
        lines.extend([*brief.get("requested_rfc_sources", []), ""])
        if brief.get("scenario"):
            lines.append(_render_course_design(brief))
    search = result.get("knowledge", {}).get("search", [])
    if search:
        lines += ["| 检索词 | 命中数 | 前几个对象 |", "| --- | --- | --- |"]
        for item in search:
            names = ", ".join(str(hit.get("name")) for hit in item.get("hits", []))
            lines.append(f"| {item.get('query')} | {item.get('count')} | {names} |")
    elif matched_hlt := result.get("knowledge", {}).get("matched_hlt"):
        lines.append(f"已匹配已安装高层配方 `{matched_hlt}`。")
    else:
        lines.append("本次没有可执行的检索（需求未命中 toolkit 路线）。")
    describe = result.get("knowledge", {}).get("describe", [])
    if describe:
        lines += ["", "| 对象 | kind | required_op | executable |",
                  "| --- | --- | --- | --- |"]
        for item in describe:
            lines.append(f"| {item.get('name')} | {item.get('kind')} | "
                         f"{item.get('required_op')} | {item.get('executable')} |")
    examples = result.get("knowledge", {}).get("examples", [])
    if examples:
        lines += ["", "### 官方样例线索", ""]
        for item in examples:
            for row in item.get("results", []):
                lines.append(f"- `{row.get('path')}`：{row.get('purpose')}")
    recipes = result.get("knowledge", {}).get("recipes", [])
    if recipes:
        lines += ["", "### 配方线索", ""]
        for item in recipes:
            names = ", ".join(str(row.get("name")) for row in item.get("results", []))
            lines.append(f"- {item.get('query')}：{names or '无'}")

    lines += ["", "## 3. 断言与判定口径", ""]
    for item in result.get("assertions", []):
        lines.append(f"- {item}")
    assertion_results = result.get("assertion_results") or []
    if assertion_results:
        lines += ["", "| 断言 | 状态 | 说明 |", "| --- | --- | --- |"]
        for item in assertion_results:
            lines.append(f"| {item.get('id')} | {item.get('status')} | "
                         f"{item.get('detail', '')} |")
    lines += ["", "## 4. 结构化步骤状态", "",
              "| 步骤 | 已执行 | 需要闸门 |", "| --- | --- | --- |"]
    executed = set(result.get("executed_steps", []))
    pending = set(result.get("pending_steps", []))
    for step in result.get("steps", []):
        step_id = str(step.get("id", ""))
        lines.append(f"| {step_id} | {'是' if step_id in executed else '否'} | "
                     f"{'是' if step_id in pending else '否'} |")
    gate = result.get("gate", {})
    lines += ["", "## 5. 闸门与真机窗口计划", ""]
    if not result.get("knowledge", {}).get("matched_hlt"):
        lines.append(f"- toolkit 闸门关闭：{gate.get('closed')}")
    lines += [f"- 说明：{gate.get('note', '')}", ""]
    for item in result.get("next_steps", []):
        lines.append(f"- {item}")
    for question in result.get("continuation", {}).get("questions", []):
        lines.append(f"- {question['field']} · {question['question']} {question['why']}")
    lines += ["", "## 6. 附录：回执与错误", ""]
    if result.get("errors"):
        lines.append("错误：")
        for error in result["errors"]:
            lines.append(f"- `{error.get('code')}` {error.get('tool')}：{error.get('message')}")
    else:
        lines.append("离线步骤全部返回 ok；回执逐条记录在 `toolkit-result.json`。")
    lines += ["", f"共 {len(result.get('receipts', []))} 条回执，"
                  f"离线结论仅为 {OFFLINE_STATUS}，不是 DUT 性能结论。", ""]
    return "\n".join(lines)


def write_toolkit_outputs(case: dict[str, Any], result: dict[str, Any],
                          out_dir: str | Path) -> dict[str, Path]:
    """Write ``toolkit-case.json``, ``toolkit-result.json`` and the report."""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    paths = {
        "toolkit_case": target / TOOLKIT_CASE_FILENAME,
        "toolkit_result": target / TOOLKIT_RESULT_FILENAME,
        "toolkit_report": target / TOOLKIT_REPORT_FILENAME,
    }
    paths["toolkit_case"].write_text(
        json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
    paths["toolkit_result"].write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    paths["toolkit_report"].write_text(render_toolkit_report(result), encoding="utf-8")
    return paths
