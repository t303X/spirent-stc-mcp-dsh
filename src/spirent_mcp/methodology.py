"""Prepare TestCenter's JSON input and check its compiled, offline sequence."""
from __future__ import annotations

from xml.etree.ElementTree import Element

from .benchmark_xml import targets, verify, verify_active, xml_root
from .methodology_bgp import check_bgp
from .methodology_dhcp import check_dhcp
from .methodology_models import (
    FIELDS,
    MethodologyPlan,
    cloud_package,
    metadata,
    resource_only,
    setting_specs,
    vendor_value,
)
from .methodology_readback import check_generic

_BGP = ("PortGroupWestPortGroup", "PortGroupEastPortGroup")
_DHCP = ("ClientPortGroup", "ServerPortGroup")


def port_groups(key: str):
    if key in FIELDS:
        return _BGP if key == "RTRSCALEBGP" else _DHCP
    return tuple(g["property"] for g in metadata(key)["port_groups"])


def test_case(params: dict) -> dict:
    """Use 5.18's bundled metadata, retaining the package's property groups and types."""
    plan = MethodologyPlan.model_validate(params)
    key = plan.methodology
    case = metadata(key)
    groups = case["port_groups"]
    if key in FIELDS and tuple(g["property"] for g in groups) != port_groups(key):
        raise ValueError("Unexpected vendor port group roles")
    for i, group in enumerate(groups):
        names = plan.port_groups[group["property"]] if plan.port_groups else [plan.ports[i]]
        # The vendor defaults to online even when resource checks are off.
        mapped = [{"location": f"//(Offline)/{p}"} for p in names]
        if group.get("enable_unique_tags"):
            for port, original in zip(mapped, group["ports"], strict=True):
                port["tag_name"] = original["tag_name"]
        group.update(bring_online=False, ports=mapped)
    for group in case.get("resource_groups", []):
        group["resource_list"] = []
    for group in case.get("machine_groups", []):
        if not resource_only(key):
            raise ValueError("Unexpected machine groups in a port methodology")
        group["machines"] = []
    specs = setting_specs(key) if plan.settings else {}
    for group in case["property_groups"]:
        props = group["test_properties"]
        if key == "DHCPSCALE":
            # These IPv6-only mappers otherwise overwrite xDhcpConfigInfo's IPv4 verdict flag.
            props[:] = [p for p in props if p["property"] not in (
                "FrontEndDhcpv6ClientEmulationMode", "FrontEndDhcpv6ServerEmulationMode"
            )]
        for prop in props:
            name = prop["property"]
            if cloud_package(key) and "table" in prop:
                for i, col in enumerate(prop["column_definitions"]):
                    field = col["property"]
                    if field in plan.settings:
                        prop["table"][0][i] = vendor_value(specs[field], plan.settings[field])
            if name in plan.settings:
                field = "table" if "column_definitions" in prop else "property_value"
                prop[field] = vendor_value(specs[name], plan.settings[name])
            elif name in (
                "EnableUserScript", "EnableRunOnRemoteMachine", "EnableEotDeleteInstances",
            ):
                prop["property_value"] = "False"
            elif key in ("DHCPRATE", "DHCPSCALE") and name == "DhcpEncapsulation":
                prop["property_value"] = "IPv4"
    if key in ("PPPOXRATE", "PPPOXSCALE"):
        # In 5.18 the server switch also writes the three PPP interface flags.
        # Apply the IP version last when enabled, and let an explicit disable win.
        switch = "EnablePppoxServer" if key == "PPPOXRATE" else "ServerEnablePppox"
        if plan.settings.get(switch, True):
            case["property_groups"].sort(key=lambda group: any(
                prop["property"] == "IpVersion" for prop in group["test_properties"]
            ))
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


def package_commands(root: Element, key: str) -> list[Element]:
    (seq,) = root.findall("Sequencer")
    verify_active(seq)
    commands = list(linked_nodes(seq))
    if not commands:
        raise ValueError("No active methodology sequence")
    if cloud_package(key):
        # CloudStress stores teardown timing in a separate conditional cleanup
        # branch. Verify its binding even though instance deletion stays off.
        (ref,) = targets(seq, "SequencerFinalizeType")
        verify(seq.get("CleanupCommand"), ref, "CloudStress cleanup binding")
        (cleanup,) = [n for n in root.findall("SequencerGroupCommand") if n.get("id") == ref]
        verify_active(cleanup)
        disabled = frozenset(seq.get("DisabledCommandList", "").split())
        if ref in disabled:
            raise ValueError("Disabled CloudStress cleanup group")
        commands.extend(linked_nodes(cleanup, disabled))
    return commands


def summarize_verification(sanity: dict) -> None:
    """Summarize the checked scope, including older receipts with a blanket true flag."""
    if sanity.get("different_defaults"):
        state = "mismatch"
    elif (sanity.get("unverified_settings") or sanity.get("unverified_defaults")
          or sanity.get("unverified_default_count") or sanity.get("unverified_args")
          or sanity.get("xml_fields_verified") is False):
        state = "partial"
    else:
        state = "verified"
    sanity.update(xml_verification=state, xml_fields_verified=state == "verified")


def check_export(path, params: dict) -> dict:
    root = xml_root(path)
    key, settings = params["methodology"], params["settings"]
    ports = list(root.iter("Port"))
    names = params["ports"]
    verify(len(ports), len(names), "methodology port count")
    roles = port_groups(key)
    bindings = params.get("port_groups") or {
        role: [port] for role, port in zip(roles, names, strict=True)
    }
    definitions = metadata(key)["port_groups"]
    tags = []
    for group in definitions:
        role = group["property"]
        (prop,) = [e for e in root.iter("StmExposedProperty")
                   if e.get("EpMetaPropertyName") == role]
        if group.get("enable_unique_tags"):
            # RFC6349/Y.1564 bind rows to individual named ports, not the pool itself.
            for info, name in zip(group["ports"], bindings[role], strict=True):
                (port,) = [p for p in ports if p.get("Location") == f"//(Offline)/{name}"]
                verify_active(port)
                (tag,) = targets(port, "UserTag")
                (label,) = [t for t in root.iter("Tag") if t.get("id") == tag]
                verify(label.get("Name"), info["tag_name"], "port pool endpoint")
                tags.append(tag)
        else:
            (tag,) = targets(prop, "ScriptableExposedProperty")
            tags.append(tag)
            bound = [p for p in ports if tag in targets(p, "UserTag")]
            for port in bound:
                verify_active(port)
            verify(sorted(p.get("Location") for p in bound),
                   sorted(f"//(Offline)/{name}" for name in bindings[role]), f"{role} port binding")
    verify(len(set(tags)), len(tags), "distinct methodology roles")
    steps = package_commands(root, key)
    if key in FIELDS:
        checked = (check_bgp(root, steps, settings) if key == "RTRSCALEBGP"
                   else check_dhcp(root, steps, key, settings))
        verify(set(checked), set(settings), "verified methodology settings")
        details = {"verified_scope": ["search_iterator", "sequence_bindings", "criteria"],
                   "verified_settings": checked}
    else:
        details = check_generic(root, steps, params)
    if resource_only(key):
        if key == "NFVI_ANALYTICS":
            (start,) = [s for s in steps if s.tag == "spirent.methodology.StartOfTestCommand"]
            verify(start.get("CreateDefaultNfviRealTimeResults"), "TRUE", "NFVI result setup")
            (service,) = root.iter("spirent.methodology.stm.MetricsService")
            for name, expected in {"InfluxDbHost": "localhost", "InfluxDbPort": "80",
                                   "GrafanaUrl": "http://localhost/grafana",
                                   "MetricsProxyInfo": "", "NfviTopology": "",
                                   "NfviAbstractTopology": ""}.items():
                verify(service.get(name), expected, f"NFVI default {name}")
            details["verified_scope"].extend(["nfvi_result_setup", "local_metrics_defaults"])
        else:
            verify(any(t.tag.endswith((".MachineSet", ".MachineSetDeploymentParams"))
                       for t in root.iter()), False, "no CloudStress machine bindings")
            verify("EnableEotDeleteInstances" in details["verified_settings"], True,
                   "instance deletion disabled")
            details["verified_scope"].extend(["no_machines", "cleanup_branch", "deletion_off"])
        scope = ["zero_ports"]
    else:
        scope = ["offline_ports", "port_group_tags"]
    summarize_verification(details)
    return {
        **details,
        "verified_scope": [*scope, *details["verified_scope"]],
        "port_groups": params.get("port_groups") or dict(zip(roles, names, strict=True)),
        "sequencer_state": "IDLE",
        "resource_check": False,
        "ports_online": False,
    }
