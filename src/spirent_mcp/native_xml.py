"""Verify raw native plans against the full TestCenter XML export."""

import xml.etree.ElementTree as ET
from collections import defaultdict
from decimal import Decimal
from ipaddress import ip_address
from pathlib import Path

from .benchmark_xml import number_fields, number_list, verify, xml_root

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
        return [
            Decimal(int(part, 16))
            if part.lower().startswith(("0x", "-0x"))
            else Decimal(part)
            for part in text.split()
        ]
    if field == "FrameConfig" and text.strip():
        return ET.canonicalize(text, strip_text=True)
    return text


def verified_scope() -> list[str]:
    """Return the exact XML aspects verified for a native objects export."""
    return ["ports", "native_objects", "relations_and_attributes"]


def _resolve_target_ids(
    target_alias: str,
    aliases: dict[str, ET.Element],
    bound_aliases: dict[str, list[ET.Element]],
    consumed_aliases: set[str],
    label: str,
) -> list[str]:
    if target_alias in consumed_aliases:
        raise ValueError(f"Target alias {target_alias!r} in {label} was consumed")
    if target_alias in aliases:
        return [aliases[target_alias].attrib["id"]]
    if target_alias in bound_aliases:
        return [elem.attrib["id"] for elem in bound_aliases[target_alias]]
    raise ValueError(f"Unknown target alias {target_alias!r} in {label}")


def _verify_object_state(
    alias: str,
    obj: ET.Element,
    attributes: dict,
    targets: dict[str, list[str]],
    aliases: dict[str, ET.Element],
    bound_aliases: dict[str, list[ET.Element]],
    consumed_aliases: set[str],
    objects: dict[str, ET.Element],
    relations: dict[tuple[str, str], set[str]],
    types: dict[str, dict],
    effective_type_fn,
) -> None:
    object_id = obj.attrib["id"]
    writable = types[obj.tag]["writable"]
    for field, expected in attributes.items():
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
        kind = (
            "bool"
            if field == "Active"
            else "string"
            if field == "Name"
            else effective_type_fn(writable[field])
        )
        verify(_semantic_value(field, kind, owner.attrib[persisted]),
               _semantic_value(field, kind, expected), f"{alias}.{field}")

    for relation, target_refs in targets.items():
        expected_ids: set[str] = set()
        for target in target_refs:
            expected_ids.update(
                _resolve_target_ids(
                    target, aliases, bound_aliases, consumed_aliases, f"{alias}.{relation}"
                )
            )
        verify(relations[object_id, relation], expected_ids, f"{alias}.{relation} target IDs")


_ERRORED_BOOL_ENUM_ARGS = (
    ("EnableCrc", "bool"),
    ("EnableUndersize", "bool"),
    ("EnableOversize", "bool"),
    ("TrafficVerificationAbortOnFail", "bool"),
    ("DurationMode", "enum"),
    ("LoadUnits", "enum"),
    ("LatencyType", "enum"),
    ("LearningFreqMode", "enum"),
    ("TrafficVerificationFreqMode", "enum"),
)
_ERRORED_NUMERIC_ARGS = (
    "BurstSize",
    "Crc",
    "Undersize",
    "Oversize",
    "MaxLegalFrameSize",
    "NumOfTrials",
    "TrafficVerificationTxFrameCount",
    "TrafficVerificationTxFrameRate",
)


def _normalize_load_list(raw: object) -> list:
    if isinstance(raw, (list, tuple)):
        loads = list(raw)
    elif isinstance(raw, str):
        loads = raw.split()
    else:
        loads = [raw]
    if not loads:
        raise ValueError("Rfc2889ErroredFramesFilteringConfig.CustomLoadList must not be empty")
    return loads


def _verify_errored_filtering_args(
    root: ET.Element, args: dict, unverified: list[str]
) -> None:
    project = root.find("Project")
    config = None if project is None else project.find("Rfc2889ErroredFramesFilteringConfig")
    if config is None:
        for key in args:
            unverified.append(f"Rfc2889SetupErroredFramesFilteringTest.{key}")
        return
    verified_keys: set[str] = set()
    for arg_name, arg_kind in _ERRORED_BOOL_ENUM_ARGS:
        if arg_name not in args:
            continue
        if arg_name not in config.attrib:
            raise ValueError(f"Rfc2889ErroredFramesFilteringConfig.{arg_name} is missing from XML")
        verify(
            _semantic_value(arg_name, arg_kind, config.attrib[arg_name]),
            _semantic_value(arg_name, arg_kind, args[arg_name]),
            f"Rfc2889ErroredFramesFilteringConfig.{arg_name}",
        )
        verified_keys.add(arg_name)
    numeric_fields = {
        field: args[field] for field in _ERRORED_NUMERIC_ARGS if field in args
    }
    if "Duration" in args:
        mode = str(args.get("DurationMode") or config.attrib.get("DurationMode", "SECONDS")).upper()
        target_attr = "DurationBursts" if mode == "BURSTS" else "DurationSeconds"
        numeric_fields[target_attr] = args["Duration"]
        verified_keys.add("Duration")
    if numeric_fields:
        number_fields(config, numeric_fields)
        verified_keys.update(key for key in _ERRORED_NUMERIC_ARGS if key in args)
    if "LoadList" in args:
        verify(
            config.attrib.get("LoadType"),
            "CUSTOM",
            "Rfc2889ErroredFramesFilteringConfig.LoadType",
        )
        number_list(config, "CustomLoadList", _normalize_load_list(args["LoadList"]))
        verified_keys.add("LoadList")
    for key in args:
        if key not in verified_keys:
            unverified.append(f"Rfc2889SetupErroredFramesFilteringTest.{key}")


def _parse_scoped_element(
    scoped_path: Path, objects: dict[str, ET.Element], label: str
) -> ET.Element:
    try:
        scoped = xml_root(scoped_path)
    except (ET.ParseError, OSError, LookupError, ValueError) as exc:
        raise ValueError(f"Cannot parse {label} {scoped_path.name}: {exc}") from exc
    object_id = scoped.get("id")
    if not object_id:
        raise ValueError(
            f"{label} {scoped_path.name} has no root id (root <{scoped.tag}>); "
            "SaveAsXml -Scope must export the object itself"
        )
    obj = objects.get(object_id)
    if obj is None:
        raise ValueError(
            f"{label} {scoped_path.name} references missing ID {object_id!r}"
        )
    verify(obj.tag, scoped.tag, f"{scoped_path.name} object type")
    return obj


def check_objects_export(xml_path: Path, params: dict, readback_dir: Path) -> dict:
    """Resolve created/bound aliases by scoped vendor export IDs and check the published graph."""
    from .native_plan import _effective_type, config_types

    root = xml_root(xml_path)
    project = root.find("Project")
    if project is None:
        raise ValueError("Missing project in native objects export")
    ports = {"/".join(port.attrib["Location"].rsplit("/", 2)[-2:]): port
             for port in project.findall("Port")}
    verify(set(ports), set(params["ports"]), "native objects port locations")
    verify(len(project.findall("Port")), len(ports), "native objects port count")
    aliases: dict[str, ET.Element] = {
        "project": project,
        **{f"port{i}": ports[location] for i, location in enumerate(params["ports"], 1)},
    }
    bound_aliases: dict[str, list[ET.Element]] = {}
    objects: dict[str, ET.Element] = {}
    relations: dict[tuple[str, str], set[str]] = defaultdict(set)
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
    consumed_set: set[str] = set()
    created_by_perform: dict[str, list[str]] = {}
    unverified_args: list[str] = []
    effective_state: dict[str, dict] = {}

    for index, step in enumerate(params["steps"], 1):
        op = step.get("op", "create")
        if op == "create":
            alias = step["name"]
            if (readback_dir / f"{index}.consumed").is_file():
                consumed_aliases.append(alias)
                consumed_set.add(alias)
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
            parent_ids = _resolve_target_ids(
                parent_alias, aliases, bound_aliases, consumed_set, f"{alias} parent"
            )
            if len(parent_ids) != 1:
                raise ValueError(
                    f"Parent alias {parent_alias!r} for {alias} resolved to "
                    f"{len(parent_ids)} objects"
                )
            verify(parents[obj].attrib["id"], parent_ids[0], f"{alias} parent ID")
            aliases[alias] = obj
            effective_state[alias] = {
                "obj": obj,
                "attributes": dict(step.get("attributes", {})),
                "targets": {k: list(v) for k, v in step.get("targets", {}).items()},
            }
        elif op == "config":
            alias = step["ref"]
            if alias in consumed_set:
                continue
            if alias not in effective_state:
                raise ValueError(f"Cannot verify config step for unavailable alias {alias!r}")
            effective_state[alias]["attributes"].update(step.get("attributes", {}))
            for relation, refs in step.get("targets", {}).items():
                effective_state[alias]["targets"][relation] = list(refs)
        elif op == "perform":
            cmd = step["command"]
            perform_files = sorted(
                readback_dir.glob(f"perform-{index}-*.xml"),
                key=lambda path: int(path.stem.rsplit("-", 1)[1]),
            )
            tags: list[str] = []
            for scoped_path in perform_files:
                obj = _parse_scoped_element(
                    scoped_path, objects, f"Perform readback for {cmd}"
                )
                tags.append(obj.tag)
            if tags:
                created_by_perform[str(index)] = sorted(tags)
            if bind := step.get("bind"):
                bind_files = sorted(
                    readback_dir.glob(f"bind-{index}-*.xml"),
                    key=lambda path: int(path.stem.rsplit("-", 1)[1]),
                )
                bound_objs = [
                    _parse_scoped_element(p, objects, f"Bind readback for {cmd} ({bind})")
                    for p in bind_files
                ]
                if not bound_objs:
                    raise ValueError(f"Missing bind readback for {cmd} alias {bind!r}")
                bound_aliases[bind] = bound_objs
            if cmd == "Rfc2889SetupErroredFramesFilteringTest":
                _verify_errored_filtering_args(root, step.get("args", {}), unverified_args)
            else:
                for key in step.get("args", {}):
                    unverified_args.append(f"{cmd}.{key}")
            for key in step.get("refs", {}):
                unverified_args.append(f"{cmd}.{key}")
        else:
            raise ValueError(f"Unsupported native step op {op!r}")

    for alias, state in effective_state.items():
        _verify_object_state(
            alias,
            state["obj"],
            state["attributes"],
            state["targets"],
            aliases,
            bound_aliases,
            consumed_set,
            objects,
            relations,
            types,
            _effective_type,
        )

    return {
        "consumed_aliases": consumed_aliases,
        "created_by_perform": created_by_perform,
        "unverified_args": list(dict.fromkeys(unverified_args)),
    }
