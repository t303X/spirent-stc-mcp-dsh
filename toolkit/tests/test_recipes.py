"""Recipe library tests (offline, no chassis)."""
from __future__ import annotations

import pytest
from stc_toolkit import recipes


def test_load_bundled_recipes():
    loaded = recipes.load_recipes()
    assert set(loaded) == {"bgp_ipv4_route_block", "ip_flow", "per_port_stats",
                           "capture_filter", "ospf_router"}
    for recipe in loaded.values():
        assert recipe["steps"]
        assert recipe["title"]


def test_get_by_name_and_case_insensitive():
    loaded = recipes.load_recipes()
    assert recipes.get(loaded, "ip_flow")["name"] == "ip_flow"
    assert recipes.get(loaded, "IP_FLOW")["name"] == "ip_flow"


def test_get_unknown_raises():
    loaded = recipes.load_recipes()
    with pytest.raises(recipes.RecipeError) as excinfo:
        recipes.get(loaded, "nope")
    assert excinfo.value.code == "E_API_RECIPE_UNKNOWN"


def test_search_ranks_matches():
    loaded = recipes.load_recipes()
    hits = recipes.search(loaded, "ospf")
    assert hits and hits[0]["name"] == "ospf_router"
    hits = recipes.search(loaded, "capture pcap")
    assert hits and hits[0]["name"] == "capture_filter"


def test_missing_directory(tmp_path):
    with pytest.raises(recipes.RecipeError) as excinfo:
        recipes.load_recipes(tmp_path / "missing")
    assert excinfo.value.code == "E_API_RECIPE_DIR_MISSING"


def test_invalid_recipe(tmp_path):
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(recipes.RecipeError) as excinfo:
        recipes.load_recipes(tmp_path)
    assert excinfo.value.code == "E_API_RECIPE_INVALID"


@pytest.mark.parametrize("edit", [
    {"handle_refs": {"handle": "route_block"}},
    {"handle_refs": {"handle": "external"}},
    {"handle_refs": {"handle": "config", "port_handle": "config"}},
    {"command": "emulation_ospf_route_config"},
    {"attrs": {"mode": "delete"}},
])
def test_staged_recipe_rejects_invalid_dependencies(monkeypatch, edit):
    name = "bgp_ipv4_route_block"
    loaded = recipes.load_recipes()
    loaded[name]["steps"][1].update(edit)
    monkeypatch.setattr(recipes, "load_recipes", lambda: loaded)
    with pytest.raises(recipes.RecipeError) as exc:
        recipes.vendor_recipe(name)
    assert exc.value.code == "E_API_RECIPE_INVALID"
