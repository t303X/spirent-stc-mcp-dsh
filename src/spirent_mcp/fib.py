"""OSPFv2 prefix forwarding, fixed size or an offline TestCenter binary search."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from ipaddress import IPv4Address
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .benchmark_xml import targets, verify_active, xml_root
from .fib_results import judgment
from .methodology import linked_nodes
from .ospf_routes import OspfRoutes
from .traffic_models import Port, PositiveInteger
from .traffic_xml import _attrs, _match, _one, _protocol, _stream


class FibTest(OspfRoutes):
    """Two OSPFv2 peers. Only the egress advertises the requested Summary LSAs."""

    protocol: Literal["ospf_fib"]
    ports: list[Port] = Field(min_length=2, max_length=2, description="Ingress, then egress")
    metric: int = Field(default=1, strict=True, ge=1, le=16777214, description="Finite LSA cost")
    rate_pps: PositiveInteger = Field(description="Total packet rate across all prefixes")


class FibSearch(FibTest):
    """Two-port search. route_count is the upper bound, not a measured capacity."""

    kind: Literal["ospf_fib_search"]
    protocol: Literal["ospf_fib"] = "ospf_fib"
    min_routes: PositiveInteger = 1
    duration_s: PositiveInteger = Field(description="Seconds of traffic per candidate size")
    settle_s: PositiveInteger = Field(default=5, description="Wait after adjacency, seconds")

    @model_validator(mode="after")
    def search_range(self) -> FibSearch:
        if self.min_routes >= self.route_count:
            raise ValueError("min_routes must be smaller than the upper bound route_count")
        if self.duration_s * self.rate_pps < self.route_count:
            raise ValueError("Per-trial traffic must cover every prefix at the upper bound")
        return self

    def steps(self) -> list[dict]:
        return [
            {"op": "ospfv2_summary", "ingress": self.ports[0], "egress": self.ports[1],
             "prefix": f"{self.prefix_start}/{self.prefix_length}"},
            {"op": "ObjectIterator", "mode": "BINARY", "min": self.min_routes,
             "max": self.route_count, "step": 1, "bind": ["NetworkCount", "RecycleCount"]},
            {"op": "configure_trial", "rate_pps": self.rate_pps, "frame_size": self.frame_size,
             "duration_s": self.duration_s, "settle_s": self.settle_s,
             "criterion": "one stream per prefix, tx = expected rx > 0, no duplicates"},
            {"op": "SaveAsXml", "expected_sequencer": "IDLE"},
        ]


def check_export(path: Path, params: dict) -> dict:
    """Match port affiliations, the egress LSA pool and the ingress IP modifier."""
    root = xml_root(path)
    ids = {e.attrib["id"]: e for e in root.iter() if "id" in e.attrib}
    ports = {"/".join(e.attrib["Location"].split("/")[-2:]): e for e in root.iter("Port")}
    _match(set(ports), set(params["ports"]), "FIB ports")
    _match(len(list(root.iter("Ospfv2RouterConfig"))), 2, "OSPFv2 router count")
    ingress, egress = params["ports"]
    src, dst = params["sessions"]
    routers = []
    for s in (src, dst):
        _, config = _protocol(ids, s, ports[s["port"]])
        owner = _one([r for r in root.iter("Router") if config in r], "OSPFv2 router")
        interface = _one(owner.findall("Ipv4If"), "OSPFv2 interface")
        binding = _one(config.findall("Relation[@type='UsesIf']"), "OSPFv2 UsesIf")
        _attrs(binding, {"target": interface.attrib["id"]})
        for node in (ports[s["port"]], owner, interface, config):
            verify_active(node)
        routers.append(owner)

    lsa = _one(list(root.iter("SummaryLsaBlock")), "Summary LSA pool")
    _match(routers[1].find("Ospfv2RouterConfig/SummaryLsaBlock"), lsa, "egress Summary LSA")
    _attrs(lsa, {"AdvertisingRouterId": dst["router_id"], "Metric": params["metric"]})
    block = _one(lsa.findall("Ipv4NetworkBlock"), "IPv4 summary prefix block")
    count = params["route_count"]
    length = params["prefix_length"]
    _attrs(block, {"StartIpList": params["prefix_start"], "PrefixLength": length,
                   "NetworkCount": count, "AddrIncrement": 1})

    stream = _one(list(root.iter("StreamBlock")), "FIB stream")
    _match(ports[ingress].find("StreamBlock"), stream, "FIB stream source")
    _attrs(stream, {"InsertSig": "TRUE", "EnableResolveDestMacAddress": "TRUE"})
    mac = _one(routers[0].findall("EthIIIf"), "ingress Ethernet").attrib["SourceMac"]
    start = IPv4Address(params["prefix_start"])
    step = 1 << (32 - length)
    first = start + (1 if length < 31 else 0)
    _stream(stream, {
        "mac_src": mac, "rx_ports": [egress], "l3_protocol": "ipv4",
        "ip_src_addr": src["intf_ip_addr"], "gateway": src["gateway_ip_addr"],
        "ip_dst_addr": str(first), "rate_pps": params["rate_pps"],
        "frame_size": params["frame_size"],
    }, ports, ids)
    header = ET.fromstring(stream.attrib["FrameConfig"])
    ip = _one(header.findall(".//pdu[@pdu='ipv4:IPv4']"), "IPv4 PDU")
    modifier = _one([e for e in stream if e.tag.endswith("Modifier")], "address modifier")
    _match(modifier.tag, "RangeModifier", "FIB modifier type")
    _attrs(modifier, {
        "OffsetReference": ip.attrib["name"] + ".destAddr", "Offset": 0,
        "Data": first, "ModifierMode": "INCR", "StepValue": IPv4Address(step),
        "RecycleCount": count, "RepeatCount": 0, "Mask": "255.255.255.255",
        "EnableStream": "TRUE",
    })
    for node in (lsa, block, stream, modifier):
        verify_active(node)
    result = {
        "verified_scope": ["ports", "ospf", "summary_lsa", "ipv4_range", "gateway",
                           "frame_size", "rate_pps", "expected_rx"],
        "traffic_paths": [f"{ingress} -> {egress}"],
        "advertising_port": egress,
        "prefix_count": count,
        "first_destination": str(first),
        "last_destination": str(first + (count - 1) * step),
    }
    if params.get("kind") == "ospf_fib_search":
        _check_search(root, params, ports, routers, block, modifier, stream)
        result["verified_scope"].extend(["binary_search", "iteration_bindings",
                                         "traffic_duration", "per_stream_verdict"])
        result.update(search_range=[params["min_routes"], count], step=1,
                      ports_online=False, sequencer_state="IDLE")
    return result


def _check_search(root, p, ports, routers, block, modifier, stream):
    """Check the reachable commands, including feedback and all three iterator bindings."""
    seq = _one(root.findall("Sequencer"), "FIB sequencer")
    verify_active(seq)
    steps = list(linked_nodes(seq))
    for node in steps:
        verify_active(node)
    prefix = "spirent.methodology."
    tags = [n.tag.removeprefix(prefix).removesuffix("Command") for n in steps]
    _match(tags, [
        "manager.MethodologyGroup", "InitGroup", "StartOfTest", "SaveResults", "TestGroup",
        "IterationWhile", "ObjectIterator", "IteratorConfigPropertyValue",
        "IteratorConfigPropertyValue", "IteratorConfigJsonPropertyValue", "ApplyToIL",
        "DeviceStart", "WaitForRouterState", "Wait", "ArpNdStartOnAllStreamBlocks",
        "StreamBlockWaitForResolve", "ResultsClearAll", "AnalyzerStart", "GeneratorStart",
        "Wait", "GeneratorStop", "Wait", "AnalyzerStop", "SaveResults", "RunSql", "DeviceStop",
    ], "FIB active sequence")
    loop, iterator, *body = steps[5:]
    _attrs(loop, {"IterationName": "PrefixCount", "Condition": "PASSED",
                  "EnableApplyVerdict": "TRUE", "EnableIterationTestReport": "TRUE",
                  "ExpressionCommand": iterator.attrib["id"]})
    _match(loop.get("CommandList", "").split(), [e.attrib["id"] for e in body], "FIB loop")
    _attrs(iterator, {"IterMode": "BINARY", "MinVal": p["min_routes"], "MaxVal": p["route_count"],
                      "ValueType": "RANGE", "StepMode": "ABSOLUTE", "StepVal": "1",
                      "EnableInitialVal": "FALSE", "BreakOnFail": "FALSE"})
    chains = []
    for link in iterator.findall("PropertyChainingConfig"):
        verify_active(link)
        chains.append((link.get("SourcePropertyId"), link.get("TargetPropertyId"),
                       _one(targets(link, "PropertyChain"), "FIB property chain")))
    expected = []
    query = body[-2]
    for cfg, target, name in zip(body[:3], [block, modifier, query],
                                 ["NetworkCount", "RecycleCount", "DbJsonString"], strict=True):
        _attrs(cfg, {"ClassName": target.tag, "PropertyName": name,
                     "ObjectList": target.attrib["id"],
                     "ErrorOnFailure": "TRUE"})
        for prop in ("currval", "iteration"):
            expected.append((prefix + "iteratorcommand." + prop,
                             prefix + "iteratorconfigcommand." + prop, cfg.attrib["id"]))
    _match(sorted(chains), sorted(expected), "FIB iterator bindings")
    _attrs(body[2], {"KeyList": "sql_operations[0].sql_statement[1].dynamic",
                     "UseIterationNum": "FALSE"})
    tx, rx = (ports[name] for name in p["ports"])
    port_ids = tx.attrib["id"] + " " + rx.attrib["id"]
    router_ids = " ".join(r.attrib["id"] for r in routers)
    for name, node in zip(tags, steps, strict=True):
        if name in ("DeviceStart", "DeviceStop"):
            _attrs(node, {"DeviceList": router_ids})
        elif name in ("GeneratorStart", "GeneratorStop"):
            _attrs(node, {"GeneratorList": _one(tx.findall("Generator"), name).attrib["id"]})
        elif name in ("AnalyzerStart", "AnalyzerStop"):
            _attrs(node, {"AnalyzerList": _one(rx.findall("Analyzer"), name).attrib["id"]})
        elif name == "SaveResults":
            _attrs(node, {"SaveDetailedResults": "TRUE", "CollectResult": "TRUE",
                          "LoopMode": "APPEND", "ResultFileName": "OspfFib.db"})
    _attrs(body[5], {"WaitRouterState": "PROTOCOL_UP", "ObjectList": port_ids,
                     "ErrorOnFailure": "TRUE", "WaitTime": 60})
    _attrs(body[7], {"PortList": tx.attrib["id"], "WaitForArpToFinish": "TRUE"})
    _attrs(body[8], {"ObjectList": stream.attrib["id"], "ErrorOnFailure": "TRUE"})
    _attrs(body[9], {"PortList": port_ids})
    _match([int(e.attrib["WaitTime"]) for e in body if e.tag == "WaitCommand"],
           [p["settle_s"], p["duration_s"], 2], "FIB wait/traffic/drain times")
    _attrs(query, {"EnableLoadFromFileName": "FALSE", "ErrorOnFailure": "TRUE"})
    _match(json.loads(query.attrib["DbJsonString"]), judgment(p["route_count"]), "FIB verdict")
