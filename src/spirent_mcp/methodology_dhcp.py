"""Read the effective DHCPRATE and DHCPSCALE commands in a 5.18 export."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from decimal import Decimal

from .benchmark_xml import number_fields, one_step, targets, verify
from .traffic_xml import _attrs, _one

_STC = "spirent.methodology."
_UNITS = {
    "Percent (%)": "PERCENT_LINE_RATE", "Frames/sec (fps)": "FRAMES_PER_SECOND",
    "bps": "BITS_PER_SECOND", "Kbps": "KILOBITS_PER_SECOND", "Mbps": "MEGABITS_PER_SECOND",
    "L2 Rate (bps)": "L2_RATE",
}
_CLIENT, _SERVER = "Dhcpv4ClientProtocolMix", "Dhcpv4ServerProtocolMix"


def _payloads(steps, command, attr):
    for e in steps:
        if e.tag == _STC + command + "Command":
            data = json.loads(e.attrib[attr])
            if data.get("enable", True):
                yield data


def _criteria(steps, rate):
    # Read the SQL input used by the verdict branch. The 5.18 package can select
    # IPv6 results even when the exposed property and the actual clients say IPv4.
    ops = [op for data in _payloads(steps, "RunSql", "DbJsonString")
           for op in data["sql_operations"] if op.get("enable", True)]
    statements = [op["sql_statement"] for op in ops if
                  op.get("db_information", {}).get("dest_db", {}).get("dest_table_name")
                  == "xDhcpConfigInfo" and op["sql_statement"][0].get("static") == "SELECT"]
    sql = _one(statements, "DHCP result configuration")
    columns = {alias["static"].partition("AS ")[2].partition(",")[0].strip(): value["dynamic"]
               for value, alias in zip(sql[1::2], sql[2::2], strict=True)}
    verify([columns["EnableDhcp" + v] for v in ("v4", "v6", "v4v6")],
           ["1", "0", "0"], "DHCPv4 result selection")
    source = ("ExpectedRate from DhcpSessionRateThresholdTable" if rate
              else "ExpectedSessionCount from xDhcpConfigInfo")
    verdicts = [op.get("report", {}).get("report_verdict", {}) for op in ops]
    queries = ["".join(x.get("static", "") for x in v["sql_for_verdict"]).lower()
               for v in verdicts if v.get("apply_test_verdict")]
    verify(any("isconverged" in q and "convergedval" in q and "stablevalue" in q
               and q.count(f"< (select {source.lower()})") == 2 for q in queries),
           True, "DHCP overall verdict")
    if rate:
        verify(any("bindrate < (attemptrate * (100 - bindratetolerance)/100)" in q
                   for q in queries), True, "DHCP bind rate tolerance")
        verify(columns["EnableDhcpServerEmulation"], "True", "DHCP server branch")
        rows = [op["table"] for data in _payloads(steps, "AddToDbTable", "DbJsonString")
                for op in data["sql_operations"] if op.get("enable", True)
                and op["db_information"].get("table_name") == "DhcpSessionRateThresholdTable"
                and op["db_information"].get("columns") == ["ExpectedRate"]]
        return {"ExpectedSessionRate": _one(rows, "DHCP rate threshold")[0][0],
                "ConfiguredBindRateToleranceForResults": columns["BindRateTolerance"]}
    return {"ExpectedSessionCount": columns["ExpectedSessionCount"]}


def _traffic(steps, commands, rate, s):
    run = _one([cmd for cmd in commands if cmd[0]["command_name"] == "GeneratorStartCommand"],
               "DHCP traffic")
    verify([item["command_name"] for item in run],
           ["GeneratorStartCommand", "WaitCommand", "GeneratorStopCommand"], "DHCP traffic order")
    for item in (run[0], run[-1]):
        verify(set(item["handle_property_list"][0]["tag_name_list"]),
               {"ClientPort", "ServerPort"}, "generator ports")
    mixes = [json.loads(e.attrib["MixInfo"]) for e in steps
             if e.tag == _STC + "traffic.CreateTrafficMixCommand"
             and e.get("MixTagName") == "Ipv4TrafficMix"]
    paths = []
    for mix in mixes:
        verify(mix["enable"], True, "DHCP IPv4 traffic")
        expand = mix["table"][0]["postExpandModify"][0]
        verify(expand["enable"], True, "DHCP endpoint binding")
        mapping = expand["streamBlockExpand"]["endpointMapping"]
        paths.append((mapping["srcBindingTagList"], mapping["dstBindingTagList"]))
        if rate:
            verify(mix["loadUnits"], _UNITS[s["TrafficLoadUnit"]], "TrafficLoadUnit")
            verify(Decimal(str(mix["load"])), Decimal(str(s["TrafficLoad"])), "TrafficLoad")
    verify(paths, [([_CLIENT], [_SERVER]), ([_SERVER], [_CLIENT])], "DHCP traffic paths")
    if not rate:
        # DHCPSCALE overrides the traffic template at expansion in each iteration.
        expand = _one([e for e in steps if e.tag == _STC + "traffic.ExpandTrafficMixCommand"
                       and e.get("TrafficMixTagName") == "Ipv4TrafficMix"], "IPv4 traffic load")
        _attrs(expand, {"LoadUnit": s["TrafficLoadUnit"]})
        number_fields(expand, {"Load": s["TrafficLoad"]})
    return run[1]["property_value"]["WaitTime"]


def check_dhcp(root: ET.Element, steps: list[ET.Element], method: str, settings: dict) -> list[str]:
    """Check the selected iterator and the commands it controls, not EpPropertyValue."""
    rate = method == "DHCPRATE"
    dimension = "RequestRate" if rate else "DeviceCount"
    low, high = "Min" + dimension, "Max" + dimension
    step = "BenchmarkStabilityIteratorStepValue"
    iterator = one_step(steps, _STC + "BenchmarkStabilityIteratorCommand")
    _attrs(iterator, {"IterMode": "BINARY", "ValueType": "RANGE"})
    number_fields(iterator, {"MinVal": settings[low], "MaxVal": settings[high],
                             "StepVal": settings[step]})
    loop = _one([e for e in steps if e.tag == _STC + "IterationWhileCommand"
                 and e.get("ExpressionCommand") == iterator.attrib["id"]], "DHCP search loop")
    _attrs(loop, {"EnableApplyVerdict": "TRUE"})
    inside = set(loop.iter())
    body = [e for e in steps if e in inside]
    change = _one([e for e in body if e.tag == _STC + "IteratorConfigPropertyValueCommand"
                   and e.get("PropertyName") == dimension
                   and (not rate or e.get("ClassName") == "Dhcpv4PortConfig")], dimension)
    tags = {t.attrib["id"]: t.get("Name") for t in root.iter("Tag")}
    values = _criteria(steps, rate)
    bound = []
    for mix, port in ((_CLIENT, "ClientPort"), (_SERVER, "ServerPort")):
        create = _one([e for e in steps if e.tag == _STC + "CreateProtocolMixCommand"
                       and e.get("MixTagName") == mix], mix)
        _attrs(create, {"PortGroupTagList": port, "AutoExpandTemplateMix": str(rate).upper()})
        data = json.loads(create.attrib["MixInfo"])
        verify(data["enable"] and data["table"][0]["enable"], True, mix)
        if not rate:
            expand = _one([e for e in body if e.tag == change.get("ClassName")
                           and e.get("TagName") == mix], "DeviceCount expansion")
            _attrs(expand, {"PortGroupTagList": port})
            bound.append(tags[_one(targets(expand, "UserTag"), mix)])
        elif mix == _CLIENT:
            values["DhcpSessionCount"] = data["deviceCount"]
    verify(change.get("TagList", "").split(), ["ClientPort", "ServerPort"] if rate else bound,
           "DHCP iterator targets")
    commands = [[x for x in d["command_list"] if x["enable"]]
                for d in _payloads(body, "ExecuteWithTags", "CmdJsonString")]
    commands = [cmd for cmd in commands if cmd]
    names = [x["command_name"] for cmd in commands for x in cmd]
    verify([x for x in names if x.startswith(("Dhcpv4", "Generator"))],
           ["Dhcpv4StartServerCommand", "Dhcpv4BindCommand", "Dhcpv4BindWaitCommand",
            "GeneratorStartCommand", "GeneratorStopCommand",
            "Dhcpv4ReleaseCommand", "Dhcpv4ReleaseWaitCommand", "Dhcpv4StopServerCommand"],
           "DHCPv4 session sequence")
    if not rate:
        rates = [x["property_value"] for d in _payloads(steps, "ExecuteWithTags", "CmdJsonString")
                 for x in d["command_list"] if x["enable"]
                 and x["command_name"] == _STC + "SetPropertyCommand"
                 and x["property_value"].get("ClassName") == "Dhcpv4PortConfig"
                 and x["property_value"]["PropertyName"] == "RequestRate"]
        fixed = _one(rates, "DHCP fixed request rate")
        verify(fixed["TagList"], ["ClientPort", "ServerPort"], "DHCP fixed rate ports")
        values["DhcpPortRequestRate"] = fixed["Value"]
    verify(settings["EnableDhcpServerEmulation"], True, "EnableDhcpServerEmulation")
    verify(settings["EnableTraffic"], True, "EnableTraffic")
    values["TrafficDuration"] = _traffic(steps, commands, rate, settings)
    for key, value in values.items():
        verify(Decimal(str(value)), Decimal(str(settings[key])), key)
    return [low, high, step, "EnableDhcpServerEmulation", "EnableTraffic",
            "TrafficLoad", "TrafficLoadUnit", *values]
