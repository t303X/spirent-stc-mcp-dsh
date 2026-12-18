"""Registration tests: each case writes to a temporary profile, never a user profile."""
import hashlib
import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_register_dsh():
    path = ROOT / "scripts" / "register_dsh.py"
    spec = importlib.util.spec_from_file_location("register_dsh", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


register_dsh = load_register_dsh()


def patch_payload(section: str) -> dict:
    lines = section.splitlines()
    assert lines[0] == register_dsh.BEGIN
    assert lines[-1] == register_dsh.END
    assert len(lines) == 3
    return json.loads(lines[1][2:])


@pytest.fixture
def profile(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "TestCenter 项目"
    shutil.copytree(ROOT / "dsh", root / "dsh", ignore=shutil.ignore_patterns("cordis.patch.yml"))
    monkeypatch.setattr(register_dsh, "ROOT", root)
    (tmp_path / "package.json").write_text(json.dumps({
        "dsh": {"profile": {"bundles": ["another-plugin"]}},
        "dependencies": {"another-plugin": "0.9.0"},
    }))
    (tmp_path / "cordis.yml").write_text("- {}\n", encoding="utf-8")
    return tmp_path


def test_portable_registration_uses_extracted_python(profile: Path) -> None:
    python = register_dsh.ROOT / "runtime/python/python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    register_dsh.register(profile)
    config = register_dsh.build_entries()[0]["config"]
    assert Path(config["command"]) == python
    assert register_dsh.plugin_status(profile)


def test_section_registers_connector_skill_preset_and_tool_scope() -> None:
    entries = patch_payload(register_dsh.build_patch_section())["insert"]
    assert entries[0]["id"] == "stc-mcp"
    assert entries[0]["name"] == "@deepseek-ai/dsh-mcp-client"
    connector = entries[0]["config"]
    assert connector["serverName"] == "stc"
    assert connector["cwd"] == str(ROOT)
    assert connector["env"]["STC_SERVICE_REVISION"]
    skill_module = ROOT / "dsh" / "skill.mjs"
    skill_version = hashlib.sha256(skill_module.read_bytes()).hexdigest()[:16]
    assert entries[1]["id"] == f"stc-skill-{skill_version}"
    assert entries[2]["id"] == "preset-testcenter"
    plugins = entries[2]["config"]["plugins"]
    assert [plugin["id"] for plugin in plugins[:4]] == [
        "persona", "time-context", "tool-skill", "tool-ask-user"]
    scope = plugins[4]
    assert scope["id"] == "tool-scope"
    scope_module = ROOT / "dsh" / "tool-scope.mjs"
    scope_version = hashlib.sha256(scope_module.read_bytes()).hexdigest()[:16]
    assert scope["name"] == f"{scope_module.as_uri()}?v={scope_version}"
    assert plugins[5]["id"] == "compaction"


def test_section_is_stable_between_builds() -> None:
    assert register_dsh.build_patch_section() == register_dsh.build_patch_section()


def test_skill_content_and_docx_template_bump_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "project"
    for relative in (
        ".venv/Scripts/python.exe",
        "dsh/skill.mjs",
        "dsh/tool-scope.mjs",
        "dsh/testcenter/SKILL.md",
        "dsh/testcenter/references/methods-and-report.md",
        "src/spirent_mcp/server.py",
        "src/spirent_mcp/templates/testcase_template.docx",
    ):
        p = root / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"initial")
    monkeypatch.setattr(register_dsh, "ROOT", root)
    monkeypatch.setitem(register_dsh.build_entries.__globals__, "ROOT", root)
    monkeypatch.setitem(register_dsh.service_revision.__globals__, "ROOT", root)

    before_entries = register_dsh.build_entries()
    rev1 = before_entries[0]["config"]["env"]["STC_SERVICE_REVISION"]
    cv1 = before_entries[1]["config"]["contentVersion"]

    (root / "dsh/testcenter/references/methods-and-report.md").write_bytes(b"updated-ref")
    after_skill = register_dsh.build_entries()
    assert after_skill[1]["config"]["contentVersion"] != cv1

    (root / "src/spirent_mcp/templates/testcase_template.docx").write_bytes(b"updated-docx")
    after_docx = register_dsh.build_entries()
    assert after_docx[0]["config"]["env"]["STC_SERVICE_REVISION"] != rev1


@pytest.mark.parametrize("api", ["schemas", "getAll"])
def test_dsh_skill_and_tool_scope_plugins_execute_in_node(api) -> None:
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    assert node is not None, "node executable must be available for DSH JS plugin check"
    script = f"""
import * as skillMod from {(ROOT / 'dsh/skill.mjs').as_uri()!r};
import * as scopeMod from {(ROOT / 'dsh/tool-scope.mjs').as_uri()!r};
const registeredSkills = [];
skillMod.apply({{ skills: {{ register: (s) => registeredSkills.push(s) }} }});
const handlers = {{}};
let restrictedAgent = null;
const published = [
  {{ name: 'mcp__stc__stc_api' }},
  {{ name: 'ask_user_question' }},
  {{ name: 'skill' }},
  {{ name: 'shell' }},
];
const ctx = {{
  tools: {{ {api}: () => published }},
  agentPresets: {{ presetForSession: () => 'testcenter' }},
  on: (evt, fn) => {{ handlers[evt] = fn; }},
  logger: {{ warn: () => {{}} }},
}};
scopeMod.apply(ctx);
handlers['agent/created']({{
  agent: {{
    id: 'a1',
    session: 's1',
    ctx: {{
      tools: {{ restrict: (a) => {{ restrictedAgent = a; }} }},
      effect: () => {{}},
    }},
  }},
}});
console.log(JSON.stringify({{
  skillName: registeredSkills[0].name,
  hasSkillMd: registeredSkills[0].content.includes('TestCenter'),
  allow: restrictedAgent.allow,
  inject: scopeMod.inject,
}}));
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, check=True,
    )
    out = json.loads(proc.stdout)
    assert out["skillName"] == "testcenter"
    assert out["hasSkillMd"] is True
    assert out["allow"] == ["mcp__stc__stc_api", "ask_user_question", "skill"]
    assert out["inject"] == ["tools", "agentPresets"]


def test_section_omits_tool_scope_when_the_bundle_module_is_missing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "project"
    for relative in [".venv/Scripts/python.exe", "dsh/skill.mjs",
                     "dsh/testcenter/SKILL.md",
                     "dsh/testcenter/references/methods-and-report.md"]:
        fixture = root / relative
        fixture.parent.mkdir(parents=True, exist_ok=True)
        fixture.touch()
    monkeypatch.setitem(register_dsh.build_entries.__globals__, "ROOT", root)
    plugins = register_dsh.build_entries()[2]["config"]["plugins"]
    assert [plugin["id"] for plugin in plugins] == [
        "persona", "time-context", "tool-skill", "tool-ask-user", "compaction"]
    assert "without tool scoping" in capsys.readouterr().err


def test_register_writes_only_into_the_given_profile(profile: Path) -> None:
    register_dsh.register(profile)
    assert register_dsh.plugin_status(profile)
    assert not (profile / "cordis.patch.yml").exists()
    package = json.loads((profile / "package.json").read_bytes())
    assert package["dsh"]["profile"]["bundles"] == ["another-plugin", "dsh-testcenter"]
    assert package["dependencies"]["dsh-testcenter"].startswith("link:")
    bundle = profile / "node_modules/dsh-testcenter"
    assert bundle.resolve() == register_dsh.ROOT / "dsh"
    text = (bundle / "cordis.patch.yml").read_text(encoding="utf-8")
    assert text.splitlines()[1] == "- insert:"
    assert [line.strip() for line in text.splitlines() if line.startswith("    - id:")] == [
        f"- id: {row['id']}" for row in register_dsh.build_entries()
    ]
    assert text.count(register_dsh.BEGIN) == 1
    assert text.count(register_dsh.END) == 1
    assert "tool-scope" in text


def test_register_is_idempotent(profile: Path) -> None:
    register_dsh.register(profile)
    target = profile / "package.json"
    first = target.read_bytes()
    before = target.stat()
    register_dsh.register(profile)
    assert target.read_bytes() == first
    assert target.stat().st_mtime_ns == before.st_mtime_ns


def test_migrate_direct_registration_keeps_crlf_and_other_plugins(profile):
    patch = profile / "cordis.patch.yml"
    original = b'# user content\r\n- {"insert":[]}\r\n'
    legacy = register_dsh.merge_patch(original.decode())
    patch.write_bytes(legacy.encode())
    register_dsh.register(profile)
    assert patch.read_bytes() == original
    assert register_dsh.plugin_status(profile)


def test_disabled_plugin_stays_disabled_on_upgrade_then_uninstalls(profile):
    manifest = profile / "package.json"
    original = json.loads(manifest.read_bytes())
    register_dsh.register(profile)
    config = json.loads(manifest.read_bytes())
    config["dsh"]["profile"]["bundles"].remove(register_dsh.NAME)
    manifest.write_text(json.dumps(config))
    assert not register_dsh.plugin_status(profile)
    assert not register_dsh.register(profile)
    assert not register_dsh.plugin_status(profile)
    register_dsh.register(profile, remove=True)
    assert json.loads(manifest.read_bytes()) == original
    assert not (profile / "node_modules/dsh-testcenter").exists()
    assert (register_dsh.ROOT / "dsh/package.json").is_file()


def test_install_failure_restores_old_layer(profile, monkeypatch):
    overlay = profile / "cordis.patch.yml"
    old = register_dsh.build_patch_section().encode()
    overlay.write_bytes(old)
    replace = register_dsh._replace

    def fail(path, previous, new):
        if path == profile / "package.json":
            raise PermissionError()
        replace(path, previous, new)

    monkeypatch.setattr(register_dsh, "_replace", fail)
    with pytest.raises(PermissionError):
        register_dsh.register(profile)
    assert overlay.read_bytes() == old
    assert not (profile / "node_modules/dsh-testcenter").exists()


def legacy_section(*ids: str) -> str:
    rows = [{"id": row} for row in ids]
    return "\n".join((
        register_dsh.BEGIN,
        "- " + json.dumps({"insert": rows}),
        register_dsh.END,
    ))


def test_merge_patch_replaces_a_legacy_section_in_place() -> None:
    original = "# keep\n" + legacy_section("stc-mcp", "stc-skill-0123456789abcdef",
                                           "preset-testcenter") + "\n# tail\n"
    merged = register_dsh.merge_patch(original)
    assert merged.startswith("# keep\n")
    assert merged.endswith("\n# tail\n")
    assert merged.count(register_dsh.BEGIN) == 1
    assert "tool-scope" in merged


def test_merge_patch_accepts_legacy_stc_rows() -> None:
    merged = register_dsh.merge_patch(legacy_section(
        "stc-orchestrator-mcp", "stc-adapter-legacy") + "\n")
    assert "stc-mcp" in merged
    assert "tool-scope" in merged


def test_merge_patch_replaces_a_dsh_formatted_section() -> None:
    # DSH rewrites the patch file with multi-line flow mappings after applying
    # it, so re-registration must not depend on the compact one-line format.
    reformatted = "\n".join((
        "# keep",
        register_dsh.BEGIN,
        "- {",
        '    "insert":',
        "      [",
        "        {",
        '            "id": "stc-mcp",',
        '            "config": {"serverName": "stc"},',
        "        },",
        "        {",
        '            "id": "stc-skill-0123456789abcdef",',
        '            "config": {"plugins": [{"id": "persona"}, {"id": "tool-scope"}]},',
        "        },",
        "        {",
        '            "id": "preset-testcenter",',
        '            "config": {"plugins": [{"id": "compaction-basic"}]},',
        "        },",
        "      ],",
        "}",
        register_dsh.END,
        "# tail",
    ))
    merged = register_dsh.merge_patch(reformatted)
    assert merged.startswith("# keep")
    assert merged.endswith("# tail")
    assert merged.count(register_dsh.BEGIN) == 1
    assert "tool-scope" in merged


def test_merge_patch_rejects_foreign_rows() -> None:
    with pytest.raises(ValueError, match="Unrecognized entry"):
        register_dsh.merge_patch(legacy_section("someone-else") + "\n")


def test_merge_patch_rejects_duplicate_sections() -> None:
    section = legacy_section("stc-mcp")
    with pytest.raises(ValueError, match="Incomplete or duplicate"):
        register_dsh.merge_patch(section + "\n" + section + "\n")


def test_register_requires_a_profile(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Expected a DSH profile"):
        register_dsh.register(tmp_path)
    assert not (tmp_path / "cordis.patch.yml").exists()


def test_unregister_preserves_other_plugins_and_subsequent_edits(profile):
    patch = profile / "cordis.patch.yml"
    prefix = b'\xef\xbb\xbf- {"id":"other"}\r\n\r\n'
    suffix = b'- {"id":"newer"}\r\n'
    patch.write_bytes(prefix)
    register_dsh.register(profile)
    patch.write_bytes(patch.read_bytes() + suffix)
    register_dsh.register(profile, remove=True)
    register_dsh.register(profile, remove=True)
    assert patch.read_bytes() == prefix + suffix


def test_unregister_preserves_an_installation_from_another_directory(profile, monkeypatch):
    register_dsh.register(profile)
    patch = profile / "package.json"
    old = patch.read_bytes()
    monkeypatch.setattr(register_dsh, "ROOT", profile / "older")
    with pytest.raises(ValueError, match="另一个目录"):
        register_dsh.register(profile, remove=True)
    assert patch.read_bytes() == old


def test_profile_override(monkeypatch, tmp_path):
    monkeypatch.delenv("DSH_PROFILE_DIR", raising=False)
    monkeypatch.setenv("DSH_HOME", str(tmp_path))
    assert register_dsh.default_profile() == tmp_path / "profiles/desktop"
    monkeypatch.setenv("DSH_PROFILE_DIR", str(tmp_path / "custom"))
    assert register_dsh.default_profile() == tmp_path / "custom"


def test_tool_scope_module_exports_a_local_plugin() -> None:
    source = (ROOT / "dsh" / "tool-scope.mjs").read_text(encoding="utf-8")
    assert re.search(r"export const inject = \['tools', 'agentPresets'\]", source)
    assert "export function apply(ctx)" in source
    assert "presetForSession" in source
    assert "agent.ctx.tools.restrict({ allow })" in source
    assert "'agent/created'" in source
    assert "{ global: true }" in source
