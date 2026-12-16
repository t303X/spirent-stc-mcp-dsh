"""Prepare TestCenter's JSON input and check its compiled, offline sequence."""
from __future__ import annotations

from xml.etree.ElementTree import Element

from .benchmark_xml import targets, verify, verify_active, xml_root
from .methodology_bgp import check_bgp
from .methodology_dhcp import check_dhcp
from .methodology_models import MethodologyPlan, metadata

_BGP = ("PortGroupWestPortGroup", "PortGroupEastPortGroup")
_DHCP = ("ClientPortGroup", "ServerPortGroup")


def port_groups(key: str):
    return _BGP if key == "RTRSCALEBGP" else _DHCP


def test_case(params: dict) -> dict:
    """Use 5.18's bundled metadata, retaining the package's property groups and types."""
    plan = MethodologyPlan.model_validate(params)
    key = plan.methodology
    case = metadata(key)
    groups = case["port_groups"]
    if tuple(g["property"] for g in groups) != port_groups(key):
        raise ValueError("Unexpected vendor port group roles")
    for group, port in zip(groups, plan.ports, strict=True):
        # The vendor defaults to online even when resource checks are off.
        group.update(bring_online=False, ports=[{"location": f"//(Offline)/{port}"}])
    for group in case.get("resource_groups", []):
        group["resource_list"] = []
    if case.get("machine_groups"):
        raise ValueError("Offline methodology must not use machine groups")
    for group in case["property_groups"]:
        props = group["test_properties"]
        if key == "DHCPSCALE":
            # These IPv6-only mappers otherwise overwrite xDhcpConfigInfo's IPv4 verdict flag.
            props[:] = [p for p in props if p["property"] not in (
                "FrontEndDhcpv6ClientEmulationMode", "FrontEndDhcpv6ServerEmulationMode"
            )]
        for prop in props:
            name = prop["property"]
            if name in plan.settings:
                prop["property_value"] = str(plan.settings[name])
            elif name in ("EnableUserScript", "EnableRunOnRemoteMachine"):
                prop["property_value"] = "False"
            elif name == "DhcpEncapsulation":
                prop["property_value"] = "IPv4"
    return case


def linked_nodes(node: Element, excluded: frozenset[str] = frozenset()):
    """Follow command and condition references. Branches are possible paths, not a run."""
    children = {c.get("id"): c for c in node if c.get("id")}
    disabled = excluded.union(node.get("DisabledCommandList", "").split())
    for attr in ("ExpressionCommand", "CommandList"):
        for ref in node.get(attr, "").split():
            child = children[ref]
            if ref in disabled or child.tag == "SequencerComment":
                continue
            if "FALSE" in (child.get("Active"), child.get("LocalActive")):
                continue
            yield child
            yield from linked_nodes(child, disabled)


def check_export(path, params: dict) -> dict:
    root = xml_root(path)
    key, settings = params["methodology"], params["settings"]
    ports = list(root.iter("Port"))
    names = params["ports"]
    verify(len(ports), len(names), "methodology port count")
    roles = port_groups(key)
    tags = []
    for name, group in zip(names, roles, strict=True):
        (port,) = [p for p in ports if p.get("Location") == f"//(Offline)/{name}"]
        verify_active(port)
        (prop,) = [e for e in root.iter("StmExposedProperty")
                   if e.get("EpMetaPropertyName") == group]
        (tag,) = targets(prop, "ScriptableExposedProperty")
        verify(targets(port, "UserTag"), [tag], f"{group} port binding")
        tags.append(tag)
    verify(len(set(tags)), len(roles), "distinct methodology roles")
    (seq,) = root.findall("Sequencer")
    verify_active(seq)
    steps = list(linked_nodes(seq))
    checked = (check_bgp(root, steps, settings) if key == "RTRSCALEBGP"
               else check_dhcp(root, steps, key, settings))
    verify(set(checked), set(settings), "verified methodology settings")
    return {
        "verified_scope": ["offline_ports", "port_group_tags", "search_iterator",
                           "sequence_bindings", "criteria"],
        "port_groups": dict(zip(roles, names, strict=True)),
        "verified_settings": checked,
        "sequencer_state": "IDLE",
        "resource_check": False,
        "ports_online": False,
    }
