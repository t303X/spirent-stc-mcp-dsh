"""Unit tests for intent, catalog, planner and search (no MCP server needed)."""
from __future__ import annotations

import pytest
from conftest import CATALOG_DIR
from stc_orchestrator.catalog import CatalogError, load_catalog
from stc_orchestrator.intent import IntentError, intent_from_dict
from stc_orchestrator.planner import PlanError, build_plan
from stc_orchestrator.search import BisectionSearch, Trial

FAKE_INTENT = {
    "test_type": "rfc2544.throughput",
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "frame_sizes": [64],
    "duration_sec": 0.2,
    "rate_min": 1,
    "rate_max": 100,
}


def test_catalog_has_supported_and_documentation_only_cards() -> None:
    catalog = load_catalog(CATALOG_DIR)
    assert "rfc2544.throughput" in catalog
    assert "rfc2889.forwarding_rate" in catalog
    assert catalog["rfc2544.throughput"].execution is not None
    assert catalog["rfc2544.throughput"].feasibility == "supported"
    caching = catalog["rfc2889.address_caching_capacity"]
    assert caching.execution is None


def test_plan_refuses_documentation_only_card() -> None:
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({**FAKE_INTENT, "test_type": "rfc2889.address_caching_capacity"})
    with pytest.raises(PlanError, match="不可执行"):
        build_plan(intent, catalog)


def test_plan_fills_defaults_from_method_card() -> None:
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({
        "test_type": "rfc2544.throughput",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
    })
    plan = build_plan(intent, catalog)
    assert plan.rate_key == "rate_pct"
    assert plan.frame_sizes == (64, 128, 256, 512, 1024, 1280, 1518)
    assert plan.duration_sec == 10.0
    assert plan.search_kind == "binary"
    assert len(plan.flows) == len(plan.frame_sizes)


@pytest.mark.parametrize("method_id", [
    "rfc2544.throughput", "rfc2544.latency", "rfc2544.back_to_back",
])
def test_zero_loss_working_point_methods_reject_nonzero_trial_loss(method_id: str) -> None:
    catalog = load_catalog(CATALOG_DIR)
    intent_data = {key: value for key, value in FAKE_INTENT.items()
                   if key not in {"rate_min", "rate_max"}}
    acceptance = {"loss_pct_max": 1.0}
    if method_id == "rfc2544.throughput":
        acceptance["throughput_min_pct"] = 90.0
    intent_data.update(test_type=method_id, acceptance=acceptance)
    intent = intent_from_dict({**intent_data, "loss_threshold_pct": 1.0})
    with pytest.raises(PlanError, match="工作点要求零丢包"):
        build_plan(intent, catalog)

    plan = build_plan(intent_from_dict(intent_data), catalog)
    assert plan.loss_threshold_pct == 0.0
    assert plan.intent.acceptance == acceptance


def test_plan_refuses_unit_switch_without_explicit_bounds() -> None:
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({
        "test_type": "rfc2544.throughput",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
        "rate_key": "rate_fps",
    })
    with pytest.raises(PlanError, match="rate_min"):
        build_plan(intent, catalog)


@pytest.mark.parametrize(
    "patch",
    [
        {"unknown_field": 1},
        {"tx_port": "1/1"},
        {"rx_ports": []},
        {"rx_ports": ["1/1/1"]},
        {"frame_sizes": [32]},
        {"duration_sec": 0},
        {"rate_key": "rate_pps"},
        {"loss_threshold_pct": 101},
        {"rate_min": 100, "rate_max": 10},
    ],
)
def test_intent_rejects_bad_input(patch: dict) -> None:
    with pytest.raises(IntentError):
        intent_from_dict({**FAKE_INTENT, **patch})


def test_bisection_converges_to_zero_loss_floor() -> None:
    # Simulated DUT: passes at or below 70 pct, fails above it.
    search = BisectionSearch(low=1, high=100, tolerance_pct=1.0, max_rounds=12)
    while not search.done:
        rate = search.propose()
        passed = rate <= 70
        search.record(Trial(rate=rate, passed=passed, loss_pct=0.0 if passed else 0.1))
    assert search.best_rate is not None
    assert 69 <= search.best_rate <= 70.5
    assert len(search.trials) <= 12


def test_bisection_stops_immediately_when_max_rate_passes() -> None:
    search = BisectionSearch(low=1, high=100, tolerance_pct=1.0, max_rounds=12)
    rate = search.propose()
    search.record(Trial(rate=rate, passed=True))
    assert search.done
    assert search.best_rate == 100


def test_catalog_rejects_broken_card(tmp_path) -> None:
    bad = tmp_path / "broken.json"
    bad.write_text('{"method_id": "not a method id", "title": "x"}', encoding="utf-8")
    with pytest.raises(CatalogError):
        load_catalog(tmp_path)


def _burst_card(tmp_path, execution_patch: dict) -> None:
    """Write a mutated B2B card into tmp_path and load it."""
    import json

    card = json.loads((CATALOG_DIR / "rfc2544.back_to_back.json").read_text(encoding="utf-8"))
    card["execution"].update(execution_patch)
    (tmp_path / "rfc2544.back_to_back.json").write_text(
        json.dumps(card, ensure_ascii=False), encoding="utf-8")
    load_catalog(tmp_path)


def test_catalog_requires_explicit_burst_bounds(tmp_path) -> None:
    with pytest.raises(CatalogError, match="必须显式给出 burst_min"):
        _burst_card(tmp_path, {"burst_min": None, "burst_max": None})


def test_catalog_burst_requires_binary_search(tmp_path) -> None:
    with pytest.raises(CatalogError, match="只支持 search_kind=binary"):
        _burst_card(tmp_path, {"search_kind": "step_down"})


def test_catalog_burst_rejects_latency_samples(tmp_path) -> None:
    with pytest.raises(CatalogError, match="不支持 latency_samples"):
        _burst_card(tmp_path, {"latency_samples": 5})


def test_bisection_min_span_terminates_on_frame_resolution() -> None:
    search = BisectionSearch(low=1, high=100, tolerance_pct=0.1, max_rounds=12,
                             min_span=5.0)
    rounds = 0
    while not search.done:
        rate = search.propose()
        assert rate is not None
        search.record(Trial(rate=rate, passed=rate <= 20))
        rounds += 1
        assert rounds <= 12
    assert 19 <= search.best_rate <= 21
    assert rounds < 12


def test_intent_accepts_l2_l3_fields_and_normalises_mac() -> None:
    intent = intent_from_dict({**FAKE_INTENT,
                               "src_mac": "11-11-11-11-11-11",
                               "dst_mac": "2222.3333.4444",
                               "vlan_id": 100,
                               "src_ip": "192.0.2.1",
                               "dst_ip": "198.51.100.2",
                               "ip_ttl": 32})
    assert intent.src_mac == "11:11:11:11:11:11"
    assert intent.dst_mac == "22:22:33:33:44:44"
    assert intent.vlan_id == 100
    assert intent.ip_ttl == 32
    assert intent.to_dict()["src_ip"] == "192.0.2.1"


@pytest.mark.parametrize("patch", [
    {"src_ip": "192.0.2.1"},
    {"ip_ttl": 32},
    {"src_ip": "300.0.0.1", "dst_ip": "1.1.1.1"},
    {"vlan_id": 4095},
    {"src_mac": "zz:00:00:00:00:00"},
    {"ip_ttl": 0, "src_ip": "1.1.1.1", "dst_ip": "2.2.2.2"},
])
def test_intent_rejects_bad_l2_l3_fields(patch) -> None:
    with pytest.raises(IntentError):
        intent_from_dict({**FAKE_INTENT, **patch})


def test_planner_flow_template_carries_l2_l3_fields() -> None:
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({**FAKE_INTENT, "vlan_id": 100,
                               "src_ip": "192.0.2.1",
                               "dst_ip": "198.51.100.2", "ip_ttl": 32})
    plan = build_plan(intent, catalog)
    flow = plan.flow_at(64, 50.0)
    assert flow["vlan_id"] == 100
    assert flow["src_ip"] == "192.0.2.1"
    assert flow["ip_ttl"] == 32
    assert flow["rate_pct"] == 50.0


def test_case_renders_l2_l3_parameters() -> None:
    from stc_orchestrator.case import build_case, render_case_md
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({**FAKE_INTENT, "vlan_id": 100,
                               "src_mac": "11:11:11:11:11:11"})
    entry = catalog["rfc2544.throughput"]
    plan = build_plan(intent, catalog)
    text = render_case_md(build_case(intent, entry, plan))
    assert "VLAN ID" in text
    assert "11:11:11:11:11:11" in text


def test_intake_parses_l2_l3_keywords() -> None:
    from stc_orchestrator.intake import parse_requirement
    catalog = load_catalog(CATALOG_DIR)
    draft = parse_requirement(
        "帮我测吞吐，机箱 10.0.0.1，tx 1/1/1，rx 1/1/2，"
        "源MAC 11-11-11-11-11-11，VLAN 100，"
        "源IP 192.0.2.1 目的IP 198.51.100.2，TTL 32", catalog)
    assert draft.fields["src_mac"] == "11:11:11:11:11:11"
    assert draft.fields["vlan_id"] == 100
    assert draft.fields["src_ip"] == "192.0.2.1"
    assert draft.fields["dst_ip"] == "198.51.100.2"
    assert draft.fields["ip_ttl"] == 32


def test_back_to_back_plan_searches_burst_length() -> None:
    intent = {key: value for key, value in FAKE_INTENT.items()
              if key not in ("rate_min", "rate_max")}
    intent["test_type"] = "rfc2544.back_to_back"
    plan = build_plan(intent_from_dict(intent), load_catalog(CATALOG_DIR))
    assert plan.search_variable == "burst"
    assert plan.rate_min == plan.rate_max == 100.0
    assert (plan.burst_min, plan.burst_max) == (1, 1000)
    flow = plan.flow_at(64, plan.rate_min)
    assert flow["rate_pct"] == 100.0
    assert "突发帧数" in plan.summary()


def test_back_to_back_requires_fixed_rate() -> None:
    intent = {**FAKE_INTENT, "test_type": "rfc2544.back_to_back"}
    with pytest.raises(PlanError, match="必须等于"):
        build_plan(intent_from_dict(intent), load_catalog(CATALOG_DIR))


def test_back_to_back_keywords_win_over_throughput_keywords() -> None:
    from stc_orchestrator.intake import parse_requirement
    draft = parse_requirement(
        "背靠背测试，零丢包最大突发帧数，机箱 127.0.0.1，tx 1/1/1，rx 1/1/2，"
        "目的 MAC 00:10:94:00:00:02",
        load_catalog(CATALOG_DIR))
    assert draft.fields["test_type"] == "rfc2544.back_to_back"


def test_explicit_back_to_back_rate_is_honoured() -> None:
    from stc_orchestrator.intake import parse_requirement
    catalog = load_catalog(CATALOG_DIR)
    draft = parse_requirement(
        "背靠背 50%，机箱 127.0.0.1，tx 1/1/1，rx 1/1/2，"
        "目的 MAC 00:10:94:00:00:02", catalog)
    assert draft.fields["rate_min"] == draft.fields["rate_max"] == 50.0
    plan = build_plan(draft.to_intent(), catalog)
    assert plan.rate_min == plan.rate_max == 50.0
    assert (plan.burst_min, plan.burst_max) == (1, 1000)
    assert plan.flow_at(64, plan.rate_min)["rate_pct"] == 50.0


def test_forwarding_rate_rejects_rate_overrides() -> None:
    """The sweep Oload points come from the method card, not from rate_min/rate_max."""
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({
        "test_type": "rfc2889.forwarding_rate",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
        "frame_sizes": [64],
        "duration_sec": 0.2,
        "rate_min": 50.0,
        "rate_max": 50.0,
    })
    with pytest.raises(PlanError, match="不接受 rate_min/rate_max"):
        build_plan(intent, catalog)

