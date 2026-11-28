"""CLI pipeline tests: requirement -> questions -> case -> fake run (subprocess)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import ORCH_ROOT, REPO_SRC

VAGUE = "帮我测一下交换机的最大转发速率"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ORCH_ROOT / "src"), str(REPO_SRC)])
    env["STC_BACKEND"] = "fake"
    env["PYTHONUTF8"] = "1"
    env["STC_TCL_LIB_DIR"] = str(ORCH_ROOT / "tests" / "fixtures" / "stc-samples")
    return env


def test_server_env_forces_backend_and_keeps_inherited_vars(monkeypatch) -> None:
    from stc_orchestrator.cli import _server_env

    monkeypatch.setenv("STC_BACKEND", "fake")
    native_env = _server_env(False)
    assert native_env["STC_BACKEND"] == "native"
    assert any(key.lower() == "path" for key in native_env)
    assert "PYTHONPATH" in native_env
    assert _server_env(True)["STC_BACKEND"] == "fake"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "stc_orchestrator", *args],
        cwd=str(ORCH_ROOT),
        env=_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )


def test_ask_writes_questions_and_draft(tmp_path: Path) -> None:
    out = tmp_path / "ask"
    proc = _run("ask", "--requirement", VAGUE, "--out", str(out))
    assert proc.returncode == 0, proc.stderr
    assert (out / "questions.md").is_file()
    draft = json.loads((out / "draft.json").read_text(encoding="utf-8"))
    assert draft["complete"] is False
    assert any(item["field"] == "chassis" for item in draft["questions"])


def test_ask_unknown_protocol_writes_discovery_instead_of_rfc_questions(tmp_path: Path) -> None:
    proc = _run("ask", "--requirement", "测试 DHCP 地址池回收", "--out", str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    draft = json.loads((tmp_path / "draft.json").read_text(encoding="utf-8"))
    assert draft["recipe"] == "discover" and draft["questions"] == []
    assert draft["search_terms"] == ["dhcpv4"]
    assert "能力查找" in (tmp_path / "questions.md").read_text(encoding="utf-8")


def test_run_from_requirement_fake_is_dry_run(tmp_path: Path) -> None:
    out = tmp_path / "run"
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({
        "metric": "throughput",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
        "frame_sizes": [64],
        "duration_sec": 0.2,
        "dst_mac": "00:10:94:00:00:02",
    }), encoding="utf-8")
    proc = _run("run", "--requirement", VAGUE, "--answers", str(answers),
                "--fake", "--out", str(out), "--margin", "0.2")
    assert proc.returncode == 0, proc.stderr
    assert "DRY-RUN" in proc.stdout
    for name in ("case.md", "report.md", "evidence.json", "intent.json",
                 "draft.json", "topology.mmd"):
        assert (out / name).is_file(), name
    case_text = (out / "case.md").read_text(encoding="utf-8")
    assert "## 6. 通过判据" in case_text
    assert "127.0.0.1" in case_text


def test_run_from_prepared_case_and_tamper_is_rejected(tmp_path: Path) -> None:
    """--case executes the prepared contract; a hand-edited case is refused."""
    prepared = tmp_path / "prepared"
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({
        "metric": "throughput",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
        "frame_sizes": [64],
        "duration_sec": 0.2,
        "dst_mac": "00:10:94:00:00:02",
    }), encoding="utf-8")
    proc = _run("prepare", "--requirement", VAGUE, "--answers", str(answers),
                "--out", str(prepared))
    assert proc.returncode == 0, proc.stderr
    case_json = prepared / "case.json"
    case = json.loads(case_json.read_text(encoding="utf-8"))
    assert case["revision"] == 1
    assert "spec_hash" not in case

    out = tmp_path / "run"
    proc = _run("run", "--case", str(prepared), "--fake", "--out", str(out),
                "--margin", "0.1")
    assert proc.returncode == 0, proc.stderr
    assert "DRY-RUN" in proc.stdout
    assert "rev 1" in proc.stdout
    assert (out / "report.md").is_file()
    assert (out / "evidence.json").is_file()
    assert not (out / "case.json").exists(), "given case must stay the contract"

    case["parameters"]["duration_sec"] = 1.0
    case_json.write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
    proc = _run("run", "--case", str(prepared), "--fake",
                "--out", str(tmp_path / "bad"))
    assert proc.returncode == 2
    assert "不一致" in proc.stderr or "E_CASE_STALE" in proc.stderr


OSPF = "测一下 OSPF 路由收敛，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2"


def test_prepare_and_run_toolkit_case(tmp_path: Path) -> None:
    case_dir = tmp_path / "toolkit-case"
    proc = _run("prepare", "--requirement", OSPF, "--out", str(case_dir))
    assert proc.returncode == 0, proc.stderr
    assert (case_dir / "toolkit-case.json").is_file()
    assert (case_dir / "toolkit-plan.md").is_file()

    out = tmp_path / "run"
    proc = _run("run", "--case", str(case_dir / "toolkit-case.json"),
                "--fake", "--out", str(out))
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "rev 1" in proc.stdout
    assert "TOOLKIT-DRY-RUN" in proc.stdout
    assert (out / "toolkit-report.md").is_file()
    assert (out / "toolkit-case.json").is_file()


def test_edited_toolkit_case_runs_its_snapshot(tmp_path: Path) -> None:
    """Toolkit cases carry revision + snapshot; there is no per-file hash gate."""
    case_dir = tmp_path / "case"
    proc = _run("prepare", "--requirement", OSPF, "--out", str(case_dir))
    assert proc.returncode == 0, proc.stderr
    path = case_dir / "toolkit-case.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["queries"] = ["edited"]
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"
    proc = _run("run", "--case", str(path), "--fake", "--out", str(out))
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "TOOLKIT-DRY-RUN" in proc.stdout
    assert (out / "toolkit-report.md").is_file()


def test_case_and_requirement_are_mutually_exclusive(tmp_path: Path) -> None:
    proc = _run("run", "--case", str(tmp_path / "case.json"),
                "--requirement", VAGUE)
    assert proc.returncode == 2
    assert "三选一" in proc.stderr
