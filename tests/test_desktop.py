"""Exercise installation into a disposable profile with another desktop plugin."""

import json
import runpy
from pathlib import Path

import pytest

registration = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/register_dsh.py"))


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    for relative in [".venv/Scripts/python.exe", "dsh/testcenter/SKILL.md"]:
        fixture = root / relative
        fixture.parent.mkdir(parents=True)
        fixture.touch()
    monkeypatch.setitem(registration["register"].__globals__, "ROOT", root)


def test_desktop_registers_one_connector_and_skill_and_is_idempotent(tmp_path):
    (tmp_path / "cordis.yml").touch()
    patch = tmp_path / "cordis.patch.yml"
    prefix = b'\xef\xbb\xbf- {"insert":[{"id":"unrelated","name":"user-plugin"}]}\r\n'
    patch.write_bytes(prefix)
    registration["register"](tmp_path)
    installed = patch.read_bytes()
    assert installed.startswith(prefix)
    records = json.loads(installed[len(prefix):].decode().splitlines()[1][2:])["insert"]
    connector, skill = records
    assert [connector["id"], skill["id"]] == ["stc-mcp", "stc-skill"]
    assert connector["config"]["args"][-2:] == ["-m", "spirent_mcp"]
    assert connector["config"]["serverName"] == "stc"
    assert skill["name"].endswith("/dsh/skill.mjs")
    assert "webui" not in skill["name"]
    registration["register"](tmp_path)
    assert patch.read_bytes() == installed


def test_desktop_preserves_an_incomplete_managed_section(tmp_path):
    (tmp_path / "cordis.yml").touch()
    patch = tmp_path / "cordis.patch.yml"
    original = registration["BEGIN"].encode() + b"\n"
    patch.write_bytes(original)
    with pytest.raises(ValueError, match="Incomplete"):
        registration["register"](tmp_path)
    assert patch.read_bytes() == original
