"""stc-toolkit entry point.

The tool modules register themselves on ``runtime.mcp`` at import time; this
module only wires them together so the package stays inside the file budget.
The thin ``spirent-stc`` server remains the fast path for the eight common
operations; this server is the catalog-driven escape hatch.
"""
from __future__ import annotations

import os

from . import samples  # noqa: F401 - re-exported for tests
from .runtime import mcp
from .tools_meta import (  # noqa: F401 - re-exported tool surface
    stc_api_describe,
    stc_api_examples,
    stc_api_help,
    stc_api_lint,
    stc_api_recipe,
    stc_api_search,
)
from .tools_object import (  # noqa: F401 - re-exported tool surface
    stc_api_apply,
    stc_api_config,
    stc_api_connect,
    stc_api_create,
    stc_api_delete,
    stc_api_disconnect,
    stc_api_get,
    stc_api_perform,
    stc_api_results,
    stc_api_subscribe,
)

if os.environ.get("STC_TOOLKIT_INTERNAL") == "1":
    from . import tools_hlt  # noqa: F401 - register internal HLT tools


def main() -> None:
    """Run the stdio MCP server."""
    mcp.run()


if __name__ == "__main__":
    main()
