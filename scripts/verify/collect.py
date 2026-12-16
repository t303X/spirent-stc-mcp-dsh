"""Collect stage-5 sessions from one isolated DSH host into its evidence.json."""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import zstandard

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import session_evidence as base  # noqa: E402

VERIFY = ROOT / "output" / "verify"
PROMPTS = ROOT / "tests" / "data" / "stage5-prompts.json"
REVISION = re.compile(r'"STC_SERVICE_REVISION"\s*:\s*"([^"]+)"')


def service_revision(run: Path) -> str | None:
    """Configured service revision of this run, taken from its generated patch."""
    patch = run / "web.yml"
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
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    batch = os.getenv("STC_VERIFY_BATCH") or (VERIFY / "current.txt").read_text().strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", batch):
        raise SystemExit("Invalid STC_VERIFY_BATCH")
    run = VERIFY / "batches" / batch
    workspace = run / "GPT_TEST"
    sessions = run / "dsh-home" / "sessions"
    if args.since is None:
        args.since = datetime.fromisoformat((run / "start.txt").read_text().strip())

    cases = case_prompts()
    session_evidence = {number: [] for number in cases}
    unread = []
    if sessions.exists():
        for path in sorted(sessions.glob("*/session-*/session.v4.jsonl.zstd")):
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
            if created < args.since or cwd != workspace.resolve():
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
    revision = service_revision(run)
    data = {
        "workspace": workspace.as_posix(),
        "since": args.since.isoformat(),
        "service_revision": revision,
        "service_revision_source": (
            f"{run.relative_to(ROOT).as_posix()}/web.yml (configured, not reported)"
            if revision
            else None
        ),
        "temporarily_unread": unread,
        "cases": session_evidence,
    }
    out = args.output or run / "evidence.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=out.parent, delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    try:
        # Windows can hold the destination open while a reviewer reads the last snapshot.
        for attempt in range(6):
            try:
                tmp.replace(out)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.1)
    finally:
        tmp.unlink(missing_ok=True)
    matched = sum(bool(value) for value in session_evidence.values())
    print(
        f"{matched}/30 exact cases matched ({len(unread)} temporarily unread) "
        f"revision={revision or 'unknown'}"
    )


if __name__ == "__main__":
    main()
