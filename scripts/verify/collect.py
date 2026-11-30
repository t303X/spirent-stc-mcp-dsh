"""Collect stage-5 verification sessions from the isolated DSH home.

Reads the session JSONL written by ``scripts/verify/start.py`` and writes
``output/verify/evidence.json``. Prompts come from
``tests/data/stage5-prompts.json``; the source Markdown remains in the
gitignored ``output/handoff-docs/``.
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import zstandard

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import session_evidence as base  # noqa: E402

RUN_DIR = ROOT / "output" / "verify"
PROMPTS = ROOT / "tests" / "data" / "stage5-prompts.json"
WORKSPACE = RUN_DIR / "GPT_TEST"
SESSIONS_ROOT = RUN_DIR / "dsh-home" / "sessions"
REVISION = re.compile(r'"STC_SERVICE_REVISION"\s*:\s*"([^"]+)"')


def service_revision() -> str | None:
    """Configured service revision of this run, taken from its generated patch."""
    patch = RUN_DIR / "web.yml"
    if not patch.exists():
        return None
    match = REVISION.search(patch.read_text(encoding="utf-8", errors="replace"))
    return match.group(1) if match else None


def case_prompts() -> dict[str, list[str]]:
    data = json.loads(PROMPTS.read_text(encoding="utf-8"))
    expected = [f"{number:02d}" for number in range(1, 31)]
    if sorted(data) != expected:
        raise SystemExit(f"{PROMPTS} must contain exactly cases 01..30")
    for number, prompts in data.items():
        if not isinstance(prompts, list) or not prompts:
            raise SystemExit(f"case {number} has no prompts")
        if not all(isinstance(prompt, str) and prompt for prompt in prompts):
            raise SystemExit(f"case {number} has a non-string prompt")
    return data


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--since", type=datetime.fromisoformat)
    parser.add_argument("--output", type=Path, default=RUN_DIR / "evidence.json")
    args = parser.parse_args()
    if args.since is None:
        args.since = datetime.fromisoformat((RUN_DIR / "start.txt").read_text().strip())

    cases = case_prompts()
    session_evidence = {number: [] for number in cases}
    unread = []
    if SESSIONS_ROOT.exists():
        for path in sorted(SESSIONS_ROOT.glob("*/session-*/session.v4.jsonl.zstd")):
            if path.stat().st_mtime < args.since.timestamp():
                continue
            try:
                rows = base.rows_from(path)
                if not rows or rows[0].get("type") != "session":
                    continue
                metadata = rows[0]
                created = datetime.fromtimestamp(
                    metadata["createdAt"] / 1000, tz=args.since.tzinfo
                )
            except (OSError, zstandard.ZstdError, ValueError) as error:
                unread.append({
                    "session_folder": path.parent.name,
                    "error_type": type(error).__name__,
                })
                continue
            cwd = Path(metadata.get("cwd", "")).resolve()
            if created < args.since or cwd != WORKSPACE.resolve():
                continue
            user_messages = {
                text for row in rows if (text := base.user_text(row)) is not None
            }
            for number, prompts in cases.items():
                if prompts[0] in user_messages:
                    session_evidence[number].append({
                        "session_id": metadata["id"],
                        "created_at": created.isoformat(),
                        "preset": base.preset_evidence(rows),
                        "turns": base.collect(rows, prompts),
                    })
    revision = service_revision()
    data = {
        "workspace": WORKSPACE.as_posix(),
        "since": args.since.isoformat(),
        "service_revision": revision,
        "service_revision_source": (
            "output/verify/web.yml (本机配置值，非服务自报)"
            if revision
            else None
        ),
        "temporarily_unread": unread,
        "cases": session_evidence,
    }
    out = args.output
    out.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=out.parent, delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    try:
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
    matched = sum(bool(value) for value in session_evidence.values())
    print(
        f"{matched}/30 exact cases matched ({len(unread)} temporarily unread) "
        f"revision={revision or 'unknown'}"
    )


if __name__ == "__main__":
    main()
