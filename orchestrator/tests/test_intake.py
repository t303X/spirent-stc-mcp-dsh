"""Unit tests for requirement intake: questions, answers and honest refusals."""
from __future__ import annotations

import pytest
from conftest import CATALOG_DIR
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.intake import (
    _normalise_metric,
    parse_requirement,
    render_questions_md,
    requirement_scope,
)
from stc_orchestrator.intent import IntentError


def _catalog():
    return load_catalog(CATALOG_DIR)


def test_vague_requirement_asks_for_chassis_and_ports() -> None:
    draft = parse_requirement("帮我测一下交换机的最大转发速率", _catalog())
    assert "test_type" not in draft.fields
    metric_question = next(item for item in draft.questions
                           if item.field == "metric")
    assert {"throughput", "frmol", "mfr"} <= set(metric_question.options)
    asked = {item.field for item in draft.questions}
    assert {"metric", "chassis", "tx_port", "rx_ports", "dst_mac"} <= asked
    assert draft.complete is False
    with pytest.raises(IntentError):
        draft.to_intent()
    intent = draft.to_intent({
        "metric": "throughput", "chassis": "127.0.0.1",
        "tx_port": "1/1/1", "rx_ports": ["1/1/2"],
        "dst_mac": "00:10:94:00:00:02",
    })
    assert intent.test_type == "rfc2544.throughput"
    assert "指标口径" in intent.notes


def test_unlabelled_ports_ask_for_orientation() -> None:
    """Two ports without tx/rx keywords keep their order but ask for a check."""
    draft = parse_requirement(
        "吞吐测试，机箱 127.0.0.1，1/1/1 1/1/2，目的 MAC 00:10:94:00:00:02",
        _catalog())
    assert draft.fields["tx_port"] == "1/1/1"
    assert draft.fields["rx_ports"] == ["1/1/2"]
    question = next(item for item in draft.questions
                    if item.field == "port_orientation")
    assert len(question.options) == 2
    assert draft.complete is False


def test_answering_port_orientation_swaps_and_completes() -> None:
    """The orientation answer must clear its own question and swap tx/rx."""
    draft = parse_requirement(
        "吞吐测试，机箱 127.0.0.1，1/1/1 1/1/2，目的 MAC 00:10:94:00:00:02",
        _catalog())
    intent = draft.to_intent({"port_orientation": "第二个端口是发送口"})
    assert intent.tx_port == "1/1/2"
    assert intent.rx_ports == ("1/1/1",)


def test_clear_requirement_builds_intent_with_card_defaults() -> None:
    draft = parse_requirement(
        "用 Spirent TestCenter 做 RFC2544 吞吐测试，机箱 127.0.0.1，"
        "tx 1/1/1，rx 1/1/2，帧长 64/512 字节，每轮 0.3 秒，"
        "目的 MAC 00:10:94:00:00:02。",
        _catalog(),
    )
    assert draft.complete is True
    intent = draft.to_intent()
    assert intent.test_type == "rfc2544.throughput"
    assert intent.chassis == "127.0.0.1"
    assert intent.tx_port == "1/1/1"
    assert intent.rx_ports == ("1/1/2",)
    assert intent.frame_sizes == (64, 512)
    assert intent.duration_sec == 0.3
    assert intent.rate_key is None
    assert intent.dst_mac == "00:10:94:00:00:02"
    assert "原始需求" in intent.notes


def test_forwarding_rate_does_not_ask_for_a_rate() -> None:
    """The RFC2889 FR card supplies the Oload points itself; only the DUT data is missing."""
    draft = parse_requirement(
        "测一下 RFC2889 转发速率，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2",
        _catalog(),
    )
    asked = {item.field for item in draft.questions}
    assert "dst_mac" in asked
    assert not ({"rate_key", "rate_max"} & asked)
    assert draft.complete is False


def test_forwarding_rate_ignores_explicit_rate_and_uses_load_points() -> None:
    draft = parse_requirement(
        "RFC2889 转发速率，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2，负载 50%，"
        "目的 MAC 00:10:94:00:00:02",
        _catalog(),
    )
    intent = draft.to_intent()
    assert intent.test_type == "rfc2889.forwarding_rate"
    assert intent.rate_key is None and intent.rate_max is None
    assert any("提供负载点" in item for item in draft.assumptions)


def test_frame_size_range_expands_against_the_method_card() -> None:
    draft = parse_requirement(
        "帮我测交换机的转发性能，机箱 127.0.0.1，tx 1/1/1，rx 1/1/2，"
        "64 到 1518 字节都要测，目的 MAC 00:10:94:00:00:02",
        _catalog(),
    )
    assert draft.fields["frame_sizes"] == [64, 128, 256, 512, 1024, 1280, 1518]
    assert any("展开" in item for item in draft.assumptions)


def test_ip_latency_maps_to_rfc2544_measurement() -> None:
    """The instrument measures one-way latency using the confirmed IP family."""
    draft = parse_requirement(
        "测一下 IP 转发时延，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2",
        _catalog(),
    )
    assert not draft.unsupported
    assert draft.fields["test_type"] == "rfc2544.latency"
    assert any("仪表单向全窗统计" in item and "确认的地址族" in item
               and "无产品上限时只报告实测" in item for item in draft.assumptions)


def test_ping_latency_is_refused() -> None:
    draft = parse_requirement(
        "测一下 ping 时延（ICMP 往返），机箱 10.132.238.189，tx 1/1/1，rx 1/1/2",
        _catalog(),
    )
    assert draft.unsupported
    assert "ICMP" in draft.unsupported[0]
    with pytest.raises(IntentError, match="当前 8 个 MCP 工具不支持"):
        draft.to_intent({"chassis": "10.132.238.189", "tx_port": "1/1/1",
                         "rx_ports": ["1/1/2"]})


def test_answers_merge_and_unknown_key_rejected() -> None:
    draft = parse_requirement("帮我测一下交换机的最大转发速率", _catalog())
    answers = {"metric": "throughput", "chassis": "127.0.0.1",
               "tx_port": "1/1/1", "rx_ports": ["1/1/2"],
               "dst_mac": "00:10:94:00:00:02"}
    intent = draft.to_intent(answers)
    assert intent.chassis == "127.0.0.1"
    assert intent.metric == "throughput"
    with pytest.raises(IntentError, match="未知答案字段"):
        draft.to_intent({**answers, "bogus": 1})


def test_still_missing_after_answers_raises() -> None:
    draft = parse_requirement("帮我测一下交换机的最大转发速率", _catalog())
    with pytest.raises(IntentError, match="需求仍不完整"):
        draft.to_intent({"chassis": "127.0.0.1"})


def test_routing_requirement_gets_a_toolkit_route() -> None:
    """The API supports routing; refusing would be wrong, so we route to toolkit."""
    draft = parse_requirement(
        "测一下路由收敛，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2",
        _catalog(),
    )
    assert not draft.unsupported
    labels = [item["label"] for item in draft.toolkit_routes]
    assert any("路由协议" in label for label in labels)
    assert not draft.complete
    with pytest.raises(IntentError, match="toolkit"):
        draft.to_intent()


def test_l47_requirement_gets_a_toolkit_route() -> None:
    draft = parse_requirement("测一下 HTTP 应用层性能，机箱 10.132.238.189", _catalog())
    assert not draft.unsupported
    assert any("L4-7" in item["label"] for item in draft.toolkit_routes)


def test_back_to_back_is_now_a_supported_test_type() -> None:
    draft = parse_requirement(
        "测一下背靠背，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2，"
        "目的 MAC 00:10:94:00:00:02",
        _catalog(),
    )
    assert not draft.unsupported
    intent = draft.to_intent()
    assert intent.test_type == "rfc2544.back_to_back"


def test_latency_is_now_a_supported_test_type() -> None:
    draft = parse_requirement(
        "测一下时延，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2，"
        "目的 MAC 00:10:94:00:00:02",
        _catalog(),
    )
    assert not draft.unsupported
    intent = draft.to_intent()
    assert intent.test_type == "rfc2544.latency"


def test_questions_markdown_contains_fields() -> None:
    draft = parse_requirement("帮我测一下交换机的最大转发速率", _catalog())
    text = render_questions_md(draft)
    for token in ("需求澄清", "chassis", "tx_port", "rx_ports", "下一步"):
        assert token in text


def test_broadcast_keyword_fills_dst_mac_without_question() -> None:
    draft = parse_requirement(
        "吞吐测试，广播，机箱 127.0.0.1，tx 1/1/1，rx 1/1/2", _catalog())
    assert draft.fields["dst_mac"] == "ff:ff:ff:ff:ff:ff"
    assert "dst_mac" not in {item.field for item in draft.questions}
    assert any("泛洪" in item for item in draft.assumptions)


def test_broadcast_answer_is_accepted() -> None:
    draft = parse_requirement("帮我测一下交换机的最大转发速率", _catalog())
    intent = draft.to_intent({
        "metric": "throughput",
        "chassis": "127.0.0.1", "tx_port": "1/1/1", "rx_ports": ["1/1/2"],
        "dst_mac": "使用广播（泛洪测试）",
    })
    assert intent.dst_mac == "ff:ff:ff:ff:ff:ff"


def test_answers_drop_overridden_card_default_assumptions() -> None:
    from stc_orchestrator.intake import filter_assumptions
    draft = parse_requirement(
        "帮我测一下交换机的转发性能，机箱 127.0.0.1，tx 1/1/1，rx 1/1/2",
        _catalog(),
    )
    assert any("单轮时长采用方法卡默认" in item for item in draft.assumptions)
    kept = filter_assumptions(
        list(draft.assumptions), {"duration_sec": 0.2, "frame_sizes": [64, 512]})
    assert not any("单轮时长采用方法卡默认" in item for item in kept)
    assert not any("帧长采用方法卡默认" in item for item in kept)

def test_frame_loss_single_point_and_distinct_product_limit() -> None:
    draft = parse_requirement(
        "机箱 192.0.2.10 tx 1/1/1 rx 1/1/2 20%负载测丢包率，丢包率不得超过 1%",
        _catalog(),
    )
    assert draft.fields["test_type"] == "rfc2544.frame_loss_rate"
    assert draft.fields["rate_min"] == draft.fields["rate_max"] == 20
    assert draft.fields["acceptance"]["loss_pct_max"] == 1


def test_explicit_latency_limits_keep_their_aggregation() -> None:
    draft = parse_requirement("测时延，平均时延不得超过 0.1ms，最大时延不超过 200us", _catalog())
    assert draft.fields["acceptance"] == {"latency_avg_us_max": 100, "latency_max_us_max": 200}
    ambiguous = parse_requirement("测时延，时延不得超过 200us", _catalog())
    assert any(question.field == "acceptance" for question in ambiguous.questions)


@pytest.mark.parametrize(("requirement", "expected_method", "metrics"), [
    ("IPv6 固定流量，丢包率不超过1%", None, []),
    ("测时延，负载10%、50%、90%，丢帧率不超过1%", "rfc2544.latency", ["latency"]),
    ("测时延并测丢帧率，丢帧率不超过1%", "rfc2544.frame_loss_rate", ["latency", "frame_loss"]),
])
def test_product_loss_ceiling_does_not_infer_a_new_measurement(
        requirement, expected_method, metrics):
    draft = parse_requirement(requirement, _catalog())
    assert draft.fields.get("test_type") == expected_method
    assert draft.fields["acceptance"]["loss_pct_max"] == 1
    assert requirement_scope(requirement)["metrics"] == metrics


@pytest.mark.parametrize("answer,metric", [
    ("最大提供负载下的转发速率 FRMOL（RFC2889）", "frmol"),
    ("最大提供负载下的转发速率", "frmol"),
    ("frmol", "frmol"),
    ("mfr", "mfr"),
    ("最大转发速率 MFR（RFC2889 §5.6）", "mfr"),
    ("不丢包时的最大转发速率", "throughput"),
    ("仪表满载时每秒能转发多少帧", "frmol"),
    ("各档负载中的最高转发帧率", "mfr"),
    ("最大转发速率", None),
    ("零丢包吞吐和 MFR", None),
])
def test_normalise_metric_answer_label(answer: str, metric: str | None) -> None:
    assert _normalise_metric(answer) == metric
