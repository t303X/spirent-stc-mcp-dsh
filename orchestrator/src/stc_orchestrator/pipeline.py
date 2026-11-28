"""Shared execution pipeline used by the CLI and the chat-native MCP server."""
from __future__ import annotations

from pathlib import Path

from .executor import Executor, RunResult, _error, _now_iso
from .mcp_client import REQUIRED_TOOLS, McpClientError, McpStdioClient
from .planner import TestPlan
from .report import write_report
from .verdict import Verdict, evaluate


async def run_plan(client: McpStdioClient, plan: TestPlan, *,
                   mode: str, margin: float,
                   cancel_event: object = None) -> RunResult:
    """Check the thin tool surface, then execute *plan* over *client*."""
    available = set(await client.list_tools())
    missing = [name for name in REQUIRED_TOOLS if name not in available]
    if missing:
        raise McpClientError(f"MCP server 缺少工具: {', '.join(missing)}")
    executor = Executor(client, mode=mode, drain_margin_sec=margin,
                        cancel_event=cancel_event)
    return await executor.run(plan)


async def run_with_client(client: McpStdioClient, plan: TestPlan, *,
                          mode: str, margin: float,
                          cancel_event: object = None) -> RunResult:
    """Keep startup and teardown failures in the normal report evidence."""
    started_at = _now_iso()
    result: RunResult | None = None
    try:
        async with client:
            result = await run_plan(client, plan, mode=mode, margin=margin,
                                    cancel_event=cancel_event)
    except McpClientError as exc:
        if result is None:
            return RunResult(plan, mode, {}, {}, {}, [], [_error("setup", exc)],
                             started_at, _now_iso())
        result.errors.append(_error("mcp_close", exc))
    return result


def finalize(result: RunResult, out_dir: Path) -> tuple[Verdict, dict[str, Path]]:
    """Derive the verdict and write the report/evidence bundle."""
    verdict = evaluate(result)
    paths = write_report(result, verdict, out_dir)
    return verdict, paths
