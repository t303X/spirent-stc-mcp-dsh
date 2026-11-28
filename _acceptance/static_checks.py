"""Static checks for the release copy: syntax, JSON, YAML, JS, tool surfaces."""
from __future__ import annotations

import ast
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".git", ".venv", "venv", "__pycache__", "node_modules", "_acceptance"}


def _walk(suffix: str):
    for path in ROOT.rglob(f"*{suffix}"):
        if any(part in SKIP for part in path.parts):
            continue
        yield path


def main() -> int:
    failures: list[str] = []
    py_files = list(_walk(".py"))
    for path in py_files:
        try:
            ast.parse(path.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError) as exc:
            failures.append(f"PY {path.relative_to(ROOT)}: {exc}")
    print(f"PY_OK {len(py_files)}")

    json_files = list(_walk(".json"))
    for path in json_files:
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            failures.append(f"JSON {path.relative_to(ROOT)}: {exc}")
    print(f"JSON_OK {len(json_files)}")

    yaml_files = list(_walk(".yml")) + list(_walk(".yaml"))
    try:
        import yaml  # type: ignore
    except ImportError:
        print(f"YAML_SKIP {len(yaml_files)} (PyYAML unavailable)")
    else:
        for path in yaml_files:
            try:
                yaml.safe_load(path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001 - report, don't hide
                failures.append(f"YAML {path.relative_to(ROOT)}: {exc}")
        print(f"YAML_OK {len(yaml_files)}")

    js_files = [p for p in _walk(".js")]
    node = "node"
    for path in js_files:
        try:
            proc = subprocess.run([node, "--check", str(path)], capture_output=True,
                                  text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"JS_SKIP {len(js_files)} ({exc})")
            break
        if proc.returncode != 0:
            failures.append(f"JS {path.relative_to(ROOT)}: {proc.stderr.strip()}")
    else:
        print(f"JS_OK {len(js_files)}")

    os.environ["PYTHONPATH"] = os.pathsep.join([
        str(ROOT / "src"), str(ROOT / "orchestrator" / "src"),
        str(ROOT / "toolkit" / "src")])
    for extra in ("src", "orchestrator/src", "toolkit/src"):
        entry = str(ROOT / extra)
        if entry not in sys.path:
            sys.path.insert(0, entry)

    from spirent_mcp import server as thin_server  # noqa: PLC0415
    thin_tools = asyncio.run(thin_server.mcp.list_tools())
    print("THIN_TOOLS", len(thin_tools), sorted(t.name for t in thin_tools))
    if len(thin_tools) != 8:
        failures.append(f"thin tool count {len(thin_tools)} != 8")

    from stc_orchestrator import mcp_server as orch_server  # noqa: PLC0415
    orch_tools = asyncio.run(orch_server.mcp.list_tools())
    print("ORCH_TOOLS", len(orch_tools), sorted(t.name for t in orch_tools))
    if len(orch_tools) != 6:
        failures.append(f"orchestrator tool count {len(orch_tools)} != 6")

    import stc_toolkit.server as toolkit_server  # noqa: F401,PLC0415 - registers tools
    from stc_toolkit import runtime as toolkit_runtime  # noqa: PLC0415
    toolkit_tools = asyncio.run(toolkit_runtime.mcp.list_tools())
    print("TOOLKIT_TOOLS", len(toolkit_tools))
    if len(toolkit_tools) != 16:
        failures.append(f"toolkit tool count {len(toolkit_tools)} != 16")

    if failures:
        print("STATIC_FAILURES")
        for item in failures:
            print(" -", item)
        return 1
    print("STATIC_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
