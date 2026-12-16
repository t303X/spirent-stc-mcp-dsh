"""Exercise the installed offline DHCP templates in memory, without running TestCenter."""
import json

import pytest

from spirent_mcp.benchmark_xml import xml_root
from spirent_mcp.methodology import linked_nodes
from spirent_mcp.methodology_dhcp import check_dhcp
from spirent_mcp.methodology_models import PACKAGES, MethodologyTest


@pytest.mark.parametrize("key", ["DHCPRATE", "DHCPSCALE"])
def test_dhcp_effective_search_and_ipv4_verdict(key):
    path = PACKAGES / key / "sequencer.xml"
    if not path.is_file():
        pytest.skip("TestCenter 5.18 DHCP package unavailable")
    root = xml_root(path)
    steps = list(linked_nodes(root.find("Sequencer")))
    s = MethodologyTest(methodology=key, ports=["1/1", "1/2"]).effective_settings()
    # Unexpanded 5.18 templates have different ranges and values from their UI defaults.
    if key == "DHCPRATE":
        s.update(MinRequestRate=500, MaxRequestRate=500, DhcpSessionCount=1000)
        fixed, threshold = "DhcpSessionCount", "ExpectedSessionRate"
    else:
        s.update(MinDeviceCount=100, MaxDeviceCount=100, TrafficDuration=3,
                 BenchmarkStabilityIteratorStepValue=50)
        fixed, threshold = "DhcpPortRequestRate", "ExpectedSessionCount"

    config, = [e for e in steps if "ConfiguredRequestRate REAL" in e.get("DbJsonString", "")]
    data = json.loads(config.attrib["DbJsonString"])
    select = data["sql_operations"][1]["sql_statement"]
    # IPv6-only mappers can overwrite the result selector while leaving IPv4 binds active.
    for v4, v6 in (("0", "1"), ("1", "0")):
        select[5]["dynamic"], select[7]["dynamic"] = v4, v6
        config.set("DbJsonString", json.dumps(data))
        if v4 == "0":
            with pytest.raises(ValueError, match="DHCPv4 result selection"):
                check_dhcp(root, steps, key, s)
    assert set(check_dhcp(root, steps, key, s)) == set(s)
    for name in (fixed, threshold, "TrafficLoad", "TrafficDuration",
                 "BenchmarkStabilityIteratorStepValue"):
        with pytest.raises(ValueError):
            check_dhcp(root, steps, key, {**s, name: s[name] + 1})
    change = next(e for e in steps if e.tag.endswith(".IteratorConfigPropertyValueCommand")
                  and e.get("PropertyName") in {"RequestRate", "DeviceCount"})
    change.set("TagList", "ClientPort")
    with pytest.raises(ValueError, match="iterator targets"):
        check_dhcp(root, steps, key, s)
