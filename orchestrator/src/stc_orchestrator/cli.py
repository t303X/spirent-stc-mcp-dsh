"""Command line entry point: ``list-tests``, ``env``, ``ask``, ``prepare``, ``run``."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from .case import CaseError, load_case, plan_from_case, write_case
from .catalog import CatalogError, default_catalog_dir, load_catalog
from .forwarding_plan import RECIPE as FORWARDING_RECIPE
from .generic_plan import generic_plan, select_generic, validate_rfc_answers
from .generic_runner import run_generic
from .intake import (
    FORWARDING_CARD_LOAD_ASSUMPTION,
    Draft,
    IncompleteDraft,
    filter_assumptions,
    parse_requirement,
    render_questions_md,
    requirement_scope,
)
from .intent import IntentError, TestIntent, intent_from_dict, load_intent
from .mcp_client import (
    McpClientError,
    McpStdioClient,
    default_server_command,
    default_server_env,
)
from .pipeline import finalize, run_with_client
from .planner import PlanError, build_plan
from .toolkit_case import (
    build_toolkit_case,
    is_toolkit_case,
    load_toolkit_case,
    render_discovery_case,
    render_generic_case,
    render_toolkit_report,
    validate_toolkit_case,
    write_toolkit_outputs,
)
from .verdict import DRY_RUN, EXEC_COMPLETED, FAIL, PASS
from .vlan_evidence import load_vlan_evidence, write_vlan_replay

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_INCONCLUSIVE = 2


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run one command and return the process exit code."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "list-tests":
            return _cmd_list_tests()
        if args.command == "env":
            return _cmd_env(args)
        if args.command == "ask":
            return _cmd_ask(args)
        if args.command == "prepare":
            return _cmd_prepare(args)
        if args.command == "replay-vlan-evidence":
            return _cmd_replay_vlan(args)
        return _cmd_run(args)
    except (CatalogError, IntentError, PlanError, CaseError, McpClientError,
            OSError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return EXIT_INCONCLUSIVE


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stc-orchestrator",
        description="RFC 驱动的 Spirent TestCenter 测试编排器（MCP 之上的一层）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-tests", help="列出 catalog 中的 RFC 方法卡")

    env_parser = sub.add_parser("env", help="打印 MCP server 的环境信息")
    _add_connection_args(env_parser)

    ask_parser = sub.add_parser("ask", help="把需求解析成澄清问题（不连机箱）")
    ask_parser.add_argument("--requirement", required=True,
                            help="需求文本，或包含需求的 .txt 文件路径")
    ask_parser.add_argument("--out", default=None,
                            help="输出目录（默认 output/drafts/<时间戳>）")
    ask_parser.add_argument("--answers", default=None, help="已提供回答的 JSON 文件路径")

    prepare_parser = sub.add_parser("prepare", help="合并答案，生成 intent、用例与拓扑")
    prepare_parser.add_argument("--requirement", required=True,
                                help="需求文本，或包含需求的 .txt 文件路径")
    prepare_parser.add_argument("--answers", default=None,
                                help="answers JSON 文件路径（字段名 → 值）")
    prepare_parser.add_argument("--out", default=None,
                                help="输出目录（默认 output/cases/<时间戳>）")

    replay = sub.add_parser("replay-vlan-evidence", help="离线回放 VLAN 合成观测")
    replay.add_argument("--case", required=True, help="已保存的 VLAN toolkit 用例")
    replay.add_argument("--evidence", required=True, help="合成观测 JSON 路径")
    replay.add_argument("--out", help="回放产物目录")

    run_parser = sub.add_parser("run", help="执行测试并生成报告")
    run_parser.add_argument("--intent", default=None, help="intent JSON 文件路径")
    run_parser.add_argument("--case", default=None,
                            help="prepare 生成的用例目录或 case.json"
                                 "（按版本执行保存的输入快照；真机运行必须用它）")
    run_parser.add_argument("--requirement", default=None,
                            help="自然语言需求文本，或包含需求的 .txt 文件路径")
    run_parser.add_argument("--answers", default=None,
                            help="answers JSON 文件路径（配合 --requirement）")
    run_parser.add_argument("--out", default=None,
                            help="输出目录（默认 output/runs/<时间戳>）")
    run_parser.add_argument("--dry-run", action="store_true", help="只打印计划，不连机箱")
    run_parser.add_argument("--margin", type=float, default=0.3,
                            help="每轮结束后额外等待秒数（默认 0.3）")
    _add_connection_args(run_parser)
    return parser


def _add_connection_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--fake", action="store_true", help="使用 FakeBackend（不连真机）")
    parser.add_argument("--server", default=None,
                        help="MCP server 启动命令，默认 `python -m spirent_mcp`")
    parser.add_argument("--timeout", type=float, default=120.0,
                        help="单次 MCP 调用超时秒数（默认 120）")


def _catalog_dir() -> Path:
    candidate = default_catalog_dir()
    if candidate.is_dir():
        return candidate
    raise CatalogError(f"找不到 catalog 目录：{candidate}（可用 STC_ORCHESTRATOR_CATALOG 指定）")


def _cmd_list_tests() -> int:
    catalog = load_catalog(_catalog_dir())
    rows = []
    for entry in sorted(catalog.values(), key=lambda item: item.method_id):
        rfc = entry.rfc
        rows.append([
            entry.method_id,
            entry.feasibility,
            f"RFC {rfc.get('number', '?')} §{rfc.get('section', '?')}",
            entry.title,
        ])
    _print_table(["method_id", "feasibility", "RFC", "标题"], rows)
    print()
    print(f"共 {len(catalog)} 个方法卡；feasibility=missing 的卡片仅供查阅，不会执行。")
    return EXIT_PASS


def _cmd_env(args: argparse.Namespace) -> int:
    async def _run() -> dict[str, Any]:
        client = _make_client(args)
        async with client:
            return await client.call("stc_env")

    payload = asyncio.run(_run())
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return EXIT_PASS


def _cmd_ask(args: argparse.Namespace) -> int:
    catalog = load_catalog(_catalog_dir())
    draft = parse_requirement(_load_requirement(args.requirement), catalog)
    out_dir = Path(args.out) if args.out else _default_out_dir("drafts")
    out_dir.mkdir(parents=True, exist_ok=True)
    questions_md = out_dir / "questions.md"
    draft_json = out_dir / "draft.json"
    answers = _load_answers(args.answers) if args.answers else None
    draft.assumptions = tuple(filter_assumptions(list(draft.assumptions), answers))
    recipe = select_generic(draft, answers)
    if recipe == FORWARDING_RECIPE:
        draft.assumptions = tuple(item for item in draft.assumptions
                                  if item != FORWARDING_CARD_LOAD_ASSUMPTION)
    payload = draft.to_dict()
    scope = requirement_scope(draft.requirement, answers)
    if recipe == "discover":
        discovery = build_toolkit_case(draft, answers)
        gap = discovery.get("capability_gap", "没有与完整需求匹配的已内置方法。")
        queries = discovery["queries"]
        payload.update(recipe=recipe, complete=False, questions=[], capability_gap=gap,
                       search_terms=queries)
        document = render_discovery_case(discovery)
    elif recipe:
        execution, questions = generic_plan(draft, answers, recipe)
        draft.questions = tuple(questions)
        draft.toolkit_routes = ()
        draft.fields = {**draft.fields, **(answers or {})}
        payload = {**draft.to_dict(), "recipe": recipe, "complete": execution is not None}
        document = render_questions_md(draft)
    elif answers:
        validate_rfc_answers(answers)
        try:
            intent = draft.to_intent(answers)
        except IncompleteDraft as exc:
            draft.questions = exc.questions
            draft.fields = {**draft.fields, **answers}
        else:
            draft.questions = ()
            draft.fields = intent.to_dict()
        payload = draft.to_dict()
        document = render_questions_md(draft)
    else:
        document = render_questions_md(draft)
    payload["requirements"] = scope
    if recipe != "discover" and any(scope.values()):
        document += f"\n## 需求条件\n\n`{json.dumps(scope, ensure_ascii=False)}`\n"
    questions_md.write_text(document, encoding="utf-8")
    _write_json(draft_json, payload)
    print(document)
    print(f"已写入: {questions_md}")
    print(f"已写入: {draft_json}")
    return EXIT_PASS


def _cmd_prepare(args: argparse.Namespace) -> int:
    catalog = load_catalog(_catalog_dir())
    draft = parse_requirement(_load_requirement(args.requirement), catalog)
    answers = _load_answers(args.answers) if args.answers else None
    if select_generic(draft, answers):
        out_dir = Path(args.out) if args.out else _default_out_dir("toolkit")
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "toolkit-case.json"
        previous = load_toolkit_case(path) if is_toolkit_case(path) else {}
        toolkit_case = build_toolkit_case(draft, answers,
                                          revision=int(previous.get("revision", 0)) + 1)
        if toolkit_case.get("questions"):
            print(json.dumps(toolkit_case["questions"], ensure_ascii=False, indent=2))
            return EXIT_INCONCLUSIVE
        case_path = out_dir / "toolkit-case.json"
        _write_json(case_path, toolkit_case)
        plan_path = out_dir / "toolkit-plan.md"
        execution = toolkit_case.get("execution")
        plan_text = (render_generic_case(toolkit_case) if execution
                     else render_discovery_case(toolkit_case))
        plan_path.write_text(plan_text, encoding="utf-8")
        print(plan_text)
        print(f"结构化用例: {case_path}")
        print(f"toolkit 路线计划: {plan_path}")
        print("以 run --case 执行已保存方案；无可执行配方时只做能力检索。")
        return EXIT_PASS
    validate_rfc_answers(answers)
    intent = draft.to_intent(answers)
    plan = build_plan(intent, catalog)
    out_dir = Path(args.out) if args.out else _default_out_dir("cases")
    out_dir.mkdir(parents=True, exist_ok=True)
    intent_path = out_dir / "intent.json"
    _write_json(intent_path, intent.to_dict())
    paths = write_case(intent, plan.entry, plan, out_dir,
                        assumptions=filter_assumptions(
                            list(draft.assumptions), answers),
                        requirement=draft.requirement, answers=answers)
    plan_path = out_dir / "plan.md"
    plan_path.write_text(plan.summary() + "\n", encoding="utf-8")
    print(plan.summary())
    print(f"intent: {intent_path}")
    print(f"用例: {paths['case_md']}")
    print(f"拓扑: {paths['topology']}")
    print(f"计划: {plan_path}")
    return EXIT_PASS


def _cmd_replay_vlan(args: argparse.Namespace) -> int:
    case = load_toolkit_case(args.case)
    validate_toolkit_case(case)
    draft = parse_requirement(case["requirement"], load_catalog(_catalog_dir()))
    validate_toolkit_case(case, draft)
    evidence = load_vlan_evidence(Path(args.evidence))
    target = Path(args.out) if args.out else _default_out_dir("vlan-replays")
    result, report, paths = write_vlan_replay(case, evidence, target)
    print(report)
    print(f"证据: {paths['vlan_replay']}")
    return {PASS: EXIT_PASS, FAIL: EXIT_FAIL}.get(result["synthetic_status"], EXIT_INCONCLUSIVE)


def _cmd_run(args: argparse.Namespace) -> int:
    given = [bool(args.intent), bool(args.requirement), bool(args.case)]
    if sum(given) > 1:
        raise CaseError("--intent / --requirement / --case 只能三选一",
                        code="E_CASE_ARG_CONFLICT")
    if args.case and is_toolkit_case(Path(args.case)):
        return _cmd_run_toolkit_case(args, load_toolkit_case(args.case))
    if not args.fake and not args.case:
        raise CaseError(
            "真机运行必须使用 prepare 生成的用例：先 prepare 生成用例，"
            "再 run --case <用例目录>；--intent/--requirement 只用于 --fake DRY-RUN",
            code="E_CASE_REQUIRED")
    catalog = load_catalog(_catalog_dir())
    case_doc: dict[str, Any] | None = None
    draft: Draft | None = None
    if args.case:
        case_doc = load_case(args.case)
        intent, plan = plan_from_case(case_doc, catalog)
    else:
        if args.requirement:
            routed = parse_requirement(_load_requirement(args.requirement), catalog)
            answers = _load_answers(args.answers) if args.answers else None
            if select_generic(routed, answers):
                return _cmd_run_toolkit(args, routed, answers)
        intent, draft, _ = _resolve_intent(args, catalog)
        plan = build_plan(intent, catalog)
    if args.dry_run:
        print(plan.summary())
        return EXIT_PASS

    out_dir = Path(args.out) if args.out else _default_out_dir("runs")
    out_dir.mkdir(parents=True, exist_ok=True)
    if case_doc is not None:
        _write_json(out_dir / "intent.json", intent.to_dict())
        case_md = Path(args.case)
        if case_md.is_dir():
            case_md = case_md / "case.md"
        print(f"用例: {case_md}（rev {case_doc['revision']}，"
              f"{case_doc['case_id']}；执行保存的输入快照）")
    else:
        if draft is not None:
            _write_json(out_dir / "intent.json", intent.to_dict())
            _write_json(out_dir / "draft.json", draft.to_dict())
        answers = _load_answers(args.answers) if args.answers else None
        case_paths = write_case(
            intent, plan.entry, plan, out_dir,
            assumptions=filter_assumptions(list(draft.assumptions), answers)
            if draft is not None else None,
            requirement=draft.requirement if draft is not None else "",
            answers=answers)
        print(f"用例: {case_paths['case_md']}")

    async def _run() -> Any:
        client = _make_client(args)
        return await run_with_client(client, plan,
                                     mode="fake" if args.fake else "native",
                                     margin=args.margin)

    result = asyncio.run(_run())
    verdict, paths = finalize(result, out_dir)
    print(verdict.summary)
    print(f"报告: {paths['report']}")
    print(f"证据: {paths['evidence']}")
    if verdict.manual_steps:
        print("人工步骤:")
        for step in verdict.manual_steps:
            print(f"  - {step}")
    if verdict.status in (PASS, DRY_RUN, EXEC_COMPLETED):
        return EXIT_PASS
    if verdict.status == FAIL:
        return EXIT_FAIL
    return EXIT_INCONCLUSIVE


def _cmd_run_toolkit(args: argparse.Namespace, draft: Draft,
                     answers: dict[str, Any] | None) -> int:
    """Run a routed requirement in the selected mode."""
    case = build_toolkit_case(draft, answers)
    return _cmd_run_toolkit_case(args, case)


def _cmd_run_toolkit_case(args: argparse.Namespace,
                          case: dict[str, Any]) -> int:
    """Execute the saved generic snapshot or print only its plan."""
    validate_toolkit_case(case)
    draft = parse_requirement(case["requirement"], load_catalog(_catalog_dir()))
    validate_toolkit_case(case, draft)
    execution = case.get("execution")
    if case.get("questions"):
        print(json.dumps(case["questions"], ensure_ascii=False, indent=2))
        return EXIT_INCONCLUSIVE
    if args.dry_run:
        print(json.dumps(execution if execution else case["queries"], ensure_ascii=False, indent=2))
        return EXIT_PASS
    out_dir = Path(args.out) if args.out else _default_out_dir("toolkit-runs")
    result = asyncio.run(run_generic(case, fake=args.fake, timeout=args.timeout))
    paths = write_toolkit_outputs(case, result, out_dir)
    print(f"用例: {case['case_id']}（rev {case['revision']}）")
    print(render_toolkit_report(result))
    print(f"报告: {paths['toolkit_report']}")
    print(f"证据: {paths['toolkit_result']}")
    if result["status"] in (PASS, EXEC_COMPLETED, "PLAN_PREVIEW", "TOOLKIT-DRY-RUN"):
        return EXIT_PASS
    return EXIT_FAIL if result["status"] == FAIL else EXIT_INCONCLUSIVE

def _resolve_intent(args: argparse.Namespace, catalog: dict[str, Any]) -> tuple[
        TestIntent, Draft | None, dict[str, Any] | None]:
    given = [bool(args.intent), bool(args.requirement), bool(args.case)]
    if sum(given) > 1:
        raise CaseError("--intent / --requirement / --case 只能三选一",
                        code="E_CASE_ARG_CONFLICT")
    if args.case:
        case = load_case(args.case)
        return intent_from_dict(case["intent"]), None, case
    if args.intent:
        return load_intent(args.intent), None, None
    if not args.requirement:
        raise IntentError("需要 --intent、--requirement 或 --case 之一")
    draft = parse_requirement(_load_requirement(args.requirement), catalog)
    answers = _load_answers(args.answers) if args.answers else None
    validate_rfc_answers(answers)
    return draft.to_intent(answers, require_link_speed=False), draft, None


def _load_requirement(value: str) -> str:
    candidate = Path(value)
    if candidate.is_file():
        return candidate.read_text(encoding="utf-8-sig")
    return value


def _load_answers(path: str) -> dict[str, Any]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise IntentError(f"answers JSON 解析失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise IntentError("answers 必须是 JSON 对象（字段名 → 值）")
    return payload


def _make_client(args: argparse.Namespace) -> McpStdioClient:
    command = args.server.split() if args.server else default_server_command()
    env = _server_env(args.fake)
    return McpStdioClient(command, env=env, call_timeout_sec=args.timeout)


def _server_env(fake: bool) -> dict[str, str]:
    """Explicit child env: the MCP SDK scrubs inherited env when env=None."""
    return default_server_env("fake" if fake else "native")


def _default_out_dir(kind: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    return Path.cwd() / "output" / kind / stamp


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _print_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    print("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(str(cell).ljust(widths[index]) for index, cell in enumerate(row)))


if __name__ == "__main__":
    sys.exit(main())
