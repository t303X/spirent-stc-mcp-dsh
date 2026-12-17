"""Register the TestCenter service and ordinary-chat skill in the DSH desktop profile."""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BEGIN = "# BEGIN TESTCENTER OFFLINE DESKTOP"
END = "# END TESTCENTER OFFLINE DESKTOP"
# Top-level rows plus the plugin ids nested inside preset-testcenter: DSH may
# reformat the section after applying it, so a regex fallback sees every id.
ALLOWED_IDS = {
    "stc-mcp", "stc-skill", "stc-orchestrator-mcp", "preset-testcenter", "testcenter",
    "persona", "time-context", "tool-skill", "tool-ask-user", "tool-scope",
    "compaction", "compaction-basic", "command-compact", "tool-result-pruner",
}


def service_revision() -> str:
    digest = hashlib.sha256()
    watched = [
        ("src/spirent_mcp", ROOT / "src" / "spirent_mcp", {".py", ".tcl", ".docx"}),
        ("capabilities", ROOT / "capabilities", {".json"}),
        ("config", ROOT / "config", {".json"}),
    ]
    for label, folder, suffixes in watched:
        if not folder.is_dir():
            continue
        for path in sorted(p for p in folder.rglob("*") if p.suffix in suffixes):
            rel = f"{label}/{path.relative_to(folder).as_posix()}"
            digest.update(rel.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


def _python_executable() -> Path:
    venv = ROOT / ".venv" / "Scripts" / "python.exe"
    if venv.is_file():
        return venv
    if sys.version_info >= (3, 10) and Path(sys.executable).is_file():
        return Path(sys.executable)
    return venv


def build_entries() -> list[dict]:
    """Build the connector, skill, and preset rows without reading a profile."""
    python = _python_executable()
    connector = {"id": "stc-mcp", "name": "@deepseek-ai/dsh-mcp-client", "config": {
        "serverName": "stc", "transport": "stdio", "failOnStartupError": True,
        "toolCallTimeoutMs": 480000, "command": str(python),
        "args": ["-I", "-u", "-X", "utf8", "-m", "spirent_mcp"], "cwd": str(ROOT),
        "env": {"STC_SERVICE_REVISION": service_revision()}}}
    bundle = ROOT / "dsh" / "testcenter"
    content = [path.read_bytes() for path in (bundle / "SKILL.md",
                                               bundle / "references/methods-and-report.md")]
    module = ROOT / "dsh" / "skill.mjs"
    module_version = hashlib.sha256(module.read_bytes()).hexdigest()[:16]
    # Cordis can retain the previous apply() when a slot keeps the same ID.
    skill = {"id": f"stc-skill-{module_version}", "name": f"{module.as_uri()}?v={module_version}",
             "config": {"contentVersion": hashlib.sha256(b"\0".join(content)).hexdigest()}}
    scope_module = ROOT / "dsh" / "tool-scope.mjs"
    if scope_module.is_file():
        scope_version = hashlib.sha256(scope_module.read_bytes()).hexdigest()[:16]
        tool_scope = [{"id": "tool-scope",
                       "name": f"{scope_module.as_uri()}?v={scope_version}"}]
    else:
        # A bundle copied without the scope plugin still registers a loadable preset;
        # a row that points at a missing module would break preset mounting.
        print(f"warning: {scope_module} not found; preset registered without tool scoping",
              file=sys.stderr)
        tool_scope = []
    preset = {
        "id": "preset-testcenter",
        "name": "@deepseek-ai/dsh-agent-preset",
        "config": {
            "id": "testcenter",
            "name": "TestCenter",
            "description": (
                "TestCenter 测试专用会话（支持离线配置与已开放台架真机执行，仅用 stc 工具与问答）"
            ),
            "order": 5,
            "plugins": [
                {
                    "id": "persona",
                    "name": "@deepseek-ai/dsh-persona",
                    "config": {
                        "prefix": (
                            "You are a Spirent TestCenter offline network testing agent (and live "
                            "hardware execution assistant when a commissioned live lab is chosen) "
                            "powered by the {{model}} model. Use only the testcenter skill, stc "
                            "MCP tools, and ask_user_question."
                        ),
                    },
                },
                {"id": "time-context", "name": "@deepseek-ai/dsh-time-context"},
                {"id": "tool-skill", "name": "@deepseek-ai/dsh-tool-skill"},
                {"id": "tool-ask-user", "name": "@deepseek-ai/dsh-tool-ask-user"},
                *tool_scope,
                {
                    "id": "compaction",
                    "name": "cordis:group",
                    "group": True,
                    "isolate": {"compaction": True, "toolResultPruner": True},
                    "config": [
                        {"id": "compaction-basic", "name": "@deepseek-ai/dsh-compaction-basic"},
                        {"id": "command-compact", "name": "@deepseek-ai/dsh-command-compact"},
                        {
                            "id": "tool-result-pruner",
                            "name": "@deepseek-ai/dsh-compaction-tool-result-pruner",
                            "config": {
                                "thresholdChars": 8192,
                                "headChars": 4096,
                                "tailChars": 1024,
                            },
                        },
                    ],
                },
            ],
        },
    }
    return [connector, skill, preset]


def build_patch_section(original: str = "") -> str:
    """Return the BEGIN/END block this project owns, matching the file's line endings."""
    eol = "\r\n" if "\r\n" in original else "\n"
    entries = json.dumps({"insert": build_entries()}, ensure_ascii=False)
    return eol.join((BEGIN, "- " + entries, END))


def merge_patch(original: str, *, remove: bool = False) -> str:
    """Return patch content with this project's section inserted or replaced."""
    eol = "\r\n" if "\r\n" in original else "\n"
    if BEGIN in original or END in original:
        if original.count(BEGIN) != 1 or original.count(END) != 1:
            raise ValueError("Incomplete or duplicate TestCenter section")
        start, end = original.index(BEGIN), original.index(END) + len(END)
        if end <= start:
            raise ValueError("Incomplete or duplicate TestCenter section")
        lines = original[start:end].splitlines()
        payloads = [line[2:] for line in lines if line.startswith("- {")]
        if payloads and len(payloads) == len(lines) - 2:
            try:
                ids = [item["id"] for raw in payloads for item in json.loads(raw)["insert"]]
            except (json.JSONDecodeError, KeyError, TypeError):
                ids = re.findall(r'["\']?id["\']?\s*:\s*["\']?([^\s"\',}]+)', original[start:end])
        else:
            ids = re.findall(r'["\']?id["\']?\s*:\s*["\']?([^\s"\',}]+)', original[start:end])
        if not ids or any(i not in ALLOWED_IDS and
                          not re.fullmatch(r"stc-skill-[0-9a-f]{16}", i) and
                          not i.startswith("stc-adapter-") for i in ids):
            raise ValueError("Unrecognized entry inside TestCenter section")
        if remove:
            # An older copy must not unregister a newer one installed elsewhere.
            cwd = re.search(r'"cwd"\s*:\s*("(?:[^"\\]|\\.)*")', original[start:end])
            if cwd and Path(json.loads(cwd[1])).resolve() != ROOT:
                raise ValueError("当前 TestCenter 注册指向另一个目录，请在对应目录卸载。")
            rest = original[:start] + original[end:].removeprefix(eol)
            return rest if rest.lstrip("\ufeff").strip() else "[]" + eol
        return original[:start] + build_patch_section(original) + original[end:]
    if remove:
        return original
    section = build_patch_section(original)
    if original.lstrip("\ufeff").strip() in {"", "[]"}:
        return section + eol
    return original + ("" if original.endswith("\n") else eol) + section + eol


def register(profile: Path, *, remove: bool = False) -> None:
    """Write the section into one profile, keeping its other patch content intact."""
    python = _python_executable()
    if (not remove and not python.is_file()) or not (profile / "cordis.yml").is_file():
        raise ValueError("Expected a DSH profile and a Python 3.10+ interpreter")
    path = profile / "cordis.patch.yml"
    old = path.read_bytes() if path.exists() else b""
    original = old.decode("utf-8")
    updated = merge_patch(original, remove=remove)
    if updated == original:
        return
    with tempfile.NamedTemporaryFile(dir=profile, delete=False) as file:
        staged = Path(file.name)
        file.write(updated.encode("utf-8"))
    try:
        if (path.read_bytes() if path.exists() else b"") != old:
            raise RuntimeError("DSH changed the patch during registration, retry.")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def default_profile() -> Path:
    if os.environ.get("DSH_PROFILE_DIR"):
        return Path(os.environ["DSH_PROFILE_DIR"])
    return Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh") / "profiles" / "desktop"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=default_profile())
    parser.add_argument("--unregister", action="store_true")
    args = parser.parse_args()
    register(args.profile, remove=args.unregister)
