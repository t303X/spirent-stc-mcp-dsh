"""Unit and boundary tests for multi-port protocols, native recipes, verdicts, and live gating."""
from __future__ import annotations

import json
import sqlite3
import threading
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock
from xml.sax.saxutils import quoteattr

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import ValidationError

from spirent_mcp import benchmark_xml, native_plan, runs, server, traffic_xml, verdict
from spirent_mcp.bench_models import RFC2544, RFC2889
from spirent_mcp.bridge.tcl_bridge import TclBridge
from spirent_mcp.traffic_models import Protocol, Traffic

LIVE_LAB = {
    "live-demo": {
        "chassis": "10.0.0.10",
        "ports": ["1/1", "1/2", "1/3", "1/4"],
        "mode": "live",
        "port_speed_bps": {"1/1": 1_000_000_000, "1/2": 1_000_000_000},
        "media": {"1/1": "COPPER"},
    },
    "offline-demo": {
        "chassis": "127.0.0.1",
        "ports": ["1/1", "1/2", "1/3", "1/4"],
        "mode": "offline",
        "port_speed_bps": None,
    },
}


def _multi_ospf_payload() -> dict:
    return {
        "ports": ["1/1", "1/2"],
        "sessions": [
            {
                "protocol": "ospf",
                "port": "1/1",
                "intf_ip_addr": "10.0.1.2",
                "gateway_ip_addr": "10.0.1.1",
                "intf_prefix_length": 24,
                "router_id": "10.0.1.2",
                "area_id": "0.0.0.0",
                "network_type": "broadcast",
            },
            {
                "protocol": "ospf",
                "port": "1/2",
                "intf_ip_addr": "10.0.2.2",
                "gateway_ip_addr": "10.0.2.1",
                "intf_prefix_length": 24,
                "router_id": "10.0.2.2",
                "area_id": "0.0.0.0",
                "network_type": "ptop",
            },
        ],
        "streams": [
            {
                "tx_port": "1/1",
                "rx_ports": ["1/2"],
                "frame_size": 128,
                "rate_pps": 100,
                "mac_src": "00:10:94:00:01:02",
                "mac_dst": "00:10:94:00:02:02",
                "l3_protocol": "ipv4",
                "ip_src_addr": "10.0.1.2",
                "ip_dst_addr": "10.0.2.2",
            },
        ],
    }


def _build_multi_protocol_xml(path: Path) -> Path:
    frame_xml = quoteattr(
        "<frame><config><pdus>"
        "<pdu name='eth1' pdu='ethernet:EthernetII'>"
        "<srcMac>00:10:94:00:01:02</srcMac><dstMac>00:10:94:00:02:02</dstMac></pdu>"
        "<pdu name='ip_1' pdu='ipv4:IPv4'>"
        "<sourceAddr>10.0.1.2</sourceAddr><destAddr>10.0.2.2</destAddr></pdu>"
        "</pdus></config></frame>"
    )
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<StcSystem id="1">
  <Project id="2">
    <Port id="10" Location="//127.0.0.1/1/1">
      <Relation type="AffiliationPort" source="100"/>
      <StreamBlock id="200" FrameLengthMode="FIXED" FixedFrameLength="128" FrameConfig={frame_xml}>
        <Relation type="ExpectedRx" target="20"/>
        <Relation type="AffiliationStreamBlockLoadProfile" target="201"/>
        <StreamBlockLoadProfile id="201" Load="100" LoadUnit="FRAMES_PER_SECOND"/>
      </StreamBlock>
    </Port>
    <Port id="20" Location="//127.0.0.1/1/2">
      <Relation type="AffiliationPort" source="101"/>
    </Port>
    <Router id="100" DeviceCount="1" RouterId="10.0.1.2">
      <EthIIIf SourceMac="00:10:94:00:01:02"/>
      <Ipv4If id="110" Address="10.0.1.2" PrefixLength="24" Gateway="10.0.1.1"/>
      <Ospfv2RouterConfig id="120" NetworkType="BROADCAST" AreaId="0.0.0.0"/>
    </Router>
    <Router id="101" DeviceCount="1" RouterId="10.0.2.2">
      <Ipv4If id="111" Address="10.0.2.2" PrefixLength="24" Gateway="10.0.2.1"/>
      <Ospfv2RouterConfig id="121" NetworkType="P2P" AreaId="0.0.0.0"/>
    </Router>
  </Project>
</StcSystem>
"""
    path.write_text(xml, encoding="utf-8")
    return path


def _endpoint_xml(
    idx: int, port_loc: str, endpoint: dict | None = None, igmp: bool = False,
) -> tuple[str, str]:
    pid = 10 + idx
    did = 100 + idx
    eid = 200 + idx
    iid = 300 + idx
    mac = endpoint["mac"] if endpoint else f"02:00:00:00:00:{idx + 1:02x}"
    ip = endpoint["ipv4"] if endpoint else f"192.0.2.{idx + 11}"
    prefix = endpoint["prefix_length"] if endpoint else 24
    gw = endpoint.get("gateway", "192.0.2.1") if endpoint else "192.0.2.1"
    igmp_xml = f'<IgmpHostConfig id="{400 + idx}" Version="IGMP_V2"><Relation type="UsesIf" target="{iid}"/></IgmpHostConfig>' if igmp else ""  # noqa: E501
    port_xml = f'<Port id="{pid}" Location="//127.0.0.1/{port_loc}"><Relation type="AffiliationPort" source="{did}"/></Port>'  # noqa: E501
    dev_xml = (
        f'<EmulatedDevice id="{did}" DeviceCount="1">'
        f'<EthIIIf id="{eid}" SourceMac="{mac}"/>'
        f'<Ipv4If id="{iid}" Address="{ip}" PrefixLength="{prefix}" Gateway="{gw}">'
        f'<Relation type="StackedOnEndpoint" target="{eid}"/></Ipv4If>'
        f'{igmp_xml}</EmulatedDevice>'
    )
    return port_xml, dev_xml


def _build_errored_filtering_xml(path: Path, params: dict) -> Path:
    ports = params["ports"]
    eps = params.get("endpoints") or {}
    entries = [_endpoint_xml(i, p, eps.get(p)) for i, p in enumerate(ports)]
    ports_xml_list: list[str] = []
    devs_xml_list: list[str] = []
    eids = [str(200 + i) for i in range(len(ports))]
    pattern = params["traffic_pattern"]
    tx_indices = set(range(len(ports))) if pattern == "MESH" else {0}
    for i, (p_xml, d_xml) in enumerate(entries):
        if i in tx_indices:
            sb = (
                f'<StreamBlock id="{810 + i}">'
                '<Relation type="AffiliationStreamBlock" target="800"/></StreamBlock>'
            )
            p_xml = p_xml.replace("</Port>", f"  {sb}\n    </Port>")
        ports_xml_list.append(p_xml)
        devs_xml_list.append(d_xml)
    ports_xml = "\n".join(ports_xml_list)
    devs_xml = "\n".join(devs_xml_list)
    src_ids = eids if pattern == "MESH" else eids[:1]
    dst_ids = eids if pattern == "MESH" else (eids[1:2] if pattern == "PAIR" else eids[1:])
    src_rels = "".join(f'<Relation type="SrcBinding" target="{eid}"/>' for eid in src_ids)
    dst_rels = "".join(f'<Relation type="DstBinding" target="{eid}"/>' for eid in dst_ids)
    loads = " ".join(str(x) for x in params["loads_pct"])
    attrs = (
        f'DurationMode="SECONDS" LoadType="CUSTOM" LoadUnits="PERCENT_LINE_RATE" '
        f'CustomLoadList="{loads}" '
        f'EnableCrc="{"TRUE" if params["enable_crc"] else "FALSE"}" '
        f'EnableUndersize="{"TRUE" if params["enable_undersize"] else "FALSE"}" '
        f'EnableOversize="{"TRUE" if params["enable_oversize"] else "FALSE"}" '
        f'DurationSeconds="{params["duration_sec"]}" NumOfTrials="{params["trials"]}" '
        f'Crc="{params["crc_frame_size"]}" Undersize="{params["undersize_frame_size"]}" '
        f'Oversize="{params["oversize_frame_size"]}" '
        f'MaxLegalFrameSize="{params["max_legal_frame_size"]}"'
    )
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<StcSystem id="1">
  <Project id="2">
    {ports_xml}
    {devs_xml}
    <StreamBlock id="800" Name="StreamBlock 1"/>
    <TrafficDescriptorGroup id="500">
      <TrafficDescriptor id="501" TrafficPattern="{pattern}">
        {src_rels}{dst_rels}
        <Relation type="StreamBlockBinding" target="800"/>
      </TrafficDescriptor>
    </TrafficDescriptorGroup>
    <Rfc2889ErroredFramesFilteringConfig id="600" {attrs}>
      <Relation type="TrafficDescriptorGroupBinding" target="500"/>
    </Rfc2889ErroredFramesFilteringConfig>
  </Project>
  <Sequencer id="700" CommandList="701">
    <Rfc2889ErroredFramesFilteringSequencerGroupCommand id="701" Active="TRUE" LocalActive="TRUE" CommandList="710">
      <Rfc2889ErroredFramesFilteringCommand id="702" Active="TRUE" LocalActive="TRUE" StreamBlockList="800">
        <Rfc2889ErroredFramesFilteringConfig id="601" {attrs}/>
      </Rfc2889ErroredFramesFilteringCommand>
      <SequencerLoopCommand id="710" Active="TRUE" LocalActive="TRUE" CommandList="707 711">
        <BenchmarkIterateTrialCommand id="707" Active="TRUE" LocalActive="TRUE" NumTrials="{params["trials"]}"/>
        <SequencerLoopCommand id="711" Active="TRUE" LocalActive="TRUE" CommandList="703 712">
          <BenchmarkIterateErroredFrameSizeCommand id="703" Active="TRUE" LocalActive="TRUE"/>
          <SequencerLoopCommand id="712" Active="TRUE" LocalActive="TRUE" CommandList="704 705 706">
            <BenchmarkIterateLoadSizeCommand id="704" Active="TRUE" LocalActive="TRUE" LoadType="CUSTOM" LoadUnits="PERCENT_LINE_RATE" CustomLoadList="{loads}"/>
            <SetDurationCommand id="705" Active="TRUE" LocalActive="TRUE" DurationMode="SECONDS" DurationSeconds="{params["duration_sec"]}"/>
            <BenchmarkRfc2889ResultsWriteIterationCommand id="706" Active="TRUE" LocalActive="TRUE" TestCaseType="EFF"/>
          </SequencerLoopCommand>
        </SequencerLoopCommand>
      </SequencerLoopCommand>
    </Rfc2889ErroredFramesFilteringSequencerGroupCommand>
  </Sequencer>
</StcSystem>
"""  # noqa: E501
    path.write_text(xml, encoding="utf-8")
    return path


def _build_igmpv2_xml(path: Path, params: dict) -> Path:
    ports = params["ports"]
    eps = params.get("endpoints") or {}
    entries = [_endpoint_xml(i, p, eps.get(p), igmp=(i > 0)) for i, p in enumerate(ports)]
    ports_xml = "\n".join(p for p, _ in entries)
    devs_xml = "\n".join(d for _, d in entries)
    dids = [str(100 + i) for i in range(len(ports))]
    dst_rels = "".join(f'<Relation type="MulticastDstBinding" target="{did}"/>' for did in dids[1:])
    fsizes = " ".join(str(x) for x in params["frame_sizes"])
    gcounts = " ".join(str(x) for x in params["group_counts"])
    loads = " ".join(str(x) for x in params["loads_pct"])
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<StcSystem id="1">
  <Project id="2">
    {ports_xml}
    {devs_xml}
    <Rfc3918Config id="600" MulticastClientVersion="IGMP_V2"
      LearningFreqMode="LEARN_EVERY_TOPOLOGY_CHANGE"
      MulticastFrameSizeMode="CUSTOM" CustomMulticastFrameSizeList="{fsizes}"
      MulticastGroupBaseIpAddr="{params["group_ip_base"]}"
      MulticastGroupIncrement="{params["group_ip_step"]}"
      NumOfTrials="{params["trials"]}">
      <Relation type="MulticastSrcBinding" target="{dids[0]}"/>
      {dst_rels}
      <Rfc3918JoinLeaveLatencyTestCaseConfig id="601"
        GroupCountType="CUSTOM" CustomGroupCountList="{gcounts}"
        LoadType="CUSTOM" LoadUnits="PERCENT_LINE_RATE" CustomLoadList="{loads}"/>
    </Rfc3918Config>
  </Project>
  <Sequencer id="700" CommandList="701">
    <Rfc3918SequencerGroupCommand id="701" Active="TRUE" LocalActive="TRUE"/>
  </Sequencer>
</StcSystem>
"""
    path.write_text(xml, encoding="utf-8")
    return path


def test_multiprotocol_validation_and_serialization():
    model = Protocol.model_validate(_multi_ospf_payload())
    dumped = model.model_dump(mode="json", exclude_none=True)
    assert model.ports == ["1/1", "1/2"]
    assert "require_protocol_up" not in dumped

    dumped_false = Protocol.model_validate(
        {**_multi_ospf_payload(), "require_protocol_up": False},
    ).model_dump(mode="json", exclude_none=True)
    assert dumped_false["require_protocol_up"] is False

    # Reject duplicate (port, protocol)
    dup = _multi_ospf_payload()
    dup["sessions"][1]["port"] = "1/1"
    with pytest.raises(ValidationError, match="duplicate ospf session"):
        Protocol.model_validate(dup)

    # Reject silent expectation on protocol port
    silent = {**_multi_ospf_payload(), "expect": {"1/2": "silent"}}
    with pytest.raises(ValidationError, match="protocol emulation port"):
        Protocol.model_validate(silent)


def test_multiprotocol_xml_check_and_drift_detection(tmp_path):
    params = Protocol.model_validate(_multi_ospf_payload()).model_dump(
        mode="json", exclude_none=True,
    )
    xml = _build_multi_protocol_xml(tmp_path / "mp.xml")
    assert traffic_xml.check_export(xml, params) == ["1/1 -> 1/2"]
    assert traffic_xml.verified_scope(params) == ["ports", "l2_ethernet", "ipv4", "ospf"]

    # Mutate one Ospfv2RouterConfig attribute to prove mismatch fails
    root = ET.fromstring(xml.read_text(encoding="utf-8"))
    root.find(".//Ospfv2RouterConfig[@id='121']").set("NetworkType", "BROADCAST")
    bad = tmp_path / "mp-bad.xml"
    ET.ElementTree(root).write(bad, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match="NetworkType"):
        traffic_xml.check_export(bad, params)

    root = ET.parse(xml)
    root.find(".//Router[@id='100']/EthIIIf").set("SourceMac", "00:10:94:00:00:02")
    root.write(bad, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match=r"OSPF 1/1 10\.0\.1\.2 SourceMac"):
        traffic_xml.check_export(bad, params)


def test_ospf_uses_only_matching_stream_mac():
    tkinter = pytest.importorskip("tkinter")
    tcl = tkinter.Tcl()
    tcl.eval((runs.VENDOR / "traffic.tcl").read_text(encoding="utf-8"))
    tcl.eval("""
        namespace eval sth {
            proc emulation_ospf_config args {dict set ::sent [dict get $args -port_handle] $args}
        }
        proc stage2_checked {result} {return $result}
        proc keylget {result key} {return router}
        proc stage2_traffic {params ports} {}
    """)
    params = _multi_ospf_payload()
    stream = params["streams"][0]
    params["streams"].extend([
        dict(stream, ip_src_addr="10.0.1.3", mac_src="00:10:94:00:01:03"),
        dict(stream, tx_port="1/2", rx_ports=["1/1"], mac_src="00:10:94:00:01:04"),
    ])
    tcl.eval(f"stage2_protocol {runs.literal(params)} {{p1 p2}}")
    assert tcl.eval("dict get $sent p1 -mac_address_start") == stream["mac_src"]
    assert tcl.eval("dict exists $sent p2 -mac_address_start") == "0"
    params["streams"].append(dict(stream, mac_src="00:10:94:00:01:05"))
    with pytest.raises(tkinter.TclError, match=r"OSPF 1/1 10\.0\.1\.2 has conflicting"):
        tcl.eval(f"stage2_protocol {runs.literal(params)} {{p1 p2}}")
    del params["streams"]  # FIB uses OSPF sessions without raw streams.
    tcl.eval(f"stage2_protocol {runs.literal(params)} {{p1 p2}}")
    assert tcl.eval("dict exists $sent p1 -mac_address_start") == "0"


def test_errored_filtering_and_igmpv2_validation_and_xml(monkeypatch, tmp_path):
    with pytest.raises(ValidationError, match="PAIR topology requires exactly 2 ports"):
        native_plan.ErroredFramesFiltering.model_validate({
            "kind": "errored_frames_filtering",
            "ports": ["1/1", "1/2", "1/3"],
            "traffic_pattern": "PAIR",
            "duration_sec": 10,
            "loads_pct": [10],
        })
    with pytest.raises(ValidationError, match="enable at least one"):
        native_plan.ErroredFramesFiltering.model_validate({
            "kind": "errored_frames_filtering",
            "ports": ["1/1", "1/2"],
            "traffic_pattern": "PAIR",
            "duration_sec": 10,
            "loads_pct": [10],
            "enable_crc": False,
            "enable_undersize": False,
            "enable_oversize": False,
        })
    with pytest.raises(ValidationError, match="oversize_frame_size must exceed max_legal"):
        native_plan.ErroredFramesFiltering.model_validate({
            "kind": "errored_frames_filtering",
            "ports": ["1/1", "1/2"],
            "traffic_pattern": "PAIR",
            "duration_sec": 10,
            "loads_pct": [10],
            "oversize_frame_size": 1520,
            "max_legal_frame_size": 1520,
        })
    with pytest.raises(ValidationError, match="multicast address"):
        native_plan.Igmpv2JoinLeave.model_validate({
            "kind": "igmpv2_join_leave",
            "ports": ["1/1", "1/2"],
            "frame_sizes": [128],
            "loads_pct": [10],
            "group_counts": [10],
            "group_ip_base": "10.0.0.1",
        })
    with pytest.raises(ValidationError):
        native_plan.Igmpv2JoinLeave.model_validate({
            "kind": "igmpv2_join_leave",
            "ports": ["1/1", "1/2"],
            "frame_sizes": [128],
            "loads_pct": [10],
            "group_counts": [32001],
        })
    with pytest.raises(ValidationError, match="224.0.0.0/4"):
        native_plan.Igmpv2JoinLeave.model_validate({
            "kind": "igmpv2_join_leave",
            "ports": ["1/1", "1/2"],
            "frame_sizes": [128],
            "loads_pct": [10],
            "group_counts": [10],
            "group_ip_base": "239.255.255.250",
            "group_ip_step": 2,
        })

    eff = native_plan.ErroredFramesFiltering.model_validate({
        "kind": "errored_frames_filtering",
        "ports": ["1/1", "1/2", "1/3"],
        "traffic_pattern": "MESH",
        "duration_sec": 10,
        "loads_pct": [10, 50],
        "threshold": {"value": 0},
    })
    pv = native_plan.preview("offline-demo", eff, mode="offline")
    with pytest.raises(ValueError, match="explicit confirmation"):
        native_plan.claim_entry(pv["plan_id"], False)
    lab, claimed, mode = native_plan.claim_entry(pv["plan_id"], True)
    assert (lab, mode) == ("offline-demo", "offline")

    eff_xml = _build_errored_filtering_xml(tmp_path / "eff.xml", claimed)
    paths = benchmark_xml.check_errored_filtering_export(eff_xml, claimed)
    assert len(paths) == 6
    root = ET.fromstring(eff_xml.read_text(encoding="utf-8"))
    root.find(".//TrafficDescriptor").set("TrafficPattern", "PAIR")
    ET.ElementTree(root).write(tmp_path / "eff-bad.xml", encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match="errored filtering pattern"):
        benchmark_xml.check_errored_filtering_export(tmp_path / "eff-bad.xml", claimed)

    root_sb = ET.fromstring(eff_xml.read_text(encoding="utf-8"))
    root_sb.find(".//Rfc2889ErroredFramesFilteringCommand").set("StreamBlockList", "999")
    bad_sb = tmp_path / "eff-bad-sb.xml"
    ET.ElementTree(root_sb).write(bad_sb, encoding="utf-8", xml_declaration=True)
    with pytest.raises(ValueError, match="errored filtering stream binding"):
        benchmark_xml.check_errored_filtering_export(bad_sb, claimed)

    for pat, pat_ports, expected_paths in (
        ("PAIR", ["1/1", "1/2"], ["1/1 -> 1/2"]),
        ("BACKBONE", ["1/1", "1/2", "1/3"], ["1/1 -> 1/2", "1/1 -> 1/3"]),
    ):
        eff_pat = native_plan.ErroredFramesFiltering.model_validate({
            "kind": "errored_frames_filtering",
            "ports": pat_ports,
            "traffic_pattern": pat,
            "duration_sec": 10,
            "loads_pct": [10],
        })
        pv_pat = native_plan.preview("offline-demo", eff_pat)
        _, cl_pat, _ = native_plan.claim_entry(pv_pat["plan_id"], True)
        pat_xml = _build_errored_filtering_xml(tmp_path / f"eff-{pat}.xml", cl_pat)
        assert benchmark_xml.check_errored_filtering_export(pat_xml, cl_pat) == expected_paths

    igmp = native_plan.Igmpv2JoinLeave.model_validate({
        "kind": "igmpv2_join_leave",
        "ports": ["1/1", "1/2", "1/3"],
        "frame_sizes": [128],
        "loads_pct": [10],
        "group_counts": [10],
        "threshold": {"metric": "join_latency_us", "value": 500},
    })
    pv_i = native_plan.preview("offline-demo", igmp)
    _, claimed_i, _ = native_plan.claim_entry(pv_i["plan_id"], True)
    assert not any(
        step.get("object_type") == "MulticastHostGenProtocolParams"
        for step in claimed_i["steps"]
    )
    igmp_xml = _build_igmpv2_xml(tmp_path / "igmp.xml", claimed_i)
    assert benchmark_xml.check_igmpv2_join_leave_export(igmp_xml, claimed_i) == [
        "1/1 -> 1/2", "1/1 -> 1/3",
    ]
    igmp_root = ET.fromstring(igmp_xml.read_text(encoding="utf-8"))
    igmp_root.find(".//IgmpHostConfig").set("Version", "IGMP_V3")
    ET.ElementTree(igmp_root).write(tmp_path / "igmp-bad.xml", encoding="utf-8")
    with pytest.raises(ValueError, match="IGMP version"):
        benchmark_xml.check_igmpv2_join_leave_export(tmp_path / "igmp-bad.xml", claimed_i)

    monkeypatch.setattr(
        runs, "check_objects_export",
        Mock(return_value={
            "consumed_aliases": [],
            "created_by_perform": {},
            "unverified_args": ["Rfc2889SetupErroredFramesFilteringTest.TrafficPattern"],
        }),
    )
    eff_sanity = runs._verify_export("native", eff_xml, claimed, tmp_path)
    igmp_sanity = runs._verify_export("native", igmp_xml, claimed_i, tmp_path)
    assert eff_sanity["xml_fields_verified"] is True
    assert eff_sanity["unverified_args"] == []
    assert eff_sanity["thresholds_in_xml"] is False
    assert igmp_sanity["xml_fields_verified"] is True
    assert igmp_sanity["unverified_args"] == []
    assert igmp_sanity["igmp_version"] == "IGMP_V2"


def test_silent_requires_transmission_and_valid_signature_counter(vlan_broadcast):
    vlan_broadcast["streams"][0]["rx_ports"] = []
    params = Traffic.model_validate({
        **vlan_broadcast, "expect": {"1/2": "silent"}, "duration_sec": 10,
    }).model_dump(exclude_none=True)
    silent = {"row_type": "port", "port": "1/2", "rx_sig_frames": 0}
    sent = {"row_type": "stream", "tx_port": "1/1", "rx_ports": [], "tx_frames": 100}
    assert verdict.evaluate_verdict("traffic", params, [silent, sent])[0] == "PASS"
    for rows in (
        [silent], [silent, {**sent, "tx_frames": 0}], [silent, {**sent, "tx_frames": None}],
        [silent, {**sent, "tx_port": "1/3"}], [sent, {"row_type": "port", "port": "1/2"}],
        [sent, {**silent, "rx_sig_frames": None}], [sent, {**silent, "rx_sig_frames": "NaN"}],
    ):
        status, details = verdict.evaluate_verdict("traffic", params, rows)
        assert status == "NOT_EVALUATED" and details["missing"]
    assert verdict.evaluate_verdict(
        "protocol", {**params, "require_protocol_up": False}, [silent],
    )[0] == "NOT_EVALUATED"


def test_rfc_verdict_requires_each_requested_size_load_and_trial():
    params = RFC2544(
        ports=["1/1", "1/2"], test_type="throughput", frame_sizes=[64, 1518],
        threshold={"metric": "throughput_pct", "comparison": "at_least", "value": 95},
    ).model_dump(exclude_none=True)
    row = {"frame_size": 64, "trial": 1, "throughput_pct": 100}
    status, details = verdict.evaluate_verdict("rfc2544", params, [row, row])
    assert status == "NOT_EVALUATED"
    assert details["missing_point"] == {"frame_size": 1518, "trial": 1}
    assert verdict.evaluate_verdict(
        "rfc2544", {**params, "threshold": None}, [row],
    )[0] == "OBSERVED"

    params = RFC2889(
        ports=["1/1", "1/2"], test_type="max_forwarding", frame_sizes=[64, 128],
        loads_pct=[10, 50], trials=2,
        threshold={"metric": "forwarding_fps", "comparison": "at_least", "value": 100},
    ).model_dump(exclude_none=True)
    rows = [
        {"frame_size": size, "iteration": trial, "load_pct": load, "forwarding_fps": 150}
        for size in (64, 128) for trial in (1, 2) for load in (10, 50)
    ]
    assert verdict.evaluate_verdict("rfc2889", params, rows)[0] == "PASS"
    status, details = verdict.evaluate_verdict("rfc2889", params, rows[:-1])
    assert status == "NOT_EVALUATED"
    assert details["missing_point"] == {"frame_size": 128, "load_pct": 50, "trial": 2}


def test_verdict_evaluation_and_wiring_summary():
    assert verdict.evaluate_verdict("rfc2544", {}, [])[0] == "NOT_EVALUATED"
    assert verdict.evaluate_verdict(
        "rfc2544", {}, [{"throughput_pct": 100.0}],
    )[0] == "OBSERVED"
    assert verdict.evaluate_verdict(
        "rfc2544",
        {"threshold": {"metric": "throughput_pct", "comparison": "at_least", "value": 95}},
        [{"throughput_pct": 99.5}],
    )[0] == "PASS"
    assert verdict.evaluate_verdict(
        "rfc2544",
        {"threshold": {"metric": "latency_us", "comparison": "at_most", "value": 10}},
        [{"max_latency_us": 12.5}],
    )[0] == "FAIL"

    traffic_params = {"expect": {"1/2": "receive", "1/3": "silent"}, "max_loss_pct": 0.1}
    assert verdict.evaluate_verdict("traffic", traffic_params, [
        {"row_type": "port", "port": "1/2", "rx_sig_frames": 100},
        {"row_type": "port", "port": "1/3", "rx_sig_frames": 0},
        {"row_type": "stream", "rx_ports": ["1/2"], "tx_frames": 100, "frame_loss_pct": 0.0},
    ])[0] == "PASS"
    assert verdict.evaluate_verdict("traffic", traffic_params, [
        {"row_type": "port", "port": "1/2", "rx_sig_frames": 100},
        {"row_type": "port", "port": "1/3", "rx_sig_frames": 5},
        {"row_type": "stream", "rx_ports": ["1/2"], "tx_frames": 100, "frame_loss_pct": 0.0},
    ])[0] == "FAIL"

    proto_rows = [
        {"row_type": "protocol", "protocol": "bgp", "port": "1/1", "router_state": "ESTABLISHED"},
        {"row_type": "protocol", "protocol": "ospf", "port": "1/2", "adjacency_status": "FULL"},
        {"row_type": "protocol", "protocol": "dhcp", "port": "1/3",
         "currently_bound": 5, "num_sessions": 5},
        {"row_type": "port", "port": "1/2", "rx_sig_frames": 50},
        {"row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2"], "tx_frames": 50},
    ]
    assert verdict.evaluate_verdict(
        "protocol", {"streams": [{"tx_port": "1/1", "rx_ports": ["1/2"]}],
                     "expect": {"1/2": "receive"}}, proto_rows,
    )[0] == "PASS"
    assert verdict.evaluate_verdict(
        "protocol",
        {"require_protocol_up": False},
        [proto_rows[0]],
    )[0] == "OBSERVED"
    fail_rows = [{**proto_rows[1], "adjacency_status": "INIT"}]
    assert verdict.evaluate_verdict("protocol", {}, fail_rows)[0] == "FAIL"
    assert verdict.evaluate_verdict(
        "rfc2544",
        {"threshold": {"metric": "throughput_pct", "comparison": "at_least", "value": 95}},
        [{"throughput_pct": 100.0}, {"frame_size": 128}],
    )[0] == "NOT_EVALUATED"
    assert verdict.evaluate_verdict(
        "native",
        {"threshold": {"metric": "join_latency_us", "comparison": "at_most", "value": 500}},
        [{"max_join_latency_us": 100.0, "failed_joins": 2}],
    )[0] == "FAIL"
    assert verdict.evaluate_verdict(
        "traffic",
        {"expect": {"1/2": "receive", "1/3": "receive"}, "max_loss_pct": 0.0},
        [
            {"row_type": "port", "port": "1/2", "rx_sig_frames": 100},
            {"row_type": "port", "port": "1/3", "rx_sig_frames": 5},
            {
                "row_type": "stream",
                "tx_port": "1/1",
                "rx_ports": ["1/2", "1/3"],
                "tx_frames": 100,
                "frame_loss_pct": 0.0,
                "rx_by_port": {"1/2": 100, "1/3": 0},
            },
        ],
    )[0] == "FAIL"
    assert verdict.evaluate_verdict("traffic", {}, [
        {"row_type": "port", "port": "1/2", "rx_sig_frames": 10},
    ])[0] == "OBSERVED"
    assert verdict.evaluate_verdict("protocol", {}, [
        {
            "row_type": "protocol", "protocol": "dhcp", "port": "1/1",
            "currently_bound": 2, "num_sessions": 5,
        },
    ])[0] == "FAIL"
    sessions = {"sessions": [{"protocol": "bgp", "port": "1/1"},
                             {"protocol": "ospf", "port": "1/2"}]}
    assert verdict.evaluate_verdict("protocol", sessions, proto_rows[:1])[0] == "NOT_EVALUATED"
    assert verdict.evaluate_verdict("protocol", sessions, proto_rows[:2])[0] == "PASS"
    assert verdict.evaluate_verdict("protocol", sessions, proto_rows[3:])[0] == "NOT_EVALUATED"

    # Empty rx_by_port must not reject valid expect=receive streams
    assert verdict.evaluate_verdict(
        "traffic",
        {"expect": {"1/2": "receive"}, "max_loss_pct": 0.0},
        [
            {"row_type": "port", "port": "1/2", "rx_sig_frames": 100},
            {
                "row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2"],
                "tx_frames": 100, "rx_by_port": {}, "frame_loss_pct": 0.0,
            },
        ],
    )[0] == "PASS"

    # Exclusive per-port partial loss check (0 < rx < tx, no expect) & missing rx_port
    partial_v, partial_d = verdict.evaluate_verdict(
        "traffic",
        {"max_loss_pct": 1.0},
        [{
            "row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2", "1/3"],
            "tx_frames": 100, "frame_loss_pct": 0.0, "rx_by_port": {"1/2": 100, "1/3": 90},
        }],
    )
    assert partial_v == "FAIL"
    assert partial_d["failures"][0]["reason"] == "per-port stream frame loss exceeded max_loss_pct"
    assert partial_d["failures"][0]["rx_port"] == "1/3"

    missing_rx_v, _ = verdict.evaluate_verdict(
        "traffic",
        {"max_loss_pct": 0.0},
        [{
            "row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2", "1/3"],
            "tx_frames": 100, "frame_loss_pct": 0.0, "rx_by_port": {"1/2": 100},
        }],
    )
    assert missing_rx_v == "FAIL"

    # Zero tx_frames on one stream for expect=receive fails even if another stream delivered
    assert verdict.evaluate_verdict(
        "traffic",
        {"expect": {"1/2": "receive"}},
        [
            {"row_type": "port", "port": "1/2", "rx_sig_frames": 50},
            {"row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2"], "tx_frames": 0},
        ],
    )[0] == "FAIL"

    # failed_joins > 0 with missing latency still FAILS; negative & NaN/inf metrics fail/ignored
    assert verdict.evaluate_verdict(
        "native",
        {"threshold": {"metric": "leave_latency_us", "comparison": "at_most", "value": 500}},
        [{"max_leave_latency_us": None, "failed_joins": "2"}],
    )[0] == "FAIL"
    assert verdict.evaluate_verdict(
        "native",
        {"threshold": {"metric": "rx_error_frames", "comparison": "at_most", "value": 0}},
        [{"rx_error_frames": -1}],
    )[0] == "FAIL"
    assert verdict.evaluate_verdict(
        "rfc2889",
        {"threshold": {"metric": "forwarding_fps", "comparison": "at_least", "value": 100}},
        [{"forwarding_fps": "NaN"}],
    )[0] == "NOT_EVALUATED"

    # Bidirectional RFC 2544 rejects non-unicast dst, and Traffic rejects inf duration
    with pytest.raises(ValidationError, match="unicast dst_mac"):
        RFC2544.model_validate({
            "ports": ["1/1", "1/2"], "test_type": "throughput", "direction": "bidirectional",
            "stream": {"src_mac": "00:10:94:00:01:01", "dst_mac": "ff:ff:ff:ff:ff:ff"},
        })
    with pytest.raises(ValidationError):
        Traffic.model_validate({
            "ports": ["1/1", "1/2"],
            "streams": [{
                "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 10,
                "mac_src": "00:10:94:00:01:01", "mac_dst": "00:10:94:00:01:02",
            }],
            "duration_sec": float("inf"),
        })

    wiring = verdict.build_wiring_summary(LIVE_LAB["live-demo"], "rfc2889", {
        "ports": ["1/1", "1/2", "1/3"], "topology": "pair",
    })
    assert wiring["chassis"] == "10.0.0.10"
    assert wiring["ports"][2]["roles"] == ["Monitor (泛洪监听口)"]
    assert wiring["ports"][0]["port_speed_bps"] == 1_000_000_000


LIVE_LINKS = json.dumps([
    {"port": port, "online": "true", "link_status": "UP"} for port in ("1/1", "1/2")
])


def _live_mock_runtime(monkeypatch, tmp_path, bridge: Mock):
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(runs, "labs", lambda: LIVE_LAB)
    runtime = Mock(
        tclsh=Path("tclsh.exe"),
        app=Path("app"),
        lib_paths=(),
        environment=lambda _: {},
    )
    monkeypatch.setattr(runs, "discover_runtime", lambda: runtime)
    monkeypatch.setattr(runs, "TclBridge", Mock(side_effect=[bridge]))
    with runs._lock:
        runs._jobs.clear()
        runs._inflight.clear()


@pytest.mark.anyio
@pytest.mark.parametrize(("method", "kind", "table", "raw"), [
    ("rfc2544", "throughput", "Rfc2544ThroughputPerLoadResult", True),
    ("rfc2889", "forwarding", "Rfc2889ForwardingPerLoadResult", False),
])
async def test_mcp_submit_progress_and_stop(monkeypatch, tmp_path, method, kind, table, raw):
    bridge = Mock(spec=TclBridge)
    _live_mock_runtime(monkeypatch, tmp_path, bridge)
    monkeypatch.setattr(runs, "_verify_export", lambda *a, **kw: {"xml_fields_verified": True})
    observed = threading.Event()
    wait_slice = runs._wait_poll_slice

    def wait_for_stop(job, seconds):
        observed.set()
        return wait_slice(job, 10)

    def run_archive(cmd, **kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_sequencer_live_start" in cmd:
            cwd = runs.TclBridge.call_args.kwargs["cwd"]
            with closing(sqlite3.connect(cwd / "Test#Summary.db")) as db, db:
                db.execute(f"CREATE TABLE {table}(TrialNum, FrameSize, OfferedPCTLoad, "
                           "TxSigFrameCount, RxSigFrameCount, Result)")
                db.execute(f"INSERT INTO {table} VALUES (1, 128, 0.297, 11, 0, 'Failed')")
        if "stage2_sequencer_live_poll" in cmd:
            return '{"running":true}'
        if "stage2_live_release" in cmd:
            return '{"stop":{"stopped_observed":true},"release":{"ports_released":true}}'
        return "OK"

    bridge.eval.side_effect = run_archive
    monkeypatch.setattr(runs, "_wait_poll_slice", wait_for_stop)
    args = dict(lab="live-demo", mode="live", confirmed_by_user=True, save_raw_results=raw,
                params=dict(test_type=kind, ports=["1/1", "1/2"], frame_sizes=[64, 128]))
    async with create_connected_server_and_client_session(server.mcp) as client:
        submit = await client.call_tool("stc_" + method, args)
        assert not submit.isError, submit.content
        first = submit.structuredContent
        run_id = first["run_id"]
        try:
            assert first["state"] == "queued" and not first["shared"]
            assert observed.wait(3)
            pending = runs.status(run_id)
            assert pending["stage"] == "sequencer" and pending["elapsed_sec"] >= 0
            progress = pending["progress"]
            assert progress["observed_loads"] == 1 and progress["frame_index"] == 2
            assert progress["last_load"]["rx_sig_frames"] == 0
            assert progress["last_load"]["vendor_result"] == "Failed"
            args["lab"] = LIVE_LAB["live-demo"]["chassis"]
            repeated = (await client.call_tool("stc_" + method, args)).structuredContent
            assert repeated["shared"] and repeated["run_id"] == run_id
        finally:
            receipt = (await client.call_tool("stc_stop", {"run_id": run_id})).structuredContent
    assert receipt["state"] == "stopped" and receipt["verdict"] == "NOT_EVALUATED"
    assert receipt["reason"] == "user_cancelled" and not receipt["rows"]
    assert receipt["partial"]["incomplete"] and receipt["sanity"]["traffic_sent"]
    assert receipt["sanity"]["ports_released"] and receipt["sanity"]["stopped_observed"]
    assert ("raw_db" in receipt) == ("partial_results" in receipt) == raw
    if raw:
        assert Path(receipt["raw_db"]).is_file()
        partial = json.loads(Path(receipt["partial_results"]).read_text("utf-8"))
        assert partial["loads"] == [progress["last_load"]]
    assert runs.status(run_id) == receipt
    runs.TclBridge.assert_called_once()


@pytest.mark.parametrize("attempted", [False, True])
def test_open_failure_distinguishes_preflight_from_connect(monkeypatch, tmp_path, attempted):
    bridge = Mock(spec=TclBridge)
    _live_mock_runtime(monkeypatch, tmp_path, bridge)
    code = "STC_OPEN_FAILED" if attempted else "STC_NOT_RESERVED"
    why = "connect failed" if attempted else "peer_not_registered"
    bridge.eval.side_effect = [runs.MCPError("E_TCL_ERROR", why, f"ERROR: {code}: {why}"), "2"]
    res = runs.run("rfc2544", "live-demo",
                   {"ports": ["1/1", "1/2"], "test_type": "throughput"}, "live")
    assert res["state"] == "error" and why in res["error"]
    assert "unconfirmed" not in res["error"]
    assert res["sanity"]["ports_released"] is None
    assert res["sanity"]["reservation_attempted"] is attempted
    if attempted:
        assert res["sanity"]["reservation_state"] == "idle_after_failed_open"
        assert bridge.eval.call_args.args[0].startswith("stage2_probe_chassis")
    else:
        assert res["reason"] == "validation_failed"
        assert res["sanity"]["reservation_state"] == "not_reserved"
        bridge.eval.assert_called_once()


@pytest.mark.anyio
async def test_live_confirmation_gate_and_methods(monkeypatch):
    monkeypatch.setattr(runs, "labs", lambda: LIVE_LAB)
    async with create_connected_server_and_client_session(server.mcp) as client:
        labs_res = await client.call_tool("stc_labs", {})
        assert not labs_res.isError
        assert labs_res.structuredContent["available_modes"] == ["offline", "live"]

        methods_res = await client.call_tool("stc_methods", {})
        assert methods_res.structuredContent["live_requires_confirmed_wiring"] is True
        assert "errored_frames_filtering" in methods_res.structuredContent["native_recipes"]

        for tool_name, sample_params in (
            ("stc_rfc2544", {"ports": ["1/1", "1/2"], "test_type": "throughput"}),
            ("stc_rfc2889", {"ports": ["1/1", "1/2"], "test_type": "forwarding"}),
            ("stc_traffic", {
                "ports": ["1/1", "1/2"],
                "streams": [{
                    "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 10,
                    "mac_src": "00:10:94:00:01:01", "mac_dst": "00:10:94:00:01:02",
                }],
                "duration_sec": 5,
            }),
            ("stc_protocol", _multi_ospf_payload()),
        ):
            blocked = await client.call_tool(tool_name, {
                "lab": "live-demo",
                "mode": "live",
                "params": sample_params,
            })
            assert blocked.isError, tool_name
            msg = blocked.content[0].text
            assert "confirmed_by_user=True" in msg
            assert "Wiring summary:" in msg

            for bad_bool in ("true", 1):
                bad_confirm = await client.call_tool(tool_name, {
                    "lab": "live-demo",
                    "mode": "live",
                    "confirmed_by_user": bad_bool,
                    "params": sample_params,
                })
                assert bad_confirm.isError, (tool_name, bad_bool)

        monkeypatch.setattr(runs, "labs", lambda: {
            "offline-demo": {
                "chassis": "192.0.2.10", "mode": "offline",
                "ports": ["1/1", "1/2", "1/3", "1/4"],
            },
            **LIVE_LAB,
        })
        offline_preview = await client.call_tool("stc_api", {
            "request": {
                "action": "plan",
                "lab": "offline-demo",
                "mode": "live",
                "plan": {
                    "kind": "igmpv2_join_leave",
                    "ports": ["1/1", "1/2", "1/3"],
                    "frame_sizes": [128],
                    "loads_pct": [10],
                    "group_counts": [10],
                },
            },
        })
        assert offline_preview.isError
        monkeypatch.setattr(runs, "labs", lambda: LIVE_LAB)

        pv = await client.call_tool("stc_api", {
            "request": {
                "action": "plan",
                "lab": "live-demo",
                "mode": "live",
                "plan": {
                    "kind": "igmpv2_join_leave",
                    "ports": ["1/1", "1/2", "1/3"],
                    "frame_sizes": [128],
                    "loads_pct": [10],
                    "group_counts": [10],
                },
            },
        })
        assert not pv.isError
        assert "wiring" in pv.structuredContent

        dispatched = Mock(return_value={"run_id": "20261201T000000Z-abcdef012345",
                                        "mode": "live", "method": "native",
                                        "state": "completed", "verdict": "OBSERVED"})
        monkeypatch.setattr(runs, "run", dispatched)
        conf = await client.call_tool("stc_api", {
            "request": {
                "action": "confirm",
                "plan_id": pv.structuredContent["plan_id"],
                "confirmed_by_user": True,
            },
        })
        assert not conf.isError
        assert "steps" not in pv.structuredContent["parameters"]
        expected = {**pv.structuredContent["parameters"], "steps": pv.structuredContent["steps"]}
        assert dispatched.call_args.args == ("native", "live-demo", expected, "live")


@pytest.mark.parametrize("second", [
    None,
    {"port": "1/1", "online": "true", "link_status": "UP"},
    {"port": "1/2", "online": "false", "link_status": "UP"},
    {"port": "1/2", "link_status": "UP"},
    {"port": "1/2", "online": "true", "link_status": "DOWN"},
])
def test_protocol_requires_all_selected_links_before_start(tmp_path, second):
    bridge = Mock(spec=TclBridge)
    links = json.loads(LIVE_LINKS)[:1]
    if second:
        links.append(second)
    bridge.eval.return_value = json.dumps(links)
    with pytest.raises(RuntimeError, match="link"):
        runs._run_live_execution(
            bridge, runs.Job(), "protocol", _multi_ospf_payload(), {}, tmp_path / "run.log",
        )
    bridge.eval.assert_called_once()


def test_stop_while_switch_is_learning_does_not_start_traffic(monkeypatch, tmp_path):
    bridge = Mock(spec=TclBridge)
    bridge.eval.return_value = LIVE_LINKS
    job = runs.Job()
    sanity = {}

    def stop(active, seconds):
        assert seconds == 38
        active.cancelled = True

    monkeypatch.setattr(runs, "_wait_poll_slice", stop)
    assert runs._run_live_execution(
        bridge, job, "traffic", {"ports": ["1/1", "1/2"]}, sanity, tmp_path / "run.log",
        profile={"link_settle_sec": 38},
    ) == []
    assert sanity["link_settle_sec"] == 38
    bridge.eval.assert_called_once()


def test_silent_port_retains_initial_and_last_sample(monkeypatch):
    elapsed = 0

    def advance(job, seconds):
        nonlocal elapsed
        elapsed += seconds

    bridge = Mock(spec=TclBridge)
    bridge.eval.side_effect = [
        json.dumps({"silent_rx_sig_frames": {"1/3": n}}) for n in (34, 34, 35, 36)
    ]
    monkeypatch.setattr(runs.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(runs, "_wait_poll_slice", advance)
    sanity = {}
    runs._sleep_duration_cancellable(runs.Job(), bridge, 4, sanity)
    assert [(s["elapsed_s"], s["rx_sig_frames"]["1/3"]) for s in sanity["silent_samples"]] == [
        (1, 34), (2, 34), (4, 36),
    ]


def test_prelearning_keeps_cold_leak_and_rejects_failed_clear(monkeypatch, tmp_path):
    bridge = Mock(spec=TclBridge)
    cold = [
        {"row_type": "port", "port": "1/2", "rx_sig_frames": 34},
        {"row_type": "stream", "tx_frames": 100},
    ]
    bridge.eval.side_effect = [
        LIVE_LINKS, "{}", json.dumps(cold), RuntimeError("clear_stats failed"),
    ]
    monkeypatch.setattr(runs, "_sleep_duration_cancellable", lambda *args: None)
    params = {"ports": ["1/1", "1/2"], "prelearn": True, "duration_sec": 3,
              "expect": {"1/2": "silent"}}
    sanity = {}
    with pytest.raises(RuntimeError, match="clear_stats failed"):
        runs._run_live_execution(
            bridge, runs.Job(), "traffic", params, sanity, tmp_path / "run.log",
        )
    assert sanity["prelearn"]["rows"] == cold
    assert sanity["prelearn"]["verdict"] == "FAIL"
    assert bridge.eval.call_count == 4


def test_saved_dbs_use_vendor_paths_despite_duplicate_names(tmp_path):
    cwd = tmp_path / "work"
    for name in ("one", "two"):
        path = cwd / name / "trial.db"
        path.parent.mkdir(parents=True)
        path.write_bytes(name.encode())
    paths = ["one/trial.db", "two/trial.db", "../outside.db"]
    result = {"sanity": {"fib_dbs": paths}}
    runs._preserve_raw_db(cwd, tmp_path, result, tmp_path / "run.log")
    assert [Path(p).read_bytes() for p in result["raw_dbs"]] == [b"one", b"two"]
    assert result["raw_db"] == result["raw_dbs"][0]


def test_live_duration_validation_and_lifecycle(monkeypatch, tmp_path):
    monkeypatch.setattr(runs, "labs", lambda: LIVE_LAB)
    with pytest.raises(ValueError, match="requires duration_sec"):
        runs.run("traffic", "live-demo", {
            "ports": ["1/1", "1/2"],
            "streams": [{"tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 10}],
        }, "live")
    with pytest.raises(ValueError, match="requires duration_sec"):
        runs.run("protocol", "live-demo", _multi_ospf_payload(), "live")

    params = RFC2544(
        ports=["1/1", "1/2"], test_type="throughput", frame_sizes=[128],
        search={"min_pct": 10, "start_pct": 50, "max_pct": 90},
        threshold={"metric": "throughput_pct", "comparison": "at_least", "value": 95},
    ).model_dump(mode="json", exclude_none=True)

    # 1. Happy path live execution
    bridge = Mock(spec=TclBridge)

    def eval_live(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_sequencer_live_poll" in cmd:
            return json.dumps({"running": False, "state": "IDLE"})
        if "stage2_bench_live_collect" in cmd:
            return json.dumps([{"frame_size": 128, "throughput_pct": 100.0, "tx_pps": 500}])
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": True, "errors": []},
                "release": {"ports_released": True, "errors": []},
            })
        return "OK"

    bridge.eval.side_effect = eval_live
    _live_mock_runtime(monkeypatch, tmp_path, bridge)
    monkeypatch.setattr(runs, "_verify_export", Mock(return_value={"xml_fields_verified": True}))
    res = runs.run("rfc2544", "live-demo", params, "live")
    assert res["state"] == "completed"
    assert res["verdict"] == "PASS"
    assert res["sanity"]["ports_released"] is True
    assert res["sanity"]["stopped_observed"] is True
    assert res["sanity"]["traffic_sent"] is True
    assert "wiring" in res["sanity"]

    # 2. Pre-run verification error releases ports cleanly before execution
    bridge_err = Mock(spec=TclBridge)

    def eval_verify_fail(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            raise AssertionError("live execution must not start after verify failure")
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": True},
                "release": {"ports_released": True, "errors": []},
            })
        return "OK"

    bridge_err.eval.side_effect = eval_verify_fail
    _live_mock_runtime(monkeypatch, tmp_path / "e", bridge_err)
    monkeypatch.setattr(runs, "_verify_export", Mock(side_effect=ValueError("xml drift")))
    res_err = runs.run("rfc2544", "live-demo", params, "live")
    assert res_err["state"] == "error"
    assert res_err["verdict"] == "NOT_EVALUATED"
    assert res_err["sanity"]["ports_released"] is True

    # 3. Losing the session must never trigger a fresh release by location.
    bridge_stop = Mock(spec=TclBridge)
    polling_started = threading.Event()

    def eval_stop(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_sequencer_live_poll" in cmd:
            polling_started.set()
            return json.dumps({"running": True, "state": "RUNNING"})
        if "stage2_live_release" in cmd:
            raise RuntimeError("primary bridge lost")
        return "OK"

    bridge_stop.eval.side_effect = eval_stop
    _live_mock_runtime(monkeypatch, tmp_path / "s", bridge_stop)
    monkeypatch.setattr(runs, "_verify_export", Mock(return_value={"xml_fields_verified": True}))
    monkeypatch.setattr(runs, "LIVE_POLL_SECONDS", 0.02)

    out: dict = {}
    worker = threading.Thread(target=lambda: out.update(runs.run("rfc2544", "live-demo", params, "live")))  # noqa: E501
    worker.start()
    assert polling_started.wait(timeout=3)
    panic_res = runs.panic()
    worker.join(timeout=5)
    assert panic_res["mode"] == "live"
    assert out["state"] == "error"
    assert out["cancelled"] is True
    assert "primary bridge lost" in out["error"]
    assert out["sanity"]["stopped_observed"] is False
    assert out["sanity"]["ports_released"] is False
    assert "Port release not confirmed" in out["error"]
    runs.TclBridge.assert_called_once()
    assert "docx" not in out
    bridge_stop.close.assert_called()
    bridge_stop.interrupt.assert_not_called()

    # 4. Post-measurement release error preserves collected rows while reporting state=error
    bridge_rel_fail = Mock(spec=TclBridge)

    def eval_rel_fail(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_sequencer_live_poll" in cmd:
            return json.dumps({"running": False, "state": "IDLE"})
        if "stage2_bench_live_collect" in cmd:
            return json.dumps([{"frame_size": 128, "throughput_pct": 100.0}])
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": True, "errors": []},
                "release": {"ports_released": False, "errors": ["busy"]},
            })
        return "OK"

    bridge_rel_fail.eval.side_effect = eval_rel_fail
    _live_mock_runtime(monkeypatch, tmp_path / "rf", bridge_rel_fail)
    monkeypatch.setattr(runs, "_verify_export", Mock(return_value={"xml_fields_verified": True}))
    res_rf = runs.run("rfc2544", "live-demo", params, "live")
    assert res_rf["state"] == "error"
    assert res_rf["rows"] == [{"frame_size": 128, "throughput_pct": 100.0}]
    assert res_rf["sanity"]["ports_released"] is False
    assert res_rf["reason"] == "cleanup_error" and res_rf["failure_stage"] == "cleanup"
    assert "Port release not confirmed" in res_rf["error"] and "busy" in res_rf["error"]
    runs.TclBridge.assert_called_once()

    # 5. A timed-out open has no confirmed reservation. Do not release by location.
    bridge_open_to = Mock(spec=TclBridge)

    def eval_open_to(cmd: str, **_kwargs):
        if "stage2_open" in cmd:
            raise runs.MCPError("E_TCL_TIMEOUT", "tcl command timed out after 120s")
        return "OK"

    bridge_open_to.eval.side_effect = eval_open_to
    _live_mock_runtime(monkeypatch, tmp_path / "ot", bridge_open_to)
    res_ot = runs.run("rfc2544", "live-demo", params, "live")
    assert res_ot["state"] == "error"
    bridge_open_to.eval.assert_called_once()
    runs.TclBridge.assert_called_once()
    assert res_ot["sanity"]["stopped_observed"] is False
    assert res_ot["sanity"]["ports_released"] is False
    assert res_ot["reason"] == "timeout" and res_ot["failure_stage"] == "open"
    assert "tcl command timed out" in res_ot["error"]
    assert "reservation" in res_ot["error"]

    # 6. Streamless protocol & traffic live lifecycle paths execute cleanly
    bridge_proto = Mock(spec=TclBridge)

    def eval_proto(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_protocol_live_poll" in cmd:
            return json.dumps({"all_up": True, "sessions": []})
        if "stage2_protocol_live_collect" in cmd:
            return json.dumps([
                {
                    "row_type": "protocol", "protocol": "ospf",
                    "port": "1/1", "adjacency_status": "FULL",
                },
                {
                    "row_type": "protocol", "protocol": "ospf",
                    "port": "1/2", "adjacency_status": "FULL",
                },
            ])
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": True, "errors": []},
                "release": {"ports_released": True, "errors": []},
            })
        return "OK"

    bridge_proto.eval.side_effect = eval_proto
    _live_mock_runtime(monkeypatch, tmp_path / "pr", bridge_proto)
    monkeypatch.setattr(
        runs,
        "_verify_export",
        Mock(return_value={"xml_fields_verified": True, "traffic_sent": False}),
    )
    streamless_proto = {k: v for k, v in _multi_ospf_payload().items() if k != "streams"}
    res_pr = runs.run("protocol", "live-demo", streamless_proto, "live")
    assert res_pr["state"] == "completed"
    assert res_pr["verdict"] == "PASS"
    assert res_pr["sanity"]["traffic_sent"] is False

    # 7. evaluate_verdict failure does not lose results.json and marks state=error
    bridge_verr = Mock(spec=TclBridge)
    bridge_verr.eval.side_effect = eval_proto
    _live_mock_runtime(monkeypatch, tmp_path / "ve", bridge_verr)
    with monkeypatch.context() as mp:
        mp.setattr(runs, "evaluate_verdict", Mock(side_effect=RuntimeError("verdict bug")))
        res_ve = runs.run("protocol", "live-demo", streamless_proto, "live")
        assert res_ve["state"] == "error"
        assert "verdict bug" in res_ve["error"]
        assert len(res_ve["rows"]) == 2
        assert runs.status(res_ve["run_id"])["state"] == "error"

    # 8. Live traffic, protocol+streams, and native sequencer (unmocked XML check)
    bridge_traf = Mock(spec=TclBridge)

    def eval_traf(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_traffic_live_poll" in cmd:
            return json.dumps({"running": True, "generator_states": {"1/1": "RUNNING"}})
        if "stage2_traffic_live_collect" in cmd:
            return json.dumps([
                {"row_type": "port", "port": "1/2", "rx_sig_frames": 100},
                {
                    "row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2"],
                    "tx_frames": 100, "rx_frames": 100, "frame_loss_pct": 0.0,
                    "rx_by_port": {"1/2": 100},
                },
            ])
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": True, "errors": []},
                "release": {"ports_released": True, "errors": []},
            })
        return "OK"

    bridge_traf.eval.side_effect = eval_traf
    _live_mock_runtime(monkeypatch, tmp_path / "tr", bridge_traf)
    res_tr = runs.run("traffic", "live-demo", {
        "ports": ["1/1", "1/2"],
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 10,
            "mac_src": "00:10:94:00:01:01", "mac_dst": "00:10:94:00:01:02",
        }],
        "expect": {"1/2": "receive"},
        "max_loss_pct": 0.0,
        "duration_sec": 0.05,
    }, "live")
    assert res_tr["state"] == "completed"
    assert res_tr["verdict"] == "PASS"
    assert res_tr["sanity"]["traffic_sent"] is True
    assert res_tr["sanity"]["last_generator_states"] == {"1/1": "RUNNING"}
    assert Path(res_tr["docx"]).is_file()

    # Live traffic with L3 hosts + gateway ARP resolution receipt & failure guard
    def eval_traf_arp(cmd: str, **_kwargs):
        if "stage2_traffic_live_start" in cmd:
            return json.dumps({
                "started": True,
                "kind": "traffic",
                "arp": {
                    "arp_resolved": True, "attempted": 2, "successful": 2, "failed": 0,
                    "ports": [{"port": "1/1", "attempted": 1, "successful": 1, "failed": 0}],
                },
            })
        return eval_traf(cmd, **_kwargs)

    bridge_arp = Mock(spec=TclBridge)
    bridge_arp.eval.side_effect = eval_traf_arp
    _live_mock_runtime(monkeypatch, tmp_path / "tr_arp", bridge_arp)
    res_arp = runs.run("traffic", "live-demo", {
        "ports": ["1/1", "1/2"],
        "hosts": [
            {"port": "1/1", "ip_addr": "192.168.10.2", "gateway": "192.168.10.1",
             "mac_addr": "00:10:94:00:00:11"},
            {"port": "1/2", "ip_addr": "192.168.20.2", "gateway": "192.168.20.1",
             "mac_addr": "00:10:94:00:00:22"},
        ],
        "streams": [{
            "name": "High", "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128,
            "rate_pps": 10, "mac_src": "00:10:94:00:00:11", "l3_protocol": "ipv4",
            "ip_src_addr": "192.168.10.2", "ip_dst_addr": "192.168.20.2",
            "gateway": "192.168.10.1", "ip_dscp": 46,
        }],
        "expect": {"1/2": "receive"},
        "max_loss_pct": 0.0,
        "duration_sec": 0.05,
    }, "live")
    assert res_arp["state"] == "completed"
    assert res_arp["sanity"]["arp"]["arp_resolved"] is True
    assert res_arp["sanity"]["arp"]["successful"] == 2

    def eval_traf_arp_fail(cmd: str, **_kwargs):
        if "stage2_traffic_live_start" in cmd:
            raise RuntimeError(
                "ARP resolution failed (arpnd_status=0, attempted=2, successful=1, failed=1)",
            )
        return eval_traf(cmd, **_kwargs)

    bridge_arp_fail = Mock(spec=TclBridge)
    bridge_arp_fail.eval.side_effect = eval_traf_arp_fail
    _live_mock_runtime(monkeypatch, tmp_path / "tr_arp_fail", bridge_arp_fail)
    res_arp_fail = runs.run("traffic", "live-demo", {
        "ports": ["1/1", "1/2"],
        "streams": [{
            "name": "High", "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128,
            "rate_pps": 10, "mac_src": "00:10:94:00:00:11", "l3_protocol": "ipv4",
            "ip_src_addr": "192.168.10.2", "ip_dst_addr": "192.168.20.2",
            "gateway": "192.168.10.1",
        }],
        "duration_sec": 0.05,
    }, "live")
    assert res_arp_fail["state"] == "error"
    assert "ARP resolution failed" in res_arp_fail["error"]
    assert res_arp_fail["sanity"]["ports_released"] is True

    # Protocol WITH companion stream in live mode
    bridge_ps = Mock(spec=TclBridge)

    def eval_ps(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_protocol_live_poll" in cmd:
            return json.dumps({"all_up": True, "sessions": []})
        if "stage2_traffic_live_poll" in cmd:
            return json.dumps({"running": True, "generator_states": {"1/1": "RUNNING"}})
        if "stage2_protocol_live_collect" in cmd:
            return json.dumps([
                {"row_type": "protocol", "protocol": "ospf", "port": "1/1", "adjacency_status": "FULL"},  # noqa: E501
                {"row_type": "protocol", "protocol": "ospf", "port": "1/2", "adjacency_status": "FULL"},  # noqa: E501
                {"row_type": "port", "port": "1/2", "rx_sig_frames": 50},
            ])
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": True, "errors": []},
                "release": {"ports_released": True, "errors": []},
            })
        return "OK"

    bridge_ps.eval.side_effect = eval_ps
    _live_mock_runtime(monkeypatch, tmp_path / "ps", bridge_ps)
    res_ps = runs.run("protocol", "live-demo", {**_multi_ospf_payload(), "duration_sec": 0.05}, "live")  # noqa: E501
    assert res_ps["state"] == "completed"
    assert res_ps["verdict"] == "PASS"
    assert res_ps["sanity"]["traffic_sent"] is True

    # Native sequencer live run using real unmocked XML verification (eff XML + check_objects mock)
    nat_model = native_plan.ErroredFramesFiltering.model_validate({
        "kind": "errored_frames_filtering", "ports": ["1/1", "1/2"], "traffic_pattern": "PAIR",
        "duration_sec": 10, "loads_pct": [10], "trials": 1,
        "enable_crc": True, "enable_undersize": False, "enable_oversize": False,
        "threshold": {"metric": "rx_error_frames", "comparison": "at_most", "value": 0},
    })
    nat_pv = native_plan.preview("live-demo", nat_model, mode="live")
    _, nat_claimed, _ = native_plan.claim_entry(nat_pv["plan_id"], True)

    bridge_nat = Mock(spec=TclBridge)

    def eval_nat(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            _build_errored_filtering_xml(manifest.with_name("pending.xml"), nat_claimed)
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_native_live_kind" in cmd:
            return "sequencer"
        if "stage2_sequencer_live_poll" in cmd:
            return json.dumps({"running": False, "state": "IDLE"})
        if "stage2_native_live_collect" in cmd:
            return json.dumps([{"error_type": "CRC", "rx_sig_frames": 0}])
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": True, "errors": []},
                "release": {"ports_released": True, "errors": []},
            })
        return "OK"

    bridge_nat.eval.side_effect = eval_nat
    _live_mock_runtime(monkeypatch, tmp_path / "na", bridge_nat)
    with monkeypatch.context() as mp_nat:
        mp_nat.setattr(
            runs,
            "check_objects_export",
            Mock(return_value={
                "consumed_aliases": [], "created_by_perform": {}, "unverified_args": [],
            }),
        )
        res_nat = runs.run("native", "live-demo", nat_claimed, "live")
    assert res_nat["state"] == "completed"
    assert res_nat["verdict"] == "PASS"
    assert res_nat["sanity"]["xml_fields_verified"] is True
    assert Path(res_nat["docx"]).is_file()


def test_cancel_before_open_is_not_an_observed_live_stop(monkeypatch, tmp_path):
    bridge = Mock(spec=TclBridge)
    _live_mock_runtime(monkeypatch, tmp_path, bridge)

    def cancel_while_starting():
        with runs._lock:
            (job,) = runs._jobs.values()
            runs._mark_cancelled(job)

    bridge.start.side_effect = cancel_while_starting
    result = runs.run("rfc2544", "live-demo", {"ports": ["1/1", "1/2"]}, "live")
    assert result["state"] == "cancelled"
    assert "stopped_observed" not in result["sanity"]
    bridge.eval.assert_not_called()


def test_live_xml_without_receipt_cannot_confirm_traffic_or_release(monkeypatch, tmp_path):
    monkeypatch.setattr(runs, "RUNS", tmp_path)
    folder = tmp_path / "20261201T000000Z-abcdef012345"
    folder.mkdir()
    (folder / "params.json").write_text('{"mode":"live"}', encoding="utf-8")
    (folder / "config.xml").write_text("<StcSystem/>", encoding="utf-8")
    result = runs.status(folder.name)
    assert result["state"] == "error"
    assert result["sanity"] == {}
    assert "unknown" in result["error"]


@pytest.mark.parametrize("stopped", [True, False])
@pytest.mark.parametrize("released", [True, False])
def test_live_cancel_requires_observed_stop_and_release(monkeypatch, tmp_path, stopped, released):
    params = RFC2544(ports=["1/1", "1/2"], test_type="throughput").model_dump(
        mode="json", exclude_none=True,
    )
    monkeypatch.setattr(runs, "_verify_export", Mock(return_value={"xml_fields_verified": True}))
    bridge_cf = Mock(spec=TclBridge)
    cf_poll = threading.Event()

    def eval_cf(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return LIVE_LINKS
        if "stage2_sequencer_live_poll" in cmd:
            cf_poll.set()
            return json.dumps({"running": True, "state": "RUNNING"})
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": stopped, "errors": []},
                "release": {"ports_released": released, "errors": [] if released else ["locked"]},
            })
        return "OK"

    bridge_cf.eval.side_effect = eval_cf
    _live_mock_runtime(monkeypatch, tmp_path / "cf", bridge_cf)
    out_cf: dict = {}
    w_cf = threading.Thread(target=lambda: out_cf.update(runs.run("rfc2544", "live-demo", params, "live")))  # noqa: E501
    w_cf.start()
    assert cf_poll.wait(timeout=3)
    runs.panic()
    w_cf.join(timeout=5)
    assert runs.status(out_cf["run_id"]) == out_cf
    assert out_cf["cancelled"] is True
    assert out_cf["state"] == ("stopped" if stopped and released else "error")
    assert out_cf["sanity"]["stopped_observed"] is stopped
    assert out_cf["sanity"]["ports_released"] is released
    if not stopped:
        assert "Live stop not confirmed" in out_cf["error"]
    if not released:
        assert "Port release not confirmed" in out_cf["error"]
    runs.TclBridge.assert_called_once()


def test_vendor_tcl_json_map_keys_are_not_double_quoted(tmp_path):
    """Regression: live generator_states / analyzer_states / rx_by_port keys must be '1/1', not '\"1/1\"'."""  # noqa: E501
    from spirent_mcp.vendor_runtime import discover_runtime

    runtime = discover_runtime()
    cwd = tmp_path / "tcl"
    cwd.mkdir()
    env = runtime.environment(cwd)
    env["STC_DEFER_PACKAGE_LOAD"] = "1"
    bridge = TclBridge(str(runtime.tclsh), str(runtime.app), env=env, cwd=cwd, boot_timeout=30)
    try:
        bridge.start()
        session_tcl = (runs.VENDOR / "session.tcl").read_text(encoding="utf-8")
        traffic_tcl = (runs.VENDOR / "traffic.tcl").read_text(encoding="utf-8")
        bridge.eval(session_tcl + "\n" + traffic_tcl, timeout_s=30, start_if_needed=False)
        stub = r"""
        namespace eval ::stc {
            proc get {h attr} {
                switch -- "$h:$attr" {
                    "system1:-children-Sequencer" {return "seq1"}
                    "seq1:-State" {return "IDLE"}
                    "system1:-children-Project" {return "project1"}
                    "project1:-children-Port" {return "port1"}
                    "port1:-Location" {return "//10.0.0.1/1/1"}
                    "port1:-children-Generator" {return "gen1"}
                    "gen1:-State" {return "STOPPED"}
                    "port1:-children-Analyzer" {return "ana1"}
                    "ana1:-State" {return "STOPPED"}
                    default {return ""}
                }
            }
            proc perform {cmd args} {
                if {$cmd eq "GetObjectsCommand"} {return [dict create -ObjectList {}]}
                error "unexpected command: $cmd"
            }
        }
        set stop_out [stage2_live_stop {port1} {1/1}]
        set poll_out [stage2_traffic_live_poll {port1}]
        stage2_json_obj [list stop $stop_out poll $poll_out]
        """
        parsed = json.loads(bridge.eval(stub, timeout_s=15, start_if_needed=False))
        assert parsed["stop"]["stopped_observed"] is True
        assert parsed["stop"]["generator_states"] == {"1/1": "STOPPED"}
        assert parsed["stop"]["analyzer_states"] == {"1/1": "STOPPED"}
        assert parsed["poll"]["generator_states"] == {"1/1": "STOPPED"}

        # Protocol stop can restart an idle analyzer. Verify the final state after AnalyzerStop.
        protocol_stop = r"""
        proc stage2_checked {result} {return $result}
        namespace eval ::sth {
            proc emulation_ospf_control {args} {
                if {[dict get $args -mode] ne "stop"} {error "expected OSPF stop"}
                set ::analyzer RUNNING
            }
        }
        rename ::stc::get ::stc::get_idle
        proc ::stc::get {h attr} {
            if {"$h:$attr" eq "ana1:-State"} {return $::analyzer}
            return [::stc::get_idle $h $attr]
        }
        proc ::stc::perform {cmd args} {
            if {$cmd eq "GetObjectsCommand"} {
                set ospf [expr {[dict get $args -ClassName] eq "Ospfv2RouterConfig"}]
                return [dict create -ObjectList [expr {$ospf ? "ospf1" : ""}]]
            }
            if {$cmd ne "AnalyzerStop" || $args ne "-AnalyzerList ana1"} {error "unexpected $cmd"}
            set ::analyzer $::readback
        }
        set results {}
        foreach readback {STOPPED RUNNING} {
            set analyzer STOPPED
            lappend results [stage2_live_stop {port1} {1/1}]
        }
        stage2_json_arr $results
        """
        stopped, stuck = json.loads(bridge.eval(protocol_stop, timeout_s=15, start_if_needed=False))
        assert stopped["stopped_observed"] and stopped["analyzer_states"] == {"1/1": "STOPPED"}
        assert stuck["stopped_observed"] is False and stuck["analyzer_states"] == {"1/1": "RUNNING"}
        assert not stuck["errors"]

        # Sequencer -State WAIT must be treated as running and stopped by stage2_live_stop.
        wait_stub = r"""
        namespace eval ::stc {
            variable seq_state "WAIT"
            proc get {h attr} {
                variable seq_state
                switch -- "$h:$attr" {
                    "system1:-children-Sequencer" {return "seq1"}
                    "seq1:-State" {return $seq_state}
                    "seq1:-TestState" {return "NONE"}
                    "seq1:-CurrentCommand" {return "cmd1"}
                    "system1:-children-Project" {return "project1"}
                    "port1:-children-Generator" {return "gen1"}
                    "port1:-children-Analyzer" {return "ana1"}
                    "gen1:-State" - "ana1:-State" {return "STOPPED"}
                    default {return ""}
                }
            }
            proc perform {cmd args} {
                variable seq_state
                if {$cmd eq "SequencerStop"} {set seq_state "IDLE"}
                if {$cmd eq "GetObjectsCommand"} {return [dict create -ObjectList {}]}
                return [dict create -State COMPLETED]
            }
        }
        set poll_wait [stage2_sequencer_live_poll]
        set stop_wait [stage2_live_stop {port1} {1/1}]
        set poll_idle [stage2_sequencer_live_poll]
        stage2_json_obj [list poll_wait $poll_wait stop_wait $stop_wait poll_idle $poll_idle]
        """
        seq_res = json.loads(bridge.eval(wait_stub, timeout_s=15, start_if_needed=False))
        assert seq_res["poll_wait"]["running"] is True
        assert seq_res["poll_wait"]["state"] == "WAIT"
        assert seq_res["stop_wait"]["stopped_observed"] is True
        assert seq_res["stop_wait"]["sequencer_state"] == "IDLE"
        assert seq_res["poll_idle"]["running"] is False

        # Unknown, missing and unreadable states are never evidence of a stop.
        fail_stub = r"""
        namespace eval ::stc {
            rename get get_known
            proc get {h attr} {
                if {"$h:$attr" eq $::missing} {error "missing $::missing"}
                return [get_known $h $attr]
            }
        }
        set results {}
        foreach missing {seq1:-State port1:-children-Generator gen1:-State ana1:-State} {
            lappend results [stage2_live_stop {port1} {1/1}]
        }
        lappend results [stage2_live_stop {} {1/1}]
        stage2_json_arr $results
        """
        failed = json.loads(bridge.eval(fail_stub, timeout_s=15, start_if_needed=False))
        assert all(row["stopped_observed"] is False and row["errors"] for row in failed)
        assert "missing seq1:-State" in failed[0]["errors"][0]
        assert failed[2]["generator_states"] == {"1/1": ""}
        assert failed[3]["analyzer_states"] == {"1/1": ""}

        # Regression: 100% loss (rx_frames=0) must not be masked by DroppedFrameCount=0.
        loss_stub = r"""
        namespace eval ::stc {
            proc get {h attr} {
                switch -- "$h:$attr" {
                    "port1:-Location" {return "//10.0.0.1/1/1"}
                    "port2:-Location" {return "//10.0.0.1/1/2"}
                    "port1:-children-Generator" {return ""}
                    "port1:-children-Analyzer" {return ""}
                    "port2:-children-Generator" {return ""}
                    "port2:-children-Analyzer" {return ""}
                    "port1:-children-StreamBlock" {return "sb1"}
                    "port2:-children-StreamBlock" {return ""}
                    "sb1:-Name" {return "StreamBlock 1"}
                    "sb1:-ExpectedRx-targets" {return "port2"}
                    "sb1:-children-TxStreamResults" {return "txr1"}
                    "txr1:-FrameCount" {return "512"}
                    "txr1:-ExpectedRxFrameCount" {return "512"}
                    "sb1:-children-RxStreamSummaryResults" {return "rxr1"}
                    "rxr1:-FrameCount" {return "0"}
                    "rxr1:-DroppedFrameCount" {return "0"}
                    "rxr1:-DroppedFramePercent" {return "0"}
                    "rxr1:-summaryresultchild-Targets" {return ""}
                    default {return ""}
                }
            }
        }
        namespace eval ::sth {
            proc traffic_stats {args} {
                set tx [list tx [list total_pkts 1024]]
                set rx [list rx [list total_pkts 0]]
                return [list [list status 1] [list port1 [list stream [list sb1 $tx $rx]]]]
            }
        }
        stage2_traffic_live_collect {port1 port2}
        """
        rows = json.loads(bridge.eval(loss_stub, timeout_s=15, start_if_needed=False))
        srow = [r for r in rows if r.get("row_type") == "stream"][0]
        assert srow["tx_frames"] == 512
        assert srow["rx_frames"] == 0
        assert srow["frame_lost"] == 512.0
        assert srow["frame_loss_pct"] == 100.0

        # Missing analyzer results and unreadable counts must not produce a measured zero.
        assert rows[1]["rx_sig_frames"] is None
        unreadable = r"""
        rename ::stc::get ::stc::get_saved
        proc ::stc::get {h attr} {
            if {$attr eq "-FrameCount"} {error "counts unavailable"}
            return [::stc::get_saved $h $attr]
        }
        proc ::sth::traffic_stats {args} {error "no HLT statistics"}
        stage2_traffic_live_collect {port1 port2}
        """
        missing = json.loads(bridge.eval(unreadable, timeout_s=15, start_if_needed=False))
        assert missing[-1]["tx_frames"] is None and missing[-1]["rx_frames"] is None
        assert missing[-1]["frame_loss_pct"] is None

        # A successful cleanup still needs an availability readback. Never release by location.
        release_stub = r"""
        proc stage2_checked {result} {return $result}
        proc ::sth::cleanup_session {args} {
            if {$::reply eq "failed"} {error "cleanup failed"}
        }
        proc stage2_probe_chassis {chassis required action} {
            if {$action ne "released" || $required ne "1/1 1/2"} {error "wrong scope"}
            if {$::reply eq "busy"} {error "still owned"}
            return 2
        }
        proc ::stc::perform {cmd args} {lappend ::calls $cmd}
        set calls {}
        set results {}
        foreach reply {busy failed available} {
            lappend results [stage2_live_release "10.0.0.10" {1/1 1/2} {port1 port2}]
        }
        stage2_json_obj [list results [stage2_json_arr $results] \
            calls [stage2_json_str $calls]]
        """
        receipt = json.loads(bridge.eval(release_stub, timeout_s=15, start_if_needed=False))
        busy, failed, released = receipt["results"]
        assert not busy["ports_released"] and "still owned" in busy["errors"][0]
        assert not failed["ports_released"] and "cleanup failed" in failed["errors"][0]
        assert released["ports_released"] is True
        assert not receipt["calls"]
    finally:
        bridge.close()


def test_private_lab_file_limits_inventory(monkeypatch, tmp_path):
    path = tmp_path / "lab.json"
    peers = {"2/13": ["Switch", "Gi1/0/2"]}
    profile = {"chassis": "192.0.2.25", "ports": ["2/13"], "mode": "live", "expected_peers": peers}
    path.write_text(json.dumps({"local": profile}), encoding="utf-8-sig")
    monkeypatch.setenv("STC_LABS_FILE", str(path))
    probe = Mock(return_value={"ports": [{"port": "2/13", "available_for_live": True}]})
    monkeypatch.setattr(runs, "_read_chassis", probe)
    assert runs.probe_chassis("local")["available_ports"] == ["2/13"]
    probe.assert_called_once_with("192.0.2.25", ["2/13"], peers, protocol_licenses=False)
    wiring = verdict.build_wiring_summary(profile, "traffic", {"ports": profile["ports"]})
    assert wiring["ports"][0]["expected_peer"] == peers["2/13"]


def test_configured_chassis_and_live_speed_detection(monkeypatch, tmp_path):
    import asyncio

    assert runs.parse_line_speed_bps("SPEED_100M") == 100_000_000
    assert runs.parse_line_speed_bps("SPEED_1G") == 1_000_000_000
    assert runs.parse_line_speed_bps("SPEED_2_5G") == 2_500_000_000
    assert runs.parse_line_speed_bps("SPEED_10G") == 10_000_000_000
    assert runs.parse_line_speed_bps("None") is None

    from spirent_mcp.core.errors import MCPError

    monkeypatch.setattr(runs, "discover_runtime", lambda: pytest.fail("unexpected vendor access"))
    with pytest.raises(ValueError, match="Unknown lab"):
        asyncio.run(server.stc_labs(chassis="192.0.2.11"))
    with pytest.raises(ValueError, match="Unknown lab"):
        runs.resolve_lab_profile("192.0.2.11", ["1/1"], "live")
    with pytest.raises(ValueError, match="configured for mode"):
        runs.probe_chassis("offline-demo")
    monkeypatch.setattr(runs, "labs", lambda: LIVE_LAB)
    with pytest.raises(MCPError, match="E_PORT_NOT_ALLOWLISTED"):
        runs.resolve_lab_profile("10.0.0.10", ["1/5"], "live")

    async def exercise_server():
        with pytest.raises(ValueError, match="confirmed_by_user=True"):
            await server.stc_rfc2544(
                lab="10.0.0.10",
                params=RFC2544(ports=["1/1", "1/2"], test_type="throughput"),
                mode="live",
                confirmed_by_user=False,
            )

        pv = await server.stc_api(server.Preview(
            action="plan",
            lab="10.0.0.10",
            mode="live",
            plan={
                "kind": "broadcast_forwarding",
                "ports": ["1/1", "1/2", "1/3"],
                "frame_sizes": [128],
                "duration_sec": 5,
                "min_pct": 10,
                "initial_pct": 50,
                "max_pct": 90,
            },
        ))
        assert pv["wiring"]["chassis"] == "10.0.0.10"
        assert pv["wiring"]["ports"][0]["chassis_location"] == "10.0.0.10/1/1"

    asyncio.run(exercise_server())

    # Live link speed updates sanity.detected_port_speed_bps & wiring only when UP
    bridge = Mock(spec=TclBridge)

    def eval_speed(cmd: str, **_kwargs):
        if "stage2_save" in cmd:
            (manifest,) = runs.RUNS.glob("*/params.json")
            manifest.with_name("pending.xml").write_bytes(b"<StcSystem/>")
            return "SaveAsXml COMPLETED"
        if "stage2_live_attach_and_status" in cmd:
            return json.dumps([
                {"port": "1/1", "online": "true", "link_status": "UP",
                 "line_speed_status": "SPEED_100M"},
                {"port": "1/2", "online": "true", "link_status": "ERROR",
                 "line_speed_status": "SPEED_10M"},
            ])
        if "stage2_live_release" in cmd:
            return json.dumps({
                "stop": {"stopped_observed": True, "errors": []},
                "release": {"ports_released": True, "errors": []},
            })
        return "OK"

    bridge.eval.side_effect = eval_speed
    _live_mock_runtime(monkeypatch, tmp_path / "spd", bridge)
    monkeypatch.setitem(LIVE_LAB["live-demo"], "port_speed_bps", {})
    monkeypatch.setattr(runs, "check_traffic_export", lambda _p, _q: ["1/1 -> 1/2"])
    monkeypatch.setattr(runs, "traffic_verified_scope", lambda _q: ["ports"])
    monkeypatch.setattr(runs, "LIVE_POLL_SECONDS", 0.01)
    res = runs.run("traffic", "10.0.0.10", {
        "ports": ["1/1", "1/2"],
        "duration_sec": 0.02,
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 10,
            "mac_src": "00:10:94:00:01:01", "mac_dst": "00:10:94:00:02:01",
        }],
        "expect": {"1/2": "receive"},
    }, "live")
    assert res["state"] == "error" and "1/2" in res["error"]
    assert res["sanity"]["traffic_sent"] is False and res["sanity"]["ports_released"]
    assert not any("stage2_traffic_live_start" in c.args[0] for c in bridge.eval.call_args_list)
    assert res["sanity"]["detected_port_speed_bps"] == {"1/1": 100_000_000, "1/2": None}
    wiring_ports = {p["port"]: p["port_speed_bps"] for p in res["sanity"]["wiring"]["ports"]}
    assert wiring_ports == {"1/1": 100_000_000, "1/2": None}


def test_python_sqlite_live_results_reader_preserves_reals_and_nulls(tmp_path):
    import sqlite3

    from spirent_mcp import live_results

    db = tmp_path / "Result_Summary.db"
    with sqlite3.connect(db) as con:
        con.execute(
            "CREATE TABLE Rfc2544ThroughputPerFrameSizeResult ("
            "TrialNum INT, FrameSize INT, IntendedLoad REAL, OfferedLoad REAL, "
            "ThroughputRate REAL, ForwardingRate REAL, MbpsLineRate REAL, "
            "PercentLoss REAL, MinLatency REAL, AvgLatency REAL, MaxLatency REAL)"
        )
        con.execute(
            "INSERT INTO Rfc2544ThroughputPerFrameSizeResult VALUES "
            "(1, 64, 100.0, 100.0, 100.0, 297619.04, 200.0, 0.0, 16.67, 17.05, NULL)"
        )
        con.execute(
            "CREATE TABLE Rfc2889ForwardingPerFrameSizeResult ("
            "IterationNum INT, FrameSize INT, OfferedPCTLoad REAL, ForwardingRate REAL, "
            "Throughput REAL, TxFrameCount INT, RxFrameCount INT, Result TEXT)"
        )
        con.execute(
            "INSERT INTO Rfc2889ForwardingPerFrameSizeResult VALUES "
            "(1, 64, 100.0, 297616.38, 100.0, 892858, 892858, 'Passed')"
        )
        con.execute(
            "CREATE TABLE Rfc2889BroadcastFrameForwardingPerFrameSizeResult ("
            "IterationNum INT, FrameSize INT, OfferedPCTLoad REAL, ForwardingRate REAL, "
            "Throughput REAL, TxFrameCount INT, RxFrameCount INT, Result TEXT)"
        )
        con.execute(
            "INSERT INTO Rfc2889BroadcastFrameForwardingPerFrameSizeResult VALUES "
            "(1, 128, 50.0, 148809.5, 100.0, 5000, 5000, 'PASSED')"
        )
    assert live_results.find_summary_db(tmp_path) == db
    bench = live_results.collect_bench_rows(db, "rfc2544", {"test_type": "throughput"})
    assert bench == [{
        "trial": 1,
        "frame_size": 64,
        "intended_load": 100,
        "offered_load": 100,
        "throughput_pct": 100,
        "throughput_fps": 297619.04,
        "throughput_mbps": 200,
        "frame_loss_pct": 0,
        "min_latency_us": 16.67,
        "avg_latency_us": 17.05,
    }]
    fwd = live_results.collect_bench_rows(db, "rfc2889", {"test_type": "forwarding"})
    assert fwd[0]["forwarding_fps"] == 297616.38
    assert fwd[0]["throughput_pct"] == 100
    nat = live_results.collect_native_rows(db, {"kind": "broadcast_forwarding"})
    assert nat[0]["forwarding_fps"] == 148809.5
    assert nat[0]["throughput_pct"] == 100
    assert nat[0]["vendor_result"] == "PASSED"
