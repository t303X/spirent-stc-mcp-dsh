"""Render validated catalog operations into safe Tcl fragments.

Only catalog names and typed attribute values reach these functions; user
strings are always emitted as quoted Tcl literals, so there is no raw-Tcl
injection surface.
"""
from __future__ import annotations

import re
from typing import Any

from spirent_mcp.core.errors import MCPError
from spirent_mcp.core.tcl import tcl_quote, tcl_value

_TYPE_RE = re.compile(r"^[A-Za-z0-9_:.]+$")
_ATTR_RE = re.compile(
    r"^(?:children-|resultchild-)?[A-Za-z_][A-Za-z0-9_]*(?:-targets)?$")


def _check_type(name: str) -> str:
    if not _TYPE_RE.match(name):
        raise MCPError("E_API_BAD_TYPE", f"非法对象类型名: {name!r}", stage="api")
    return name


def _check_attr(name: str) -> str:
    if not _ATTR_RE.match(name):
        raise MCPError("E_API_UNKNOWN_ATTRIBUTE", f"非法属性名: {name!r}",
                       stage="api")
    return name


def attr_clause(attrs: dict[str, Any]) -> str:
    """Render ``-Name value`` pairs, sorted for deterministic output."""
    parts = [f"-{_check_attr(name)} {tcl_value(value)}"
             for name, value in sorted(attrs.items())]
    return " ".join(parts)


def _finish(body: str) -> str:
    return f"{body}\nset __stc_ok \"OK\"\nset __stc_ok\n"


def render_version() -> str:
    """Read the TestCenter package version from the connected system."""
    return "stc::get system1 -version\n"


def render_help(name: str) -> str:
    """Look up one TestCenter class/command help text (works without a chassis)."""
    return f"stc::help {tcl_quote(_check_type(name))}\n"


def render_connect(chassis: str) -> str:
    """Connect the Tcl session to a chassis."""
    return _finish(f"stc::connect {tcl_quote(chassis)}")


def render_disconnect(chassis: str) -> str:
    """Disconnect the Tcl session from a chassis."""
    return _finish(f"stc::disconnect {tcl_quote(chassis)}")


def render_create(object_type: str, parent: str, attrs: dict[str, Any]) -> str:
    """Create an object under *parent* and return its handle."""
    parts = [f"stc::create {_check_type(object_type)}"]
    if parent:
        parts.append(f"-under {tcl_quote(parent)}")
    clause = attr_clause(attrs)
    if clause:
        parts.append(clause)
    return f"set __stc_h [{' '.join(parts)}]\nset __stc_h\n"


def render_config(handle: str, attrs: dict[str, Any]) -> str:
    """Configure an existing object."""
    clause = attr_clause(attrs)
    if not clause:
        raise MCPError("E_API_BAD_ARGS", "attrs 不能为空", stage="api")
    return _finish(f"stc::config {tcl_quote(handle)} {clause}")


def render_get(handle: str, attr: str) -> str:
    """Read one attribute from an object."""
    return f"stc::get {tcl_quote(handle)} -{_check_attr(attr)}\n"


def render_delete(handle: str) -> str:
    """Delete an object."""
    return _finish(f"stc::delete {tcl_quote(handle)}")


def render_apply() -> str:
    """Apply pending configuration to the test equipment."""
    return _finish("stc::apply")


def render_perform(command: str, attrs: dict[str, Any]) -> str:
    """Run a command and return its command handle."""
    parts = [f"stc::perform {_check_type(command)}"]
    clause = attr_clause(attrs)
    if clause:
        parts.append(clause)
    return f"set __stc_cmd [{' '.join(parts)}]\nset __stc_cmd\n"


def render_subscribe(parent: str, config_type: str, result_type: str,
                     attrs: list[str], interval: float) -> str:
    """Subscribe result attributes and return the dataset handle."""
    if not attrs:
        raise MCPError("E_API_BAD_ARGS", "订阅属性列表不能为空", stage="api")
    views = " ".join(tcl_quote(_check_attr(attr)) for attr in attrs)
    # TestCenter's -Interval is an integer number of seconds; sending "1.0"
    # fails live with: Invalid Interval "1.0": should be decimal or 0x...
    if not float(interval).is_integer() or interval < 0:
        raise MCPError(
            "E_API_BAD_VALUE",
            f"订阅间隔必须是整数秒（TestCenter -Interval 只接受整数），收到 {interval!r}",
            stage="api")
    return (
        f"set __stc_ds [stc::subscribe -Parent {tcl_quote(parent)} "
        f"-configType {tcl_quote(_check_type(config_type))} "
        f"-resultType {tcl_quote(_check_type(result_type))} "
        f"-viewAttributeList [list {views}] -Interval {int(interval)}]\n"
        "set __stc_ds\n"
    )


def render_result_handles(dataset: str) -> str:
    """Read the result handle list of a dataset."""
    return f"stc::get {tcl_quote(dataset)} -ResultHandleList\n"
