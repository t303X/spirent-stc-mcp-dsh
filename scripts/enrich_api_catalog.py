"""Enrich capabilities/api_catalog.json with numeric bounds and command arg indexes."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

NUMERIC_TYPES = frozenset(
    {"u8", "u16", "u32", "u64", "s8", "s16", "s32", "s64", "double", "float"}
)
FILE_ARG_TYPES = frozenset({"inputFilePath", "outputFilePath"})
POLLUTED_PREFIXES = (
    "Whether this object will be active",
    "A user-defined name for this object.",
)
CONCAT_ATTR_RE = re.compile(r"\s+[A-Z][A-Za-z0-9_]+\s+-\s+")
TYPE_FALLBACK_RE = re.compile(
    r"\bType\s+(handle|inputFilePath|outputFilePath|bool|enum|string|ip|ipv6|mac|"
    r"u8|u16|u32|u64|s8|s16|s32|s64|double|float)\b"
)
INT_LITERAL_RE = re.compile(r"^-?(?:0[xX][0-9a-fA-F]+|\d+)$")
RANGE_RE = re.compile(
    r"Range:\s*(-?(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?))"
    r"\s*-\s*(-?(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?))"
)


def _parse_bound(raw: str) -> int | float:
    if raw.lower().startswith(("0x", "-0x")):
        return int(raw, 16)
    if "." in raw or "e" in raw or "E" in raw:
        return float(raw)
    return int(raw)


def _dump_compact(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _effective_type(attr: dict) -> str:
    kind = attr.get("type", "")
    values = attr.get("values") or []
    if not kind:
        match = TYPE_FALLBACK_RE.search(attr.get("description", ""))
        if match:
            kind = match.group(1)
    if values:
        upper = [v.upper() for v in values]
        if upper in (["TRUE", "FALSE"], ["FALSE", "TRUE"]) and kind in ("", *NUMERIC_TYPES):
            return "bool"
        if kind in ("", *NUMERIC_TYPES) and any(not INT_LITERAL_RE.fullmatch(v) for v in values):
            return "enum"
    return kind


def enrich_catalog(path: Path) -> bool:
    """Verify byte-exact JSON roundtrip, then add min/max, handle_args, and file_args."""
    original = path.read_bytes()
    data = json.loads(original.decode("utf-8"))
    if _dump_compact(data) != original:
        raise RuntimeError(f"JSON roundtrip is not byte-identical for {path}")

    for group in ("commands", "config_types"):
        for entry in data[group]:
            for attr in entry["writable"].values():
                attr.pop("min", None)
                attr.pop("max", None)
                values = attr.get("values") or []
                if len(values) == 1 and " " in values[0]:
                    attr["values"] = [part for part in values[0].split() if part]
                kind = _effective_type(attr)
                if kind and kind != attr.get("type"):
                    attr["type"] = kind
                if kind not in NUMERIC_TYPES:
                    continue
                desc = attr.get("description", "")
                if desc.startswith(POLLUTED_PREFIXES):
                    continue
                primary = CONCAT_ATTR_RE.split(desc, maxsplit=1)[0]
                match = RANGE_RE.search(primary)
                if match:
                    attr["min"] = _parse_bound(match.group(1))
                    attr["max"] = _parse_bound(match.group(2))

    for cmd in data["commands"]:
        writable = cmd["writable"]
        cmd["handle_args"] = sorted(
            name for name, attr in writable.items() if _effective_type(attr) == "handle"
        )
        cmd["file_args"] = sorted(
            name for name, attr in writable.items() if _effective_type(attr) in FILE_ARG_TYPES
        )

    updated = _dump_compact(data)
    if updated == original:
        return False
    path.write_bytes(updated)
    return True


def main(argv: list[str]) -> int:
    default = Path(__file__).resolve().parents[1] / "capabilities" / "api_catalog.json"
    target = Path(argv[1]) if len(argv) > 1 else default
    changed = enrich_catalog(target)
    print(f"{target}: {'enriched' if changed else 'unchanged'} ({target.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
