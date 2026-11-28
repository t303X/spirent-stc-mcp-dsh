"""Prepared address caching inputs and independent capacity acceptance."""
from __future__ import annotations

import pytest
from stc_orchestrator import mcp_server
from stc_orchestrator.caching_plan import METHOD, RECIPE, caching_acceptance

ANSWERS = {
    "chassis": "192.0.2.1", "test_port": "1/1/1", "learning_port": "1/1/2",
    "monitor_port": "1/1/3", "aging_time_sec": 30, "learning_rate_fps": 50,
    "initial_addresses": 50, "min_addresses": 10, "max_addresses": 100,
    "acceptance": {"address_capacity_min": 70},
}


def test_partial_method_prepares_fixed_three_role_vendor_plan(tmp_path):
    response = mcp_server.stc_orch_prepare(
        "测 RFC2889 地址缓存容量", {**ANSWERS, "test_type": METHOD}, str(tmp_path))
    assert response["ok"], response
    plan = response["case"]["execution"]
    assert plan["recipe"] == RECIPE
    assert plan["ports"] == ["1/1/1", "1/1/2", "1/1/3"]
    assert plan["address_capacity_min"] == 70
    setup = plan["steps"][0]["args"]["params"]
    assert setup["settings"]["InitialNumAddrs"] == 50
    assert setup["monitor_port"] == "1/1/3"
    assert plan["steps"][-1]["args"]["params"] == {}
    assert "02:00:00:00:00:01" in response["case_md"]


@pytest.mark.parametrize("changes", [
    {"monitor_port": "1/1/1"}, {"aging_time_sec": 1},
    {"frame_sizes": [64, 128]}, {"rate_pps": 1000}, {"vlan_id": 3},
    {"ports": ["1/1/2", "1/1/1", "1/1/3"]},
])
def test_known_unsupported_or_invalid_caching_inputs_fail_without_repeat_questions(
        tmp_path, changes):
    response = mcp_server.stc_orch_prepare("测地址缓存容量", {**ANSWERS, **changes}, str(tmp_path))
    assert not response["ok"]
    assert response["error"]["code"] in {"E_INPUT_INVALID", "E_METHOD_GAP"}
    assert not response.get("questions")


@pytest.mark.parametrize("lower,upper,minimum,expected", [
    (70, 72, 70, True), (70, 72, 71, None), (70, 72, 72, False),
    (100, None, 101, None), (100, None, 99, True), (None, 10, 10, False),
])
def test_product_threshold_compares_with_proven_capacity_bounds(lower, upper, minimum, expected):
    measurement = {"trials": [{"verified_lower": lower, "known_failed_upper": upper}]}
    assert caching_acceptance(measurement, minimum)["passed"] is expected


def test_existing_port_list_only_asks_for_roles_not_supplied_settings():
    supplied = {key: value for key, value in ANSWERS.items() if not key.endswith("_port")}
    result = mcp_server.stc_orch_ask(
        "测地址缓存容量", {**supplied, "ports": ["1/1/1", "1/1/2", "1/1/3"]})
    assert result["recipe"] == RECIPE
    assert {item["field"] for item in result["questions"]} == {
        "test_port", "learning_port", "monitor_port",
    }


@pytest.mark.parametrize("wording", ["容量至少 70 个地址", "最低容量70个地址"])
def test_minimum_capacity_in_requirement_is_evaluated_or_asked(tmp_path, wording):
    supplied = {key: value for key, value in ANSWERS.items() if key != "acceptance"}
    prepared = mcp_server.stc_orch_prepare(
        f"测地址缓存容量，要求{wording}", supplied, str(tmp_path))
    assert prepared["ok"], prepared
    assert prepared["case"]["execution"]["address_capacity_min"] == 70
    missing = mcp_server.stc_orch_ask("测地址缓存容量，要求容量达到最低门槛", supplied)
    assert {item["field"] for item in missing["questions"]} == {"acceptance"}
