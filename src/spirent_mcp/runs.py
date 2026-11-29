"""One offline vendor session per export. Each run owns its Tcl process and files."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from concurrent.futures import Future, wait
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import benchmark_xml
from .bridge.tcl_bridge import TclBridge
from .core.errors import MCPError
from .core.safety import allowlisted, validate_chassis
from .core.tcl import tcl_value
from .native_xml import check_objects_export
from .native_xml import verified_scope as native_verified_scope
from .traffic_xml import check_export as check_traffic_export
from .traffic_xml import verified_scope as traffic_verified_scope
from .vendor_runtime import discover_runtime

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "output" / "runs"
VENDOR = Path(__file__).with_name("vendor")
SCRIPTS = {"rfc2544": "bench", "rfc2889": "bench", "traffic": "traffic",
           "protocol": "traffic", "native": "native"}


def labs() -> dict:
    return json.loads((ROOT / "config" / "labs.json").read_text(encoding="utf-8"))


def validate_lab(lab: str, ports: list[str]) -> str:
    profile = labs().get(lab)
    if not profile:
        raise ValueError(f"Unknown lab {lab!r}. See stc_labs.")
    if not ports or len(set(ports)) != len(ports) or not profile["ports"]:
        raise ValueError("Supply distinct ports from the lab profile.")
    allowlisted(ports, profile["ports"])
    return validate_chassis(profile["chassis"])


def save_json(path: Path, data: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def literal(value) -> str:
    if isinstance(value, dict):
        items = " ".join(f"{tcl_value(k)} {literal(v)}" for k, v in value.items())
        return f"[dict create {items}]"
    if isinstance(value, list):
        return "[list " + " ".join(map(literal, value)) + "]"
    return tcl_value(value)


@dataclass
class Job:
    bridge: TclBridge | None = None
    cancelled: bool = False
    phase: str = "queued"
    receipt: Future[dict] = field(default_factory=Future)


_jobs: dict[str, Job] = {}
_lock = threading.RLock()
_changed = threading.Condition(_lock)
_inflight: dict[str, Job] = {}


def status(run_id: str | None = None) -> dict:
    if run_id is None:
        with _lock:
            return {"active_in_this_service": list(_jobs)}
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}", run_id):
        raise ValueError("Invalid run ID")
    with _lock:
        if run_id in _jobs:
            job = _jobs[run_id]
            return {"run_id": run_id, "state": "stopping" if job.cancelled else job.phase}
    result = RUNS / run_id / "results.json"
    if result.exists():
        return json.loads(result.read_text(encoding="utf-8"))
    if (result.parent / "params.json").exists():
        return {"run_id": run_id, "state": "no_final_receipt"}
    raise ValueError("Unknown run ID")


def _interrupt(job: Job) -> None:
    job.cancelled = True
    _changed.notify_all()
    if job.bridge:
        job.bridge.interrupt()


def stop(run_id: str) -> dict:
    with _lock:
        job = _jobs.get(run_id)
        if job is None:
            return status(run_id)
        _interrupt(job)
    wait([job.receipt], timeout=8)
    return status(run_id)


def panic() -> dict:
    with _lock:
        ids = list(_jobs)
        for job in _jobs.values():
            _interrupt(job)
    return {"mode": "offline", "runs": [stop(key) for key in ids]}


def run(method: str, lab: str, params: dict, mode: str) -> dict:
    if mode != "offline":
        raise ValueError("Live mode requires a commissioned hardware lab. Available mode: offline.")
    chassis = validate_lab(lab, params["ports"])
    params = deepcopy(params)
    manifest = dict(method=method, lab=lab, mode=mode, params=params)
    key = json.dumps([chassis, manifest], sort_keys=True)
    with _changed:
        job = _inflight.get(key)
        owner = job is None or job.cancelled
        if owner:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            run_id = f"{stamp}-{uuid4().hex[:12]}"
            folder = RUNS / run_id
            folder.mkdir(parents=True)
            save_json(folder / "params.json", manifest)
            (folder / "run.log").touch()
            job = _jobs[run_id] = _inflight[key] = Job()
    if not owner:
        return deepcopy(job.receipt.result())

    error = None
    try:
        result = _execute(run_id, folder, job, method, chassis, params, mode)
        shared_result = deepcopy(result)
    except BaseException as exc:
        error = exc
        raise
    finally:
        with _changed:
            _jobs.pop(run_id)
            if _inflight.get(key) is job:
                del _inflight[key]
            if error is None:
                job.receipt.set_result(shared_result)
            else:
                job.receipt.set_exception(error)
            _changed.notify_all()
    return result


def _verify_export(method: str, pending: Path, params: dict, cwd: Path) -> dict:
    """Verify the pending vendor XML against params and build factual sanity metadata."""
    sanity: dict = {"traffic_sent": False, "xml_fields_verified": True}
    if method in {"rfc2544", "rfc2889"}:
        for key in ("direction", "trials", "topology"):
            if key in params:
                sanity[key] = params[key]
        sanity["traffic_paths"] = benchmark_xml.check_export(pending, params)
        sanity["verified_scope"] = benchmark_xml.verified_scope(method, params)
    elif method in {"traffic", "protocol"}:
        sanity["traffic_paths"] = check_traffic_export(pending, params)
        sanity["verified_scope"] = traffic_verified_scope(params)
    elif method == "native":
        if params["kind"] == "broadcast_forwarding":
            traffic_paths = benchmark_xml.check_broadcast_export(pending, params)
            sanity.update(benchmark_xml.broadcast_sanity(traffic_paths))
        else:
            check_objects_export(pending, params, cwd)
            sanity["verified_scope"] = native_verified_scope()
    if "threshold" in params or "max_loss_pct" in params:
        sanity["thresholds_in_xml"] = False
    return sanity


def _execute(run_id: str, folder: Path, job: Job, method: str, chassis: str,
             params: dict, mode: str) -> dict:
    log = folder / "run.log"
    xml = folder / "config.xml"
    # Only publish the final XML after native SaveAsXml reports completion.
    pending = folder / "pending.xml"
    result = {"run_id": run_id, "mode": mode, "method": method, "verdict": "NOT_EVALUATED",
              "rows": [], "sanity": {"traffic_sent": False}, "directory": str(folder)}
    bridge = None
    scratch = None
    verified = False
    failure: Exception | None = None
    try:
        # Registration order is FIFO. A stopped job can finalize without taking the vendor slot.
        with _changed:
            _changed.wait_for(lambda: job.cancelled or next(iter(_jobs)) == run_id)
            if job.cancelled:
                raise InterruptedError()
            job.phase = "running"
        runtime = discover_runtime()
        scratch = tempfile.TemporaryDirectory(
            dir=RUNS.parent, prefix="tc-", ignore_cleanup_errors=True)
        cwd = Path(scratch.name)
        env = runtime.environment(cwd)
        env["STC_DEFER_PACKAGE_LOAD"] = "1"
        bridge = TclBridge(str(runtime.tclsh), str(runtime.app), env=env,
                           cwd=cwd, log_path=log, boot_timeout=30)
        with _lock:
            if job.cancelled:
                raise InterruptedError()
            job.bridge = bridge
        bridge.start()
        modules = [VENDOR / "session.tcl", VENDOR / (SCRIPTS[method] + ".tcl")]
        script = [f"lappend auto_path {literal(p.as_posix())}" for p in runtime.lib_paths]
        script += [f"source {literal(p.as_posix())}" for p in modules]
        native_readback = ""
        if method == "native" and params["kind"] == "objects":
            native_readback = " " + literal(cwd.as_posix())
        script += [f"set ports [stage2_open {literal(chassis)} {literal(params['ports'])}]",
                   f"puts [stage2_{method} {literal(params)} $ports{native_readback}]",
                   f"stage2_save {literal(pending.as_posix())}"]
        receipt = bridge.eval("\n".join(script), timeout_s=240, start_if_needed=False)
        with log.open("a", encoding="utf-8") as file:
            file.write(receipt + "\n")
        result["sanity"] = _verify_export(method, pending, params, cwd)
        verified = True
    except Exception as exc:
        failure = exc
    finally:
        try:
            if bridge:
                bridge.close()
            if scratch:
                scratch.cleanup()
        except Exception as exc:
            if failure is None:
                failure = exc
        finally:
            with _lock:
                if job.cancelled:
                    result.update(state="stopped")
                elif verified and failure is None:
                    try:
                        pending.replace(xml)
                    except OSError as exc:
                        failure = exc
                    else:
                        result.update(state="exported", xml=str(xml), params=params)
                if failure is not None:
                    raw = (failure.raw or str(failure)) if isinstance(
                        failure, MCPError,
                    ) else str(failure)
                    with log.open("a", encoding="utf-8") as file:
                        file.write(raw + "\n")
                    if not job.cancelled:
                        result.update(state="error", error=raw)
                pending.unlink(missing_ok=True)
                save_json(folder / "results.json", result)
    return result
