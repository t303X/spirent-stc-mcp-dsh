"""Catalog keyword ranking and projections of the installed 5.18 settings."""

import pytest

from spirent_mcp.method_discovery import fixed_settings, key_settings, search_packages
from spirent_mcp.methodology_models import PACKAGES, default_value, inventory, setting_specs


@pytest.mark.parametrize(("query", "first"), [
    ("RFC 2544 吞吐量", "RFC2544THROUGHPUT"),
    ("rfc2544吞吐量", "RFC2544THROUGHPUT"),
    ("RFC 2889 广播转发", "RFC2889BROADCASTFORWARDING"),
    ("BGP 路由规模", "RTRSCALEBGP"),
    ("PPPoE 接入速率", "PPPOXRATE"),
    ("DHCP 速率", "DHCPRATE"),
    ("DHCP 容量", "DHCPSCALE"),
    ("VLAN", "IEEE8021VLANSCALE"),
])
def test_primary_matches_outrank_other_roles(query, first):
    assert next(iter(search_packages(query)["matches"])) == first


def test_intersection_and_exact_key_do_not_expand_related_packages():
    assert set(search_packages("CloudStress CPU")["matches"]) == {
        "CLOUDSTRESS_CPUBENCHMARK_FIXEDCOUNT", "CLOUDSTRESS_CPUBENCHMARK_FIXEDLOAD",
    }
    assert list(search_packages("rtrscale")["matches"]) == ["RTRSCALE"]
    assert search_packages("DHCP CPU") == {"matches": {}, "routes": []}


def test_limitations_do_not_create_protocol_or_fib_hits():
    assert list(search_packages("OSPF")["matches"]) == ["RTRSCALEOSPFV2", "RTRSCALEOSPFV3"]
    assert not search_packages("FIB")["matches"]
    for query in ("FIB", "OSPFv2 FIB 最大容量搜索", "#27"):
        route = search_packages(query)["routes"][0]
        assert route["tool"] == "stc_api" and route["kind"] == "ospf_fib_search"
    assert search_packages("#27")["matches"] == {
        k: v for k, v in inventory().items() if "27" in v.get("cases", ())
    }
    assert "RTRSCALEBGP" in search_packages("#27")["matches"]


def test_high_level_and_broadcast_routes_are_distinct():
    assert search_packages("RFC 2544 吞吐量")["routes"] == [
        {"tool": "stc_rfc2544", "test_type": "throughput"},
    ]
    assert search_packages("RFC 2889 广播转发")["routes"] == [
        {"tool": "stc_api", "kind": "broadcast_forwarding"},
    ]
    assert search_packages("普通广播")["routes"] == [{"tool": "stc_traffic"}]
    assert not search_packages("DDOS")["routes"]
    with pytest.raises(ValueError):
        key_settings("DDOS")


@pytest.mark.skipif(not (PACKAGES / "PPPOXRATE/meta.json").exists(), reason="requires STC 5.18")
def test_effective_values_are_typed_and_use_only_editable_keys():
    defaults = key_settings("PPPOXRATE")
    assert defaults["IpVersion"] == "IPv4" and defaults["TrafficLoad"] == 10
    assert defaults["EnableTraffic"] is True and defaults["TrafficRunTime"] == 3
    assert (defaults["SearchMinRate"], defaults["SearchMaxRate"]) == (1, 1000)
    assert len(defaults) < len(setting_specs("PPPOXRATE"))
    assert "ClientEchoRequestGenFreq" not in defaults
    assert key_settings("PPPOXRATE", {
        "TrafficLoad": 15, "ClientEchoRequestGenFreq": 13, "Password": "not-a-setting",
    }) == {**defaults, "TrafficLoad": 15, "ClientEchoRequestGenFreq": 13}
    assert key_settings("PPPOXRATE") == defaults


@pytest.mark.skipif(not (PACKAGES / "PING_TEST/meta.json").exists(), reason="requires STC 5.18")
def test_tables_and_fixed_values_keep_their_scope():
    assert key_settings("PING_TEST")["PingConfiguration"] == default_value(
        setting_specs("PING_TEST")["PingConfiguration"]
    )
    key = "CS_WORKLOAD_CAPACITY"
    assert fixed_settings(key) == {"IterationDuration": 30}
    settings = key_settings(key)
    assert settings["EnableEotDeleteInstances"] is False
    assert "IterationDuration" not in settings and "WorkloadJsonFilename" not in settings
    assert key_settings("NFVI_ANALYTICS") == fixed_settings("NFVI_ANALYTICS") == {}
