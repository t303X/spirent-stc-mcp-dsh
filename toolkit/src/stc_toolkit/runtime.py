"""Shared runtime state and helpers for the stc-toolkit tools."""
from __future__ import annotations

import functools
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from spirent_mcp.config import CONFIG
from spirent_mcp.core.errors import MCPError

from . import gate, lint
from .backend import ApiBackend
from .catalog import CatalogError, load_catalog, load_headers

mcp = FastMCP("stc-toolkit")

LOCK = threading.Lock()
BACKEND: ApiBackend | None = None
CATALOG: Any = None
HEADERS: dict[str, dict] | None = None
WAIT_TIMEOUT_SEC = 30.0


def new_backend() -> ApiBackend:
    """Create a backend; tests monkeypatch this factory."""
    try:
        path = catalog().path
    except CatalogError:
        path = None
    return ApiBackend(CONFIG.tclsh, CONFIG.tcl_lib_dir,
                      catalog_path=path)


def catalog() -> Any:
    """Load the API catalog once per process."""
    global CATALOG
    if CATALOG is None:
        CATALOG = load_catalog()
    return CATALOG


def headers() -> dict[str, dict]:
    """Load the protocol-header catalog once per process (may be empty)."""
    global HEADERS
    if HEADERS is None:
        HEADERS = load_headers()
    return HEADERS


def verified_ops() -> set[str]:
    """Return the capability groups that have real-chassis evidence."""
    if BACKEND is not None:
        return set(BACKEND.verified)
    return gate.load_verified()


def require_backend() -> ApiBackend:
    """Return the connected backend or fail with E_API_NOT_CONNECTED."""
    if BACKEND is None or not BACKEND.connected:
        raise MCPError("E_API_NOT_CONNECTED",
                       "通用 API 层未连接：先调用 stc_api_connect",
                       stage="api", state_changed="no")
    return BACKEND


def guard(fn: Any) -> Any:
    """Convert errors into envelopes instead of leaking tracebacks."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        try:
            return fn(*args, **kwargs)
        except CatalogError as exc:
            return MCPError(exc.code, str(exc), stage="api",
                            state_changed="no").envelope()
        except MCPError as exc:
            return exc.envelope()
        except Exception as exc:  # noqa: BLE001 - tool boundary
            return MCPError("E_INTERNAL", f"{type(exc).__name__}: {exc}",
                            stage="api", state_changed="unknown").envelope()

    return wrapper


_PATH_ATTR_RE = re.compile(r"(?:file|dir|path|directory|filename|filepath)$",
                           re.IGNORECASE)


def check_paths(attrs: dict[str, Any]) -> None:
    """Keep every path-like attribute inside the configured output directory."""
    out_dir = CONFIG.output_dir.resolve()
    for name, value in attrs.items():
        if not _PATH_ATTR_RE.search(name):
            continue
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            if not isinstance(item, str):
                continue
            text = item.strip()
            if not text:
                continue
            if text.startswith(("\\\\", "//")):
                raise MCPError(
                    "E_API_PATH_DENIED",
                    f"属性 {name} 不允许 UNC/网络路径: {text}",
                    stage="api", state_changed="no")
            try:
                resolved = Path(text).resolve()
            except OSError as exc:
                raise MCPError("E_API_PATH_DENIED",
                               f"属性 {name} 的路径无法解析: {text}",
                               stage="api") from exc
            if resolved != out_dir and out_dir not in resolved.parents:
                raise MCPError(
                    "E_API_PATH_DENIED",
                    f"属性 {name} 的路径 {text} 不在输出目录 {out_dir} 下",
                    stage="api", state_changed="no")


def audit(tool: str, payload: dict[str, Any]) -> None:
    """Append a best-effort audit record (never fails the tool call)."""
    try:
        path = CONFIG.output_dir / "api_audit.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"ts": datetime.now(timezone.utc).isoformat(),
                  "tool": tool, "args": payload}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False,
                                    default=str) + "\n")
    except OSError:
        pass


def dry_run(script: str) -> dict:
    """Return a rendered script plus its lint findings, never executing it."""
    return {"ok": True, "dry_run": True, "tcl": script,
            "lint": lint.lint_tcl(script),
            "note": "dry_run 只渲染 Tcl，不执行、不连接机箱"}
