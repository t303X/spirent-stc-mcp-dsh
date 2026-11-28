"""Exercise course design and existing fixed traffic through the public MCP tools."""

import pytest
from stc_orchestrator.mcp_server import stc_orch_ask, stc_orch_prepare


@pytest.mark.parametrize(("requirement", "scenario", "evidence"), [
    ("交换机 MAC 地址学习功能测试", "mac_learning", "泛洪观察口"),
    ("以太网交换机转发功能（1对1/多对多/fully mesh）", "mixed_forwarding", "N×(N−1)"),
    ("OSPF 路由仿真测试", "ospf_simulation", "单邻居"),
    ("OSPF 路由表容量（FIB）", "ospf_fib", "DUT 权威的实际 FIB"),
    ("OSPF 路由收敛时间", "ospf_convergence", "数据面恢复耗时"),
    ("OSPF 路由震荡", "ospf_flap", "撤销与恢复"),
])
def test_course_design_is_saved(tmp_path, requirement, scenario, evidence):
    asked = stc_orch_ask(requirement)
    brief = asked["custom_method"]
    assert brief["scenario"] == scenario
    assert brief["design_questions"]
    assert set(brief["simulated_examples"]) == {"pass", "fail", "insufficient"}
    assert "prepare" in asked["next"]
    planned = stc_orch_prepare(requirement, out_dir=str(tmp_path))
    assert not planned["complete"]
    assert planned["case"]["custom_method"] == brief
    assert planned["case"].get("execution") is None
    assert evidence in planned["case_md"]
    assert "仅为设计示例" in planned["case_md"]


def test_existing_ospfv2_adjacency_stays_executable():
    assert stc_orch_ask("OSPFv2 IPv4 单邻居建邻")["recipe"] == "ospf"


@pytest.mark.parametrize(("requirement", "recipe"), [
    ("看看交换机能不能学会 MAC 地址", "discover"),
    ("看看交换机能学多少个 MAC 地址", "vendor_rfc2889_address_caching_capacity"),
    ("测一下 MAC 表容量", "vendor_rfc2889_address_caching_capacity"),
    ("测一下 MAC 地址学习速率", "vendor_rfc2889_address_learning_rate"),
])
def test_colloquial_mac_learning_keeps_distinct_objectives(requirement, recipe):
    asked = stc_orch_ask(requirement)
    assert asked["ok"] and not asked["complete"] and asked["recipe"] == recipe, asked
    if recipe == "discover":
        assert asked["custom_method"]["scenario"] == "mac_learning"
    else:
        assert "monitor_port" in {item["field"] for item in asked["questions"]}


@pytest.mark.parametrize(("metric", "recipe"), [
    ("mac_learning_function", "discover"),
    ("address_caching_capacity", "vendor_rfc2889_address_caching_capacity"),
    ("address_learning_rate", "vendor_rfc2889_address_learning_rate"),
])
def test_bare_mac_learning_one_question_then_reuses_existing_route(metric, recipe, tmp_path):
    requirement = "测测交换机 MAC 学习"
    asked = stc_orch_ask(requirement)
    assert asked["ok"] and not asked["complete"] and asked["route"] == "clarify", asked
    assert [item["field"] for item in asked["questions"]] == ["metric"]
    assert asked["questions"][0]["options"] == (
        "mac_learning_function", "address_caching_capacity", "address_learning_rate")
    assert all(term in asked["user_message"] for term in ("目标口转发", "地址表容量", "学习速率"))

    for answers in ({"metric": metric}, {"requirements": {"metrics": [metric]}}):
        followed = stc_orch_ask(requirement, answers)
        assert followed["ok"] and not followed["complete"], followed
        assert followed["recipe"] == recipe
        assert followed["requirement"] == requirement
        assert "metric" not in {item["field"] for item in followed["questions"]}
        if recipe == "discover":
            prepared = stc_orch_prepare(requirement, answers, str(tmp_path))
            assert followed["custom_method"]["scenario"] == "mac_learning"
            assert prepared["case"]["custom_method"] == followed["custom_method"]
        else:
            assert "monitor_port" in {item["field"] for item in followed["questions"]}


def test_explicit_mac_function_is_not_replaced_by_capacity_answer():
    asked = stc_orch_ask("交换机 MAC 地址学习功能测试", {"metric": "address_caching_capacity"})
    assert asked["error"]["code"] == "E_METHOD_CONFLICT"


def test_fixed_ip_forwarding_preserves_gateway_and_expected_rx(tmp_path):
    requirement = "IP 转发功能测试"
    asked = stc_orch_ask(requirement)
    assert asked["recipe"] == "traffic"
    assert {"address_family", "src_ip", "dst_ip", "ports"} <= {
        q["field"] for q in asked["questions"]
    }
    assert "网关" in next(q["question"] for q in asked["questions"] if q["field"] == "dst_mac")
    answers = {
        "chassis": "192.0.2.15", "ports": ["1/1/1", "1/1/2"], "src_ip": "192.0.2.2",
        "dst_ip": "198.51.100.2", "src_mac": "02:00:00:00:00:01",
        "dst_mac": "02:00:00:00:01:01", "duration_sec": 10, "frame_size": 128,
        "max_loss_pct": 0, "rate_pps": 1000,
    }
    planned = stc_orch_prepare(requirement, answers, out_dir=str(tmp_path))
    assert planned["ok"], planned
    execution = planned["case"]["execution"]
    stream = execution["steps"][0]["args"]["params"]
    assert (stream["tx"], stream["rx"]) == tuple(answers["ports"])
    assert stream["attrs"]["l3_protocol"] == "ipv4"
    for field, value in (("ip_src_addr", "src_ip"), ("ip_dst_addr", "dst_ip"),
                         ("mac_dst", "dst_mac")):
        assert stream["attrs"][field] == answers[value]
    result = next(step for step in execution["steps"] if step["id"] == "stream_1_result")
    assert result["args"]["params"]["rx"] == stream["rx"]
    assert stc_orch_ask("IP 转发功能测试，要求出口逐包 TTL")["custom_method"]["scenario"] == (
        "ip_forwarding")


@pytest.mark.parametrize(("requirement", "answers", "increase"), [
    ("IP 丢包率测试（超吞吐量 x%）", None, None),
    ("IP 丢包率测试（超吞吐量 x%）", {"relative_load_increase_pct": 8.5}, 8.5),
    ("以实测吞吐量的 110% 发送 IPv4 流量并测丢包率", None, 10),
])
def test_relative_load_two_stage_draft(tmp_path, requirement, answers, increase):
    asked = stc_orch_ask(requirement, answers)
    planned = stc_orch_prepare(requirement, answers, out_dir=str(tmp_path))
    brief = asked["custom_method"]
    assert brief["status"] == "DESIGN_REQUIRED"
    assert brief["relative_load_increase_pct"] == increase
    assert ("请问" in asked["next"]) is (increase is None)
    assert planned["case"]["custom_method"] == brief
    assert "execution" not in planned["case"]
    for evidence in ("TP_fps × (1 + x/100)", "8 × (L + 20)", "实际发送时长", "STOPPED", "未完成"):
        assert evidence in planned["case_md"]


def test_relative_load_conflicting_percent():
    asked = stc_orch_ask("以实测吞吐量的 110% 发送 IPv4 流量并测丢包率",
                         {"relative_load_increase_pct": 15})
    assert asked["error"]["code"] == "E_INPUT_INVALID"


@pytest.mark.parametrize("requirement", [
    "看下 OSPF 大概能装几条路由，我关心设备真正能往哪儿转。",
    "用 OSPF 看下能装几个前缀",
])
def test_colloquial_ospf_capacity_asks_for_installed_and_reachable_scope(requirement):
    asked = stc_orch_ask(requirement)
    brief = asked["custom_method"]
    assert asked["recipe"] == "discover"
    assert brief["scenario"] == "ospf_fib"
    assert all(term in brief["design_questions"][0] for term in ("RIB", "FIB", "可达", "出口"))
    assert "OSPFv2（IPv4）" in brief["design_questions"][1]
    assert "OSPFv3" in brief["design_questions"][1]
    assert any("不能外推总可转发容量" in item for item in brief["topology_and_evidence"])
