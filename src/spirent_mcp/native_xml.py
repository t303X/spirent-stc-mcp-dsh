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


def _verify_object_state(
    alias: str,
    obj: ET.Element,
    step: dict,
    aliases: dict[str, ET.Element],
    objects: dict[str, ET.Element],
    relations: dict[tuple[str, str], set[str]],
    types: dict[str, dict],
) -> None:
    object_id = obj.attrib["id"]
    writable = types[obj.tag]["writable"]
    for field, expected in step.get("attributes", {}).items():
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

    for relation, targets in step.get("targets", {}).items():
        expected_ids = {aliases[target].attrib["id"] for target in targets}
        verify(relations[object_id, relation], expected_ids, f"{alias}.{relation} target IDs")


def check_objects_export(xml_path: Path, params: dict, readback_dir: Path) -> dict:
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

    types = config_types()
    consumed_aliases: list[str] = []
    created_by_perform: dict[str, list[str]] = {}
    unverified_args: list[str] = []

    for index, step in enumerate(params["steps"], 1):
        op = step.get("op", "create")
        if op == "create":
            alias = step["name"]
            if (readback_dir / f"{index}.consumed").is_file():
                consumed_aliases.append(alias)
                continue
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
            parent_alias = step.get("parent", "project")
            parent_id = aliases[parent_alias].attrib["id"]
            verify(parents[obj].attrib["id"], parent_id, f"{alias} parent ID")
            aliases[alias] = obj
            _verify_object_state(alias, obj, step, aliases, objects, relations, types)
        elif op == "config":
            alias = step["ref"]
            if alias in consumed_aliases or alias not in aliases:
                raise ValueError(f"Cannot verify config step for unavailable alias {alias!r}")
            _verify_object_state(
                alias, aliases[alias], step, aliases, objects, relations, types
            )
        elif op == "perform":
            cmd = step["command"]
            perform_files = sorted(
                readback_dir.glob(f"perform-{index}-*.xml"),
                key=lambda path: int(path.stem.rsplit("-", 1)[1]),
            )
            tags: list[str] = []
            for scoped_path in perform_files:
                try:
                    scoped = xml_root(scoped_path)
                except (ET.ParseError, OSError, LookupError, ValueError) as exc:
                    raise ValueError(
                        f"Cannot parse perform readback {scoped_path.name} for {cmd}: {exc}"
                    ) from exc
                object_id = scoped.get("id")
                if not object_id or object_id not in objects:
                    raise ValueError(
                        f"Perform readback {scoped_path.name} for {cmd} references missing ID "
                        f"{object_id!r}"
                    )
                verify(objects[object_id].tag, scoped.tag, f"{scoped_path.name} object type")
                tags.append(scoped.tag)
            if tags:
                created_by_perform[str(index)] = sorted(tags)
            for key in step.get("args", {}):
                unverified_args.append(f"{cmd}.{key}")
            for key in step.get("refs", {}):
                unverified_args.append(f"{cmd}.{key}")
        else:
            raise ValueError(f"Unsupported native step op {op!r}")

    return {
        "consumed_aliases": consumed_aliases,
        "created_by_perform": created_by_perform,
        "unverified_args": unverified_args,
    }
