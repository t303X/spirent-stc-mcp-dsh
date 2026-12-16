"""Check the active RTR_ROUTE_SCALE commands after applying RTRSCALEBGP overrides."""
from __future__ import annotations

import json
from decimal import Decimal
from xml.etree import ElementTree as ET

from .benchmark_xml import number_fields, targets, verify
from .traffic_xml import _attrs, _one

_COLUMNS = {
    "SessionsSearchMode": "Sessions Search Mode",
    "MinSessions": "Minimum Number of Routers",
    "MaxSessions": "Maximum Number of Routers",
    "BinarySearchStepValue": "Binary Search Step Value",
    "ExpectedSessionsPerPort": "Expected Sessions Per Port",
    "RoutesSearchMode": "Routes Search Mode",
    "MinRoutes": "Minimum Number Of Routes",
    "MaxRoutes": "Maximum Number Of Routes",
    "RoutesBinarySearchStepValue": "Routes Binary Search Step Value",
    "ExpectedRoutesPerPort": "Expected Routes Per Port Group",
    "WestEnableTraffic": "West Enable Traffic",
    "EastEnableTraffic": "East Enable Traffic",
    "RouterUpTimeout": "Router Up Timeout (s)",
    "TrafficDuration": "Traffic Duration (s)",
    "StabilityTrialCount": "Stability Trial Count",
    "WaitAfterRoutesAdvertised": "Wait After Routes Advertised (s)",
    "FailIterationOnDroppedTraffic": "Fail Iteration on Dropped Traffic",
}
_VALUES = {"Binary Search": 0, "Fixed Minimum": 1, "Fixed Maximum": 2, "False": 0, "True": 1}


def check_bgp(root: ET.Element, steps: list[ET.Element], settings: dict) -> list[str]:
    """Read the actual Configuration table, search iterators and tagged expansion targets."""
    active = {t.attrib["id"]: t for t in steps}
    tags = {t.attrib["id"]: t.get("Name") for t in root.iter("Tag")}
    queries = {t: json.loads(t.attrib["DbJsonString"]) for t in steps
               if t.get("DbJsonString") and t.get("EnableLoadFromFileName") != "TRUE"}
    ops = [op for q in queries.values() if q.get("enable", True)
           for op in q.get("sql_operations", []) if op.get("enable", True)]
    table, = [op for op in ops if op.get("db_information", {}).get("table_name") == "Configuration"]
    row, = table["table"]
    values = dict(zip(table["db_information"]["columns"], row, strict=True))
    checked = [k for k in _COLUMNS if k in settings]
    for name in checked:
        expected = str(settings[name])
        verify(Decimal(values[_COLUMNS[name]]), Decimal(_VALUES.get(expected, expected)), name)

    statements = ("".join(x.get("static", "") for x in op.get("sql_statement", [])) for op in ops)
    flags, = [s for s in statements if s.startswith("CREATE TABLE MethRouteFlags ")]
    verify(flags.split("FROM (SELECT ")[-1], "1 AS bgp, 0 AS isis, 0 AS ospfv2, 0 AS ospfv3, "
           "1 AS ipv4)", "BGP IPv4 flags")
    report, = [op["report"] for op in ops
               if op.get("report", {}).get("display_name") == "Convergence Status"]
    verdict = report["report_verdict"]
    verify(verdict["apply_test_verdict"], True, "BGP verdict")
    for field in ("ExpectedRoutesPerPort", "ExpectedSessionsPerPort"):
        verify(f">= (Select `{_COLUMNS[field]}` from Configuration)" in
               verdict["sql_for_verdict"][0]["static"], True, field)

    def labels(node: ET.Element):
        return [tags.get(i) for i in targets(node, "UserTag")]

    for name, label in (("RouterUpTimeout", "ROUTING: Wait For UP"),
                        ("TrafficDuration", "Wait as Traffic flows")):
        if name in settings:
            wait = _one([t for t in steps if t.get("Name") == label], label)
            number_fields(wait, {"WaitTime": settings[name]})

    loops = [t for t in steps if t.tag == "spirent.methodology.IterationWhileCommand"]
    session, route = loops
    verify(route in session, True, "nested route search")
    for loop, axis, iterator, prop, mix, step in (
        (session, "Session", "Object", "DeviceCount", "Proto", "BinarySearchStepValue"),
        (route, "Route", "BenchmarkStability", "RouteCount", "Route",
         "RoutesBinarySearchStepValue"),
    ):
        _attrs(loop, {"IterationName": axis + "Count", "Condition": "PASSED",
                      "EnableApplyVerdict": "TRUE"})
        node = active[loop.attrib["ExpressionCommand"]]
        verify(node.tag, f"spirent.methodology.{iterator}IteratorCommand", axis)
        verify(labels(node), [f"t{axis}Iterator"], axis)
        # The vendor sets fixed endpoints at runtime from the Configuration table.
        _attrs(node, {"IterMode": "BINARY", "ValueType": "RANGE"})
        number_fields(node, {"MinVal": settings[f"Min{axis}s"], "MaxVal": settings[f"Max{axis}s"],
                             "StepVal": settings[step]})
        if loop is route and "StabilityTrialCount" in settings:
            number_fields(node, {"RepeatCount": settings["StabilityTrialCount"]})
        bind = _one([t for t in steps if t.get("PropertyName") == prop and t in loop.iter()], prop)
        names = [f"ExpandMix{side}{mix}" for side in ("West", "East")]
        verify(bind.get("TagList", "").split(), names, prop)
        for side, name in zip(("West", "East"), names, strict=True):
            target = _one([t for t in steps if t.tag.lower() == bind.get("ClassName", "").lower()
                           and labels(t) == [name]], name)
            verify(target in route.iter(), True, name)
            if loop is route:
                _attrs(target, {"TargetObjectTagList": f"Mix{side}Proto",
                                "SrcObjectTagList": f"Mix{side}Route"})
            else:
                _attrs(target, {"TagName": f"Mix{side}Proto",
                                "PortGroupTagList": side + "PortGroup"})

    commands = {}
    for t in steps:
        if t.tag != "spirent.methodology.ExecuteWithTagsCommand" or t not in route.iter():
            continue
        group = json.loads(t.attrib["CmdJsonString"])
        for c in group["command_list"]:
            if c.get("enable") and group.get("enable"):
                commands[t] = (c["command_name"], c["handle_property_list"][0]["tag_name_list"])
    verify(("ProtocolAdvertiseCommand", ["West_ttBgpRouterConfig", "East_ttBgpRouterConfig"])
           in commands.values(), True, "BGP advertisement")
    for side in ("West", "East"):
        start = _one([t for t, c in commands.items()
                      if c == ("GeneratorStartCommand", [side + "PortGroup"])], side)
        branch = _one([t for t in steps if t.tag == "SequencerIfCommand" and start in t], side)
        _attrs(branch, {"Condition": "PASSED"})
        query = queries[active[branch.attrib["ExpressionCommand"]]]["sql_for_command_verdict"]
        verify(query[0]["static"].strip(), f"select case when `{side} Enable Traffic` = 1 "
               "then 1 else 0 end from Configuration", side + " traffic condition")
    return checked
