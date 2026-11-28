"""Tests for the offline protocol-header catalog and its validation."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from stc_toolkit import catalog, runtime, server
from stc_toolkit.backend import ApiBackend
from stc_toolkit.catalog import CatalogError


def test_header_catalog_loads_common_classes():
    headers = catalog.load_headers()
    assert len(headers) >= 20
    ethernet = headers["EthernetII"]
    assert "srcMac" in ethernet["writable"]
    assert ethernet["writable"]["srcMac"]["type"] == "MACADDR"
    assert "sourceAddr" in headers["IPv4"]["writable"]


def test_resolve_header_attrs_accepts_legacy_aliases():
    headers = catalog.load_headers()
    values = catalog.resolve_header_attrs(
        headers["EthernetII"],
        {"cSrcMac": "00:11:22:33:44:55", "cDstMac": "ff:ff:ff:ff:ff:ff"})
    assert values == {"srcMac": "00:11:22:33:44:55",
                      "dstMac": "ff:ff:ff:ff:ff:ff"}


def test_resolve_header_attrs_accepts_enum_codes():
    headers = catalog.load_headers()
    values = catalog.resolve_header_attrs(headers["EthernetII"],
                                          {"etherType": "0800"})
    assert values == {"etherType": "0800"}


def test_resolve_header_attrs_rejects_unknown_and_bad_enum():
    headers = catalog.load_headers()
    with pytest.raises(CatalogError) as unknown:
        catalog.resolve_header_attrs(headers["EthernetII"],
                                     {"NoSuchHeaderAttr": 1})
    assert unknown.value.code == "E_API_UNKNOWN_ATTRIBUTE"
    with pytest.raises(CatalogError) as bad:
        catalog.resolve_header_attrs(headers["EthernetII"],
                                     {"etherType": "FFFF"})
    assert bad.value.code == "E_API_BAD_VALUE"


def test_create_dry_run_validates_known_header():
    result = server.stc_api_create(
        "ethernet:EthernetII", parent="sb-1",
        attrs={"cSrcMac": "00:11:22:33:44:55"}, dry_run=True)
    assert result["ok"] is True
    assert "已按离线 dump 校验" in result["note"]
    assert '-srcMac "00:11:22:33:44:55"' in result["tcl"]


def test_create_normalizes_legacy_header_catalog(monkeypatch):
    ethernet = catalog.load_headers()["EthernetII"]
    writable = ethernet["writable"]
    writable["cSrcMac"] = writable.pop("srcMac")
    writable["cDstMac"] = writable.pop("dstMac")
    monkeypatch.setattr(runtime, "HEADERS", {"EthernetII": ethernet})
    result = server.stc_api_create(
        "EthernetII", parent="sb-1",
        attrs={"srcMac": "00:11:22:33:44:55", "cDstMac": "ff:ff:ff:ff:ff:ff"},
        dry_run=True)
    assert result["ok"]
    assert '-srcMac "00:11:22:33:44:55"' in result["tcl"]
    assert '-dstMac "ff:ff:ff:ff:ff:ff"' in result["tcl"]


@pytest.mark.parametrize(("object_type", "handle"), [
    ("EthernetII", "local-reference"), ("ethernet:EthernetII", "local-reference"),
    ("", "ethernet:ethernetii1"),
])
def test_ethernet_config_normalizes_legacy_attribute_names(object_type, handle):
    result = server.stc_api_config(
        handle, {"cDstMac": "ff:ff:ff:ff:ff:ff"}, object_type, dry_run=True)
    assert result["ok"]
    assert '-dstMac "ff:ff:ff:ff:ff:ff"' in result["tcl"]
    assert "-cDstMac" not in result["tcl"]


def test_ethernet_conflicting_aliases_are_rejected():
    values = {"srcMac": "00:11:22:33:44:55", "cSrcMac": "00:11:22:33:44:99"}
    for result in (
        server.stc_api_create("ethernet:EthernetII", "sb-1", values, dry_run=True),
        server.stc_api_config("ethernet:ethernetii1", values, dry_run=True),
    ):
        assert not result["ok"]
        assert result["error"]["code"] == "E_API_BAD_VALUE"


def test_get_uses_runtime_ethernet_attrs_and_preserves_requested_keys(monkeypatch):
    calls = []

    def evaluate(script):
        calls.append(script)
        return "00:11:22:33:44:55"

    backend = ApiBackend("", "", enforce_gate=False)
    backend._bridge = SimpleNamespace(eval=evaluate)
    monkeypatch.setattr(runtime, "BACKEND", backend)
    cases = [
        ("ethernet:ethernetii1", "", "-srcMac"),
        ("local-reference", "EthernetII", "-srcMac"),
        ("other:ethernetii1", "", "-cSrcMac"),
        ("ethernet:other1", "", "-cSrcMac"),
    ]
    for handle, object_type, attribute in cases:
        result = server.stc_api_get(handle, ["cSrcMac"], object_type)
        assert result["attrs"] == {"cSrcMac": "00:11:22:33:44:55"}
        assert calls[-1].strip() == f'stc::get "{handle}" {attribute}'


def test_create_unknown_header_class_renders_with_note():
    result = server.stc_api_create("foo:Bar", parent="sb-1",
                                   attrs={"AnyAttr": 1}, dry_run=True)
    assert result["ok"] is True
    assert "未收录" in result["note"]


def test_create_header_rejects_unknown_attribute():
    result = server.stc_api_create("ethernet:EthernetII", parent="sb-1",
                                   attrs={"NoSuchAttr": 1}, dry_run=True)
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_UNKNOWN_ATTRIBUTE"


def test_create_header_requires_parent():
    result = server.stc_api_create("ethernet:EthernetII",
                                   attrs={"srcMac": "00:11:22:33:44:55"},
                                   dry_run=True)
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_BAD_ARGS"


@pytest.mark.parametrize("object_type,attrs", [
    ("ethernet:EthernetII", {"srcMac": "not-a-mac"}),
    ("ipv4:IPv4", {"sourceAddr": "not-an-ip", "destAddr": "192.0.2.1"}),
    ("ipv4:IPv4", {"sourceAddr": "192.0.2.1", "destAddr": "192.0.2.1",
                   "ttl": "abc"}),
])
def test_create_header_rejects_bad_attribute_type(object_type, attrs):
    result = server.stc_api_create(object_type, parent="sb-1", attrs=attrs,
                                   dry_run=True)
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_BAD_VALUE"


def test_create_header_accepts_valid_typed_values():
    result = server.stc_api_create(
        "ipv4:IPv4", parent="sb-1",
        attrs={"sourceAddr": "192.0.2.1", "destAddr": "198.51.100.1",
               "ttl": 64}, dry_run=True)
    assert result["ok"] is True
    assert "stc::create ipv4:IPv4" in result["tcl"]
