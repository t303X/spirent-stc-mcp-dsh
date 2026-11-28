"""Basic IPv6 requests exercise covered high-level paths and preserve gaps."""
from __future__ import annotations

import pytest
from stc_orchestrator import mcp_server
from stc_orchestrator.benchmark_plan import FRAME_LOSS, RECIPE
from stc_orchestrator.catalog import default_catalog_dir, load_catalog
from stc_orchestrator.generic_plan import generic_plan, select_generic
from stc_orchestrator.intake import parse_requirement
from stc_orchestrator.intent import IntentError

BASE = {
    "chassis": "192.0.2.10", "ports": ["1/1/1", "1/1/2"],
    "src_mac": "02:00:00:00:00:01", "dst_mac": "02:00:00:00:00:02",
    "duration_sec": 60, "frame_sizes": [128],
}
IPS = {"src_ip": "2001:0db8:0:0::1", "dst_ip": "2001:db8:1::2"}


def _draft(requirement: str):
    return parse_requirement(requirement, load_catalog(default_catalog_dir()))


@pytest.mark.parametrize(("requirement", "extra", "expected"), [
    ("固定流量", {"rate_percent": 25}, "traffic"),
    ("RFC2544 吞吐", {"rate_min": 5, "rate_max": 90}, RECIPE),
])
def test_ipv6_address_fields_route_to_hlt_and_use_fixed_header_fields(requirement, extra, expected):
    draft = _draft(requirement)
    values = {**BASE, **IPS, **extra}
    assert select_generic(draft, values) == expected
    plan, questions = generic_plan(draft, values, expected)
    assert questions == []
    attrs = plan["steps"][0]["args"]["params"]["attrs"]
    assert attrs["l3_protocol"] == "ipv6"
    assert attrs["ipv6_src_addr"] == "2001:db8::1"
    assert attrs["ipv6_dst_addr"] == "2001:db8:1::2"
    assert attrs["ipv6_src_mode"] == attrs["ipv6_dst_mode"] == "fixed"
    assert "ip_src_addr" not in attrs


def test_ipv6_labeled_text_consumes_endpoints_and_asks_only_for_missing_destination():
    draft = _draft("IPv6 固定流量，源 IPv6 [2001:db8:64::1] 128 字节")
    values = {**BASE, "rate_pps": 500}
    assert draft.fields["src_ip"] == "2001:db8:64::1"
    assert draft.fields["frame_sizes"] == [128]
    assert select_generic(draft, values) == "traffic"
    plan, questions = generic_plan(draft, values, "traffic")
    assert plan is None
    assert [question.field for question in questions] == ["dst_ip"]


@pytest.mark.parametrize("requirement", [
    "IPv6 VLAN 100 固定流量", "IPv6 UDP 固定流量", "IPv6 双向固定流量",
    "IPv6 UDP固定流量", "IPv6的TCP固定流量", "IPv6 DSCP10固定流量", "IPv6的PCP3固定流量",
    "IPv6 VLAN100固定流量",
    "IPv6 BGP 邻接加吞吐", "IPv6 吞吐加时延", "IPv6 丢帧率曲线",
    "IPv6/IPv4 双栈吞吐", "IPv6 PPPoX 流量",
])
def test_ipv6_scope_without_supported_path_goes_to_read_only_discovery(requirement):
    assert select_generic(_draft(requirement), {}) == "discover"


@pytest.mark.parametrize(("requirement", "criteria"), [
    ("IPv6 固定流量并测丢帧率，丢帧率不超过1%",
     [{"ref": ["frame_loss_result", "max_loss_pct"], "max": 1.0}]),
    ("IPv6 RFC2544丢帧率，固定流量不超过1%", []),
])
def test_ipv6_requested_loss_measurement_preserves_vendor_route(requirement, criteria):
    draft = _draft(requirement)
    assert select_generic(draft, {}) == FRAME_LOSS
    values = {**BASE, **IPS, "load_points_pct": [25]}
    plan, questions = generic_plan(draft, values, FRAME_LOSS)
    assert not questions
    config = plan["steps"][0]["args"]["params"]
    assert config["settings"]["LoadList"] == [25]
    assert config["attrs"]["l3_protocol"] == "ipv6"
    assert plan["criteria"] == criteria


@pytest.mark.parametrize("recipe", [{}, {"recipe": "traffic"}])
def test_ipv6_fixed_loss_acceptance_is_not_separate_rfc_loss_measurement(recipe):
    draft = _draft("IPv6固定流量，丢包率不超过1%")
    values = {**BASE, **IPS, **recipe, "rate_percent": 25}
    assert select_generic(draft, values) == "traffic"
    plan, questions = generic_plan(draft, values, "traffic")
    assert not questions
    assert plan["criteria"] == [{"ref": ["stream_1_result", "loss_pct"], "max": 1.0}]
    matrix_values = {**BASE, **IPS, **recipe, "load_points_pct": [25],
                     "requirements": {"metrics": ["frame_loss"]}}
    assert select_generic(draft, matrix_values) == ("discover" if recipe else FRAME_LOSS)
    if not recipe:
        plan, questions = generic_plan(draft, matrix_values, FRAME_LOSS)
        assert not questions
        assert plan["criteria"] == [{"ref": ["frame_loss_result", "max_loss_pct"], "max": 1.0}]


@pytest.mark.parametrize("ceiling", ["丢包率少于1%", "frame loss rate < 1%"])
def test_ipv6_strict_loss_ceiling_requires_explicit_inclusive_product_limit(ceiling):
    draft = _draft(f"IPv6 固定流量，{ceiling}")
    values = {**BASE, **IPS, "rate_percent": 25}
    assert select_generic(draft, values) == "traffic"
    plan, questions = generic_plan(draft, values, "traffic")
    assert plan is None and [question.field for question in questions] == ["max_loss_pct"]
    plan, questions = generic_plan(draft, {**values, "max_loss_pct": 0.9}, "traffic")
    assert not questions
    assert plan["criteria"] == [{"ref": ["stream_1_result", "loss_pct"], "max": 0.9}]


def test_ipv6_endpoint_does_not_get_reinterpreted_as_l2_or_native():
    draft = _draft("固定流量")
    with pytest.raises(IntentError, match="地址族"):
        select_generic(draft, {"address_family": "l2", **IPS})
    with pytest.raises(IntentError, match="方法卡不能执行 IPv6"):
        _draft("IPv6 吞吐").to_intent()


def test_normal_methods_tool_lists_vendor_throughput_and_ipv6_scope():
    advertised = mcp_server.stc_orch_list_methods()
    recipes = {item["recipe"]: item for item in advertised["vendor_recipes"]}
    assert "IPv6" in recipes[RECIPE]["ipv6_scope"]
    assert "IPv6" in recipes["traffic"]["ipv6_scope"]


@pytest.mark.parametrize("complete", [True, False])
def test_ask_drops_answered_rfc_frame_default(complete):
    answers = {"frame_sizes": [1000]}
    if complete:
        answers.update(chassis="192.0.2.10", tx_port="1/1/1", rx_ports=["1/1/2"],
                       src_mac="02:00:00:00:00:01", dst_mac="02:00:00:00:00:02")
    response = mcp_server.stc_orch_ask("RFC2544 吞吐", answers)
    assert response["complete"] is complete
    assert all("帧长采用方法卡默认" not in item for item in response["assumptions"])
    assert "帧长采用方法卡默认" not in response["questions_md"]
