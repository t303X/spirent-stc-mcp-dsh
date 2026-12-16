"""Follow 5.18 exposed property mappings into commands reachable in the exported XML."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from ipaddress import IPv6Address

from .benchmark_xml import targets, verify, xml_root
from .methodology_models import PACKAGES, metadata, setting_specs


def _matches(actual, expected, kind):
    if isinstance(expected, list):
        # Y1564PERF stores the same frame list as JSON and as a quoted SQL cell.
        if isinstance(actual, str) and actual.startswith("[") and kind == "INTEGER":
            values = json.loads(actual.replace("'", '"'))
        else:
            values = actual.split() if isinstance(actual, str) else actual
        return isinstance(values, list) and len(values) == len(expected) and all(
            _matches(a, b, kind) for a, b in zip(values, expected, strict=True)
        )
    a, b = str(actual), str(expected)
    if kind in {"INTEGER", "FLOAT"}:
        return Decimal(a) == Decimal(b)
    if kind == "IPV6":
        return IPv6Address(a) == IPv6Address(b)
    return a.lower() == b.lower() if kind in {"MAC", "BOOLEAN"} else a == b


def _read(node, prop, row=None):
    # EpPropertyValue often retains the original template value even after expansion.
    name = prop.attrib["EpTargetPropertyId"].rsplit(".", 1)[-1].lower()
    value = {k.lower(): v for k, v in node.attrib.items()}[name]
    path = prop.get("EpPropertyJsonId")
    if path:
        value = json.loads(value)
        path = path.replace("]", "").replace("[", ".").lstrip(".").split(".")
        if row is not None:
            index, length = row
            path[path.index("table") + 1] = str(index)
        for key in path:
            value = value[int(key) if key.isdecimal() else key]
            if key == "table" and row is not None and len(value) != length:
                return None
    return value


class _Bindings:
    def __init__(self, root, steps, expected):
        self.seq = root.find("Sequencer")
        self.ppp_layers = {}
        self.nodes = {t.get("id"): (t, e) for t, e in zip(steps, expected, strict=True)}
        self.props = {p.get("id"): p for p in root.iter("StmExposedProperty")}
        self.ids = {p.get("EpMetaPropertyName"): i for i, p in self.props.items()}
        self.maps = {i: m for m in root.iter("StmExposedPropertyMap")
                     for i in targets(m, "StmExposedMapSrcProperty")}

    def _destinations(self, name, value):
        key = self.ids[name]
        if key not in self.maps:
            return [(self.props[key], value)]
        mapper = self.maps[key]
        dest = [self.props[i] for i in targets(mapper, "StmExposedMapDstProperty")]
        if mapper.get("MapType") == "DIRECT":
            return [(p, value) for p in dest]
        if mapper.get("MapType") == "SWITCH":
            cases = json.loads(mapper.attrib["MappingJson"])
            values = next(c["property_value_dict"] for c in cases if c["src_case"] == str(value))
            return [(p, values[p.attrib["EpMetaPropertyName"]]) for p in dest]
        return []

    def pppox_stack(self, server, specs, settings):
        # Both switches write the same three lower PPP layers. A layer is needed
        # only for an enabled server AND an IP version selected for that server.
        def flags(name):
            value = settings.get(name, specs[name]["property_value"])
            return dict(self._destinations(name, value))

        versions, enabled = flags("IpVersion"), flags(server)
        shared = versions.keys() & enabled.keys()
        verify({p.get("EpMetaPropertyName") for p in shared}, {
            "ServerEnableIpv4PppIf", "ServerEnableIpv6PppIf", "ServerEnableIpv6LinkLocalPppIf",
        }, "PPPoE server stack mappings")
        self.ppp_layers = {p: versions[p] == enabled[p] == "True" for p in shared}

    def learning_off(self, value):
        # 5.18 broadcast methods disable the enclosing command in the sequencer.
        # Only confirm OFF when both mapped switches also say OFF in the export.
        mapper = self.maps[self.ids["L2LearningMode"]]
        if not _matches(value, False, "BOOLEAN") or mapper.get("MapType") != "DIRECT":
            return False
        props = {p.get("EpMetaPropertyName"): p
                 for p, _ in self._destinations("L2LearningMode", value)}
        if set(props) != {"StartL2Learning", "StopL2Learning"}:
            return False
        (ref,) = targets(props["StartL2Learning"], "ScriptableExposedProperty")
        if ref in self.nodes or ref not in self.seq.get("DisabledCommandList", "").split():
            return False
        if not any(ref in n.get("CommandList", "").split() for n, _ in self.nodes.values()):
            return False
        tag = "spirent.methodology.ExecuteWithTagsCommand"
        (node,) = [n for n in self.seq.iter(tag) if n.get("id") == ref]
        commands = json.loads(node.attrib["CmdJsonString"])["command_list"]
        if len(commands) != 2:
            return False
        for i, action in enumerate(("Start", "Stop")):
            prop = props[f"{action}L2Learning"]
            if (targets(prop, "ScriptableExposedProperty") != [ref]
                    or prop.get("EpPropertyJsonId") != f"command_list[{i}].enable"
                    or commands[i]["command_name"] != f"L2Learning{action}Command"
                    or _read(node, prop) is not False):
                return False
        return not any(
            cmd["command_name"] in ("L2LearningStartCommand", "L2LearningStopCommand")
            for n, _ in self.nodes.values() if n.tag == tag
            for cmd in json.loads(n.attrib["CmdJsonString"])["command_list"]
        )

    def check(self, name, value, row=None):
        """True for all verified, False for mismatch, None for unresolved bindings."""
        try:
            found = False
            for prop, expected in self._destinations(name, value):
                refs = targets(prop, "ScriptableExposedProperty")
                if prop in self.ppp_layers:
                    expected = self.ppp_layers[prop]
                    if len(refs) != 1 or refs[0] not in self.nodes:
                        return False
                for target in refs:
                    if target in self.nodes:
                        node, template = self.nodes[target]
                        try:
                            actual = _read(node, prop, row)
                        except (KeyError, IndexError):
                            # RTR_ROUTE_SCALE also links optional charts without this key.
                            try:
                                _read(template, prop)
                            except (KeyError, IndexError):
                                continue
                            return False
                        kind = prop.get("EpPropertyType")
                        if actual is None or not _matches(actual, expected, kind):
                            return False
                        found = True
            return True if found else None
        except (KeyError, IndexError, ValueError, TypeError, StopIteration, InvalidOperation):
            return None

    def setting(self, spec, value):
        if "column_definitions" not in spec:
            return self.check(spec["property"], value)
        # Table properties expose their columns with a path relative to the first row.
        checks = [self.check(col["property"], field, (index, len(value)))
                  for index, row in enumerate(value)
                  for col, field in zip(spec["column_definitions"], row, strict=True)]
        if False in checks:
            return False
        return True if checks and all(checks) else None


def check_generic(root, steps, params: dict) -> dict:
    """Separate caller overrides from vendor defaults, which may include inactive options."""
    from .methodology import package_commands

    key, settings = params["methodology"], params["settings"]
    parent = metadata(key).get("base_methodology", {})
    source = parent.get("methodology_key", key)
    (config,) = root.iter("StmExposedConfig")
    verify(config.get("MethodologyKey"), source, "methodology template")
    template = xml_root(PACKAGES / source / "sequencer.xml")
    expected = package_commands(template, key)
    if not steps or [e.tag for e in steps] != [e.tag for e in expected]:
        raise ValueError(f"Active command sequence differs from {source}")
    bindings = _Bindings(root, steps, expected)
    for name, value in parent.get("override_properties", {}).items():
        verify(bindings.check(name, value), True, f"parent override {name}")
    verified, unverified = [], []
    specs = setting_specs(key)
    if key in ("PPPOXRATE", "PPPOXSCALE"):
        server = "EnablePppoxServer" if key == "PPPOXRATE" else "ServerEnablePppox"
        bindings.pppox_stack(server, specs, settings)

    def check(name, value):
        if name == "L2LearningMode" and key in (
            "RFC2889BROADCASTFORWARDING", "RFC2889BROADCASTLATENCY",
        ):
            return bindings.learning_off(value)
        return bindings.setting(specs[name], value)

    for name, value in settings.items():
        matched = check(name, value)
        if matched is False:
            raise ValueError(f"Compiled methodology parameter mismatch: {name}")
        (verified if matched else unverified).append(name)
    defaults = {
        name: check(name, spec.get("table", spec.get("property_value")))
        for name, spec in specs.items() if name not in settings
    }
    scope = ["active_sequence", "methodology_template"]
    if verified or any(defaults.values()):
        scope.append("command_properties")
    return {
        "sequence_methodology": source,
        "active_commands": len(steps),
        "verified_scope": scope,
        "verified_settings": verified,
        "unverified_settings": unverified,
        "verified_default_count": sum(v is True for v in defaults.values()),
        "unverified_default_count": sum(v is None for v in defaults.values()),
        "unverified_defaults": [k for k, v in defaults.items() if v is None],
        "different_defaults": [k for k, v in defaults.items() if v is False],
    }
