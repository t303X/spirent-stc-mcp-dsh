"""One offline vendor session per export. Each run owns its Tcl process and files."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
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
DUPLICATE_WAIT_SECONDS = 300.0
SAVE_JSON_ATTEMPTS = 3


def labs() -> dict:
    return json.loads((ROOT / "config" / "labs.json").read_text(encoding="utf-8"))


def validate_lab(lab: str, ports: list[str], mode: str = "offline") -> str:
    profile = labs().get(lab)
    if not profile:
        raise ValueError(f"Unknown lab {lab!r}. See stc_labs.")
    if profile.get("mode", "offline") != mode:
        raise ValueError(
            f"Lab {lab!r} is configured for mode={profile.get('mode')!r}, not {mode!r}."
        )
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


def _append_log(log: Path, text: str) -> None:
    """Diagnostics are best effort: logging must never fail the run."""
    try:
        with log.open("a", encoding="utf-8") as file:
            file.write(text.rstrip("\n") + "\n")
    except OSError:
        pass


@dataclass
class Job:
    bridge: TclBridge | None = None
    cancelled: bool = False
    phase: str = "queued"
    run_id: str = ""
    receipt: Future[dict] = field(default_factory=Future)


_jobs: dict[str, Job] = {}
_lock = threading.RLock()
_changed = threading.Condition(_lock)
_inflight: dict[str, Job] = {}


def _recover_receipt(run_id: str, folder: Path) -> dict:
    """Rebuild a minimal receipt from disk when results.json could not be written."""
    xml = folder / "config.xml"
    exported = xml.is_file()
    receipt = {
        "run_id": run_id,
        "mode": "offline",
        "verdict": "NOT_EVALUATED",
        "state": "exported" if exported else "error",
        "rows": [],
        "sanity": {"traffic_sent": False},
        "directory": str(folder),
        "recovered_from_disk": True,
        "note": ("results.json is missing; receipt rebuilt from the run directory"
                 if exported else
                 "results.json is missing and no config.xml was published"),
    }
    if exported:
        receipt["xml"] = str(xml)
    return receipt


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
        return _recover_receipt(run_id, result.parent)
    raise ValueError("Unknown run ID")


def _mark_cancelled(job: Job) -> TclBridge | None:
    job.cancelled = True
    _changed.notify_all()
    return job.bridge


def stop(run_id: str) -> dict:
    with _lock:
        job = _jobs.get(run_id)
        if job is None:
            return status(run_id)
        bridge = _mark_cancelled(job)
    if bridge:
        bridge.interrupt()
    if not wait([job.receipt], timeout=8)[0]:
        _append_log(RUNS / run_id / "run.log",
                    "receipt still pending 8s after stop; interrupting the tcl session again")
        with _lock:
            bridge = job.bridge
        if bridge:
            bridge.interrupt()
    return status(run_id)


def panic() -> dict:
    bridges: list[TclBridge] = []
    with _lock:
        ids = list(_jobs)
        for job in _jobs.values():
            if bridge := _mark_cancelled(job):
                bridges.append(bridge)
    for bridge in bridges:
        bridge.interrupt()
    return {"mode": "offline", "runs": [stop(key) for key in ids]}


def _shared_receipt(job: Job, method: str) -> dict:
    """Join the owner's receipt with a bound; report a running placeholder on timeout."""
    box: dict = {}
    done = threading.Event()

    def await_receipt() -> None:
        try:
            box["result"] = job.receipt.result()
        except BaseException as exc:
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=await_receipt, name="stc-duplicate-wait", daemon=True).start()
    if not done.wait(timeout=DUPLICATE_WAIT_SECONDS):
        return {"run_id": job.run_id, "method": method, "state": "running",
                "shared": True,
                "note": "identical run in progress; poll stc_status with run_id"}
    if "error" in box:
        raise box["error"]
    return deepcopy(box["result"])


def run(method: str, lab: str, params: dict, mode: str) -> dict:
    if mode != "offline":
        raise ValueError("Live mode requires a commissioned hardware lab. Available mode: offline.")
    chassis = validate_lab(lab, params["ports"], mode)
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
            job = _jobs[run_id] = _inflight[key] = Job(run_id=run_id)
    if not owner:
        return _shared_receipt(job, method)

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
            sanity.update(benchmark_xml.broadcast_sanity(traffic_paths, params))
            if "steps" in params:
                meta = check_objects_export(pending, params, cwd)
                # check_broadcast_export already verified all broadcast/endpoint parameters.
                meta["unverified_args"] = []
                sanity.update(meta)
        else:
            meta = check_objects_export(pending, params, cwd)
            sanity["verified_scope"] = native_verified_scope()
            if any(step.get("op") == "perform" for step in params.get("steps", [])):
                sanity["verified_scope"].append("perform_state_completed")
            sanity.update(meta)
            sanity["xml_fields_verified"] = not meta["unverified_args"]
    if "threshold" in params or "max_loss_pct" in params:
        sanity["thresholds_in_xml"] = False
    return sanity


def _failure_text(failure: Exception) -> str:
    if isinstance(failure, MCPError):
        return failure.raw or str(failure)
    return str(failure)


def _clean_scratch(scratch: tempfile.TemporaryDirectory, log: Path) -> None:
    """Remove the Tcl working directory, recording leftovers instead of masking them."""
    name = Path(scratch.name)
    for delay in (0.05, 0.1):
        try:
            scratch.cleanup()
            break
        except OSError:
            time.sleep(delay)
    else:
        try:
            if name.exists():
                shutil.rmtree(name)
        except OSError as exc:
            _append_log(log, f"could not remove scratch directory {name}: {exc}")
            return
    if name.exists():
        _append_log(log, f"scratch directory left behind: {name}")


def _settle_pending(pending: Path, result: dict, job: Job, log: Path) -> None:
    """Keep the only unverified vendor XML for diagnosis; a stop drops it."""
    if not pending.exists():
        return
    if job.cancelled:
        try:
            pending.unlink(missing_ok=True)
        except OSError as exc:
            result["failed_xml"] = pending.name
            result["failed_xml_note"] = f"could not remove stopped pending XML: {exc}"
            _append_log(log, f"could not remove {pending.name} after stop: {exc}")
        return
    failed = pending.with_name("pending.failed.xml")
    try:
        pending.replace(failed)
    except OSError as exc:
        result["failed_xml"] = pending.name
        result["failed_xml_note"] = f"could not rename to {failed.name}: {exc}"
        _append_log(log, f"could not rename {pending.name} to {failed.name}: {exc}")
        return
    result["failed_xml"] = failed.name


def _save_results(path: Path, result: dict, log: Path) -> None:
    """Persist the receipt with bounded retries; disk pressure must not lose the run."""
    for attempt in range(1, SAVE_JSON_ATTEMPTS + 1):
        try:
            save_json(path, result)
            return
        except OSError as exc:
            if attempt == SAVE_JSON_ATTEMPTS:
                _append_log(log, f"could not write {path.name} after "
                                 f"{SAVE_JSON_ATTEMPTS} attempts: {exc}")
                return
            time.sleep(0.05 * attempt)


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
        scratch = tempfile.TemporaryDirectory(dir=RUNS.parent, prefix="tc-")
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
        if method == "native" and "steps" in params:
            native_readback = " " + literal(cwd.as_posix())
        script += [f"set ports [stage2_open {literal(chassis)} {literal(params['ports'])}]",
                   f"puts [stage2_{method} {literal(params)} $ports{native_readback}]",
                   f"stage2_save {literal(pending.as_posix())}"]
        receipt = bridge.eval("\n".join(script), timeout_s=240, start_if_needed=False)
        _append_log(log, receipt)
        result["sanity"] = _verify_export(method, pending, params, cwd)
        verified = True
    except Exception as exc:
        failure = exc
    finally:
        try:
            if bridge:
                bridge.close()
        except Exception as exc:
            if failure is None:
                failure = exc
        if scratch is not None:
            _clean_scratch(scratch, log)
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
            if failure is not None and not job.cancelled:
                result.update(state="error", error=_failure_text(failure))
        if failure is not None:
            _append_log(log, _failure_text(failure))
        _settle_pending(pending, result, job, log)
        _save_results(folder / "results.json", result, log)
    return result
