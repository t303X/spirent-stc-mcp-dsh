"""Mutate copies of the installed vendor sequence without launching TestCenter."""
import json

import pytest

from spirent_mcp.benchmark_xml import xml_root
from spirent_mcp.methodology import linked_nodes
from spirent_mcp.methodology_bgp import check_bgp
from spirent_mcp.methodology_models import PACKAGES


def test_bgp_sequence_bindings_and_result_criteria():
    path = PACKAGES / "RTR_ROUTE_SCALE" / "sequencer.xml"
    if not path.is_file():
        pytest.skip("TestCenter 5.18 Router Scale package unavailable")
    root = xml_root(path)
    steps = list(linked_nodes(root.find("Sequencer")))
    # Unexpanded base XML differs from the BGP user-facing metadata defaults.
    settings = dict(
        SessionsSearchMode="Binary Search", MinSessions=5, MaxSessions=25,
        BinarySearchStepValue=5, ExpectedSessionsPerPort=25,
        RoutesSearchMode="Binary Search", MinRoutes=1000, MaxRoutes=3000,
        RoutesBinarySearchStepValue=500, ExpectedRoutesPerPort=3000,
        WestEnableTraffic=False, EastEnableTraffic=False,
    )
    assert set(check_bgp(root, steps, settings)) == set(settings)
    for field, bad in (("WestEnableTraffic", True), ("ExpectedRoutesPerPort", 3001),
                       ("SessionsSearchMode", "Fixed Minimum")):
        with pytest.raises(ValueError, match=field):
            check_bgp(root, steps, {**settings, field: bad})

    iterator = next(t for t in steps if t.tag.endswith(".BenchmarkStabilityIteratorCommand"))
    binding = next(t for t in steps if t.get("PropertyName") == "RouteCount")
    advert = next(t for t in steps if "ProtocolAdvertiseCommand" in t.get("CmdJsonString", ""))
    spec = json.loads(advert.attrib["CmdJsonString"])
    spec["enable"] = False
    for node, key, bad in ((iterator, "MaxVal", "2000"), (binding, "TagList", "ExpandMixWestRoute"),
                           (advert, "CmdJsonString", json.dumps(spec))):
        original = node.attrib[key]
        node.set(key, bad)
        with pytest.raises(ValueError):
            check_bgp(root, steps, settings)
        node.set(key, original)
