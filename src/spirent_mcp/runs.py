"""One offline vendor session per export. Each run owns its Tcl process and files."""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import Future, wait
from concurrent.futures import TimeoutError as FutureTimeout
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache, partial
from ipaddress import IPv4Address
from pathlib import Path
from uuid import uuid4

from . import benchmark_xml, convergence, fib, http_test, live_results, methodology
from ._paths import OUTPUT, ROOT
from .bridge.tcl_bridge import TclBridge
from .core.errors import MCPError
from .core.safety import allowlisted, validate_chassis
from .core.tcl import tcl_value
from .fib_results import judgment
from .methodology_models import session_ports
from .native_xml import check_objects_export
from .native_xml import verified_scope as native_verified_scope
from .report_docx import (
    build_case_record,
    render_results_png,
    sanitize_docx_filename,
    write_cases_docx,
)
from .traffic_xml import check_export as check_traffic_export
from .traffic_xml import verified_scope as traffic_verified_scope
from .tx_rates import TxRates, attach_rates
from .vendor_runtime import discover_runtime, work_root
from .verdict import build_wiring_summary, evaluate_verdict

RUNS = OUTPUT / "runs"
LOCAL_LABS = (Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
              / "SpirentSTCMCP" / "labs")
VENDOR = Path(__file__).with_name("vendor")
OFFLINE_ONLY = {"methodology", "http"}
EXPORT_CHECKS = {
    "methodology": methodology.check_export,
    "convergence": convergence.check_export,
    "fib": fib.check_export,
    "http": http_test.check_export,
}
SCRIPTS = {"rfc2544": "bench", "rfc2889": "bench", "traffic": "traffic",
           "protocol": "traffic", "native": "native", **{m: m for m in EXPORT_CHECKS}}
DUPLICATE_WAIT_SECONDS = 300.0
SAVE_JSON_ATTEMPTS = 3
LIVE_POLL_SECONDS = 1.0
# 60s covers RFC 2328 OSPF broadcast 40s Wait-Timer plus DBD/LSR/LSU convergence.
LIVE_PROTOCOL_TIMEOUT_SECONDS = 60.0


_SPEED_RE = re.compile(r"SPEED_(\d+(?:[._]\d+)?)\s*(K|M|G)", re.IGNORECASE)
_SPEED_MULTIPLIERS = {"K": 1_000, "M": 1_000_000, "G": 1_000_000_000}


def parse_line_speed_bps(status: str | None) -> int | None:
    """Convert a TestCenter LineSpeedStatus string (e.g. SPEED_100M) into bps."""
    if not isinstance(status, str):
        return None
    match = _SPEED_RE.search(status.strip())
    if not match:
        return None
    number = float(match.group(1).replace("_", "."))
    unit = match.group(2).upper()
    return int(round(number * _SPEED_MULTIPLIERS[unit]))


def labs() -> dict:
    path = Path(os.environ.get("STC_LABS_FILE", ROOT / "config" / "labs.json"))
    profiles = json.loads(path.read_text(encoding="utf-8-sig"))
    if "STC_LABS_FILE" not in os.environ:
        for local in sorted(LOCAL_LABS.glob("live-*.json")):
            profile = json.loads(local.read_text(encoding="utf-8-sig"))
            if (local.stem in profiles or profile.get("mode") != "live"
                    or local.stem != f"live-{IPv4Address(profile['chassis'])}"):
                raise ValueError(f"Invalid local lab: {local.name}")
            profiles[local.stem] = profile
    return profiles


def add_lab(chassis: str, ports: list[str], confirmed: bool) -> dict:
    """Register a port scope only. Chassis discovery stays a separate read-only operation."""
    if "STC_LABS_FILE" in os.environ:
        raise ValueError("STC_LABS_FILE controls the lab list. Local additions are disabled.")
    ip = IPv4Address(chassis)
    if ip.is_loopback or ip.is_multicast or ip.is_reserved or not ip.packed[0]:
        raise ValueError("Supply one unicast chassis IPv4 address.")
    if not ports or len(set(ports)) != len(ports):
        raise ValueError("Supply a nonempty list of distinct slot/port locations.")
    name = f"live-{ip}"
    profiles = labs()
    if name in profiles or any(p["chassis"] == chassis for p in profiles.values()):
        raise ValueError("Chassis already configured. Existing ports have not been changed.")
    profile = {"mode": "live", "chassis": str(ip), "ports": ports}
    if confirmed:
        LOCAL_LABS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=LOCAL_LABS) as tmp:
            pending = Path(tmp) / "lab.json"
            pending.write_text(json.dumps(profile, indent=2), encoding="utf-8")
            # Publish atomically without replacing another session's concurrent addition.
            os.link(pending, LOCAL_LABS / f"{name}.json")
    return {"name": name, "profile": profile, "saved": confirmed,
            "next": "Inspect stc_labs(chassis=...). Confirm detected neighbors with bind_peers."}


def bind_peers(chassis: str, expected: dict[str, list[str]], confirmed: bool) -> dict:
    """Pin only observed live neighbors on already authorized local ports."""
    if "STC_LABS_FILE" in os.environ:
        raise ValueError("STC_LABS_FILE controls the lab list. Local edits are disabled.")
    name = f"live-{IPv4Address(chassis)}"
    path = LOCAL_LABS / f"{name}.json"
    if not path.is_file():
        raise ValueError("Only a locally added lab can bind peers.")
    if not expected or any(len(pair) != 2 or any(
        not s.strip() or not s.isprintable() for s in pair
    ) for pair in expected.values()):
        raise ValueError("Each expected peer requires [peer_chassis, peer_port].")
    profile, target = resolve_lab_profile(name, list(expected), "live")
    current = profile.get("expected_peers", {})
    data = _read_chassis(target, list(expected), current)
    observed = {row["port"]: [row["peer_chassis"], row["peer_port"]]
                for row in data["ports"]
                if str(row.get("peer_alive")).lower() in {"true", "1", "yes", "on"}}
    invalid = [port for port, pair in expected.items() if observed.get(port) != pair]
    if invalid:
        raise ValueError(f"Peer mismatch on {invalid}. Inspect stc_labs(chassis=...) again.")
    if confirmed:
        with _lock, tempfile.TemporaryDirectory(dir=LOCAL_LABS) as tmp:
            pending = Path(tmp) / "lab.json"
            save_json(pending, {**profile, "expected_peers": {**current, **expected}})
            if json.loads(path.read_text(encoding="utf-8-sig")) != profile:
                raise ValueError("Local lab changed during inventory. Check the wiring again.")
            pending.replace(path)
    return {"name": name, "previous": {p: current.get(p) for p in expected},
            "expected_peers": expected, "saved": confirmed}


def _profile(lab: str, mode: str) -> dict:
    profiles = labs()
    profile = profiles.get(lab)
    if profile is None and mode == "live":
        # A chassis address is a shorthand only for one already configured live lab.
        matches = [p for p in profiles.values()
                   if p.get("mode") == "live" and p["chassis"] == lab]
        if len(matches) == 1:
            profile = matches[0]
    if profile is None:
        raise ValueError(f"Unknown lab {lab!r}. Choose a configured lab from stc_labs.")
    configured = profile.get("mode", "offline")
    if configured != mode:
        raise ValueError(f"Lab {lab!r} is configured for mode={configured!r}, not {mode!r}.")
    if not profile["ports"]:
        raise ValueError("No ports configured for this lab.")
    return profile


def resolve_lab_profile(
    lab: str, ports: list[str], mode: str = "offline",
) -> tuple[dict, str]:
    profile = _profile(lab, mode)
    if not ports or len(set(ports)) != len(ports):
        raise ValueError("Supply distinct ports from the lab profile.")
    allowlisted(ports, profile["ports"])
    return profile, validate_chassis(profile["chassis"])


def validate_lab(lab: str, ports: list[str], mode: str = "offline") -> str:
    return resolve_lab_profile(lab, ports, mode)[1]


def probe_chassis(chassis: str, *, protocol_licenses: bool = False) -> dict:
    """Read-only chassis & port ownership inventory via ChassisConnect (never reserves ports)."""
    profile = _profile(chassis, "live")
    target = validate_chassis(profile["chassis"])
    data = _read_chassis(
        target, profile["ports"], profile.get("expected_peers"),
        protocol_licenses=protocol_licenses,
    )
    ports = [p for p in data["ports"] if p["port"] in profile["ports"]]
    result = {
        **data,
        "ports": ports,
        "available_ports": [p["port"] for p in ports if p["available_for_live"]],
        "in_use_or_connected_ports": [p for p in ports if not p["available_for_live"]],
    }
    if any(p.get("reason") in {"peer_not_registered", "peer_mismatch"} for p in ports):
        result["peer_guidance"] = (
            "Confirm wiring before binding [peer_chassis, peer_port] with "
            "stc_labs(action='bind_peers') on a locally added lab."
        )
    return result


def _read_chassis(
    target: str, ports: list[str], peers: dict | None = None,
    *, protocol_licenses: bool = False,
) -> dict:
    RUNS.parent.mkdir(parents=True, exist_ok=True)
    runtime = discover_runtime()
    with tempfile.TemporaryDirectory(dir=work_root(RUNS.parent), prefix="tc-probe-") as tmp:
        cwd = Path(tmp)
        env = runtime.environment(cwd)
        env["STC_DEFER_PACKAGE_LOAD"] = "1"
        bridge = TclBridge(
            str(runtime.tclsh), str(runtime.app), env=env, cwd=cwd, boot_timeout=30,
        )
        try:
            bridge.start()
            script = [f"lappend auto_path {literal(p.as_posix())}" for p in runtime.lib_paths]
            script.append(f"source {literal((VENDOR / 'session.tcl').as_posix())}")
            script.append(
                f"stage2_probe_chassis {literal(target)} {literal(ports)} "
                f"inventory {literal(peers or {})} {int(protocol_licenses)}"
            )
            raw = bridge.eval("\n".join(script), timeout_s=45, start_if_needed=False)
        finally:
            bridge.close()

    return json.loads(raw)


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
    mode: str = "offline"
    receipt: Future[dict] = field(default_factory=Future)
    details: dict = field(default_factory=dict)
    submitted: float = field(default_factory=time.monotonic)
    load_rows: list[dict] = field(default_factory=list)
    stage: str = "queued"

    def summary(self, state: str | None = None) -> dict:
        item = {"run_id": self.run_id, "mode": self.mode, **deepcopy(self.details)}
        if self.mode == "live":
            item["elapsed_sec"] = round(time.monotonic() - self.submitted, 1)
            item["stage"] = self.stage
        if state is None:
            item["phase"] = self.phase
            state = "stopping" if self.cancelled else (
                "queued" if self.phase == "queued" else "running"
            )
        return {**item, "state": state}


_jobs: dict[str, Job] = {}
_recent_runs: deque[dict] = deque(maxlen=5)
_lock = threading.RLock()
_changed = threading.Condition(_lock)
_inflight: dict[str, Job] = {}


def _recover_receipt(run_id: str, folder: Path) -> dict:
    """Rebuild a minimal receipt from disk when results.json could not be written."""
    xml = folder / "config.xml"
    exported = xml.is_file()
    mode = "offline"
    params_path = folder / "params.json"
    if params_path.is_file():
        try:
            mode = json.loads(params_path.read_text(encoding="utf-8")).get("mode", "offline")
        except (OSError, ValueError):
            pass
    receipt = {
        "run_id": run_id,
        "mode": mode,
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
    if mode == "live":
        # The XML is published before live execution and contains no stop evidence.
        receipt.update(state="error", sanity={},
                       error="Missing live receipt. Traffic and port release status unknown.")
    return receipt


def status(run_id: str | None = None) -> dict:
    if run_id is None:
        with _lock:
            listing = {"active_in_this_service": list(_jobs)}
            if _jobs:
                listing["active_runs"] = [job.summary() for job in _jobs.values()]
            if _recent_runs:
                listing["recent_runs"] = deepcopy(list(_recent_runs))
            return listing
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}", run_id):
        raise ValueError("Invalid run ID")
    with _lock:
        if run_id in _jobs:
            return _jobs[run_id].summary()
    result = RUNS / run_id / "results.json"
    if result.exists():
        receipt = json.loads(result.read_text(encoding="utf-8"))
        sanity = receipt.get("sanity") or {}
        if receipt.get("method") == "methodology" and "xml_fields_verified" in sanity:
            methodology.summarize_verification(sanity)
        return receipt
    if (result.parent / "params.json").exists():
        return _recover_receipt(run_id, result.parent)
    raise ValueError("Unknown run ID")


def _mark_cancelled(job: Job) -> TclBridge | None:
    if job.phase == "finalizing":
        return None  # The result is settled. Finish writing its files.
    job.cancelled = True
    _changed.notify_all()
    return job.bridge


def stop(run_id: str) -> dict:
    with _lock:
        job = _jobs.get(run_id)
        if job is None:
            return status(run_id)
        is_live = job.mode == "live"
        bridge = _mark_cancelled(job)
    if bridge and not is_live:
        bridge.interrupt()
    # A live stop must keep the original session for the stop/release readback.
    # Each vendor call has its own deadline. This wait only limits the MCP reply.
    done, _ = wait([job.receipt], timeout=12 if is_live else 8)
    if not done and not is_live and bridge:
        _append_log(RUNS / run_id / "run.log",
                    "receipt still pending after stop; interrupting the tcl session")
        bridge.interrupt()
    if job.receipt.done() and job.receipt.exception() is None:
        return deepcopy(job.receipt.result())
    return status(run_id)


def panic() -> dict:
    offline_bridges: list[TclBridge] = []
    any_live = False
    with _lock:
        ids = list(_jobs)
        for job in _jobs.values():
            if job.mode == "live":
                any_live = True
            bridge = _mark_cancelled(job)
            if bridge and job.mode != "live":
                offline_bridges.append(bridge)
    for bridge in offline_bridges:
        bridge.interrupt()
    return {"mode": "live" if any_live else "offline", "runs": [stop(key) for key in ids]}


def _shared_receipt(job: Job, method: str) -> dict:
    """Join the owner's receipt with a bound; report a running placeholder on timeout."""
    try:
        result = job.receipt.result(timeout=DUPLICATE_WAIT_SECONDS)
    except FutureTimeout:
        if not job.receipt.done():
            return {"run_id": job.run_id, "method": method, "state": "running",
                    "shared": True,
                    "note": "identical run in progress; poll stc_status with run_id"}
        result = job.receipt.result()  # Preserve a timeout raised by the owner itself.
    return deepcopy(result)


def _export_csv(path: Path, rows: list[dict]) -> Path | None:
    """Persist measured ``rows`` as an Excel-friendly UTF-8 BOM CSV file."""
    if not rows:
        return None
    columns: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                columns.append(key)
    if not columns:
        return None
    temp = path.with_suffix(".tmp.csv")
    with temp.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            flat: dict[str, object] = {}
            for col in columns:
                val = row.get(col)
                if isinstance(val, (dict, list)):
                    flat[col] = json.dumps(val, ensure_ascii=False)
                elif isinstance(val, str):
                    flat[col] = f"'{val}" if val[:1] in {"=", "+", "@"} else val
                elif val is not None:
                    flat[col] = val
                else:
                    flat[col] = ""
            writer.writerow(flat)
    os.replace(temp, path)
    return path


def _preserve_raw_db(cwd: Path | None, folder: Path, result: dict, log: Path) -> None:
    """Keep the databases that produced the measurements before scratch cleanup."""
    sanity = result.get("sanity", {})
    try:
        if cwd and ("fib_dbs" in sanity or sanity.get("convergence_db")):
            files = (sanity["fib_dbs"] if "fib_dbs" in sanity else [sanity["convergence_db"]])
            sources = [(cwd / rel).resolve() for rel in dict.fromkeys(files)]
        else:
            db = live_results.find_summary_db(cwd)
            sources = [db] if db else []
    except OSError as exc:
        _append_log(log, f"could not search raw summary db: {exc}")
        return
    for i, db_path in enumerate(sources, 1):
        if cwd is None or not db_path.resolve().is_relative_to(cwd.resolve()):
            _append_log(log, "result database outside the run directory")
            continue
        dest = folder / (f"{i:02d}-{db_path.name}" if len(sources) > 1 else db_path.name)
        try:
            shutil.copy2(db_path, dest)
        except OSError as exc:
            _append_log(log, f"could not copy raw summary db {db_path.name}: {exc}")
            continue
        result.setdefault("raw_db", str(dest))
        if len(sources) > 1:
            result.setdefault("raw_dbs", []).append(str(dest))


def run(
    method: str,
    lab: str,
    params: dict,
    mode: str,
    *,
    include_charts: bool = True,
    save_raw_results: bool = True,
    background: bool = False,
) -> dict:
    if mode not in {"offline", "live"}:
        raise ValueError(f"Unsupported mode {mode!r}. Expected 'offline' or 'live'.")
    if mode == "live" and method in OFFLINE_ONLY:
        raise ValueError(f"{method} supports offline configuration only")
    profile, chassis = resolve_lab_profile(lab, session_ports(params), mode)
    if (method == "rfc2544" and params.get("learning") == "l3"
            and params.get("stream") and not params.get("hosts")):
        raise ValueError("Supply both IPv4 hosts before custom l3 learning.")
    if method == "traffic" and params.get("prelearn") and mode != "live":
        raise ValueError("prelearn requires a live traffic test")
    if mode == "live":
        if method == "traffic" and not params.get("duration_sec"):
            raise ValueError("Live fixed-rate traffic requires duration_sec.")
        if method == "protocol" and params.get("streams") and not params.get("duration_sec"):
            raise ValueError("Live protocol run with streams requires duration_sec.")
    params = deepcopy(params)
    manifest = dict(method=method, lab=lab, mode=mode, params=params)
    # A configured name and its unique IPv4 alias refer to the same live run.
    key_payload: list[object] = [chassis, dict(manifest, lab=chassis) if mode == "live"
                                else manifest]
    if (mode == "offline" or method not in {"rfc2544", "rfc2889"}) and not (
        include_charts and save_raw_results
    ):
        key_payload.extend([bool(include_charts), bool(save_raw_results)])
    key = json.dumps(key_payload, sort_keys=True)
    with _changed:
        job = _inflight.get(key)
        owner = job is None or (job.cancelled and mode == "offline")
        if owner:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            run_id = f"{stamp}-{uuid4().hex[:12]}"
            folder = RUNS / run_id
            folder.mkdir(parents=True)
            save_json(folder / "params.json", manifest)
            (folder / "run.log").touch()
            fields = ("ports", "test_type", "kind", "methodology", "protocol", "duration_sec")
            details = {k: params[k] for k in fields if k in params}
            if params.get("sessions"):
                details["protocols"] = sorted({s["protocol"] for s in params["sessions"]})
            job = _jobs[run_id] = _inflight[key] = Job(
                run_id=run_id, mode=mode, details={"method": method, "lab": lab, **details},
            )
            execute = partial(
                _execute, run_id, folder, job, method, chassis, params, mode, profile, lab,
                include_charts=include_charts, save_raw_results=save_raw_results,
            )
        if background:
            if owner:
                try:
                    threading.Thread(target=_finish_run, args=(key, job, execute, folder),
                                     name=f"stc-{run_id}", daemon=False).start()
                except RuntimeError:
                    del _jobs[run_id], _inflight[key]
                    raise
            return {**job.summary(), "shared": not owner,
                    "note": "Poll stc_status(run_id) for the final receipt. Do not resubmit."}
    if not owner:
        return _shared_receipt(job, method)
    return _finish_run(key, job, execute)


def _finish_run(key: str, job: Job, execute, background_folder: Path | None = None) -> dict:
    error = None
    try:
        result = execute()
        shared_result = deepcopy(result)
    except BaseException as exc:
        error = exc
        if background_folder is None or not isinstance(exc, Exception):
            raise
        # A background caller has already received a run ID. Even unexpected
        # post-processing errors must be retrievable via stc_status.
        shared_result = result = _recover_receipt(job.run_id, background_folder)
        result.update(reason="execution_error", failure_stage=job.stage,
                      error=f"{_failure_text(exc)}. {result.get('error', '')}")
        _save_results(background_folder / "results.json", result, background_folder / "run.log")
        error = None
    finally:
        with _changed:
            _jobs.pop(job.run_id)
            if _inflight.get(key) is job:
                del _inflight[key]
            state = shared_result["state"] if error is None else "error"
            _recent_runs.appendleft(job.summary(state))
            if error is None:
                job.receipt.set_result(shared_result)
            else:
                job.receipt.set_exception(error)
            _changed.notify_all()
    return result


def _verify_export(
    method: str, pending: Path, params: dict, cwd: Path, *, live: bool = False,
) -> dict:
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
    elif method in EXPORT_CHECKS:
        options = {"live": live} if method in {"convergence", "fib"} else {}
        sanity.update(EXPORT_CHECKS[method](pending, params, **options))
    elif method == "native":
        kind = params["kind"]
        if kind == "broadcast_forwarding":
            traffic_paths = benchmark_xml.check_broadcast_export(pending, params)
            sanity.update(benchmark_xml.broadcast_sanity(traffic_paths, params))
        elif kind == "errored_frames_filtering":
            traffic_paths = benchmark_xml.check_errored_filtering_export(pending, params)
            sanity.update(benchmark_xml.errored_filtering_sanity(traffic_paths, params))
        elif kind == "igmpv2_join_leave":
            traffic_paths = benchmark_xml.check_igmpv2_join_leave_export(pending, params)
            sanity.update(benchmark_xml.igmpv2_join_leave_sanity(traffic_paths, params))
        else:
            meta = check_objects_export(pending, params, cwd)
            sanity["verified_scope"] = native_verified_scope()
            if any(step.get("op") == "perform" for step in params.get("steps", [])):
                sanity["verified_scope"].append("perform_state_completed")
            sanity.update(meta)
            sanity["xml_fields_verified"] = not meta["unverified_args"]
        if kind != "objects" and "steps" in params:
            meta = check_objects_export(pending, params, cwd)
            # The recipe-specific XML check already verified all parameters and endpoints.
            meta["unverified_args"] = []
            sanity.update(meta)
    if {"threshold", "max_loss_pct", "max_latency_us"} & params.keys():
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


@lru_cache(maxsize=1)
def _methodology_profile():
    # STAK installs its bundled runtime here. Keep it private to this service process.
    # Each export still owns its Tcl session, current directory and result files.
    return tempfile.TemporaryDirectory(
        dir=work_root(RUNS.parent), prefix="stak-", ignore_cleanup_errors=True)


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


def _wait_poll_slice(job: Job, seconds: float) -> bool:
    """Sleep up to ``seconds`` unless ``job.cancelled`` becomes True."""
    with _changed:
        return _changed.wait_for(lambda: job.cancelled, timeout=seconds)


def _sleep_duration_cancellable(
    job: Job, bridge: TclBridge, duration_sec: float, sanity: dict,
) -> dict[str, TxRates]:
    rates = defaultdict(TxRates)
    started = time.monotonic()
    deadline = started + float(duration_sec)
    while not job.cancelled:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        _wait_poll_slice(job, min(LIVE_POLL_SECONDS, remaining))
        if job.cancelled:
            break
        poll = json.loads(bridge.eval(
            "stage2_traffic_live_poll $::stage2_ports", timeout_s=30, start_if_needed=False,
        ))
        for handle, sample in poll.get("tx_rates", {}).items():
            if sample:
                rates[handle].observe(sample)
        if poll.get("silent_rx_sig_frames"):
            sample = {"elapsed_s": round(time.monotonic() - started, 3),
                      "rx_sig_frames": poll["silent_rx_sig_frames"]}
            samples = sanity.setdefault("silent_samples", [])
            if len(samples) < 3:
                samples.append(sample)
            else:
                samples[-1] = sample
        if poll.get("generator_states"):
            sanity["last_generator_states"] = poll["generator_states"]
            with _lock:
                job.details["generator_states"] = poll["generator_states"]
    return rates


def _refresh_loads(job: Job, cwd: Path | None, method: str, params: dict) -> None:
    """Only report loads committed by the wizard. A busy DB must never stop a run."""
    try:
        db = live_results.find_summary_db(cwd)
        if not db:
            return
        loads = live_results.load_observations(db, method, params["test_type"])
    except (OSError, sqlite3.Error):
        return
    if not loads or len(loads) < len(job.load_rows):
        return
    sizes = params.get("frame_sizes", [])
    progress = {"observed_loads": len(loads), "last_load": loads[-1],
                "trials": params.get("trials"), "frame_count": len(sizes)}
    if loads[-1].get("frame_size") in sizes:
        progress["frame_index"] = sizes.index(loads[-1]["frame_size"]) + 1
    with _lock:
        job.load_rows = loads
        job.details["progress"] = progress


def _record_interruption(
    job: Job, result: dict, failure: Exception | None, cleanup_failed: bool,
    folder: Path, log: Path, save_raw: bool,
) -> None:
    if cleanup_failed:
        reason = "cleanup_error"
    elif job.cancelled:
        reason = "user_cancelled"
    elif isinstance(failure, TimeoutError) or getattr(failure, "code", "") == "E_TCL_TIMEOUT":
        reason = "timeout"
    elif job.stage in {"preflight", "verify_xml", "check_links", "arp"}:
        reason = "validation_failed"
    else:
        reason = "execution_error"
    result.update(reason=reason, failure_stage="cleanup" if cleanup_failed else job.stage)
    partial_result = {"incomplete": True, "observed_loads": len(job.load_rows)}
    result["partial"] = partial_result
    if job.load_rows:
        partial_result["last_load"] = job.load_rows[-1]
        if save_raw:
            path = folder / "partial_results.json"
            _save_results(path, {**partial_result, "reason": reason, "run_id": job.run_id,
                                 "loads": job.load_rows}, log)
            if path.is_file():
                result["partial_results"] = str(path)
    else:
        partial_result["note"] = "No committed vendor load rows were observed."


def _poll_sequencer_until_done(job: Job, bridge: TclBridge, on_poll=None) -> None:
    while not job.cancelled:
        poll = json.loads(
            bridge.eval("stage2_sequencer_live_poll", timeout_s=30, start_if_needed=False)
        )
        if on_poll and not job.cancelled:
            on_poll()
        if not poll.get("running", False):
            return
        _wait_poll_slice(job, LIVE_POLL_SECONDS)


def _check_live_links(
    profile: dict | None, method: str, params: dict, sanity: dict,
) -> None:
    """Record the observed links and require every selected port before starting."""
    links = sanity["port_links"]
    observed = [link.get("port") for link in links]
    if len(observed) != len(params["ports"]) or set(observed) != set(params["ports"]):
        raise RuntimeError(f"Expected one link status per port {params['ports']}, got {observed}")
    detected: dict[str, int | None] = {}
    unavailable = []
    for link in links:
        port = link["port"]
        online = str(link.get("online", "")).strip().lower() in {"true", "1"}
        ready = online and str(link.get("link_status", "")).strip().upper() == "UP"
        if not ready:
            unavailable.append(port)
        bps = parse_line_speed_bps(link.get("line_speed_status")) if ready else None
        link["port_speed_bps"] = bps
        detected[port] = bps
    sanity["detected_port_speed_bps"] = detected
    if profile is not None:
        speeds = dict(profile.get("port_speed_bps") or {})
        for port, bps in detected.items():
            if bps is not None:
                speeds[port] = bps
        profile["port_speed_bps"] = speeds
        sanity["wiring"] = build_wiring_summary(profile, method, params)
    if unavailable:
        raise RuntimeError(f"Ports not confirmed online with link UP: {unavailable}")


def _record_live_start_info(start_raw: str, sanity: dict) -> None:
    text = start_raw.strip() if isinstance(start_raw, str) else ""
    if text.startswith("{"):
        try:
            info = json.loads(text)
        except json.JSONDecodeError:
            return
        if isinstance(info, dict):
            for key in ("arp", "tx_subscription_error"):
                if key in info:
                    sanity[key] = info[key]


def _check_bench_arp(params: dict, arp: dict) -> None:
    """Verify both host resolutions and every explicitly supplied forwarding MAC."""
    if arp.get("arp_resolved") is not True or arp.get("failed") != 0:
        raise ValueError("RFC 2544 ARP resolution failed. Check host addresses and gateways.")
    reports = {r["port"]: r for r in arp.get("ports", [])}
    for host in params["hosts"]:
        port = host["port"]
        report = reports.get(port, {})
        if (report.get("attempted", 0) <= 0 or report.get("failed") != 0
                or report.get("successful") != report["attempted"]):
            raise ValueError(f"No complete ARP success report for {port}")
        macs = {entry.get("resolved_mac", "").lower() for entry in arp.get("cache", [])
                if entry.get("port") == port and entry.get("ip") == host["ip_addr"]
                and entry.get("gateway_ip") == host["gateway"]}
        if len(macs) != 1:
            raise ValueError(f"Missing or conflicting ARP entries on {port} for {host['gateway']}")
        mac = macs.pop()
        if (not re.fullmatch(r"(?:[a-f0-9]{2}:){5}[a-f0-9]{2}", mac)
                or mac == "00:00:00:00:00:00" or int(mac[:2], 16) & 1):
            raise ValueError(f"Invalid ARP response on {port} for {host['gateway']}")
        key = "src_gateway" if port == params["ports"][0] else "dst_gateway"
        gw = params["stream"].get(key)
        if gw and mac != gw["mac"].lower():
            raise ValueError(f"ARP MAC on {port} disagrees with stream.{key}.mac")
        if not params["stream"].get("src_gateway"):
            peer = "dst_mac" if key == "src_gateway" else "src_mac"
            if mac != params["stream"][peer].lower():
                raise ValueError(f"ARP MAC on {port} disagrees with the direct peer")


def _run_live_execution(
    bridge: TclBridge, job: Job, method: str, params: dict, sanity: dict, log: Path,
    profile: dict | None = None, cwd: Path | None = None,
) -> list[dict]:
    """Attach live ports, execute the configured test, poll until done/cancelled, and read rows."""
    job.stage = "check_links"
    links_json = bridge.eval(
        f"stage2_live_attach_and_status $::stage2_ports {literal(params['ports'])}",
        timeout_s=60, start_if_needed=False,
    )
    sanity["port_links"] = json.loads(links_json)
    _check_live_links(profile, method, params, sanity)
    # A negotiated link may still be in the switch's spanning-tree learning phase.
    settle = (profile or {}).get("link_settle_sec", 0)
    if settle:
        if type(settle) is not int or not 0 < settle <= 120:
            raise ValueError("link_settle_sec must be an integer in 0..120")
        sanity["link_settle_sec"] = settle
        _wait_poll_slice(job, settle)
    if job.cancelled:
        return []

    if method in {"convergence", "fib"}:
        runner = convergence if method == "convergence" else fib
        return runner.run_live(
            bridge, params, sanity, cwd, job, lambda: _poll_sequencer_until_done(job, bridge),
        )

    if method in {"rfc2544", "rfc2889"}:
        if method == "rfc2544" and params.get("hosts"):
            job.stage = "arp"
            sanity["arp_verified"] = False
            raw = bridge.eval("stage2_traffic_live_arp $::stage2_ports 0",
                              timeout_s=60, start_if_needed=False)
            sanity["arp"] = json.loads(raw or "{}")
            _check_bench_arp(params, sanity["arp"])
            sanity["arp_verified"] = True
            if job.cancelled:
                return []
        job.stage = "sequencer"
        sanity["traffic_sent"] = None
        bridge.eval("stage2_sequencer_live_start", timeout_s=60, start_if_needed=False)
        sanity["sequencer_started"] = True
        _poll_sequencer_until_done(job, bridge, partial(_refresh_loads, job, cwd, method, params))
        if job.cancelled:
            return []
        job.stage = "collect"
        # Prefer Python sqlite3 on the real .db file: TestCenter 5.18's tclsqlite3_64.dll
        # corrupts REAL columns under 64-bit tclsh86. Fall back to Tcl only in mocked tests.
        db_path = live_results.find_summary_db(cwd)
        if db_path is not None:
            return live_results.collect_bench_rows(db_path, method, params)
        rows_json = bridge.eval(
            f"stage2_bench_live_collect {literal(method)} {literal(params)}",
            timeout_s=60, start_if_needed=False,
        )
        return json.loads(rows_json)

    job.stage = "execute"
    if method == "protocol":
        bridge.eval("stage2_protocol_live_start", timeout_s=60, start_if_needed=False)
        deadline = time.monotonic() + LIVE_PROTOCOL_TIMEOUT_SECONDS
        while not job.cancelled and time.monotonic() < deadline:
            poll = json.loads(
                bridge.eval("stage2_protocol_live_poll", timeout_s=30, start_if_needed=False)
            )
            if poll.get("all_up", False):
                break
            _wait_poll_slice(job, LIVE_POLL_SECONDS)
        if job.cancelled:
            return []

    if method in {"traffic", "protocol"}:
        collect = (
            "stage2_traffic_live_collect $::stage2_ports" if method == "traffic"
            else f"stage2_protocol_live_collect {literal(params)} $::stage2_ports"
        )
        if method == "protocol" and not params.get("streams"):
            return json.loads(bridge.eval(collect, timeout_s=60, start_if_needed=False))

        def measure(observation):
            start_raw = bridge.eval(
                "stage2_traffic_live_start $::stage2_ports",
                timeout_s=60, start_if_needed=False,
            )
            _record_live_start_info(start_raw, observation)
            sanity["traffic_sent"] = True
            samples = _sleep_duration_cancellable(
                job, bridge, float(params["duration_sec"]), observation,
            )
            if job.cancelled:
                return []
            rows = json.loads(bridge.eval(collect, timeout_s=60, start_if_needed=False))
            return attach_rates(rows, samples, params.get("streams", []),
                                sanity["detected_port_speed_bps"], params["duration_sec"])

        if method == "traffic" and params.get("prelearn"):
            first = sanity["prelearn"] = {"duration_sec": params["duration_sec"]}
            first["rows"] = measure(first)
            if job.cancelled:
                return []
            first["verdict"], first["verdict_details"] = evaluate_verdict(
                "traffic", params, first["rows"],
            )
            if not any(row.get("tx_frames", 0) for row in first["rows"]):
                raise RuntimeError("No measured transmissions in prelearning round")
            bridge.eval(
                "stage2_prepare_repeat $::stage2_ports", timeout_s=30, start_if_needed=False,
            )
            if job.cancelled:
                return []
        return measure(sanity)

    if method == "native":
        exec_kind = bridge.eval(
            "stage2_native_live_kind $::stage2_ports",
            timeout_s=30, start_if_needed=False,
        ).strip()
        if job.cancelled:
            return []
        if exec_kind == "sequencer":
            bridge.eval("stage2_sequencer_live_start", timeout_s=60, start_if_needed=False)
            sanity["traffic_sent"] = True
            _poll_sequencer_until_done(job, bridge)
        elif exec_kind == "traffic":
            duration = float(params.get("duration_sec") or 10.0)
            bridge.eval(
                "stage2_traffic_live_start $::stage2_ports",
                timeout_s=60, start_if_needed=False,
            )
            sanity["traffic_sent"] = True
            _sleep_duration_cancellable(job, bridge, duration, sanity)
        if job.cancelled:
            return []
        if exec_kind == "sequencer":
            # Same reason as benchmarks above: avoid tclsqlite3_64.dll REAL corruption.
            db_path = live_results.find_summary_db(cwd)
            if db_path is not None:
                return live_results.collect_native_rows(db_path, params)
        rows_json = bridge.eval(
            f"stage2_native_live_collect {literal(params)} $::stage2_ports",
            timeout_s=60, start_if_needed=False,
        )
        return json.loads(rows_json)

    _append_log(log, f"unhandled live execution method {method}")
    return []


def _release_live_session(
    bridge: TclBridge, chassis: str, ports: list[str], sanity: dict, log: Path,
) -> Exception | None:
    """Only the original session can stop and release its reserved ports."""
    sanity.update(stopped_observed=False, ports_released=False)
    try:
        cleanup = json.loads(bridge.eval(
            "set _p [expr {[info exists ::stage2_ports] ? $::stage2_ports : {}}]; "
            f"set _s [stage2_live_stop $_p {literal(ports)}]; "
            f"set _r [stage2_live_release {literal(chassis)} {literal(ports)} $_p]; "
            "stage2_json_obj [list stop $_s release $_r]",
            timeout_s=95, start_if_needed=False,
        ))
        stop_info = cleanup.get("stop", {})
        rel_info = cleanup.get("release", {})
        sanity["stop_receipt"] = stop_info
        sanity["release_receipt"] = rel_info
        sanity["stopped_observed"] = (
            stop_info.get("stopped_observed") is True and not stop_info.get("errors")
        )
        sanity["ports_released"] = (
            rel_info.get("ports_released") is True and not rel_info.get("errors")
        )
        if rel_info.get("errors"):
            _append_log(log, f"live release errors: {rel_info['errors']}")
    except Exception as exc:
        sanity["cleanup_error"] = _failure_text(exc)
        _append_log(log, f"graceful live stop/release failed: {exc}")
    errors = []
    if not sanity["stopped_observed"]:
        detail = sanity.get("cleanup_error") or sanity.get("stop_receipt", {})
        errors.append(f"Live stop not confirmed for {ports}: {detail}")
    if not sanity["ports_released"]:
        detail = sanity.get("cleanup_error") or sanity.get("release_receipt", {})
        errors.append(f"Port release not confirmed for {ports}: {detail}")
    return RuntimeError(" ".join(errors)) if errors else None


def _inspect_failed_open(
    bridge: TclBridge, chassis: str, ports: list[str], sanity: dict, failure: Exception,
) -> None:
    """A partial connect does not prove ownership. Only re-read availability."""
    message = _failure_text(failure).removeprefix("ERROR: ")
    if message.startswith("STC_NOT_RESERVED:"):
        sanity.update(reservation_attempted=False, reservation_state="not_reserved",
                      stopped_observed=None, ports_released=None)
        return
    sanity.update(reservation_attempted=None, reservation_state="unconfirmed",
                  stopped_observed=False, ports_released=False)
    if message.startswith("STC_OPEN_FAILED:"):
        sanity["reservation_attempted"] = True
        try:
            waited = bridge.eval(
                f"stage2_probe_chassis {literal(chassis)} {literal(ports)} released",
                timeout_s=80, start_if_needed=False,
            )
            sanity.update(reservation_state="idle_after_failed_open",
                          post_failure_idle_wait_sec=int(waited),
                          stopped_observed=None, ports_released=None)
        except Exception as exc:
            sanity["post_failure_check_error"] = _failure_text(exc)


def _execute(
    run_id: str,
    folder: Path,
    job: Job,
    method: str,
    chassis: str,
    params: dict,
    mode: str,
    profile: dict | None = None,
    lab: str = "",
    *,
    include_charts: bool = True,
    save_raw_results: bool = True,
) -> dict:
    effective_profile = deepcopy(profile) if profile is not None else None
    log = folder / "run.log"
    xml = folder / "config.xml"
    # Only publish the final XML after native SaveAsXml reports completion.
    pending = folder / "pending.xml"
    result = {"run_id": run_id, "mode": mode, "method": method, "verdict": "NOT_EVALUATED",
              "rows": [], "sanity": {"traffic_sent": False}, "directory": str(folder)}
    bridge = None
    scratch = None
    cwd = None
    verified = False
    session_opened = False
    live_open_attempted = False
    rows: list[dict] = []
    failure: Exception | None = None
    rel_err: Exception | None = None
    live_bench = mode == "live" and method in {"rfc2544", "rfc2889"}
    try:
        # Registration order is FIFO. A stopped job can finalize without taking the vendor slot.
        with _changed:
            _changed.wait_for(lambda: job.cancelled or next(iter(_jobs)) == run_id)
            if job.cancelled:
                raise InterruptedError()
            job.phase = "running"
            job.stage = "initialize"
        runtime = discover_runtime()
        scratch = tempfile.TemporaryDirectory(dir=work_root(RUNS.parent), prefix="tc-")
        cwd = Path(scratch.name)
        uses_stak = method == "methodology" or params.get("kind") == "ospf_fib_search"
        profile_dir = Path(_methodology_profile().name) if uses_stak else cwd
        env = runtime.environment(profile_dir)
        # MCP stdio omits COMSPEC. STAK checks system(NULL) before installing
        # its bundled Python environment in the private service profile.
        if (uses_stak or method == "convergence") and os.name == "nt" and not env.get("COMSPEC"):
            env["COMSPEC"] = str(Path(os.environ["SYSTEMROOT"]) / "System32" / "cmd.exe")
        env["STC_DEFER_PACKAGE_LOAD"] = "1"
        bridge = TclBridge(str(runtime.tclsh), str(runtime.app), env=env,
                           cwd=cwd, log_path=log, boot_timeout=30)
        with _lock:
            if job.cancelled:
                raise InterruptedError()
            job.bridge = bridge
        bridge.start()
        modules = [VENDOR / "session.tcl", VENDOR / (SCRIPTS[method] + ".tcl")]
        if (method == "fib" or (mode == "live" and method == "native")
                or (method == "rfc2544" and params.get("hosts"))):
            modules.insert(1, VENDOR / "traffic.tcl")
        script = [f"lappend auto_path {literal(p.as_posix())}" for p in runtime.lib_paths]
        script += [f"source {literal(p.as_posix())}" for p in modules]
        native_readback = ""
        arguments = params
        if method == "native" and "steps" in params:
            native_readback = " " + literal(cwd.as_posix())
        elif method == "fib" and params.get("kind") == "ospf_fib_search":
            native_readback = " " + literal(json.dumps(judgment(params["route_count"])))
        elif method == "methodology":
            case_file = folder / "methodology.json"
            save_json(case_file, methodology.test_case(params))
            result["test_case_json"] = str(case_file)
            arguments = {"methodology": params["methodology"]}
            if not str(case_file).isascii():
                case_file = Path(shutil.copyfile(case_file, cwd / case_file.name))
            native_readback = " " + literal(case_file.as_posix())

        if mode == "offline":
            script += [
                f"set ports [stage2_open {literal(chassis)} {literal(session_ports(params))}]",
                f"puts [stage2_{method} {literal(arguments)} "
                f"{'$ports' if params['ports'] else '{}'}{native_readback}]",
                f"stage2_save {literal(pending.as_posix())}",
            ]
            receipt = bridge.eval("\n".join(script), timeout_s=240, start_if_needed=False)
            _append_log(log, receipt)
            result["sanity"] = _verify_export(method, pending, params, cwd)
            verified = True
        else:
            if job.cancelled:
                raise InterruptedError()
            peers = (effective_profile or {}).get("expected_peers", {})
            # HLT 5.18's routing wizard can return no ingressRouter on attached
            # ports. Build its topology on the same, as yet unbound, handles.
            deferred = method == "convergence"
            connect_mode = "offline" if deferred else "live"
            open_script = script + [
                f"set ::stage2_ports [stage2_open {literal(chassis)} "
                f"{literal(params['ports'])} {connect_mode} {literal(peers)}]",
            ]
            if deferred:
                open_script.append("set ::stage2_mode live")
            live_open_attempted = not deferred
            job.stage = "open"
            open_out = bridge.eval("\n".join(open_script), timeout_s=120, start_if_needed=False)
            _append_log(log, open_out)
            session_opened = not deferred
            if job.cancelled:
                raise InterruptedError()
            job.stage = "configure"
            cfg_script = [
                f"puts [stage2_{method} {literal(arguments)} $::stage2_ports{native_readback}]",
                f"stage2_save {literal(pending.as_posix())}",
            ]
            receipt = bridge.eval("\n".join(cfg_script), timeout_s=240, start_if_needed=False)
            _append_log(log, receipt)
            job.stage = "verify_xml"
            result["sanity"] = _verify_export(method, pending, params, cwd, live=True)
            verified = True
            if effective_profile is not None:
                result["sanity"]["wiring"] = build_wiring_summary(effective_profile, method, params)
            if job.cancelled:
                raise InterruptedError()
            pending.replace(xml)
            result["xml"] = str(xml)
            if deferred:
                # Only attach verified port bindings. Repeat the availability and
                # peer check immediately before AttachPorts -RevokeOwner FALSE.
                bridge.eval(
                    f"stage2_convergence_pre_attach {literal(chassis)} "
                    f"{literal(params['ports'])} {literal(peers)}",
                    timeout_s=120, start_if_needed=False,
                )
                if job.cancelled:
                    raise InterruptedError()
                live_open_attempted = session_opened = True
            rows = _run_live_execution(
                bridge, job, method, params, result["sanity"], log,
                profile=effective_profile, cwd=cwd,
            )
    except Exception as exc:
        failure = exc
    finally:
        execution_failure = failure
        if session_opened:
            with _lock:
                job.phase = "cleanup"
                job.details.pop("generator_states", None)
            rel_err = _release_live_session(bridge, chassis, params["ports"], result["sanity"], log)
            result["sanity"].update(reservation_attempted=True, reservation_state=(
                "released" if result["sanity"].get("ports_released") else "unconfirmed"
            ))
        elif live_open_attempted and failure is not None:
            sanity = result["sanity"]
            _inspect_failed_open(bridge, chassis, params["ports"], sanity, failure)
            if sanity["reservation_state"] == "not_reserved":
                live_open_attempted = False
                job.stage = "preflight"
            elif sanity["reservation_state"] == "unconfirmed":
                rel_err = RuntimeError(
                    "Port reservation and release unconfirmed after failed open."
                )
        if rel_err is not None:
            if failure is not None and not isinstance(failure, InterruptedError):
                rel_err = RuntimeError(f"{_failure_text(failure)}. {rel_err}")
            failure = rel_err
        try:
            if bridge:
                bridge.close()
        except Exception as exc:
            if failure is None:
                failure = exc
        if live_bench:
            _refresh_loads(job, cwd, method, params)
            if any((r.get(k) or 0) > 0 for r in (job.load_rows or rows)
                   for k in ("tx_frames", "tx_sig_frames", "tx_pps", "tx_l1_bps")):
                result["sanity"]["traffic_sent"] = True
        if mode == "live" and save_raw_results and (live_bench or not job.cancelled):
            _preserve_raw_db(cwd, folder, result, log)
        if scratch is not None:
            _clean_scratch(scratch, log)
        with _lock:
            job.phase = "finalizing"
            if job.cancelled:
                result.update(state="stopped", cancelled=True, rows=rows)
                if mode == "live" and not live_open_attempted:
                    result["state"] = "cancelled"
                if verified:
                    result["params"] = params
                if rel_err is not None:
                    result.update(state="error", error=_failure_text(rel_err))
            elif verified:
                if rows:
                    result["rows"] = rows
                if failure is None:
                    if mode == "offline":
                        try:
                            pending.replace(xml)
                        except OSError as exc:
                            failure = exc
                        else:
                            result.update(state="exported", xml=str(xml), params=params)
                    else:
                        try:
                            verdict, verdict_details = evaluate_verdict(method, params, rows)
                        except Exception as exc:
                            failure = exc
                            result.update(xml=str(xml), params=params)
                        else:
                            result.update(
                                state="completed",
                                verdict=verdict,
                                verdict_details=verdict_details,
                                rows=rows,
                                xml=str(xml),
                                params=params,
                            )
                else:
                    result["params"] = params
                    if mode == "live" and xml.is_file():
                        result["xml"] = str(xml)
            if failure is not None and not job.cancelled:
                result.update(state="error", error=_failure_text(failure))
        if live_bench:
            result["elapsed_sec"] = round(time.monotonic() - job.submitted, 1)
            if "progress" in job.details:
                result["progress"] = job.details["progress"]
            if result["state"] != "completed":
                _record_interruption(job, result, execution_failure or failure,
                                     rel_err is not None and session_opened,
                                     folder, log, save_raw_results)
        if failure is not None:
            _append_log(log, _failure_text(failure))
        _settle_pending(pending, result, job, log)
        if method == "rfc2544" and result["state"] == "completed":
            analysis = live_results.rfc2544_analysis(params, rows)
            if analysis:
                result["rate_analysis"] = analysis
        if mode == "live" and save_raw_results and rows and not job.cancelled:
            try:
                csv_rows = rows
                if analysis := result.get("rate_analysis"):
                    csv_rows = [
                        {**row, **derived, "duration_sec": analysis["duration_sec"],
                         "trials": analysis["trials"],
                         "short_duration": "short_duration" in analysis["warnings"]}
                        for row, derived in zip(rows, analysis["derived"], strict=True)
                    ]
                csv_path = _export_csv(folder / "results.csv", csv_rows)
                if csv_path is not None:
                    result["csv"] = str(csv_path)
            except Exception as exc:
                _append_log(log, f"could not write results.csv: {exc}")
        if result.get("state") in {"exported", "completed", "stopped"} and result.get("xml"):
            try:
                case_rec = build_case_record(result, lab_profile=effective_profile, lab=lab)
                if include_charts and rows:
                    try:
                        chart_bytes = render_results_png(case_rec)
                        if chart_bytes:
                            chart_path = folder / "result_chart.png"
                            chart_path.write_bytes(chart_bytes)
                            result["result_chart"] = str(chart_path)
                    except Exception as exc:
                        _append_log(log, f"could not write result_chart.png: {exc}")
                docx_path = write_cases_docx(
                    folder / "testcase.docx",
                    [case_rec],
                    include_charts=include_charts,
                )
                result["docx"] = str(docx_path)
            except Exception as exc:
                _append_log(log, f"could not write testcase.docx: {exc}")
        _save_results(folder / "results.json", result, log)
    return result


def export_docx_bundle(
    cases: list[dict],
    title: str | None = None,
    filename: str | None = None,
    *,
    include_charts: bool = True,
) -> dict:
    """Merge 1..N verified run receipts into one Word .docx test case / report file."""
    if not cases:
        raise ValueError("At least one run_id is required to export a .docx report.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_name = sanitize_docx_filename(filename) if filename is not None else (
        f"report-{stamp}-{uuid4().hex[:6]}.docx"
    )
    reports_dir = (RUNS.parent / "reports").resolve()
    out_path = (reports_dir / out_name).resolve()
    if out_path.parent != reports_dir:
        raise ValueError("filename must resolve inside output/reports")
    all_labs = labs()
    records: list[dict] = []
    run_ids: list[str] = []
    for item in cases:
        run_id = item["run_id"]
        receipt = status(run_id)
        if (
            receipt.get("state") not in {"exported", "completed", "stopped"}
            or not receipt.get("xml")
        ):
            raise ValueError(
                f"Run {run_id!r} cannot be added to .docx report "
                f"(state={receipt.get('state')!r}, xml={receipt.get('xml')!r})."
            )
        folder = RUNS / run_id
        params_path = folder / "params.json"
        if not params_path.is_file():
            raise ValueError(f"Run {run_id!r} is missing params.json metadata.")
        manifest = json.loads(params_path.read_text(encoding="utf-8"))
        lab_name = manifest.get("lab") or "offline-demo"
        case_params = receipt.get("params") or manifest.get("params") or {}
        case_mode = receipt.get("mode") or manifest.get("mode") or "offline"
        case_profile = deepcopy(all_labs.get(lab_name)) if lab_name in all_labs else None
        if case_profile is None and case_mode == "live" and "." in lab_name:
            case_profile = {
                "chassis": lab_name,
                "ports": list(case_params.get("ports") or []),
                "port_speed_bps": dict.fromkeys(case_params.get("ports") or []),
                "mode": case_mode,
            }
        detected = (receipt.get("sanity") or {}).get("detected_port_speed_bps") or {}
        if case_profile is not None and detected:
            speeds = dict(case_profile.get("port_speed_bps") or {})
            for port, bps in detected.items():
                if bps is not None:
                    speeds[port] = bps
            case_profile["port_speed_bps"] = speeds
        enriched = {
            **receipt,
            "method": receipt.get("method") or manifest.get("method"),
            "params": case_params,
            "lab": lab_name,
        }
        records.append(build_case_record(
            enriched, lab_profile=case_profile, override=item, lab=lab_name,
        ))
        run_ids.append(run_id)

    write_cases_docx(out_path, records, title=title, include_charts=include_charts)
    return {
        "action": "export_docx",
        "state": "exported",
        "docx": str(out_path),
        "case_count": len(records),
        "run_ids": run_ids,
    }
