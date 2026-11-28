"""Vendor load matrices route through the normal planner and preserve method scope."""
from __future__ import annotations

import pytest
from stc_orchestrator.benchmark_plan import FRAME_LOSS, LATENCY
from stc_orchestrator.case import CaseError
from stc_orchestrator.catalog import default_catalog_dir, load_catalog
from stc_orchestrator.generic_plan import generic_plan, select_generic
from stc_orchestrator.intake import parse_requirement

BASE = {
    "chassis": "192.0.2.10", "ports": ["1/1/1", "1/1/2"],
    "src_mac": "02:00:00:00:00:01", "dst_mac": "02:00:00:00:00:02",
    "duration_sec": 60, "frame_sizes": [128, 512], "load_points_pct": [30, 70],
    "num_trials": 2,
}


def _draft(text: str):
    return parse_requirement(text, load_catalog(default_catalog_dir()))


@pytest.mark.parametrize(("text", "recipe", "result"), [
    ("测丢帧率", FRAME_LOSS, "frame_loss_result"),
    ("测时延", LATENCY, "latency_result"),
])
def test_native_card_default_and_vendor_matrix_only_with_input(text, recipe, result):
    draft = _draft(text)
    assert select_generic(draft, {}) == ""
    assert select_generic(draft, BASE) == recipe
    values = {**BASE, "acceptance": {"loss_pct_max": 1}}
    if recipe == LATENCY:
        values["latency_type"] = "fifo"
        values["acceptance"]["latency_avg_us_max"] = 20
    plan, questions = generic_plan(draft, values, recipe)
    assert not questions
    config = plan["steps"][0]["args"]["params"]
    assert config["settings"]["LoadList"] == [30, 70]
    assert config["settings"]["NumOfTrials"] == 2
    assert config["attrs"]["rate_percent"] == 30
    assert config["settings"].get("LatencyType") == ("FIFO" if recipe == LATENCY else None)
    assert plan["result_ids"] == [result]
    assert plan["criteria"][0] == {"ref": [result, "max_loss_pct"], "max": 1}
    if recipe == LATENCY:
        assert plan["criteria"][1] == {"ref": [result, "latency_avg_us"], "max": 20}


@pytest.mark.parametrize(("text", "expected"), [
    ("测 IPv6 丢帧率", FRAME_LOSS), ("测 IPv6 时延", LATENCY),
    ("测 IPv6 丢帧率曲线", "discover"), ("测 IPv6 吞吐下标记帧时延", "discover"),
])
def test_ipv6_matrix_does_not_adopt_standard_only_procedure(text, expected):
    answers = {**BASE, "src_ip": "2001:db8::1", "dst_ip": "2001:db8::2"}
    assert select_generic(_draft(text), answers) == expected


@pytest.mark.parametrize(("recipe", "metric"), [(FRAME_LOSS, "frame_loss"), (LATENCY, "latency")])
def test_explicit_compatible_metric_is_consumed(recipe, metric):
    draft = _draft("测交换机")
    values = {**BASE, "recipe": recipe, "metric": metric}
    assert select_generic(draft, values) == recipe
    plan, questions = generic_plan(draft, values, recipe)
    assert plan and not questions


@pytest.mark.parametrize(("metric", "recipe"), [("丢帧率", FRAME_LOSS), ("时延", LATENCY)])
def test_natural_language_matrix_does_not_absorb_product_loss_ceiling(metric, recipe):
    draft = _draft(f"测{metric}，负载10%、50%、90%，丢帧率不超过1%，每点60秒")
    values = {key: value for key, value in BASE.items() if key != "load_points_pct"}
    assert select_generic(draft, values) == recipe
    plan, questions = generic_plan(draft, values, recipe)
    assert not questions
    assert plan["steps"][0]["args"]["params"]["settings"]["LoadList"] == [10, 50, 90]
    assert plan["criteria"][0]["max"] == 1


@pytest.mark.parametrize(("sweep", "expected"), [
    ("从10%到90%，每步10%", [10, 20, 30, 40, 50, 60, 70, 80, 90]),
    ("从0.7%到0.1%，步长0.2%", [0.7, 0.5, 0.3, 0.1]),
])
def test_exact_natural_load_range_preserves_order_and_excludes_loss_ceiling(sweep, expected):
    draft = _draft(f"用厂商 RFC2544 序列测丢帧率，负载{sweep}，丢帧率不超过1%，每点60秒")
    values = {key: value for key, value in BASE.items() if key != "load_points_pct"}
    assert select_generic(draft, values) == FRAME_LOSS
    plan, questions = generic_plan(draft, values, FRAME_LOSS)
    assert not questions
    assert plan["steps"][0]["args"]["params"]["settings"]["LoadList"] == expected
    assert plan["criteria"][0]["max"] == 1


@pytest.mark.parametrize("sweep", ["10%到90%", "10%到90%每步30%"])
def test_inexact_natural_range_requires_points_and_explicit_list_overrides_draft(sweep):
    draft = _draft(f"用厂商 RFC2544 序列测丢帧率，负载{sweep}，每点60秒")
    values = {key: value for key, value in BASE.items() if key != "load_points_pct"}
    assert select_generic(draft, values) == FRAME_LOSS
    plan, questions = generic_plan(draft, values, FRAME_LOSS)
    assert plan is None and [item.field for item in questions] == ["load_points_pct"]
    points = [10, 20, 30, 40, 50, 60, 70, 80, 90]
    plan, questions = generic_plan(draft, {**values, "load_points_pct": points}, FRAME_LOSS)
    assert not questions
    assert plan["steps"][0]["args"]["params"]["settings"]["LoadList"] == points
    with pytest.raises(CaseError, match="不一致"):
        generic_plan(draft, {**values, "load_points_pct": points, "rate_min": 15}, FRAME_LOSS)
