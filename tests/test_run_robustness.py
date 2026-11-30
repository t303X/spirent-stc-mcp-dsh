"""Offline run robustness: pending XML settlement, receipt persistence, duplicate joins."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest

from spirent_mcp import runs
from spirent_mcp.bridge.tcl_bridge import TclBridge
from spirent_mcp.traffic_models import Traffic

RUN_ID = "20260101T000000Z-0123456789ab"


@pytest.fixture(autouse=True)
def isolated_runs(monkeypatch, tmp_path):
    """Keep the module-level job registry and run root out of every other test."""
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    with runs._lock:
        runs._jobs.clear()
        runs._inflight.clear()
    yield
    with runs._lock:
        runs._jobs.clear()
        runs._inflight.clear()


@pytest.fixture
def vendor_bridge(monkeypatch) -> Mock:
    bridge = Mock(spec=TclBridge)
    runtime = Mock(lib_paths=(), environment=lambda _: {})
    monkeypatch.setattr(runs, "discover_runtime", lambda: runtime)
    monkeypatch.setattr(runs, "TclBridge", Mock(return_value=bridge))
    return bridge


@pytest.fixture
def traffic_params(vlan_broadcast) -> dict:
    return Traffic.model_validate(vlan_broadcast).model_dump(mode="json", exclude_none=True)


def _manifest_key(method: str, lab: str, params: dict, mode: str = "offline") -> str:
    chassis = runs.validate_lab(lab, params["ports"])
    manifest = dict(method=method, lab=lab, mode=mode, params=deepcopy(params))
    return json.dumps([chassis, manifest], sort_keys=True)


def _publish_pending(bridge: Mock, source: Path) -> None:
    def save_vendor_export(*_args, **_kwargs):
        (manifest,) = runs.RUNS.glob("*/params.json")
        manifest.with_name("pending.xml").write_bytes(source.read_bytes())
        return "SaveAsXml COMPLETED"

    bridge.eval.side_effect = save_vendor_export


def test_verify_failure_keeps_pending_xml_and_reports_it(
    vendor_bridge, monkeypatch, traffic_params,
):
    def save_pending(*_args, **_kwargs):
        (manifest,) = runs.RUNS.glob("*/params.json")
        manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
        return "SaveAsXml COMPLETED"

    vendor_bridge.eval.side_effect = save_pending
    monkeypatch.setattr(
        runs, "_verify_export", Mock(side_effect=ValueError("simulated xml drift")),
    )
    result = runs.run("traffic", "offline-demo", traffic_params, "offline")
    folder = Path(result["directory"])
    assert result["state"] == "error"
    assert "simulated xml drift" in result["error"]
    assert result["failed_xml"] == "pending.failed.xml"
    assert (folder / "pending.failed.xml").read_bytes() == b"<StcSystem/>"
    assert not (folder / "pending.xml").exists()
    assert not (folder / "config.xml").exists()
    assert runs.status(result["run_id"]) == result


def test_cancelled_job_drops_pending_instead_of_keeping_failed_xml(
    vendor_bridge, traffic_params,
):
    def save_pending_and_cancel(*_args, **_kwargs):
        (manifest,) = runs.RUNS.glob("*/params.json")
        manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
        (run_id,) = runs.status()["active_in_this_service"]
        with runs._lock:
            runs._jobs[run_id].cancelled = True
        return "SaveAsXml COMPLETED"

    vendor_bridge.eval.side_effect = save_pending_and_cancel
    result = runs.run("traffic", "offline-demo", traffic_params, "offline")
    folder = Path(result["directory"])
    assert result["state"] == "stopped"
    assert "failed_xml" not in result
    assert not list(folder.glob("*.xml"))
    assert runs.status(result["run_id"]) == result


def test_transient_results_write_failure_is_retried(
    vendor_bridge, docs, traffic_params, monkeypatch,
):
    _publish_pending(vendor_bridge, docs / "stage2" / "vlan-broadcast.xml")
    real_save = runs.save_json
    attempts = {"results": 0}

    def flaky_save(path, data):
        if path.name == "results.json":
            attempts["results"] += 1
            if attempts["results"] == 1:
                raise OSError(28, "No space left on device")
        real_save(path, data)

    monkeypatch.setattr(runs, "save_json", flaky_save)
    result = runs.run("traffic", "offline-demo", traffic_params, "offline")
    folder = Path(result["directory"])
    assert result["state"] == "exported"
    assert attempts["results"] == 2
    assert json.loads((folder / "results.json").read_text(encoding="utf-8")) == result


def test_missing_results_json_is_recovered_from_published_xml(
    vendor_bridge, docs, traffic_params, monkeypatch,
):
    _publish_pending(vendor_bridge, docs / "stage2" / "vlan-broadcast.xml")
    real_save = runs.save_json

    def fail_results(path, data):
        if path.name == "results.json":
            raise OSError(13, "simulated disk error")
        real_save(path, data)

    monkeypatch.setattr(runs, "save_json", fail_results)
    result = runs.run("traffic", "offline-demo", traffic_params, "offline")
    folder = Path(result["directory"])
    assert result["state"] == "exported"
    assert not (folder / "results.json").exists()
    recovered = runs.status(result["run_id"])
    assert recovered["recovered_from_disk"] is True
    assert recovered["state"] == "exported"
    assert recovered["run_id"] == result["run_id"]
    assert recovered["xml"] == str(folder / "config.xml")
    assert "results.json is missing" in recovered["note"]
    log = (folder / "run.log").read_text(encoding="utf-8")
    assert "could not write results.json after 3 attempts" in log


def test_missing_results_json_without_xml_recovers_as_error(
    vendor_bridge, traffic_params, monkeypatch,
):
    vendor_bridge.eval.side_effect = OSError("vendor failure")
    real_save = runs.save_json

    def fail_results(path, data):
        if path.name == "results.json":
            raise OSError(13, "simulated disk error")
        real_save(path, data)

    monkeypatch.setattr(runs, "save_json", fail_results)
    result = runs.run("traffic", "offline-demo", traffic_params, "offline")
    folder = Path(result["directory"])
    assert result["state"] == "error"
    assert not (folder / "results.json").exists()
    recovered = runs.status(result["run_id"])
    assert recovered["recovered_from_disk"] is True
    assert recovered["state"] == "error"
    assert "no config.xml" in recovered["note"]
    assert "xml" not in recovered


def test_duplicate_returns_owner_run_id_when_receipt_is_slow(monkeypatch):
    monkeypatch.setattr(runs, "DUPLICATE_WAIT_SECONDS", 0.1)
    params = {"ports": ["1/1", "1/2"]}
    owner = runs.Job(run_id=RUN_ID)
    runs._inflight[_manifest_key("traffic", "offline-demo", params)] = owner
    result = runs.run("traffic", "offline-demo", params, "offline")
    assert result["run_id"] == owner.run_id
    assert result["shared"] is True
    assert result["state"] == "running"
    assert result["method"] == "traffic"
    assert "poll stc_status" in result["note"]
    assert not list(runs.RUNS.glob("*/params.json"))


def test_duplicate_gets_owner_receipt_after_completion():
    params = {"ports": ["1/1", "1/2"]}
    owner_receipt = {"run_id": RUN_ID, "state": "exported", "rows": []}
    owner = runs.Job(run_id=RUN_ID)
    owner.receipt.set_result(owner_receipt)
    runs._inflight[_manifest_key("traffic", "offline-demo", params)] = owner
    result = runs.run("traffic", "offline-demo", params, "offline")
    assert result == owner_receipt
    assert result is not owner_receipt


def test_duplicate_reraises_owner_failure():
    params = {"ports": ["1/1", "1/2"]}
    owner = runs.Job(run_id=RUN_ID)
    owner.receipt.set_exception(OSError("owner failed"))
    runs._inflight[_manifest_key("traffic", "offline-demo", params)] = owner
    with pytest.raises(OSError, match="owner failed"):
        runs.run("traffic", "offline-demo", params, "offline")


def test_stop_interrupts_again_when_receipt_stays_pending(monkeypatch):
    bridge = Mock()
    job = runs.Job(bridge=bridge, phase="running", run_id=RUN_ID)
    with runs._lock:
        runs._jobs[RUN_ID] = job
    monkeypatch.setattr(runs, "wait", lambda futures, timeout: (set(), set()))
    receipt = runs.stop(RUN_ID)
    assert bridge.interrupt.call_count == 2
    assert receipt == {"run_id": RUN_ID, "state": "stopping"}
