"""Verify that a request for a case does not start a traffic run."""
from __future__ import annotations

import asyncio

import pytest
from stc_orchestrator import mcp_server

DETAILS = ("测64字节的二层零丢包吞吐，测量即可，不设产品门槛。机箱 192.0.2.10，"
           "TX 1/1/1、RX 1/1/2，目的 MAC 02:00:00:00:00:02。其他参数用默认值。")


@pytest.mark.parametrize(("instruction", "fake", "background"), [
    ("帮我生成用例。", True, True),
    ("先把用例给我看。", True, False),
    ("先给我看用例。", True, False),
    ("给我看看单向吞吐的用例。", True, False),
    ("请展示测试计划。", False, True),
    ("只准备方案，不要执行。", False, False),
    ("生成用例，如果我确认，运行。", True, True),
    ("生成用例，运行前给我检查。", True, True),
    ("请准备一份用例，执行这个用例前给我看。", True, True),
    ("不执行测试。", True, True),
])
def test_run_rejects_prepare_only_before_creating_artifacts(
    monkeypatch, tmp_path, instruction, fake, background,
):
    monkeypatch.delenv("STC_OFFLINE_ONLY", raising=False)
    result = asyncio.run(mcp_server.stc_orch_run(
        instruction + DETAILS, fake=fake, background=background, out_dir=str(tmp_path)))
    assert result["error"]["code"] == "E_PREPARE_ONLY"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("instruction", [
    "", "生成用例并运行。", "运行后生成报告。", "生成用例并运行，如果失败就停止。",
    "生成用例并离线跑一下。", "生成用例。不要跑真机，先离线跑一下。",
])
def test_run_keeps_execution_requests(monkeypatch, tmp_path, instruction):
    async def run_selected(*args):
        return {"status": "DRY-RUN"}

    monkeypatch.setattr(mcp_server, "_run_selected", run_selected)
    result = asyncio.run(mcp_server.stc_orch_run(instruction + DETAILS, out_dir=str(tmp_path)))
    assert result["status"] == "DRY-RUN"


def test_saved_prepare_only_case_requires_later_execution_request(monkeypatch, tmp_path):
    async def run_selected(*args):
        return {"status": "DRY-RUN"}

    monkeypatch.setattr(mcp_server, "_run_selected", run_selected)
    original = "帮我生成用例。" + DETAILS
    saved = mcp_server.stc_orch_prepare(original, out_dir=str(tmp_path / "case"))
    assert saved["ok"], saved
    case_path = saved["files"]["case_json"]
    target = tmp_path / "runs"
    for instruction in ("", original, "不要运行。", "运行前先给我看。", "执行前先给我看用例。",
                        "如果方便，运行这个用例。"):
        result = asyncio.run(mcp_server.stc_orch_run(
            case=case_path, background=True, execution_request=instruction, out_dir=str(target)))
        assert result["error"]["code"] == "E_PREPARE_ONLY", result
    assert not target.exists()

    for instruction in ("现在运行这个用例。", "现在跑吧", "就按这个用例跑一下", "开始离线演练",
                        "开测", "不要跑真机，先离线跑一下"):
        result = asyncio.run(mcp_server.stc_orch_run(
            case=case_path, execution_request=instruction, out_dir=str(target)))
        assert result["status"] == "DRY-RUN", result


@pytest.mark.parametrize("instruction", ["不要跑真机，先离线跑一下。", "生成用例并离线跑一下。"])
def test_offline_execution_request_blocks_native(monkeypatch, tmp_path, instruction):
    monkeypatch.delenv("STC_OFFLINE_ONLY", raising=False)
    result = asyncio.run(mcp_server.stc_orch_run(
        instruction + DETAILS, fake=False, out_dir=str(tmp_path)))
    assert result["error"]["code"] == "E_OFFLINE_ONLY"
    assert not list(tmp_path.iterdir())
