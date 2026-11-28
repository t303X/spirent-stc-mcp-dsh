"""Internal HLTAPI tools for the ordinary orchestrator."""
from __future__ import annotations

from typing import Any

from spirent_mcp.core.errors import MCPError

from . import runtime
from .hltapi import HltSession, run_hlt_action

_SESSION: HltSession | None = None


@runtime.mcp.tool()
@runtime.guard
def stc_hlt_connect(chassis: str, ports: list[str], recipe: str,
                    recipe_definition: dict[str, Any] | None = None,
                    vendor_params: dict[str, Any] | None = None) -> dict:
    """Connect and reserve the explicit ports using the vendor HLTAPI."""
    global _SESSION
    with runtime.LOCK:
        if _SESSION is not None:
            raise MCPError("E_HLT_BUSY", "此 HLTAPI 进程已有会话", stage="hltapi")
        _SESSION = HltSession()
        return {"ok": True, **_SESSION.connect(chassis, ports, recipe,
                                               recipe_definition=recipe_definition,
                                               vendor_params=vendor_params)}


@runtime.mcp.tool()
@runtime.guard
def stc_hlt_action(action: str, params: dict[str, Any] | None = None) -> dict:
    """Call a supported HLTAPI recipe operation."""
    with runtime.LOCK:
        if _SESSION is None:
            raise MCPError("E_API_NOT_CONNECTED", "HLTAPI 会话未建立", stage="hltapi")
        return {"ok": True, **run_hlt_action(_SESSION, action, params or {})}


@runtime.mcp.tool()
@runtime.guard
def stc_hlt_cleanup() -> dict:
    """Release reserved HLTAPI ports after confirming activity has stopped."""
    global _SESSION
    with runtime.LOCK:
        if _SESSION is None:
            return {"ok": True, "released": False}
        result = _SESSION.close()
        _SESSION = None
        return {"ok": True, **result}

