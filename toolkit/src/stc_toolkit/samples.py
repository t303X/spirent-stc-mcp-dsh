"""Offline index of TestCenter's shipped Tcl samples.

The TestCenter installation ships hundreds of real Tcl scripts (``SampleScripts``,
HltAPI sources and samples).  They are the best grounding for "how do I call
this API" questions, so this module builds a compact, searchable index of their
command sequences.  The index is generated locally from the installed product
and cached under ``output/``; no third-party script text is committed.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from spirent_mcp.core.errors import MCPError

SAMPLE_DIRS = ("SampleScripts", "HltAPI/SampleScripts/hltapi", "HltAPI/SourceCode")
CACHE_NAME = "samples_index.json"
_CALL_RE = re.compile(r"\b((?:stc|sth)::[A-Za-z_][A-Za-z0-9_]*)")
_CMD_LINE_RE = re.compile(
    r"^\s*(?:set\s+\w+\s+\[)?\s*stc::"
    r"(create|config|get|delete|perform|subscribe|apply|connect|disconnect|"
    r"release|reserve|sleep|waitUntilComplete)\b")
_HLT_LINE_RE = re.compile(r"(?<![\w:])(?:::)?sth::[A-Za-z_][A-Za-z0-9_]*\b")
_INDEX_VERSION = "0.2.0"
_LICENSE_HINTS = ("copyright", "warrant", "redistribution", "disclaim",
                  "all rights reserved", "permission", "conditions",
                  "confidential", "privileged", "accessing", "agree",
                  "bound by", "terms and", "spirent communications",
                  "affiliates", "subsidiaries", "proprietary", "copied",
                  "distributed", "liability", "damages", "documentation")
_LABEL_RE = re.compile(
    r"^#?\s*(?:Description|Purpose|Title|File Name|Test Case|Summary)"
    r"\s*[:：]\s*(.+)$", re.IGNORECASE)
_PROC_RE = re.compile(r"^\s*proc\s+(?:::)?([A-Za-z_][A-Za-z0-9_:]*)")
_KEYWORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,}")
_METRIC_RE = re.compile(
    r"[A-Za-z]*(?:Latency|Jitter|FrameCount|FrameRate|BitRate|Throughput|"
    r"PktCount|DroppedFrameCount)[A-Za-z]*", re.IGNORECASE)
_MAX_FILE_BYTES = 400_000


def _default_root() -> Path:
    """Directory that contains ``SampleScripts/`` (the TestCenter app dir)."""
    from spirent_mcp.config import CONFIG

    return Path(CONFIG.tcl_lib_dir)


def _purpose(lines: list[str], path: Path) -> str:
    """Prefer labelled description lines; fall back to the file name."""
    labelled: list[str] = []
    for line in lines[:120]:
        match = _LABEL_RE.match(line.strip())
        if match:
            labelled.append(match.group(1).strip())
    if labelled and sum(len(item.split()) for item in labelled) >= 4:
        return f"{path.name}: {' '.join(labelled)}"[:300]
    picked: list[str] = []
    for line in lines[:90]:
        text = line.strip()
        if not text.startswith("#"):
            if picked:
                break
            continue
        body = text.lstrip("#").strip()
        if len(body) < 15:
            continue
        lowered = body.lower()
        if any(hint in lowered for hint in _LICENSE_HINTS):
            continue
        if body.startswith("-") or body.startswith("=") or body[0].islower():
            continue
        picked.append(body)
        if len(picked) == 2:
            break
    if picked:
        return f"{path.name}: {' '.join(picked)}"[:300]
    return f"{path.stem}（TestCenter 自带脚本）"


def _procs(lines: list[str]) -> list[str]:
    """Collect Tcl proc names (HLTAPI sources are libraries of helpers)."""
    found: list[str] = []
    for line in lines:
        match = _PROC_RE.match(line)
        if match and match.group(1) not in found:
            found.append(match.group(1))
            if len(found) == 12:
                break
    return found


def _sequence(lines: list[str]) -> list[str]:
    """Keep the ordered lines that actually call the TestCenter API."""
    seen: list[str] = []
    index = 0
    while index < len(lines) and len(seen) < 60:
        line = lines[index]
        index += 1
        if line.lstrip().startswith("#") or not (
                _CMD_LINE_RE.match(line) or _HLT_LINE_RE.search(line)):
            continue
        parts = [line.strip()]
        while parts[-1].endswith("\\") and index < len(lines):
            parts.append(lines[index].strip())
            index += 1
        text = "\n".join(parts)
        if text not in seen and len(text) <= 6000:
            seen.append(text)
    return seen


def _kind(path: Path, root: Path) -> str:
    rel = str(path.relative_to(root)).replace("\\", "/")
    if rel.startswith("HltAPI/SourceCode"):
        return "hltapi_source"
    if rel.startswith("HltAPI/SampleScripts"):
        return "hltapi_sample"
    return "sample"


def _keywords(lines: list[str]) -> list[str]:
    """Collect CamelCase identifiers (result types, attributes, commands)."""
    counts: dict[str, int] = {}
    for line in lines:
        for word in _KEYWORD_RE.findall(line):
            if not any(char.isupper() for char in word[1:]):
                continue
            if word.lower() in _LICENSE_HINTS:
                continue
            counts[word] = counts.get(word, 0) + 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:40]
    return [word for word, _ in top]


def _metrics(lines: list[str]) -> list[str]:
    """Collect result/metric attribute names (Latency, FrameCount, ...)."""
    found: list[str] = []
    for line in lines:
        for word in _METRIC_RE.findall(line):
            if word not in found:
                found.append(word)
    return found[:15]


class SampleIndex:
    """Compact searchable view of the shipped Tcl samples."""

    def __init__(self, data: dict[str, Any], root: Path,
                 cache_path: Path) -> None:
        self.entries: list[dict[str, Any]] = list(data.get("entries", []))
        self.root = root
        self.cache_path = cache_path

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Rank entries by query tokens in path, purpose, calls and sequence."""
        tokens = [token for token in re.split(r"[\s,;/]+", query.lower()) if token]
        if not tokens:
            return []
        scored: list[tuple[int, dict[str, Any]]] = []
        for entry in self.entries:
            path = entry["path"].lower()
            purpose = entry.get("purpose", "").lower()
            calls = " ".join(call["name"].lower() for call in entry.get("calls", []))
            procs = " ".join(name.lower() for name in entry.get("procs", []))
            keywords = " ".join(word.lower() for word in entry.get("keywords", []))
            metrics = " ".join(word.lower() for word in entry.get("metrics", []))
            seq = " ".join(entry.get("sequence", [])).lower()
            score = 0
            for token in tokens:
                if token in path:
                    score += 4
                if token in purpose:
                    score += 3
                if token in calls:
                    score += 2
                if token in procs:
                    score += 2
                if token in keywords:
                    score += 2
                if token in metrics:
                    score += 3
                if token in seq:
                    score += 1
            if score:
                scored.append((score, entry))
        scored.sort(key=lambda item: (-item[0], item[1]["path"]))
        results = []
        for score, entry in scored[: max(1, min(limit, 20))]:
            item = dict(entry)
            item["score"] = score
            item["sequence"] = entry.get("sequence", [])[:30]
            results.append(item)
        return results


def build_index(root: Path, cache_path: Path) -> SampleIndex:
    """Scan *root* and write the compact index to *cache_path*."""
    entries: list[dict[str, Any]] = []
    for sub in SAMPLE_DIRS:
        base = root / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.tcl")):
            try:
                if path.stat().st_size > _MAX_FILE_BYTES:
                    continue
                lines = path.read_text(encoding="utf-8",
                                       errors="replace").splitlines()
            except OSError:
                continue
            calls: dict[str, int] = {}
            for line in lines:
                for name in _CALL_RE.findall(line):
                    label = name.removeprefix("stc::")
                    calls[label] = calls.get(label, 0) + 1
            procs = _procs(lines)
            if (len(calls) < 2 and len(procs) < 2
                    and not any(name.startswith("sth::") for name in calls)):
                continue
            top_calls = sorted(calls.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
            entries.append({
                "path": str(path.relative_to(root)).replace("\\", "/"),
                "kind": _kind(path, root),
                "purpose": _purpose(lines, path),
                "line_count": len(lines),
                "calls": [{"name": name, "count": count}
                          for name, count in top_calls],
                "procs": procs,
                "keywords": _keywords(lines),
                "metrics": _metrics(lines),
                "sequence": _sequence(lines),
            })
    data = {
        "schema_version": _INDEX_VERSION,
        "source_root": str(root),
        "counts": {"files": len(entries)},
        "entries": entries,
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                          encoding="utf-8")
    return SampleIndex(data, root, cache_path)


def load_index(refresh: bool = False, root: Path | None = None,
               cache_path: Path | None = None) -> SampleIndex:
    """Load the cached index, building it from the installation if needed."""
    from spirent_mcp.config import CONFIG

    root = Path(root) if root is not None else _default_root()
    cache_path = (Path(cache_path) if cache_path is not None
                  else Path(CONFIG.output_dir) / CACHE_NAME)
    if cache_path.is_file() and not refresh:
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if (data.get("schema_version") == _INDEX_VERSION
                    and data.get("source_root") == str(root)):
                return SampleIndex(data, root, cache_path)
        except (OSError, ValueError):
            pass
    if not root.is_dir() or not any((root / sub).is_dir() for sub in SAMPLE_DIRS):
        raise MCPError(
            "E_API_SAMPLES_MISSING",
            f"没有找到 TestCenter 自带 Tcl 样例目录：{root}；"
            "请确认 STC_TCL_LIB_DIR 指向 Spirent TestCenter Application",
            stage="api", state_changed="no")
    return build_index(root, cache_path)
