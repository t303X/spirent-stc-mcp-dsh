"""Register the TestCenter service and ordinary-chat skill in the DSH desktop profile."""
import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BEGIN = "# BEGIN TESTCENTER OFFLINE DESKTOP"
END = "# END TESTCENTER OFFLINE DESKTOP"


def service_revision() -> str:
    source = ROOT / "src" / "spirent_mcp"
    digest = hashlib.sha256()
    for path in sorted(p for p in source.rglob("*") if p.suffix in {".py", ".tcl"}):
        digest.update(path.relative_to(source).as_posix().encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


def register(profile: Path) -> None:
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    if not python.is_file() or not (profile / "cordis.yml").is_file():
        raise ValueError("Expected a DSH profile and the project Python 3.10+ virtual environment")
    path = profile / "cordis.patch.yml"
    old = path.read_bytes() if path.exists() else b""
    original = old.decode("utf-8")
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
    preset = {
        "id": "preset-testcenter",
        "name": "@deepseek-ai/dsh-agent-preset",
        "config": {
            "id": "testcenter",
            "name": "TestCenter",
            "description": "TestCenter 离线测试专用会话（仅用 stc 工具与问答）",
            "order": 5,
            "plugins": [
                {
                    "id": "persona",
                    "name": "@deepseek-ai/dsh-persona",
                    "config": {
                        "prefix": (
                            "You are a Spirent TestCenter offline network testing agent powered by "
                            "the {{model}} model. Use only the testcenter skill, stc MCP tools, "
                            "and ask_user_question."
                        ),
                    },
                },
                {"id": "time-context", "name": "@deepseek-ai/dsh-time-context"},
                {"id": "tool-skill", "name": "@deepseek-ai/dsh-tool-skill"},
                {"id": "tool-ask-user", "name": "@deepseek-ai/dsh-tool-ask-user"},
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
    eol = "\r\n" if "\r\n" in original else "\n"
    entries = json.dumps({"insert": [connector, skill, preset]}, ensure_ascii=False)
    section = eol.join((BEGIN, "- " + entries, END))
    if BEGIN in original or END in original:
        if original.count(BEGIN) != 1 or original.count(END) != 1:
            raise ValueError("Incomplete or duplicate TestCenter section")
        start, end = original.index(BEGIN), original.index(END) + len(END)
        lines = original[start:end].splitlines()
        payloads = [line[2:] for line in lines if line.startswith("- {")]
        if payloads and len(payloads) == len(lines) - 2:
            try:
                ids = [item["id"] for raw in payloads for item in json.loads(raw)["insert"]]
            except (json.JSONDecodeError, KeyError, TypeError):
                ids = re.findall(r'"id"\s*:\s*"([^"]+)"', original[start:end])
        else:
            ids = re.findall(r'"id"\s*:\s*"([^"]+)"', original[start:end])
        allowed_ids = {"stc-mcp", "stc-skill", "stc-orchestrator-mcp", "preset-testcenter"}
        if not ids or any(i not in allowed_ids and
                          not re.fullmatch(r"stc-skill-[0-9a-f]{16}", i) and
                          not i.startswith("stc-adapter-") for i in ids):
            raise ValueError("Unrecognized entry inside TestCenter section")
        updated = original[:start] + section + original[end:]
    elif original.lstrip("\ufeff").strip() in {"", "[]"}:
        updated = section + eol
    else:
        updated = original.rstrip("\r\n") + eol + section + eol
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=Path.home() / ".dsh/profiles/desktop")
    register(parser.parse_args().profile)
