"""Offline classic HTTP profiles for the TestCenter 5.18 Application Layer Wizard.

Vendor references: HltAPI/SourceCode/http{,Table,Functions}.tcl and WebHelp
applications/{l47_wiz_oview,load/create_load_profile}.htm. No RFC 3511 wizard
or matching sample in the 5.18 catalog, HltAPI/SampleScripts or SampleScripts.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .benchmark_xml import targets, verify, verify_active, xml_root
from .traffic_models import Mac, Port, _unicast_ip, _unicast_mac
from .traffic_xml import _attrs, _one

_LOAD_TYPES = {
    "cps": "CONNECTIONS_PER_TIME_UNIT",
    "concurrent": "CONNECTIONS",
    "tps": "TRANSACTIONS_PER_TIME_UNIT",
}


class HttpEndpoint(BaseModel):
    """One untagged IPv4 host. The gateway must be on the local subnet."""

    model_config = ConfigDict(extra="forbid")
    ip_addr: IPv4Address
    gateway: IPv4Address
    prefix_length: int = Field(default=24, strict=True, ge=1, le=31)
    mac_addr: Mac

    @model_validator(mode="after")
    def check_address(self) -> HttpEndpoint:
        network = IPv4Network((self.ip_addr, self.prefix_length), strict=False)
        if not _unicast_mac(self.mac_addr):
            raise ValueError("HTTP endpoints require a nonzero unicast MAC")
        if self.gateway not in network or self.gateway == self.ip_addr:
            raise ValueError("HTTP gateway must be distinct and in the endpoint subnet")
        for addr in (self.ip_addr, self.gateway):
            if not _unicast_ip(addr) or (
                self.prefix_length < 31
                and addr in {network.network_address, network.broadcast_address}
            ):
                raise ValueError("HTTP endpoint and gateway must be unicast host addresses")
        return self


class HttpPhase(BaseModel):
    """One flat load phase, with an optional ramp before the steady interval."""

    model_config = ConfigDict(extra="forbid")
    target: int = Field(strict=True, ge=1, le=2**31 - 1, description="Requested profile load")
    ramp_sec: int = Field(default=0, strict=True, ge=0, le=2**32 - 1)
    steady_sec: int = Field(strict=True, ge=1, le=2**32 - 1)


class HttpProfile(BaseModel):
    """Independent HTTP/1.1 pair. Keep-alive is disabled for CPS, pipelining for all."""

    model_config = ConfigDict(extra="forbid")
    metric: Literal["cps", "concurrent", "tps"] = Field(
        description="Target new connections/s, simultaneous connections, or transactions/s."
    )
    client: HttpEndpoint
    server: HttpEndpoint
    phases: list[HttpPhase] = Field(min_length=1, max_length=8)
    max_open_connections: int = Field(default=4096, strict=True, ge=1, le=2**32 - 1)
    server_port: int = Field(default=80, strict=True, ge=1, le=65535)
    response_bytes: int = Field(default=64, strict=True, ge=0, le=2**32 - 1)

    @model_validator(mode="after")
    def check_concurrency(self) -> HttpProfile:
        if self.metric == "concurrent" and any(
            p.target > self.max_open_connections for p in self.phases
        ):
            raise ValueError("Concurrent target exceeds max_open_connections")
        return self


class HttpTest(BaseModel):
    """Offline HTTP target profiles. No execution, peak search or RFC 3511 verdict."""

    model_config = ConfigDict(extra="forbid")
    protocol: Literal["http"]
    ports: list[Port] = Field(min_length=2, max_length=2, description="Client port, server port")
    profiles: list[HttpProfile] = Field(
        min_length=1, description="Separate address pairs on the same two ports, each with phases."
    )

    @model_validator(mode="after")
    def check_pairs(self) -> HttpTest:
        if self.ports[0] == self.ports[1]:
            raise ValueError("HTTP requires distinct client and server ports")
        hosts = [host for pair in self.profiles for host in (pair.client, pair.server)]
        if len({h.ip_addr for h in hosts}) != len(hosts) or len(
            {h.mac_addr.lower() for h in hosts}
        ) != len(hosts):
            raise ValueError("Each HTTP endpoint needs a unique IP and MAC")
        return self


def _child(owner: ET.Element, tag: str, **fields) -> ET.Element:
    obj = _one(owner.findall(tag), tag)
    verify_active(obj)
    _attrs(obj, fields)
    return obj


def _endpoint(
    project: ET.Element, name: str, endpoint: HttpEndpoint, protocol: str
) -> tuple[str, ET.Element]:
    host = _child(project, f"Host[@Name='{name}']", DeviceCount=1)
    eth = _child(host, "EthIIIf", UseDefaultPhyMac="FALSE")
    verify(eth.get("SourceMac", "").lower(), endpoint.mac_addr.lower(), "HTTP source MAC")
    ip = _child(
        host, "Ipv4If", Address=endpoint.ip_addr, PrefixLength=endpoint.prefix_length,
        Gateway=endpoint.gateway, UsePortDefaultIpv4Gateway="FALSE",
    )
    verify(targets(host, "PrimaryIf"), [ip.attrib["id"]], f"{name} primary IP")
    verify(targets(host, "TopLevelIf"), [ip.attrib["id"]], f"{name} top level IP")
    verify(targets(ip, "StackedOnEndpoint"), [eth.attrib["id"]], f"{name} Ethernet binding")
    return host.attrib["id"], _child(host, protocol)


def _profile(
    project: ET.Element, owner: ET.Element, tag: str, name: str, relation: str
) -> ET.Element:
    # TestCenter also inserts unreferenced default profiles. Check the actual relation target.
    profile = _child(project, f"{tag}[@ProfileName='{name}']", IsDefaultProfile="FALSE")
    verify(targets(owner, relation), [profile.attrib["id"]], relation)
    return profile


def check_export(path: str | Path, params: dict) -> dict:
    """Verify actual HTTP sessions, profiles and phase bindings in the vendor XML."""
    spec = HttpTest.model_validate(params)
    project = _one(list(xml_root(Path(path)).iter("Project")), "Project")
    ports = {"/".join(p.attrib["Location"].split("/")[-2:]): p for p in project.findall("Port")}
    verify(len(project.findall("Port")), 2, "HTTP port count")
    verify(set(ports), set(spec.ports), "HTTP logical ports")
    verify(len(list(project.iter("StreamBlock"))), 0, "Unexpected raw streams")
    for tag in ("HttpClientProtocolConfig", "HttpServerProtocolConfig"):
        verify(len(list(project.iter(tag))), len(spec.profiles), tag + " count")

    client_ids, server_ids = [], []
    for idx, pair in enumerate(spec.profiles, 1):
        base = f"http_{idx}_{pair.metric}"
        cid, client = _endpoint(project, base + "_client", pair.client, "HttpClientProtocolConfig")
        sid, server = _endpoint(project, base + "_server", pair.server, "HttpServerProtocolConfig")
        client_ids.append(cid)
        server_ids.append(sid)
        verify(targets(client, "ConnectionDestination"), [server.attrib["id"]], "HTTP destination")
        _attrs(client, {"EndpointConnectionPattern": "PAIR"})
        cp = _profile(
            project, client, "ClientProfile", base + "_client", "AffiliatedClientProfile"
        )
        _child(
            cp, "HttpClientProtocolProfile", HttpVersion="VERSION_1_1", EnablePipelining="FALSE",
            EnableKeepAlive="FALSE" if pair.metric == "cps" else "TRUE",
        )
        sp = _profile(
            project, server, "ServerProfile", base + "_server", "AffiliatedServerProfile"
        )
        http = _child(
            sp, "HttpServerProtocolProfile", HttpVersion="VERSION_1_1",
            ServerPortNum=pair.server_port,
        )
        _child(
            http, "HttpServerResponseConfig", BodySizeType="FIXED",
            FixedBodySize=pair.response_bytes,
        )
        load = _profile(
            project, client, "ClientLoadProfile", base + "_load", "AffiliatedClientLoadProfile"
        )
        _attrs(load, {
            "LoadType": _LOAD_TYPES[pair.metric], "MaxOpenConnections": pair.max_open_connections,
            "UseDynamicLoad": "FALSE",
        })
        verify(len(load.findall("ClientLoadPhase")), len(pair.phases), "HTTP load phase count")
        for num, phase in enumerate(pair.phases):
            node = _child(
                load, f"ClientLoadPhase[@PhaseNum='{num}']", LoadPattern="FLAT",
                LoadPhaseDurationUnits="SECONDS",
            )
            _child(
                node, "FlatPatternDescriptor", Height=phase.target, RampTime=phase.ramp_sec,
                SteadyTime=phase.steady_sec,
            )
    for port, ids in zip(spec.ports, (client_ids, server_ids), strict=True):
        links = ports[port].findall("Relation[@type='AffiliationPort']")
        verify(sorted(r.attrib["source"] for r in links), sorted(ids), f"{port} HTTP endpoints")
    return {
        "traffic_sent": False,
        "xml_fields_verified": True,
        "traffic_paths": [" -> ".join(spec.ports)],
        "verified_scope": [
            "ports", "l2_ethernet", "ipv4", "http_client", "http_server",
            "http_load_profiles", "http_phases",
        ],
        "http_load_types": [_LOAD_TYPES[p.metric] for p in spec.profiles],
    }
