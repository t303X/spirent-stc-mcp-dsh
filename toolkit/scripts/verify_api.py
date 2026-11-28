"""Verify the generic API layer on a live chassis and write the evidence file.

Usage (chassis window required):

    python toolkit/scripts/verify_api.py --chassis 192.0.2.10 --tx 1/1/1 --rx 1/1/2

Every capability group has a required step set.  A group is ``passed`` only
when all its steps ran and passed, plus its semantic checks held: non-empty
generator/dataset/handle values, a positive frame count, and an observed
``Generator.State == STOPPED`` after stop.  The script binds the evidence to the
current catalog hash; a changed catalog invalidates it.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLKIT = Path(__file__).resolve().parents[1]
REPO = TOOLKIT.parent
for path in (REPO / "src", TOOLKIT / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from stc_toolkit import gate  # noqa: E402
from stc_toolkit.backend import ApiBackend  # noqa: E402
from stc_toolkit.catalog import load_catalog  # noqa: E402

from spirent_mcp.config import CONFIG  # noqa: E402

REQUIRED_STEPS: dict[str, tuple[str, ...]] = {
    "connect": ("connect",),
    "objects": ("create_project", "create_tx_port", "create_rx_port",
                "attach_ports", "create_stream_block", "config_stream_block",
                "apply"),
    "commands": ("get_generator", "generator_start", "generator_stop"),
    "results": ("subscribe", "result_handles", "read_frame_count"),
    "traffic": ("observe_running", "observe_stopped"),
    "cleanup": ("detach_ports", "delete_project", "disconnect"),
}


def _wait_state(backend: ApiBackend, generator: str, target: str,
                timeout: float) -> str:
    """Poll Generator.State until *target* or timeout; return last observed."""
    deadline = time.monotonic() + timeout
    state = ""
    while time.monotonic() < deadline:
        state = backend.get_attr(generator, "State").strip()
        if state == target:
            return state
        time.sleep(0.5)
    return state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="verify the generic API layer")
    parser.add_argument("--chassis", required=True)
    parser.add_argument("--tx", default="1/1/1")
    parser.add_argument("--rx", default="1/1/2")
    args = parser.parse_args(argv)

    catalog = load_catalog()
    catalog_path = getattr(catalog, "path", gate.CATALOG_FILE)
    backend = ApiBackend(CONFIG.tclsh, CONFIG.tcl_lib_dir,
                         enforce_gate=False, catalog_path=catalog_path)
    steps: dict[str, dict[str, Any]] = {}
    notes: dict[str, list[str]] = {name: [] for name in REQUIRED_STEPS}
    version = ""

    def attrs(name: str, values: dict[str, Any],
              kind: str = "config_type") -> dict[str, Any]:
        return catalog.resolve_attrs(catalog.entry(name, kind), values)

    def step(name: str, fn: Callable[[], Any]) -> Any:
        try:
            value = fn()
        except Exception as exc:  # noqa: BLE001 - record every failure
            steps[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            print(f"FAIL {name}: {exc}")
            return None
        steps[name] = {"ok": True, "value": value}
        print(f"OK   {name}")
        return value

    def note(group: str, message: str) -> None:
        notes[group].append(message)
        print(f"FAIL {group}: {message}")

    project = tx = rx = sb = dataset = generator = None
    start_attempted = False
    stopped = None
    try:
        connected = step("connect", lambda: backend.connect(args.chassis))
        version = str((connected or {}).get("version") or "")
        if not version:
            note("connect", "connect 没有返回版本号")
        project = step("create_project", lambda: backend.create(
            "Project", "", attrs("Project", {"Name": "stc-toolkit-verify"})))
        if project:
            tx = step("create_tx_port", lambda: backend.create(
                "Port", project,
                attrs("Port", {"Location": f"//{args.chassis}/{args.tx}"})))
            rx = step("create_rx_port", lambda: backend.create(
                "Port", project,
                attrs("Port", {"Location": f"//{args.chassis}/{args.rx}"})))
        for name, handle in (("create_project", project), ("create_tx_port", tx),
                             ("create_rx_port", rx)):
            if not handle:
                note("objects", f"{name} 没有返回 handle")
        if tx and rx:
            step("attach_ports", lambda: backend.perform(
                "AttachPorts",
                attrs("AttachPorts", {"PortList": [tx, rx],
                                      "AutoConnect": True}, "command")))
        if tx:
            sb = step("create_stream_block", lambda: backend.create(
                "StreamBlock", tx,
                attrs("StreamBlock", {"FrameLengthMode": "FIXED",
                                      "FixedFrameLength": 128})))
        if not sb:
            note("objects", "create_stream_block 没有返回 handle")
        else:
            step("config_stream_block", lambda: backend.config(
                sb, attrs("StreamBlock", {"Load": 1,
                                          "LoadUnit": "PERCENT_LINE_RATE"})))
        step("apply", backend.apply)
        if project:
            dataset = step("subscribe", lambda: backend.subscribe(
                project, "StreamBlock", "TxStreamResults",
                ["FrameCount"], 1.0))
        if not dataset:
            note("results", "subscribe 没有返回 dataset")
        handles: list[str] = []
        if dataset:
            handles = step("result_handles",
                           lambda: backend.result_handles(dataset)) or []
        if dataset and not handles:
            note("results", "dataset 没有 result handle")
        if tx:
            generator = step("get_generator", lambda: backend.get_attr(
                tx, "children-Generator"))
        if not generator:
            note("commands", "get_generator 没有返回 generator handle")
        else:
            start_attempted = True
            step("generator_start", lambda: backend.perform(
                "GeneratorStart", {"GeneratorList": [generator]}))
            running = step("observe_running", lambda: _wait_state(
                backend, generator, "RUNNING", 10.0))
            if running != "RUNNING":
                note("traffic", f"启流后未观察到 RUNNING（最后状态 {running!r}）")
            if dataset and handles:
                time.sleep(2.0)
                counts = step("read_frame_count", lambda: [
                    backend.get_attr(handle, "FrameCount") for handle in handles])
                try:
                    positive = any(int(str(count)) > 0 for count in (counts or []))
                except (TypeError, ValueError):
                    positive = False
                if not positive:
                    note("results", "没有观察到正数 FrameCount")
    finally:
        if start_attempted:
            step("generator_stop", lambda: backend.perform(
                "GeneratorStop", {"GeneratorList": [generator]}))
            stopped = step("observe_stopped", lambda: _wait_state(
                backend, generator, "STOPPED", 15.0))
            if stopped != "STOPPED":
                note("traffic", f"停流后未观察到 STOPPED（最后状态 {stopped!r}）")
        if start_attempted and stopped != "STOPPED":
            note("cleanup", f"保留 {args.chassis} {args.tx}/{args.rx} 与对象 {project}。"
                 f"请在现场 TestCenter 检查发生器 {generator}，停流并确认 STOPPED 后再释放。")
        else:
            if tx and rx:
                step("detach_ports", lambda: backend.perform(
                    "DetachPorts", attrs("DetachPorts", {"PortList": [tx, rx]}, "command")))
            if project:
                step("delete_project", lambda: backend.delete(project))
            step("disconnect", backend.disconnect)

    ops: dict[str, dict[str, Any]] = {}
    for group, required in REQUIRED_STEPS.items():
        missing = [name for name in required
                   if not (steps.get(name) or {}).get("ok")]
        problems = list(notes[group])
        if missing:
            problems.append(f"未通过/未执行的必需步骤: {', '.join(missing)}")
        ops[group] = {
            "status": "passed" if not problems else "failed",
            "evidence": {name: steps.get(name, {"ok": False, "error": "not_run"})
                         for name in required},
            "errors": problems,
        }

    passed = all(info["status"] == "passed" for info in ops.values())
    payload = {
        "schema_version": gate.SCHEMA_VERSION,
        "status": "passed" if passed else "failed",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "chassis": args.chassis,
        "product_version": version,
        "catalog": {
            "path": str(catalog_path),
            "sha256": gate.catalog_sha256(catalog_path),
            "schema_version": catalog.data.get("schema_version", ""),
            "counts": catalog.data.get("counts", {}),
        },
        "ops": ops,
    }
    target = gate.verification_path()
    payload["ops"].update({key: value for key, value in
                           gate.load_metadata(target).get("ops", {}).items()
                           if key.startswith("hlt_")})
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    for group, info in ops.items():
        print(f"{info['status'].upper():4s} {group}")
    print(f"wrote {target} status={'passed' if passed else 'failed'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
