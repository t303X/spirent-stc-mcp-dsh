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

    def check(self, name, value, row=None):
        """True for all verified, False for mismatch, None for unresolved bindings."""
        try:
            found = False
            for prop, expected in self._destinations(name, value):
                for target in targets(prop, "ScriptableExposedProperty"):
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
    from .methodology import linked_nodes

    key, settings = params["methodology"], params["settings"]
    parent = metadata(key).get("base_methodology", {})
    source = parent.get("methodology_key", key)
    (config,) = root.iter("StmExposedConfig")
    verify(config.get("MethodologyKey"), source, "methodology template")
    template = xml_root(PACKAGES / source / "sequencer.xml")
    expected = list(linked_nodes(template.find("Sequencer")))
    if not steps or [e.tag for e in steps] != [e.tag for e in expected]:
        raise ValueError(f"Active command sequence differs from {source}")
    bindings = _Bindings(root, steps, expected)
    for name, value in parent.get("override_properties", {}).items():
        verify(bindings.check(name, value), True, f"parent override {name}")
    verified, unverified = [], []
    specs = setting_specs(key)
    for name, value in settings.items():
        matched = bindings.setting(specs[name], value)
        if matched is False:
            raise ValueError(f"Compiled methodology parameter mismatch: {name}")
        (verified if matched else unverified).append(name)
    defaults = {
        name: bindings.setting(spec, spec.get("table", spec.get("property_value")))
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
