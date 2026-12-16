"""OSPFv2 route withdrawal via the TestCenter routing convergence wizard."""
from __future__ import annotations

from ipaddress import IPv4Address
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

from pydantic import Field, model_validator

from .benchmark_xml import (
    executable_steps,
    number_fields,
    one_step,
    targets,
    verify,
    verify_active,
    xml_root,
)
from .ospf_routes import OspfRoutes
from .traffic_xml import _attrs, _one, _protocol


class ConvergenceTest(OspfRoutes):
    """Offline OSPFv2 withdrawal. A third port adds a secondary egress."""

    protocol: Literal["ospf_convergence"]
    load_pct: float = Field(default=10, strict=True, gt=0, le=100)
    frame_size: int = Field(default=128, strict=True, ge=64, le=16383)
    max_convergence_sec: int = Field(
        default=70, strict=True, ge=15, le=70, description="Wizard timeout, not a pass criterion"
    )

    @model_validator(mode="after")
    def common_options(self) -> ConvergenceTest:
        if len({(s.area_id, s.network_type) for s in self.sessions}) != 1:
            raise ValueError("The convergence wizard uses one common OSPF area and network type")
        return self


def _check_sequence(root: ET.Element, routers: list[str], stream: str,
                    egress: list[str], timeout: int) -> None:
    seq = _one(root.findall("Sequencer"), "Sequencer")
    steps = list(executable_steps(seq))
    disabled = set(seq.get("DisabledCommandList", "").split())
    if any(s.get("id") in disabled for s in steps):
        raise ValueError("Disabled commands in routing convergence sequence")
    setup = one_step(steps, "RoutingConvergenceSetupCommand")
    _attrs(setup, {"TestProtocol": "OSPFV2", "MaxConvergenceTime": timeout,
                   "IngressRouterList": routers[0], "EgressRouterList": routers[1],
                   "SecondaryEgressRouterList": " ".join(routers[2:]), "StreamBlockList": stream})
    start = one_step(steps, "StreamBlockStartCommand")
    stop = one_step(steps, "StreamBlockStopCommand")
    for node in (start, stop):
        _attrs(node, {"StreamBlockList": stream})
    begin = one_step(steps, "DeviceStartCommand")
    verify(begin.get("DeviceList", "").split(), routers, "OSPF router startup")
    wait = _one([s for s in steps if s.get("WaitRouterState") == "PROTOCOL_UP"], "wait up")
    verify(wait.get("ObjectList", "").split(), routers, "OSPF wait")
    inject = [s for s in steps if s.tag == "RoutingConvergenceInjectCommand"]
    verify([s.get("TestType") for s in inject], ["WITHDRAW_ROUTE", "READVERTISE_ROUTE"],
           "withdrawal and restoration")
    samples = one_step(steps, "WaitForDataPlaneSamplesCommand")
    verify(samples.get("ObjectList", "").split(), egress, "sampled ports")
    measure = one_step(steps, "RoutingConvergenceMeasureCommand")
    order = [begin, wait, start, setup, inject[0], samples, measure, inject[1], stop]
    positions = [steps.index(s) for s in order]
    verify(positions, sorted(positions), "withdrawal measurement order")


def check_export(path: Path, params: dict) -> dict:
    """Verify the generated devices and active command bindings, not only wizard inputs."""
    root = xml_root(path)
    ids = {e.attrib["id"]: e for e in root.iter() if "id" in e.attrib}
    ports = {"/".join(p.attrib["Location"].split("/")[-2:]): p for p in root.iter("Port")}
    names = params["ports"]
    verify(set(ports), set(names), "convergence ports")
    wizard = _one(list(root.iter("ConvergenceGenParams")), "ConvergenceGenParams")
    length = params["prefix_length"]
    _attrs(wizard, {"TestType": "ROUTE_WITHDRAWAL", "Protocol": "OSPFV2", "IpVersion": "IPV4",
                    "RouteCountPerRouter": params["route_count"],
                    "RouteStartIpv4Addr": params["prefix_start"],
                    "RouteStartIpv4PrefixLength": length,
                    "RouteEndIpv4PrefixLength": length,
                    "RouteIpv4AddrStep": IPv4Address(1 << (32 - length))})
    number_fields(wizard, {"FrameSize": params["frame_size"], "Load": params["load_pct"]})
    routers, networks = [], []
    for i, s in enumerate(params["sessions"]):
        port = ports[s["port"]]
        _, ospf = _protocol(ids, s, port)
        router = _one([r for r in root.iter("Router") if ospf in r], "OSPF router")
        for obj in (port, router, ospf):
            verify_active(obj)
        routers.append(router.attrib["id"])
        if i == 0:
            interface = _one(router.findall("Ipv4If"), "ingress interface")
            verify(targets(ospf, "UsesIf"), [interface.attrib["id"]], "OSPF ingress")
            continue
        lsa = _one(ospf.findall("SummaryLsaBlock"), "Summary LSA")
        network = _one(lsa.findall("Ipv4NetworkBlock"), "Summary LSA prefix block")
        verify_active(lsa)
        verify_active(network)
        _attrs(network, {"StartIpList": params["prefix_start"],
                         "NetworkCount": params["route_count"],
                         "PrefixLength": length, "AddrIncrement": 1})
        networks.append(network.attrib["id"])
    verify(len(list(root.iter("SummaryLsaBlock"))), len(names) - 1, "advertising routers")
    stream = _one(ports[names[0]].findall("StreamBlock"), "ingress stream")
    verify_active(stream)
    _attrs(stream, {"FixedFrameLength": params["frame_size"], "FrameLengthMode": "FIXED"})
    verify(targets(stream, "SrcBinding"), [interface.attrib["id"]], "traffic source")
    verify(targets(stream, "DstBinding"), networks[:1], "primary advertised destinations")
    receivers = [ports[n].attrib["id"] for n in names[1:]]
    verify(targets(stream, "ExpectedRx"), receivers, "primary and optional backup receivers")
    profile = ids[_one(targets(stream, "AffiliationStreamBlockLoadProfile"), "load profile")]
    _attrs(profile, {"LoadUnit": "PERCENT_LINE_RATE"})
    number_fields(profile, {"Load": params["load_pct"]})
    _check_sequence(root, routers, stream.attrib["id"], receivers, params["max_convergence_sec"])
    return {
        "verified_scope": ["ports", "ospfv2", "summary_lsa_prefixes", "traffic_bindings",
                           "frame_size", "load_pct", "withdraw_measure_readvertise"],
        "traffic_paths": [f"{names[0]} -> {port}" for port in names[1:]],
        "secondary_egress": len(names) == 3,
    }
