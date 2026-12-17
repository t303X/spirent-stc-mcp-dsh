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

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import register_dsh  # noqa: E402

VERIFY = ROOT / "output" / "verify"
WORKSPACE_ID = "11111111-1111-4111-8111-111111111111"

PATCH_TAIL = """\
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


def desktop_executable(override: Path | None) -> Path:
    name = "DeepSeek Harness.exe"
    if override:
        if override.is_file():
            return override.resolve()
        raise SystemExit("Invalid --dsh-exe. Supply the path to DeepSeek Harness.exe")
    for folder in os.get_exec_path():
        candidate = Path(folder) / name
        if candidate.is_absolute() and candidate.is_file():
            return candidate
    if sys.platform == "win32":
        import winreg

        uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, uninstall) as root:
                    for index in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, index)) as app:
                                if winreg.QueryValueEx(app, "DisplayName")[0] != "DeepSeek Harness":
                                    continue
                                location = winreg.QueryValueEx(app, "InstallLocation")[0]
                                candidate = Path(location) / name
                                if candidate.is_absolute() and candidate.is_file():
                                    return candidate
                        except OSError:
                            continue
            except OSError:
                continue
    raise SystemExit("DeepSeek Harness not found. Supply --dsh-exe or STC_VERIFY_DSH_EXE")


def model_patch(selection: dict, key_env: str) -> str:
    """Use DSH's built-in provider catalog. The isolated patch holds only a key reference."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env):
        raise SystemExit("--key-env must name an environment variable")
    if not os.getenv(key_env):
        raise SystemExit(f"Set {key_env} in the launching environment before verification")
    entries = [
        {"id": "llm-pi-ai", "config": {
            "providers": {selection["provider"]: {"apiKeyEnv": key_env}},
        }},
        {"id": "agent-default-model", "config": selection},
    ]
    return "".join("- " + json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--foreground", action="store_true")
    parser.add_argument("--dsh-exe", type=Path, default=os.getenv("STC_VERIFY_DSH_EXE"))
    parser.add_argument("--provider", default=os.getenv("STC_VERIFY_PROVIDER"))
    parser.add_argument("--model", default=os.getenv("STC_VERIFY_MODEL"))
    parser.add_argument("--model-name", default=os.getenv("STC_VERIFY_MODEL_NAME"),
                        help="display name if the model picker does not show the model ID")
    parser.add_argument("--effort", default=os.getenv("STC_VERIFY_EFFORT"))
    parser.add_argument("--key-env", default=os.getenv("STC_VERIFY_KEY_ENV"),
                        help="name of provider key variable, never the key itself")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--profile", "--section-file", type=Path)
    source.add_argument("--repo", action="store_true", help="build from this checkout")
    args = parser.parse_args()
    if not args.provider or not args.model or not args.effort:
        parser.error("set --provider, --model and --effort or STC_VERIFY_PROVIDER/MODEL/EFFORT")
    selection = {"provider": args.provider, "model": args.model, "reasoningEffort": args.effort}
    key_env = args.key_env or re.sub("[^A-Z0-9]+", "_", args.provider.upper()) + "_API_KEY"
    head = model_patch(selection, key_env)
    app = desktop_executable(args.dsh_exe)
    profile = args.profile or register_dsh.default_profile() / "cordis.patch.yml"
    section = register_dsh.build_patch_section() if args.repo else testcenter_section(profile)
    batch = os.getenv("STC_VERIFY_BATCH") or datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", batch):
        raise SystemExit("Invalid STC_VERIFY_BATCH")
    run = VERIFY / "batches" / batch
    run.mkdir(parents=True)
    print(f"Batch: {run}", flush=True)
    write_workspace(run)
    patch = run / "web.yml"
    patch.write_text(head + section + "\n" + PATCH_TAIL, encoding="utf-8")
    (run / "model.json").write_text(
        json.dumps({**selection, "displayName": args.model_name}), encoding="utf-8"
    )

    # cli.js lives inside app.asar; Python cannot stat it, but Electron resolves
    # paths inside the archive, so only the desktop executable is checked here.
    cli = app.parent / (
        "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
    )
    env = dict(
        os.environ,
        ELECTRON_RUN_AS_NODE="1",
        DSH_HOME=str(run / "dsh-home"),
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
            print("DSH failed to start. Inspect the local host.log.")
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
