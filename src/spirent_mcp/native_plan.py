"""Offline native configuration plans with explicit, separate confirmation."""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import IPv4Address
from threading import Lock
from time import monotonic
from typing import Annotated, Literal, get_args
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .runs import ROOT, validate_lab

ObjectType = Literal["EmulatedDevice", "EthIIIf", "Ipv4If", "Ipv6If", "VlanIf", "StreamBlock",
                     "Rfc2889BroadcastFrameForwardingConfig"]
Ref = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")]
Port = Annotated[str, Field(pattern=r"^[0-9]+/[0-9]+$")]
INTERFACE_TYPES = frozenset({"EthIIIf", "Ipv4If", "Ipv6If", "VlanIf"})
RELATION_TARGET_TYPES = {
    "AffiliationPort": frozenset({"Port"}),
    "StackedOnEndpoint": INTERFACE_TYPES,
    "OptionallyStackedOnEndpoint": INTERFACE_TYPES,
    "TopLevelIf": INTERFACE_TYPES,
}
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
    name: Ref
    object_type: ObjectType
    parent: Ref = "project"
    attributes: dict[str, str | int | float | bool] = Field(default_factory=dict)
    targets: dict[str, list[Ref]] = Field(default_factory=dict)


class Objects(StrictModel):
    """Port aliases are port1, port2 etc. Each step can reference earlier aliases."""
    kind: Literal["objects"]
    ports: list[Port] = Field(min_length=1)
    steps: list[Create] = Field(min_length=1, max_length=64)


class Broadcast(StrictModel):
    """Native RFC 2889 broadcast configuration. First port sends, remaining ports receive."""
    kind: Literal["broadcast_forwarding"]
    ports: list[Port] = Field(min_length=3)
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


def lookup(query: str, exact: bool) -> dict:
    if not query.strip():
        raise ValueError("Supply a TestCenter object or command name.")
    creatable_types = list(get_args(ObjectType))
    types = config_types()
    cmds = commands()
    if exact:
        row = types.get(query)
        if row is None:
            row = cmds.get(query)
        if row is None:
            raise ValueError(
                f"Unknown object '{query}'; use action=\"search\" to find vendor object names."
            )
        return {
            **row,
            "creatable_in_plan": query in creatable_types,
            "creatable_types": creatable_types,
        }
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
        "creatable_in_plan": {name: name in creatable_types for name in seen},
        "creatable_types": creatable_types,
    }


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
    parameters = plan.model_dump(mode="json")
    if isinstance(plan, Objects):
        aliases = {"project": "Project", **{f"port{i+1}": "Port" for i in range(len(plan.ports))}}
        for step in plan.steps:
            entry = config_types()[step.object_type]
            if step.name in aliases or aliases.get(step.parent) not in entry["parents"]:
                raise ValueError(f"Invalid alias or parent for {step.name}")
            if set(step.attributes) - set(entry["writable"]):
                raise ValueError(f"Unknown writable attribute for {step.object_type}")
            for relation, refs in step.targets.items():
                if relation not in entry["relations"] or not refs or set(refs) - aliases.keys():
                    raise ValueError(f"Unknown relation or target in {step.name}: {relation}")
                allowed_types = RELATION_TARGET_TYPES.get(relation)
                if allowed_types is not None:
                    for ref in refs:
                        if aliases[ref] not in allowed_types:
                            expected = ", ".join(sorted(allowed_types))
                            raise ValueError(
                                f"Invalid target {ref} ({aliases[ref]}) for "
                                f"{step.name}.{relation}. Expected: {expected}."
                            )
            aliases[step.name] = step.object_type
        steps = [s.model_dump() for s in plan.steps]
    else:
        endpoints = {
            port: {"mac": f"02:{index.to_bytes(5, 'big').hex(':')}",
                   "ipv4": str(IPv4Address("198.18.0.0") + index), "prefix_length": 16}
            for index, port in enumerate(plan.ports, 1)
        }
        parameters["endpoints"] = endpoints
        steps = ["Create one emulated Ethernet device per listed offline port.",
                 "Configure Rfc2889BroadcastFrameForwardingConfig using "
                 "Rfc2889SetupBroadcastFrameForwardingTest (first port TX, remaining ports RX).",
                 "Check the native configuration and sequencer, then export XML."]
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
