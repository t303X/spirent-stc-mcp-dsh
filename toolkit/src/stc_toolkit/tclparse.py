"""Parse TestCenter 5.18 ``stc::perform`` replies.

On 5.18 a command performs synchronously and returns the command object's
attribute list (``-State COMPLETED -Status {...} -ReturnList ...``) instead of
a command handle.  Older replies (a bare handle) are still supported by the
callers, so parsing returns an empty mapping when the text has no ``-Name``
pairs.
"""
from __future__ import annotations

from typing import Any


def split_tcl_list(text: str) -> list[str]:
    """Split a single Tcl list into elements (braces/quotes/backslashes)."""
    tokens: list[str] = []
    index, length = 0, len(text)
    while index < length:
        char = text[index]
        if char in " \t\r\n":
            index += 1
            continue
        parts: list[str] = []
        while index < length and text[index] not in " \t\r\n":
            char = text[index]
            if char == "{":
                depth, start = 1, index + 1
                index += 1
                while index < length and depth:
                    if text[index] == "\\":
                        index += 2
                        continue
                    if text[index] == "{":
                        depth += 1
                    elif text[index] == "}":
                        depth -= 1
                    index += 1
                parts.append(text[start:index - 1])
            elif char == '"':
                index += 1
                while index < length and text[index] != '"':
                    if text[index] == "\\" and index + 1 < length:
                        index += 1
                    parts.append(text[index])
                    index += 1
                index += 1
            elif char == "\\" and index + 1 < length:
                parts.append(text[index + 1])
                index += 2
            else:
                parts.append(char)
                index += 1
        tokens.append("".join(parts))
    return tokens


def parse_command_reply(text: str) -> dict[str, Any]:
    """Return ``{state, status, return_list, attrs}`` for a perform reply.

    ``attrs`` is empty when the reply is not an attribute list (for example a
    bare command handle returned by older packages).
    """
    tokens = split_tcl_list(text or "")
    attrs: dict[str, str] = {}
    position = 0
    while position + 1 < len(tokens):
        key = tokens[position]
        if key.startswith("-") and len(key) > 1 and not tokens[
                position + 1].startswith("-"):
            attrs[key[1:]] = tokens[position + 1]
            position += 2
            continue
        position += 1
    return_list = (attrs.get("ReturnList") or "").split()
    return {
        "state": attrs.get("State", ""),
        "status": attrs.get("Status", ""),
        "return_list": return_list,
        "attrs": attrs,
    }
