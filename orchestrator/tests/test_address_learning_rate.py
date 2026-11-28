"""Compile the learning benchmark without contacting instruments."""
import pytest
from stc_orchestrator.case import CaseError
from stc_orchestrator.learning_rate_plan import (
    RECIPE,
    learning_rate_acceptance,
    learning_rate_plan,
    learning_rate_text_fields,
)

VALUES = {
    "chassis": "192.0.2.10", "test_port": "1/1/1", "learning_port": "1/1/2",
    "monitor_port": "1/1/3", "aging_time_sec": 300, "mac_addr_count": 100,
    "initial_learning_rate_fps": 450, "min_learning_rate_fps": 100,
    "max_learning_rate_fps": 500,
}


def test_named_roles_and_threshold_compile_into_existing_benchmark_lifecycle():
    fields, requirement = learning_rate_text_fields(
        "测地址学习速率，测试口1/1/1，学习口1/1/2，监视口1/1/3，"
        "老化时间300秒，固定MAC地址数100，初始450fps，搜索最低100fps，搜索最高500fps，"
        "要求最低学习速率400帧/秒"
    )
    assert fields == {key: value for key, value in VALUES.items() if key != "chassis"}
    plan, questions = learning_rate_plan({"chassis": VALUES["chassis"], **fields}, requirement)
    assert not questions
    assert plan["recipe"] == RECIPE
    assert plan["learning_rate_fps_min"] == 400
    assert plan["steps"][0]["args"] == {
        "action": "learning_rate_config",
        "params": {"test_port": "1/1/1", "learning_port": "1/1/2", "monitor_port": "1/1/3",
                   "settings": {"AgingTime": 300, "MacAddrCount": 100, "InitialLearningRate": 450,
                                "MinLearningRate": 100, "MaxLearningRate": 500, "NumOfTrials": 1,
                                "FrameSize": 64, "Resolution": 2}},
    }
    assert plan["steps"][-1]["args"]["action"] == "learning_rate_results"


@pytest.mark.parametrize(("fields", "requirement", "code"), [
    ({"mac_addr_count": 30000}, "", "E_INPUT_INVALID"),
    ({"ports": ["1/1/2", "1/1/1", "1/1/3"]}, "", "E_INPUT_INVALID"),
    ({}, "要求学习速率至少 400 个地址/秒", "E_METHOD_GAP"),
    ({}, "要求每秒新增400个地址", "E_METHOD_GAP"),
    ({"acceptance": {"learning_rate_fps_min": 410}}, "学习速率至少400fps", "E_METHOD_CONFLICT"),
])
def test_incompatible_inputs_are_not_rephrased_as_missing(fields, requirement, code):
    with pytest.raises(CaseError) as exc:
        learning_rate_plan({**VALUES, **fields}, requirement)
    assert exc.value.code == code


@pytest.mark.parametrize(("minimum", "passed"), [(100, True), (300, False), (250, None)])
def test_product_fps_requires_measured_evidence(minimum, passed):
    trials = [{"verified_lower": 200, "known_failed_upper": 300}]
    result = {"aging_timing": "verified_iterations", "trials": trials}
    assert learning_rate_acceptance(result, minimum)["passed"] is passed
    if passed is False:
        assert learning_rate_acceptance({"trials": trials}, minimum)["passed"] is None
    summary_only = {"trials": [{"reported_learning_fps": 300, "reported_rate_basis": "configured",
                                "verified_lower": None, "known_failed_upper": None}]}
    assert learning_rate_acceptance(summary_only, minimum)["passed"] is None
