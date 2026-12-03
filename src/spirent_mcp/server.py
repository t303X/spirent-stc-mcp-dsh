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
from .report_docx import sanitize_docx_filename
from .traffic_models import Protocol, Traffic
from .vendor_runtime import discover_runtime
from .verdict import build_wiring_summary

mcp = FastMCP("stc")
Mode = Literal["offline", "live"]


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
                "Optional chassis IP/hostname to inspect read-only via ChassisConnect "
                "(lists available vs reserved/active ports without reserving any port)."
            ),
        ),
    ] = None,
) -> dict[str, Any]:
    """Return configured labs, modes, and optional read-only inventory for a custom chassis IP."""
    result: dict[str, Any] = {
        "labs": runs.labs(),
        "available_modes": _available_modes(),
        "supports_custom_chassis_in_live": True,
    }
    if check_runtime:
        result["runtime"] = await asyncio.to_thread(
            discover_runtime().check, verify_application=False)
        result["runtime"]["registered_revision"] = os.environ.get("STC_SERVICE_REVISION")
    if chassis is not None:
        result["chassis_inventory"] = await asyncio.to_thread(runs.probe_chassis, chassis)
    return result


@mcp.tool()
async def stc_methods() -> dict[str, Any]:
    """Return the current parameter schemas and supported methods. No parameters."""
    tools = await mcp.list_tools()
    return {"methods": {t.name: t.inputSchema for t in tools if t.name in
                        {"stc_rfc2544", "stc_rfc2889", "stc_traffic", "stc_protocol"}},
            "broadcast": {"functional": "stc_traffic", "rfc2889_rate": "stc_api",
                          "native_object": "Rfc2889BroadcastFrameForwardingConfig",
                          "requires_user_confirmed_plan": True},
            "native_recipes": {
                "broadcast_forwarding": "Rfc2889SetupBroadcastFrameForwardingTest",
                "errored_frames_filtering": "Rfc2889SetupErroredFramesFilteringTest",
                "igmpv2_join_leave": "Rfc3918SetupJoinLeaveLatencyTest",
                "requires_user_confirmed_plan": True,
            },
            "live_requires_confirmed_wiring": True,
            "supports_custom_chassis_in_live": True,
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
    profile, _ = runs.resolve_lab_profile(lab, data["ports"], mode)
    if mode == "live" and not confirmed_by_user:
        wiring = build_wiring_summary(profile, method, data)
        raise ValueError(
            "Live execution requires confirmed_by_user=True after presenting the physical "
            "wiring topology, test parameters, and pass criteria to the user. "
            f"Wiring summary: {json.dumps(wiring, ensure_ascii=False)}"
        )
    if include_charts and save_raw_results:
        return await asyncio.to_thread(runs.run, method, lab, data, mode)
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
    confirmed_by_user: Annotated[
        StrictBool,
        Field(description="Must be true for mode='live' after user confirms wiring and criteria."),
    ] = False,
    include_charts: Annotated[
        StrictBool,
        Field(description="Embed result table & chart PNG in testcase.docx (default true)."),
    ] = True,
    save_raw_results: Annotated[
        StrictBool,
        Field(description="Save raw .db (if any) and results.csv in live runs (default true)."),
    ] = True,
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
    confirmed_by_user: Annotated[
        StrictBool,
        Field(description="Must be true for mode='live' after user confirms wiring and criteria."),
    ] = False,
    include_charts: Annotated[
        StrictBool,
        Field(description="Embed result table & chart PNG in testcase.docx (default true)."),
    ] = True,
    save_raw_results: Annotated[
        StrictBool,
        Field(description="Save raw .db (if any) and results.csv in live runs (default true)."),
    ] = True,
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
    confirmed_by_user: Annotated[
        StrictBool,
        Field(description="Must be true for mode='live' after user confirms wiring and criteria."),
    ] = False,
    include_charts: Annotated[
        StrictBool,
        Field(description="Embed result table & chart PNG in testcase.docx (default true)."),
    ] = True,
    save_raw_results: Annotated[
        StrictBool,
        Field(description="Save results.csv in live runs (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Run or export fixed streams for lab; rx_ports lists receivers, omit TX-only from expect."""
    return await export(
        "traffic", lab, params, mode, confirmed_by_user, include_charts, save_raw_results,
    )


@mcp.tool()
async def stc_protocol(
    lab: str,
    params: Protocol,
    mode: Mode = "offline",
    confirmed_by_user: Annotated[
        StrictBool,
        Field(description="Must be true for mode='live' after user confirms wiring and criteria."),
    ] = False,
    include_charts: Annotated[
        StrictBool,
        Field(description="Embed result table & chart PNG in testcase.docx (default true)."),
    ] = True,
    save_raw_results: Annotated[
        StrictBool,
        Field(description="Save results.csv in live runs (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Run or export single/multi-port BGP, OSPFv2, or DHCPv4 emulation and optional streams."""
    return await export(
        "protocol", lab, params, mode, confirmed_by_user, include_charts, save_raw_results,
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
    include_charts: StrictBool = Field(
        default=True,
        description="Embed result table & chart PNG in testcase.docx (default true).",
    )
    save_raw_results: StrictBool = Field(
        default=True,
        description="Save raw .db (if any) and results.csv in live runs (default true).",
    )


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
    include_charts: StrictBool = Field(
        default=True,
        description="Embed result tables & chart PNGs in exported .docx (default true).",
    )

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
        if request.include_charts:
            return await asyncio.to_thread(
                runs.export_docx_bundle,
                [item.model_dump(exclude_none=True) for item in request.cases],
                request.title,
                request.filename,
            )
        return await asyncio.to_thread(
            runs.export_docx_bundle,
            [item.model_dump(exclude_none=True) for item in request.cases],
            request.title,
            request.filename,
            include_charts=False,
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
        if request.include_charts and request.save_raw_results:
            result = await asyncio.to_thread(runs.run, "native", lab, params, mode)
        else:
            result = await asyncio.to_thread(
                runs.run,
                "native",
                lab,
                params,
                mode,
                include_charts=request.include_charts,
                save_raw_results=request.save_raw_results,
            )
    except Exception as error:
        raise RuntimeError(f"{error}\n{failure_guidance}") from error
    if result["state"] in {"error", "stopped"}:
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
