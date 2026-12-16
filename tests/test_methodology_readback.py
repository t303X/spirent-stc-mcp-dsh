"""Check installed sequence mappings in memory, without starting a device or sequence."""

import json

import pytest

from spirent_mcp.benchmark_xml import targets, xml_root
from spirent_mcp.methodology import linked_nodes, package_commands, summarize_verification
from spirent_mcp.methodology_models import PACKAGES
from spirent_mcp.methodology_readback import check_generic


def template(key):
    file = PACKAGES / key / "sequencer.xml"
    if not file.exists():
        pytest.skip("TestCenter 5.18 template unavailable")
    root = xml_root(file)
    return root, list(linked_nodes(root.find("Sequencer")))


def bound_command(root, steps, name):
    (prop,) = [p for p in root.iter("StmExposedProperty") if p.get("EpMetaPropertyName") == name]
    (target,) = targets(prop, "ScriptableExposedProperty")
    return next(s for s in steps if s.get("id") == target)


def test_cloud_cleanup_requires_reference_and_reads_the_command():
    key = "CS_AUTODEPLOY_AGENTS"
    root, main = template(key)
    steps = package_commands(root, key)
    command = bound_command(root, steps, "TearDownMaxWaitTime")
    assert command not in main
    # The bare sequence starts at 60 s. RunMethodologyTest applies the 300 s metadata value.
    command.set("MaxWaitTime", "300")
    params = {"methodology": key, "settings": {"TearDownMaxWaitTime": 300}}
    assert check_generic(root, steps, params)["verified_settings"] == ["TearDownMaxWaitTime"]
    command.set("MaxWaitTime", "301")
    with pytest.raises(ValueError, match="TearDownMaxWaitTime"):
        check_generic(root, steps, params)
    root.find("Sequencer").set("CleanupCommand", "0")
    with pytest.raises(ValueError, match="cleanup"):
        package_commands(root, key)


def test_checks_final_command_even_when_exposed_value_still_matches():
    key = "RFC2544FRAMELOSS"
    root, steps = template(key)
    params = {"methodology": key, "settings": {"TrafficDuration": 60, "FrameSizeList": [64, 128]}}
    wait = bound_command(root, steps, "TrafficDuration")
    frame = bound_command(root, steps, "FrameSizeList")
    wait.set("WaitTime", "60.00")
    frame.set("ValueList", "64 128")
    assert check_generic(root, steps, params)["verified_settings"] == list(params["settings"])
    frame.set("ValueList", "128 64")
    with pytest.raises(ValueError, match="FrameSizeList"):
        check_generic(root, steps, params)
    wait.set("WaitTime", "30")
    with pytest.raises(ValueError, match="TrafficDuration"):
        check_generic(root, steps, params)
    defaults = check_generic(root, steps, {"methodology": key, "settings": {}})
    assert {"FrameSizeList", "TrafficDuration"} <= set(defaults["different_defaults"])


def test_ping_checks_each_row_and_detects_extra_rows():
    key = "PING_TEST"
    root, steps = template(key)
    cmd = bound_command(root, steps, "PingSrcAddrColumn")
    data = json.loads(cmd.attrib["DbJsonString"])
    table = data["sql_operations"][1]["table"]
    second = ["192.0.2.1", "192.0.2.2", "2", "4"]
    table.append([*second, "true"])
    cmd.set("DbJsonString", json.dumps(data))
    params = {"methodology": key, "settings": {"PingConfiguration": [table[0][:4], second]}}
    assert check_generic(root, steps, params)["verified_settings"] == ["PingConfiguration"]
    second[1] = "192.0.2.3"
    with pytest.raises(ValueError, match="PingConfiguration"):
        check_generic(root, steps, params)
    params["settings"]["PingConfiguration"].pop()
    with pytest.raises(ValueError, match="PingConfiguration"):
        check_generic(root, steps, params)


def test_frame_list_must_match_script_and_summary():
    key = "Y1564PERF"
    root, steps = template(key)
    cmd = bound_command(root, steps, "WestFrameSizeListCol")
    data = json.loads(cmd.attrib["DbJsonString"])
    row = data["sql_operations"][1]["table"][0]
    row[12] = "['256', '512']"
    cmd.set("DbJsonString", json.dumps(data))
    params = {"methodology": key, "settings": {"WestFrameSizeList": [256, 512]}}
    assert check_generic(root, steps, params)["verified_settings"] == ["WestFrameSizeList"]
    row[12] = "['512']"
    cmd.set("DbJsonString", json.dumps(data))
    with pytest.raises(ValueError, match="WestFrameSizeList"):
        check_generic(root, steps, params)


@pytest.mark.parametrize(("key", "switch", "version"), [
    ("PPPOXRATE", "EnablePppoxServer", "IPv4"),
    ("PPPOXSCALE", "ServerEnablePppox", "IPv6"),
])
def test_pppoe_server_layers_follow_version_and_server_switch(key, switch, version):
    root, steps = template(key)
    settings = {"IpVersion": version, switch: True}
    params = {"methodology": key, "settings": settings}
    if version == "IPv6":
        # The unexpanded SCALE template has IPv6 interfaces but two 100% weights.
        traffic = bound_command(root, steps, "Ipv4TrafficWeight")
        mix = json.loads(traffic.get("MixInfo"))
        mix["table"][0]["weight"] = "0%"
        traffic.set("MixInfo", json.dumps(mix))
    server = bound_command(root, steps, "ServerEnableIpv4PppIf")
    data = json.loads(server.get("MixInfo"))
    stack = data["table"][0]["modifyList"][0]["operationList"][0]["buildStack"]["stack"]
    branches = stack[5]["stackSplit"]
    # The server switch alone turns on all PPP layers, even for a single IP version.
    with pytest.raises(ValueError, match="IpVersion"):
        check_generic(root, steps, params)
    for ppp, ip in branches:
        ppp["useIf"] = ip["useIf"]
    server.set("MixInfo", json.dumps(data))
    assert check_generic(root, steps, params)["verified_settings"] == list(settings)
    settings[switch] = False
    with pytest.raises(ValueError, match="parameter mismatch"):
        check_generic(root, steps, params)


@pytest.mark.parametrize("key", ["RFC2889BROADCASTFORWARDING", "RFC2889BROADCASTLATENCY"])
def test_no_learning_requires_disabled_command_and_both_switches_off(key):
    root, steps = template(key)
    params = {"methodology": key, "settings": {"L2LearningMode": False}}
    seq = root.find("Sequencer")
    node = bound_command(root, seq.iter(), "StartL2Learning")
    data = json.loads(node.get("CmdJsonString"))
    start, stop = data["command_list"]
    for item in (start, stop):
        with pytest.raises(ValueError, match="L2LearningMode"):
            check_generic(root, steps, params)
        item["enable"] = False
        node.set("CmdJsonString", json.dumps(data))
    assert check_generic(root, steps, params)["verified_settings"] == ["L2LearningMode"]
    assert "L2LearningMode" not in check_generic(
        root, steps, {"methodology": key, "settings": {}}
    )["different_defaults"]
    params["settings"]["L2LearningMode"] = True
    with pytest.raises(ValueError, match="L2LearningMode"):
        check_generic(root, steps, params)
    params["settings"]["L2LearningMode"] = False
    stop["command_name"] = "GeneratorStopCommand"
    node.set("CmdJsonString", json.dumps(data))
    with pytest.raises(ValueError, match="L2LearningMode"):
        check_generic(root, steps, params)
    stop["command_name"] = "L2LearningStopCommand"
    node.set("CmdJsonString", json.dumps(data))
    seq.set("DisabledCommandList", "")
    with pytest.raises(ValueError, match="L2LearningMode"):
        check_generic(root, steps, params)


def test_rejects_unexpected_sequence_and_methodology():
    key = "RFC2889BROADCASTLATENCY"
    root, steps = template(key)
    params = {"methodology": key, "settings": {}}
    with pytest.raises(ValueError, match="Active command sequence"):
        check_generic(root, steps[:-1], params)
    next(root.iter("StmExposedConfig")).set("MethodologyKey", "RFC2889BROADCASTFORWARDING")
    with pytest.raises(ValueError, match="methodology template"):
        check_generic(root, steps, params)


def test_unspecialized_parent_cannot_confirm_ospf():
    root, steps = template("RTRSCALE")
    with pytest.raises(ValueError, match="parent override"):
        check_generic(root, steps, {"methodology": "RTRSCALEOSPFV2", "settings": {}})


@pytest.mark.parametrize(("detail", "expected"), [
    ({"verified_default_count": 2}, "verified"),
    ({"unverified_settings": ["Duration"]}, "partial"),
    ({"unverified_defaults": ["Learning"]}, "partial"),
    ({"different_defaults": ["IpVersion"], "unverified_settings": ["Duration"]}, "mismatch"),
    ({"xml_fields_verified": False}, "partial"),
])
def test_methodology_verification_respects_unverified_and_conflicting_fields(detail, expected):
    result = {"xml_fields_verified": True, **detail}
    summarize_verification(result)
    assert result["xml_verification"] == expected
    assert result["xml_fields_verified"] is (expected == "verified")
