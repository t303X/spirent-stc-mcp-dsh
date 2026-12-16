"""Offline scalar overrides for three installed TestCenter 5.18 methodologies."""
from __future__ import annotations

import json
import os
from pathlib import Path
from sys import float_info
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .traffic_models import Port

PACKAGES = (Path(os.environ.get("ProgramData", "C:/ProgramData")) / "Spirent"
            / "TestCenter 5.18" / "Methodology" / "Packages")
MethodologyKey = Literal["RTRSCALEBGP", "DHCPRATE", "DHCPSCALE"]
Scalar = int | float | bool | str
_DHCP = ("EnableTraffic", "TrafficDuration", "TrafficLoad", "TrafficLoadUnit",
         "BenchmarkStabilityIteratorStepValue", "EnableDhcpServerEmulation")
FIELDS = {
    "RTRSCALEBGP": (
        "SessionsSearchMode", "MinSessions", "MaxSessions", "BinarySearchStepValue",
        "ExpectedSessionsPerPort", "RoutesSearchMode", "MinRoutes", "MaxRoutes",
        "RoutesBinarySearchStepValue", "ExpectedRoutesPerPort", "WestEnableTraffic",
        "EastEnableTraffic", "RouterUpTimeout", "TrafficDuration", "StabilityTrialCount",
        "WaitAfterRoutesAdvertised", "FailIterationOnDroppedTraffic",
    ),
    "DHCPRATE": (*_DHCP, "DhcpSessionCount", "MinRequestRate", "MaxRequestRate",
                 "ExpectedSessionRate", "ConfiguredBindRateToleranceForResults"),
    "DHCPSCALE": (*_DHCP, "DhcpPortRequestRate", "MinDeviceCount", "MaxDeviceCount",
                  "ExpectedSessionCount"),
}


def metadata(methodology: str) -> dict:
    if methodology not in get_args(MethodologyKey):
        raise ValueError("Unsupported methodology")
    path = PACKAGES / methodology / "meta.json"
    meta = json.loads(path.read_text(encoding="utf-8-sig"))
    if meta.get("methodology_key") != methodology:
        raise ValueError(f"Unexpected methodology key in {path}")
    return meta


def setting_specs(methodology: str) -> dict[str, dict[str, Any]]:
    meta = metadata(methodology)
    props = {s["property"]: s for group in meta["property_groups"]
             for s in group["test_properties"]}
    return {key: props[key] for key in FIELDS[methodology]}


def default_value(spec: dict) -> Scalar:
    value = spec["property_value"]
    convert = {"INTEGER": int, "FLOAT": float, "BOOLEAN": lambda v: v.lower() == "true",
               "ENUM": str}
    return convert[spec["property_value_type"]](value)


def _check_scalar(spec: dict[str, Any], value: Scalar) -> None:
    key, kind = spec["property"], spec["property_value_type"]
    if kind in {"INTEGER", "FLOAT"}:
        types = (int,) if kind == "INTEGER" else (int, float)
        if type(value) not in types:
            raise ValueError(f"{key} requires {kind}")
        if kind == "FLOAT" and abs(value) > float_info.max:
            raise ValueError(f"{key} exceeds the floating-point range")
        if "minimum" in spec and value < float(spec["minimum"]):
            raise ValueError(f"{key} must be at least {spec['minimum']}")
        if "maximum" in spec and value > float(spec["maximum"]):
            raise ValueError(f"{key} must be at most {spec['maximum']}")
    elif kind == "BOOLEAN":
        if not isinstance(value, bool):
            raise ValueError(f"{key} requires a boolean")
    elif kind == "ENUM":
        if value not in spec["acceptable_values"]:
            raise ValueError(f"{key} must be one of {spec['acceptable_values']}")
    else:
        raise ValueError(f"Unsupported type {kind} for {key}")


class MethodologyTest(BaseModel):
    """Use the package defaults for every omitted setting."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    methodology: MethodologyKey
    ports: list[Port] = Field(
        min_length=2, max_length=2,
        description="Ordered west/east for BGP, client/server or traffic host for DHCP.",
    )
    settings: dict[str, Scalar] = Field(
        default_factory=dict,
        description="Exact vendor scalar property names and typed values for this methodology.",
    )

    @model_validator(mode="after")
    def validate_settings(self) -> MethodologyTest:
        if self.ports[0] == self.ports[1]:
            raise ValueError("Methodology requires two distinct ports")
        specs = setting_specs(self.methodology)
        for key, value in self.settings.items():
            if key not in specs:
                raise ValueError(f"Unsupported {self.methodology} setting: {key}")
            _check_scalar(specs[key], value)

        def effective(key: str) -> Scalar:
            return self.settings.get(key, default_value(specs[key]))

        def check_range(axis: str, expected: str, mode: str = "") -> None:
            low, high = int(effective("Min" + axis)), int(effective("Max" + axis))
            if low > high:
                raise ValueError(f"Min{axis} cannot exceed Max{axis}")
            limit = low if mode and effective(mode) == "Fixed Minimum" else high
            if effective(expected) > limit:
                raise ValueError(f"{expected} exceeds the requested {axis} range")

        if self.methodology == "RTRSCALEBGP":
            check_range("Sessions", "ExpectedSessionsPerPort", "SessionsSearchMode")
            check_range("Routes", "ExpectedRoutesPerPort", "RoutesSearchMode")
            if effective("WestEnableTraffic") or effective("EastEnableTraffic"):
                raise ValueError("BGP route scale currently supports control-plane only")
            if effective("FailIterationOnDroppedTraffic"):
                raise ValueError("Loss criteria require traffic")
            steps = ("BinarySearchStepValue", "RoutesBinarySearchStepValue")
            if any(effective(key) < 1 for key in steps):
                raise ValueError("Search steps must be positive")
        else:
            if self.methodology == "DHCPRATE":
                check_range("RequestRate", "ExpectedSessionRate")
                if effective("DhcpSessionCount") < 1:
                    raise ValueError("DhcpSessionCount must be positive")
            else:
                check_range("DeviceCount", "ExpectedSessionCount")
            if effective("BenchmarkStabilityIteratorStepValue") < 1:
                raise ValueError("BenchmarkStabilityIteratorStepValue must be positive")
            if not effective("EnableTraffic") or not effective("EnableDhcpServerEmulation"):
                raise ValueError("DHCP requires IPv4 server emulation and traffic")
            if effective("TrafficDuration") <= 0:
                raise ValueError("DHCP traffic requires a positive observation interval")
            unit, load = effective("TrafficLoadUnit"), effective("TrafficLoad")
            if load <= 0 or unit in {"Percent (%)", "PERCENT_LINE_RATE"} and load > 100:
                raise ValueError(f"Invalid load for {unit}")
        return self

    def effective_settings(self) -> dict[str, Scalar]:
        defaults = {k: default_value(v) for k, v in setting_specs(self.methodology).items()}
        return defaults | self.settings


class MethodologyPlan(MethodologyTest):
    kind: Literal["methodology"]
