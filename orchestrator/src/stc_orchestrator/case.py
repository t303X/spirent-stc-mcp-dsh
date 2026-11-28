"""Build a course-style Chinese test case from an intent, method card and plan.

The case document is the contract between the AI and the engineer *before* any
traffic runs: it names the ports, parameters, steps, pass criteria, the evidence
fields and the input snapshot the run will execute.  It carries an ordinary
revision number (not a hash-as-approval): editing the file or the requirement
means preparing a new revision.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .catalog import FRAME_LOSS_CURVE, CatalogEntry
from .intake import parse_requirement, requirement_scope, saved_scope_matches
from .intent import IntentError, TestIntent, intent_from_dict
from .planner import (
    CURVE_DRAIN_SEC,
    CURVE_RECOMMENDED_DURATION_SEC,
    CURVE_RESTABILIZE_SEC,
    TestPlan,
    build_plan,
)

CASE_FILENAME = "case.md"
CASE_JSON_FILENAME = "case.json"
TOPOLOGY_FILENAME = "topology.mmd"
CASE_SCHEMA_VERSION = "2.2"
CASE_KIND = "method"
REVISION_START = 1
_REQUIRED_FIELDS: tuple[str, ...] = (
    "schema_version", "case_kind", "case_id", "revision", "created_at",
    "method_id", "intent", "parameters", "steps", "pass_criteria",
    "evidence_fields",
)
class CaseError(ValueError):
    """Case document is invalid or no longer matches the current method card."""

    def __init__(self, message: str, code: str = "E_CASE_INVALID") -> None:
        super().__init__(message)
        self.code = code


def validate_case(case: dict[str, Any]) -> None:
    """Validate a prepared case (schema v2, revision and input snapshot)."""
    if not isinstance(case, dict):
        raise CaseError("用例必须是 JSON 对象")
    if case.get("schema_version") == "1.0" or "spec_hash" in case:
        raise CaseError(
            "旧版用例（schema 1.0 / spec_hash）；请重新运行 prepare 生成新版用例")
    if case.get("schema_version") != CASE_SCHEMA_VERSION:
        raise CaseError(
            f"用例 schema_version={case.get('schema_version')!r} 不受支持"
            f"（期望 {CASE_SCHEMA_VERSION}）")
    if case.get("case_kind") != CASE_KIND:
        raise CaseError(
            f"该用例的 case_kind={case.get('case_kind')!r}，不是 RFC 方法用例")
    missing = [key for key in _REQUIRED_FIELDS if key not in case]
    if missing:
        raise CaseError(f"用例缺少字段：{missing}")
    revision = case.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise CaseError(f"用例 revision 必须是 >=1 的整数，实际 {revision!r}")
    if not isinstance(case.get("intent"), dict):
        raise CaseError("用例 intent 必须是 JSON 对象")


def load_case(path: str | Path) -> dict[str, Any]:
    """Read and validate ``case.json`` from a file or its directory."""
    target = Path(path)
    if target.is_dir():
        target = target / CASE_JSON_FILENAME
    try:
        case = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CaseError(f"无法读取用例 {target}: {exc}") from exc
    validate_case(case)
    return case


def plan_from_case(case: dict[str, Any], catalog: dict[str, CatalogEntry]) -> tuple[
        TestIntent, TestPlan]:
    """Rebuild the plan from the saved snapshot and reject stale cases."""
    validate_case(case)
    method_id = case.get("method_id")
    if method_id not in catalog:
        raise CaseError(
            f"用例引用的方法卡 {method_id!r} 不存在；请重新 prepare",
            code="E_CASE_STALE")
    intent = intent_from_dict(case["intent"])
    requirement = case.get("requirement")
    if requirement:
        from .generic_plan import select_generic, validate_rfc_answers

        answers = case.get("answers", {})
        try:
            draft = parse_requirement(requirement, catalog)
            if select_generic(draft, answers):
                raise IntentError("保存需求当前不能由 RFC 方法卡完整执行")
            validate_rfc_answers(answers)
            scope = requirement_scope(requirement, answers)
            rebuilt_intent = draft.to_intent(answers, require_link_speed=False)
        except (CaseError, IntentError) as exc:
            raise CaseError(f"保存需求无法按当前规则重建，请重新 prepare：{exc}",
                            code="E_CASE_STALE") from exc
        if "requirements" in case and not saved_scope_matches(
                case["requirements"], scope, ipv4_plan=bool(intent.src_ip and intent.dst_ip)):
            raise CaseError("保存的需求约束已改变，请重新 prepare", code="E_CASE_STALE")
        if rebuilt_intent != intent:
            raise CaseError("保存需求及回答与执行 intent 不一致", code="E_CASE_STALE")
    plan = build_plan(intent, catalog)
    rebuilt = build_case(intent, plan.entry, plan)
    fields = ("method_id", "test_type", "chassis", "tx_port", "rx_ports",
              "parameters", "topology_mermaid", "steps", "pass_criteria")
    mismatch = [key for key in fields if key != "parameters" and case.get(key) != rebuilt[key]]
    saved_params = case["parameters"]
    if not isinstance(saved_params, dict):
        raise CaseError("用例 parameters 必须是 JSON 对象")
    params = rebuilt["parameters"]
    if "link_speed_bps" not in saved_params:
        # Existing snapshots already bind the optional speed through their validated intent.
        params.pop("link_speed_bps", None)
    mismatch.extend(key for key in sorted(saved_params.keys() | params.keys())
                    if saved_params.get(key) != params.get(key) or key not in saved_params)
    if mismatch:
        raise CaseError(
            f"用例参数与当前方法卡/规则不一致（{', '.join(mismatch)}）；"
            "请重新运行 prepare 生成新版本，不要手工修改 case.json",
            code="E_CASE_STALE")
    return intent, plan

_EVIDENCE_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("tx_frames", "stc_stats.tx_frames", "发送帧数（仪表原始计数）"),
    ("rx_frames", "stc_stats.rx_frames", "接收帧数（仪表原始计数）"),
    ("loss_frames", "stc_stats.loss_frames", "丢帧数 = tx_frames - rx_frames"),
    ("loss_pct", "stc_stats.loss_pct", "丢包率百分比（仅展示，不单独作为判定依据）"),
    ("generator_state", "stc_stats.generator_state", "必须观测到 STOPPED 才可作为最终证据"),
    ("stopped", "stc_stop.stopped", "confirmed 才表示停流已被证据确认"),
    ("evidence", "stc_stop.evidence", "停流证据原文（例如 Generator.State=STOPPED）"),
    ("per_port", "stc_stats.per_port", "逐端口 tx/rx 计数（用于判断哪个端口收到/漏收）"),
    ("final_check", "evidence.json:series[*].final_check",
     "选定工作点复跑一次；不通过则整帧记 INCONCLUSIVE（结果不可复现）"),
)


def build_case(intent: TestIntent, entry: CatalogEntry, plan: TestPlan,
               assumptions: list[str] | None = None,
               requirement: str = "",
               answers: dict[str, Any] | None = None,
               revision: int = REVISION_START) -> dict[str, Any]:
    """Assemble the case as a plain dict (JSON-serialisable, no execution)."""
    criteria = [dict(item) for item in entry.pass_criteria]
    warnings = list(entry.warnings)
    if intent.dst_mac is None:
        warnings.append(
            "目的 MAC 未显式指定：thin 层默认广播（泛洪），本次结论不代表单播 FDB 转发；"
            "请先给出 dst_mac 再跑真机")
    elif intent.dst_mac.upper() == "FF:FF:FF:FF:FF:FF":
        warnings.append("目的 MAC 为广播：本次是泛洪测试，不能据此判断单播转发能力")
    if entry.method_id == "rfc2544.throughput":
        warnings.append("短轮用于搜索，真机最终复测至少 60s；fake 冒烟使用搜索时长。")
    elif plan.frame_loss_curve and plan.duration_sec < CURVE_RECOMMENDED_DURATION_SEC:
        warnings.append(
            f"单轮发流 {plan.duration_sec:g}s 低于 RFC2544 §24 建议值，按工程测量记录。")
    elif entry.method_id.startswith("rfc2889") and plan.duration_sec < 30:
        warnings.append("RFC2889 建议试验时长 30 秒，本用例使用更短试验。")
    elif plan.duration_sec < 60 and plan.search_variable != "burst":
        warnings.append(
            f"单轮时长 {plan.duration_sec:g}s 低于 RFC 建议的 60s，仅用于 fake/快速验证；"
            "真机结论应使用 >=60s 的 trial"
        )
    if plan.warmup_sec:
        warnings.append("学习帧回执确认仪表发帧；DUT FDB 学习与老化需现场核对。")
    if "throughput_min_pct" in (intent.acceptance or {}) and intent.link_speed_bps is None:
        warnings.append("链路速率缺失。此用例可离线演练；真机百分比吞吐验收须补充速率并重新准备。")
    rfc = dict(entry.rfc)
    if intent.metric == "mfr":
        rfc.update(section="5.6", html_anchor="https://www.rfc-editor.org/rfc/rfc2889.html#section-5.6")
    case: dict[str, Any] = {
        "case_id": _case_id(intent),
        "method_id": entry.method_id,
        "title": entry.title,
        "test_type": intent.test_type,
        "objective": _objective(entry, criteria),
        "complexity": _complexity(plan),
        "platform": "Spirent TestCenter 5.18（经 thin MCP server）",
        "rfc": rfc,
        "feasibility": entry.feasibility,
        "chassis": intent.chassis,
        "tx_port": intent.tx_port,
        "rx_ports": list(intent.rx_ports),
        "preconditions": list(entry.preconditions),
        "parameters": {
            "frame_sizes": list(plan.frame_sizes),
            "duration_sec": plan.duration_sec,
            "final_duration_sec": plan.final_duration_sec,
            "warmup_sec": plan.warmup_sec,
            "latency_samples": plan.latency_samples,
            "step_pct": plan.step_pct,
            "final_check": plan.final_check,
            "flows": [plan.flows_at(size, plan.rate_min) for size in plan.frame_sizes],
            "metric": intent.metric,
            "mfr_step_fps": intent.mfr_step_fps,
            "mol_fps": intent.mol_fps,
            "bidirectional": plan.bidirectional,
            "acceptance": dict(intent.acceptance or {}),
            **({"link_speed_bps": intent.link_speed_bps}
               if intent.link_speed_bps is not None else {}),
            "rate_key": plan.rate_key,
            "rate_min": plan.rate_min,
            "rate_max": plan.rate_max,
            "tolerance_pct": plan.tolerance_pct,
            "max_rounds": plan.max_rounds,
            "search_kind": plan.search_kind,
            "search_variable": plan.search_variable,
            "burst_min": plan.burst_min,
            "burst_max": plan.burst_max,
            **({"burst_repetitions": plan.burst_repetitions}
               if plan.search_variable == "burst" and (
                   plan.burst_repetitions > 1 or intent.burst_repetitions is not None)
               else {}),
            "loss_threshold_pct": plan.loss_threshold_pct,
            "load_points": list(plan.load_points) if plan.load_points else [],
            **({
                "curve_drain_sec": CURVE_DRAIN_SEC,
                "curve_learning_settle_sec": CURVE_DRAIN_SEC if plan.warmup_sec else 0.0,
                "curve_restabilize_sec": CURVE_RESTABILIZE_SEC,
            } if plan.frame_loss_curve else {}),
            "capture_ports": list(intent.capture_ports) if intent.capture_ports else [],
            "l2_l3": _l2_l3_params(intent),
        },
        "topology_mermaid": render_topology_mmd(intent),
        "steps": _steps(entry, plan),
        "pass_criteria": criteria,
        "evidence_fields": _evidence_fields(plan),
        "related_recipes": _related_recipes(intent),
        "assumptions": list(assumptions or []),
        "warnings": warnings,
        "notes": intent.notes,
    }
    case["schema_version"] = CASE_SCHEMA_VERSION
    case["case_kind"] = CASE_KIND
    case["revision"] = revision
    case["created_at"] = datetime.now().isoformat(timespec="seconds")
    case["requirement"] = requirement
    case["answers"] = dict(answers or {})
    if requirement:
        case["requirements"] = requirement_scope(requirement, answers)
    case["intent"] = intent.to_dict()
    return case


def render_topology_mmd(intent: TestIntent) -> str:
    """Render the case topology as mermaid (chassis, ports, DUT, traffic)."""
    lines = [
        "flowchart LR",
        f'  subgraph CH["Spirent TestCenter {intent.chassis}"]',
        f'    TX["{intent.tx_port}"]',
    ]
    for index, port in enumerate(intent.rx_ports):
        lines.append(f'    RX{index}["{port}"]')
    arrow = "<-->" if (intent.direction == "bidirectional"
                       or intent.topology == "two_port_bidirectional") else "-->"
    lines += [
        "  end",
        '  subgraph DUT["被测设备 DUT"]',
        '    IN["入端口"]',
        '    OUT["出端口"]',
        "  end",
        f'  TX {arrow} IN',
        f'  IN {arrow} OUT',
    ]
    for index in range(len(intent.rx_ports)):
        lines.append(f'  OUT {arrow} RX{index}')
    return "\n".join(lines)


def render_case_md(case: dict[str, Any]) -> str:
    """Render the case as a Chinese markdown document aligned with the course template."""
    parameters = case["parameters"]
    rfc = case["rfc"]
    rate_unit = parameters["rate_key"]
    metric = parameters.get("metric")
    forwarding_metric = metric in {"mfr", "frmol"}
    recheck = f"{parameters['final_duration_sec']:g}" if parameters["final_check"] else "关闭"
    port_a, port_b = ("端口 A", "端口 B") if parameters["bidirectional"] else (
        "发送端口", "接收端口")
    lines = [
        f"# 测试用例：{case['title']}",
        "",
        "## 1. 用例信息",
        "",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 用例ID | `{case['case_id']}` |",
        f"| 用例名称 | {case['title']} |",
        f"| 测试目的 | {case['objective']} |",
        f"| 测试复杂度 | {case['complexity']} |",
        f"| 测试平台 | {case['platform']} |",
        f"| 方法卡 | `{case['method_id']}`（feasibility={case['feasibility']}） |",
        f"| 方法依据 | [RFC {rfc.get('number', '?')} §{rfc.get('section', '?')}]"
        f"({rfc.get('html_anchor')}) |",
        f"| 方法覆盖范围 | {rfc.get('coverage') or '见执行步骤与方法限制'} |",
        f"| 用例版本 | rev {case.get('revision', '?')}"
        f"（{case.get('created_at', '')}） |",
        "",
        "## 2. 测试拓扑",
        "",
        "```mermaid",
        case["topology_mermaid"],
        "```",
        "",
        "## 3. 环境与前置条件",
        "",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 机箱 | {case['chassis']} |",
        f"| {port_a} | {case['tx_port']} |",
        f"| {port_b} | {', '.join(case['rx_ports'])} |",
        "",
    ]
    for item in case["preconditions"]:
        lines.append(f"- {item}")
    scope = case.get("requirements")
    if scope and any(scope.values()):
        lines.extend(["", "已核对的需求条件", "",
                      f"`{json.dumps(scope, ensure_ascii=False)}`"])
    if case["method_id"] == "rfc2889.forwarding_rate":
        lines.extend(["", "逐帧长、逐方向报告正确接收的 fps、L2 Mbps 和线速占比。"
                      "fps 使用仪表的实际发送时长。L2 Mbps 计入含 FCS 的帧长；"
                      "线速占比另计每帧 20 字节前导及帧间开销，需要已确认的端口速率。"])
    if parameters.get("search_variable") == "burst":
        duration_label = "突发后等待（s）"
    elif parameters.get("search_kind") == "sweep":
        duration_label = "每负载点时长（s）"
    else:
        duration_label = "单轮时长（s）"
    lines += [
        "",
        "## 4. 测试参数",
        "",
        "| 参数 | 取值 |",
        "| --- | --- |",
        f"| 帧长（B） | {', '.join(str(size) for size in parameters['frame_sizes'])} |",
        f"| {duration_label} | {parameters['duration_sec']:g} |",
        f"| 真机最终复测（s） | {recheck} |",
        f"| 地址学习（s） | {parameters['warmup_sec']:g} |",
        f"| 产品验收阈值 | {json.dumps(parameters['acceptance'], ensure_ascii=False)} |",
        f"| 速率单位 | {'fps（报告）' if forwarding_metric else rate_unit} |",
        f"| 方向 | {'双向等配置负载' if parameters['bidirectional'] else '单向'} |",
    ]
    speed = parameters.get("link_speed_bps", case.get("intent", {}).get("link_speed_bps"))
    if speed is not None:
        lines.append(f"| 验收链路速率（bps） | {speed:.15g} |")
    elif "throughput_min_pct" in parameters["acceptance"]:
        lines.append("| 验收链路速率（bps） | 待补充，真机验收前须重新准备 |")
    if forwarding_metric:
        mol = f"{parameters['mol_fps']} fps" if parameters.get("mol_fps") else "100% 端口负载"
        lines.extend([f"| 测量指标 | {metric.upper()} |",
                      f"| 最大提供负载试验设置 | 每端口 {mol}，读取实际 Oload |"])
        if metric == "mfr":
            lines.append(f"| 扫描步长 | 每端口 {parameters['mfr_step_fps']} fps |")
    elif parameters.get("search_variable") == "burst":
        lines += [
            f"| 固定速率 | {parameters['rate_key']}={parameters['rate_min']:g} |",
            f"| 突发帧数范围 | {parameters['burst_min']} .. {parameters['burst_max']} |",
            f"| 每帧长独立搜索次数 | {parameters.get('burst_repetitions', 1)} |",
            "| 搜索变量 | 突发帧数（最大无丢包突发） |",
        ]
    elif parameters.get("search_kind") == "sweep":
        points = ", ".join(f"{point:g}%" for point in parameters.get("load_points", []))
        lines.append(f"| 配置负载点（Iload） | {points} |")
        if case["method_id"] == FRAME_LOSS_CURVE:
            lines.extend([
                "| 曲线终止 | 连续两档零丢帧；用尽负载点时报告部分结果 |",
                f"| 排空（s） | {parameters['curve_drain_sec']:g} |",
                f"| 学习后稳定（s） | {parameters['curve_learning_settle_sec']:g} |",
                f"| 轮间恢复（s） | {parameters['curve_restabilize_sec']:g} |",
            ])
        else:
            lines.append("| 测量口径 | 报告原始计数及有硬件计时支持的 Oload 和 FR |")
    else:
        lines.append(
            f"| 速率范围 | {parameters['rate_min']:g} .. {parameters['rate_max']:g} |"
        )
    if not forwarding_metric:
        lines += [
            f"| 搜索算法 | {parameters['search_kind']} |",
            f"| 最大轮次 | {parameters['max_rounds']} |",
            f"| 丢包阈值（%） | {parameters['loss_threshold_pct']:g} |",
        ]
        if parameters.get("search_variable") == "burst":
            lines.append("| 搜索分辨率 | 1 帧 |")
        lines.append(f"| 分辨率/容差（%） | {parameters['tolerance_pct']:g} |")
    lines += [
        f"| 抓包端口 | "
        f"{', '.join(parameters.get('capture_ports') or []) or '不抓包'} |",
    ]
    for label, value in (parameters.get("l2_l3") or {}).items():
        lines.append(f"| {label} | {value} |")
    lines += [
        "",
        "## 5. 测试步骤",
        "",
        "| 步骤 | 阶段 | 动作 | 说明 |",
        "| --- | --- | --- | --- |",
    ]
    for step in case["steps"]:
        lines.append(
            f"| {step['id']} | {step['phase']} | {step['action']} | {_escape(step['detail'])} |"
        )
    if case.get("related_recipes"):
        lines += ["", "相关 toolkit 配方（仅专家/开发入口参考；普通测试会话不启用 "
                      "`stc-toolkit`）：", ""]
        for item in case["related_recipes"]:
            lines.append(f"- `{item['name']}`：{item['why']}")
    lines += ["", "## 6. 通过判据（预期结果）", ""]
    for item in case["pass_criteria"]:
        lines.append(f"- `{item.get('expression', '')}`：{item.get('note', '')}")
    if not forwarding_metric and parameters.get("search_kind") != "sweep":
        lines.append(f"- 测量搜索使用 loss_pct <= {parameters['loss_threshold_pct']:g}。")
    lines.append("- 测量要求观测到 stc_stop.stopped=confirmed。")
    lines += [
        "",
        "## 7. 证据字段",
        "",
        "| 字段 | 来源 | 说明 |",
        "| --- | --- | --- |",
    ]
    for item in case["evidence_fields"]:
        lines.append(f"| `{item['field']}` | `{item['source']}` | {item['meaning']} |")
    lines += ["", "## 8. 风险与限制", ""]
    if case.get("assumptions"):
        lines += ["### 假设（未确认，不阻塞执行）", ""]
        for item in case["assumptions"]:
            lines.append(f"- [未确认] {item}")
        lines.append("")
    for item in case["warnings"]:
        lines.append(f"- {item}")
    if case["feasibility"] != "supported":
        lines.append(
            f"- 方法卡可行性为 {case['feasibility']}：报告会标注能力缺口，"
            "不会把部分能力包装成完整结论"
        )
    lines += [
        "- 本用例在 fake 后端运行时只能得到 DRY-RUN 结论，不能替代真机证据。",
        "",
        "## 9. 输入快照（执行以此为准）",
        "",
        f"- 原始需求：{case.get('requirement') or '（未记录）'}",
        "",
        "- 已确认参数：",
        "",
        "```json",
        json.dumps(case.get("answers") or {}, ensure_ascii=False, indent=2),
        "```",
        "",
        "- 修改需求或参数请重新运行 prepare 生成新版本；不要手工编辑 case.json。",
        "",
    ]
    return "\n".join(lines)


def write_case(intent: TestIntent, entry: CatalogEntry, plan: TestPlan,
               out_dir: Path,
               assumptions: list[str] | None = None,
               requirement: str = "",
               answers: dict[str, Any] | None = None,
               revision: int = REVISION_START) -> dict[str, Path]:
    """Write ``case.md``, ``case.json`` and ``topology.mmd`` into ``out_dir``."""
    case = build_case(intent, entry, plan, assumptions=assumptions,
                      requirement=requirement, answers=answers, revision=revision)
    out_dir.mkdir(parents=True, exist_ok=True)
    case_md = out_dir / CASE_FILENAME
    case_json = out_dir / CASE_JSON_FILENAME
    topology = out_dir / TOPOLOGY_FILENAME
    if case_json.exists():
        try:
            previous = json.loads(case_json.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CaseError(f"无法读取上一个用例版本: {exc}") from exc
        previous_revision = previous.get("revision") if isinstance(previous, dict) else None
        if isinstance(previous_revision, int) and not isinstance(previous_revision, bool):
            case["revision"] = max(revision, previous_revision + 1)
            case["previous_revision"] = previous_revision
    case_md.write_text(render_case_md(case), encoding="utf-8")
    case_json.write_text(json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
    topology.write_text(case["topology_mermaid"] + "\n", encoding="utf-8")
    return {"case_md": case_md, "case_json": case_json, "topology": topology}


def _case_id(intent: TestIntent) -> str:
    payload = json.dumps(intent.to_dict(), sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:6].upper()
    return f"TC-{intent.test_type.replace('.', '-').upper()}-{digest}"


def _objective(entry: CatalogEntry, criteria: list[dict[str, Any]]) -> str:
    expressions = "；".join(
        str(item.get("expression", "")) for item in criteria if item.get("expression")
    )
    return f"{entry.title}：{expressions}" if expressions else entry.title


def _complexity(plan: TestPlan) -> str:
    if plan.search_kind == "none" and len(plan.frame_sizes) == 1:
        return "基础"
    if plan.search_kind == "binary" and len(plan.frame_sizes) <= 3:
        return "中等"
    return "较复杂"


def _evidence_fields(plan: TestPlan) -> list[dict[str, str]]:
    """Describe evidence at its location in the resolved plan's output."""
    intent = plan.intent
    repeated_burst = plan.burst_repetitions > 1
    fields = [
        {
            "field": field_name,
            "source": ("evidence.json:series[*].burst_runs[*].final_check"
                       if repeated_burst and field_name == "final_check" else source),
            "meaning": meaning,
        }
        for field_name, source, meaning in _EVIDENCE_FIELDS
        if intent.test_type != FRAME_LOSS_CURVE or field_name != "final_check"
    ]
    if repeated_burst:
        fields.extend([
            {"field": "burst_runs", "source": "evidence.json:series[*].burst_runs",
             "meaning": "每次独立搜索的试验回执、收敛状态与复测结果"},
            {"field": "burst_summary", "source": "evidence.json:series[*].burst_summary",
             "meaning": "计划、完成、有效及截断次数，和有效收敛结果的统计"},
        ])
    if (intent.test_type == FRAME_LOSS_CURVE or intent.metric in {"mfr", "frmol"}
            or intent.direction == "bidirectional"
            or intent.topology == "two_port_bidirectional"):
        fields.append({
            "field": "per_flow",
            "source": "stc_stats.per_flow",
            "meaning": "按配置流与物理接收口匹配的计数、发送时长和分向速率",
        })
    if intent.test_type == FRAME_LOSS_CURVE:
        fields.append({
            "field": "curve",
            "source": "evidence.json:series[*].curve",
            "meaning": "每帧长的曲线完成状态、终止原因与有效测量点数",
        })
    if intent.metric in {"mfr", "frmol"}:
        fields.append({
            "field": "forwarding",
            "source": "evidence.json:series[*].forwarding",
            "meaning": "MOL、配置负载、实测 Oload 与 FR、计数、停流和选定轮次",
        })
    if intent.capture_ports:
        fields.append({
            "field": "capture_files",
            "source": "stc_stop.capture.files",
            "meaning": "本次抓包生成的 PCAP 文件路径与包数",
        })
    return fields


def _related_recipes(intent: TestIntent) -> list[dict[str, str]]:
    """Suggest toolkit recipes that match the intent (offline guidance only)."""
    recipes: list[dict[str, str]] = []
    if intent.capture_ports:
        recipes.append({"name": "capture_filter",
                        "why": "本用例要抓包：配方给出 capture 配置、启停与保存顺序"})
    if intent.test_type == "rfc2889.forwarding_rate":
        recipes.append({"name": "per_port_stats",
                        "why": "转发速率需要逐端口计数来拆分收/发"})
    return recipes


def _steps(entry: CatalogEntry, plan: TestPlan) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for item in (() if entry.method_id in {"rfc2544.throughput", "rfc2889.forwarding_rate"}
                 else entry.procedure_steps):
        steps.append({
            "id": item.get("id", ""),
            "phase": item.get("phase", ""),
            "action": item.get("action", ""),
            "detail": item.get("detail", ""),
        })
    ports = ", ".join(plan.ports)
    if plan.search_variable == "burst":
        search_step = {
            "id": "M2", "phase": "execute", "action": "stc_apply",
            "detail": f"每轮固定 {plan.rate_key}={plan.rate_min:g}，下发 1 条 flow"}
        start_step = {
            "id": "M3", "phase": "execute", "action": "stc_start",
            "detail": ("burst_size=N 发一个突发（N 从 "
                       f"{plan.burst_min} 到 {plan.burst_max} 搜索），不按 duration 计")}
        stats_step = {
            "id": "M4", "phase": "execute", "action": "stc_stats",
            "detail": "确认突发停止后读目的端口逐流 tx/rx/loss；tx 应等于请求的 burst_size"}
        if plan.burst_repetitions > 1:
            search_step["detail"] += (
                f"；每个帧长从头进行 {plan.burst_repetitions} 次搜索，各次独立复测")
    elif plan.intent.metric in {"mfr", "frmol"}:
        load = (f"{plan.intent.mol_fps} fps" if plan.intent.mol_fps is not None
                else "100% 配置端口负载")
        search_step = {
            "id": "M2", "phase": "execute", "action": "探测最大提供负载",
            "detail": f"每端口配置 {load}，用硬件计时观察实际发送和接收 fps"}
        start_step = {
            "id": "M3", "phase": "execute", "action": plan.intent.metric.upper(),
            "detail": ("短轮搜索零丢包吞吐基线，每轮先学地址，再按每端口 "
                       f"{plan.intent.mfr_step_fps} fps 扫描到最大负载"
                       if plan.intent.metric == "mfr" else "读取最大负载试验的转发率")}
        stats_step = {
            "id": "M4", "phase": "execute", "action": "stc_stats",
            "detail": "用停流后的目的口流计数和硬件时长计算实际 Oload 与 FR"}
    elif plan.search_kind == "sweep":
        rounds = f"{len(plan.load_points or ())} 轮"
        if plan.frame_loss_curve:
            rounds = f"最多 {rounds}，连续两档零丢帧时结束"
        else:
            rounds = f"共 {rounds}"
        search_step = {
            "id": "M2", "phase": "execute", "action": "stc_apply",
            "detail": (f"按配置负载点逐一下发 {2 if plan.bidirectional else 1} 条流，"
                       f"{rounds}")}
        start_step = {
            "id": "M3", "phase": "execute", "action": "stc_start",
            "detail": f"每个负载点启动流量，duration_sec={plan.duration_sec:g}"}
        stats_step = {
            "id": "M4", "phase": "execute", "action": "stc_stats",
            "detail": "停流确认后读取目的端口逐流 tx/rx/loss；记录该 Oload 下的计数和接收速率估算"}
    else:
        search_step = {
            "id": "M2", "phase": "execute", "action": "stc_apply",
            "detail": (f"每轮按帧长与速率下发 {2 if plan.bidirectional else 1} "
                       f"条流（{plan.rate_key}）")}
        start_step = {
            "id": "M3", "phase": "execute", "action": "stc_start",
            "detail": f"启动流量，duration_sec={plan.duration_sec:g}"}
        stats_step = {
            "id": "M4", "phase": "execute", "action": "stc_stats",
            "detail": "停流确认后读取目的端口逐流 tx/rx/loss 原始计数"}
    if plan.warmup_sec:
        timing = ("每次独立搜索" if plan.burst_repetitions > 1 else
                  "每轮" if plan.frame_loss_curve or plan.intent.metric in {"mfr", "frmol"}
                  else "每帧长")
        settle = f"并等待 {CURVE_DRAIN_SEC:g}s" if plan.frame_loss_curve else ""
        steps.append({"id": "M0", "phase": "learn", "action": "发送广播学习帧",
                      "detail": (f"{timing}开始前发流 {plan.warmup_sec:g}s，"
                                 f"确认停流{settle}后重新下发测量流")})
    stop_step = {"id": "M5", "phase": "execute", "action": "stc_stop",
                 "detail": "停流；只有 stopped=confirmed 才可作为证据"}
    steps += [
        {"id": "M1", "phase": "execute", "action": "stc_reserve",
         "detail": f"预留端口 {ports}（action=reserve）"},
        search_step, start_step,
        *([stop_step, stats_step] if plan.frame_loss_curve else [stats_step, stop_step]),
        *([{"id": "M7", "phase": "measure", "action": "选定点复测",
             "detail": f"启动 {plan.final_duration_sec:g}s，停流确认后读取最终计数"}]
          if plan.final_check else []),
        *([{"id": "M8", "phase": "measure", "action": "仪表时延采样",
             "detail": (f"零丢包工作点重复 {plan.latency_samples} 个仪表时间窗；"
                        "每轮停流确认后核对目的口收包及原始仪表时延")}]
          if plan.latency_samples else []),
        {"id": "M6", "phase": "cleanup", "action": "stc_reserve",
         "detail": "确认停止后释放端口；未确认停止时保留端口供人工处理"},
    ]
    return steps


def _escape(text: str) -> str:
    return str(text).replace("|", "\\|")


def _l2_l3_params(intent: TestIntent) -> dict[str, str]:
    """Optional L2/L3 frame fields rendered into the parameter table."""
    rows: dict[str, str] = {}
    if intent.src_mac is not None or intent.dst_mac is not None:
        rows["源/目的 MAC"] = f"{intent.src_mac or '默认'} / {intent.dst_mac or '默认'}"
    if intent.reverse_src_mac:
        rows["反向源/目的 MAC"] = f"{intent.reverse_src_mac} / {intent.reverse_dst_mac}"
    if intent.vlan_id is not None:
        rows["VLAN ID"] = str(intent.vlan_id)
    if intent.src_ip is not None and intent.dst_ip is not None:
        rows["源/目的 IPv4"] = f"{intent.src_ip} / {intent.dst_ip}"
    if intent.ip_ttl is not None:
        rows["IPv4 TTL"] = str(intent.ip_ttl)
    return rows

