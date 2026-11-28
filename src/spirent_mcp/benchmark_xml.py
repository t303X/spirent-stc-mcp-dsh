"""Compare an offline TestCenter benchmark XML export against its params.json."""

from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path

from .traffic_xml import check_headers

CONFIGS = {
    "throughput": "Rfc2544Throughput",
    "latency": "Rfc2544Latency",
    "frame_loss": "Rfc2544FrameLoss",
    "back_to_back": "Rfc2544BackToBackFrames",
    "forwarding": "Rfc2889Forwarding",
    "max_forwarding": "Rfc2889MaxForwardingRate",
    "addr_caching": "Rfc2889AddrCachingCapacity",
    "addr_learning": "Rfc2889AddrLearningRate",
}


def verify(actual, expected, label: str) -> None:
    if actual != expected:
        raise ValueError(f"{label}: expected {expected!r}, got {actual!r}")


def number_fields(node: ET.Element, expected: dict) -> None:
    for name, value in expected.items():
        verify(Decimal(node.attrib[name]), Decimal(str(value)), f"{node.tag}.{name}")


def number_list(node: ET.Element, attr: str, expected: list) -> None:
    verify(
        [Decimal(value) for value in node.attrib[attr].split()],
        [Decimal(str(value)) for value in expected],
        f"{node.tag}.{attr}",
    )


def targets(node: ET.Element, relation: str) -> list[str]:
    return [r.attrib["target"] for r in node.findall(f"Relation[@type='{relation}']")]


def xml_root(xml_path: Path) -> ET.Element:
    raw = xml_path.read_bytes()
    declaration = re.search(rb'encoding\s*=\s*["\']([^"\']+)', raw[:100])
    return ET.fromstring(raw.decode(declaration[1].decode("ascii")) if declaration else raw)


def check_broadcast_export(xml_path: Path, params: dict) -> None:
    """Verify the native broadcast benchmark's executable export and endpoint bindings."""
    root = xml_root(xml_path)
    name = "Rfc2889BroadcastFrameForwarding"
    project = root.find("Project")
    sequencer = root.find("Sequencer")
    if project is None or sequencer is None:
        raise ValueError("Missing project or sequencer in native broadcast export")
    config = project.find(name + "Config")
    sequence = sequencer.find(name + "SequencerGroupCommand")
    command = None if sequence is None else sequence.find(name + "Command")
    clone = None if command is None else command.find(name + "Config")
    if config is None or clone is None:
        raise ValueError("Missing native broadcast configuration or sequencer command")
    verify(sequencer.attrib["CommandList"].split(), [sequence.attrib["id"]], "broadcast sequence")

    rates = {"RateLowerLimit": params["min_pct"], "RateUpperLimit": params["max_pct"]}
    for node in (config, clone):
        verify(node.attrib["FrameSizeIterationMode"], "CUSTOM", "broadcast frame-size mode")
        number_list(node, "CustomFrameSizeList", params["frame_sizes"])
        verify(node.attrib["DurationMode"], "SECONDS", "broadcast duration mode")
        verify(node.attrib["SearchMode"], "BINARY", "broadcast search mode")
        verify(node.attrib["DisplayLoadUnit"], "PERCENT_LINE_RATE", "broadcast load unit")
        number_fields(node, {**rates, "RateInitial": params["initial_pct"],
                             "DurationSeconds": params["duration_sec"]})

    frames = sequence.find(".//BenchmarkIterateFrameSizeCommand")
    load = sequence.find(".//BenchmarkThroughputLoadSizeCommand")
    duration = sequence.find(".//SetDurationCommand")
    if frames is None or load is None or duration is None:
        raise ValueError("Missing broadcast frame-size, load or duration sequencer step")
    verify(frames.attrib["FrameSizeType"], "CUSTOM", "sequencer frame-size mode")
    number_list(frames, "CustomFrameSizeList", params["frame_sizes"])
    verify(load.attrib["SearchMode"], "BINARY", "sequencer search mode")
    verify(load.attrib["LoadUnits"], "PERCENT_LINE_RATE", "sequencer load unit")
    # TestCenter 5.18 serializes the initial rate of this sequencer step as InitalRate.
    number_fields(load, {**rates, "InitalRate": params["initial_pct"]})
    verify(duration.attrib["DurationMode"], "SECONDS", "sequencer duration mode")
    number_fields(duration, {"DurationSeconds": params["duration_sec"]})

    objects = {node.attrib["id"]: node for node in root.iter() if "id" in node.attrib}
    ports = {"/".join(port.attrib["Location"].rsplit("/", 2)[-2:]): port
             for port in project.findall("Port")}
    verify(set(ports), set(params["ports"]), "broadcast port locations")
    port_ids = []
    endpoint_ids = []
    for location in params["ports"]:
        port = ports[location]
        (affiliation,) = port.findall("Relation[@type='AffiliationPort']")
        device_id = affiliation.attrib["source"]
        device = objects[device_id]
        verify(device.tag, "EmulatedDevice", f"{location} device")
        (endpoint,) = device.findall("EthIIIf")
        port_ids.append(port.attrib["id"])
        endpoint_ids.append(endpoint.attrib["id"])
    (group_id,) = targets(config, "TrafficDescriptorGroupBinding")
    (descriptor,) = objects[group_id].findall("TrafficDescriptor")
    verify(descriptor.attrib["TrafficPattern"], "BROADCAST", "broadcast traffic pattern")
    verify(targets(descriptor, "SrcBinding"), endpoint_ids[:1], "broadcast TX interface")
    verify(sorted(targets(descriptor, "DstBinding")), sorted(endpoint_ids[1:]),
           "broadcast RX interfaces")
    (stream_id,) = command.attrib["StreamBlockList"].split()
    verify(targets(descriptor, "StreamBlockBinding"), [stream_id], "broadcast stream binding")
    stream = objects[stream_id]
    verify(stream.tag, "StreamBlock", "broadcast stream object")
    children = [(port, child) for port in project.findall("Port")
                for child in port.findall("StreamBlock")
                if targets(child, "AffiliationStreamBlock") == [stream_id]]
    verify({port.attrib["id"] for port, _ in children}, {port_ids[0]}, "broadcast source port")
    for block in [stream, *(child for _, child in children)]:
        verify(targets(block, "SrcBinding"), endpoint_ids[:1], "stream TX interface")
        verify(sorted(targets(block, "ExpectedRx")), sorted(port_ids[1:]), "stream RX ports")
        frame = ET.fromstring(block.attrib["FrameConfig"])
        dst = frame.findtext("./config/pdus/pdu[@pdu='ethernet:EthernetII']/dstMac", default="")
        verify(dst.lower(), "ff:ff:ff:ff:ff:ff", "stream broadcast destination MAC")


def check_export(xml_path: Path, params: dict) -> None:
    root = xml_root(xml_path)
    project = root.find("Project")
    kind = params["test_type"]
    name = CONFIGS[kind]
    config = project.find(name + "Config")
    command = root.find(f".//{name}Command[{name}Config]")
    if config is None or command is None:
        raise ValueError(f"Missing {name} configuration or sequencer command")

    if kind == "throughput":
        group_path = "./Sequencer/Rfc2544ThroughputSequencerGroupCommand"
        (iteration,) = root.findall(group_path + "//BenchmarkIterateFrameSizeCommand")
        verify(iteration.attrib["FrameSizeType"], "CUSTOM", "throughput sequencer frame-size mode")
        number_list(iteration, "CustomFrameSizeList", params["frame_sizes"])

    objects = {node.attrib["id"]: node for node in root.iter() if "id" in node.attrib}
    by_location = {
        "/".join(port.attrib["Location"].rsplit("/", 2)[-2:]): port
        for port in project.findall("Port")
    }
    verify(set(by_location), set(params["ports"]), "configured port locations")
    port_ids = [by_location[location].attrib["id"] for location in params["ports"]]
    source, destination = port_ids[:2]
    group = objects[targets(config, "TrafficDescriptorGroupBinding")[0]]
    descriptor = group.find("TrafficDescriptor")
    clone = command.find(name + "Config")
    for test_config in (config, clone):
        if kind == "throughput":
            number_fields(test_config, {"AcceptableFrameLoss": 0})
        verify(test_config.attrib["FrameSizeIterationMode"], "CUSTOM", "frame-size mode")
        number_list(test_config, "CustomFrameSizeList", params["frame_sizes"])
        number_fields(test_config, {"NumOfTrials": params["trials"]})
        if "duration_sec" in params:
            verify(test_config.attrib["DurationMode"], "SECONDS", "duration mode")
            number_fields(test_config, {"DurationSeconds": params["duration_sec"]})
        if "search" in params:
            search = params["search"]
            verify(test_config.attrib["SearchMode"], search["mode"].upper(), "search mode")
            verify(test_config.attrib["DisplayLoadUnit"], "PERCENT_LINE_RATE", "search load unit")
            number_fields(
                test_config,
                {
                    "RateLowerLimit": search["min_pct"],
                    "RateInitial": search["start_pct"],
                    "RateUpperLimit": search["max_pct"],
                    "Resolution": search["resolution_pct"],
                    "RateStep": search["step_pct"],
                },
            )
        if "loads_pct" in params or "rate_pct" in params:
            loads = params["loads_pct"] if "loads_pct" in params else [params["rate_pct"]]
            verify(test_config.attrib["LoadType"], "CUSTOM", "load mode")
            verify(test_config.attrib["LoadUnits"], "PERCENT_LINE_RATE", "load unit")
            number_list(test_config, "CustomLoadList", loads)
        if "address_count" in params:
            count = params["address_count"]
            number_fields(
                test_config,
                {
                    "MinNumAddrs": count["min_count"],
                    "InitialNumAddrs": count["initial_count"],
                    "MaxNumAddrs": count["max_count"],
                    "LearningRate": count["learning_rate_fps"],
                },
            )
        if "learning_rate" in params:
            rate = params["learning_rate"]
            number_fields(
                test_config,
                {
                    "MacAddrCount": rate["mac_count"],
                    "MinLearningRate": rate["min_fps"],
                    "InitialLearningRate": rate["initial_fps"],
                    "MaxLearningRate": rate["max_fps"],
                },
            )
    verify(
        descriptor.attrib["EnableBidirectionalTraffic"],
        "TRUE" if params["direction"] == "bidirectional" else "FALSE",
        "traffic direction",
    )
    if "stream" in params:
        (stream_id,) = command.attrib["StreamBlockList"].split()
        verify(clone.attrib["UseExistingStreamBlocks"], "TRUE", "supplied stream mode")
        profile = clone.find("Rfc2544StreamBlockProfile")
        verify(profile.attrib["StreamBlockList"].split(), [stream_id], "configured stream profile")
        stream = by_location[params["ports"][0]].find(f"StreamBlock[@id='{stream_id}']")
        if stream is None:
            raise ValueError("Supplied stream does not belong to the requested source port")
        verify(targets(stream, "ExpectedRx"), [destination], "supplied stream destination")
        verify(stream.attrib["FrameLengthMode"], "FIXED", "supplied stream frame mode")
        number_fields(stream, {"FixedFrameLength": params["frame_sizes"][0]})
        load = objects[targets(stream, "AffiliationStreamBlockLoadProfile")[0]]
        verify(load.attrib["LoadUnit"], "PERCENT_LINE_RATE", "supplied stream load unit")
        if "search" in params:
            rate = params["search"]["start_pct"]
        elif "loads_pct" in params:
            rate = params["loads_pct"][0]
        else:
            rate = params["rate_pct"]
        number_fields(load, {"Load": rate})
        check_frame(stream, params["stream"])
    else:
        verify(targets(descriptor, "SrcBinding"), [source], "benchmark source")
        verify(targets(descriptor, "DstBinding"), [destination], "benchmark destination")
    if len(port_ids) == 3:
        monitor = port_ids[2:]
        verify(targets(descriptor, "MonitorPortBinding"), monitor, "monitor port binding")
        verify(command.attrib["MonitorPortList"].split(), monitor, "command monitor port")
        writers = root.findall(".//BenchmarkRfc2889ResultsWriteIterationCommand")
        verify(
            [w.attrib["MonitorPortList"].split() for w in writers if w.attrib["MonitorPortList"]],
            [monitor],
            "results command monitor port",
        )


def check_frame(stream: ET.Element, params: dict) -> None:
    row = dict(l3_protocol="ipv4", mac_src=params["src_mac"], mac_dst=params["dst_mac"],
               ip_src_addr=params["src_ip"], ip_dst_addr=params["dst_ip"])
    if "vlan_id" in params:
        row.update(vlan_id=params["vlan_id"], vlan_user_priority=params["vlan_pcp"])
    check_headers(stream, row)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "runs", type=Path, nargs="+", help="Run folders with params.json and config.xml"
    )
    args = parser.parse_args()
    for folder in args.runs:
        envelope = json.loads((folder / "params.json").read_text(encoding="utf-8"))
        try:
            check_export(folder / "config.xml", envelope["params"])
        except (ValueError, KeyError, AttributeError) as exc:
            parser.exit(1, f"{folder}: {exc}\n")
        print(f"{envelope['params']['test_type']}: {folder / 'config.xml'}")


if __name__ == "__main__":
    main()
