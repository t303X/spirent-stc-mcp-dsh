"""Parse the offline ``stc::help`` dump into a compact API catalog.

Input is a vendor help dump with one ===== COMMAND or ===== TYPE block per name.
The resulting catalog provides syntax and attributes for stc_api.

Usage::

    python scripts/build_api_catalog.py output/api_catalog_raw.txt \
        capabilities/api_catalog.json
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

BLOCK_RE = re.compile(r"^===== (COMMAND|TYPE) (\S+) =====$")
OBJECT_RE = re.compile(r"^Object:\s*(\S+)")
ATTR_RE = re.compile(r"^\s{1,6}([A-Za-z_][A-Za-z0-9_]*)\s+-\s*(.*)$")
META_RE = re.compile(
    r"^\s{1,8}(Sequenceable|Parents|Children|Relations):\s*(.*)$")
SECTION_RE = re.compile(r"^\s{1,6}(Writable Attributes|Read-Only Attributes):\s*$")
FIELD_RE = re.compile(r"^\s+(Values|Default|Type):\s*(.*)$")
SPACE_META_RE = re.compile(
    r"^\s{4,}(?:Type\s+(?P<type>\S+)(?:\s+Default\s+(?P<default>.*))?"
    r"|Default\s+(?P<only_default>.*)|Category\s+(?P<category>.*))$"
)
INT_LITERAL_RE = re.compile(r"^-?(?:0[xX][0-9a-fA-F]+|\d+)$")
INT_TYPE_NAMES = frozenset({"u8", "u16", "u32", "u64", "s8", "s16", "s32", "s64"})
LOCAL_DEFAULTS = {
    ("CSSynchronizeFiles", "DefaultDownloadDir"),
    ("CSTestSessionConnect", "OwnerId"),
}


def _normalize_attributes(entry: dict) -> None:
    """Omit host-specific defaults and repair docgen enum/bool types."""
    for key, attr in entry["writable"].items():
        # stc::help inserts the collecting Windows user's directory and login.
        if (entry["name"], key) in LOCAL_DEFAULTS:
            attr["default"] = ""
        values = attr.get("values") or []
        if not values:
            continue
        upper = [v.upper() for v in values]
        if upper in (["TRUE", "FALSE"], ["FALSE", "TRUE"]) and attr["type"] in (
            "", *INT_TYPE_NAMES
        ):
            attr["type"] = "bool"
        elif attr["type"] in ("", *INT_TYPE_NAMES) and any(
            not INT_LITERAL_RE.fullmatch(v) for v in values
        ):
            attr["type"] = "enum"


def parse_block(kind: str, name: str, lines: list[str]) -> dict:
    entry = {
        "name": name,
        "kind": "command" if kind == "COMMAND" else "config_type",
        "object": "",
        "description": "",
        "sequenceable": None,
        "parents": [],
        "children": [],
        "relations": [],
        "writable": {},
        "readonly": [],
        "error": "",
    }
    if lines and lines[0].startswith("Could not find class:"):
        entry["error"] = lines[0].strip()
        return entry

    section = ""
    current: dict | None = None
    description: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("Object:"):
            match = OBJECT_RE.match(stripped)
            if match:
                entry["object"] = match.group(1)
            continue
        meta = META_RE.match(line)
        if meta:
            key, value = meta.group(1).lower(), meta.group(2).strip()
            if key == "sequenceable":
                entry["sequenceable"] = value.lower() == "yes"
            elif value and value.lower() != "none":
                entry[key] = [part.strip() for part in value.split(",")
                              if part.strip()]
            continue
        if SECTION_RE.match(line):
            section = SECTION_RE.match(line).group(1)
            current = None
            continue
        if not section:
            description.append(stripped)
            continue
        field = FIELD_RE.match(line)
        if field and current is not None:
            key, value = field.group(1).lower(), field.group(2).strip()
            if key == "values":
                if "," in value:
                    current["values"] = [part.strip() for part in value.split(",")
                                         if part.strip()]
                else:
                    current["values"] = [part for part in value.split() if part]
            elif key == "default":
                current["default"] = value
            else:
                current["type"] = value
            continue
        space_meta = SPACE_META_RE.match(line) if current is not None else None
        if space_meta and current is not None:
            if space_meta.group("type") is not None:
                current["type"] = space_meta.group("type").strip()
                if space_meta.group("default") is not None:
                    current["default"] = space_meta.group("default").strip()
            elif space_meta.group("only_default") is not None:
                current["default"] = space_meta.group("only_default").strip()
            continue
        attr = ATTR_RE.match(line)
        if attr:
            attr_name, text = attr.group(1), attr.group(2).strip()
            current = {"description": text, "type": "", "values": [],
                       "default": ""}
            if section.startswith("Writable"):
                entry["writable"][attr_name] = current
            else:
                current = None
                entry["readonly"].append(attr_name)
            continue
        if current is not None:
            current["description"] = (
                (current["description"] + " " + stripped).strip()
                if current["description"]
                else stripped
            )
    entry["description"] = " ".join(description).strip()
    _normalize_attributes(entry)
    return entry


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    source, target = Path(argv[1]), Path(argv[2])
    commands: list[dict] = []
    config_types: list[dict] = []
    kind = name = ""
    buffer: list[str] = []

    def flush() -> None:
        if not kind:
            return
        entry = parse_block(kind, name, buffer)
        (commands if kind == "COMMAND" else config_types).append(entry)

    for line in source.read_text(encoding="utf-8", errors="replace").splitlines():
        match = BLOCK_RE.match(line)
        if match:
            flush()
            kind, name = match.group(1), match.group(2)
            buffer = []
            continue
        if kind:
            buffer.append(line)
    flush()

    def writable(entry: dict) -> dict:
        """Keep the full attribute semantics, not only type/values."""
        return {
            key: {
                "type": value.get("type", ""),
                "values": value.get("values", []),
                "default": value.get("default", ""),
                "description": value.get("description", ""),
            }
            for key, value in entry["writable"].items()
        }

    compact = {
        "schema_version": "1.1",
        "source": "Spirent TestCenter stc::help (offline)",
        "counts": {"commands": len(commands), "config_types": len(config_types)},
        "commands": [{
            "name": entry["name"],
            "object": entry["object"],
            "description": entry["description"],
            "sequenceable": entry["sequenceable"],
            "writable": writable(entry),
            "readonly": entry["readonly"],
            "error": entry["error"],
        } for entry in commands],
        "config_types": [{
            "name": entry["name"],
            "object": entry["object"],
            "parents": entry["parents"],
            "children": entry["children"],
            "relations": entry["relations"],
            "description": entry["description"],
            "writable": writable(entry),
            "readonly": entry["readonly"],
            "error": entry["error"],
        } for entry in config_types],
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(compact, ensure_ascii=False,
                                 separators=(",", ":")), encoding="utf-8")
    attrs = 0
    described = 0
    defaults = 0
    for entry in commands + config_types:
        attrs += len(entry["writable"])
        for value in entry["writable"].values():
            if value.get("description"):
                described += 1
            if value.get("default"):
                defaults += 1
    print(f"commands={len(commands)} config_types={len(config_types)} writable_attrs={attrs} "
          f"with_description={described} with_default={defaults} bytes={target.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
