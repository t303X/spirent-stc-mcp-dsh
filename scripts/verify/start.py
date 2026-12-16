"""Start an isolated DSH host in a new output/verify/batches/<batch> directory."""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import register_dsh  # noqa: E402

VERIFY = ROOT / "output" / "verify"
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


def write_workspace(run: Path) -> None:
    workspace = run / "GPT_TEST"
    workspace.mkdir()
    path = run / "dsh-home" / "storages" / "workspace.json"
    path.parent.mkdir(parents=True)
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
                    "path": str(workspace),
                    "title": "GPT_TEST",
                    "sessionIds": [],
                    "createdAt": now,
                    "updatedAt": now,
                }
            }
        },
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def testcenter_section(source: Path) -> str:
    text = source.read_text(encoding="utf-8")
    _, begin, rest = text.partition(register_dsh.BEGIN)
    section, end, _ = rest.partition(register_dsh.END)
    if not begin or not end:
        raise SystemExit(f"No complete TESTCENTER block in {source}")
    match = re.search(r'"STC_SERVICE_REVISION":\s*"([^"]+)"', section)
    revision = match[1] if match else "unknown"
    expected = register_dsh.service_revision()
    if revision != expected:
        print(f"WARNING: {source} revision={revision}, repository={expected}. "
              "Using the supplied profile. Use --repo to test current sources.", file=sys.stderr)
    return section.strip()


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
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--profile", "--section-file", type=Path)
    source.add_argument("--repo", action="store_true", help="build from this checkout")
    args = parser.parse_args()
    profile = args.profile or Path.home() / ".dsh/profiles/desktop/cordis.patch.yml"
    section = register_dsh.build_patch_section() if args.repo else testcenter_section(profile)
    batch = os.getenv("STC_VERIFY_BATCH") or datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", batch):
        raise SystemExit("Invalid STC_VERIFY_BATCH")
    run = VERIFY / "batches" / batch
    run.mkdir(parents=True)
    print(f"Batch: {run}", flush=True)
    write_workspace(run)
    patch = run / "web.yml"
    patch.write_text(PATCH_HEAD + section + "\n" + PATCH_TAIL, encoding="utf-8")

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
        DSH_HOME=str(run / "dsh-home"),
        OPENCODE_GO_API_KEY=api_key(),
    )
    log_path = run / "host.log"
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
        (run / "host.pid").write_text(str(process.pid), encoding="utf-8")
        started = datetime.datetime.now().astimezone().isoformat()
        (run / "start.txt").write_text(started, encoding="utf-8")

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
            (VERIFY / "current.txt").write_text(batch, encoding="utf-8")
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
