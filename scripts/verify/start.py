"""Start a disposable DSH web host for the offline TestCenter verification run.

Everything the run produces stays under ``output/verify/`` (gitignored):

* ``dsh-home/``   isolated ``DSH_HOME`` (sessions, workspace registry)
* ``GPT_TEST/``   workspace seen by the Web UI
* ``web.yml``     patch assembled from the local TESTCENTER block plus the
                  fixed provider/model/UI settings below
* ``host.log`` / ``host.pid`` / ``start.txt``

Prerequisites: the DSH desktop host and the ``@deepseek-ai/dsh-desktop-host``
CLI shipped with it, the local ``~/.dsh/profiles/desktop/cordis.patch.yml``
block, and ``OPENCODE_GO_API_KEY`` in ``~/.dsh/.credentials.yaml``.

Usage::

    py -3.10 scripts/verify/start.py [--foreground]
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RUN_DIR = ROOT / "output" / "verify"
DSH_HOME = RUN_DIR / "dsh-home"
WORKSPACE = RUN_DIR / "GPT_TEST"
WORKSPACE_ID = "11111111-1111-4111-8111-111111111111"

PATCH_HEAD = """\
- id: llm-pi-ai
  config:
    providers:
      opencode-go:
        displayName: OpenCode Go
        apiKeyEnv: OPENCODE_GO_API_KEY
        api: openai-completions
        baseURL: https://opencode.ai/inference/go/openai/v1
        headers:
          x-opencode-session: dsh-desktop
        compat:
          supportsDeveloperRole: false
          supportsReasoningEffort: true
          thinkingFormat: deepseek
        models:
        - id: deepseek-v4.1-flash
          name: DeepSeek V4.1 Flash
          contextWindow: 1000000
          maxTokens: 384000
          input:
          - text
          - image
"""

PATCH_TAIL = """\
- config:
    model: deepseek-v4.1-flash
    provider: opencode-go
    reasoningEffort: max
  id: agent-default-model
- id: ui-settings-account
  config:
    version: 1
    step: done
    purpose: both
    process: detailed
    completion: completed
    usage: detailed
    developerTools: true
- id: agent-preset-registry
  config:
    default: standard
    selectedDefault: standard
"""


def write_workspace() -> None:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    (DSH_HOME / "storages").mkdir(parents=True, exist_ok=True)
    path = DSH_HOME / "storages" / "workspace.json"
    if path.exists():
        return
    now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    data = {
        "unit": {"name": "workspace", "version": 2},
        "global": {
            "initialized": True,
            "defaultWorkspaceId": WORKSPACE_ID,
            "workspaceIds": [WORKSPACE_ID],
            "archivedSessionIds": [],
            "pinnedSessionIds": [],
        },
        "tables": {
            "workspaces": {
                WORKSPACE_ID: {
                    "path": str(WORKSPACE),
                    "title": "GPT_TEST",
                    "sessionIds": [],
                    "createdAt": now,
                    "updatedAt": now,
                }
            }
        },
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def current_revision() -> str:
    """Mirror scripts/register_dsh.py so a stale profile cannot silently pass."""
    root = Path(__file__).resolve().parents[2]
    digest = hashlib.sha256()
    watched = [
        ("src/spirent_mcp", root / "src" / "spirent_mcp", {".py", ".tcl"}),
        ("capabilities", root / "capabilities", {".json"}),
        ("config", root / "config", {".json"}),
    ]
    for label, folder, suffixes in watched:
        if not folder.is_dir():
            continue
        for path in sorted(p for p in folder.rglob("*") if p.suffix in suffixes):
            rel = f"{label}/{path.relative_to(folder).as_posix()}"
            digest.update(rel.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


def testcenter_section(profile: Path | None = None, section_file: Path | None = None) -> str:
    """Extract the owned block from the desktop profile or a pre-extracted section file."""
    begin = "# BEGIN TESTCENTER OFFLINE DESKTOP\n"
    end = "\n# END TESTCENTER OFFLINE DESKTOP"
    if section_file is not None:
        text = section_file.read_text(encoding="utf-8")
        if begin not in text or end not in text:
            raise SystemExit(f"No TESTCENTER block in {section_file}")
        section = text.split(begin, 1)[1].split(end, 1)[0]
        source = section_file
    else:
        profile = profile or (Path.home() / ".dsh" / "profiles" / "desktop"
                              / "cordis.patch.yml")
        text = profile.read_text(encoding="utf-8")
        if begin not in text or end not in text:
            raise SystemExit(f"No TESTCENTER OFFLINE DESKTOP block in {profile}")
        section = text.split(begin, 1)[1].split(end, 1)[0]
        source = profile
    match = re.search(r'"STC_SERVICE_REVISION":\s*"([0-9a-f]{16})"', section)
    if not match:
        raise SystemExit(
            f"Section in {source} has no STC_SERVICE_REVISION; run scripts/register_dsh.py"
        )
    expected = current_revision()
    if match[1] != expected:
        raise SystemExit(
            f"Stale TestCenter section: {source} has {match[1]}, repository is {expected}. "
            "Run scripts/register_dsh.py before starting the verification host."
        )
    return section


def api_key() -> str:
    path = Path.home() / ".dsh" / ".credentials.yaml"
    credentials = yaml.safe_load(path.read_text(encoding="utf-8"))
    ref = (credentials.get("refs") or {}).get("OPENCODE_GO_API_KEY")
    secret = None
    if isinstance(ref, str):
        record = (credentials.get("records") or {}).get(ref)
        if isinstance(record, dict):
            secret = (record.get("payload") or {}).get("secret")
        if not secret:
            secret = ref
    if not isinstance(secret, str) or not secret:
        raise RuntimeError(f"Missing OPENCODE_GO_API_KEY in {path}")
    return secret


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--foreground", action="store_true")
    parser.add_argument("--profile", type=Path, default=None,
                        help="desktop cordis.patch.yml holding the TESTCENTER block")
    parser.add_argument("--section-file", type=Path, default=None,
                        help="pre-extracted TESTCENTER block (advanced/offline)")
    args = parser.parse_args()
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    write_workspace()
    patch = RUN_DIR / "web.yml"
    patch.write_text(PATCH_HEAD + testcenter_section(args.profile, args.section_file)
                     + "\n" + PATCH_TAIL, encoding="utf-8")

    app = Path(r"D:\DSH\DeepSeek Harness.exe")
    # cli.js lives inside app.asar; Python cannot stat it, but Electron resolves
    # paths inside the archive, so only the desktop executable is checked here.
    cli = app.parent / (
        "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
    )
    if not app.exists():
        raise SystemExit(f"DSH desktop host not found under {app.parent}")

    env = dict(
        os.environ,
        ELECTRON_RUN_AS_NODE="1",
        DSH_HOME=str(DSH_HOME),
        OPENCODE_GO_API_KEY=api_key(),
    )
    log_path = RUN_DIR / "host.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [
                str(app),
                "--expose-internals",
                str(cli),
                "--profile",
                "web",
                "--patch",
                str(patch),
                "--no-open",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
            ],
            env=env,
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        (RUN_DIR / "host.pid").write_text(str(process.pid), encoding="utf-8")
        started = datetime.datetime.now().astimezone().isoformat()
        (RUN_DIR / "start.txt").write_text(started, encoding="utf-8")

        url = None
        text = ""
        for _ in range(60):
            time.sleep(0.25)
            text = log_path.read_text(encoding="utf-8", errors="replace")
            match = re.search(r"http://127\.0\.0\.1:\d+[^\s]*", text)
            if match:
                url = match.group(0)
                break

        print("PID:", process.pid, "URL_READY:", bool(url), flush=True)
        if url:
            print("URL:", url, flush=True)
        else:
            print(text[-1500:])
            process.terminate()
            raise SystemExit(1)

        if args.foreground:
            try:
                process.wait()
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)


if __name__ == "__main__":
    main()
