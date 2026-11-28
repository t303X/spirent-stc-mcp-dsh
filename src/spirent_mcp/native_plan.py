"""Offline native configuration plans with explicit, separate confirmation."""
from __future__ import annotations

import json
from copy import deepcopy
from functools import lru_cache
from ipaddress import IPv4Address
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .runs import ROOT, validate_lab

ObjectType = Literal["EmulatedDevice", "EthIIIf", "Ipv4If", "Ipv6If", "VlanIf", "StreamBlock",
                     "Rfc2889BroadcastFrameForwardingConfig"]
Ref = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")]
Port = Annotated[str, Field(pattern=r"^[0-9]+/[0-9]+$")]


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
def catalog():
    data = json.loads((ROOT / "capabilities/api_catalog.json").read_text(encoding="utf-8"))
    return {row["name"]: row for group in ("commands", "config_types") for row in data[group]}


def lookup(query: str, exact: bool) -> dict:
    if not query.strip():
        raise ValueError("Supply a TestCenter object or command name.")
    if exact:
        return catalog()[query]
    return {"matches": [name for name in catalog() if query.casefold() in name.casefold()][:40]}


_pending: dict[str, tuple[str, dict]] = {}
_lock = Lock()


def preview(lab: str, plan: Objects | Broadcast) -> dict:
    validate_lab(lab, plan.ports)
    parameters = plan.model_dump(mode="json")
    if isinstance(plan, Objects):
        aliases = {"project": "Project", **{f"port{i+1}": "Port" for i in range(len(plan.ports))}}
        for step in plan.steps:
            entry = catalog()[step.object_type]
            if step.name in aliases or aliases.get(step.parent) not in entry["parents"]:
                raise ValueError(f"Invalid alias or parent for {step.name}")
            if set(step.attributes) - set(entry["writable"]):
                raise ValueError(f"Unknown writable attribute for {step.object_type}")
            for relation, refs in step.targets.items():
                if relation not in entry["relations"] or not refs or set(refs) - aliases.keys():
                    raise ValueError(f"Unknown relation or target in {step.name}: {relation}")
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
    with _lock:
        _pending[key] = (lab, deepcopy(parameters))
    return {"state": "awaiting_user_confirmation", "plan_id": key, "lab": lab, "mode": "offline",
            "parameters": parameters, "steps": steps}


def claim(plan_id: str, confirmed_by_user: bool) -> tuple[str, dict]:
    if not confirmed_by_user:
        raise ValueError("Show the plan to the user and obtain explicit confirmation first.")
    with _lock:
        if plan_id not in _pending:
            raise ValueError("Unknown or already used plan ID. Generate a new plan.")
        return _pending.pop(plan_id)
