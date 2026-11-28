"""Shared error construction for vendor HLTAPI operations."""
from __future__ import annotations

from typing import Any

from spirent_mcp.core.errors import MCPError


def _error(code: str, message: str, **kwargs: Any) -> MCPError:
    return MCPError(code, message, stage="hltapi", **kwargs)

