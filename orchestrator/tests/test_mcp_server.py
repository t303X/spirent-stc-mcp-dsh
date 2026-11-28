"""Tests for the chat-native MCP surface (no CLI): 4 tools, ask -> prepare -> run."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from stc_orchestrator import mcp_server

VAGUE = "帮我测一下交换机的最大转发速率。"
CLEAR = ("用 Spirent TestCenter 做 RFC2544 吞吐测试，机箱 127.0.0.1，"
         "tx 1/1/1，rx 1/1/2，帧长 64/512 字节，每轮 0.3 秒，"
         "目的 MAC 00:10:94:00:00:02。")


def test_tool_surface() -> None:
    tools = asyncio.run(mcp_server.mcp.list_tools())
    names = sorted(tool.name for tool in tools)
    assert names == [
        "stc_orch_ask",
        "stc_orch_list_methods",
        "stc_orch_prepare",
        "stc_orch_run",
        "stc_orch_status",
        "stc_orch_stop",
    ]


def test_list_methods_marks_executability() -> None:
    payload = mcp_server.stc_orch_list_methods()
    assert payload["ok"] is True
    rows = {row["method_id"]: row for row in payload["methods"]}
    assert rows["rfc2544.throughput"]["executable"] is True
    assert rows["rfc2544.latency"]["executable"] is True
    assert rows["rfc2544.back_to_back"]["executable"] is True
    assert rows["rfc2889.address_caching_capacity"]["executable"] is False


def test_ask_vague_returns_questions() -> None:
    payload = mcp_server.stc_orch_ask(VAGUE)
    assert payload["ok"] is True
    assert payload["complete"] is False
    fields = {question["field"] for question in payload["questions"]}
    assert {"chassis", "tx_port", "rx_ports"} <= fields
    assert "?" in payload["questions_md"] or "？" in payload["questions_md"]


def test_ask_shows_only_questions_remaining_after_answers() -> None:
    partial = mcp_server.stc_orch_ask(VAGUE, {"metric": "throughput", "chassis": "127.0.0.1"})
    fields = {question["field"] for question in partial["questions"]}
    assert "chassis" not in fields and "metric" not in fields
    assert "**chassis**" not in partial["questions_md"]
    assert {"tx_port", "rx_ports"} <= fields

    complete = mcp_server.stc_orch_ask(VAGUE, {
        "metric": "throughput", "chassis": "127.0.0.1",
        "tx_port": "1/1/1", "rx_ports": ["1/1/2"], "dst_mac": "00:10:94:00:00:02",
    })
    assert complete["ok"] and complete["complete"], complete
    assert complete["questions"] == [] and "## 待确认问题" not in complete["questions_md"]


def test_prepare_clear_writes_case(tmp_path: Path) -> None:
    payload = mcp_server.stc_orch_prepare(CLEAR, None, str(tmp_path))
    assert payload["ok"] is True, payload
    assert payload["intent"]["test_type"] == "rfc2544.throughput"
    assert "## 6. 通过判据" in payload["case_md"]
    assert "rfc2544.throughput" in payload["plan_summary"]
    assert Path(payload["files"]["case_md"]).is_file()
    assert Path(payload["files"]["topology"]).is_file()


def test_prepare_incomplete_returns_questions() -> None:
    payload = mcp_server.stc_orch_prepare(VAGUE, None, "")
    assert payload["ok"] is False
    assert payload["error"]["code"] == "E_INTAKE_INCOMPLETE"
    assert payload["complete"] is False


def test_general_clarification_message_uses_only_remaining_questions(tmp_path: Path) -> None:
    for requirement, answers, route in (
        (VAGUE, {"metric": "throughput", "chassis": "127.0.0.1"}, None),
        ("OSPFv2 IPv4 单邻居建邻", None, "hltapi"),
    ):
        asked = mcp_server.stc_orch_ask(requirement, answers)
        prepared = mcp_server.stc_orch_prepare(requirement, answers, str(tmp_path / "pending"))
        assert asked["ok"] and not prepared["ok"]
        for result in (asked, prepared):
            assert result.get("route") == route
            assert result["error"]["code"] == "E_INTAKE_INCOMPLETE"
            assert result["complete"] is False and result["questions"]
            assert result["user_message"].splitlines()[2:] == [
                f"- {question['question']}" for question in result["questions"]]
        assert asked["questions"] == prepared["questions"]
        assert asked["user_message"] == prepared["user_message"]
    assert not (tmp_path / "pending").exists()


def test_prepare_message_distinguishes_saved_preview_and_draft(tmp_path: Path) -> None:
    preview = mcp_server.stc_orch_prepare(CLEAR, out_dir=str(tmp_path / "preview"))
    assert preview["ok"] and "计划预览" in preview["user_message"]
    assert preview["intent"] and preview["case"] and preview["case_md"] and preview["plan_summary"]

    draft = mcp_server.stc_orch_prepare("交换机 MAC 地址学习功能测试",
                                      out_dir=str(tmp_path / "draft"))
    assert draft["ok"] and not draft["complete"] and draft["route"] == "toolkit"
    assert draft["case"]["custom_method"]["status"] == "DESIGN_REQUIRED"
    assert "专用测试草案" in draft["user_message"] and "有待验证" in draft["user_message"]
    assert "execution" not in draft["case"] and draft["case_md"]
    for result in (preview, draft):
        assert "测试尚未运行" in result["user_message"]
        assert all(Path(path).is_file() and path in result["user_message"]
                   for path in result["files"].values())


def test_run_fake_is_dry_run(tmp_path: Path) -> None:
    payload = asyncio.run(mcp_server.stc_orch_run(CLEAR, None, True, str(tmp_path), 0.2))
    assert payload["ok"] is True, payload
    assert payload["status"] == "DRY-RUN"
    assert "DRY-RUN" in payload["summary"]
    assert Path(payload["files"]["report"]).is_file()
    assert Path(payload["files"]["evidence"]).is_file()


def test_prepare_routes_routing_requests_to_toolkit(tmp_path) -> None:
    payload = mcp_server.stc_orch_prepare(
        "测一下 OSPF 路由收敛，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2",
        out_dir=str(tmp_path),
    )
    assert payload["ok"] is True
    assert payload["route"] == "toolkit" and payload["recipe"] == "discover"
    assert payload["complete"] is False and payload["capability_gap"]
    assert payload["search_terms"] == ["ospf"]
    case = payload["case"]
    assert "execution" not in case
    assert case["requirements"]["protocols"] == ["ospf"]
    assert case["steps"] == [
        {"id": "K1", "phase": "discover", "query": "ospf", "requires_gate": False},
    ]
    plan = tmp_path / "toolkit-plan.md"
    assert plan.is_file()
    assert payload["files"]["toolkit_plan"] == str(plan)
    assert plan.read_text(encoding="utf-8") == payload["case_md"]
    assert "已安装高层配方" in payload["case_md"]


def test_run_from_case_path_executes_the_contract(tmp_path: Path) -> None:
    prepared = tmp_path / "prepared"
    payload = mcp_server.stc_orch_prepare(CLEAR, None, str(prepared))
    assert payload["ok"] is True, payload
    case = json.loads((prepared / "case.json").read_text(encoding="utf-8"))
    assert case["revision"] == 1

    run_out = tmp_path / "run"
    payload = asyncio.run(mcp_server.stc_orch_run(
        fake=True, out_dir=str(run_out), margin_sec=0.1, case=str(prepared)))
    assert payload["ok"] is True, payload
    assert payload["status"] == "DRY-RUN"
    assert Path(payload["files"]["report"]).is_file()
    assert "用例版本" in (prepared / "case.md").read_text(encoding="utf-8")

    case["parameters"]["duration_sec"] = 1.0
    (prepared / "case.json").write_text(
        json.dumps(case, ensure_ascii=False), encoding="utf-8")
    payload = asyncio.run(mcp_server.stc_orch_run(
        fake=True, out_dir=str(tmp_path / "bad"), margin_sec=0.1,
        case=str(prepared)))
    assert payload["ok"] is False
    assert payload["error"]["code"] == "E_CASE_STALE"


def test_run_routes_to_toolkit_offline(tmp_path: Path, monkeypatch) -> None:
    """A routable requirement produces a structured case and a dry-run result."""
    async def fake_offline(case, **kwargs):
        return {
            "schema_version": "2.0", "revision": 1,
            "case_id": case["case_id"],
            "generated_at": "", "requirement": case["requirement"],
            "routes": case["routes"], "queries": case["queries"],
            "status": "TOOLKIT-DRY-RUN", "executed_steps": ["K1.search"],
            "pending_steps": [], "receipts": [], "errors": [],
            "knowledge": {}, "assertions": case["assertions"],
            "evidence": case["evidence"],
            "gate": {"closed": True, "candidates": [], "note": ""},
            "next_steps": [],
        }

    monkeypatch.setattr(mcp_server, "run_generic", fake_offline)
    requirement = ("测一下 OSPF 路由收敛，机箱 10.132.238.189，"
                   "tx 1/1/1，rx 1/1/2")
    payload = asyncio.run(mcp_server.stc_orch_run(
        requirement, out_dir=str(tmp_path), margin_sec=0.1))
    assert payload["ok"] is True, payload
    assert payload["status"] == "TOOLKIT-DRY-RUN"
    assert (tmp_path / "toolkit-case.json").is_file()
    assert (tmp_path / "toolkit-report.md").is_file()
    assert Path(payload["files"]["toolkit_case"]).is_file()
    assert "离线不出 DUT 结论" in payload["summary"]


OSPF = "测一下 OSPF 路由收敛，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2"


def test_run_toolkit_case_by_path_routes_to_offline(tmp_path) -> None:
    case_dir = tmp_path / "toolkit-case"
    prepared = mcp_server.stc_orch_prepare(OSPF, out_dir=str(case_dir))
    assert prepared["ok"] is True
    case_path = case_dir / "toolkit-case.json"
    assert case_path.is_file()
    out = tmp_path / "run"
    payload = asyncio.run(mcp_server.stc_orch_run(
        out_dir=str(out), case=str(case_path)))
    assert payload["ok"] is True
    assert payload["route"] == "toolkit"
    assert payload["status"] == "TOOLKIT-DRY-RUN"
    assert "离线不出 DUT 结论" in payload["summary"]
    assert (out / "toolkit-report.md").is_file()


def test_case_and_requirement_conflict_returns_error(tmp_path) -> None:
    payload = asyncio.run(mcp_server.stc_orch_run(
        requirement=VAGUE, case=str(tmp_path / "case.json")))
    assert payload["ok"] is False
    assert payload["error"]["code"] == "E_CASE_ARG_CONFLICT"


def test_background_run_status_and_stop(tmp_path) -> None:
    async def scenario() -> tuple[dict, dict]:
        started = await mcp_server.stc_orch_run(
            requirement=CLEAR, fake=True, out_dir=str(tmp_path), background=True)
        run_id = started["run_id"]
        assert started["status"] == "RUNNING"
        status = await mcp_server.stc_orch_status(run_id)
        assert status["ok"] is True
        assert status["finished"] is False
        invalid = await mcp_server.stc_orch_status(run_id, wait_sec=-1)
        assert invalid["error"]["code"] == "E_INPUT_INVALID"
        final = await mcp_server.stc_orch_status(run_id, wait_sec=60)
        return started, final

    started, final = asyncio.run(scenario())
    assert started["next"][0].startswith("stc_orch_status")
    assert final["ok"] is True
    assert final["finished"] is True
    assert final["status"] in {"DRY-RUN", "FAIL", "INCONCLUSIVE"}
    assert final["measurement_status"] in {"DRY_RUN", "INCONCLUSIVE"}
    assert Path(final["files"]["report"]).is_file()
    assert final["summary"] in final["user_message"]
    assert final["files"]["report"] in final["user_message"]
    assert "未作产品判定" in final["user_message"]


def test_status_and_stop_unknown_run_id() -> None:
    status = asyncio.run(mcp_server.stc_orch_status("run-missing"))
    assert status["ok"] is False
    assert status["error"]["code"] == "E_RUN_NOT_FOUND"
    stopped = asyncio.run(mcp_server.stc_orch_stop("run-missing"))
    assert stopped["ok"] is False
    assert stopped["error"]["code"] == "E_RUN_NOT_FOUND"


def test_stop_requests_cancel_on_a_running_background_run(tmp_path) -> None:
    async def scenario() -> dict:
        started = await mcp_server.stc_orch_run(
            requirement=CLEAR, fake=True, out_dir=str(tmp_path),
            margin_sec=0.1, background=True)
        run_id = started["run_id"]
        return await mcp_server.stc_orch_stop(run_id, timeout_sec=120.0)

    payload = asyncio.run(scenario())
    assert payload["ok"] is True
    assert payload.get("stop_requested") is True or payload["status"] in {
        "DRY-RUN", "INCONCLUSIVE"}
