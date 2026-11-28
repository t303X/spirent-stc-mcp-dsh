"""Public mesh routing, scope and deterministic benchmark inputs."""
from __future__ import annotations

import pytest
from stc_orchestrator import mcp_server
from stc_orchestrator.caching_plan import RECIPE as CACHING_RECIPE
from stc_orchestrator.forwarding_plan import RECIPE
from stc_orchestrator.learning_rate_plan import RECIPE as LEARNING_RECIPE

PORTS = ["1/1/1", "1/1/2", "1/1/3"]
BASE = {"chassis": "192.0.2.10", "ports": PORTS, "frame_sizes": [64, 512], "num_trials": 2}


def test_prepare_mesh_routes_and_builds_scoped_matrix(tmp_path):
    result = mcp_server.stc_orch_prepare(
        "测全互联转发速率，负载10%、50%、90%，丢帧率不超过1%，每点60秒",
        {**BASE, "acceptance": {"aggregate_sample_peak_fps_min": 20000}}, str(tmp_path))
    assert result["ok"], result
    plan = result["case"]["execution"]
    assert plan["recipe"] == RECIPE
    config = plan["steps"][0]["args"]["params"]
    assert config["ports"] == PORTS
    assert config["settings"] == {"FrameSizeList": [64, 512], "LoadList": [10, 50, 90],
                                  "NumOfTrials": 2, "Duration": 60, "BurstSizeList": [1]}
    assert len(set(config["mac_addresses"].values())) == 3
    assert plan["criteria"] == [
        {"ref": ["forwarding_result", "min_aggregate_sample_peak_fps"], "min": 20000},
        {"ref": ["forwarding_result", "max_loss_pct"], "max": 1},
    ]
    assert "聚合样本峰值以每个帧长和试次分别取峰值" in result["case_md"]
    assert plan["stop_checks"]["start_benchmark"] == ["sequencer_idle", "generators_stopped"]


@pytest.mark.parametrize(("text", "answers", "question"), [
    ("测全互联最大转发速率", BASE, "metric"),
    ("测全互联转发速率，转发速率至少10000fps，负载20%", BASE, "acceptance"),
    ("测全互联转发速率，聚合样本峰值至少10000fps", BASE, "load_points_pct"),
    ("测全互联转发速率，负载从10%到90%", BASE, "load_points_pct"),
])
def test_only_unresolved_forwarding_choices_are_asked(text, answers, question):
    result = mcp_server.stc_orch_ask(text, answers)
    assert question in {item["field"] for item in result["questions"]}


@pytest.mark.parametrize(("text", "extra"), [
    ("测全互联 RFC2889 MFR", {}),
    ("测全互联转发速率并测时延", {"recipe": RECIPE}),
    ("测成对转发速率", {"recipe": RECIPE}),
    ("测全互联转发速率", {"recipe": RECIPE, "metric": "frmol"}),
])
def test_strict_or_other_topology_must_not_be_lowered_to_mesh_samples(text, extra):
    result = mcp_server.stc_orch_ask(text, {**BASE, **extra})
    assert result["error"]["code"] in {"E_METHOD_GAP", "E_METHOD_CONFLICT"}


def test_strict_loss_clarification_converges_with_a_compatible_answer(tmp_path):
    requirement = "测全互联转发速率，负载20%，丢帧率少于1%"
    partial = mcp_server.stc_orch_ask(
        requirement, {**BASE, "acceptance": {"aggregate_sample_peak_fps_min": 100}})
    assert {item["field"] for item in partial["questions"]} == {"acceptance"}
    passed = mcp_server.stc_orch_prepare(
        requirement, {**BASE, "acceptance": {"loss_pct_max": 0.9}}, str(tmp_path))
    assert passed["ok"], passed
    assert passed["case"]["execution"]["criteria"] == [
        {"ref": ["forwarding_result", "max_loss_pct"], "max": 0.9},
    ]
    conflicting = mcp_server.stc_orch_ask(
        requirement, {**BASE, "acceptance": {"loss_pct_max": 1}})
    assert conflicting["error"]["code"] == "E_METHOD_CONFLICT"


@pytest.mark.parametrize("acceptance", [{}, {"aggregate_sample_peak_fps_min": 20000}])
def test_natural_loss_threshold_is_range_checked_after_merging_answers(tmp_path, acceptance):
    result = mcp_server.stc_orch_prepare(
        "测全互联转发速率，负载20%，丢帧率不超过200%",
        {**BASE, "acceptance": acceptance}, str(tmp_path))
    assert result["error"]["code"] == "E_INPUT_INVALID"


@pytest.mark.parametrize(("wording", "clarification"), [
    ("转发速率", {}), ("最大转发速率", {"metric": "forwarding_rate_curve"}),
])
def test_natural_zero_loss_remains_a_product_criterion_with_peak_answer(
        tmp_path, wording, clarification):
    requirement = f"测全互联{wording}，负载20%，要求零丢包"
    if clarification:
        asked = mcp_server.stc_orch_ask(requirement, BASE)
        assert clarification["metric"] in asked["questions"][0]["options"]
    result = mcp_server.stc_orch_prepare(
        requirement, {**BASE, **clarification,
                      "acceptance": {"aggregate_sample_peak_fps_min": 10000}},
        str(tmp_path))
    assert result["ok"], result
    assert result["case"]["execution"]["criteria"] == [
        {"ref": ["forwarding_result", "min_aggregate_sample_peak_fps"], "min": 10000},
        {"ref": ["forwarding_result", "max_loss_pct"], "max": 0},
    ]
    conflict = mcp_server.stc_orch_ask(
        requirement, {**BASE, **clarification, "acceptance": {"loss_pct_max": 0.5}})
    assert conflict["error"]["code"] == "E_METHOD_CONFLICT"


def test_full_mesh_wording_does_not_imply_full_rfc_conformance(tmp_path):
    result = mcp_server.stc_orch_prepare(
        "measure full mesh forwarding rate at 20%", BASE, str(tmp_path))
    assert result["ok"], result
    assert result["case"]["execution"]["recipe"] == RECIPE
    strict = mcp_server.stc_orch_ask("strict RFC 2889 full mesh forwarding rate at 20%", BASE)
    assert strict["error"]["code"] == "E_METHOD_GAP"


@pytest.mark.parametrize("text", ["测全互联转发速率，负载20%", "测转发速率，负载20%"])
def test_forwarding_preview_uses_the_explicit_load_instead_of_old_card_defaults(tmp_path, text):
    answers = {**BASE, "recipe": RECIPE}
    asked = mcp_server.stc_orch_ask(text, answers)
    assert asked["complete"], asked
    assert all("需求中的速率不直接采用" not in item for item in asked["assumptions"])
    prepared = mcp_server.stc_orch_prepare(text, answers, str(tmp_path))
    assert prepared["ok"], prepared
    assert '"LoadList": [20.0]' in prepared["case_md"]


def test_ambiguous_mesh_maximum_offers_measurable_curve_and_keeps_mfr_distinct(tmp_path):
    text = "测全互联最大转发速率，负载20%"
    choice = mcp_server.stc_orch_ask(text, BASE)["questions"][0]
    assert {"forwarding_rate_curve", "throughput", "frmol", "mfr"} == set(choice["options"])
    assert "尚缺" in choice["why"]
    result = mcp_server.stc_orch_prepare(
        text, {**BASE, "metric": "forwarding_rate_curve"}, str(tmp_path))
    assert result["ok"], result
    assert result["case"]["execution"]["recipe"] == RECIPE
    strict = mcp_server.stc_orch_ask(text, {**BASE, "metric": "mfr"})
    assert strict["error"]["code"] == "E_METHOD_GAP"


@pytest.mark.parametrize(("frame_text", "frame_size"), [("", 64), ("帧长128字节，", 128)])
def test_learning_is_advertised_and_enters_vendor_plan_without_changing_caching(
        tmp_path, frame_text, frame_size):
    methods = mcp_server.stc_orch_list_methods()
    assert {recipe["recipe"] for recipe in methods["vendor_recipes"]} >= {LEARNING_RECIPE, RECIPE}
    requirement = (
        "测地址学习速率，测试口1/1/1，学习口1/1/2，监视口1/1/3，"
        f"老化时间300秒，固定MAC地址数100，{frame_text}"
        "初始 128 fps，搜索最低 64 fps，搜索最高 512 fps，要求最低学习速率 256 fps")
    answers = {"chassis": BASE["chassis"]}
    asked = mcp_server.stc_orch_ask(requirement, answers)
    assert asked["complete"], asked
    learning = mcp_server.stc_orch_prepare(requirement, answers, str(tmp_path))
    assert learning["ok"], learning
    execution = learning["case"]["execution"]
    assert execution["recipe"] == LEARNING_RECIPE
    settings = execution["steps"][0]["args"]["params"]["settings"]
    assert (settings["FrameSize"], settings["InitialLearningRate"]) == (frame_size, 128)
    assert "256 fps" in learning["case_md"]
    caching = mcp_server.stc_orch_ask("测地址缓存容量，学习速率1000fps", {})
    assert caching["recipe"] == CACHING_RECIPE
