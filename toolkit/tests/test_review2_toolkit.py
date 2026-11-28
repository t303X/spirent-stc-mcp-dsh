"""Review-2 regression tests for the offline toolkit surface.

Everything here is offline: catalog/header dumps, recipes, lint and dry-run
Tcl rendering.  No Tcl bridge and no chassis are touched.
"""
from __future__ import annotations

import asyncio

import pytest
from stc_toolkit import catalog, runtime, samples, server
from stc_toolkit.catalog import CatalogError

EXPECTED_TOOLS = frozenset({
    "stc_api_connect", "stc_api_disconnect", "stc_api_search",
    "stc_api_describe", "stc_api_help", "stc_api_examples",
    "stc_api_recipe", "stc_api_lint", "stc_api_create",
    "stc_api_config", "stc_api_get", "stc_api_delete", "stc_api_apply",
    "stc_api_perform", "stc_api_subscribe", "stc_api_results",
})


# --- B1: header catalog ------------------------------------------------------

def test_header_catalog_has_at_least_thirty_classes() -> None:
    headers = catalog.load_headers()
    assert len(headers) >= 30
    assert {"EthernetII", "Vlan", "IPv4"} <= set(headers)
    assert "srcMac" in headers["EthernetII"]["writable"]
    assert "sourceAddr" in headers["IPv4"]["writable"]


def test_ethernet_alias_is_canonicalized() -> None:
    headers = catalog.load_headers()
    values = catalog.resolve_header_attrs(
        headers["EthernetII"],
        {"srcMac": "00:11:22:33:44:55", "cDstMac": "ff:ff:ff:ff:ff:ff"})
    assert values == {"srcMac": "00:11:22:33:44:55",
                      "dstMac": "ff:ff:ff:ff:ff:ff"}


def test_known_header_rejects_unknown_attribute() -> None:
    headers = catalog.load_headers()
    with pytest.raises(CatalogError) as excinfo:
        catalog.resolve_header_attrs(headers["EthernetII"], {"NoSuchAttr": 1})
    assert excinfo.value.code == "E_API_UNKNOWN_ATTRIBUTE"


def test_known_header_rejects_bad_enum_and_oversized_value() -> None:
    headers = catalog.load_headers()
    with pytest.raises(CatalogError) as bad_enum:
        catalog.resolve_header_attrs(headers["EthernetII"],
                                     {"etherType": "9999"})
    assert bad_enum.value.code == "E_API_BAD_VALUE"
    with pytest.raises(CatalogError) as too_long:
        catalog.resolve_header_attrs(headers["IPv4"],
                                     {"sourceAddr": "1" * 5000})
    assert too_long.value.code == "E_API_BAD_VALUE"


def test_unknown_header_class_renders_escaped_tcl() -> None:
    result = server.stc_api_create(
        "foo:Bar", parent="sb-1", attrs={"AnyAttr": 'a$b[c]"d'}, dry_run=True)
    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["note"] == "协议头类型未收录 header catalog，属性名/取值未做目录校验"
    assert "stc::create foo:Bar" in result["tcl"]
    assert '-under "sb-1"' in result["tcl"]
    assert r'a\$b\[c\]\"d' in result["tcl"]


# --- B2: IPv4 header create --------------------------------------------------

def test_ipv4_create_dry_run_renders_addresses() -> None:
    result = server.stc_api_create(
        "ipv4:IPv4", parent="sb-1",
        attrs={"sourceAddr": "198.51.100.1", "destAddr": "192.0.2.1", "ttl": 64},
        dry_run=True)
    assert result["ok"] is True
    assert "stc::create ipv4:IPv4" in result["tcl"]
    assert "198.51.100.1" in result["tcl"]
    assert "192.0.2.1" in result["tcl"]
    assert "已按离线 dump 校验" in result["note"]


# --- B3: parent requirement and dry-run isolation ---------------------------

def test_header_create_without_parent_is_bad_args() -> None:
    result = server.stc_api_create(
        "ethernet:EthernetII", attrs={"srcMac": "00:11:22:33:44:55"},
        dry_run=True)
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_BAD_ARGS"
    assert "parent" in result["error"]["message"]


def test_dry_run_never_creates_a_backend(monkeypatch) -> None:
    def _boom(*args, **kwargs):
        raise AssertionError("dry_run must not open a Tcl bridge")

    monkeypatch.setattr(runtime, "new_backend", _boom)
    monkeypatch.setattr(runtime, "require_backend", _boom)
    header = server.stc_api_create(
        "ipv4:IPv4", parent="sb-1", attrs={"sourceAddr": "198.51.100.1"},
        dry_run=True)
    block = server.stc_api_create("StreamBlock", parent="hPort",
                                  attrs={"FixedFrameLength": 128},
                                  dry_run=True)
    assert header["ok"] is True and header["dry_run"] is True
    assert block["ok"] is True and block["dry_run"] is True
    assert runtime.BACKEND is None


# --- B4: recipes -------------------------------------------------------------

def test_recipe_list_has_bundled_recipes() -> None:
    result = server.stc_api_recipe()
    assert result["ok"] is True
    assert result["count"] == 5
    names = {item["name"] for item in result["recipes"]}
    assert names == {"bgp_ipv4_route_block", "ip_flow", "per_port_stats", "capture_filter",
                     "ospf_router"}


def test_recipe_by_name_returns_steps() -> None:
    result = server.stc_api_recipe(name="capture_filter")
    assert result["ok"] is True
    assert result["count"] == 1
    recipe = result["recipe"]
    assert recipe["name"] == "capture_filter"
    assert len(recipe["steps"]) == 8
    first = recipe["steps"][0]
    assert first["tool"] == "stc_api_get"
    assert first["args"]["attrs"] == ["children-capture"]


def test_recipe_query_ranks_ospf_router() -> None:
    result = server.stc_api_recipe(query="ospf")
    assert result["ok"] is True
    assert result["count"] >= 1
    assert result["results"][0]["name"] == "ospf_router"


def test_recipe_unknown_is_error_envelope() -> None:
    result = server.stc_api_recipe(name="no_such_recipe")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_RECIPE_UNKNOWN"


# --- B5: lint ----------------------------------------------------------------

def test_lint_flags_lifecycle_violations() -> None:
    script = "\n".join([
        "stc::config $ghost -Name x",
        "set hSb [stc::create StreamBlock]",
        "stc::perform GeneratorStart -GeneratorList $hSb",
    ])
    result = server.stc_api_lint(script)
    assert result["ok"] is True
    rules = {item["rule"] for item in result["warnings"]}
    assert {"config-unknown-handle", "create-without-parent",
            "start-before-apply"} <= rules
    assert result["warning_count"] == len(result["warnings"])


def test_lint_allows_subscribe_before_apply() -> None:
    script = "\n".join([
        "set hProject [stc::create project]",
        "stc::subscribe -Parent $hProject -configType Analyzer "
        "-resultType AnalyzerPortResults",
        "stc::apply",
    ])
    result = server.stc_api_lint(script)
    assert result["warning_count"] == 0
    assert result["warnings"] == []


def test_lint_clean_script_has_zero_warnings() -> None:
    script = "\n".join([
        "set hProject [stc::create project]",
        "set hPort [stc::create port -under $hProject -location //1.1.1.1/1/1]",
        "stc::config $hPort -Location //1.1.1.1/1/1",
        "stc::apply",
        "stc::perform GeneratorStart -GeneratorList $hPort",
    ])
    result = server.stc_api_lint(script)
    assert result["ok"] is True
    assert result["warning_count"] == 0


# --- B6: sample scripts ------------------------------------------------------

class _FakeIndex:
    """Minimal stand-in for ``samples.SampleIndex``."""

    root = "fake-samples-root"
    cache_path = "fake-samples-cache.json"

    def __init__(self, hits: list[dict]) -> None:
        self.hits = hits

    def search(self, query: str, limit: int = 5) -> list[dict]:
        return self.hits[:limit]


def test_examples_vlan_returns_tcl_path_and_sequence(monkeypatch) -> None:
    hits = [{
        "path": "C:/samples/vlan_basic.tcl",
        "purpose": "VLAN tagged flow",
        "kind": "sample",
        "sequence": ["stc::create project", "stc::create vlan:Vlan"],
        "score": 7,
    }]
    monkeypatch.setattr(samples, "load_index",
                        lambda refresh=False: _FakeIndex(hits))
    result = server.stc_api_examples(query="vlan")
    assert result["ok"] is True
    assert result["count"] >= 1
    hit = result["results"][0]
    assert hit["path"].endswith(".tcl")
    assert isinstance(hit["sequence"], list) and hit["sequence"]
    assert result["source"] == _FakeIndex.root


# --- B7: tool surface --------------------------------------------------------

def test_tool_surface_is_exactly_sixteen_tools() -> None:
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert names == EXPECTED_TOOLS
    assert len(names) == 16


def test_search_finds_reserve_port_command() -> None:
    result = server.stc_api_search("ReservePort")
    assert result["ok"] is True
    assert any(item["kind"] == "command" and item["name"] == "ReservePort"
               for item in result["results"])


def test_describe_stream_block_ok() -> None:
    result = server.stc_api_describe("StreamBlock")
    assert result["ok"] is True
    assert result["kind"] == "config_type"
    assert result["name"] == "StreamBlock"
