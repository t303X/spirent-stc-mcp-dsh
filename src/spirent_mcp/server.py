"""The TestCenter stdio service registered in DeepSeek Harness."""
from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import native_plan, runs
from .bench_models import RFC2544, RFC2889
from .traffic_models import Protocol, Traffic
from .vendor_runtime import discover_runtime

mcp = FastMCP("stc")
Mode = Literal["offline", "live"]


@mcp.tool()
async def stc_labs(check_runtime: bool = False) -> dict[str, Any]:
    """List configured labs, logical ports and availability. Optionally load vendor dependencies."""
    result = {"labs": runs.labs(), "available_modes": ["offline"]}
    if check_runtime:
        result["runtime"] = await asyncio.to_thread(
            discover_runtime().check, verify_application=False)
    return result


@mcp.tool()
async def stc_methods() -> dict[str, Any]:
    """Describe supported methods and their input schemas, including the broadcast routing rule."""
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
    """Configure a vendor RFC 2544 benchmark and export its XML."""
    return await export("rfc2544", lab, params, mode)


@mcp.tool()
async def stc_rfc2889(lab: str, params: RFC2889, mode: Mode = "offline") -> dict[str, Any]:
    """Configure a vendor RFC 2889 benchmark. See stc_methods for broadcast forwarding rate."""
    return await export("rfc2889", lab, params, mode)


@mcp.tool()
async def stc_traffic(lab: str, params: Traffic, mode: Mode = "offline") -> dict[str, Any]:
    """Configure fixed-rate streams, including VLAN and broadcast, on the listed ports."""
    return await export("traffic", lab, params, mode)


@mcp.tool()
async def stc_protocol(lab: str, params: Protocol, mode: Mode = "offline") -> dict[str, Any]:
    """Configure BGP, OSPFv2 or DHCPv4 with optional traffic streams in the same project."""
    return await export("protocol", lab, params, mode)


@mcp.tool()
def stc_status(run_id: str | None = None) -> dict[str, Any]:
    """List active exports or retrieve a single run's status, files and vendor error."""
    return runs.status(run_id)


@mcp.tool()
async def stc_stop(run_id: str) -> dict[str, Any]:
    """Cancel one offline export owned by this service and return its observed state."""
    return await asyncio.to_thread(runs.stop, run_id)


@mcp.tool()
async def stc_panic() -> dict[str, Any]:
    """Cancel all active offline exports owned by this service."""
    return await asyncio.to_thread(runs.panic)


class Lookup(native_plan.StrictModel):
    action: Literal["search", "describe"]
    query: str


class Preview(native_plan.StrictModel):
    action: Literal["plan"]
    lab: str
    plan: Annotated[native_plan.Broadcast | native_plan.Objects, Field(discriminator="kind")]


class Confirm(native_plan.StrictModel):
    action: Literal["confirm"]
    plan_id: str
    confirmed_by_user: bool


@mcp.tool()
async def stc_api(
    request: Annotated[Lookup | Preview | Confirm, Field(discriminator="action")],
) -> dict[str, Any]:
    """Search vendor types, preview a native offline plan, or export a user-confirmed plan."""
    if isinstance(request, Lookup):
        return native_plan.lookup(request.query, request.action == "describe")
    if isinstance(request, Preview):
        return native_plan.preview(request.lab, request.plan)
    lab, params = native_plan.claim(request.plan_id, request.confirmed_by_user)
    return await asyncio.to_thread(runs.run, "native", lab, params, "offline")


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
