"""Exercise installation into a disposable profile with another desktop plugin."""

import json
import runpy
from pathlib import Path

import pytest

registration = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/register_dsh.py"))


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (tmp_path / "package.json").write_text('{"dsh":{"profile":{"bundles":[]}}}')
    for relative in [
        "dsh/package.json", ".venv/Scripts/python.exe", "dsh/skill.mjs",
        "dsh/testcenter/SKILL.md", "dsh/testcenter/references/methods-and-report.md",
    ]:
        fixture = root / relative
        fixture.parent.mkdir(parents=True, exist_ok=True)
        fixture.touch()
    monkeypatch.setitem(registration["register"].__globals__, "ROOT", root)


def installed_entries(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[:2] == [registration["BEGIN"], "- insert:"]
    assert lines[-1] == registration["END"]
    rows = []
    for i in range(2, len(lines) - 1, 3):
        identifier, name, config = lines[i:i + 3]
        rows.append({"id": identifier.removeprefix("    - id: "),
                     "name": json.loads(name.removeprefix("      name: ")),
                     "config": json.loads(config.removeprefix("      config: "))})
    return rows


def test_desktop_registers_connector_skill_and_preset_and_is_idempotent(tmp_path):
    (tmp_path / "cordis.yml").touch()
    patch = tmp_path / "cordis.patch.yml"
    prefix = (
        b'\xef\xbb\xbf- {"insert":[{"id":"unrelated","name":"user-plugin"}]}\r\n'
        b'- id: agent-preset-registry\r\n'
        b'  name: "@deepseek-ai/dsh-agent-preset-registry"\r\n'
        b'  config:\r\n'
        b'    default: standard\r\n'
        b'    selectedDefault: standard\r\n'
    )
    patch.write_bytes(prefix)
    registration["register"](tmp_path)
    assert patch.read_bytes() == prefix
    generated = tmp_path / "node_modules/dsh-testcenter/cordis.patch.yml"
    installed = generated.read_bytes()
    connector, skill, preset = installed_entries(generated)
    assert connector["id"] == "stc-mcp"
    assert skill["id"] == "stc-skill-" + skill["name"].split("?v=")[1]
    assert connector["config"]["args"][-2:] == ["-m", "spirent_mcp"]
    assert connector["config"]["serverName"] == "stc"
    assert "/dsh/skill.mjs?v=" in skill["name"]
    assert "webui" not in skill["name"]
    assert preset["id"] == "preset-testcenter"
    assert preset["name"] == "@deepseek-ai/dsh-agent-preset"
    assert preset["config"]["id"] == "testcenter"
    assert preset["config"]["name"] == "TestCenter"
    assert preset["config"]["order"] == 5
    plugins = preset["config"]["plugins"]
    assert [plugin["id"] for plugin in plugins] == [
        "persona", "time-context", "tool-skill", "tool-ask-user", "compaction",
    ]
    compaction = plugins[-1]
    assert compaction["name"] == "cordis:group"
    assert compaction["group"] is True
    assert compaction["isolate"] == {"compaction": True, "toolResultPruner": True}
    assert [child["id"] for child in compaction["config"]] == [
        "compaction-basic", "command-compact", "tool-result-pruner",
    ]
    assert b"selectedDefault: standard" in patch.read_bytes()
    registration["register"](tmp_path)
    assert generated.read_bytes() == installed
    reference = tmp_path / "project/dsh/testcenter/references/methods-and-report.md"
    reference.write_text("new reference", encoding="utf-8")
    registration["register"](tmp_path)
    assert generated.read_bytes() != installed
    assert patch.read_bytes().startswith(prefix)
    updated = installed_entries(generated)
    assert updated[0] == connector
    assert updated[1]["config"]["contentVersion"] != skill["config"]["contentVersion"]
    assert updated[2] == preset
    source = tmp_path / "project/src/spirent_mcp/vendor/bench.tcl"
    source.parent.mkdir(parents=True)
    source.write_text("# changed vendor code", encoding="utf-8")
    registration["register"](tmp_path)
    refreshed = installed_entries(generated)
    assert refreshed[1] == updated[1]
    assert refreshed[2] == preset
    assert refreshed[0]["config"]["env"] != connector["config"]["env"]


def test_desktop_rejects_unrecognized_entry_inside_managed_section(tmp_path):
    (tmp_path / "cordis.yml").touch()
    patch = tmp_path / "cordis.patch.yml"
    original = (
        f'{registration["BEGIN"]}\n'
        '- {"insert":[{"id":"unexpected-entry","name":"other"}]}\n'
        f'{registration["END"]}\n'
    ).encode()
    patch.write_bytes(original)
    with pytest.raises(ValueError, match="Unrecognized entry"):
        registration["register"](tmp_path)
    assert patch.read_bytes() == original


def test_desktop_preserves_an_incomplete_managed_section(tmp_path):
    (tmp_path / "cordis.yml").touch()
    patch = tmp_path / "cordis.patch.yml"
    original = registration["BEGIN"].encode() + b"\n"
    patch.write_bytes(original)
    with pytest.raises(ValueError, match="Incomplete"):
        registration["register"](tmp_path)
    assert patch.read_bytes() == original
