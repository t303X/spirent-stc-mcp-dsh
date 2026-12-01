"""Verify raw native plans against the full TestCenter XML export."""

import xml.etree.ElementTree as ET
from collections import defaultdict
from decimal import Decimal
from ipaddress import ip_address
from pathlib import Path

from .benchmark_xml import verify, xml_root

_STREAM_LOAD_FIELDS = {"Load", "LoadUnit", "BurstSize", "InterFrameGap", "StartDelay", "Priority"}
_NUMERIC_TYPES = {"double", "float", "s8", "s16", "s32", "s64", "u8", "u16", "u32", "u64"}
_BOOLEAN_VALUES = {"1": True, "TRUE": True, "YES": True, "ON": True,
                   "0": False, "FALSE": False, "NO": False, "OFF": False}


def _semantic_value(field: str, kind: str, value):
    text = str(value)
    if kind == "bool":
        return _BOOLEAN_VALUES[text.upper()]
    if kind == "enum":
        return text.upper()
    if kind in {"ip", "ipv6"}:
        return [ip_address(part) for part in text.split()]
    if kind == "mac":
        return [part.replace(":", "").replace(".", "").replace("-", "").lower()
                for part in text.split()]
    if kind in _NUMERIC_TYPES:
        return [Decimal(int(part, 16)) if part.lower().startswith("0x") else Decimal(part)
                for part in text.split()]
    if field == "FrameConfig" and text.strip():
        return ET.canonicalize(text, strip_text=True)
    return text


def verified_scope() -> list[str]:
    """Return the exact XML aspects verified for a native objects export."""
    return ["ports", "native_objects", "relations_and_attributes"]


def check_objects_export(xml_path: Path, params: dict, readback_dir: Path) -> None:
    """Resolve created aliases by scoped vendor export IDs and check the published graph."""
    from .native_plan import config_types

    root = xml_root(xml_path)
    project = root.find("Project")
    if project is None:
        raise ValueError("Missing project in native objects export")
    ports = {"/".join(port.attrib["Location"].rsplit("/", 2)[-2:]): port
             for port in project.findall("Port")}
    verify(set(ports), set(params["ports"]), "native objects port locations")
    verify(len(project.findall("Port")), len(ports), "native objects port count")
    aliases = {"project": project, **{f"port{i}": ports[location]
                                    for i, location in enumerate(params["ports"], 1)}}
    objects = {}
    relations = defaultdict(set)
    parents = {child: parent for parent in root.iter() for child in parent}
    for node in root.iter():
        object_id = node.get("id")
        if not object_id:
            continue
        if object_id in objects:
            raise ValueError(f"Duplicate XML object ID {object_id}")
        objects[object_id] = node
        for relation in node.findall("Relation"):
            label = relation.attrib["type"]
            if target := relation.get("target"):
                relations[object_id, label].add(target)
            if source := relation.get("source"):
                relations[source, label].add(object_id)

    for index, step in enumerate(params["steps"], 1):
        alias = step["name"]
        scoped_path = readback_dir / f"{index}.xml"
        if not scoped_path.is_file():
            raise ValueError(
                f"Missing scoped readback {scoped_path.name} for alias {alias} "
                f"in {readback_dir}"
            )
        try:
            scoped = xml_root(scoped_path)
        except (ET.ParseError, OSError, LookupError, ValueError) as exc:
            raise ValueError(
                f"Cannot parse scoped readback {scoped_path.name} for alias {alias}: {exc}"
            ) from exc
        object_id = scoped.get("id")
        if not object_id:
            raise ValueError(
                f"Scoped readback {scoped_path.name} for alias {alias} has no root id "
                f"(root <{scoped.tag}>); SaveAsXml -Scope must export the object itself"
            )
        verify(scoped.tag, step["object_type"], f"{scoped_path.name} root object type")
        obj = objects.get(object_id)
        if obj is None or obj in aliases.values():
            raise ValueError(f"Missing or duplicate XML object for alias {alias}")
        verify(obj.tag, step["object_type"], f"{alias} object type")
        parent_id = aliases[step["parent"]].attrib["id"]
        verify(parents[obj].attrib["id"], parent_id, f"{alias} parent ID")
        aliases[alias] = obj

        writable = config_types()[obj.tag]["writable"]
        for field, expected in step["attributes"].items():
            owner = obj
            if (obj.tag == "StreamBlock" and field in _STREAM_LOAD_FIELDS
                    and field not in obj.attrib):
                profiles = relations[object_id, "AffiliationStreamBlockLoadProfile"]
                verify(len(profiles), 1, f"{alias} stream load profile count")
                owner = objects[next(iter(profiles))]
                verify(owner.tag, "StreamBlockLoadProfile", f"{alias} stream load profile type")
            persisted = "LocalActive" if field == "Active" else field
            if persisted not in owner.attrib:
                raise ValueError(f"{alias}.{field} is missing from the XML export")
            kind = writable[field]["type"]
            verify(_semantic_value(field, kind, owner.attrib[persisted]),
                   _semantic_value(field, kind, expected), f"{alias}.{field}")

        for relation, targets in step["targets"].items():
            expected_ids = {aliases[target].attrib["id"] for target in targets}
            verify(relations[object_id, relation], expected_ids, f"{alias}.{relation} target IDs")
