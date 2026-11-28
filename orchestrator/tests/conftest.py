"""Shared fixtures/helpers for the orchestrator tests (fake backend only, no chassis)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ORCH_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ORCH_ROOT.parent
REPO_SRC = REPO_ROOT / "src"
CATALOG_DIR = ORCH_ROOT / "catalog"

if str(ORCH_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ORCH_ROOT / "src"))


def fake_server_env() -> dict[str, str]:
    """Environment for a ``spirent_mcp`` child process backed by FakeBackend."""
    env = dict(os.environ)
    env["STC_BACKEND"] = "fake"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(REPO_SRC) + (os.pathsep + existing if existing else "")
    return env




@pytest.fixture(autouse=True)
def sample_index_environment(monkeypatch, tmp_path):
    """Point any toolkit subprocess at synthetic sample scripts and a fresh cache."""
    monkeypatch.setenv("STC_TCL_LIB_DIR", str(ORCH_ROOT / "tests/fixtures/stc-samples"))
    monkeypatch.setenv("STC_OUTPUT_DIR", str(tmp_path / "toolkit-cache"))

