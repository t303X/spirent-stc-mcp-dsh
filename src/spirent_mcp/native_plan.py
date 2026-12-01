"""Offline native configuration plans with explicit, separate confirmation."""
from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import IPv4Address, IPv6Address
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StrictInt,
    Tag,
    field_validator,
    model_validator,
)

from .runs import ROOT, validate_lab

Ref = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")]
Port = Annotated[str, Field(pattern=r"^[1-9][0-9]*/[1-9][0-9]*$")]
Scalar = str | int | float | bool
CORE_INTERFACE_TYPES = frozenset({"EthIIIf", "Ipv4If", "Ipv6If", "VlanIf"})
INT_WIDTH_BOUNDS = {
    "u8": (0, 255),
    "u16": (0, 65535),
    "u32": (0, 4294967295),
    "u64": (0, (1 << 64) - 1),
    "s8": (-128, 127),
    "s16": (-32768, 32767),
    "s32": (-(1 << 31), (1 << 31) - 1),
    "s64": (-(1 << 63), (1 << 63) - 1),
}
INT_TYPES = frozenset(INT_WIDTH_BOUNDS)
NUMERIC_TYPES = INT_TYPES | frozenset({"double", "float"})
FILE_ARG_TYPES = frozenset({"inputFilePath", "outputFilePath"})
TYPE_FALLBACK_RE = re.compile(
    r"\bType\s+(handle|inputFilePath|outputFilePath|bool|enum|string|ip|ipv6|mac|"
    r"u8|u16|u32|u64|s8|s16|s32|s64|double|float)\b"
)
INT_LITERAL_RE = re.compile(r"^-?(?:0[xX][0-9a-fA-F]+|\d+)$")
LIST_DESC_RE = re.compile(
    r"(?:\blist\s+of\b|\(list\b|\ba\s+list\b|\beach\s+of\s+the\s+elements\b)"
)
STRICT_NUM_RE = re.compile(
    r"^-?(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)$"
)
MAC_COLON_RE = re.compile(
    r"^(?:(?:[0-9A-Fa-f]{2}:){5}|(?:[0-9A-Fa-f]{2}-){5})[0-9A-Fa-f]{2}$"
)
MAC_DOT_RE = re.compile(r"^(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}$")
TOKEN_RE = re.compile(r"[A-Z][a-z]*|[0-9]+|[a-z]+")
CONFIRMATION_GUIDANCE = (
    "Show the complete plan and its plan_id to the user, then wait for the user's explicit "
    "approval of that plan before calling confirm. If the plan changes, show the new plan "
    "and obtain fresh approval before confirming its new plan_id."
)
CONFIRMATION_FAILURE_GUIDANCE = (
    "Stop immediately after a confirm error. If the plan needs changes, show the revised "
    "plan and its new plan_id, then wait for the user's explicit approval in a subsequent "
    "turn before confirming it."
)
PENDING_TTL_SECONDS = 1800
PENDING_MAX = 32


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Create(StrictModel):
    """Create a TestCenter configuration object under project, portN, or a prior alias."""

    op: Literal["create"] = "create"
    name: Ref = Field(description="New unique alias for the created object.")
    object_type: str = Field(description="Catalog config_type with creatable_in_plan=true.")
    parent: Ref = Field(
        default="project",
        description="Parent alias: 'project', 'port1'..'portN', or an earlier created/bound alias.",
    )
    attributes: dict[str, Scalar] = Field(
        default_factory=dict,
        description="Scalar attributes from the catalog writable table (no handle fields).",
    )
    targets: dict[str, list[Ref]] = Field(
        default_factory=dict,
        description="Relation name mapped to non-empty target alias lists.",
    )


class Config(StrictModel):
    """Update attributes or relations on an earlier created object alias."""

    op: Literal["config"]
    ref: Ref = Field(
        description="Earlier created object alias (not project, portN, or perform bind).",
    )
    attributes: dict[str, Scalar] = Field(default_factory=dict)
    targets: dict[str, list[Ref]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_updates(self) -> Config:
        if not self.attributes and not self.targets:
            raise ValueError("config step requires non-empty attributes or targets")
        return self


class Perform(StrictModel):
    """Invoke an allowed TestCenter configuration or setup command."""

    op: Literal["perform"]
    command: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{0,79}$")] = Field(
        description="Catalog command with performable_in_plan=true.",
    )
    args: dict[str, Scalar | list[Scalar]] = Field(
        default_factory=dict,
        description="Non-handle command arguments (scalar or list).",
    )
    refs: dict[str, list[Ref]] = Field(
        default_factory=dict,
        description="Handle parameters from command handle_args mapped to alias lists.",
    )
    bind: Ref | None = Field(
        default=None,
        description="Optional new alias capturing -ReturnList when present in command readonly.",
    )

    @field_validator("command", mode="before")
    @classmethod
    def reject_dotted_command(cls, value: object) -> object:
        if isinstance(value, str) and "." in value:
            raise ValueError(
                f"Command {value} is not allowed in offline plans (execution/file/session/"
                "chassis/namespaced commands are reserved for the service). Configuration "
                "commands such as DeviceGenConfigExpand or Rfc*Setup*Test are allowed."
            )
        return value


def _step_op(value: object) -> str:
    if isinstance(value, dict):
        return value.get("op", "create")
    return getattr(value, "op", "create")


Step = Annotated[
    Annotated[Create, Tag("create")]
    | Annotated[Config, Tag("config")]
    | Annotated[Perform, Tag("perform")],
    Discriminator(_step_op),
]


class Objects(StrictModel):
    """Port aliases are port1, port2 etc. Each step can reference earlier aliases."""

    kind: Literal["objects"]
    ports: list[Port] = Field(min_length=1)
    steps: list[Step] = Field(min_length=1, max_length=64)


class Broadcast(StrictModel):
    """Native RFC 2889 broadcast configuration. First port sends, remaining ports receive."""

    kind: Literal["broadcast_forwarding"]
    ports: list[Port] = Field(min_length=3, max_length=15)
    frame_sizes: list[Annotated[StrictInt, Field(ge=64, le=16383)]] = Field(min_length=1)
    duration_sec: StrictInt = Field(ge=1, le=86400)
    min_pct: float = Field(ge=0.001, le=100)
    initial_pct: float = Field(ge=0.001, le=100)
    max_pct: float = Field(ge=0.001, le=100)

    @field_validator("min_pct", "initial_pct", "max_pct", mode="before")
    @classmethod
    def reject_bool_rate(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("rate percentages must be numbers, not booleans")
        return value

    @model_validator(mode="after")
    def ordered_rates(self):
        if not self.min_pct <= self.initial_pct <= self.max_pct:
            raise ValueError("min_pct <= initial_pct <= max_pct is required")
        return self


@lru_cache(maxsize=1)
def _catalog_data() -> dict:
    return json.loads((ROOT / "capabilities/api_catalog.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def config_types() -> dict[str, dict]:
    return {row["name"]: row for row in _catalog_data()["config_types"]}


@lru_cache(maxsize=1)
def commands() -> dict[str, dict]:
    return {row["name"]: row for row in _catalog_data()["commands"]}


@lru_cache(maxsize=1)
def command_policy() -> dict:
    return json.loads((ROOT / "capabilities/command_policy.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _allow_patterns() -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pat) for pat in command_policy().get("allow_patterns", []))


@lru_cache(maxsize=1)
def interface_types() -> frozenset[str]:
    types = config_types()
    found = {
        name for name, entry in types.items()
        if name.endswith("If") and (
            "StackedOnEndpoint" in entry.get("relations", [])
            or "EmulatedDevice" in entry.get("parents", [])
            or name in CORE_INTERFACE_TYPES
        )
    }
    return frozenset(found | CORE_INTERFACE_TYPES)


@lru_cache(maxsize=1)
def _relation_target_types() -> dict[str, frozenset[str]]:
    ifaces = interface_types()
    return {
        "AffiliationPort": frozenset({"Port"}),
        "SelectedPort": frozenset({"Port"}),
        "StackedOnEndpoint": ifaces,
        "OptionallyStackedOnEndpoint": ifaces,
        "TopLevelIf": ifaces,
    }


def _effective_type(spec: dict) -> str:
    kind = spec.get("type", "")
    values = spec.get("values") or []
    if not kind:
        match = TYPE_FALLBACK_RE.search(spec.get("description", ""))
        if match:
            kind = match.group(1)
    if values:
        upper = [v.upper() for v in values]
        if upper in (["TRUE", "FALSE"], ["FALSE", "TRUE"]) and kind in ("", *INT_TYPES):
            return "bool"
        if kind in ("", *INT_TYPES) and any(not INT_LITERAL_RE.fullmatch(v) for v in values):
            return "enum"
    return kind


def _attribute_rejection(owner: str, field: str, spec: dict) -> str | None:
    policy = command_policy()
    deny_names = set(policy.get("deny_attr_names", ()))
    deny_suffixes = tuple(policy.get("deny_attr_suffixes", ()))
    if (
        field in deny_names
        or field.endswith(deny_suffixes)
        or _effective_type(spec) in FILE_ARG_TYPES
    ):
        return (
            f"Parameter {owner}.{field} is not allowed in offline plans "
            "(external process and host file-path attributes are reserved)."
        )
    return None


def _type_rejection(name: str) -> str | None:
    types = config_types()
    if name not in types:
        return (
            f"Unknown TestCenter object type {name!r}; "
            'use action="search" to inspect supported types.'
        )
    if "." in name:
        return (
            f"Object type {name} is not allowed in offline plans "
            "(internal methodology/results types are reserved for the service)."
        )
    policy = command_policy()
    tokens = set(TOKEN_RE.findall(name))
    if name in policy["deny_create_types"] or "Chassis" in tokens or "License" in tokens:
        return (
            f"Object type {name} is not allowed in offline plans "
            "(project, port, sequencer, chassis, and license objects are managed by the service). "
            "Use port1/port2 or project as parent/targets instead."
        )
    if any(_effective_type(attr) in FILE_ARG_TYPES for attr in types[name]["writable"].values()):
        return (
            f"Object type {name} is not allowed in offline plans "
            "(file-importing/exporting configuration objects are reserved)."
        )
    return None


def _command_rejection(name: str) -> str | None:
    cmds = commands()
    if name not in cmds:
        return (
            f"Unknown TestCenter command {name!r}; "
            'use action="search" to inspect catalog. '
            "Configuration commands such as DeviceGenConfigExpand or Rfc*Setup*Test are allowed."
        )
    policy = command_policy()
    tokens = set(TOKEN_RE.findall(name))
    bad_tokens = tokens & set(policy["deny_tokens"])
    file_args = cmds[name].get("file_args") or []
    allow_exact = set(policy.get("allow_exact", []))
    allowed_by_rule = name in allow_exact or any(p.fullmatch(name) for p in _allow_patterns())
    if (
        "." in name
        or file_args
        or (bad_tokens and name not in allow_exact)
        or not allowed_by_rule
    ):
        return (
            f"Command {name} is not allowed in offline plans "
            "(execution/file/session/chassis/meta commands are reserved for the service). "
            "Configuration commands such as DeviceGenConfigExpand or Rfc*Setup*Test are allowed."
        )
    return None


def is_creatable_type(name: str) -> bool:
    return _type_rejection(name) is None


def is_performable_command(name: str) -> bool:
    return _command_rejection(name) is None


def lookup(query: str, exact: bool) -> dict:
    if not query.strip():
        raise ValueError("Supply a TestCenter object or command name.")
    types = config_types()
    cmds = commands()
    if exact:
        in_types = query in types
        in_cmds = query in cmds
        if in_types and in_cmds:
            return {
                **types[query],
                "creatable_in_plan": is_creatable_type(query),
                "performable_in_plan": is_performable_command(query),
                "command_spec": cmds[query],
            }
        if in_types:
            return {**types[query], "creatable_in_plan": is_creatable_type(query)}
        if in_cmds:
            return {**cmds[query], "performable_in_plan": is_performable_command(query)}
        raise ValueError(
            f"Unknown object or command '{query}'; "
            'use action="search" to find vendor object and command names.'
        )

    term = query.casefold()
    type_hits = [name for name in types if term in name.casefold()]
    cmd_hits = [name for name in cmds if term in name.casefold()]
    type_cap = min(20, len(type_hits))
    cmd_cap = min(20, len(cmd_hits))
    if type_cap + cmd_cap < 40:
        extra = 40 - (type_cap + cmd_cap)
        if len(type_hits) > type_cap:
            add_t = min(extra, len(type_hits) - type_cap)
            type_cap += add_t
            extra -= add_t
        if extra and len(cmd_hits) > cmd_cap:
            cmd_cap += min(extra, len(cmd_hits) - cmd_cap)

    seen: list[str] = []
    seen_set: set[str] = set()
    for name in type_hits[:type_cap] + cmd_hits[:cmd_cap]:
        if name not in seen_set:
            seen.append(name)
            seen_set.add(name)
    total_unique = len(set(type_hits) | set(cmd_hits))
    return {
        "matches": seen,
        "truncated": total_unique > len(seen),
        "kinds": {
            name: (
                "config_type+command"
                if (name in types and name in cmds)
                else "config_type"
                if name in types
                else "command"
            )
            for name in seen
        },
        "creatable_in_plan": {name: is_creatable_type(name) for name in seen if name in types},
        "performable_in_plan": {
            name: is_performable_command(name) for name in seen if name in cmds
        },
    }


def _supports_list_string(field: str, spec: dict) -> bool:
    if field.endswith(("List", "Array", "Stack")) or field == "IfCount":
        return True
    return bool(LIST_DESC_RE.search(spec.get("description", "").casefold()))


def _parse_numeric(kind: str, owner: str, field: str, raw: object) -> int | float:
    if isinstance(raw, bool):
        raise ValueError(f"{owner}.{field} expects numeric type {kind}, got boolean {raw!r}.")
    if isinstance(raw, str):
        text = raw.strip()
        if not STRICT_NUM_RE.fullmatch(text):
            raise ValueError(f"{owner}.{field} expects numeric type {kind}, got {raw!r}.")
        num: int | float = (
            int(text, 16)
            if text.lower().startswith(("0x", "-0x"))
            else float(text) if ("." in text or "e" in text or "E" in text) else int(text)
        )
    elif isinstance(raw, (int, float)):
        num = raw
    else:
        raise ValueError(f"{owner}.{field} expects numeric type {kind}, got {raw!r}.")
    if isinstance(num, float) and (math.isnan(num) or math.isinf(num)):
        raise ValueError(f"{owner}.{field} must be finite, got {raw!r}.")
    if kind in INT_TYPES and isinstance(num, float) and not num.is_integer():
        raise ValueError(f"{owner}.{field} ({kind}) requires integer value(s), got {raw!r}.")
    return int(num) if (kind in INT_TYPES and isinstance(num, float)) else num


def _check_numeric_bounds(kind: str, owner: str, field: str, spec: dict, num: int | float) -> None:
    lo = spec.get("min")
    hi = spec.get("max")
    if lo is None and hi is None and kind in INT_WIDTH_BOUNDS:
        lo, hi = INT_WIDTH_BOUNDS[kind]
    if lo is not None and num < lo:
        raise ValueError(
            f"{owner}.{field}={num} is below minimum {lo} (allowed range {lo}..{hi})."
        )
    if hi is not None and num > hi:
        raise ValueError(
            f"{owner}.{field}={num} exceeds maximum {hi} (allowed range {lo}..{hi})."
        )


def _validate_scalar_or_list(
    owner: str,
    field: str,
    spec: dict,
    value: object,
    *,
    allow_list: bool,
) -> Scalar | list[Scalar]:
    if isinstance(value, list):
        if not allow_list or not value:
            raise ValueError(f"{owner}.{field} expects a non-empty list of valid values.")
        return [
            _validate_scalar_or_list(owner, field, spec, item, allow_list=False)
            for item in value
        ]  # type: ignore[return-value]

    kind = _effective_type(spec)
    # Guard against catalog parser misalignments on Active/Name attributes.
    if field == "Active":
        kind = "bool"
    elif field == "Name":
        kind = "string"

    if kind == "handle":
        raise ValueError(
            f"Parameter {owner}.{field} is a handle parameter and cannot be passed as a scalar "
            "attribute; use relations/targets or perform refs instead."
        )
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.upper() in {"TRUE", "FALSE"}:
            return value.upper()
        raise ValueError(
            f"{owner}.{field} expects a boolean (True/False or 'TRUE'/'FALSE'), got {value!r}."
        )
    if kind == "enum":
        values = spec.get("values") or []
        if not isinstance(value, str):
            raise ValueError(f"{owner}.{field} must be a string enum, got {value!r}.")
        enum_map = {item.upper(): item for item in values}
        if enum_map:
            canonical = enum_map.get(value.upper())
            if canonical is None:
                raise ValueError(f"{owner}.{field} must be one of {values}, got {value!r}.")
            return canonical
        return value
    if kind in NUMERIC_TYPES:
        if isinstance(value, str):
            parts = value.split()
            if not parts:
                raise ValueError(f"{owner}.{field} expects a numeric value, got empty string.")
            if len(parts) > 1:
                if not _supports_list_string(field, spec):
                    raise ValueError(
                        f"{owner}.{field} expects a single numeric value, got {value!r}."
                    )
                normalized_parts = []
                for part in parts:
                    num = _parse_numeric(kind, owner, field, part)
                    _check_numeric_bounds(kind, owner, field, spec, num)
                    normalized_parts.append(str(num))
                return " ".join(normalized_parts)
            num = _parse_numeric(kind, owner, field, parts[0])
            _check_numeric_bounds(kind, owner, field, spec, num)
            return num
        num = _parse_numeric(kind, owner, field, value)
        _check_numeric_bounds(kind, owner, field, spec, num)
        return num
    if kind == "ip":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{owner}.{field} expects an IPv4 address string, got {value!r}.")
        parts = value.split()
        if len(parts) > 1 and not _supports_list_string(field, spec):
            raise ValueError(f"{owner}.{field} expects a single IPv4 address, got {value!r}.")
        for part in parts:
            try:
                IPv4Address(part)
            except ValueError as exc:
                raise ValueError(
                    f"{owner}.{field} expects a valid IPv4 address, got {part!r}."
                ) from exc
        return value
    if kind == "ipv6":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{owner}.{field} expects an IPv6 address string, got {value!r}.")
        parts = value.split()
        if len(parts) > 1 and not _supports_list_string(field, spec):
            raise ValueError(f"{owner}.{field} expects a single IPv6 address, got {value!r}.")
        for part in parts:
            try:
                IPv6Address(part)
            except ValueError as exc:
                raise ValueError(
                    f"{owner}.{field} expects a valid IPv6 address, got {part!r}."
                ) from exc
        return value
    if kind == "mac":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{owner}.{field} expects a MAC address string, got {value!r}.")
        parts = value.split()
        if len(parts) > 1 and not _supports_list_string(field, spec):
            raise ValueError(f"{owner}.{field} expects a single MAC address, got {value!r}.")
        for part in parts:
            if not (MAC_COLON_RE.fullmatch(part) or MAC_DOT_RE.fullmatch(part)):
                raise ValueError(
                    f"{owner}.{field} expects a valid MAC address, got {part!r}."
                )
        return value
    if isinstance(value, bool):
        raise ValueError(f"{owner}.{field} expects {kind or 'string'}, got boolean {value!r}.")
    if not isinstance(value, (str, int, float)):
        raise ValueError(f"{owner}.{field} expects a scalar value, got {value!r}.")
    return value


def _validate_attributes_and_targets(
    owner: str,
    entry: dict,
    attributes: dict[str, Scalar],
    targets: dict[str, list[Ref]],
    aliases: dict[str, str],
) -> dict[str, Scalar]:
    writable = entry["writable"]
    normalized: dict[str, Scalar] = {}
    for field, value in attributes.items():
        if field not in writable:
            raise ValueError(f"Unknown writable attribute {field!r} for {owner}.")
        if reason := _attribute_rejection(owner, field, writable[field]):
            raise ValueError(reason)
        normalized[field] = _validate_scalar_or_list(
            owner, field, writable[field], value, allow_list=False
        )  # type: ignore[assignment]
    target_rules = _relation_target_types()
    for relation, refs in targets.items():
        if relation not in entry["relations"] or not refs:
            raise ValueError(f"Unknown relation or empty target list in {owner}: {relation}")
        if len(refs) != len(set(refs)):
            raise ValueError(f"Duplicate target aliases in {owner}.{relation}: {refs}")
        for ref in refs:
            if ref not in aliases:
                raise ValueError(
                    f"Unknown relation or target in {owner}: {relation} "
                    f"(unknown alias {ref!r}; define it in an earlier create or perform bind step)."
                )
        allowed_types = target_rules.get(relation)
        if allowed_types is not None:
            for ref in refs:
                if aliases[ref] != "*" and aliases[ref] not in allowed_types:
                    expected = ", ".join(sorted(allowed_types))
                    raise ValueError(
                        f"Invalid target {ref} ({aliases[ref]}) for "
                        f"{owner}.{relation}. Expected: {expected}."
                    )
    return normalized


def _validate_steps(ports: list[str], steps: list[Step]) -> None:
    types = config_types()
    cmds = commands()
    aliases: dict[str, str] = {
        "project": "Project",
        **{f"port{i + 1}": "Port" for i in range(len(ports))},
    }
    for step in steps:
        if isinstance(step, Create):
            if reason := _type_rejection(step.object_type):
                raise ValueError(reason)
            if step.name in aliases:
                raise ValueError(
                    f"Invalid alias or parent for {step.name}: "
                    f"alias {step.name!r} is already defined; pick a distinct step name."
                )
            if step.parent not in aliases:
                raise ValueError(
                    f"Invalid alias or parent for {step.name}: unknown parent {step.parent!r}; "
                    "reference project, portN, or an earlier step name."
                )
            entry = types[step.object_type]
            parent_type = aliases[step.parent]
            if (parent_type == "*" and not entry["parents"]) or (
                parent_type != "*" and parent_type not in entry["parents"]
            ):
                raise ValueError(
                    f"Invalid alias or parent for {step.name}: {step.parent} ({parent_type}) "
                    f"is not valid for {step.object_type}. Allowed parents: {entry['parents']}."
                )
            step.attributes = _validate_attributes_and_targets(
                step.name, entry, step.attributes, step.targets, aliases
            )
            aliases[step.name] = step.object_type
        elif isinstance(step, Config):
            if step.ref not in aliases:
                raise ValueError(
                    f"Unknown alias {step.ref!r} in config step; "
                    "reference an earlier created object alias."
                )
            ref_type = aliases[step.ref]
            if ref_type in {"Project", "Port", "*"}:
                raise ValueError(
                    f"Cannot config {step.ref} ({ref_type}): config applies only to created "
                    "objects with a known catalog type, not ports, project, or bound handles."
                )
            step.attributes = _validate_attributes_and_targets(
                step.ref, types[ref_type], step.attributes, step.targets, aliases
            )
        else:
            if reason := _command_rejection(step.command):
                raise ValueError(reason)
            entry = cmds[step.command]
            writable = entry["writable"]
            handle_args = set(entry["handle_args"])
            normalized_args: dict[str, Scalar | list[Scalar]] = {}
            for field, value in step.args.items():
                if field in handle_args:
                    raise ValueError(
                        f"Parameter {step.command}.{field} is a handle parameter; "
                        "move it from args to refs and reference an earlier alias."
                    )
                if field not in writable:
                    raise ValueError(
                        f"Unknown writable argument {field!r} for command {step.command}."
                    )
                if reason := _attribute_rejection(step.command, field, writable[field]):
                    raise ValueError(reason)
                normalized_args[field] = _validate_scalar_or_list(
                    step.command,
                    field,
                    writable[field],
                    value,
                    allow_list=_supports_list_string(field, writable[field]),
                )
            step.args = normalized_args
            for field, refs in step.refs.items():
                if field not in writable:
                    raise ValueError(
                        f"Unknown argument {field!r} for command {step.command}."
                    )
                if field not in handle_args:
                    raise ValueError(
                        f"Parameter {step.command}.{field} is not a handle parameter; "
                        "move it from refs to args."
                    )
                if not refs:
                    raise ValueError(
                        f"Empty reference list for {step.command}.{field}; "
                        "supply at least one alias."
                    )
                for ref in refs:
                    if ref not in aliases:
                        raise ValueError(
                            f"Unknown alias {ref!r} in {step.command}.{field}; "
                            "define it in an earlier create or perform bind step."
                        )
            if step.bind is not None:
                if step.bind in aliases:
                    raise ValueError(
                        f"Bind alias {step.bind!r} is already defined; choose a new alias."
                    )
                if "ReturnList" not in entry["readonly"]:
                    raise ValueError(
                        f"Command {step.command} does not output ReturnList in readonly "
                        f"attributes and cannot bind alias {step.bind!r}."
                    )
                aliases[step.bind] = "*"


def broadcast_steps(plan: Broadcast, endpoints: dict[str, dict]) -> list[dict]:
    """Expand a broadcast benchmark request into generic create/perform steps."""
    steps: list[dict] = []
    for index, port in enumerate(plan.ports, 1):
        endpoint = endpoints[port]
        steps.extend([
            {
                "op": "create",
                "name": f"gen{index}",
                "object_type": "EmulatedDeviceGenParams",
                "parent": "project",
                "attributes": {"Count": 1},
                "targets": {"SelectedPort": [f"port{index}"]},
            },
            {
                "op": "create",
                "name": f"eth{index}",
                "object_type": "DeviceGenEthIIIfParams",
                "parent": f"gen{index}",
                "attributes": {"UseDefaultPhyMac": "FALSE", "SrcMac": endpoint["mac"]},
            },
            {
                "op": "create",
                "name": f"ip{index}",
                "object_type": "DeviceGenIpv4IfParams",
                "parent": f"gen{index}",
                "attributes": {"Addr": endpoint["ipv4"], "PrefixLength": 16},
            },
            {
                "op": "perform",
                "command": "DeviceGenConfigExpand",
                "args": {"DeleteExisting": "NO"},
                "refs": {"GenParams": [f"gen{index}"]},
                "bind": f"dev{index}",
            },
        ])
    steps.append({
        "op": "perform",
        "command": "Rfc2889SetupBroadcastFrameForwardingTest",
        "args": {
            "FrameSizeList": list(plan.frame_sizes),
            "Duration": plan.duration_sec,
            "DurationMode": "SECONDS",
            "SearchMode": "BINARY",
            "RateLowerLimit": plan.min_pct,
            "RateInitial": plan.initial_pct,
            "RateUpperLimit": plan.max_pct,
        },
        "refs": {
            "SrcDeviceList": ["dev1"],
            "DstDeviceList": [f"dev{index}" for index in range(2, len(plan.ports) + 1)],
        },
    })
    return steps


@dataclass(frozen=True)
class PlanEntry:
    created_at: float
    lab: str
    parameters: dict


_pending: dict[str, PlanEntry] = {}
_lock = Lock()


def _prune_pending(now: float) -> None:
    """Drop expired entries and the oldest entries above the size cap. Call under _lock."""
    expired = [
        key for key, entry in _pending.items()
        if now - entry.created_at > PENDING_TTL_SECONDS
    ]
    for key in expired:
        del _pending[key]
    while len(_pending) >= PENDING_MAX:
        oldest = min(_pending, key=lambda key: _pending[key].created_at)
        del _pending[oldest]


def preview(lab: str, plan: Objects | Broadcast) -> dict:
    validate_lab(lab, plan.ports)
    parameters = plan.model_dump(mode="json", exclude_none=True)
    if isinstance(plan, Objects):
        _validate_steps(plan.ports, plan.steps)
        steps = [step.model_dump(mode="json", exclude_none=True) for step in plan.steps]
        parameters["steps"] = deepcopy(steps)
    else:
        endpoints = {
            port: {"mac": f"02:{index.to_bytes(5, 'big').hex(':')}",
                   "ipv4": str(IPv4Address("198.18.0.0") + index), "prefix_length": 16}
            for index, port in enumerate(plan.ports, 1)
        }
        parameters["endpoints"] = endpoints
        expanded = Objects.model_validate({
            "kind": "objects",
            "ports": plan.ports,
            "steps": broadcast_steps(plan, endpoints),
        })
        _validate_steps(expanded.ports, expanded.steps)
        steps = [step.model_dump(mode="json", exclude_none=True) for step in expanded.steps]
        parameters["steps"] = deepcopy(steps)
    key = uuid4().hex
    now = monotonic()
    with _lock:
        _prune_pending(now)
        _pending[key] = PlanEntry(now, lab, deepcopy(parameters))
    return {"state": "awaiting_user_confirmation", "plan_id": key, "lab": lab, "mode": "offline",
            "parameters": parameters, "steps": steps,
            "confirmation_guidance": f"{CONFIRMATION_GUIDANCE} {CONFIRMATION_FAILURE_GUIDANCE}"}


def claim(plan_id: str, confirmed_by_user: bool) -> tuple[str, dict]:
    if not confirmed_by_user:
        raise ValueError(
            "Show the plan to the user and obtain explicit confirmation first. "
            f"{CONFIRMATION_FAILURE_GUIDANCE}"
        )
    with _lock:
        entry = _pending.get(plan_id)
        if entry is None:
            raise ValueError(f"Unknown or already used plan ID. {CONFIRMATION_FAILURE_GUIDANCE}")
        if monotonic() - entry.created_at > PENDING_TTL_SECONDS:
            del _pending[plan_id]
            raise ValueError(
                f"This plan expired; preview it again. {CONFIRMATION_FAILURE_GUIDANCE}"
            )
        del _pending[plan_id]
        return entry.lab, deepcopy(entry.parameters)
