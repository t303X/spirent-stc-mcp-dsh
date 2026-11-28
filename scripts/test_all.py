"""Run every test suite in this repository and summarise the result.

Usage:
    python scripts/test_all.py

Runs the thin MCP server suite (`tests/`), the orchestrator suite
(`orchestrator/tests/`) and the toolkit suite (`toolkit/tests/`).  Each suite
has its own pyproject/testpaths, so a single root `pytest` run cannot cover
them; this script is the one-command replacement.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITES = (
    ("thin", ROOT),
    ("orchestrator", ROOT / "orchestrator"),
    ("toolkit", ROOT / "toolkit"),
)
_COUNT_RE = re.compile(r"(\d+) (passed|failed|errors?|skipped)")


def _summarise(output: str) -> str:
    """Extract a compact 'N passed[, M failed]' summary from pytest output."""
    matches = _COUNT_RE.findall(output)
    if not matches:
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        return lines[-1] if lines else "(no output)"
    counts: dict[str, int] = {}
    for number, kind in matches:
        kind = "error" if kind == "errors" else kind
        counts[kind] = counts.get(kind, 0) + int(number)
    parts = [f"{counts[kind]} {kind}" for kind in ("passed", "failed", "error", "skipped")
             if kind in counts]
    return ", ".join(parts)


def _run(name: str, cwd: Path) -> tuple[str, int, str, str]:
    """Run one pytest suite and return (name, returncode, summary)."""
    process = subprocess.run(
        [sys.executable, "-m", "pytest"],
        cwd=str(cwd),
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    failure = process.stdout + process.stderr if process.returncode else ""
    return name, process.returncode, _summarise(process.stdout), failure


def main() -> int:
    """Run all suites; print a summary table and return a combined exit code."""
    failures = 0
    print(f"{'suite':<14} {'result':<10} summary")
    print("-" * 70)
    for name, cwd in SUITES:
        name, code, summary, failure = _run(name, cwd)
        result = "PASS" if code == 0 else "FAIL"
        failures += code != 0
        print(f"{name:<14} {result:<10} {summary}")
        if failure:
            print(failure.rstrip())
    print("-" * 70)
    print(f"suites failed: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
