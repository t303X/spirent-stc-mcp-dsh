"""Check real exports and ensure mismatches prevent an offline run from publishing XML."""

import json
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock
from xml.sax.saxutils import quoteattr

import pytest

from spirent_mcp import benchmark_xml, native_plan, runs, traffic_xml
from spirent_mcp.bench_models import RFC2544, RFC2889
from spirent_mcp.traffic_models import Protocol, Traffic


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
        "traffic_sent": False,
        "xml_fields_verified": True,
        "direction": "unidirectional",
        "trials": 1,
        "traffic_paths": ["1/1 -> 1/2"],
        "verified_scope": ["ports", "topology", "stream_headers", "sequencer"],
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
        assert result["sanity"] == {
            "traffic_sent": False,
            "xml_fields_verified": True,
            "traffic_paths": ["1/1 -> 1/2"],
            "verified_scope": ["ports", "l2_ethernet", "vlan"],
        }
        assert Path(result["xml"]).read_bytes() == original.read_bytes()
        assert traffic_xml.check_export(result["xml"], params) == ["1/1 -> 1/2"]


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
            active, waiting = runs.status()["active_runs"]
            assert active == runs.status(running_id) and waiting == runs.status(queued_id)
            assert active["ports"] == params["ports"] and waiting["ports"] == queued_params["ports"]
            assert waiting["state"] == "queued" and active["state"] == "running"
            assert active["lab"] == "offline-demo" and active["mode"] == "offline"
            assert active["method"] == "traffic" and "streams" not in active
            active["ports"].clear()
            assert runs.status(running_id)["ports"] == params["ports"]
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
    latest = runs.status()["recent_runs"][:2]
    assert [s["run_id"] for s in latest] == [running_id, queued_id]
    assert all(s["state"] == "stopped" and "phase" not in s for s in latest)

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

            def await_shared_result(timeout=None):
                joined.set()
                return original_result(timeout=timeout)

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


def _mock_xml_export(vendor_bridge: Mock, xml_bytes: bytes, readback_setup=None) -> None:
    def save_vendor_export(*_, **__):
        (manifest,) = [
            path for path in runs.RUNS.glob("*/params.json")
            if not path.with_name("results.json").exists()
        ]
        manifest.with_name("pending.xml").write_bytes(xml_bytes)
        if readback_setup is not None:
            readback_setup()
        return "SaveAsXml COMPLETED"

    vendor_bridge.eval.side_effect = save_vendor_export


def test_run_sanity_for_rfc2544_generated_and_rfc2889_with_monitor_and_threshold(
    vendor_bridge, docs,
):
    rfc2544_params = RFC2544(
        ports=["1/1", "1/2"], test_type="throughput", frame_sizes=[64, 512],
        search={"min_pct": 10, "start_pct": 50, "max_pct": 90},
        threshold={"metric": "throughput_pct", "comparison": "at_least", "value": 95},
    ).model_dump(mode="json", exclude_none=True)
    _mock_xml_export(vendor_bridge, (docs / "offline-5.18" / "RFC2544-throughput.xml").read_bytes())
    res_2544 = runs.run("rfc2544", "offline-demo", rfc2544_params, "offline")
    assert res_2544["state"] == "exported"
    assert res_2544["sanity"] == {
        "traffic_sent": False,
        "xml_fields_verified": True,
        "direction": "unidirectional",
        "trials": 1,
        "traffic_paths": ["1/1 -> 1/2"],
        "verified_scope": ["ports", "topology", "generated_stream_bindings", "sequencer"],
        "thresholds_in_xml": False,
    }

    rfc2889_params = RFC2889(
        ports=["1/1", "1/2", "1/3"], monitor_port="1/3",
        test_type="addr_learning", frame_sizes=[128, 256, 512], trials=2,
        learning_rate={"mac_count": 1000, "min_fps": 50, "initial_fps": 60, "max_fps": 500},
        threshold={"metric": "learning_fps", "comparison": "at_least", "value": 100},
    ).model_dump(mode="json", exclude_none=True)
    _mock_xml_export(
        vendor_bridge, (docs / "pre-stage5" / "rfc2889-learning-monitor.xml").read_bytes(),
    )
    res_2889 = runs.run("rfc2889", "offline-demo", rfc2889_params, "offline")
    assert res_2889["state"] == "exported"
    assert res_2889["sanity"] == {
        "traffic_sent": False,
        "xml_fields_verified": True,
        "direction": "unidirectional",
        "trials": 2,
        "topology": "pair",
        "traffic_paths": ["1/1 -> 1/2"],
        "verified_scope": [
            "ports", "topology", "generated_stream_bindings", "sequencer", "monitor_port",
        ],
        "thresholds_in_xml": False,
    }


def test_run_sanity_for_native_broadcast_and_rejects_extra_pdus(vendor_bridge, docs, tmp_path):
    params = {"ports": ["1/4", "1/2", "1/1", "1/3"], "frame_sizes": [128, 512], "duration_sec": 17,
              "min_pct": 9, "initial_pct": 41, "max_pct": 83}
    original = docs / "pre-stage5" / "native-2889-broadcast.xml"
    _mock_xml_export(vendor_bridge, original.read_bytes())
    result = runs.run(
        "native", "offline-demo", {"kind": "broadcast_forwarding", **params}, "offline",
    )
    assert result["state"] == "exported"
    assert result["sanity"] == {
        "traffic_sent": False,
        "xml_fields_verified": True,
        "direction": "unidirectional",
        "traffic_paths": ["1/4 -> 1/2", "1/4 -> 1/1", "1/4 -> 1/3"],
        "frame_layer": "ethernet_broadcast",
        "absent_layers": ["vlan", "l4_5tuple"],
        "verified_scope": [
            "ports", "ethernet_broadcast_mac",
            "frame_sizes", "rate_search", "sequencer",
        ],
    }
    root = benchmark_xml.xml_root(original)
    stream = root.find("./Project/Port/StreamBlock")
    frame = ET.fromstring(stream.attrib["FrameConfig"])
    ET.SubElement(frame.find("./config/pdus"), "pdu", {"pdu": "tcp:Tcp"})
    stream.set("FrameConfig", ET.tostring(frame, encoding="unicode"))
    changed = tmp_path / "unexpected-l4.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match="stream broadcast headers"):
        benchmark_xml.check_broadcast_export(changed, params)


def test_run_sanity_for_native_objects(vendor_bridge):
    plan = native_plan.Objects(kind="objects", ports=["1/1"], steps=[
        {"name": "device", "object_type": "EmulatedDevice",
         "targets": {"AffiliationPort": ["port1"]}},
    ])
    preview = native_plan.preview("offline-demo", plan)
    _, params = native_plan.claim(preview["plan_id"], True)
    xml_bytes = b'''<StcSystem id="1">
      <Project id="2">
        <Port id="3" Location="//offline-demo/1/1">
          <Relation type="AffiliationPort" source="4"/>
        </Port>
        <EmulatedDevice id="4"/>
      </Project>
    </StcSystem>'''

    def write_readback():
        scratch = next(runs.RUNS.parent.glob("tc-*"))
        (scratch / "1.xml").write_bytes(b'<EmulatedDevice id="4"/>')

    _mock_xml_export(vendor_bridge, xml_bytes, readback_setup=write_readback)
    result = runs.run("native", "offline-demo", params, "offline")
    assert result["state"] == "exported"
    assert result["sanity"] == {
        "traffic_sent": False,
        "xml_fields_verified": True,
        "verified_scope": ["ports", "native_objects", "relations_and_attributes"],
        "consumed_aliases": [],
        "created_by_perform": {},
        "unverified_args": [],
    }


def test_run_sanity_for_traffic_l3_l4_and_protocol_exports(vendor_bridge):
    traffic_params = Traffic.model_validate({
        "ports": ["1/1", "1/2"],
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 256, "rate_pps": 100,
            "mac_src": "02:00:00:00:00:01", "mac_dst": "02:00:00:00:00:02",
            "l3_protocol": "ipv6", "ipv6_src_addr": "2001:db8::1", "ipv6_dst_addr": "2001:db8::2",
            "l4_protocol": "udp", "udp_src_port": 1000, "udp_dst_port": 2000,
        }],
        "expect": {"1/2": "receive"},
        "max_loss_pct": 0.5,
    }).model_dump(mode="json", exclude_none=True)
    frame_v6 = (
        '<frame><config><pdus>'
        '<pdu pdu="ethernet:EthernetII"><srcMac>02:00:00:00:00:01</srcMac>'
        '<dstMac>02:00:00:00:00:02</dstMac><etherType>86DD</etherType></pdu>'
        '<pdu pdu="ipv6:IPv6"><sourceAddr>2001:db8::1</sourceAddr>'
        '<destAddr>2001:db8::2</destAddr></pdu>'
        '<pdu pdu="udp:Udp"><sourcePort>1000</sourcePort><destPort>2000</destPort></pdu>'
        '</pdus></config></frame>'
    )
    traffic_xml_bytes = f'''<StcSystem>
      <Port id="10" Location="//offline-demo/1/1">
        <StreamBlock id="20" FrameLengthMode="FIXED" FixedFrameLength="256"
                     FrameConfig={quoteattr(frame_v6)}>
          <Relation type="ExpectedRx" target="11"/>
          <Relation type="AffiliationStreamBlockLoadProfile" target="30"/>
        </StreamBlock>
        <StreamBlockLoadProfile id="30" LoadUnit="FRAMES_PER_SECOND" Load="100"/>
      </Port>
      <Port id="11" Location="//offline-demo/1/2"/>
    </StcSystem>'''.encode()
    _mock_xml_export(vendor_bridge, traffic_xml_bytes)
    res_traffic = runs.run("traffic", "offline-demo", traffic_params, "offline")
    assert res_traffic["state"] == "exported"
    assert res_traffic["sanity"] == {
        "traffic_sent": False,
        "xml_fields_verified": True,
        "traffic_paths": ["1/1 -> 1/2"],
        "verified_scope": ["ports", "l2_ethernet", "ipv6", "udp"],
        "thresholds_in_xml": False,
    }

    dhcp_params = Protocol.model_validate({
        "protocol": "dhcp", "ports": ["1/1"], "port": "1/1",
        "mac_addr": "02:00:00:00:00:01", "num_sessions": 4, "request_rate": 5, "release_rate": 5,
    }).model_dump(mode="json", exclude_none=True)
    dhcp_xml_bytes = b'''<StcSystem>
      <Port id="10" Location="//offline-demo/1/1">
        <Relation type="AffiliationPort" source="40"/>
        <Dhcpv4PortConfig RequestRate="5" ReleaseRate="5"/>
      </Port>
      <EmulatedDevice id="40" DeviceCount="4">
        <EthIIIf SourceMac="02:00:00:00:00:01"/>
        <Dhcpv4BlockConfig/>
      </EmulatedDevice>
    </StcSystem>'''
    _mock_xml_export(vendor_bridge, dhcp_xml_bytes)
    res_dhcp = runs.run("protocol", "offline-demo", dhcp_params, "offline")
    assert res_dhcp["state"] == "exported"
    assert res_dhcp["sanity"] == {
        "traffic_sent": False,
        "xml_fields_verified": True,
        "traffic_paths": [],
        "verified_scope": ["ports", "dhcp"],
    }

    bgp_params = Protocol.model_validate({
        "protocol": "bgp", "ports": ["1/1", "1/2"], "port": "1/1",
        "local_as": 64512, "remote_as": 64513,
        "local_ip_addr": "192.0.2.2", "remote_ip_addr": "192.0.2.1",
        "next_hop_ip": "192.0.2.1", "netmask": 24, "local_router_id": "192.0.2.2",
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 50,
            "mac_src": "02:00:00:00:00:01", "mac_dst": "02:00:00:00:00:02",
            "l3_protocol": "ipv4", "ip_src_addr": "192.0.2.2", "ip_dst_addr": "192.0.2.1",
            "l4_protocol": "tcp", "tcp_src_port": 179, "tcp_dst_port": 17900,
        }],
    }).model_dump(mode="json", exclude_none=True)
    frame_v4 = (
        '<frame><config><pdus>'
        '<pdu pdu="ethernet:EthernetII"><srcMac>02:00:00:00:00:01</srcMac>'
        '<dstMac>02:00:00:00:00:02</dstMac><etherType>0800</etherType></pdu>'
        '<pdu pdu="ipv4:IPv4"><sourceAddr>192.0.2.2</sourceAddr>'
        '<destAddr>192.0.2.1</destAddr></pdu>'
        '<pdu pdu="tcp:Tcp"><sourcePort>179</sourcePort><destPort>17900</destPort></pdu>'
        '</pdus></config></frame>'
    )
    bgp_xml_bytes = f'''<StcSystem>
      <Port id="10" Location="//offline-demo/1/1">
        <Relation type="AffiliationPort" source="40"/>
        <StreamBlock id="20" FrameLengthMode="FIXED" FixedFrameLength="128"
                     FrameConfig={quoteattr(frame_v4)}>
          <Relation type="ExpectedRx" target="11"/>
          <Relation type="AffiliationStreamBlockLoadProfile" target="30"/>
        </StreamBlock>
        <StreamBlockLoadProfile id="30" LoadUnit="FRAMES_PER_SECOND" Load="50"/>
      </Port>
      <Port id="11" Location="//offline-demo/1/2"/>
      <EmulatedDevice id="40" DeviceCount="1" RouterId="192.0.2.2">
        <Ipv4If Address="192.0.2.2" PrefixLength="24" Gateway="192.0.2.1"/>
        <BgpRouterConfig AsNum="64512" DutAsNum="64513" DutIpv4Addr="192.0.2.1" IpVersion="IPV4"/>
      </EmulatedDevice>
    </StcSystem>'''.encode()
    _mock_xml_export(vendor_bridge, bgp_xml_bytes)
    res_bgp = runs.run("protocol", "offline-demo", bgp_params, "offline")
    assert res_bgp["state"] == "exported"
    assert res_bgp["sanity"] == {
        "traffic_sent": False,
        "xml_fields_verified": True,
        "traffic_paths": ["1/1 -> 1/2"],
        "verified_scope": ["ports", "l2_ethernet", "ipv4", "tcp", "bgp"],
    }


def test_broadcast_sanity_claims_endpoints_only_when_supplied(docs):
    params = {"ports": ["1/4", "1/2", "1/1", "1/3"], "frame_sizes": [128, 512], "duration_sec": 17,
              "min_pct": 9, "initial_pct": 41, "max_pct": 83}
    paths = benchmark_xml.check_broadcast_export(
        docs / "pre-stage5" / "native-2889-broadcast.xml", params,
    )
    plain = benchmark_xml.broadcast_sanity(paths, params)
    assert plain["verified_scope"] == [
        "ports", "ethernet_broadcast_mac",
        "frame_sizes", "rate_search", "sequencer",
    ]
    assert "endpoints_mac_ipv4" not in plain["verified_scope"]

    requested = native_plan.Broadcast(kind="broadcast_forwarding", **params)
    preview = native_plan.preview("offline-demo", requested)
    _, claimed = native_plan.claim(preview["plan_id"], True)
    assert claimed["endpoints"]
    assert benchmark_xml.check_broadcast_export(
        docs / "pre-stage5" / "native-2889-broadcast.xml", claimed,
    ) == paths
    scoped = benchmark_xml.broadcast_sanity(paths, claimed)
    assert scoped["verified_scope"] == [
        "ports", "endpoints_mac_ipv4", "ethernet_broadcast_mac",
        "frame_sizes", "rate_search", "sequencer",
    ]


def test_broadcast_runs_path_with_preview_steps_clears_unverified_args(vendor_bridge, docs):
    requested = native_plan.Broadcast(
        kind="broadcast_forwarding",
        ports=["1/4", "1/2", "1/1", "1/3"],
        frame_sizes=[128, 512],
        duration_sec=17,
        min_pct=9,
        initial_pct=41,
        max_pct=83,
    )
    preview = native_plan.preview("offline-demo", requested)
    _, claimed = native_plan.claim(preview["plan_id"], True)
    original = docs / "pre-stage5" / "native-2889-broadcast.xml"
    root = benchmark_xml.xml_root(original)
    devs = root.find("Project").findall("EmulatedDevice")

    def setup_readbacks():
        scratch = next(runs.RUNS.parent.glob("tc-*"))
        for idx, st in enumerate(claimed["steps"], 1):
            if st.get("op", "create") == "create":
                (scratch / f"{idx}.consumed").write_text("", encoding="utf-8")
        for pidx, dev in enumerate(devs, 1):
            step_idx = 4 * pidx
            elem = ET.Element("EmulatedDevice", {"id": dev.attrib["id"]})
            (scratch / f"bind-{step_idx}-1.xml").write_bytes(ET.tostring(elem, encoding="utf-8"))
    _mock_xml_export(vendor_bridge, original.read_bytes(), readback_setup=setup_readbacks)
    result = runs.run("native", "offline-demo", claimed, "offline")
    assert result["state"] == "exported"
    assert result["sanity"]["unverified_args"] == []
    assert result["sanity"]["xml_fields_verified"] is True
    assert result["sanity"]["consumed_aliases"] == [
        "gen1", "eth1", "ip1", "gen2", "eth2", "ip2",
        "gen3", "eth3", "ip3", "gen4", "eth4", "ip4",
    ]


def test_traffic_xml_verifies_dscp_ospf_and_rates(vendor_bridge):
    dscp_params = Traffic.model_validate({
        "ports": ["1/1", "1/2"],
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_percent": 35,
            "mac_src": "02:00:00:00:00:01", "mac_dst": "02:00:00:00:00:02",
            "vlan_id": 10,
            "l3_protocol": "ipv4", "ip_src_addr": "10.0.0.1", "ip_dst_addr": "10.0.0.2",
            "ip_dscp": 56,
        }],
    }).model_dump(mode="json", exclude_none=True)
    frame_dscp = (
        '<frame><config><pdus>'
        '<pdu pdu="ethernet:EthernetII"><srcMac>02:00:00:00:00:01</srcMac>'
        '<dstMac>02:00:00:00:00:02</dstMac><etherType>0800</etherType>'
        '<vlans><Vlan><id>10</id></Vlan></vlans></pdu>'
        '<pdu pdu="ipv4:IPv4"><sourceAddr>10.0.0.1</sourceAddr><destAddr>10.0.0.2</destAddr>'
        '<tosDiffserv><diffServ><dscpHigh>7</dscpHigh><dscpLow>0</dscpLow></diffServ></tosDiffserv>'
        '</pdu></pdus></config></frame>'
    )
    xml_ok = f'''<StcSystem>
      <Port id="10" Location="//offline-demo/1/1">
        <StreamBlock id="20" FrameLengthMode="FIXED" FixedFrameLength="128"
                     FrameConfig={quoteattr(frame_dscp)}>
          <Relation type="ExpectedRx" target="11"/>
          <Relation type="AffiliationStreamBlockLoadProfile" target="30"/>
        </StreamBlock>
        <StreamBlockLoadProfile id="30" LoadUnit="PERCENT_LINE_RATE" Load="35"/>
      </Port>
      <Port id="11" Location="//offline-demo/1/2"/>
    </StcSystem>'''.encode()
    _mock_xml_export(vendor_bridge, xml_ok)
    res = runs.run("traffic", "offline-demo", dscp_params, "offline")
    assert res["state"] == "exported"

    missing_ds_params = Traffic.model_validate({
        "ports": ["1/1", "1/2"],
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_bps": 1000000,
            "mac_src": "02:00:00:00:00:01", "mac_dst": "02:00:00:00:00:02",
            "l3_protocol": "ipv4", "ip_src_addr": "10.0.0.1", "ip_dst_addr": "10.0.0.2",
            "ip_dscp": 0,
        }],
    }).model_dump(mode="json", exclude_none=True)
    frame_no_ds = (
        '<frame><config><pdus>'
        '<pdu pdu="ethernet:EthernetII"><srcMac>02:00:00:00:00:01</srcMac>'
        '<dstMac>02:00:00:00:00:02</dstMac><etherType>0800</etherType></pdu>'
        '<pdu pdu="ipv4:IPv4"><sourceAddr>10.0.0.1</sourceAddr><destAddr>10.0.0.2</destAddr></pdu>'
        '</pdus></config></frame>'
    )
    xml_no_ds = f'''<StcSystem>
      <Port id="10" Location="//offline-demo/1/1">
        <StreamBlock id="20" FrameLengthMode="FIXED" FixedFrameLength="128"
                     FrameConfig={quoteattr(frame_no_ds)}>
          <Relation type="ExpectedRx" target="11"/>
          <Relation type="AffiliationStreamBlockLoadProfile" target="30"/>
        </StreamBlock>
        <StreamBlockLoadProfile id="30" LoadUnit="BITS_PER_SECOND" Load="1000000"/>
      </Port>
      <Port id="11" Location="//offline-demo/1/2"/>
    </StcSystem>'''.encode()
    _mock_xml_export(vendor_bridge, xml_no_ds)
    bad = runs.run("traffic", "offline-demo", missing_ds_params, "offline")
    assert bad["state"] == "error" and "diffServ" in bad["error"]

    ospf_params = Protocol.model_validate({
        "protocol": "ospf", "ports": ["1/1"], "port": "1/1",
        "intf_ip_addr": "192.0.2.2", "gateway_ip_addr": "192.0.2.1",
        "intf_prefix_length": 24, "router_id": "192.0.2.2", "area_id": "0.0.0.0",
        "network_type": "broadcast",
    }).model_dump(mode="json", exclude_none=True)
    ospf_xml = b'''<StcSystem>
      <Port id="10" Location="//offline-demo/1/1">
        <Relation type="AffiliationPort" source="40"/>
      </Port>
      <EmulatedDevice id="40" DeviceCount="1" RouterId="192.0.2.2">
        <Ipv4If Address="192.0.2.2" PrefixLength="24" Gateway="192.0.2.1"/>
        <Ospfv2RouterConfig NetworkType="BROADCAST" AreaId="0.0.0.0"/>
      </EmulatedDevice>
    </StcSystem>'''
    _mock_xml_export(vendor_bridge, ospf_xml)
    res_ospf = runs.run("protocol", "offline-demo", ospf_params, "offline")
    assert res_ospf["state"] == "exported"
    assert res_ospf["sanity"]["verified_scope"] == ["ports", "ospf"]


def test_traffic_xml_verifies_l3_hosts_and_stream_gateway(vendor_bridge):
    from xml.sax.saxutils import quoteattr

    params = Traffic.model_validate({
        "ports": ["1/1", "1/2"],
        "hosts": [
            {
                "port": "1/1", "ip_addr": "192.168.10.2", "prefix_length": 24,
                "gateway": "192.168.10.1", "mac_addr": "00:10:94:00:00:11",
                "vlan_id": 10, "vlan_user_priority": 0, "enable_ping_response": True,
            },
            {
                "port": "1/2", "ip_addr": "192.168.20.2", "prefix_length": 24,
                "gateway": "192.168.20.1", "mac_addr": "00:10:94:00:00:22",
            },
        ],
        "streams": [{
            "name": "High",
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_percent": 30,
            "mac_src": "00:10:94:00:00:11", "l3_protocol": "ipv4",
            "ip_src_addr": "192.168.10.2", "ip_dst_addr": "192.168.20.2",
            "gateway": "192.168.10.1", "ip_dscp": 46,
        }],
    }).model_dump(mode="json", exclude_none=True)

    frame_ok = (
        '<frame><config><pdus>'
        '<pdu pdu="ethernet:EthernetII"><srcMac>00:10:94:00:00:11</srcMac>'
        '<dstMac>00:00:01:00:00:01</dstMac><etherType>0800</etherType></pdu>'
        '<pdu pdu="ipv4:IPv4"><sourceAddr>192.168.10.2</sourceAddr>'
        '<destAddr>192.168.20.2</destAddr><gateway>192.168.10.1</gateway>'
        '<tosDiffserv><diffServ><dscpHigh>5</dscpHigh><dscpLow>6</dscpLow></diffServ></tosDiffserv>'
        '</pdu></pdus></config></frame>'
    )
    xml_ok = f'''<StcSystem>
      <Port id="10" Location="//offline-demo/1/1">
        <Relation type="AffiliationPort" source="40"/>
        <StreamBlock id="20" Name="High" FrameLengthMode="FIXED" FixedFrameLength="128"
                     EnableResolveDestMacAddress="TRUE" FrameConfig={quoteattr(frame_ok)}>
          <Relation type="ExpectedRx" target="11"/>
          <Relation type="AffiliationStreamBlockLoadProfile" target="30"/>
        </StreamBlock>
        <StreamBlockLoadProfile id="30" LoadUnit="PERCENT_LINE_RATE" Load="30"/>
      </Port>
      <Port id="11" Location="//offline-demo/1/2">
        <Relation type="AffiliationPort" source="41"/>
      </Port>
      <Host id="40" Name="traffic_host_1" DeviceCount="1" EnablePingResponse="TRUE">
        <EthIIIf SourceMac="00:10:94:00:00:11"/>
        <VlanIf VlanId="10" Priority="0"/>
        <Ipv4If Address="192.168.10.2" PrefixLength="24" Gateway="192.168.10.1"
                ResolveGatewayMac="TRUE"/>
      </Host>
      <Host id="41" Name="traffic_host_2" DeviceCount="1" EnablePingResponse="FALSE">
        <EthIIIf SourceMac="00:10:94:00:00:22"/>
        <Ipv4If Address="192.168.20.2" PrefixLength="24" Gateway="192.168.20.1"
                ResolveGatewayMac="TRUE"/>
      </Host>
    </StcSystem>'''.encode()
    _mock_xml_export(vendor_bridge, xml_ok)
    ok = runs.run("traffic", "offline-demo", params, "offline")
    assert ok["state"] == "exported"
    assert "gateway_mac_resolution" in ok["sanity"]["verified_scope"]
    assert "l3_hosts" in ok["sanity"]["verified_scope"]

    bad_gw_xml = xml_ok.replace(
        b"&lt;gateway&gt;192.168.10.1&lt;/gateway&gt;",
        b"&lt;gateway&gt;192.168.10.99&lt;/gateway&gt;",
    )
    _mock_xml_export(vendor_bridge, bad_gw_xml)
    bad1 = runs.run("traffic", "offline-demo", params, "offline")
    assert bad1["state"] == "error" and "IPv4 gateway" in bad1["error"]

    bad_host_xml = xml_ok.replace(b'Gateway="192.168.20.1"', b'Gateway="192.168.20.99"')
    _mock_xml_export(vendor_bridge, bad_host_xml)
    bad2 = runs.run("traffic", "offline-demo", params, "offline")
    assert bad2["state"] == "error" and "Gateway" in bad2["error"]
