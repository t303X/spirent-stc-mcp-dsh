"""Compare an offline TestCenter benchmark XML export against its params.json."""

from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from decimal import Decimal
from ipaddress import IPv4Address
from pathlib import Path

from .traffic_xml import check_headers, check_hosts, format_traffic_paths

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
TEST_CASES = {
    "throughput": "TPUT", "latency": "LAT", "frame_loss": "FL", "back_to_back": "B2B",
    "forwarding": "FWD", "max_forwarding": "MFR", "addr_caching": "ACC", "addr_learning": "ALR",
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


def verify_active(node: ET.Element) -> None:
    for field in ("Active", "LocalActive"):
        verify(node.get(field), "TRUE", f"{node.tag}.{field}")


def xml_root(xml_path: Path) -> ET.Element:
    raw = xml_path.read_bytes()
    declaration = re.search(rb'encoding\s*=\s*["\']([^"\']+)', raw[:100])
    return ET.fromstring(raw.decode(declaration[1].decode("ascii")) if declaration else raw)


def _verify_recipe_endpoints(
    root: ET.Element, project: ET.Element, params: dict, label: str,
) -> tuple[dict[str, ET.Element], list[str], list[str], list[str], dict[str, ET.Element]]:
    """Verify per-port EmulatedDevice -> EthIIIf/Ipv4If stack and endpoints for native recipes."""
    objects = {node.attrib["id"]: node for node in root.iter() if "id" in node.attrib}
    ports = {
        "/".join(port.attrib["Location"].rsplit("/", 2)[-2:]): port
        for port in project.findall("Port")
    }
    verify(set(ports), set(params["ports"]), f"{label} port locations")
    port_ids: list[str] = []
    endpoint_ids: list[str] = []
    device_ids: list[str] = []
    endpoint_config = params.get("endpoints")
    macs: list[str] = []
    addresses: list[IPv4Address] = []
    if endpoint_config is not None:
        verify(set(endpoint_config), set(params["ports"]), f"{label} endpoint locations")
    for location in params["ports"]:
        port = ports[location]
        (affiliation,) = port.findall("Relation[@type='AffiliationPort']")
        device_id = affiliation.attrib["source"]
        device = objects[device_id]
        verify(device.tag, "EmulatedDevice", f"{location} device")
        (endpoint,) = device.findall("EthIIIf")
        (ipv4,) = device.findall("Ipv4If")
        mac = bytes.fromhex(re.sub(r"[:.-]", "", endpoint.attrib["SourceMac"]))
        verify(len(mac), 6, f"{location} Ethernet MAC octets")
        source_mac = mac.hex(":")
        address = IPv4Address(ipv4.attrib["Address"])
        port_ids.append(port.attrib["id"])
        endpoint_ids.append(endpoint.attrib["id"])
        device_ids.append(device_id)
        macs.append(source_mac)
        addresses.append(address)
        verify(targets(ipv4, "StackedOnEndpoint"), [endpoint.attrib["id"]],
               f"{location} IPv4 interface stack")
        if endpoint_config is not None:
            expected = endpoint_config[location]
            verify(source_mac, expected["mac"].lower(), f"{location} Ethernet source MAC")
            verify(address, IPv4Address(expected["ipv4"]), f"{location} IPv4 address")
            number_fields(ipv4, {"PrefixLength": expected["prefix_length"]})
            if "gateway" in expected:
                verify(IPv4Address(ipv4.attrib["Gateway"]), IPv4Address(expected["gateway"]),
                       f"{location} IPv4 gateway")
    verify(len(set(endpoint_ids)), len(port_ids), f"distinct {label} Ethernet interfaces")
    verify(len(set(macs)), len(port_ids), f"distinct {label} source MACs")
    verify(len(set(addresses)), len(port_ids), f"distinct {label} IPv4 addresses")
    return ports, port_ids, endpoint_ids, device_ids, objects


def check_broadcast_export(xml_path: Path, params: dict) -> list[str]:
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

    active = list(executable_steps(sequencer))

    rates = {"RateLowerLimit": params["min_pct"], "RateUpperLimit": params["max_pct"]}
    for node in (config, clone):
        verify(node.attrib["FrameSizeIterationMode"], "CUSTOM", "broadcast frame-size mode")
        number_list(node, "CustomFrameSizeList", params["frame_sizes"])
        verify(node.attrib["DurationMode"], "SECONDS", "broadcast duration mode")
        verify(node.attrib["SearchMode"], "BINARY", "broadcast search mode")
        verify(node.attrib["DisplayLoadUnit"], "PERCENT_LINE_RATE", "broadcast load unit")
        number_fields(node, {**rates, "RateInitial": params["initial_pct"],
                             "DurationSeconds": params["duration_sec"]})

    frames = one_step(active, "BenchmarkIterateFrameSizeCommand")
    load = one_step(active, "BenchmarkThroughputLoadSizeCommand")
    duration = one_step(active, "SetDurationCommand")
    writer = one_step(active, "BenchmarkRfc2889ResultsWriteIterationCommand")
    iterations = [one_step(active, "BenchmarkIterateTrialCommand"), frames,
                  one_step(active, "BenchmarkIterateBurstSizeCommand"), load]
    measurement = [duration, *(one_step(active, tag) for tag in (
        "AnalyzerStartCommand", "GeneratorStartCommand", "GeneratorWaitForStopCommand",
        "AnalyzerStopCommand",
    ))]
    ordered_steps = [one_step(active, "BenchmarkTestStartCommand"), *iterations,
                     *measurement, writer, one_step(active, "BenchmarkTestStopCommand")]
    positions = [active.index(node) for node in ordered_steps]
    verify(positions, sorted(positions), "broadcast sequence command order")
    check_iteration_scope(sequence, writer, measurement, iterations)
    verify(writer.attrib["TestCaseType"], "BFF", "broadcast results writer test case")
    verify(sorted(targets(writer, "IterationCommandBinding")),
           sorted(node.attrib["id"] for node in iterations), "broadcast writer iteration bindings")
    verify(frames.attrib["FrameSizeType"], "CUSTOM", "sequencer frame-size mode")
    number_list(frames, "CustomFrameSizeList", params["frame_sizes"])
    verify(load.attrib["SearchMode"], "BINARY", "sequencer search mode")
    verify(load.attrib["LoadUnits"], "PERCENT_LINE_RATE", "sequencer load unit")
    # TestCenter 5.18 serializes the initial rate of this sequencer step as InitalRate.
    number_fields(load, {**rates, "InitalRate": params["initial_pct"]})
    verify(duration.attrib["DurationMode"], "SECONDS", "sequencer duration mode")
    number_fields(duration, {"DurationSeconds": params["duration_sec"]})

    ports, port_ids, endpoint_ids, _, objects = _verify_recipe_endpoints(
        root, project, params, "broadcast",
    )
    macs = [
        bytes.fromhex(re.sub(r"[:.-]", "", objects[eid].attrib["SourceMac"])).hex(":")
        for eid in endpoint_ids
    ]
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
    verify(len(children), 1, "broadcast executable stream count")
    (source, child), = children
    for block in (stream, child):
        verify(targets(block, "SrcBinding"), endpoint_ids[:1], "stream TX interface")
        verify(sorted(targets(block, "ExpectedRx")), sorted(port_ids[1:]), "stream RX ports")
        frame = ET.fromstring(block.attrib["FrameConfig"])
        pdus = [pdu.get("pdu") for pdu in frame.findall("./config/pdus/pdu")]
        verify(pdus, ["ethernet:EthernetII"], "stream broadcast headers")
        verify(len(frame.findall(".//vlans/Vlan")), 0, "stream broadcast VLAN tag count")
        dst = frame.findtext("./config/pdus/pdu[@pdu='ethernet:EthernetII']/dstMac", default="")
        verify(dst.lower(), "ff:ff:ff:ff:ff:ff", "stream broadcast destination MAC")
        src = frame.findtext("./config/pdus/pdu[@pdu='ethernet:EthernetII']/srcMac", default="")
        verify(src.lower(), macs[0], "stream broadcast source MAC")
    locations = dict(zip(port_ids, params["ports"], strict=True))
    return format_traffic_paths(
        {source.attrib["id"]: set(targets(child, "ExpectedRx"))}, locations,
    )


def broadcast_sanity(traffic_paths: list[str], params: dict) -> dict:
    """Return factual sanity metadata verified for native broadcast forwarding exports."""
    verified_scope = ["ports"]
    if params.get("endpoints"):
        verified_scope.append("endpoints_mac_ipv4")
    verified_scope += [
        "ethernet_broadcast_mac",
        "frame_sizes",
        "rate_search",
        "sequencer",
    ]
    return {
        "direction": "unidirectional",
        "traffic_paths": traffic_paths,
        "frame_layer": "ethernet_broadcast",
        "absent_layers": ["vlan", "l4_5tuple"],
        "verified_scope": verified_scope,
    }


def check_errored_filtering_export(xml_path: Path, params: dict) -> list[str]:
    """Verify the RFC 2889 errored frames filtering export, sequencer, and endpoints."""
    root = xml_root(xml_path)
    name = "Rfc2889ErroredFramesFiltering"
    project = root.find("Project")
    sequencer = root.find("Sequencer")
    if project is None or sequencer is None:
        raise ValueError("Missing project or sequencer in errored filtering export")
    config = project.find(name + "Config")
    sequence = sequencer.find(name + "SequencerGroupCommand")
    command = None if sequence is None else sequence.find(name + "Command")
    clone = None if command is None else command.find(name + "Config")
    if config is None or clone is None:
        raise ValueError("Missing errored filtering configuration or sequencer command")
    verify(sequencer.attrib["CommandList"].split(), [sequence.attrib["id"]],
           "errored filtering sequence")

    active = list(executable_steps(sequencer))
    writer = one_step(active, "BenchmarkRfc2889ResultsWriteIterationCommand")
    verify(writer.attrib["TestCaseType"], "EFF", "errored filtering results writer test case")
    trial_step = one_step(active, "BenchmarkIterateTrialCommand")
    number_fields(trial_step, {"NumTrials": params["trials"]})
    err_step = one_step(active, "BenchmarkIterateErroredFrameSizeCommand")
    load = one_step(active, "BenchmarkIterateLoadSizeCommand")
    duration = one_step(active, "SetDurationCommand")
    check_iteration_scope(sequence, writer, [duration], [trial_step, err_step, load])
    verify(load.attrib["LoadType"], "CUSTOM", "errored filtering load mode")
    verify(load.attrib["LoadUnits"], "PERCENT_LINE_RATE", "errored filtering load unit")
    number_list(load, "CustomLoadList", params["loads_pct"])
    verify(duration.attrib["DurationMode"], "SECONDS", "errored filtering duration mode")
    number_fields(duration, {"DurationSeconds": params["duration_sec"]})

    for node in (config, clone):
        verify(node.attrib["DurationMode"], "SECONDS", "errored config duration mode")
        verify(node.attrib["LoadType"], "CUSTOM", "errored config load mode")
        verify(node.attrib["LoadUnits"], "PERCENT_LINE_RATE", "errored config load unit")
        number_list(node, "CustomLoadList", params["loads_pct"])
        verify(node.attrib["EnableCrc"], "TRUE" if params["enable_crc"] else "FALSE", "EnableCrc")
        verify(node.attrib["EnableUndersize"], "TRUE" if params["enable_undersize"] else "FALSE",
               "EnableUndersize")
        verify(node.attrib["EnableOversize"], "TRUE" if params["enable_oversize"] else "FALSE",
               "EnableOversize")
        number_fields(node, {
            "DurationSeconds": params["duration_sec"],
            "NumOfTrials": params["trials"],
            "Crc": params["crc_frame_size"],
            "Undersize": params["undersize_frame_size"],
            "Oversize": params["oversize_frame_size"],
            "MaxLegalFrameSize": params["max_legal_frame_size"],
        })

    _, port_ids, endpoint_ids, _, objects = _verify_recipe_endpoints(
        root, project, params, "errored filtering",
    )
    (group_id,) = targets(config, "TrafficDescriptorGroupBinding")
    (descriptor,) = objects[group_id].findall("TrafficDescriptor")
    pattern = params["traffic_pattern"]
    verify(descriptor.attrib["TrafficPattern"], pattern, "errored filtering pattern")
    (stream_id,) = command.attrib["StreamBlockList"].split()
    verify(targets(descriptor, "StreamBlockBinding"), [stream_id],
           "errored filtering stream binding")
    verify(objects[stream_id].tag, "StreamBlock", "errored filtering stream object")
    if pattern == "MESH":
        expected_src, expected_dst = endpoint_ids, endpoint_ids
        expected_tx_ports = set(port_ids)
    elif pattern == "PAIR":
        expected_src, expected_dst = endpoint_ids[:1], endpoint_ids[1:2]
        expected_tx_ports = {port_ids[0]}
    else:
        expected_src, expected_dst = endpoint_ids[:1], endpoint_ids[1:]
        expected_tx_ports = {port_ids[0]}
    verify(sorted(targets(descriptor, "SrcBinding")), sorted(expected_src),
           "errored filtering TX interfaces")
    verify(sorted(targets(descriptor, "DstBinding")), sorted(expected_dst),
           "errored filtering RX interfaces")
    children = [
        port for port in project.findall("Port")
        for child in port.findall("StreamBlock")
        if targets(child, "AffiliationStreamBlock") == [stream_id]
    ]
    verify({port.attrib["id"] for port in children}, expected_tx_ports,
           "errored filtering executable stream source ports")

    port_locs = params["ports"]
    if pattern == "MESH":
        return [f"{s} -> {d}" for s in port_locs for d in port_locs if s != d]
    return [f"{port_locs[0]} -> {d}" for d in port_locs[1:]]


def errored_filtering_sanity(traffic_paths: list[str], params: dict) -> dict:
    """Return factual sanity metadata verified for errored frames filtering exports."""
    return {
        "topology": params["traffic_pattern"].lower(),
        "traffic_paths": traffic_paths,
        "verified_scope": [
            "ports",
            "endpoints_mac_ipv4",
            "errored_frame_types",
            "loads_pct",
            "sequencer",
        ],
    }


def check_igmpv2_join_leave_export(xml_path: Path, params: dict) -> list[str]:
    """Verify the RFC 3918 IGMPv2 join/leave latency export, bindings, and IGMP host config."""
    root = xml_root(xml_path)
    project = root.find("Project")
    sequencer = root.find("Sequencer")
    if project is None or sequencer is None:
        raise ValueError("Missing project or sequencer in RFC 3918 export")
    config = project.find("Rfc3918Config")
    case_cfg = None if config is None else config.find("Rfc3918JoinLeaveLatencyTestCaseConfig")
    sequence = sequencer.find("Rfc3918SequencerGroupCommand")
    if config is None or case_cfg is None or sequence is None:
        raise ValueError("Missing RFC 3918 config, join/leave case, or sequencer group")
    verify(sequencer.attrib["CommandList"].split(), [sequence.attrib["id"]], "RFC 3918 sequence")
    verify(next(executable_steps(sequencer), None), sequence, "active RFC 3918 sequence")

    verify(config.attrib["MulticastClientVersion"], "IGMP_V2", "RFC 3918 client version")
    verify(config.attrib["LearningFreqMode"], "LEARN_EVERY_TOPOLOGY_CHANGE",
           "RFC 3918 learning freq mode")
    verify(config.attrib["MulticastFrameSizeMode"], "CUSTOM", "RFC 3918 frame size mode")
    number_list(config, "CustomMulticastFrameSizeList", params["frame_sizes"])
    verify(IPv4Address(config.attrib["MulticastGroupBaseIpAddr"]),
           IPv4Address(params["group_ip_base"]), "RFC 3918 group IP base")
    number_fields(config, {
        "MulticastGroupIncrement": params["group_ip_step"],
        "NumOfTrials": params["trials"],
    })
    verify(case_cfg.attrib["GroupCountType"], "CUSTOM", "RFC 3918 group count mode")
    number_list(case_cfg, "CustomGroupCountList", params["group_counts"])
    verify(case_cfg.attrib["LoadType"], "CUSTOM", "RFC 3918 load mode")
    verify(case_cfg.attrib["LoadUnits"], "PERCENT_LINE_RATE", "RFC 3918 load unit")
    number_list(case_cfg, "CustomLoadList", params["loads_pct"])

    _, _, _, device_ids, objects = _verify_recipe_endpoints(
        root, project, params, "igmpv2 join/leave",
    )
    verify(targets(config, "MulticastSrcBinding"), device_ids[:1], "RFC 3918 multicast source")
    verify(sorted(targets(config, "MulticastDstBinding")), sorted(device_ids[1:]),
           "RFC 3918 multicast hosts")
    for dev_id in device_ids[1:]:
        device = objects[dev_id]
        (ipv4,) = device.findall("Ipv4If")
        (igmp,) = device.findall("IgmpHostConfig")
        verify(igmp.attrib["Version"], "IGMP_V2", f"{dev_id} IGMP version")
        verify(targets(igmp, "UsesIf"), [ipv4.attrib["id"]], f"{dev_id} IGMP interface")

    src = params["ports"][0]
    return [f"{src} -> {dst}" for dst in params["ports"][1:]]


def igmpv2_join_leave_sanity(traffic_paths: list[str], params: dict) -> dict:
    """Return factual sanity metadata verified for RFC 3918 IGMPv2 join/leave exports."""
    return {
        "direction": "unidirectional",
        "traffic_paths": traffic_paths,
        "igmp_version": "IGMP_V2",
        "verified_scope": [
            "ports",
            "endpoints_mac_ipv4",
            "igmpv2_hosts",
            "frame_sizes",
            "group_counts",
            "loads_pct",
            "sequencer",
        ],
    }


def executable_steps(container: ET.Element):
    """TestCenter runs only the direct children selected by each CommandList."""
    children = {child.attrib["id"]: child for child in container
                if child.tag.endswith("Command") and "id" in child.attrib}
    command_ids = container.get("CommandList", "").split()
    verify(len(set(command_ids)), len(command_ids), f"{container.tag} unique command IDs")
    for command_id in command_ids:
        if command_id not in children:
            raise ValueError(f"{container.tag} references missing command {command_id}")
        command = children[command_id]
        verify_active(command)
        yield command
        yield from executable_steps(command)


def one_step(steps: list[ET.Element], tag: str) -> ET.Element:
    matches = [step for step in steps if step.tag == tag]
    verify(len(matches), 1, f"executable {tag} count")
    return matches[0]


def check_iteration_scope(sequence: ET.Element, writer: ET.Element, measurement: list[ET.Element],
                          iterations: list[ET.Element]) -> None:
    parents = {child: node for node in sequence.iter() for child in node}
    scope = parents[writer]
    verify(scope.tag, "SequencerLoopCommand", "results writer enclosing loop")
    for step in measurement:
        verify(parents[step] is scope, True, f"{step.tag} and results writer share a loop")
    ancestors = {scope}
    while scope in parents and parents[scope].tag == "SequencerLoopCommand":
        scope = parents[scope]
        ancestors.add(scope)
    for step in iterations:
        verify(parents[step] in ancestors, True, f"{step.tag} encloses results writer")


def check_benchmark_steps(sequence: ET.Element, params: dict, *, rfc2544: bool) -> ET.Element:
    kind = params["test_type"]
    steps = list(executable_steps(sequence))
    trials = one_step(steps, "BenchmarkIterateTrialCommand")
    number_fields(trials, {"NumTrials": params["trials"]})
    frames = one_step(steps, "BenchmarkIterateFrameSizeCommand")
    verify(frames.attrib["FrameSizeType"], "CUSTOM", "sequencer frame-size mode")
    number_list(frames, "CustomFrameSizeList", params["frame_sizes"])
    duration = one_step(steps, "SetDurationCommand")
    if "duration_sec" in params:
        verify(duration.attrib["DurationMode"], "SECONDS", "sequencer duration mode")
        number_fields(duration, {"DurationSeconds": params["duration_sec"]})
    elif kind == "addr_learning":
        verify(duration.attrib["DurationMode"], "BURSTS", "address learning duration mode")
        number_fields(duration, {"DurationBursts": params["learning_rate"]["mac_count"]})
    else:
        verify(duration.attrib["DurationMode"], "SECONDS", "address caching duration mode")

    load = one_step(steps, "BenchmarkThroughputLoadSizeCommand" if "search" in params else
                    "BenchmarkIterateLoadSizeCommand")
    if "search" in params:
        search = params["search"]
        verify(load.attrib["SearchMode"], search["mode"].upper(), "sequencer search mode")
        verify(load.attrib["LoadUnits"], "PERCENT_LINE_RATE", "sequencer search unit")
        verify(load.attrib["IgnoreMinMaxLimits"], "FALSE", "sequencer search limits")
        number_fields(load, {
            "RateLowerLimit": search["min_pct"], "InitalRate": search["start_pct"],
            "RateUpperLimit": search["max_pct"], "Resolution": search["resolution_pct"],
            "RateStep": search["step_pct"], "AcceptableFrameLoss": 0,
        })
    if "loads_pct" in params or "rate_pct" in params:
        loads = params["loads_pct"] if "loads_pct" in params else [params["rate_pct"]]
        verify(load.attrib["LoadType"], "CUSTOM", "sequencer load mode")
        verify(load.attrib["LoadUnits"], "PERCENT_LINE_RATE", "sequencer load unit")
        number_list(load, "CustomLoadList", loads)
    if "address_count" in params:
        verify(load.attrib["LoadType"], "FIXED", "address caching load mode")
        verify(load.attrib["LoadUnits"], "FRAMES_PER_SECOND", "address caching load unit")
        number_fields(load, {"FixedLoad": params["address_count"]["learning_rate_fps"]})
    elif kind == "addr_learning":
        verify(load.attrib["LoadType"], "FIXED", "address learning load mode")
        verify(load.attrib["LoadUnits"], "FRAMES_PER_SECOND", "address learning load unit")
    ordered = [one_step(steps, "BenchmarkTestStartCommand")]
    learning_tag = "BenchmarkTestLearningStartCommand"
    if not rfc2544 or params.get("learning", "none") != "none":
        ordered.append(one_step(steps, learning_tag))
    else:
        verify(sum(step.tag == learning_tag for step in steps), 0, "executable learning step count")

    writer_tag = "BenchmarkRfc2544ResultsWriteIterationCommand" if rfc2544 else (
        "BenchmarkRfc2889ResultsWriteIterationCommand"
    )
    writer = one_step(steps, writer_tag)
    verify(writer.attrib["TestCaseType"], TEST_CASES[kind], "benchmark results writer test case")
    iterations = [trials, frames]
    if kind in {"forwarding", "max_forwarding"}:
        iterations.append(one_step(steps, "BenchmarkIterateBurstSizeCommand"))
    iterations.append(load)
    if kind in {"addr_caching", "back_to_back"}:
        iterations.append(duration)
    verify(set(targets(writer, "IterationCommandBinding")),
           {step.attrib["id"] for step in iterations}, "writer iteration bindings")

    ordered.extend(iterations)
    if kind == "addr_caching":
        ordered.insert(-1, one_step(steps, "BenchmarkIterateAddressCommand"))
    if duration not in ordered:
        ordered.append(duration)
    measurement = [one_step(steps, tag) for tag in (
        "AnalyzerStartCommand", "GeneratorStartCommand", "GeneratorWaitForStopCommand",
        "AnalyzerStopCommand",
    )]
    check_iteration_scope(sequence, writer, [duration, *measurement], iterations)
    ordered.extend(measurement)
    ordered.extend([writer, one_step(steps, "BenchmarkTestStopCommand")])
    indices = [steps.index(step) for step in ordered]
    verify(indices, sorted(indices), "benchmark sequence command order")
    return writer


def check_benchmark_configs(config: ET.Element, clone: ET.Element, params: dict) -> None:
    kind = params["test_type"]
    for test_config in (config, clone):
        if kind in {"throughput", "forwarding"}:
            number_fields(test_config, {"AcceptableFrameLoss": 0})
        if kind == "back_to_back":
            number_fields(test_config, {"DurationAcceptableFrameLoss": 0})
        if kind in {"throughput", "latency", "frame_loss", "back_to_back"}:
            learning = params.get("learning", "none")
            verify(test_config.attrib["EnableLearning"], "FALSE" if learning == "none" else "TRUE",
                   "RFC 2544 enable learning")
            if learning != "none":
                verify(test_config.attrib["LearningMode"], learning.upper() + "_LEARNING",
                       "RFC 2544 learning mode")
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


def verified_scope(method: str, params: dict) -> list[str]:
    """Return the exact XML aspects verified for an RFC 2544 or RFC 2889 export.

    ``generated_stream_bindings`` covers only the vendor-generated streams' port/path
    bindings (SrcBinding, DstBinding, StreamBlockList expansion). Frame length, frame
    mode and FrameConfig of generated streams are wizard defaults driven by
    ``CustomFrameSizeList``, so they are intentionally not asserted against
    ``frame_sizes``; see ``check_generated_stream_bindings``.
    """
    scope = [
        "ports",
        "topology",
        "stream_headers" if "stream" in params else "generated_stream_bindings",
        "sequencer",
    ]
    topology = params.get("topology", "pair")
    if "src_gateway" in params.get("stream", {}):
        scope.append("ipv4_next_hops")
    if params.get("hosts"):
        scope.append("l3_hosts")
    has_monitor = "monitor_port" in params or (topology == "pair" and len(params["ports"]) == 3)
    if method == "rfc2889" and has_monitor:
        scope.append("monitor_port")
    return scope


def check_export(xml_path: Path, params: dict) -> list[str]:
    root = xml_root(xml_path)
    project = root.find("Project")
    sequencer = root.find("Sequencer")
    if project is None or sequencer is None:
        raise ValueError("Missing project or sequencer in benchmark export")
    kind = params["test_type"]
    name = CONFIGS[kind]
    rfc2544 = name.startswith("Rfc2544")
    (config,) = project.findall(name + "Config")
    sequence = sequencer.find(name + "SequencerGroupCommand")
    if sequence is None:
        raise ValueError(f"Missing {name} sequencer group")
    verify(sequencer.attrib["CommandList"].split(), [sequence.attrib["id"]], "benchmark sequence")
    verify(next(executable_steps(sequencer), None), sequence, "active benchmark sequence")
    # The vendor stores the command metadata and copied config as direct group children.
    (command,) = sequence.findall(name + "Command")
    (clone,) = command.findall(name + "Config")
    for node in (config, command, clone):
        verify_active(node)
    check_benchmark_configs(config, clone, params)
    writer = check_benchmark_steps(sequence, params, rfc2544=rfc2544)

    objects = {node.attrib["id"]: node for node in root.iter() if "id" in node.attrib}
    by_location = {
        "/".join(port.attrib["Location"].rsplit("/", 2)[-2:]): port
        for port in project.findall("Port")
    }
    verify(set(by_location), set(params["ports"]), "configured port locations")
    topology = params.get("topology", "pair")
    monitor_location = params.get("monitor_port")
    if not rfc2544 and topology == "pair" and len(params["ports"]) == 3:
        # Earlier saved manifests used the third position without an explicit monitor_port.
        # Same inference as vendor/bench.tcl:102-105 (reserved monitor) and
        # bench_models.py:180-181 (pair + 3 ports -> monitor_port = ports[2]).
        monitor_location = monitor_location or params["ports"][2]
    active = [by_location[location] for location in params["ports"] if location != monitor_location]
    active_ids = [port.attrib["id"] for port in active]
    monitor = [by_location[monitor_location].attrib["id"]] if monitor_location else []
    (group_id,) = targets(config, "TrafficDescriptorGroupBinding")
    group = objects[group_id]
    verify(group.tag, "TrafficDescriptorGroup", "benchmark descriptor group")
    (descriptor,) = group.findall("TrafficDescriptor")
    verify_active(descriptor)
    verify(descriptor.attrib["TrafficPattern"], topology.upper(), "traffic topology")
    bidirectional = params["direction"] == "bidirectional"
    verify(
        descriptor.attrib["EnableBidirectionalTraffic"],
        "TRUE" if bidirectional else "FALSE",
        "traffic direction",
    )
    if "stream" in params:
        paths = check_supplied_streams(command, clone, active, objects, params)
        if params.get("learning") == "l3":
            if not params.get("hosts"):
                raise ValueError("Cannot verify custom l3 learning without IPv4 hosts")
            check_hosts(project, params["hosts"], by_location, objects)
    else:
        source = active_ids if topology == "mesh" else active_ids[:1]
        destination = active_ids if topology == "mesh" else active_ids[1:]
        verify(set(targets(descriptor, "SrcBinding")), set(source), "benchmark source")
        verify(set(targets(descriptor, "DstBinding")), set(destination), "benchmark destination")
        stream_ids = set(command.attrib["StreamBlockList"].split())
        verify(stream_ids, set(targets(descriptor, "StreamBlockBinding")),
               "benchmark command stream bindings")
        paths = check_generated_stream_bindings(
            list(by_location.values()), active_ids, objects, stream_ids, topology, bidirectional,
        )
    if not rfc2544:
        verify(targets(descriptor, "MonitorPortBinding"), monitor, "monitor port binding")
        verify(command.attrib["MonitorPortList"].split(), monitor, "command monitor port")
        verify(writer.attrib["MonitorPortList"].split(), monitor,
               "executable results command monitor port")
    locations = {by_location[location].attrib["id"]: location for location in params["ports"]}
    return format_traffic_paths(paths, locations)


def check_generated_stream_bindings(
    ports: list[ET.Element], active: list[str], objects: dict[str, ET.Element],
    stream_ids: set[str], topology: str, bidirectional: bool,
) -> dict[str, set[str]]:
    """Check generated-stream bindings only: port paths and command expansion.

    The stream's own frame fields (FrameLengthMode/FixedFrameLength/FrameConfig) are
    vendor wizard defaults that the RFC iteration commands override, so they are not
    compared with ``frame_sizes`` here. Supplied-stream mode (``check_supplied_streams``)
    does check those fields because the user configured them explicitly.
    """
    endpoint_ports = {}
    paths = {}
    expanded = set()
    for stream_id in stream_ids:
        stream = objects[stream_id]
        verify(stream.tag, "StreamBlock", "command stream object")
        verify_active(stream)
    for port in ports:
        port_id = port.attrib["id"]
        for relation in port.findall("Relation[@type='AffiliationPort']"):
            device = objects[relation.attrib["source"]]
            for interface in device.findall("EthIIIf") + device.findall("Ipv4If"):
                endpoint_ports[interface.attrib["id"]] = port_id
    for port in ports:
        port_id = port.attrib["id"]
        for stream in port.findall("StreamBlock"):
            verify_active(stream)
            stream_id = stream.attrib["id"]
            parents = targets(stream, "AffiliationStreamBlock")
            origin = stream_id if not parents else parents[0]
            verify(origin in stream_ids, True, "generated stream in the benchmark command")
            expanded.add(origin)
            source_ports = set()
            for endpoint in targets(stream, "SrcBinding"):
                if endpoint not in endpoint_ports:
                    raise ValueError(
                        f"SrcBinding {endpoint} does not resolve to an emulated interface"
                    )
                source_ports.add(endpoint_ports[endpoint])
            verify(source_ports, {port_id}, "generated stream source port")
            for endpoint in targets(stream, "DstBinding"):
                if endpoint not in endpoint_ports:
                    raise ValueError(
                        f"DstBinding {endpoint} does not resolve to an emulated interface"
                    )
                paths.setdefault(port_id, set()).add(endpoint_ports[endpoint])
    verify(expanded, stream_ids, "expanded generated stream bindings")
    first, *others = active
    expected = {first: set(others)}
    if topology == "mesh":
        expected = {port: set(active) - {port} for port in active}
    elif bidirectional:
        expected.update({port: {first} for port in others})
    verify(paths, expected, "generated traffic port paths")
    return paths


def check_supplied_streams(command: ET.Element, clone: ET.Element, ports: list[ET.Element],
                           objects: dict[str, ET.Element], params: dict) -> dict[str, set[str]]:
    stream_ids = command.attrib["StreamBlockList"].split()
    directions = [(ports[0], ports[1], "src", "dst")]
    if params["direction"] == "bidirectional":
        directions.append((ports[1], ports[0], "dst", "src"))
    verify(len(stream_ids), len(directions), "supplied stream count")
    verify(clone.attrib["UseExistingStreamBlocks"], "TRUE", "supplied stream mode")
    (profile,) = clone.findall("Rfc2544StreamBlockProfile")
    verify_active(profile)
    verify(sorted(profile.attrib["StreamBlockList"].split()), sorted(stream_ids),
           "configured stream profile")
    if "search" in params:
        rate = params["search"]["start_pct"]
    elif "loads_pct" in params:
        rate = params["loads_pct"][0]
    else:
        rate = params["rate_pct"]
    paths = {}
    for source, destination, src, dst in directions:
        matches = [stream for stream in source.findall("StreamBlock")
                   if stream.attrib["id"] in stream_ids]
        verify(len(matches), 1, "supplied stream source port")
        stream = matches[0]
        verify_active(stream)
        receivers = targets(stream, "ExpectedRx")
        verify(receivers, [destination.attrib["id"]], "supplied stream destination")
        paths[source.attrib["id"]] = set(receivers)
        verify(stream.attrib["FrameLengthMode"], "FIXED", "supplied stream frame mode")
        number_fields(stream, {"FixedFrameLength": params["frame_sizes"][0]})
        load = objects[targets(stream, "AffiliationStreamBlockLoadProfile")[0]]
        verify(load.attrib["LoadUnit"], "PERCENT_LINE_RATE", "supplied stream load unit")
        number_fields(load, {"Load": rate})
        check_frame(stream, params["stream"], src, dst)
    return paths


def check_frame(stream: ET.Element, params: dict, src: str, dst: str) -> None:
    row = dict(mac_src=params[f"{src}_mac"], mac_dst=params[f"{dst}_mac"])
    if gateway := params.get(f"{src}_gateway"):
        row.update(mac_dst=gateway["mac"], gateway=gateway["ip"])
    if "src_ip" in params:
        row.update(l3_protocol="ipv4",
                   ip_src_addr=params[f"{src}_ip"], ip_dst_addr=params[f"{dst}_ip"])
    if "ether_type" in params:
        row["ether_type"] = params["ether_type"]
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
