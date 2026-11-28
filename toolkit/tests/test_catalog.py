"""Catalog lookup and attribute-validation tests (offline, no chassis)."""
from __future__ import annotations

import pytest
from stc_toolkit.catalog import CatalogError, load_catalog


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


def test_catalog_counts(catalog):
    assert len(catalog.commands) >= 1000
    assert len(catalog.config_types) >= 1000


def test_search_finds_protocol_types(catalog):
    rows = catalog.search("bgp", limit=5)
    assert rows
    assert any("bgp" in row["name"].lower() for row in rows)


def test_describe_stream_block(catalog):
    info = catalog.describe("StreamBlock")
    assert info["kind"] == "config_type"
    assert "Port" in info["parents"]
    assert info["writable"]


def test_unknown_entry(catalog):
    with pytest.raises(CatalogError) as exc:
        catalog.entry("NoSuchThing")
    assert exc.value.code == "E_API_UNKNOWN"


def test_unknown_attribute_rejected(catalog):
    entry = catalog.config_type("StreamBlock")
    with pytest.raises(CatalogError) as exc:
        catalog.resolve_attrs(entry, {"NoSuchAttr": 1})
    assert exc.value.code == "E_API_UNKNOWN_ATTRIBUTE"


def test_readonly_attribute_rejected(catalog):
    entry = catalog.config_type("StreamBlock")
    readonly = [name for name in entry.get("readonly", [])
                if name not in entry.get("writable", {})]
    if not readonly:
        pytest.skip("catalog has no read-only attribute for StreamBlock")
    with pytest.raises(CatalogError) as exc:
        catalog.resolve_attrs(entry, {readonly[0]: "x"})
    assert exc.value.code == "E_API_READONLY_ATTRIBUTE"


def test_enum_value_validation(catalog):
    entry = catalog.config_type("StreamBlock")
    for name, spec in entry["writable"].items():
        values = spec.get("values") or []
        if len(values) >= 2:
            assert catalog.resolve_attrs(entry, {name: values[0]})[name] == values[0]
            with pytest.raises(CatalogError) as exc:
                catalog.resolve_attrs(entry, {name: "NOT_A_VALID_VALUE"})
            assert exc.value.code == "E_API_BAD_VALUE"
            return
    pytest.skip("catalog has no enum attribute for StreamBlock")


def test_attribute_name_is_case_insensitive(catalog):
    entry = catalog.config_type("StreamBlock")
    canonical = next(iter(entry["writable"]))
    spec = entry["writable"][canonical]
    value = spec["values"][0] if spec.get("values") else 1
    resolved = catalog.resolve_attrs(entry, {canonical.lower(): value})
    assert canonical in resolved


def test_attribute_metadata_is_preserved(catalog):
    spec = catalog.config_type("StreamBlock")["writable"]["FixedFrameLength"]
    assert spec["description"]
    assert spec["default"]
    assert spec["type"]


def test_numeric_type_and_range_validation(catalog):
    entry = catalog.config_type("StreamBlock")
    assert catalog.resolve_attrs(
        entry, {"FixedFrameLength": 128})["FixedFrameLength"] == 128
    for bad in ("abc", 99999):
        with pytest.raises(CatalogError) as exc:
            catalog.resolve_attrs(entry, {"FixedFrameLength": bad})
        assert exc.value.code == "E_API_BAD_VALUE"


def test_describe_children_truncation_metadata(catalog):
    info = catalog.describe("StreamBlock")
    assert info["children_total"] >= len(info["children"])
    assert info["children_truncated"] is (info["next_child_offset"] is not None)
    assert info["children_offset"] == 0


def test_describe_children_pagination(catalog):
    first = catalog.describe("StreamBlock")
    if first["children_total"] < 2:
        pytest.skip("entry has fewer than two children")
    second = catalog.describe("StreamBlock", child_offset=1)
    assert second["children_offset"] == 1
    assert len(second["children"]) == min(60, second["children_total"] - 1)
    assert second["children"][0] == first["children"][1]
    assert second["next_child_offset"] == (
        None if 1 + len(second["children"]) >= second["children_total"]
        else 1 + len(second["children"]))
    beyond = catalog.describe("StreamBlock",
                              child_offset=first["children_total"] + 10)
    assert beyond["children"] == []
    assert beyond["next_child_offset"] is None
    assert beyond["children_truncated"] is False
