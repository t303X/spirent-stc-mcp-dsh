"""Static lifecycle checks for generated TestCenter Tcl (layer 3).

The checks are deliberately small and explainable: they catch the mistakes an
LLM makes most often when it assembles a TestCenter script from the catalog
(using a handle before creating it, starting traffic before apply, editing
objects after the last apply, forgetting ``-under``).  They are warnings, not
proofs, and they never block execution.
"""
from __future__ import annotations

import re

_CREATE_RE = re.compile(r"^set\s+(\w+)\s+\[stc::create\s+(\S+)(.*)\]$")
_GET_RE = re.compile(r"^set\s+(\w+)\s+\[stc::get\s+(\S+)(.*)\]$")
_CALL_RE = re.compile(r"^stc::(config|get|delete)\s+(\S+)(.*)$")
_APPLY_RE = re.compile(r"^stc::apply\s*$")
_PERFORM_RE = re.compile(r"^stc::perform\s+(\w+)")
_COMMANDS = {"GeneratorStart", "AnalyzerStart", "CaptureStart", "DeviceStart"}
_LOAD_RE = re.compile(r"-Load(?:Unit)?\s")


def _finding(rule: str, severity: str, line: int, message: str) -> dict:
    return {"rule": rule, "severity": severity, "line": line,
            "message": message}


def _handle_name(target: str) -> str | None:
    """Return the variable name for ``$var`` targets; literals are unknown."""
    text = target.strip()
    if text.startswith("$"):
        return text[1:].strip()
    return None


def lint_tcl(tcl: str) -> list[dict]:
    """Return lifecycle warnings for a generated Tcl script."""
    lines = tcl.splitlines()
    findings: list[dict] = []
    created: set[str] = set()
    apply_lines = [index for index, raw in enumerate(lines)
                   if _APPLY_RE.match(raw.strip())]
    mutations: list[tuple[int, int, str]] = []

    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        number = index + 1

        match = _CREATE_RE.match(line)
        if match:
            variable, object_type, rest = match.groups()
            if "-under" not in rest and "project" not in object_type.lower():
                findings.append(_finding(
                    "create-without-parent", "warning", number,
                    f"创建 {object_type} 时没有 -under 父对象，可能挂错层级"))
            created.add(variable)
            mutations.append((index, number, "create"))
            continue

        match = _GET_RE.match(line)
        if match:
            created.add(match.group(1))
            continue

        match = _CALL_RE.match(line)
        if match:
            verb, target = match.group(1), match.group(2)
            variable = _handle_name(target)
            if variable is not None and variable not in created:
                findings.append(_finding(
                    f"{verb}-unknown-handle", "warning", number,
                    f"{verb} 使用了未创建的句柄 {target}"))
            if verb == "config":
                mutations.append((index, number, "config"))
            continue

        match = _PERFORM_RE.match(line)
        if match:
            command = match.group(1)
            if command in _COMMANDS and not any(a < index for a in apply_lines):
                findings.append(_finding(
                    "start-before-apply", "warning", number,
                    f"{command} 之前没有 stc::apply，配置尚未下发"))
            continue

    for index, number, kind in mutations:
        if any(a < index for a in apply_lines) and not any(
                a > index for a in apply_lines):
            findings.append(_finding(
                f"{kind}-after-apply", "warning", number,
                "最后一次 apply 之后又修改/创建了对象，但没有再次 apply"))

    for index, raw in enumerate(lines):
        match = _CREATE_RE.match(raw.strip())
        if match and "streamblock" in match.group(2).lower():
            if not _LOAD_RE.search("\n".join(lines)):
                findings.append(_finding(
                    "streamblock-without-load", "warning", index + 1,
                    "StreamBlock 没有显式 -Load/-LoadUnit，TestCenter 可能使用默认负载"))
            break

    if apply_lines and not mutations:
        findings.append(_finding(
            "apply-without-config", "info", apply_lines[0] + 1,
            "stc::apply 之前没有 create/config，可能没有可下发的内容"))

    findings.sort(key=lambda item: (item["line"], item["rule"]))
    return findings
