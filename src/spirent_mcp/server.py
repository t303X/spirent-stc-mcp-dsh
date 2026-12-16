"""The TestCenter stdio service registered in DeepSeek Harness."""
from __future__ import annotations

import asyncio
import json
import os
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field, StrictBool

from . import native_plan, runs
from .bench_models import RFC2544, RFC2889
from .convergence import ConvergenceTest
from .fib import FibSearch, FibTest
from .http_test import HttpTest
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
from .traffic_models import Protocol, Traffic
from .vendor_runtime import discover_runtime
from .verdict import build_wiring_summary

mcp = FastMCP("stc")
Mode = Literal["offline", "live"]
LiveConfirmation = Annotated[StrictBool, Field(
    description="True for live runs after the user confirms wiring and criteria.",
)]
IncludeCharts = Annotated[StrictBool, Field(description="Embed measured charts in Word reports.")]
SaveRawResults = Annotated[StrictBool, Field(
    description="Save results.csv and any vendor result database for live runs.",
)]


def _available_modes() -> list[str]:
    modes = {profile.get("mode", "offline") for profile in runs.labs().values()}
    ordered = [mode for mode in ("offline", "live") if mode in modes]
    return ordered or ["offline"]


@mcp.tool()
async def stc_labs(
    check_runtime: Annotated[bool, Field(description="Diagnose local Tcl packages")] = False,
    chassis: Annotated[
        str | None,
        Field(
            description=(
                "Configured live lab or its unique chassis address to inspect read-only "
                "(lists available vs reserved/active ports without reserving any port)."
            ),
        ),
    ] = None,
) -> dict[str, Any]:
    """Return configured labs, modes, and optional inventory of authorized live ports."""
    result: dict[str, Any] = {
        "labs": runs.labs(),
        "available_modes": _available_modes(),
        "supports_custom_chassis_in_live": False,
    }
    if check_runtime:
        result["runtime"] = await asyncio.to_thread(
            discover_runtime().check, verify_application=False)
        result["runtime"]["registered_revision"] = os.environ.get("STC_SERVICE_REVISION")
    if chassis is not None:
        result["chassis_inventory"] = await asyncio.to_thread(runs.probe_chassis, chassis)
    return result


def _methodology_index(query: str) -> dict[str, Any]:
    """Read the reviewed inventory without loading vendor code or a TestCenter session."""
    catalog = inventory()
    result = {
        "source": "TestCenter 5.18 Methodology/Packages · 2026-12-16",
        "scope": "清单查询只读。题号仅表示选型关联。仅 offline_plans 中的包可按原生计划离线导出。",
        "total": len(catalog),
    }
    term = query.strip().casefold()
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
            result["settings"] = {
                name: describe_setting(spec) for name, spec in setting_specs(key).items()
            }
            if resource_only(key):
                result["offline_scope"] = (
                    "零测试端口，ports=[]。仅用 1/1 初始化离线会话。"
                    + ("外部指标服务列表为空，保留本地默认端点，未采集数据。"
                       if key == "NFVI_ANALYTICS" else
                       "主机组留空，禁止实例删除，不执行代理部署。实测需要主机和代理。")
                )
    else:
        matches = {
            key: item for key, item in catalog.items()
            if term in {f"#{case}" for case in item.get("cases", [])}
            or any(term in x.casefold() for x in (key, item["title"], item["group"], item["scope"]))
        }
        result["offline_plans"] = [k for k in matches if not exclusion(k)]
    return {**result, "matches": matches}


@mcp.tool()
async def stc_methods(
    methodology: Annotated[str | None, Field(
        max_length=96, description="Read-only 5.18 inventory: *, package key, topic or #NN."
    )] = None,
) -> dict[str, Any]:
    """Return service schemas or query the separate, read-only vendor methodology inventory."""
    if methodology is not None:
        return _methodology_index(methodology)
    tools = await mcp.list_tools()
    return {"methods": {t.name: t.inputSchema for t in tools if t.name in
                        {"stc_rfc2544", "stc_rfc2889", "stc_traffic", "stc_protocol"}},
            "broadcast": {"functional": "stc_traffic", "rfc2889_rate": "stc_api",
                          "native_object": "Rfc2889BroadcastFrameForwardingConfig",
                          "requires_user_confirmed_plan": True},
            "native_recipes": {
                "ospf_fib_search": "OSPFv2 per-prefix binary search (offline)",
                "broadcast_forwarding": "Rfc2889SetupBroadcastFrameForwardingTest",
                "errored_frames_filtering": "Rfc2889SetupErroredFramesFilteringTest",
                "igmpv2_join_leave": "Rfc3918SetupJoinLeaveLatencyTest",
                "requires_user_confirmed_plan": True,
            },
            "live_requires_confirmed_wiring": True,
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
    """Run or export RFC 2544 for lab and port pair (custom stream: L2/VLAN or IPv4 only)."""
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
    """Run or export RFC 2889 for lab, test_type and ports in params."""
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
    """BGP, OSPFv2 or DHCPv4. Offline only: ospf_convergence, ospf_fib and HTTP load profiles."""
    method = {ConvergenceTest: "convergence", FibTest: "fib", HttpTest: "http"}.get(
        type(params), "protocol"
    )
    if method in runs.OFFLINE_PROTOCOLS and mode != "offline":
        raise ValueError(f"{method} supports offline configuration only")
    return await export(
        method, lab, params, mode, confirmed_by_user, include_charts, save_raw_results,
    )


@mcp.tool()
def stc_status(run_id: str | None = None) -> dict[str, Any]:
    """Look up a run by run_id (offline export or live test), or omit it to list active runs."""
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
    """Query catalog, preview/confirm native plans, or export Word .docx case reports."""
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
            receipt["wiring"] = build_wiring_summary(profile, "native", receipt["parameters"])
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
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
