"""Minimal stdio MCP client used by the orchestrator (no dependency on the server)."""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
from collections.abc import Coroutine, Mapping, Sequence
from pathlib import Path
from typing import Any

from anyio import BrokenResourceError, ClosedResourceError, EndOfStream
from mcp.shared.exceptions import McpError

if sys.version_info < (3, 11):
    from exceptiongroup import BaseExceptionGroup

DEFAULT_CALL_TIMEOUT_SEC = 120.0
_TRANSPORT_ERRORS = (OSError, BrokenResourceError, ClosedResourceError, EndOfStream)
_REQUEST_ERRORS = (McpError, BaseExceptionGroup, asyncio.TimeoutError, *_TRANSPORT_ERRORS)
_OWNER_SHUTDOWN_ERRORS = (asyncio.CancelledError, *_REQUEST_ERRORS)

# The thin server's eight tools; every run needs these seven.
REQUIRED_TOOLS = ("stc_env", "stc_discover", "stc_reserve", "stc_apply",
                  "stc_start", "stc_stats", "stc_stop")


class McpClientError(RuntimeError):
    """Raised when the MCP server cannot be reached or returns an error envelope."""

    def __init__(self, message: str, *, tool: str = "", envelope: dict[str, Any] | None = None):
        super().__init__(message)
        self.tool = tool
        self.envelope = envelope or {}

    @property
    def code(self) -> str:
        error = self.envelope.get("error")
        if isinstance(error, dict):
            return str(error.get("code", "E_UNKNOWN"))
        return "E_UNKNOWN"


class McpStdioClient:
    """Call the thin ``spirent-stc`` tools over a stdio MCP session."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        call_timeout_sec: float = DEFAULT_CALL_TIMEOUT_SEC,
    ):
        if not command:
            raise ValueError("command 不能为空")
        self.command = list(command)
        self.env = dict(env) if env is not None else None
        self.cwd = cwd
        self.call_timeout_sec = call_timeout_sec
        self._owner: asyncio.Task[None] | None = None
        self._close: asyncio.Event | None = None
        self._session: Any = None

    async def __aenter__(self) -> McpStdioClient:
        ready = asyncio.get_running_loop().create_future()
        self._close = asyncio.Event()
        self._owner = asyncio.create_task(self._open_session(ready, self._close))
        try:
            self._session = await self._wait_request(ready)
        except _REQUEST_ERRORS as exc:
            error = _request_error("initialize", exc, state_changed="no")
            if error is None:
                raise
            raise error from exc
        finally:
            if self._session is None:
                owner, self._owner = self._owner, None
                if not owner.done():
                    owner.cancel()
                    try:
                        await owner
                    except _OWNER_SHUTDOWN_ERRORS:
                        # Initialization already failed or was cancelled.
                        pass
                self._close = None
        return self

    async def _open_session(self, ready: asyncio.Future[Any], close: asyncio.Event) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=self.command[0],
            args=self.command[1:],
            env=self.env,
            cwd=self.cwd,
        )
        # SDK AnyIO task groups must enter/exit in the same task. Keeping their
        # scope here prevents a broken child pipe from cancelling the executor.
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            if not ready.cancelled():
                ready.set_result(session)
            await close.wait()

    async def _wait_request(self, request: asyncio.Future[Any] | Coroutine) -> Any:
        pending = asyncio.ensure_future(request)
        try:
            wait_for = [pending, self._owner] if self._owner is not None else [pending]
            done, _ = await asyncio.wait(wait_for, timeout=self.call_timeout_sec,
                                         return_when=asyncio.FIRST_COMPLETED)
            if pending in done:
                return pending.result()
            if self._owner in done:
                self._owner.result()
                raise ClosedResourceError
            raise asyncio.TimeoutError
        finally:
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

    async def __aexit__(self, exc_type, exc, tb) -> None:
        owner, self._owner = self._owner, None
        close, self._close = self._close, None
        self._session = None
        if owner is None or close is None:
            return
        close.set()
        try:
            await owner
        except _REQUEST_ERRORS as close:
            error = _request_error("close", close, state_changed="no")
            if error is None:
                raise
            if exc is None:
                raise error from close
            if isinstance(exc, McpClientError):
                exc.envelope["close_error"] = error.envelope

    async def list_tools(self) -> list[str]:
        """Return the tool names advertised by the server."""
        if self._session is None:
            raise McpClientError("MCP 会话尚未建立")
        try:
            listed = await self._wait_request(self._session.list_tools())
        except _REQUEST_ERRORS as exc:
            error = _request_error("tools/list", exc, state_changed="no")
            if error is None:
                raise
            raise error from exc
        return [tool.name for tool in listed.tools]

    async def call(self, tool: str, /, **arguments: Any) -> dict[str, Any]:
        """Call *tool* and return its envelope, raising on ``ok: false``."""
        if self._session is None:
            raise McpClientError("MCP 会话尚未建立", tool=tool)
        try:
            result = await self._wait_request(self._session.call_tool(tool, arguments=arguments))
        except _REQUEST_ERRORS as exc:
            error = _request_error(tool, exc)
            if error is None:
                raise
            raise error from exc
        payload = self._decode(tool, result)
        if payload.get("ok") is False:
            error = payload.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            raise McpClientError(str(message or f"{tool} 返回错误信封"),
                                 tool=tool, envelope=payload)
        if getattr(result, "isError", False):
            raise _client_error(tool, "E_MCP_TOOL", f"{tool} 返回 MCP 工具错误", payload)
        return payload

    @staticmethod
    def _decode(tool: str, result: Any) -> dict[str, Any]:
        structured = getattr(result, "structuredContent", None)
        if isinstance(structured, dict):
            return structured
        texts = [item.text for item in getattr(result, "content", [])
                 if getattr(item, "type", "") == "text"]
        if not texts:
            raise _client_error(tool, "E_MCP_TOOL", f"{tool} 没有返回文本内容")
        text = texts[0]
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise _client_error(tool, "E_MCP_TOOL", f"{tool} 返回的不是 JSON", text) from exc
        if not isinstance(decoded, dict):
            raise _client_error(tool, "E_MCP_TOOL", f"{tool} 返回的 JSON 不是对象", decoded)
        return decoded


def _client_error(tool: str, code: str, message: str, raw: Any = None, *,
                  state_changed: str = "unknown") -> McpClientError:
    return McpClientError(message, tool=tool, envelope={
        "ok": False, "stage": "mcp", "error": {
            "code": code, "message": message, "state_changed": state_changed, "raw": raw,
        },
    })


def _request_error(tool: str, exc: BaseException, *,
                   state_changed: str = "unknown") -> McpClientError | None:
    if isinstance(exc, McpError):
        code, message, raw = "E_MCP_RPC", exc.error.message, exc.error.model_dump(mode="json")
    elif isinstance(exc, asyncio.TimeoutError):
        code, message, raw = "E_MCP_TIMEOUT", "MCP 请求超时", str(exc)
    elif isinstance(exc, _TRANSPORT_ERRORS):
        code, message, raw = "E_MCP_TRANSPORT", str(exc) or type(exc).__name__, repr(exc)
    elif isinstance(exc, BaseExceptionGroup):
        # AnyIO task groups wrap SDK/stdout failures. Preserve unrelated exceptions
        # and cancellation instead of treating application bugs as transport loss.
        nested = [_request_error(tool, item, state_changed=state_changed)
                  for item in exc.exceptions]
        if any(item is None for item in nested):
            return None
        errors = [item.envelope["error"] for item in nested if item is not None]
        if len(errors) == 1:
            return nested[0]
        code, message, raw = "E_MCP_TRANSPORT", str(exc), errors
    else:
        return None
    return _client_error(tool, code, message, raw, state_changed=state_changed)


def default_server_command() -> list[str]:
    """Resolve the MCP server command: ``STC_MCP_SERVER_CMD`` or the module default."""
    configured = os.environ.get("STC_MCP_SERVER_CMD", "").strip()
    if configured:
        return shlex.split(configured)
    return [sys.executable, "-m", "spirent_mcp"]


def fake_server_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for a fake-backend server child process."""
    env = dict(base if base is not None else os.environ)
    env["STC_BACKEND"] = "fake"
    return env


def default_server_env(backend: str) -> dict[str, str]:
    """Explicit child env for the thin server: the SDK scrubs inherited env when env=None."""
    env = dict(os.environ)
    env["STC_BACKEND"] = backend
    env.setdefault("PYTHONUTF8", "1")
    repo_src = Path(__file__).resolve().parents[3] / "src"
    if repo_src.is_dir():
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(repo_src) + (os.pathsep + existing if existing else "")
    return env


def default_toolkit_command() -> list[str]:
    """Resolve the toolkit MCP server: ``STC_TOOLKIT_SERVER_CMD`` or the module default."""
    configured = os.environ.get("STC_TOOLKIT_SERVER_CMD", "").strip()
    if configured:
        return shlex.split(configured)
    return [sys.executable, "-m", "stc_toolkit"]


def default_toolkit_env() -> dict[str, str]:
    """Child env for the toolkit server: thin ``src`` + ``toolkit/src`` on PYTHONPATH."""
    env = default_server_env("native")
    env["STC_TOOLKIT_INTERNAL"] = "1"
    repo = Path(__file__).resolve().parents[3]
    for extra in (repo / "toolkit" / "src",):
        if extra.is_dir():
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = str(extra) + (os.pathsep + existing if existing else "")
    return env
