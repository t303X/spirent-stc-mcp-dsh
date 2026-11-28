"""Single implementation for rendering Python values as safe Tcl literals.

Both the native thin backend and the generic toolkit build Tcl fragments from
validated inputs; keeping the quoting rules here means there is exactly one
place that decides how a user string is escaped.
"""
from __future__ import annotations

from typing import Any


def tcl_quote(text: str) -> str:
    """Quote a string so Tcl performs no substitution inside it."""
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    escaped = (text.replace("\\", "\\\\")
               .replace('"', '\\"')
               .replace("$", "\\$")
               .replace("[", "\\[")
               .replace("]", "\\]"))
    return f'"{escaped}"'


def tcl_value(value: Any) -> str:
    """Render a validated scalar or (possibly nested) list as a safe Tcl literal."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        items = " ".join(tcl_value(item) for item in value)
        return f"[list {items}]" if items else "[list]"
    return tcl_quote(str(value))
