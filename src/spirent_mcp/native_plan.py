"""Offline native configuration plans with explicit, separate confirmation."""
from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import IPv4Address
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    field_validator,
    model_validator,
)

from .runs import ROOT, validate_lab

Ref = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")]
Port = Annotated[str, Field(pattern=r"^[0-9]+/[0-9]+$")]
Scalar = str | int | float | bool
INTERFACE_TYPES = frozenset({"EthIIIf", "Ipv4If", "Ipv6If", "VlanIf"})
RELATION_TARGET_TYPES = {
    "AffiliationPort": frozenset({"Port"}),
    "SelectedPort": frozenset({"Port"}),
    "StackedOnEndpoint": INTERFACE_TYPES,
    "OptionallyStackedOnEndpoint": INTERFACE_TYPES,
    "TopLevelIf": INTERFACE_TYPES,
}
INT_TYPES = frozenset({"u8", "u16", "u32", "u64", "s8", "s16", "s32", "s64"})
NUMERIC_TYPES = INT_TYPES | frozenset({"double", "float"})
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
    op: Literal["create"] = "create"
    name: Ref
    object_type: str
    parent: Ref = "project"
    attributes: dict[str, Scalar] = Field(default_factory=dict)
    targets: dict[str, list[Ref]] = Field(default_factory=dict)


class Config(StrictModel):
    op: Literal["config"]
    ref: Ref
    attributes: dict[str, Scalar] = Field(default_factory=dict)
    targets: dict[str, list[Ref]] = Field(default_factory=dict)


class Perform(StrictModel):
    op: Literal["perform"]
    command: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{0,79}$")]
    args: dict[str, Scalar | list[Scalar]] = Field(default_factory=dict)
    refs: dict[str, list[Ref]] = Field(default_factory=dict)
    bind: Ref | None = None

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
    frame_sizes: list[Annotated[int, Field(ge=64, le=16383)]] = Field(min_length=1)
    duration_sec: int = Field(ge=1, le=86400)
    min_pct: float = Field(ge=0.001, le=100)
    initial_pct: float = Field(ge=0.001, le=100)
    max_pct: float = Field(ge=0.001, le=100)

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


def _type_rejection(name: str) -> str | None:
    if name not in config_types():
        return f"Unknown TestCenter object type {name!r}; use action=\"search\" to inspect catalog."
    policy = command_policy()
    tokens = set(TOKEN_RE.findall(name))
    if name in policy["deny_create_types"] or "Chassis" in tokens or "License" in tokens:
        return (
            f"Object type {name} is not allowed in offline plans "
            "(project, port, sequencer, chassis, and license objects are managed by the service). "
            "Use port1/port2 or project as parent/targets instead."
        )
    return None


def _command_rejection(name: str) -> str | None:
    cmds = commands()
    if name not in cmds:
        return (
            f"Unknown TestCenter command {name!r}; use action=\"search\" to inspect catalog. "
            "Configuration commands such as DeviceGenConfigExpand or Rfc*Setup*Test are allowed."
        )
    policy = command_policy()
    tokens = set(TOKEN_RE.findall(name))
    bad_tokens = tokens & set(policy["deny_tokens"])
    file_args = cmds[name].get("file_args") or []
    if "." in name or (bad_tokens and name not in policy["allow_exact"]) or file_args:
        return (
            f"Command {name} is not allowed in offline plans "
            "(execution/file/session/chassis commands are reserved for the service). "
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
        if query in types:
            return {**types[query], "creatable_in_plan": is_creatable_type(query)}
        if query in cmds:
            return {**cmds[query], "performable_in_plan": is_performable_command(query)}
        raise ValueError(
            f"Unknown object '{query}'; use action=\"search\" to find vendor object names."
        )
    term = query.casefold()
    seen: list[str] = []
    seen_set: set[str] = set()
    for pool in (types, cmds):
        for name in pool:
            if term in name.casefold() and name not in seen_set:
                seen.append(name)
                seen_set.add(name)
                if len(seen) == 40:
                    break
        if len(seen) == 40:
            break
    return {
        "matches": seen,
        "kinds": {name: ("config_type" if name in types else "command") for name in seen},
        "creatable_in_plan": {name: is_creatable_type(name) for name in seen if name in types},
        "performable_in_plan": {
            name: is_performable_command(name) for name in seen if name in cmds
        },
    }


def _parse_numeric(kind: str, owner: str, field: str, raw: object) -> int | float:
    if isinstance(raw, bool):
        raise ValueError(f"{owner}.{field} expects numeric type {kind}, got boolean {raw!r}.")
    if isinstance(raw, str):
        text = raw.strip()
        try:
            num: int | float = (
                int(text, 16)
                if text.lower().startswith(("0x", "-0x"))
                else float(text) if ("." in text or "e" in text or "E" in text) else int(text)
            )
        except ValueError as exc:
            raise ValueError(
                f"{owner}.{field} expects numeric type {kind}, got {raw!r}."
            ) from exc
    elif isinstance(raw, (int, float)):
        num = raw
    else:
        raise ValueError(f"{owner}.{field} expects numeric type {kind}, got {raw!r}.")
    if isinstance(num, float) and (math.isnan(num) or math.isinf(num)):
        raise ValueError(f"{owner}.{field} must be finite, got {raw!r}.")
    if kind in INT_TYPES and isinstance(num, float) and not num.is_integer():
        raise ValueError(f"{owner}.{field} ({kind}) requires integer value(s), got {raw!r}.")
    return int(num) if (kind in INT_TYPES and isinstance(num, float)) else num


def _validate_value(
    owner: str, field: str, spec: dict, value: object, *, allow_list: bool
) -> None:
    kind = spec.get("type", "")
    if kind == "bool":
        if isinstance(value, bool):
            return
        if isinstance(value, str) and value.upper() in {"TRUE", "FALSE"}:
            return
        raise ValueError(
            f"{owner}.{field} expects a boolean (True/False or 'TRUE'/'FALSE'), got {value!r}."
        )
    if kind == "enum":
        values = spec.get("values") or []
        if not isinstance(value, str) or (values and value.upper() not in values):
            raise ValueError(
                f"{owner}.{field} must be one of {values}, got {value!r}."
            )
        return
    if kind in NUMERIC_TYPES:
        if isinstance(value, list):
            if not allow_list or not value:
                raise ValueError(f"{owner}.{field} expects a non-empty numeric list.")
            items: list[object] = value
        elif isinstance(value, str):
            items = value.split()
            if not items:
                raise ValueError(f"{owner}.{field} expects a numeric value, got empty string.")
        else:
            items = [value]
        for item in items:
            num = _parse_numeric(kind, owner, field, item)
            if "min" in spec and num < spec["min"]:
                raise ValueError(
                    f"{owner}.{field}={num} is below minimum {spec['min']} "
                    f"(allowed range {spec['min']}..{spec.get('max')})."
                )
            if "max" in spec and num > spec["max"]:
                raise ValueError(
                    f"{owner}.{field}={num} exceeds maximum {spec['max']} "
                    f"(allowed range {spec.get('min')}..{spec['max']})."
                )


def _validate_attributes_and_targets(
    owner: str,
    entry: dict,
    attributes: dict[str, Scalar],
    targets: dict[str, list[Ref]],
    aliases: dict[str, str],
) -> None:
    writable = entry["writable"]
    for field, value in attributes.items():
        if field not in writable:
            raise ValueError(f"Unknown writable attribute {field!r} for {owner}.")
        _validate_value(owner, field, writable[field], value, allow_list=False)
    for relation, refs in targets.items():
        if relation not in entry["relations"] or not refs:
            raise ValueError(f"Unknown relation or empty target list in {owner}: {relation}")
        for ref in refs:
            if ref not in aliases:
                raise ValueError(
                    f"Unknown relation or target in {owner}: {relation} "
                    f"(unknown alias {ref!r}; define it in an earlier create or perform bind step)."
                )
        allowed_types = RELATION_TARGET_TYPES.get(relation)
        if allowed_types is not None:
            for ref in refs:
                if aliases[ref] != "*" and aliases[ref] not in allowed_types:
                    expected = ", ".join(sorted(allowed_types))
                    raise ValueError(
                        f"Invalid target {ref} ({aliases[ref]}) for "
                        f"{owner}.{relation}. Expected: {expected}."
                    )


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
            if parent_type != "*" and parent_type not in entry["parents"]:
                raise ValueError(
                    f"Invalid alias or parent for {step.name}: {step.parent} ({parent_type}) "
                    f"is not valid for {step.object_type}. Allowed parents: {entry['parents']}."
                )
            _validate_attributes_and_targets(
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
            _validate_attributes_and_targets(
                step.ref, types[ref_type], step.attributes, step.targets, aliases
            )
        else:
            if reason := _command_rejection(step.command):
                raise ValueError(reason)
            entry = cmds[step.command]
            writable = entry["writable"]
            handle_args = set(entry["handle_args"])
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
                _validate_value(step.command, field, writable[field], value, allow_list=True)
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
