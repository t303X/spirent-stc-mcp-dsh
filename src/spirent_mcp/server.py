"""The TestCenter stdio service registered in DeepSeek Harness."""
from __future__ import annotations

import asyncio
import json
import os
from typing import Annotated, Any, Literal, get_args

from pydantic import Field, StrictBool

from . import native_plan, runs
from .bench_models import RFC2544, RFC2889
from .convergence import ConvergenceTest
from .fib import FibSearch, FibTest
from .http_test import HttpTest
from .method_discovery import fixed_settings, key_settings, search_packages
from .methodology_models import (
    FIELDS,
    PACKAGES,
    MethodologyPlan,
    describe_ports,
    describe_setting,
    exclusion,
    inventory,
    metadata,
    resource_only,
    setting_specs,
)
from .report_docx import sanitize_docx_filename
from .tool_schema import TestCenterMCP
from .traffic_models import Port, Protocol, Traffic
from .vendor_runtime import discover_runtime
from .verdict import build_wiring_summary

mcp = TestCenterMCP("stc")
Mode = Literal["offline", "live"]
LiveConfirmation = Annotated[StrictBool, Field(
    description="True for live runs after the user confirms wiring and criteria.",
)]
IncludeCharts = Annotated[StrictBool, Field(description="Embed measured charts in Word reports.")]
SaveRawResults = Annotated[StrictBool, Field(
    description="Save results.csv and any vendor result database for live runs.",
)]


def _available_modes(profiles: dict | None = None) -> list[str]:
    profiles = runs.labs() if profiles is None else profiles
    modes = {profile.get("mode", "offline") for profile in profiles.values()}
    ordered = [mode for mode in ("offline", "live") if mode in modes]
    return ordered or ["offline"]


@mcp.tool()
async def stc_labs(
    check_runtime: Annotated[bool, Field(description="Diagnose local Tcl packages")] = False,
    chassis: Annotated[str | None, Field(
        description="Configured lab or address for inventory. For add use one chassis IPv4."
    )] = None,
    protocol_licenses: Annotated[
        StrictBool, Field(description="Read Access and routing licenses without checkout")
    ] = False,
    action: Literal["list", "add", "bind_peers"] = "list",
    ports: Annotated[list[Port] | None, Field(
        description="Explicit allowed slot/port list for add, e.g. ['2/1', '2/2']."
    )] = None,
    confirmed_by_user: Annotated[StrictBool, Field(
        description="Save confirmed local lab or neighbor changes. False previews only."
    )] = False,
    expected_peers: Annotated[dict[Port, list[str]] | None, Field(
        description="For bind_peers only. Map allowed ports to [peer_chassis, peer_port]."
    )] = None,
) -> dict[str, Any]:
    """List, inspect, add locally without connecting, or verify and bind live peers."""
    result: dict[str, Any] = {}
    if action == "bind_peers":
        if (not chassis or not expected_peers or ports is not None
                or check_runtime or protocol_licenses):
            raise ValueError("Specify the local chassis IPv4 and expected_peers only.")
        result["peer_binding"] = await asyncio.to_thread(
            runs.bind_peers, chassis, expected_peers, confirmed_by_user,
        )
    elif expected_peers is not None:
        raise ValueError("Neighbor changes require action=bind_peers.")
    elif action == "add":
        if not chassis or not ports or check_runtime or protocol_licenses:
            raise ValueError("Specify chassis IPv4 and ports. Run diagnostics separately.")
        result["lab_addition"] = runs.add_lab(chassis, ports, confirmed_by_user)
    elif ports is not None or confirmed_by_user:
        raise ValueError("Adding a local lab requires action=add.")
    profiles = runs.labs()
    result.update({
        "labs": profiles,
        "available_modes": _available_modes(profiles),
        "can_add_local_lab": "STC_LABS_FILE" not in os.environ,
        "supports_custom_chassis_in_live": False,
    })
    if check_runtime:
        result["runtime"] = await asyncio.to_thread(
            discover_runtime().check, verify_application=False)
        result["runtime"]["registered_revision"] = os.environ.get("STC_SERVICE_REVISION")
    if protocol_licenses and chassis is None:
        raise ValueError("protocol_licenses requires a configured live chassis")
    if action == "list" and chassis is not None:
        result["chassis_inventory"] = await asyncio.to_thread(
            runs.probe_chassis, chassis, protocol_licenses=protocol_licenses,
        )
    return result


def _methodology_index(
    query: str, *, detail: bool = False, fields: list[str] | None = None,
) -> dict[str, Any]:
    """Read the reviewed inventory without loading vendor code or a TestCenter session."""
    catalog = inventory()
    result = {
        "source": "TestCenter 5.18 Methodology/Packages · 2026-12-16",
        "scope": "清单查询只读。题号仅表示选型关联。仅 offline_plans 中的包可按原生计划离线导出。",
        "total": len(catalog),
    }
    term = query.strip().casefold()
    if fields is not None and term.upper() not in catalog:
        raise ValueError("fields requires an exact methodology package key")
    if term == "*":
        groups: dict[str, list[str]] = {}
        for key, item in catalog.items():
            groups.setdefault(item["group"], []).append(key)
        return {**result, "groups": groups,
                "offline_plans": [k for k in catalog if not exclusion(k)],
                "catalog_only": {k: reason for k in catalog if (reason := exclusion(k))}}
    if not term:
        raise ValueError("Specify a methodology key, topic, #NN or *")
    if term.upper() in catalog:
        key = term.upper()
        matches = {key: catalog[key]}
        result["routes"] = search_packages(key)["routes"]
        if reason := exclusion(key):
            result["catalog_only"] = {key: reason}
            result["offline_plans"] = []
            if key == "DDOS" and (PACKAGES / key / "meta.json").is_file():
                result["installed_version"] = metadata(key).get("version")
                result["sequence_present"] = (PACKAGES / key / "sequencer.xml").is_file()
        else:
            result["offline_plans"] = [key]
            result["port_groups"] = describe_ports(key)
            result["offline_scope"] = (
                "IPv4 BGP, west and east traffic disabled" if key == "RTRSCALEBGP"
                else "DHCPv4, server emulation and traffic enabled, TrafficDuration > 0"
                if key in FIELDS else "Offline vendor defaults with typed overrides"
            )
            specs = setting_specs(key)
            if fields is not None:
                unknown = set(fields) - specs.keys()
                if unknown:
                    raise ValueError(f"Unknown {key} settings: {', '.join(sorted(unknown))}")
                selected = fields
            elif detail:
                selected = list(specs)
            else:
                selected = list(key_settings(key))
            settings = {name: describe_setting(specs[name]) for name in selected}
            if not detail and fields is None:
                # Large service tables need their column order, not every column's enum.
                for item in settings.values():
                    if len(item.get("columns", [])) > 10:
                        item["column_names"] = [col["property"] for col in item.pop("columns")]
            result["settings"] = settings
            result["setting_count"] = len(specs)
            if fixed := fixed_settings(key):
                result["fixed_settings"] = fixed
            if len(settings) < len(specs) or any("column_names" in v for v in settings.values()):
                result["more"] = "传 fields 查指定字段，或 detail=true 查完整参数表。"
            if resource_only(key):
                result["offline_controls"] = {
                    "EnableResourceCheck": False, "EnableSequencerStart": False,
                    "machine_bindings": [], "resource_bindings": [],
                }
                result["offline_scope"] = (
                    "零测试端口，ports=[]。仅用 1/1 初始化离线会话。"
                    + ("无可调字段，settings={}。指标服务列表为空，保留本地默认端点，未采集数据。"
                       if key == "NFVI_ANALYTICS" else
                       "主机组留空，禁止实例删除，不执行代理部署。实测需要主机和代理。")
                )
    else:
        found = search_packages(term)
        matches = found["matches"]
        result["routes"] = found["routes"]
        result["offline_plans"] = [k for k in matches if not exclusion(k)]
    return {**result, "matches": matches}


@mcp.tool()
async def stc_methods(
    methodology: Annotated[str | None, Field(
        max_length=96, description="Read-only 5.18 inventory: *, package key, topic or #NN."
    )] = None,
    detail: Annotated[bool, Field(
        description="All settings for an exact package, or full service schemas without a query.",
    )] = False,
    fields: Annotated[list[str] | None, Field(
        min_length=1, description="Specific setting names for an exact package.",
    )] = None,
) -> dict[str, Any]:
    """List capabilities, search by topic, or read key defaults and port roles for a package."""
    if methodology is not None:
        return _methodology_index(methodology, detail=detail, fields=fields)
    if fields is not None:
        raise ValueError("fields requires an exact methodology package key")
    methods = {
        "stc_rfc2544": list(get_args(RFC2544.model_fields["test_type"].annotation)),
        "stc_rfc2889": list(get_args(RFC2889.model_fields["test_type"].annotation)),
        "stc_traffic": "Fixed streams, L2/VLAN/IP, QoS, reception and isolation",
        "stc_protocol": ["bgp", "ospf", "dhcp", "ospf_convergence", "ospf_fib", "http"],
    }
    if detail:
        methods = {t.name: t.inputSchema for t in await mcp.list_tools() if t.name in methods}
    return {"methods": methods,
            "methodology": "stc_methods(methodology=topic or package key), stc_api plan offline",
            "broadcast": {"functional": "stc_traffic", "rfc2889_rate": "stc_api",
                          "native_object": "Rfc2889BroadcastFrameForwardingConfig",
                          "requires_user_confirmed_plan": True},
            "native_recipes": {
                "ospf_fib_search": "OSPFv2 per-prefix binary search",
                "broadcast_forwarding": "Rfc2889SetupBroadcastFrameForwardingTest",
                "errored_frames_filtering": "Rfc2889SetupErroredFramesFilteringTest",
                "igmpv2_join_leave": "Rfc3918SetupJoinLeaveLatencyTest",
                "requires_user_confirmed_plan": True,
            },
            "live_requires_confirmed_wiring": True,
            "live_rfc": {
                "submit": "stc_rfc2544 and stc_rfc2889 return run_id. Poll stc_status(run_id).",
                "progress": "progress.last_load is the last committed load. partial is diagnostic.",
                "rates": "Compare aggregate tx_pps with throughput_fps. See rate_analysis.",
            },
            "supports_custom_chassis_in_live": False,
            "docx_report": {
                "per_run_field": "docx",
                "multi_case_tool": "stc_api(request={'action': 'export_docx', ...})",
                "include_charts_default": True,
                "save_raw_results_default": True,
            },
            "available_modes": _available_modes()}


async def export(
    method,
    lab,
    params,
    mode,
    confirmed_by_user: bool = False,
    include_charts: bool = True,
    save_raw_results: bool = True,
):
    data = params.model_dump(mode="json", exclude_none=True)
    if mode == "live" and not confirmed_by_user:
        profile, _ = runs.resolve_lab_profile(lab, data["ports"], mode)
        wiring = build_wiring_summary(profile, method, data)
        raise ValueError(
            "Live execution requires confirmed_by_user=True after presenting the physical "
            "wiring topology, test parameters, and pass criteria to the user. "
            f"Wiring summary: {json.dumps(wiring, ensure_ascii=False)}"
        )
    return await asyncio.to_thread(
        runs.run,
        method,
        lab,
        data,
        mode,
        include_charts=include_charts,
        save_raw_results=save_raw_results,
        background=mode == "live" and method in {"rfc2544", "rfc2889"},
    )


@mcp.tool()
async def stc_rfc2544(
    lab: str,
    params: RFC2544,
    mode: Mode = "offline",
    confirmed_by_user: LiveConfirmation = False,
    include_charts: IncludeCharts = True,
    save_raw_results: SaveRawResults = True,
) -> dict[str, Any]:
    """Export RFC 2544 or submit live and poll stc_status(run_id). Custom L2/VLAN or IPv4."""
    return await export(
        "rfc2544", lab, params, mode, confirmed_by_user, include_charts, save_raw_results,
    )


@mcp.tool()
async def stc_rfc2889(
    lab: str,
    params: RFC2889,
    mode: Mode = "offline",
    confirmed_by_user: LiveConfirmation = False,
    include_charts: IncludeCharts = True,
    save_raw_results: SaveRawResults = True,
) -> dict[str, Any]:
    """Export RFC 2889 or submit live and poll stc_status(run_id) for final results."""
    return await export(
        "rfc2889", lab, params, mode, confirmed_by_user, include_charts, save_raw_results,
    )


@mcp.tool()
async def stc_traffic(
    lab: str,
    params: Traffic,
    mode: Mode = "offline",
    confirmed_by_user: LiveConfirmation = False,
    include_charts: IncludeCharts = True,
    save_raw_results: SaveRawResults = True,
) -> dict[str, Any]:
    """Run or export fixed streams for lab; rx_ports lists receivers, omit TX-only from expect."""
    return await export(
        "traffic", lab, params, mode, confirmed_by_user, include_charts, save_raw_results,
    )


@mcp.tool()
async def stc_protocol(
    lab: str,
    params: Protocol | ConvergenceTest | FibTest | HttpTest,
    mode: Mode = "offline",
    confirmed_by_user: LiveConfirmation = False,
    include_charts: IncludeCharts = True,
    save_raw_results: SaveRawResults = True,
) -> dict[str, Any]:
    """Run or export BGP, OSPFv2, OSPF withdrawal, fixed FIB or DHCPv4. HTTP is offline only."""
    method = {ConvergenceTest: "convergence", FibTest: "fib", HttpTest: "http"}.get(
        type(params), "protocol"
    )
    if method in runs.OFFLINE_ONLY and mode != "offline":
        raise ValueError(f"{method} supports offline configuration only")
    return await export(
        method, lab, params, mode, confirmed_by_user, include_charts, save_raw_results,
    )


@mcp.tool()
def stc_status(run_id: str | None = None) -> dict[str, Any]:
    """Read progress or a final receipt by run_id, or list active and recent runs."""
    return runs.status(run_id)


@mcp.tool()
async def stc_stop(run_id: str) -> dict[str, Any]:
    """run_id identifies the active offline export or live run to stop."""
    return await asyncio.to_thread(runs.stop, run_id)


@mcp.tool()
async def stc_panic() -> dict[str, Any]:
    """No parameters. The stop scope is every active offline export or live run in this service."""
    return await asyncio.to_thread(runs.panic)


class Lookup(native_plan.StrictModel):
    action: Literal["search", "describe"]
    query: str = Field(
        description="Substring for search or exact vendor object/command name for describe",
    )


class Preview(native_plan.StrictModel):
    action: Literal["plan"]
    lab: str
    mode: Mode = "offline"
    plan: Annotated[
        native_plan.Broadcast
        | native_plan.ErroredFramesFiltering
        | native_plan.Igmpv2JoinLeave
        | MethodologyPlan
        | FibSearch
        | native_plan.Objects,
        Field(discriminator="kind"),
    ]


class Confirm(native_plan.StrictModel):
    action: Literal["confirm"]
    plan_id: str = Field(description="ID returned by the plan preview")
    confirmed_by_user: StrictBool = Field(
        description="True only after the user explicitly approves this exact plan_id; "
        "approval does not carry over to revised plans.",
    )
    include_charts: IncludeCharts = True
    save_raw_results: SaveRawResults = True


class DocxCaseItem(native_plan.StrictModel):
    run_id: Annotated[str, Field(pattern=r"^[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}$")]
    case_id: str | None = Field(default=None, max_length=64)
    case_name: str | None = Field(default=None, max_length=120)
    objective: str | None = Field(default=None, max_length=400)
    complexity: Literal["低", "中", "高"] | None = None


class ExportDocx(native_plan.StrictModel):
    action: Literal["export_docx"]
    cases: list[DocxCaseItem] = Field(min_length=1, max_length=20)
    title: str | None = Field(default=None, max_length=120)
    filename: Annotated[
        str | None,
        Field(
            default=None,
            max_length=120,
            description="Single output filename ending in .docx (saved under output/reports/).",
        ),
    ] = None
    include_charts: IncludeCharts = True

    @native_plan.field_validator("filename")
    @classmethod
    def check_filename(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return sanitize_docx_filename(value)


@mcp.tool()
async def stc_api(
    request: Annotated[Lookup | Preview | Confirm | ExportDocx, Field(discriminator="action")],
) -> dict[str, Any]:
    """Search native objects, plan/confirm recipes or Methodology, or export Word reports."""
    if isinstance(request, Lookup):
        return native_plan.lookup(request.query, request.action == "describe")
    if isinstance(request, ExportDocx):
        return await asyncio.to_thread(
            runs.export_docx_bundle,
            [item.model_dump(exclude_none=True) for item in request.cases],
            request.title,
            request.filename,
            include_charts=request.include_charts,
        )
    if isinstance(request, Preview):
        receipt = native_plan.preview(request.lab, request.plan, mode=request.mode)
        if request.mode == "live":
            profile, _ = runs.resolve_lab_profile(
                request.lab, receipt["parameters"]["ports"], request.mode,
            )
            kind = "fib" if isinstance(request.plan, FibSearch) else "native"
            receipt["wiring"] = build_wiring_summary(profile, kind, receipt["parameters"])
        return receipt
    lab, params, mode = native_plan.claim_entry(request.plan_id, request.confirmed_by_user)
    failure_guidance = (
        f"This plan ID has been consumed. {native_plan.CONFIRMATION_FAILURE_GUIDANCE}"
    )
    try:
        result = await asyncio.to_thread(
            runs.run, {"methodology": "methodology", "ospf_fib_search": "fib"}.get(
                params["kind"], "native"
            ),
            lab, params, mode,
            include_charts=request.include_charts,
            save_raw_results=request.save_raw_results,
        )
    except Exception as error:
        raise RuntimeError(f"{error}\n{failure_guidance}") from error
    if result["state"] in {"error", "stopped", "cancelled"}:
        return {
            **result,
            "plan_id": request.plan_id,
            "confirmation_guidance": failure_guidance,
        }
    if result.get("state") == "running":
        return {
            **result,
            "plan_id": request.plan_id,
            "confirmation_guidance": (
                "An identical run is still in progress; this is not a final receipt. "
                f"Poll stc_status(run_id={result['run_id']}) before reporting the result."
            ),
        }
    return result


def main():
    try:
        mcp.run(transport="stdio")
    finally:
        # On a clean stdio disconnect there is no client left to stop a live worker.
        runs.panic()


if __name__ == "__main__":
    main()
