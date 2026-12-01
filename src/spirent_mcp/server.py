"""The TestCenter stdio service registered in DeepSeek Harness."""
from __future__ import annotations

import asyncio
import os
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field, StrictBool

from . import native_plan, runs
from .bench_models import RFC2544, RFC2889
from .traffic_models import Protocol, Traffic
from .vendor_runtime import discover_runtime

mcp = FastMCP("stc")
Mode = Literal["offline"]


@mcp.tool()
async def stc_labs(
    check_runtime: Annotated[bool, Field(description="Diagnose local Tcl packages")] = False,
) -> dict[str, Any]:
    """Return lab IDs and ports. Set check_runtime only when diagnosing local startup errors."""
    result = {"labs": runs.labs(), "available_modes": ["offline"]}
    if check_runtime:
        result["runtime"] = await asyncio.to_thread(
            discover_runtime().check, verify_application=False)
        result["runtime"]["registered_revision"] = os.environ.get("STC_SERVICE_REVISION")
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
            "available_modes": ["offline"]}


async def export(method, lab, params, mode):
    data = params.model_dump(mode="json", exclude_none=True)
    return await asyncio.to_thread(runs.run, method, lab, data, mode)


@mcp.tool()
async def stc_rfc2544(lab: str, params: RFC2544, mode: Mode = "offline") -> dict[str, Any]:
    """Export RFC 2544 for lab and port pair (custom stream: L2/VLAN or IPv4 only, no IPv6/L4)."""
    return await export("rfc2544", lab, params, mode)


@mcp.tool()
async def stc_rfc2889(lab: str, params: RFC2889, mode: Mode = "offline") -> dict[str, Any]:
    """Export RFC 2889 for lab, test_type and ports in params. Returns the final offline receipt."""
    return await export("rfc2889", lab, params, mode)


@mcp.tool()
async def stc_traffic(lab: str, params: Traffic, mode: Mode = "offline") -> dict[str, Any]:
    """Export fixed streams for lab; rx_ports lists receivers, omit TX-only ports from expect."""
    return await export("traffic", lab, params, mode)


@mcp.tool()
async def stc_protocol(lab: str, params: Protocol, mode: Mode = "offline") -> dict[str, Any]:
    """lab is a lab ID. params holds the protocol, ports and optional streams. mode is offline."""
    return await export("protocol", lab, params, mode)


@mcp.tool()
def stc_status(run_id: str | None = None) -> dict[str, Any]:
    """Look up an outstanding export by run_id, or omit it to list active exports."""
    return runs.status(run_id)


@mcp.tool()
async def stc_stop(run_id: str) -> dict[str, Any]:
    """run_id identifies the offline export to stop."""
    return await asyncio.to_thread(runs.stop, run_id)


@mcp.tool()
async def stc_panic() -> dict[str, Any]:
    """No parameters. The stop scope is every active export in this service."""
    return await asyncio.to_thread(runs.panic)


class Lookup(native_plan.StrictModel):
    action: Literal["search", "describe"]
    query: str = Field(
        description="Substring for search or exact vendor object/command name for describe",
    )


class Preview(native_plan.StrictModel):
    action: Literal["plan"]
    lab: str
    plan: Annotated[native_plan.Broadcast | native_plan.Objects, Field(discriminator="kind")]


class Confirm(native_plan.StrictModel):
    action: Literal["confirm"]
    plan_id: str = Field(description="ID returned by the plan preview")
    confirmed_by_user: StrictBool = Field(
        description="True only after the user explicitly approves this exact plan_id; "
        "approval does not carry over to revised plans. "
        + native_plan.CONFIRMATION_FAILURE_GUIDANCE,
    )


@mcp.tool()
async def stc_api(
    request: Annotated[Lookup | Preview | Confirm, Field(discriminator="action")],
) -> dict[str, Any]:
    """Query the catalog, preview an offline plan, or confirm the exact user-approved plan ID."""
    if isinstance(request, Lookup):
        return native_plan.lookup(request.query, request.action == "describe")
    if isinstance(request, Preview):
        return native_plan.preview(request.lab, request.plan)
    lab, params = native_plan.claim(request.plan_id, request.confirmed_by_user)
    failure_guidance = (
        f"This plan ID has been consumed. {native_plan.CONFIRMATION_FAILURE_GUIDANCE}"
    )
    try:
        result = await asyncio.to_thread(runs.run, "native", lab, params, "offline")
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
