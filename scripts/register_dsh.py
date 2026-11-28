"""Register the single TestCenter service in the DSH desktop profile (no UI extension)."""
import argparse
import json
import os
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BEGIN = "# BEGIN TESTCENTER OFFLINE DESKTOP"
END = "# END TESTCENTER OFFLINE DESKTOP"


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
        "args": ["-I", "-X", "utf8", "-m", "spirent_mcp"], "cwd": str(ROOT)}}
    eol = "\r\n" if "\r\n" in original else "\n"
    section = eol.join((BEGIN, "- " + json.dumps({"insert": [connector]}, ensure_ascii=False), END))
    if BEGIN in original or END in original:
        if original.count(BEGIN) != 1 or original.count(END) != 1:
            raise ValueError("Incomplete or duplicate TestCenter section")
        start, end = original.index(BEGIN), original.index(END) + len(END)
        ids = re.findall(r'"id"\s*:\s*"([^"]+)"', original[start:end])
        if not ids or any(i not in {"stc-mcp", "stc-orchestrator-mcp"} and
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
