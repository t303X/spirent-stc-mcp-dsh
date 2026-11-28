"""Build capabilities/header_catalog.json from an offline ``stc::help`` dump.

Protocol headers (EthernetII, Vlan, IPv4, ...) are not listed by
``stc::help list configTypes``; they only exist at runtime, so they are dumped
separately with ``stc::help <Class>`` and parsed here.  Usage::

    python scripts/build_header_catalog.py [output/headers_raw.txt]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "output" / "headers_raw.txt"
OUT = ROOT / "capabilities" / "header_catalog.json"

BLOCK_RE = re.compile(r"^===== HEADER (\S+) =====$", re.M)
OBJECT_RE = re.compile(r"^Object:\s*(\S+)\s*$", re.M)
PARENTS_RE = re.compile(r"^\s*Parents:\s*(.*)$", re.M)
CHILDREN_RE = re.compile(r"^\s*Children:\s*(.*)$", re.M)
SECTION_RE = re.compile(
    r"^\s*(Writable Attributes|Read-Only Attributes|Attributes):\s*$")
ATTR_RE = re.compile(r"^\s{2}([A-Za-z_][A-Za-z0-9_]*)\s+-\s?(.*)$")
FIELD_RE = re.compile(r"^\s{3,}(Values|Default|Type):\s*(.*)$")


def _split(pattern: re.Pattern[str], body: str) -> list[str]:
    match = pattern.search(body)
    if not match:
        return []
    return [part.strip() for part in match.group(1).split(",") if part.strip()]


def parse_block(name: str, body: str) -> dict | None:
    """Parse one ``stc::help`` block; return None for failed lookups."""
    obj = OBJECT_RE.search(body)
    if not obj:
        return None
    entry: dict = {
        "name": name,
        "object": obj.group(1),
        "parents": _split(PARENTS_RE, body),
        "children": _split(CHILDREN_RE, body),
        "writable": {},
        "readonly": [],
    }
    section: str | None = None
    current: str | None = None
    for line in body.splitlines():
        sec = SECTION_RE.match(line)
        if sec:
            section = sec.group(1)
            current = None
            continue
        if section is None:
            continue
        attr = ATTR_RE.match(line)
        if attr:
            attr_name = attr.group(1)
            if section == "Read-Only Attributes":
                entry["readonly"].append(attr_name)
                current = None
            else:
                current = attr_name
                entry["writable"][attr_name] = {
                    "type": "", "values": [], "default": ""}
            continue
        field = FIELD_RE.match(line)
        if not field or current is None or section == "Read-Only Attributes":
            continue
        key, value = field.group(1), field.group(2).strip()
        spec = entry["writable"][current]
        if key == "Type":
            spec["type"] = value
        elif key == "Default":
            spec["default"] = value
        else:
            items = [item.strip() for item in value.split(",")
                     if item.strip()]
            spec["values"] = items
            # Header help lists enums as "0800 (Internet IP)"; keep the code
            # so validation accepts the bare value too.
            spec["codes"] = [item.split(" ", 1)[0] for item in items
                             if " " in item]
    return entry


def main(argv: list[str]) -> int:
    raw_path = Path(argv[1]) if len(argv) > 1 else RAW
    if not raw_path.is_file():
        print(f"missing raw dump: {raw_path}", file=sys.stderr)
        return 2
    text = raw_path.read_text(encoding="utf-8", errors="replace")
    parts = BLOCK_RE.split(text)
    # split() with a capturing group yields [prefix, name, body, name, body, ...]
    classes: list[dict] = []
    skipped: list[str] = []
    for index in range(1, len(parts), 2):
        name, body = parts[index], parts[index + 1]
        entry = parse_block(name, body)
        if entry is None:
            skipped.append(name)
            continue
        classes.append(entry)
    classes.sort(key=lambda item: item["name"].lower())
    attr_count = sum(len(item["writable"]) for item in classes)
    payload = {
        "schema_version": "1.0",
        "source": "stc::help <Class> offline dump (TestCenter 5.18)",
        "source_file": str(raw_path),
        "counts": {"classes": len(classes), "writable_attrs": attr_count},
        "classes": classes,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    print(f"classes={len(classes)} writable_attrs={attr_count} "
          f"skipped={len(skipped)} -> {OUT}")
    if skipped:
        print("skipped:", ", ".join(skipped))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
