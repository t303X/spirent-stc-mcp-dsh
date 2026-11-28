"""Offline TestCenter API catalog: lookup, search and attribute validation.

The catalog is generated from ``stc::help`` (see ``capabilities/README.md``) and
is the dictionary that lets AI drive any TestCenter object/command without a
fixed high-level tool for each one.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CATALOG = REPO_ROOT / "capabilities" / "api_catalog.json"
DEFAULT_HEADER_CATALOG = REPO_ROOT / "capabilities" / "header_catalog.json"
HEADER_ENV = "STC_HEADER_CATALOG"
# Attribute-type checks for the header catalog; other types are passed through.
_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
_MAC_DOT_RE = re.compile(
    r"^(?:[0-9A-Fa-f]{2}(?:\.[0-9A-Fa-f]{2}){5}|[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2})$")
_IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_INT_RE = re.compile(r"^-?\d+$")
_INT_TYPES = {"INTEGER", "U8", "U16", "U32", "U64", "S8", "S16", "S32", "S64"}
_MAC_TYPES = {"MACADDR", "MAC"}
_IP_TYPES = {"IPV4ADDR", "IP"}
_RANGE_RE = re.compile(r"Range:\s*(-?\d+)\s*(?:-|–|to)\s*(-?\d+)",
                       re.IGNORECASE)
_DOUBLE_RE = re.compile(r"^-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$")
# Vendor 5.18 help lists cSrcMac/cDstMac, while live EthernetII accepts srcMac/dstMac.
_ETHERNET_MAC_NAMES = {
    "csrcmac": "srcMac", "srcmac": "srcMac", "cdstmac": "dstMac", "dstmac": "dstMac",
}
_ETHERNET_II_HANDLE = re.compile(r"ethernet:ethernetii[0-9]+", re.IGNORECASE)
HEADER_ALIASES = {"srcmac": "cSrcMac", "dstmac": "cDstMac"}


class CatalogError(ValueError):
    """A lookup or validation failed against the offline API catalog."""

    def __init__(self, message: str, code: str = "E_API_UNKNOWN") -> None:
        super().__init__(message)
        self.code = code


def load_catalog(path: str | Path | None = None) -> ApiCatalog:
    """Load the API catalog from *path*, the env var, or the repo default."""
    candidates: list[Path] = []
    if path:
        candidates.append(Path(path))
    env = os.environ.get("STC_API_CATALOG")
    if env:
        candidates.append(Path(env))
    candidates.append(DEFAULT_CATALOG)
    candidates.append(Path.cwd() / "capabilities" / "api_catalog.json")
    for candidate in candidates:
        if candidate.is_file():
            data = json.loads(candidate.read_text(encoding="utf-8"))
            return ApiCatalog(data, candidate)
    raise CatalogError(
        "API catalog not found; run scripts/build_api_catalog.py or set "
        "STC_API_CATALOG", code="E_API_CATALOG_MISSING")


def load_headers(path: str | Path | None = None) -> dict[str, dict]:
    """Load the protocol-header catalog; empty dict when it was never built."""
    candidates: list[Path] = []
    if path:
        candidates.append(Path(path))
    env = os.environ.get(HEADER_ENV)
    if env:
        candidates.append(Path(env))
    candidates.append(DEFAULT_HEADER_CATALOG)
    candidates.append(Path.cwd() / "capabilities" / "header_catalog.json")
    for candidate in candidates:
        if candidate.is_file():
            data = json.loads(candidate.read_text(encoding="utf-8"))
            return {entry["name"]: entry for entry in data.get("classes", [])}
    if path:
        raise CatalogError(f"协议头目录不存在: {path}",
                           code="E_API_CATALOG_MISSING")
    return {}


def is_ethernet_ii_type(name: str) -> bool:
    return name.lower() in {"ethernetii", "ethernet:ethernetii"}


def is_ethernet_ii_handle(handle: str) -> bool:
    return _ETHERNET_II_HANDLE.fullmatch(handle) is not None


def ethernet_mac_name(name: str) -> str:
    return _ETHERNET_MAC_NAMES.get(name.lower(), name)


def ethernet_mac_attrs(attrs: dict[str, Any]) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    for name, value in attrs.items():
        canonical = ethernet_mac_name(name)
        if canonical in mapped and mapped[canonical] != value:
            raise CatalogError(f"EthernetII.{canonical} 收到互相冲突的属性值",
                               code="E_API_BAD_VALUE")
        mapped[canonical] = value
    return mapped


def resolve_header_attrs(entry: dict, attrs: dict[str, Any]) -> dict[str, Any]:
    """Validate attrs for a protocol header, honouring legacy aliases."""
    writable = entry.get("writable", {})
    if is_ethernet_ii_type(entry["name"]):
        # Accept catalogs generated from either the raw help or the runtime names.
        return resolve_writable_attrs(
            entry["name"], {ethernet_mac_name(name): spec for name, spec in writable.items()},
            entry.get("readonly", []), ethernet_mac_attrs(attrs),
            relations=entry.get("relations", []))
    lowered = {name.lower(): name for name in writable}
    mapped: dict[str, Any] = {}
    for raw_name, value in attrs.items():
        canonical = raw_name if raw_name in writable else lowered.get(
            raw_name.lower())
        if canonical is None:
            alias = HEADER_ALIASES.get(raw_name.lower())
            canonical = alias if alias in writable else None
        mapped[canonical or raw_name] = value
    return resolve_writable_attrs(entry["name"], writable,
                                  entry.get("readonly", []), mapped,
                                  relations=entry.get("relations", []))


def resolve_writable_attrs(entry_name: str, writable: dict[str, dict],
                           readonly: list[str],
                           attrs: dict[str, Any],
                           relations: list[str] | None = None) -> dict[str, Any]:
    """Validate *attrs* against a writable attribute table.

    Returns canonical attribute names mapped to normalized values.  Raises
    :class:`CatalogError` with a stable code on unknown/read-only/bad-value.
    """
    readonly_set = set(readonly)
    lowered = {name.lower(): name for name in writable}
    lowered_relations = {name.lower(): name for name in (relations or [])}
    resolved: dict[str, Any] = {}
    for raw_name, value in attrs.items():
        if raw_name.endswith("-targets"):
            base = raw_name[:-len("-targets")]
            relation = lowered_relations.get(base.lower())
            if relation is None:
                raise CatalogError(
                    f"{entry_name} 没有关系 {base}（可用关系见 stc_api_describe）",
                    code="E_API_UNKNOWN_ATTRIBUTE")
            if not isinstance(value, (str, list, tuple)):
                raise CatalogError(
                    f"{entry_name}.{raw_name} 必须是 handle 或 handle 列表",
                    code="E_API_BAD_VALUE")
            resolved[f"{relation}-targets"] = (list(value)
                                               if isinstance(value, (list, tuple))
                                               else value)
            continue
        name = raw_name if raw_name in writable else lowered.get(
            raw_name.lower())
        if name is None:
            if raw_name in readonly_set:
                raise CatalogError(
                    f"{entry_name}.{raw_name} 是只读属性",
                    code="E_API_READONLY_ATTRIBUTE")
            raise CatalogError(
                f"{entry_name} 没有可写属性 {raw_name}",
                code="E_API_UNKNOWN_ATTRIBUTE")
        spec = writable[name]
        resolved[name] = _normalize(entry_name, name, spec, value)
    return resolved


def _normalize(entry_name: str, attr: str, spec: dict, value: Any) -> Any:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    values = spec.get("values") or []
    allowed = set(values) | set(spec.get("codes") or [])
    if isinstance(value, (list, tuple)):
        items = list(value)
        if len(items) > 256:
            raise CatalogError(f"{entry_name}.{attr} 列表过长",
                               code="E_API_BAD_VALUE")
        if allowed:
            for item in items:
                if str(item) not in allowed:
                    raise CatalogError(
                        f"{entry_name}.{attr} 取值 {item!r} 不在 "
                        f"{values[:8]} 中", code="E_API_BAD_VALUE")
        return items
    if allowed and str(value) not in allowed:
        raise CatalogError(
            f"{entry_name}.{attr} 取值 {value!r} 不在 {values[:8]} 中",
            code="E_API_BAD_VALUE")
    if isinstance(value, str) and len(value) > 4096:
        raise CatalogError(f"{entry_name}.{attr} 字符串过长",
                           code="E_API_BAD_VALUE")
    _check_type(entry_name, attr, spec, value)
    return value


def _check_type(entry_name: str, attr: str, spec: dict, value: Any) -> None:
    """Type/range checks for the types the dumped catalog actually uses."""
    attr_type = str(spec.get("type") or "").upper()
    if not isinstance(value, str):
        if attr_type in _INT_TYPES:
            if isinstance(value, float) and not value.is_integer():
                raise CatalogError(f"{entry_name}.{attr} 必须是整数: {value!r}",
                                   code="E_API_BAD_VALUE")
            if isinstance(value, int):
                _check_range(entry_name, attr, spec, value)
        return
    text = value.strip()
    if attr_type in _MAC_TYPES and not (
            _MAC_RE.match(text) or _MAC_DOT_RE.match(text)):
        raise CatalogError(f"{entry_name}.{attr} 不是合法 MAC 地址: {value!r}",
                           code="E_API_BAD_VALUE")
    if attr_type in _IP_TYPES:
        parts = text.split(".")
        valid = bool(_IPV4_RE.match(text)) and all(
            part.isdigit() and int(part) <= 255 for part in parts)
        if not valid:
            raise CatalogError(f"{entry_name}.{attr} 不是合法 IPv4 地址: {value!r}",
                               code="E_API_BAD_VALUE")
    if attr_type in _INT_TYPES:
        if not _INT_RE.match(text):
            raise CatalogError(f"{entry_name}.{attr} 必须是整数: {value!r}",
                               code="E_API_BAD_VALUE")
        _check_range(entry_name, attr, spec, int(text))
    if attr_type == "DOUBLE" and not _DOUBLE_RE.match(text):
        raise CatalogError(f"{entry_name}.{attr} 必须是数字: {value!r}",
                           code="E_API_BAD_VALUE")


def _check_range(entry_name: str, attr: str, spec: dict, value: int) -> None:
    """Enforce the ``Range: low - high`` note shipped in the attribute help."""
    bound = _RANGE_RE.search(str(spec.get("description") or ""))
    if not bound:
        return
    low, high = int(bound.group(1)), int(bound.group(2))
    if not low <= value <= high:
        raise CatalogError(
            f"{entry_name}.{attr} 取值 {value!r} 超出范围 {low}..{high}",
            code="E_API_BAD_VALUE")


class ApiCatalog:
    """In-memory view of the dumped API: commands, configTypes, attributes."""
    def __init__(self, data: dict, path: Path | None = None) -> None:
        self.data = data
        self.path = path
        self.commands = {entry["name"]: entry
                         for entry in data.get("commands", [])}
        self.config_types = {entry["name"]: entry
                             for entry in data.get("config_types", [])}

    # -- lookup ---------------------------------------------------------
    def command(self, name: str) -> dict | None:
        return self._resolve(self.commands, name)

    def config_type(self, name: str) -> dict | None:
        return self._resolve(self.config_types, name)

    @staticmethod
    def _resolve(table: dict[str, dict], name: str) -> dict | None:
        if name in table:
            return table[name]
        lowered = name.lower()
        for key, entry in table.items():
            if key.lower() == lowered:
                return entry
        return None

    def entry(self, name: str, kind: str = "any") -> dict:
        """Resolve *name* to a command or configType; raise when ambiguous."""
        command = self.command(name)
        config_type = self.config_type(name)
        if kind == "command":
            if command:
                return command
            raise CatalogError(f"未知命令: {name}", code="E_API_UNKNOWN_COMMAND")
        if kind == "config_type":
            if config_type:
                return config_type
            raise CatalogError(f"未知配置类型: {name}",
                               code="E_API_UNKNOWN_TYPE")
        if command and config_type and command is not config_type:
            raise CatalogError(
                f"{name} 同时是命令和配置类型，请指定 kind=command|config_type")
        if command:
            return command
        if config_type:
            return config_type
        raise CatalogError(f"未知命令或配置类型: {name}",
                           code="E_API_UNKNOWN")

    # -- discovery ------------------------------------------------------
    def search(self, query: str, kind: str = "any", limit: int = 20) -> list[dict]:
        """Substring search over names and descriptions."""
        needle = query.strip().lower()
        if not needle:
            raise CatalogError("query 不能为空", code="E_API_BAD_QUERY")
        rows: list[dict] = []
        sources: list[tuple[str, dict[str, dict]]] = []
        if kind in ("any", "command"):
            sources.append(("command", self.commands))
        if kind in ("any", "config_type"):
            sources.append(("config_type", self.config_types))
        if not sources:
            raise CatalogError("kind 只能是 any|command|config_type",
                               code="E_API_BAD_QUERY")
        for entry_kind, table in sources:
            for name, entry in table.items():
                description = entry.get("description", "")
                hit = needle in name.lower() or needle in description.lower()
                if not hit and not entry.get("error"):
                    hit = any(needle in attr.lower()
                              for attr in entry.get("writable", {}))
                if hit:
                    rows.append({
                        "kind": entry_kind,
                        "name": name,
                        "object": entry.get("object", ""),
                        "description": description[:160],
                        "writable_count": len(entry.get("writable", {})),
                        "error": entry.get("error", ""),
                    })
        rows.sort(key=lambda row: (row["name"].lower() != needle,
                                   len(row["name"]), row["name"].lower()))
        return rows[:max(1, min(limit, 100))]

    def describe(self, name: str, kind: str = "any",
                 child_offset: int = 0) -> dict:
        """Full catalog entry plus a compact attribute summary.

        Children are paginated: at most 60 per call, with ``next_child_offset``
        pointing at the next page (``None`` when exhausted).
        """
        entry = self.entry(name, kind)
        children = entry.get("children", [])
        offset = max(0, child_offset)
        page = children[offset:offset + 60]
        next_offset = offset + len(page)
        if next_offset >= len(children):
            next_offset = None
        return {
            "kind": "command" if entry is self.command(entry["name"]) else
                    "config_type",
            "name": entry["name"],
            "object": entry.get("object", ""),
            "description": entry.get("description", ""),
            "parents": entry.get("parents", []),
            "children": page,
            "children_total": len(children),
            "children_offset": offset,
            "children_truncated": next_offset is not None,
            "next_child_offset": next_offset,
            "writable": entry.get("writable", {}),
            "readonly": entry.get("readonly", []),
            "error": entry.get("error", ""),
        }

    # -- validation -----------------------------------------------------
    def resolve_attrs(self, entry: dict, attrs: dict[str, Any]) -> dict[str, Any]:
        """Validate *attrs* against the entry's writable attributes."""
        return resolve_writable_attrs(entry["name"], entry.get("writable", {}),
                                      entry.get("readonly", []), attrs,
                                      relations=entry.get("relations", []))

