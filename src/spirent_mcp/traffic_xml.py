"""Check TestCenter traffic and protocol XML against the saved request in a run folder."""

from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from decimal import Decimal
from ipaddress import ip_address
from pathlib import Path


def _match(observed, expected, field: str) -> None:
    if observed != expected:
        raise ValueError(f"{field}: expected {expected!r}, found {observed!r}")


def _one(elements: list[ET.Element], tag: str) -> ET.Element:
    _match(len(elements), 1, tag + " count")
    return elements[0]


def _attrs(element: ET.Element, expected: dict) -> None:
    for field, value in expected.items():
        _match(element.get(field), str(value), f"{element.tag}.{field}")


def _stream(element: ET.Element, row: dict, ports: dict, ids: dict) -> None:
    _attrs(element, {"FrameLengthMode": "FIXED", "FixedFrameLength": row["frame_size"]})
    if "name" in row:
        _attrs(element, {"Name": row["name"]})
    relations = element.findall("Relation")
    rx = [rel.attrib["target"] for rel in relations if rel.get("type") == "ExpectedRx"]
    _match(sorted(rx), sorted(ports[port].attrib["id"] for port in row["rx_ports"]),
           "ExpectedRx port IDs")
    load = _one([ids[rel.get("target")] for rel in relations
                 if rel.get("type") == "AffiliationStreamBlockLoadProfile"], "load profile")
    for option, unit in {"rate_pps": "FRAMES_PER_SECOND", "rate_bps": "BITS_PER_SECOND",
                         "rate_percent": "PERCENT_LINE_RATE"}.items():
        if option in row:
            _attrs(load, {"LoadUnit": unit})
            _match(Decimal(load.get("Load", "NaN")), Decimal(str(row[option])), option)

    check_headers(element, row)


def check_headers(element: ET.Element, row: dict) -> None:
    """Verify the actual packet header stack, including implicit TestCenter field defaults."""
    pdus = ET.fromstring(element.attrib["FrameConfig"]).findall("./config/pdus/pdu")
    l3, l4 = row.get("l3_protocol"), row.get("l4_protocol")
    expected_pdus = ["ethernet:EthernetII"]
    if l3:
        expected_pdus.append({"ipv4": "ipv4:IPv4", "ipv6": "ipv6:IPv6"}[l3])
    if l4:
        expected_pdus.append({"tcp": "tcp:Tcp", "udp": "udp:Udp"}[l4])
    _match([pdu.get("pdu") for pdu in pdus], expected_pdus, "frame headers")
    l2 = pdus[0]
    # FrameConfig omits attributes that match the installed 5.18 header defaults.
    for field, key, default in (("srcMac", "mac_src", "00:10:94:00:00:02"),
                                ("dstMac", "mac_dst", "00:00:01:00:00:01")):
        expected_mac = (row.get(key) or default).lower()
        _match(l2.findtext(field, default).lower(), expected_mac, field)
    if "ether_type" in row:
        _match(l2.findtext("etherType", "88B5").upper(), row["ether_type"], "EtherType")
    elif l3:
        expected = {"ipv4": "0800", "ipv6": "86DD"}[l3]
        _match(l2.findtext("etherType", expected).upper(), expected, "IP EtherType")
    else:
        _match(l2.findtext("etherType", "88B5").upper(), "88B5", "Ethernet II default EtherType")
    tags = l2.findall("./vlans/Vlan")
    if "vlan_id" in row:
        vlan = _one(tags, "VLAN tag")
        _match(vlan.findtext("id", "100"), str(row["vlan_id"]), "VLAN ID")
        _match(int(vlan.findtext("pri", "0"), 2), row.get("vlan_user_priority", 0), "VLAN priority")
    else:
        _match(len(tags), 0, "VLAN tag count")

    if l3:
        ip = pdus[1]
        ip_key = "ip" if l3 == "ipv4" else "ipv6"
        default_addresses = ("192.85.1.2", "192.0.0.1") if l3 == "ipv4" else ("2000::2", "2000::1")
        for field, key, default in (
            ("sourceAddr", "src", default_addresses[0]), ("destAddr", "dst", default_addresses[1]),
        ):
            address = ip_address(row[f"{ip_key}_{key}_addr"])
            _match(ip_address(ip.findtext(field, default)), address, field)
        if "gateway" in row:
            gw_text = ip.findtext("gateway")
            if not gw_text:
                raise ValueError("Missing IPv4 gateway node for stream.gateway")
            _match(ip_address(gw_text), ip_address(row["gateway"]), "IPv4 gateway")
            _match(
                element.get("EnableResolveDestMacAddress", "TRUE"),
                "TRUE",
                "EnableResolveDestMacAddress",
            )
        if "ip_dscp" in row:
            diffserv = ip.find("./tosDiffserv/diffServ")
            if diffserv is None:
                raise ValueError("Missing IPv4 diffServ node for ip_dscp")
            high = int(diffserv.findtext("dscpHigh", "0"))
            low = int(diffserv.findtext("dscpLow", "0"))
            _match(high * 8 + low, row["ip_dscp"], "IPv4 DSCP")
    if l4:
        l4_pdu = pdus[2]
        for field, key in (("sourcePort", "src"), ("destPort", "dst")):
            _match(l4_pdu.findtext(field, "1024"), str(row[f"{l4}_{key}_port"]), field)


def _protocol(
    devices: dict[str, ET.Element], row: dict, port: ET.Element,
    streams: Iterable[dict] = (),
) -> tuple[str, ET.Element]:
    protocol = row["protocol"]
    tag = {"bgp": "BgpRouterConfig", "ospf": "Ospfv2RouterConfig", "dhcp": "Dhcpv4BlockConfig"}[
        protocol
    ]
    affiliations = {
        item.get("source") for item in port.findall("./Relation[@type='AffiliationPort']")
    }
    matches = [
        (devices[dev_id], devices[dev_id].find(tag))
        for dev_id in affiliations
        if dev_id in devices and devices[dev_id].find(tag) is not None
    ]
    if not matches:
        raise ValueError(f"{tag} is not affiliated with {row['port']}")
    if len(matches) != 1:
        raise ValueError(f"Expected 1 {tag} affiliated with {row['port']}, found {len(matches)}")
    owner, config = matches[0]

    if protocol == "dhcp":
        _attrs(owner, {"DeviceCount": row["num_sessions"]})
        config_port = _one(port.findall("Dhcpv4PortConfig"), "Dhcpv4PortConfig")
        _attrs(config_port, {
            "RequestRate": row["request_rate"], "ReleaseRate": row["release_rate"],
        })
        ethernet = _one(owner.findall("EthIIIf"), "EthIIIf")
        _match(ethernet.attrib["SourceMac"].replace(".", ":").lower(),
               row["mac_addr"].lower(), "DHCP client MAC")
        return tag, config

    _attrs(owner, {"DeviceCount": 1})
    interface = _one(owner.findall("Ipv4If"), "Ipv4If")
    if protocol == "bgp":
        _attrs(config, {"AsNum": row["local_as"], "DutAsNum": row["remote_as"],
                        "DutIpv4Addr": row["remote_ip_addr"], "IpVersion": "IPV4"})
        _attrs(owner, {"RouterId": row["local_router_id"]})
        _attrs(interface, {"Address": row["local_ip_addr"], "PrefixLength": row["netmask"],
                           "Gateway": row["next_hop_ip"]})
    else:
        network_type = {"broadcast": "BROADCAST", "ptop": "P2P", "native": "NATIVE"}
        _attrs(config, {"NetworkType": network_type[row["network_type"]], "AreaId": row["area_id"]})
        _attrs(owner, {"RouterId": row["router_id"]})
        _attrs(interface, {
            "Address": row["intf_ip_addr"], "PrefixLength": row["intf_prefix_length"],
            "Gateway": row["gateway_ip_addr"],
        })
        macs = {
            stream["mac_src"].lower() for stream in streams
            if stream["tx_port"] == row["port"] and stream.get("ip_src_addr") == row["intf_ip_addr"]
        }
        if macs:
            label = f"OSPF {row['port']} {row['intf_ip_addr']}"
            if len(macs) > 1:
                raise ValueError(
                    f"{label} has conflicting stream source MACs: {', '.join(sorted(macs))}"
                )
            ethernet = _one(owner.findall("EthIIIf"), f"{label} EthIIIf")
            _match(ethernet.get("SourceMac", "").replace(".", ":").lower(),
                   macs.pop(), f"{label} SourceMac")
    return tag, config


def _traffic_host(
    devices: dict[str, ET.Element], host: dict, port: ET.Element, expected_name: str,
) -> ET.Element:
    affiliations = {
        item.get("source") for item in port.findall("./Relation[@type='AffiliationPort']")
    }
    matches = [
        devices[dev_id]
        for dev_id in affiliations
        if dev_id in devices
        and devices[dev_id].tag == "Host"
        and devices[dev_id].get("Name") == expected_name
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected 1 Host named {expected_name} affiliated with {host['port']}, "
            f"found {len(matches)}"
        )
    owner = matches[0]
    _attrs(owner, {
        "DeviceCount": 1,
        "EnablePingResponse": "TRUE" if host.get("enable_ping_response") else "FALSE",
    })
    eth = _one(owner.findall("EthIIIf"), "Host EthIIIf")
    _match(eth.attrib["SourceMac"].replace(".", ":").lower(), host["mac_addr"].lower(),
           "Host source MAC")
    ipv4 = _one(owner.findall("Ipv4If"), "Host Ipv4If")
    _attrs(ipv4, {
        "Address": host["ip_addr"],
        "PrefixLength": host.get("prefix_length", 24),
        "Gateway": host["gateway"],
        "ResolveGatewayMac": "TRUE",
    })
    if "vlan_id" in host:
        vlan = _one(owner.findall("VlanIf"), "Host VlanIf")
        _attrs(vlan, {
            "VlanId": host["vlan_id"],
            "Priority": host.get("vlan_user_priority", 0),
        })
    else:
        _match(len(owner.findall("VlanIf")), 0, "Host VlanIf count")
    return owner


def format_traffic_paths(paths: dict[str, set[str]], locations: dict[str, str]) -> list[str]:
    return [
        f"{source} -> {destination}"
        for source_id, source in locations.items()
        for destination_id, destination in locations.items()
        if destination_id in paths.get(source_id, ())
    ]


def verified_scope(params: dict) -> list[str]:
    """Return the exact XML aspects verified for a traffic or protocol export."""
    scope = ["ports"]
    streams = params.get("streams", [])
    if streams:
        scope.append("l2_ethernet")
        if any("vlan_id" in stream for stream in streams):
            scope.append("vlan")
        for layer, key in (("ipv4", "l3_protocol"), ("ipv6", "l3_protocol")):
            if any(stream.get(key) == layer for stream in streams):
                scope.append(layer)
        if any("gateway" in stream for stream in streams):
            scope.append("gateway_mac_resolution")
        for transport in ("tcp", "udp"):
            if any(stream.get("l4_protocol") == transport for stream in streams):
                scope.append(transport)
    if params.get("hosts"):
        scope.append("l3_hosts")
    if "protocol" in params:
        scope.append(params["protocol"])
    elif "sessions" in params:
        for session in params["sessions"]:
            if session["protocol"] not in scope:
                scope.append(session["protocol"])
    return scope


def check_hosts(root: ET.Element, hosts: list[dict], ports: dict, ids: dict) -> None:
    for idx, host in enumerate(hosts, 1):
        device = _traffic_host(ids, host, ports[host["port"]], f"traffic_host_{idx}")
        for element in (device, *device):
            if element.get("Active") == "FALSE" or element.get("LocalActive") == "FALSE":
                raise ValueError(f"Inactive {element.tag} on {host['port']}")
    exported = [
        el for el in root.iter("Host") if (el.get("Name") or "").startswith("traffic_host_")
    ]
    _match(len(exported), len(hosts), "traffic Host count")


def check_export(path: str | Path, params: dict) -> list[str]:
    """Validate the submitted ports and traffic or protocol fields exported to XML."""
    data = Path(path).read_bytes()
    encoding = re.search(br"encoding=['\"]([^'\"]+)['\"]", data[:100])
    root = ET.fromstring(data.decode(encoding[1].decode("ascii") if encoding else "utf-8-sig"))
    row = params
    ports = {"/".join(port.attrib["Location"].split("/")[-2:]): port for port in root.iter("Port")}
    _match(set(ports), set(row["ports"]), "connected logical ports")
    ids = {element.get("id"): element for element in root.iter() if "id" in element.attrib}
    streams = row.get("streams", [])
    paths: dict[str, set[str]] = {}
    for location in row["ports"]:
        port = ports[location]
        submitted = [stream for stream in streams if stream["tx_port"] == location]
        exported = port.findall("StreamBlock")
        _match(len(exported), len(submitted), f"{location} stream count")
        for element, stream in zip(exported, submitted, strict=True):
            _stream(element, stream, ports, ids)
            paths.setdefault(location, set()).update(stream["rx_ports"])
    check_hosts(root, row.get("hosts") or [], ports, ids)
    sessions = row["sessions"] if "sessions" in row else ([row] if "protocol" in row else [])
    if sessions:
        seen_tags: dict[str, list[ET.Element]] = {}
        for session in sessions:
            tag, config = _protocol(ids, session, ports[session["port"]], streams)
            seen_tags.setdefault(tag, []).append(config)
        for tag, matched in seen_tags.items():
            _match(len(list(root.iter(tag))), len(matched), tag + " count")
    return format_traffic_paths(paths, {location: location for location in row["ports"]})


def main() -> None:
    """Verify each requested run directory and fail at the first mismatch."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", nargs="+", type=Path)
    for directory in parser.parse_args().run:
        try:
            request = json.loads((directory / "params.json").read_text(encoding="utf-8"))
            if request["method"] not in {"traffic", "protocol"}:
                raise ValueError("Expected a traffic or protocol run folder")
            check_export(directory / "config.xml", request["params"])
        except (ValueError, OSError, ET.ParseError, KeyError) as error:
            parser.exit(1, f"{directory}: {error}\n")
        print(f"{directory}: exported fields match")


if __name__ == "__main__":
    main()
