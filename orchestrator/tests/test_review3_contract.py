"""Offline contract tests for the review-3 orchestrator changes.

Covers the case.json contract, ``run --case`` isolation, the MCP case entry
point, the structured toolkit case/offline runner, and executor loss judging.
No chassis is touched: the single CLI/MCP run uses the fake backend.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import CATALOG_DIR, ORCH_ROOT, REPO_SRC
from stc_orchestrator import mcp_server
from stc_orchestrator.case import CaseError, load_case, plan_from_case, validate_case, write_case
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.executor import Executor
from stc_orchestrator.intake import parse_requirement
from stc_orchestrator.intent import intent_from_dict
from stc_orchestrator.mcp_client import McpClientError
from stc_orchestrator.planner import build_plan
from stc_orchestrator.toolkit_case import (
    INCONCLUSIVE,
    OFFLINE_STATUS,
    build_toolkit_case,
    run_offline,
    write_toolkit_outputs,
)

CASE_INTENT = {
    "test_type": "rfc2544.throughput",
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "frame_sizes": [64],
    "duration_sec": 0.2,
    "rate_min": 1,
    "rate_max": 100,
}

FLR_INTENT = {
    "test_type": "rfc2544.frame_loss_rate",
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "frame_sizes": [64],
    "duration_sec": 0.2,
    "rate_min": 1,
    "rate_max": 100,
    "loss_threshold_pct": 0.5,
}

OSPF = "测一下 OSPF 路由收敛，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2"


# -- helpers ---------------------------------------------------------------

def _write_case(case_dir: Path, **overrides) -> tuple[dict, Path]:
    """Build a valid case on disk and return (document, case.json path)."""
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({**CASE_INTENT, **overrides})
    plan = build_plan(intent, catalog)
    paths = write_case(intent, plan.entry, plan, case_dir)
    doc = json.loads(paths["case_json"].read_text(encoding="utf-8"))
    return doc, paths["case_json"]


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ORCH_ROOT / "src"),
                                         str(REPO_SRC)])
    env["STC_BACKEND"] = "fake"
    env["PYTHONUTF8"] = "1"
    env["STC_TCL_LIB_DIR"] = str(ORCH_ROOT / "tests" / "fixtures" / "stc-samples")
    return env


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "stc_orchestrator", *args],
        cwd=str(ORCH_ROOT),
        env=_cli_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )


# -- case.json contract ----------------------------------------------------

def test_case_json_has_contract_fields_and_revision(tmp_path):
    case_dir = tmp_path / "case"
    doc, case_json = _write_case(case_dir)
    assert case_json.is_file()
    assert (case_dir / "case.md").is_file()
    assert (case_dir / "topology.mmd").is_file()
    assert doc["schema_version"] == "2.2"
    assert doc["case_kind"] == "method"
    assert doc["revision"] == 1
    assert doc["created_at"]
    assert doc["case_id"].startswith("TC-RFC2544-THROUGHPUT-")
    for key in ("case_id", "method_id", "intent", "parameters", "steps",
                "pass_criteria", "requirement", "answers"):
        assert key in doc, key
    assert doc["intent"]["test_type"] == "rfc2544.throughput"
    assert doc["intent"]["tx_port"] == "1/1/1"
    assert "spec_hash" not in doc
    validate_case(doc)


def test_parameter_drift_is_rejected_as_stale(tmp_path):
    doc, case_json = _write_case(tmp_path / "case")
    doc["parameters"]["duration_sec"] = 9.0
    case_json.write_text(json.dumps(doc, ensure_ascii=False),
                         encoding="utf-8")
    with pytest.raises(CaseError) as excinfo:
        plan_from_case(load_case(case_json), load_catalog(CATALOG_DIR))
    assert excinfo.value.code == "E_CASE_STALE"
    assert "duration_sec" in str(excinfo.value)


def test_case_metadata_does_not_invalidate_the_snapshot(tmp_path):
    doc, _ = _write_case(tmp_path / "case")
    doc["title"] = "changed title"
    validate_case(doc)
    plan_from_case(doc, load_catalog(CATALOG_DIR))


def test_old_schema_and_missing_fields_are_invalid(tmp_path):
    doc, _ = _write_case(tmp_path / "case")
    legacy = copy.deepcopy(doc)
    legacy["schema_version"] = "1.0"
    with pytest.raises(CaseError) as excinfo:
        validate_case(legacy)
    assert excinfo.value.code == "E_CASE_INVALID"

    legacy_hash = copy.deepcopy(doc)
    legacy_hash["spec_hash"] = "deadbeef"
    with pytest.raises(CaseError):
        validate_case(legacy_hash)

    broken = copy.deepcopy(doc)
    del broken["revision"]
    with pytest.raises(CaseError) as excinfo:
        validate_case(broken)
    assert excinfo.value.code == "E_CASE_INVALID"

    missing_id = copy.deepcopy(doc)
    del missing_id["case_id"]
    with pytest.raises(CaseError) as excinfo:
        validate_case(missing_id)
    assert excinfo.value.code == "E_CASE_INVALID"


# -- CLI: run --case -------------------------------------------------------

def test_cli_run_case_executes_only_the_given_case(tmp_path):
    case_dir = tmp_path / "case"
    doc, case_json = _write_case(case_dir)
    before = case_json.read_bytes()
    out = tmp_path / "out"

    proc = _run_cli("run", "--case", str(case_dir), "--fake",
                    "--out", str(out), "--margin", "0.1")
    assert proc.returncode == 0, proc.stderr
    assert "DRY-RUN" in proc.stdout
    assert "rev 1" in proc.stdout
    assert "执行保存的输入快照" in proc.stdout
    assert (out / "report.md").is_file()
    assert (out / "evidence.json").is_file()
    assert not (out / "case.json").exists(), "given case must not be rewritten"
    written_intent = json.loads((out / "intent.json").read_text(encoding="utf-8"))
    assert written_intent == doc["intent"]
    assert case_json.read_bytes() == before


def test_cli_run_case_tamper_exits_two_without_running(tmp_path):
    case_dir = tmp_path / "case"
    doc, case_json = _write_case(case_dir)
    doc["parameters"]["duration_sec"] = 1.0
    case_json.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"

    proc = _run_cli("run", "--case", str(case_dir), "--fake",
                    "--out", str(out), "--margin", "0.1")
    assert proc.returncode == 2
    assert "不一致" in proc.stderr or "E_CASE_STALE" in proc.stderr
    assert not (out / "report.md").exists()
    assert not (out / "evidence.json").exists()


# -- MCP: stc_orch_run(case=...) ------------------------------------------

def test_mcp_run_case_executes_the_contract(tmp_path):
    case_dir = tmp_path / "case"
    doc, _ = _write_case(case_dir)
    out = tmp_path / "out"
    payload = asyncio.run(mcp_server.stc_orch_run(
        fake=True, out_dir=str(out), margin_sec=0.0, case=str(case_dir)))
    assert payload["ok"] is True, payload
    assert payload["status"] == "DRY-RUN"
    assert payload["case"]["revision"] == 1
    assert payload["case"]["case_id"] == doc["case_id"]
    assert Path(payload["files"]["case"]) == case_dir / "case.json"
    assert Path(payload["files"]["report"]).is_file()


def test_mcp_run_case_tamper_returns_stale_error(tmp_path):
    case_dir = tmp_path / "case"
    doc, case_json = _write_case(case_dir)
    doc["parameters"]["duration_sec"] = 1.0
    case_json.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    payload = asyncio.run(mcp_server.stc_orch_run(
        fake=True, out_dir=str(tmp_path / "out"), margin_sec=0.0,
        case=str(case_dir)))
    assert payload["ok"] is False
    assert payload["error"]["code"] == "E_CASE_STALE"
    assert "duration_sec" in payload["error"]["message"]


# -- toolkit case + offline runner -----------------------------------------

class _ToolkitStub:
    """Canned toolkit responses with an injectable per-tool failure."""

    def __init__(self, fail_tool: str = "") -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail_tool = fail_tool

    async def call(self, tool: str, /, **args) -> dict:
        self.calls.append((tool, args))
        if tool == self.fail_tool:
            raise McpClientError(
                "stub failure", tool=tool,
                envelope={"ok": False,
                          "error": {"code": "E_STUB", "message": "boom"}})
        if tool == "stc_api_search":
            query = args["query"]
            return {"ok": True, "count": 2, "results": [
                {"name": f"{query}Config", "kind": "config_type",
                 "summary": "cfg"},
                {"name": f"{query}Start", "kind": "command", "summary": "cmd"},
            ]}
        if tool == "stc_api_describe":
            return {"ok": True, "name": args["name"], "kind": "config_type",
                    "required_op": "objects", "executable": False,
                    "parents": ["port"], "children": [], "writable": {}}
        if tool == "stc_api_help":
            return {"ok": True, "name": args["name"],
                    "help": "Object: X\n Attributes:\n  name - "}
        if tool == "stc_api_examples":
            return {"ok": True, "count": 1, "results": [
                {"path": "SampleScripts/bgp.tcl", "purpose": "BGP sample"}]}
        if tool == "stc_api_recipe":
            return {"ok": True, "count": 1, "results": [
                {"name": "ospf_router", "title": "OSPF", "step_count": 8}]}
        raise AssertionError(f"unexpected tool {tool}")


def _toolkit_case() -> dict:
    return build_toolkit_case(parse_requirement(OSPF, load_catalog(CATALOG_DIR)))


def test_toolkit_case_has_structured_steps_and_gates():
    case = _toolkit_case()
    assert case["schema_version"] == "2.0"
    assert case["revision"] == 1
    assert case["created_at"]
    assert case["case_id"].startswith("TC-TOOLKIT-")
    assert case["route"] == "toolkit"
    assert case["queries"] == ["ospf"]
    assert "execution" not in case
    assert case["steps"] == [
        {"id": f"K{index}", "phase": "discover", "query": query, "requires_gate": False}
        for index, query in enumerate(case["queries"], 1)
    ]
    assert len(case["assertions"]) == 5
    for index, assertion in enumerate(case["assertions"], 1):
        assert assertion.startswith(f"A{index} ")
    assert "不得声称 PASS" in case["assertions"][4]
    fields = [item["field"] for item in case["evidence"]]
    assert fields == ["receipts", "knowledge.describe",
                      "knowledge.examples", "knowledge.recipes", "result_rows"]
    assert any("TOOLKIT-DRY-RUN" in item for item in case["verdict_policy"])


def test_toolkit_offline_runner_never_returns_pass():
    case = _toolkit_case()
    client = _ToolkitStub()
    result = asyncio.run(run_offline(case, client))
    assert result["status"] == OFFLINE_STATUS
    assert result["status"] != "PASS"
    assert result["status"] != INCONCLUSIVE
    assert result["errors"] == []
    assert result["gate"]["closed"] is True
    assert result["gate"]["candidates"]
    assert all(item["executable"] is False
               for item in result["gate"]["candidates"])
    assert set(result["pending_steps"]) == set()
    assert len(result["receipts"]) == len(client.calls)
    assert all(receipt["ok"] is True for receipt in result["receipts"])
    query = case["queries"][0]
    assert [(row["step"], row["tool"], row["args"]) for row in result["receipts"]] == [
        ("K1.recipe", "stc_api_recipe", {"query": query}),
        ("K1.r1.recipe", "stc_api_recipe", {"name": "ospf_router"}),
        ("K1.examples", "stc_api_examples", {"query": query, "limit": 2}),
        ("K1.search", "stc_api_search", {"query": query, "kind": "any", "limit": 20}),
        ("K1.h1.describe", "stc_api_describe", {"name": f"{query}Config", "kind": "config_type"}),
        ("K1.h2.describe", "stc_api_describe", {"name": f"{query}Start", "kind": "command"}),
    ]
    assert result["knowledge"]["search"][0]["query"] == case["queries"][0]
    assert result["knowledge"]["describe"][0]["required_op"] == "objects"
    assert result["knowledge"]["help"] == [], "known classes skip Tcl help"
    assert result["knowledge"]["examples"]
    assert result["knowledge"]["recipes"]


def test_toolkit_offline_single_step_error_is_inconclusive():
    case = _toolkit_case()
    client = _ToolkitStub(fail_tool="stc_api_examples")
    result = asyncio.run(run_offline(case, client))
    assert result["status"] == INCONCLUSIVE
    assert result["status"] != OFFLINE_STATUS
    assert result["errors"]
    assert {error["code"] for error in result["errors"]} == {"E_STUB"}
    assert all(error["tool"] == "stc_api_examples" for error in result["errors"])
    failed = [receipt for receipt in result["receipts"] if not receipt["ok"]]
    assert failed
    assert all("error" in receipt for receipt in failed)
    assert result["knowledge"]["search"], "other steps still recorded"
    assert set(result["pending_steps"]) == set()


def test_write_toolkit_outputs_writes_exactly_three_files(tmp_path):
    case = _toolkit_case()
    result = asyncio.run(run_offline(case, _ToolkitStub()))
    out = tmp_path / "out"
    paths = write_toolkit_outputs(case, result, out)
    assert set(paths) == {"toolkit_case", "toolkit_result", "toolkit_report"}
    assert sorted(path.name for path in out.iterdir()) == [
        "toolkit-case.json", "toolkit-report.md", "toolkit-result.json"]
    written_case = json.loads(paths["toolkit_case"].read_text(encoding="utf-8"))
    written_result = json.loads(paths["toolkit_result"].read_text(encoding="utf-8"))
    assert written_case["schema_version"] == "2.0"
    assert written_case["revision"] == 1
    assert written_case["case_id"] == case["case_id"]
    assert written_result["status"] == OFFLINE_STATUS
    report = paths["toolkit_report"].read_text(encoding="utf-8")
    assert "# 通用 API 层（toolkit）测试报告" in report
    for section in ("## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6."):
        assert section in report
    assert "不是 DUT 性能结论" in report


# -- executor loss judging and stop ordering -------------------------------

class _ExecutorStub:
    """Record every tool call and replay scripted stats rows."""

    def __init__(self, stats_rows: list[dict], stop: dict) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.stats_rows = list(stats_rows)
        self.stop = stop

    async def call(self, tool: str, /, **args) -> dict:
        self.calls.append((tool, args))
        if tool == "stc_env":
            return {"ok": True, "backend": "fake"}
        if tool == "stc_discover":
            return {"ok": True, "session_id": "session-1", "ports": []}
        if tool == "stc_reserve":
            return {"ok": True}
        if tool == "stc_apply":
            return {"ok": True, "traffic_id": "traffic-1"}
        if tool == "stc_start":
            return {"ok": True}
        if tool == "stc_stats":
            if not self.stats_rows:
                raise AssertionError("unexpected extra stc_stats call")
            return {"ok": True, **self.stats_rows.pop(0)}
        if tool == "stc_stop":
            return dict(self.stop)
        if tool == "stc_panic":
            return {"ok": True}
        raise AssertionError(f"unexpected tool {tool}")


async def _no_sleep(_seconds: float) -> None:
    return None


def _flr_plan(threshold: float):
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({**FLR_INTENT, "loss_threshold_pct": threshold})
    return build_plan(intent, catalog)


def _stats(tx: int, rx: int, loss_frames: int, loss_pct: float) -> dict:
    return {"tx_frames": tx, "rx_frames": rx, "loss_frames": loss_frames,
            "loss_pct": loss_pct, "generator_state": "STOPPED", "per_flow": [{
                "id": "frame_loss_rate-64B", "tx_port": "1/1/1", "rx_port": "1/1/2",
                "tx_frames": tx, "rx_frames": rx, "loss_frames": loss_frames,
                "duplicate_frames": 0, "wrong_port_sig_frames": 0,
            }]}


def _payload(row: dict) -> dict:
    """The executor stores the whole stc_stats response, including ok."""
    return {"ok": True, **row}


def _run_executor(client: _ExecutorStub, plan) -> object:
    # This stub counts the trial read/stop pairs; final re-check is covered by the e2e tests.
    plan = replace(plan, final_check=False)
    executor = Executor(client, mode="fake", sleep=_no_sleep)
    return asyncio.run(executor.run(plan))


def test_confirmed_stop_reads_stats_twice_and_keeps_both():
    pre = _stats(200, 200, 0, 0.0)
    post = _stats(200, 199, 1, 0.5)
    client = _ExecutorStub([pre, post], {"stopped": "confirmed"})
    plan = _flr_plan(0.5)
    assert plan.loss_threshold_pct == 0.5
    result = _run_executor(client, plan)

    tools = [tool for tool, _ in client.calls]
    assert tools.count("stc_stats") == 2
    first_stats = tools.index("stc_stats")
    stop_at = tools.index("stc_stop")
    second_stats = tools.index("stc_stats", first_stats + 1)
    assert first_stats < stop_at < second_stats

    series = result.series[0]
    assert series.passed is True
    assert series.best_rate == 100.0
    trial = series.trials[0]
    assert trial.stats_before_stop == _payload(pre)
    assert trial.stats == _payload(post)
    assert trial.passed is True
    assert trial.loss_pct == 0.5
    assert trial.stop == {"stopped": "confirmed"}
    assert trial.to_dict()["stats_before_stop"] == _payload(pre)
    assert result.errors == []
    assert result.released is True
    assert client.calls[-1][0] == "stc_reserve"
    assert client.calls[-1][1]["action"] == "release"


def test_threshold_exceeded_fails_despite_confirmed_stop():
    pre = _stats(100, 100, 0, 0.0)
    post = _stats(100, 99, 1, 1.0)
    client = _ExecutorStub([pre, post], {"stopped": "confirmed"})
    result = _run_executor(client, _flr_plan(0.5))
    series = result.series[0]
    assert series.passed is False
    assert series.best_rate is None
    trial = series.trials[0]
    assert trial.passed is False
    assert trial.loss_pct == 1.0
    assert trial.stats == _payload(post)
    assert trial.stats_before_stop == _payload(pre)


def test_zero_threshold_fails_on_one_lost_frame():
    pre = _stats(100, 100, 0, 0.0)
    post = _stats(100, 99, 1, 1.0)
    client = _ExecutorStub([pre, post], {"stopped": "confirmed"})
    result = _run_executor(client, _flr_plan(0.0))
    series = result.series[0]
    assert series.passed is False
    trial = series.trials[0]
    assert trial.passed is False
    assert trial.loss_pct == 1.0
    assert trial.stats == _payload(post)


def test_unconfirmed_stop_skips_second_stats_and_blocks_pass():
    pre = _stats(100, 100, 0, 0.0)
    client = _ExecutorStub([pre], {"stopped": "unconfirmed",
                                   "manual_steps": ["check Generator.State"]})
    result = _run_executor(client, _flr_plan(0.0))

    tools = [tool for tool, _ in client.calls]
    assert tools.count("stc_stats") == 1
    assert "stc_stop" in tools
    series = result.series[0]
    assert series.stop_confirmed is False
    assert series.passed is False
    assert series.best_rate is None
    trial = series.trials[0]
    assert trial.stats == _payload(pre)
    assert trial.stats_before_stop == _payload(pre)
    assert trial.stop["stopped"] == "unconfirmed"
    codes = [error["code"] for error in result.errors]
    assert "E_STOP_UNCONFIRMED" in codes
    stop_error = next(error for error in result.errors
                      if error["code"] == "E_STOP_UNCONFIRMED")
    assert stop_error["tool"] == "stc_stop"
    assert stop_error["stage"] == "stop"
    assert result.released is False
