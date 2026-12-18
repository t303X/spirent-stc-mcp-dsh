"""Install a local DSH bundle for TestCenter, migrating the former desktop overlay."""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "dsh-testcenter"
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


def project_python() -> Path:
    bundled = ROOT / "runtime/python/python.exe"
    return bundled if bundled.is_file() else ROOT / ".venv/Scripts/python.exe"


def _python_executable() -> Path:
    python = project_python()
    if python.is_file():
        return python
    if sys.version_info >= (3, 10) and Path(sys.executable).is_file():
        return Path(sys.executable)
    return python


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


def build_bundle_patch() -> str:
    """Expose top-level row IDs to dshmarket's line-oriented activation check."""
    lines = [BEGIN, "- insert:"]
    for row in build_entries():
        lines.extend((
            f"    - id: {row['id']}",
            f"      name: {json.dumps(row['name'], ensure_ascii=False)}",
            f"      config: {json.dumps(row['config'], ensure_ascii=False)}",
        ))
    return "\n".join([*lines, END, ""])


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


def _replace(path: Path, old: bytes | None, data: bytes | None) -> None:
    if data == old:
        return
    if (path.read_bytes() if path.exists() else None) != old:
        raise RuntimeError(f"配置已变化，请关闭 DSH 后重试。{path.name}")
    if data is None:
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        staged = Path(file.name)
        file.write(data)
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _link(bundle: Path, link: Path) -> None:
    link.parent.mkdir(exist_ok=True)
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(bundle), str(link))
    else:
        link.symlink_to(bundle, target_is_directory=True)


def _unlink(link: Path) -> None:
    # Remove only the junction/symlink. Never recurse into a linked project.
    if link.is_symlink():
        link.unlink()
    elif os.name == "nt":
        link.rmdir()


def _profile(profile: Path):
    manifest = profile / "package.json"
    if not (profile / "cordis.yml").is_file() or not manifest.is_file():
        raise ValueError("Expected a DSH profile，请先启动一次 DSH 或指定 --profile。")
    raw = manifest.read_bytes()
    doc = json.loads(raw)
    settings = doc.get("dsh", {}).get("profile", {})
    bundles = settings.get("bundles")
    if not isinstance(bundles, list) or not isinstance(doc.get("dependencies", {}), dict):
        raise ValueError("Harness 配置未初始化或版本不兼容，缺少 dsh.profile.bundles。")
    return manifest, raw, doc, doc.setdefault("dependencies", {}), bundles


def _linked_here(link: Path, bundle: Path) -> bool:
    if not os.path.lexists(link):
        return False
    if link.resolve() != bundle.resolve():
        raise ValueError("当前 TestCenter 注册指向另一个目录，请先卸载旧插件。")
    return True


def plugin_status(profile: Path) -> bool:
    """Return the user's on/off choice; missing or stale files are separate errors."""
    _, _, _, deps, selected = _profile(profile)
    bundle = ROOT / "dsh"
    overlay = profile / "cordis.patch.yml"
    if overlay.exists() and BEGIN in overlay.read_text(encoding="utf-8"):
        raise ValueError("检测到旧版直接注册，请运行 TestCenter.cmd install 迁移。")
    patch = bundle / "cordis.patch.yml"
    if (deps.get(NAME) != f"link:{bundle.as_posix()}"
            or not _linked_here(profile / "node_modules" / NAME, bundle)
            or not patch.is_file()
            or patch.read_text(encoding="utf-8") != build_bundle_patch()):
        raise ValueError("插件未安装或版本已变化，请运行 TestCenter.cmd install。")
    return NAME in selected


def register(profile: Path, *, remove: bool = False) -> bool:
    """The plugin manager owns selection. Reinstallation preserves a disabled bundle."""
    manifest, old, doc, deps, selected = _profile(profile)
    overlay = profile / "cordis.patch.yml"
    original = overlay.read_bytes() if overlay.exists() else None
    migrated = merge_patch((original or b"").decode("utf-8"), remove=True).encode("utf-8")
    bundle = ROOT / "dsh"
    link = profile / "node_modules" / NAME
    linked = _linked_here(link, bundle)
    ref = f"link:{bundle.as_posix()}"
    if NAME in deps and deps[NAME] != ref:
        raise ValueError("已有同名插件指向另一个目录，请在原目录卸载。")
    was_installed = NAME in deps
    if remove:
        deps.pop(NAME, None)
        selected[:] = [item for item in selected if item != NAME]
    else:
        if not (bundle / "package.json").is_file() or not _python_executable().is_file():
            raise ValueError("缺少插件清单或 Python 解释器，请重新解压完整包。")
        deps[NAME] = ref
        if not was_installed and NAME not in selected:
            selected.append(NAME)
    updated = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if json.loads(old) == doc:
        updated = old
    changes = []
    if not remove:
        patch = bundle / "cordis.patch.yml"
        changes.append((patch, patch.read_bytes() if patch.exists() else None,
                        build_bundle_patch().encode("utf-8")))
    if original is not None:
        changes.append((overlay, original, migrated))
    changes.append((manifest, old, updated))
    applied = []
    created = False
    try:
        if not remove and not linked:
            _link(bundle, link)
            created = True
        for path, previous, new in changes:
            if previous != new:
                _replace(path, previous, new)
                applied.append((path, new, previous))
        if remove and linked:
            _unlink(link)
    except Exception:
        for undo in reversed(applied):
            _replace(*undo)
        if created:
            _unlink(link)
        raise
    return NAME in selected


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
