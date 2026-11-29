"""Check real exports and ensure mismatches prevent an offline run from publishing XML."""

import json
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from spirent_mcp import benchmark_xml, runs, traffic_xml
from spirent_mcp.bench_models import RFC2544, RFC2889
from spirent_mcp.traffic_models import Traffic


@pytest.fixture
def stage2_throughput() -> dict:
    return RFC2544(
        ports=["1/1", "1/2"], test_type="throughput", frame_sizes=[128, 512],
        search={"min_pct": 10, "start_pct": 50, "max_pct": 90},
        stream={
            "src_mac": "02:00:00:00:01:01", "dst_mac": "02:00:00:00:01:02",
            "src_ip": "192.0.2.11", "dst_ip": "192.0.2.22", "vlan_id": 120, "vlan_pcp": 3,
        },
    ).model_dump(mode="json", exclude_none=True)


def test_stage1_throughput_matches_export(docs):
    params = RFC2544(
        ports=["1/1", "1/2"], test_type="throughput", frame_sizes=[64, 512],
        search={"min_pct": 10, "start_pct": 50, "max_pct": 90},
    ).model_dump(mode="json", exclude_none=True)
    assert benchmark_xml.check_export(
        docs / "offline-5.18" / "RFC2544-throughput.xml", params,
    ) == ["1/1 -> 1/2"]


@pytest.mark.parametrize(
    ("xpath", "attribute", "value", "error"),
    [
        (".//Rfc2544ThroughputCommand/Rfc2544ThroughputConfig",
         "RateInitial", "51", "RateInitial"),
        (".//Rfc2544ThroughputCommand/Rfc2544ThroughputConfig",
         "AcceptableFrameLoss", "1", "AcceptableFrameLoss"),
        (".//Rfc2544ThroughputSequencerGroupCommand//BenchmarkIterateFrameSizeCommand",
         "CustomFrameSizeList", "64 128", "CustomFrameSizeList"),
        (".//BenchmarkIterateTrialCommand", "NumTrials", "2", "NumTrials"),
        (".//BenchmarkThroughputLoadSizeCommand", "InitalRate", "51", "InitalRate"),
        (".//SetDurationCommand", "DurationSeconds", "61", "DurationSeconds"),
        (".//StreamBlock/Relation[@type='ExpectedRx']", "target", "999", "stream destination"),
        (".//StreamBlock", "FrameConfig", None, "VLAN ID"),
    ],
)
def test_stage2_throughput_detects_xml_drift(
    docs, tmp_path, stage2_throughput, xpath, attribute, value, error,
):
    original = docs / "stage2" / "2544-vlan-ipv4.xml"
    benchmark_xml.check_export(original, stage2_throughput)
    root = ET.fromstring(original.read_bytes().decode("gbk"))
    element = root.find(xpath)
    if attribute == "FrameConfig":
        frame = ET.fromstring(element.attrib[attribute])
        frame.find(".//vlans/Vlan/id").text = "121"
        value = ET.tostring(frame, encoding="unicode")
    element.set(attribute, value)
    changed = tmp_path / "changed.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match=error):
        benchmark_xml.check_export(changed, stage2_throughput)


def test_stage2_detached_writer_does_not_count_as_monitor_binding(docs):
    original = docs / "stage2" / "2889-monitor.xml"
    params = RFC2889(
        ports=["1/1", "1/2", "1/3"], test_type="addr_caching",
    ).model_dump(mode="json", exclude_none=True)
    with pytest.raises(ValueError, match="executable results command monitor port"):
        benchmark_xml.check_export(original, params)


def test_address_learning_exports_executable_monitor_writer(docs, tmp_path):
    original = docs / "pre-stage5" / "rfc2889-learning-monitor.xml"
    params = RFC2889(
        ports=["1/1", "1/2", "1/3"], monitor_port="1/3",
        test_type="addr_learning", frame_sizes=[128, 256, 512], trials=2,
        learning_rate={"mac_count": 1000, "min_fps": 50, "initial_fps": 60, "max_fps": 500},
    ).model_dump(mode="json", exclude_none=True)
    assert benchmark_xml.check_export(original, params) == ["1/1 -> 1/2"]
    root = benchmark_xml.xml_root(original)
    (writer,) = root.findall(".//BenchmarkRfc2889ResultsWriteIterationCommand")
    writer.set("MonitorPortList", "")
    changed = tmp_path / "missing-monitor.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match="executable results command monitor port"):
        benchmark_xml.check_export(changed, params)


def test_benchmark_frame_step_must_be_reachable(docs, tmp_path, stage2_throughput):
    root = benchmark_xml.xml_root(docs / "stage2" / "2544-vlan-ipv4.xml")
    loop = root.find(".//SequencerLoopCommand[BenchmarkIterateFrameSizeCommand]")
    frame_id = loop.find("BenchmarkIterateFrameSizeCommand").attrib["id"]
    loop.set("CommandList", " ".join(
        step for step in loop.attrib["CommandList"].split() if step != frame_id
    ))
    changed = tmp_path / "detached-frame-step.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match="executable BenchmarkIterateFrameSizeCommand count"):
        benchmark_xml.check_export(changed, stage2_throughput)


def test_benchmark_writer_must_run_inside_measurement_loop(docs, tmp_path, stage2_throughput):
    root = benchmark_xml.xml_root(docs / "stage2" / "2544-vlan-ipv4.xml")
    group = root.find(".//Rfc2544ThroughputSequencerGroupCommand")
    loop = group.find(".//SequencerLoopCommand[BenchmarkRfc2544ResultsWriteIterationCommand]")
    writer = loop.find("BenchmarkRfc2544ResultsWriteIterationCommand")
    writer_id = writer.attrib["id"]
    loop.set("CommandList", " ".join(
        step for step in loop.attrib["CommandList"].split() if step != writer_id
    ))
    loop.remove(writer)
    group.append(writer)
    commands = group.attrib["CommandList"].split()
    commands.insert(-1, writer_id)
    group.set("CommandList", " ".join(commands))
    changed = tmp_path / "moved-results-writer.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match="results writer enclosing loop"):
        benchmark_xml.check_export(changed, stage2_throughput)


@pytest.fixture
def vendor_bridge(monkeypatch, tmp_path) -> Mock:
    bridge = Mock(spec=runs.TclBridge)
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    runtime = Mock(lib_paths=(), environment=lambda _: {})
    monkeypatch.setattr(runs, "discover_runtime", lambda: runtime)
    monkeypatch.setattr(runs, "TclBridge", Mock(return_value=bridge))
    return bridge


@pytest.mark.parametrize("mutation", ["receive-port", "executable-load"])
def test_native_broadcast_checks_all_receivers_and_executable_rate(docs, tmp_path, mutation):
    params = {"ports": ["1/4", "1/2", "1/1", "1/3"], "frame_sizes": [128, 512], "duration_sec": 17,
              "min_pct": 9, "initial_pct": 41, "max_pct": 83}
    original = docs / "pre-stage5" / "native-2889-broadcast.xml"
    assert benchmark_xml.check_broadcast_export(original, params) == [
        "1/4 -> 1/2", "1/4 -> 1/1", "1/4 -> 1/3",
    ]
    root = benchmark_xml.xml_root(original)
    if mutation == "receive-port":
        stream = root.find("./Project/Port/StreamBlock")
        stream.remove(stream.find("Relation[@type='ExpectedRx']"))
        expected_error = "stream RX ports"
    else:
        root.find("./Sequencer//BenchmarkThroughputLoadSizeCommand").set("InitalRate", "10")
        expected_error = "InitalRate"
    changed = tmp_path / "broadcast.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match=expected_error):
        benchmark_xml.check_broadcast_export(changed, params)


def test_run_reports_verified_benchmark_paths(vendor_bridge, docs, stage2_throughput):
    original = docs / "stage2" / "2544-vlan-ipv4.xml"

    def save_vendor_export(*_, **__):
        (manifest,) = runs.RUNS.glob("*/params.json")
        manifest.with_name("pending.xml").write_bytes(original.read_bytes())
        return "SaveAsXml COMPLETED"

    vendor_bridge.eval.side_effect = save_vendor_export
    result = runs.run("rfc2544", "offline-demo", stage2_throughput, "offline")

    assert result["state"] == "exported"
    assert result["sanity"] == {
        "traffic_sent": False, "xml_fields_verified": True, "traffic_paths": ["1/1 -> 1/2"],
    }
    assert runs.status(result["run_id"]) == result


@pytest.mark.parametrize("bad_rx", [False, True], ids=["matching-xml", "wrong-rx-port"])
def test_run_publishes_only_verified_vendor_xml(vendor_bridge, docs, vlan_broadcast, bad_rx):
    params = Traffic.model_validate(vlan_broadcast).model_dump(mode="json", exclude_none=True)
    original = docs / "stage2" / "vlan-broadcast.xml"

    def save_vendor_export(script, **_):
        assert "stage2_traffic" in script
        (pending,) = runs.RUNS.glob("*/params.json")
        destination = pending.with_name("pending.xml")
        assert destination.as_posix() in script
        if bad_rx:
            root = ET.fromstring(original.read_bytes().decode("gbk"))
            root.find(".//StreamBlock/Relation[@type='ExpectedRx']").set("target", "999")
            ET.ElementTree(root).write(destination, encoding="utf-8", xml_declaration=True)
        else:
            destination.write_bytes(original.read_bytes())
        return "SaveAsXml COMPLETED"

    vendor_bridge.eval.side_effect = save_vendor_export
    result = runs.run("traffic", "offline-demo", params, "offline")
    folder = Path(result["directory"])
    vendor_bridge.close.assert_called_once_with()
    assert runs.status(result["run_id"]) == result
    assert runs.status()["active_in_this_service"] == []
    assert not (folder / "pending.xml").exists()
    assert result["verdict"] == "NOT_EVALUATED"
    assert result["rows"] == []
    assert result["sanity"]["traffic_sent"] is False
    assert json.loads((folder / "params.json").read_text(encoding="utf-8"))["params"] == params
    assert "SaveAsXml COMPLETED" in (folder / "run.log").read_text(encoding="utf-8")
    if bad_rx:
        assert result["state"] == "error"
        assert "ExpectedRx port IDs" in result["error"]
        assert not (folder / "config.xml").exists()
    else:
        assert result["state"] == "exported"
        assert result["sanity"]["xml_fields_verified"] is True
        assert Path(result["xml"]).read_bytes() == original.read_bytes()
        traffic_xml.check_export(result["xml"], params)


def test_stop_queued_export_and_panic_running_export(vendor_bridge, docs, vlan_broadcast):
    params = Traffic.model_validate(vlan_broadcast).model_dump(mode="json", exclude_none=True)
    original = docs / "stage2" / "vlan-broadcast.xml"
    writing = threading.Event()
    release = threading.Event()

    def save_vendor_export(*_, **__):
        (manifest,) = runs.RUNS.glob("*/params.json")
        manifest.with_name("pending.xml").write_bytes(original.read_bytes())
        writing.set()
        assert release.wait(timeout=10), "run did not receive an interrupt"
        return "SaveAsXml COMPLETED"

    vendor_bridge.eval.side_effect = save_vendor_export
    vendor_bridge.interrupt.side_effect = release.set
    with ThreadPoolExecutor(max_workers=2) as threads:
        try:
            running = threads.submit(runs.run, "traffic", "offline-demo", params, "offline")
            assert writing.wait(timeout=5)
            (running_id,) = runs.status()["active_in_this_service"]
            assert runs.status(running_id)["state"] == "running"
            queued_params = dict(params, ports=list(reversed(params["ports"])))
            queued = threads.submit(runs.run, "traffic", "offline-demo", queued_params, "offline")
            deadline = time.monotonic() + 5
            queued_ids = set()
            while not queued_ids and time.monotonic() < deadline:
                queued_ids = set(runs.status()["active_in_this_service"]) - {running_id}
                time.sleep(0.01)
            assert len(queued_ids) == 1
            (queued_id,) = queued_ids
            assert runs.status(queued_id)["state"] == "queued"
            queued_receipt = runs.stop(queued_id)
            assert queued_receipt == queued.result(timeout=5)
            assert queued_receipt["state"] == "stopped"
            vendor_bridge.interrupt.assert_not_called()
            active_receipt = runs.panic()["runs"][0]
            assert active_receipt == running.result(timeout=5)
            assert active_receipt["state"] == "stopped"
        finally:
            release.set()

    vendor_bridge.eval.assert_called_once()
    vendor_bridge.close.assert_called_once()
    assert not list(runs.RUNS.glob("*/*.xml"))
    assert runs.status()["active_in_this_service"] == []

@pytest.mark.parametrize("stop_shared", [False, True], ids=["error", "stop"])
def test_inflight_duplicates_share_one_run(
    vendor_bridge, monkeypatch, stop_shared,
):
    entered = threading.Event()
    release = threading.Event()
    joined = threading.Event()
    params = {"ports": ["1/1", "1/2"], "duration_sec": 30}

    def vendor_error(*_, **__):
        entered.set()
        assert release.wait(timeout=5)
        raise OSError("vendor failure")

    vendor_bridge.eval.side_effect = vendor_error
    vendor_bridge.interrupt.side_effect = release.set
    with ThreadPoolExecutor(max_workers=2) as threads:
        try:
            owner = threads.submit(runs.run, "traffic", "offline-demo", params, "offline")
            assert entered.wait(timeout=5)
            (run_id,) = runs.status()["active_in_this_service"]
            receipt = runs._jobs[run_id].receipt
            original_result = receipt.result

            def await_shared_result():
                joined.set()
                return original_result()

            monkeypatch.setattr(receipt, "result", await_shared_result)
            reordered = dict(reversed(tuple(params.items())))
            duplicate = threads.submit(runs.run, "traffic", "offline-demo", reordered, "offline")
            assert joined.wait(timeout=5)
            assert runs.status()["active_in_this_service"] == [run_id]
            if stop_shared:
                assert runs.stop(run_id)["state"] == "stopped"
            release.set()
            result = owner.result(timeout=5)
            assert result == duplicate.result(timeout=5)
            assert result["state"] == ("stopped" if stop_shared else "error")
        finally:
            release.set()

    vendor_bridge.eval.assert_called_once()
    assert len(list(runs.RUNS.glob("*/params.json"))) == 1
    assert runs.status()["active_in_this_service"] == []
    later = runs.run("traffic", "offline-demo", params, "offline")
    assert later["run_id"] != run_id
    assert vendor_bridge.eval.call_count == 2


def test_distinct_runs_start_in_fifo_order(vendor_bridge):
    entered = threading.Event()
    release = threading.Event()
    started = []

    def vendor_error(*_, **__):
        active = runs.status()["active_in_this_service"]
        (run_id,) = [key for key in active if runs.status(key)["state"] == "running"]
        started.append(run_id)
        if len(started) == 1:
            entered.set()
            assert release.wait(timeout=5)
        raise OSError("vendor failure releases the slot")

    vendor_bridge.eval.side_effect = vendor_error
    with ThreadPoolExecutor(max_workers=3) as threads:
        try:
            exports = []
            for index, port in enumerate(["1/1", "1/2", "1/3"], start=1):
                exports.append(threads.submit(
                    runs.run, "traffic", "offline-demo", {"ports": [port]}, "offline",
                ))
                deadline = time.monotonic() + 5
                while len(runs.status()["active_in_this_service"]) < index:
                    assert time.monotonic() < deadline, "run did not enter the queue"
                    time.sleep(0.01)
            assert entered.wait(timeout=5)
            registered = runs.status()["active_in_this_service"]
            assert [runs.status(run_id)["state"] for run_id in registered] == [
                "running", "queued", "queued",
            ]
            release.set()
            receipts = [export.result(timeout=5) for export in exports]
        finally:
            release.set()

    assert [receipt["run_id"] for receipt in receipts] == registered == started
    assert all(receipt["state"] == "error" for receipt in receipts)
