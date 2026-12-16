"""Read installed TestCenter 5.18 metadata and validate supported offline inputs."""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from sys import float_info
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .traffic_models import Port

PACKAGES = (Path(os.environ.get("ProgramData", "C:/ProgramData")) / "Spirent"
            / "TestCenter 5.18" / "Methodology" / "Packages")
INDEX = Path(__file__).resolve().parents[2] / "capabilities/methodologies.json"
Scalar = int | float | bool | str
Setting = Scalar | list[Scalar] | list[list[Scalar | list[Scalar]]]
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


@lru_cache(maxsize=1)
def inventory() -> dict:
    return json.loads(INDEX.read_text(encoding="utf-8"))


def cloud_package(key: str) -> bool:
    return key.startswith(("CLOUDSTRESS_", "CS_"))


def resource_only(key: str) -> bool:
    return key == "NFVI_ANALYTICS" or cloud_package(key)


def session_ports(params: dict) -> list[str]:
    # HltAPI/SourceCode/Session.tcl rejects empty -port_list even in offline mode.
    # RunMethodologyTest replaces this temporary project with the portless template.
    if params.get("kind") == "methodology" and resource_only(params["methodology"]):
        return ["1/1"]
    return params["ports"]


def exclusion(key: str) -> str | None:
    if key == "DDOS":
        return "专项场景，仅提供目录信息"
    if not (PACKAGES / key / "meta.json").is_file():
        return "本机未安装该方法包"
    return None


def metadata(methodology: str) -> dict:
    if methodology not in inventory():
        raise ValueError("Unsupported methodology")
    path = PACKAGES / methodology / "meta.json"
    meta = json.loads(path.read_text(encoding="utf-8-sig"))
    if meta.get("methodology_key") != methodology:
        raise ValueError(f"Unexpected methodology key in {path}")
    base = meta.get("base_methodology", {}).get("methodology_key")
    if base != inventory()[methodology].get("base"):
        raise ValueError(f"Unexpected parent for {methodology}")
    if base and not (PACKAGES / base / "sequencer.xml").is_file():
        raise ValueError(f"Missing parent sequence: {base}")
    return meta


def _editable(spec: dict) -> bool:
    # Never accept paths, scripts, credentials, remote execution or free-form commands.
    name = spec["property"].lower()
    if any(x in name for x in ("script", "password", "username", "file", "destdir",
                               "methodname", "methodstatic", "remotemachine", "orchestrator",
                               "appliance")):
        return False
    if "column_definitions" in spec:
        return all(_editable(c) for c in spec["column_definitions"])
    kind = spec["property_value_type"]
    if kind == "STRING":
        return name in {"framesizelist", "framesizevaluelist", "trafficframelength",
                        "servicename", "svcname", "connectionname", "eastservicename",
                        "westservicename"}
    return kind in {"INTEGER", "FLOAT", "BOOLEAN", "ENUM", "IPV4", "IPV6", "MAC", "PORT_GROUP"}


def setting_specs(methodology: str) -> dict[str, dict[str, Any]]:
    if methodology not in inventory():
        raise ValueError("Unsupported methodology")
    if reason := exclusion(methodology):
        raise ValueError(reason)
    meta = metadata(methodology)
    props = {s["property"]: s for group in meta["property_groups"]
             for s in group["test_properties"]}
    if methodology in FIELDS:
        return {key: props[key] for key in FIELDS[methodology]}
    if cloud_package(methodology):
        props["EnableEotDeleteInstances"]["property_value"] = "False"
        props["EnableEotDeleteInstances"]["acceptable_values"] = [False]
        # Each bundled load profile has one row. Keep template IDs, filenames
        # and target devices fixed, exposing only its typed load columns.
        for spec in list(props.values()):
            if "table" not in spec:
                continue
            (row,) = spec["table"]
            for col, value in zip(spec["column_definitions"], row, strict=True):
                if not _editable(col):
                    continue
                field = col["property"]
                column = {**col, "property_value": value}
                if col["property_value_type"] in ("INTEGER", "FLOAT"):
                    column.setdefault("minimum", 0)
                    if col.get("units") == "%":
                        column.setdefault("maximum", 100)
                props[field] = column
    labels = [p["tag_name"] for g in meta["port_groups"] for p in g["ports"] if "tag_name" in p]
    for spec in props.values():
        for col in spec.get("column_definitions", []):
            if col["property_value_type"] == "PORT_GROUP":
                col["acceptable_values"] = labels
    return {key: spec for key, spec in props.items() if _editable(spec)}


def _typed(spec: dict, value):
    if isinstance(value, list):
        return [_typed(spec, v) for v in value]
    convert = {"INTEGER": int, "FLOAT": float, "BOOLEAN": lambda v: v.lower() == "true"}
    return convert.get(spec["property_value_type"], str)(value)


def default_value(spec: dict) -> Setting:
    if "column_definitions" in spec:
        cols = spec["column_definitions"]
        return [[_typed(col, cell) for col, cell in zip(cols, row, strict=True)]
                for row in spec["table"]]
    return _typed(spec, spec["property_value"])


def describe_setting(spec: dict, *, column=False) -> dict:
    result = {"type": spec.get("property_value_type", "TABLE")}
    if not column:
        result["default"] = default_value(spec)
    if spec.get("is_collection"):
        result["is_collection"] = True
    if "column_definitions" in spec:
        result["columns"] = [
            {"property": col["property"], **describe_setting(col, column=True)}
            for col in spec["column_definitions"]
        ]
    for key in ("minimum", "maximum", "acceptable_values", "units"):
        if key in spec:
            result[key] = spec[key]
    return result


def describe_ports(key: str) -> list[dict]:
    result = []
    for group in metadata(key)["port_groups"]:
        item = {k: group[k] for k in ("property", "display_name", "min_occurs", "max_occurs")
                if k in group}
        item["default_count"] = len(group["ports"])
        if group.get("enable_unique_tags"):
            item["ordered_tags"] = [p["tag_name"] for p in group["ports"]]
        result.append(item)
    return result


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
    elif kind in {"ENUM", "PORT_GROUP"}:
        if value not in spec["acceptable_values"]:
            raise ValueError(f"{key} must be one of {spec['acceptable_values']}")
    elif kind in {"IPV4", "IPV6"}:
        if not isinstance(value, str) or "%" in value:
            raise ValueError(f"{key} requires a plain {kind} address")
        (IPv4Address if kind == "IPV4" else IPv6Address)(value)
    elif kind == "MAC":
        mac = r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}"
        if not isinstance(value, str) or not re.fullmatch(mac, value):
            raise ValueError(f"{key} requires a MAC address")
    elif kind == "STRING":
        pattern = r"[a-zA-Z0-9 ._-]{1,80}" if key.endswith("Name") else r"[0-9]{1,5}"
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError(f"Invalid string value for {key}")
    else:
        raise ValueError(f"Unsupported type {kind} for {key}")


def vendor_value(spec: dict, value: Setting):
    """Validate the declared shape, then retain the native JSON list/table layout."""
    if "column_definitions" in spec:
        cols = spec["column_definitions"]
        if not isinstance(value, list) or not value:
            raise ValueError(f"{spec['property']} requires a non-empty table")
        result = []
        for row in value:
            if not isinstance(row, list) or len(row) != len(cols):
                raise ValueError(f"{spec['property']} requires {len(cols)} columns")
            result.append([vendor_value(c, v) for c, v in zip(cols, row, strict=True)])
        return result
    if spec.get("is_collection"):
        if not isinstance(value, list) or not value:
            raise ValueError(f"{spec['property']} requires a non-empty list")
        for v in value:
            if isinstance(v, list):
                raise ValueError("Expected scalar list items")
            _check_scalar(spec, v)
        return [str(v) for v in value]
    if isinstance(value, list):
        raise ValueError(f"{spec['property']} must be scalar")
    _check_scalar(spec, value)
    return str(value)


class MethodologyTest(BaseModel):
    """Use the package defaults for every omitted setting."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    methodology: str = Field(description="Exact installed package key from offline_plans")
    ports: list[Port] = Field(
        max_length=8,
        description="Ports in vendor group order. Use [] only for resource-only templates.",
    )
    settings: dict[str, Setting] = Field(
        default_factory=dict,
        description="Overrides by vendor field name, including lists and tables in column order.",
    )

    @model_validator(mode="after")
    def validate_settings(self) -> MethodologyTest:
        if resource_only(self.methodology) != (not self.ports):
            raise ValueError("Only resource-only templates require ports=[]")
        if self.settings.get("EnableEotDeleteInstances", False) is not False:
            raise ValueError("Offline packages cannot enable instance deletion")
        if len(set(self.ports)) != len(self.ports):
            raise ValueError("Duplicate methodology ports")
        if self.methodology in FIELDS and len(self.ports) != 2:
            raise ValueError("Methodology requires two distinct ports")
        specs = setting_specs(self.methodology)
        for key, value in self.settings.items():
            if key not in specs:
                raise ValueError(f"Unsupported {self.methodology} setting: {key}")
            vendor_value(specs[key], value)

        def effective(key: str) -> Scalar:
            return self.settings.get(key, default_value(specs[key]))

        if self.methodology not in FIELDS:
            for name, spec in specs.items():
                upper = "Max" + name[3:]
                if (name.startswith("Min") and upper in specs
                        and spec.get("property_value_type") in ("INTEGER", "FLOAT")
                        and effective(name) > effective(upper)):
                    raise ValueError(f"{name} cannot exceed {upper}")
            return self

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

    def effective_settings(self) -> dict[str, Setting]:
        if cloud_package(self.methodology):
            return {**self.settings, "EnableEotDeleteInstances": False}
        if self.methodology not in FIELDS:
            return self.settings.copy()
        defaults = {k: default_value(v) for k, v in setting_specs(self.methodology).items()}
        return defaults | self.settings


class MethodologyPlan(MethodologyTest):
    kind: Literal["methodology"]
    port_groups: dict[str, list[Port]] | None = None

    @model_validator(mode="after")
    def bind_ports(self) -> MethodologyPlan:
        groups = metadata(self.methodology)["port_groups"]
        if self.methodology in FIELDS:
            if self.port_groups is not None:
                raise ValueError("Use the ordered pair for this methodology")
            return self
        if self.port_groups is None:
            widths = [len(g["ports"]) for g in groups]
            if len(self.ports) == len(groups):
                widths = [1] * len(groups)
            if sum(widths) != len(self.ports):
                raise ValueError("Provide port_groups for this number of ports")
            self.port_groups = {}
            start = 0
            for group, width in zip(groups, widths, strict=True):
                self.port_groups[group["property"]] = self.ports[start:start + width]
                start += width
        if set(self.port_groups) != {g["property"] for g in groups}:
            raise ValueError("port_groups must contain exactly the vendor group names")
        flat = []
        for g in groups:
            names = self.port_groups[g["property"]]
            if g.get("enable_unique_tags") and len(names) != len(g["ports"]):
                raise ValueError("Provide one port per named endpoint")
            maximum = g.get("max_occurs", "unbounded")
            if len(names) < int(g.get("min_occurs", 1)) or (
                maximum != "unbounded" and len(names) > int(maximum)
            ):
                raise ValueError(f"Invalid port count for {g['property']}")
            flat.extend(names)
        if flat != self.ports:
            raise ValueError("ports must equal all grouped ports in metadata order")
        return self
