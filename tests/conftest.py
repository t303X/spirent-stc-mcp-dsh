"""Shared pytest fixtures for the thin v0 Spirent MCP server.

Every test runs offline: the autouse fixture forces the fake backend, disables
the port allowlist and hands each test an empty in-memory session registry.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from spirent_mcp import server  # noqa: E402  (import after the sys.path tweak)


@pytest.fixture(autouse=True)
def fake_server_env(monkeypatch):
    """Force offline config and a clean session registry around every test."""
    monkeypatch.setattr(server.CONFIG, "backend", "fake")
    monkeypatch.setattr(server.CONFIG, "port_allowlist", [])
    server._SESSIONS.clear()
    yield
    server._SESSIONS.clear()
