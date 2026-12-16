"""Check installed sequence mappings in memory, without starting a device or sequence."""

import json

import pytest

from spirent_mcp.benchmark_xml import targets, xml_root
from spirent_mcp.methodology import linked_nodes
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


def test_inactive_learning_destinations_are_unverified():
    key = "RFC2889BROADCASTLATENCY"
    root, steps = template(key)
    params = {"methodology": key, "settings": {"L2LearningMode": False}}
    report = check_generic(root, steps, params)
    assert not report["verified_settings"]
    assert report["unverified_settings"] == ["L2LearningMode"]
    with pytest.raises(ValueError, match="Active command sequence"):
        check_generic(root, steps[:-1], params)
    next(root.iter("StmExposedConfig")).set("MethodologyKey", "RFC2889BROADCASTFORWARDING")
    with pytest.raises(ValueError, match="methodology template"):
        check_generic(root, steps, params)


def test_unspecialized_parent_cannot_confirm_ospf():
    root, steps = template("RTRSCALE")
    with pytest.raises(ValueError, match="parent override"):
        check_generic(root, steps, {"methodology": "RTRSCALEOSPFV2", "settings": {}})
