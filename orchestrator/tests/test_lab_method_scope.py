import asyncio
import json
from pathlib import Path

import pytest
from stc_orchestrator import mcp_server as api
from stc_orchestrator.case import plan_from_case
from stc_orchestrator.toolkit_case import is_toolkit_case


@pytest.fixture
def lab_file(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "examples/labs.example.json"
    config = tmp_path / "labs.json"
    config.write_bytes(source.read_bytes())
    monkeypatch.setenv("STC_LAB_PROFILES", str(config))
    return config


def test_named_wiring_is_explicit_and_saved_in_case(tmp_path, lab_file):
    request = "测交换机吞吐量，至少达到线速的九成才算通过"
    assert "演示台架" in api.stc_orch_list_methods()["labs"]
    assert not api.stc_orch_ask(request)["complete"]
    result = api.stc_orch_prepare(request, lab="演示台架", out_dir=str(tmp_path / "case"))
    case = result["case"]
    assert case["parameters"]["acceptance"] == {"throughput_min_pct": 90}
    assert case["intent"]["link_speed_bps"] == 1_000_000_000
    assert "section-26.1" in result["case_md"]
    lab_file.unlink()
    intent, _ = plan_from_case(case, api._catalog())
    assert intent.chassis == "192.0.2.10"
    assert intent.rx_ports == ("1/1/2",)
    conflict = asyncio.run(api.stc_orch_run(case=str(tmp_path / "case"), lab="换台架"))
    assert conflict["error"]["code"] == "E_CASE_ARG_CONFLICT"


def test_conflicting_target_rejected(tmp_path, lab_file):
    result = api.stc_orch_prepare("机箱 192.0.2.88 测吞吐量", lab="演示台架",
                                  out_dir=str(tmp_path / "case"))
    assert "接线冲突" in result["error"]["message"]
    assert not (tmp_path / "case").exists()


def test_missing_speed_prompts_user_and_keeps_recognized_chassis():
    for label, chassis in [("机箱为模拟地址", "192.0.2.10"), ("机箱", "ipbench")]:
        ask = api.stc_orch_ask(f"测吞吐，至少达到九成线速，{label} {chassis}，"
                               "TX 1/1/1，RX 1/1/2，目的 MAC 02:00:00:00:00:02")
        assert ask["recognized_fields"]["chassis"] == chassis
        assert [q["field"] for q in ask["questions"]] == ["link_speed_bps"]
        assert "收到新信息" in ask["next"]


def test_malformed_optional_lab_file_leaves_methods_available(lab_file):
    lab_file.write_text('{"A": {}, "A": {}}', encoding="utf-8")
    reply = api.stc_orch_list_methods()
    assert reply["ok"] and len(reply["methods"]) == 7
    assert reply["labs"] == [] and "重复" in reply["lab_error"]


def test_labeled_speed_conflict_with_named_wiring_is_rejected(tmp_path, lab_file):
    result = api.stc_orch_prepare(
        "端口链路速率为 10 Gbps，测零丢包吞吐，至少九成线速",
        lab="演示台架", out_dir=str(tmp_path / "case"))
    assert "link_speed_bps" in result["error"]["message"]
    assert "接线冲突" in result["error"]["message"]
    assert not (tmp_path / "case").exists()


@pytest.mark.parametrize("request_text, expected", [
    ("按 RFC 6349 测 TCP 吞吐量", "RFC6349"),
    ("按 RFC 2544 §26.5 测吞吐量", "RFC2544"),
    ("按 RFC2544 §26.1 做时延", "RFC2544"),
])
def test_uncovered_rfc_kept_in_read_only_discovery(tmp_path, request_text, expected):
    reply = api.stc_orch_prepare(request_text, out_dir=str(tmp_path))
    case = reply["case"]
    assert case["route"] == "toolkit" and "execution" not in case
    assert expected in case["queries"]
    assert "RFC" in reply["capability_gap"]


def test_discovery_hands_real_custom_requirement_back_to_agent(tmp_path):
    request = "依照 RFC 6349 测 TCP 吞吐量"
    reply = asyncio.run(api.stc_orch_run(request, fake=True, out_dir=str(tmp_path)))
    brief = reply["custom_method"]
    assert brief["requirement"] == request and brief["status"] == "DESIGN_REQUIRED"
    assert brief["requested_rfc_sources"] == ["https://www.rfc-editor.org/rfc/rfc6349.html"]
    saved = json.loads(Path(reply["files"]["toolkit_result"]).read_text(encoding="utf-8"))
    assert saved["custom_method"] == brief


def test_engineering_method_scope_shown_before_run(tmp_path):
    rows = {row["method_id"]: row for row in api.stc_orch_list_methods()["methods"]}
    assert "标记帧" in rows["rfc2544.latency"]["coverage"]
    assert rows["rfc2544.latency"]["source_url"].endswith("#section-26.2")
    assert rows["rfc2544.back_to_back"]["update_url"].endswith("/rfc9004.html")


def test_mixed_case_directory_requires_explicit_file(tmp_path, lab_file):
    request = "测吞吐，64 字节，每轮 0.01 秒"
    first = api.stc_orch_prepare(request, lab="演示台架", out_dir=str(tmp_path))
    second = api.stc_orch_prepare("按 RFC6349 测 TCP 吞吐量", out_dir=str(tmp_path))
    assert first["ok"] and second["ok"]
    reply = asyncio.run(api.stc_orch_run(case=str(tmp_path), fake=True))
    assert reply["error"]["code"] == "E_CASE_AMBIGUOUS"
    assert not is_toolkit_case(tmp_path / "case.json")
    assert is_toolkit_case(tmp_path / "toolkit-case.json")


def test_ip_question_completes_with_directional_ipv4_data(tmp_path, lab_file):
    request = "测个 IP 吞吐，64 字节"
    first = api.stc_orch_prepare(request, lab="演示台架", out_dir=str(tmp_path / "first"))
    assert {q["field"] for q in first["questions"]} == {"address_family", "src_ip", "dst_ip"}
    assert not (tmp_path / "first").exists()
    reply = api.stc_orch_prepare(
        request + "，目的 IP 198.51.100.8，源 IP 192.0.2.21",
        lab="演示台架", out_dir=str(tmp_path / "second"))
    case = reply["case"]
    intent, _ = plan_from_case(case, api._catalog())
    assert (intent.src_ip, intent.dst_ip) == ("192.0.2.21", "198.51.100.8")
    assert case["requirements"]["address_family"] == "ipv4"
    case["requirements"].pop("address_family")
    plan_from_case(case, api._catalog())
    conflict = api.stc_orch_ask(request, {"address_family": "l2"}, lab="演示台架")
    assert conflict["error"]["code"] == "E_INPUT_INVALID"


def test_relative_throughput_loss_load_keeps_baseline(tmp_path):
    for request in ("IP 丢包率测试（超吞吐量 x%）", "想看看超过实际吞吐量以后丢多少包",
                    "先测吞吐，再以实测吞吐量的 110% 发送流量并测丢包率"):
        case = api.stc_orch_prepare(request, out_dir=str(tmp_path))["case"]
        assert "execution" not in case
        assert "以实测吞吐量为基准" in case["capability_gap"]
        assert "frame_loss" in case["requirements"]["metrics"]
        ask = api.stc_orch_ask(request)
        assert ("请问" in ask["next"]) == ("110%" not in request)
        assert "110%" not in request or "110%" in ask["capability_gap"]


def test_packet_family_label_completes_same_saved_case(tmp_path, lab_file):
    request = "测 IP 吞吐，64 字节"
    answers = {"requirements": {"protocols": ["ipv4"]},
               "src_ip": "192.0.2.21", "dst_ip": "198.51.100.8"}
    case = api.stc_orch_prepare(request, answers, lab="演示台架", out_dir=str(tmp_path))["case"]
    assert case["requirements"]["address_family"] == "ipv4"
    assert case["requirements"]["protocols"] == []
    plan_from_case(case, api._catalog())
    conflict = api.stc_orch_ask(request, {**answers, "address_family": "ipv6"})
    assert conflict["error"]["code"] == "E_INPUT_INVALID"


def test_fast_and_qualitative_latency_prompt_only_for_unknowns(tmp_path, lab_file):
    fast = api.stc_orch_ask("这台交换机最快能转多快", lab="演示台架")
    assert [q["field"] for q in fast["questions"]] == ["metric"]
    assert "允许出现丢帧" in fast["questions"][0]["why"]
    request = "时延尽量低才算合格"
    incomplete = api.stc_orch_ask(request, lab="演示台架")
    assert [q["field"] for q in incomplete["questions"]] == ["acceptance"]
    answered = api.stc_orch_prepare(request, {"acceptance": {"latency_avg_us_max": 100}},
                                    lab="演示台架", out_dir=str(tmp_path))
    assert answered["case"]["intent"]["acceptance"] == {"latency_avg_us_max": 100}


def test_course_address_table_learning_selects_existing_three_port_method():
    result = api.stc_orch_ask("以太网交换机地址表学习速率")
    assert result["recipe"] == "vendor_rfc2889_address_learning_rate"
    assert result["questions"]


def test_latency_unit_is_asked_and_retained_in_saved_case(tmp_path, lab_file):
    request = "我要平均时延，20 以内才合格"
    missing = api.stc_orch_ask(request, lab="演示台架")
    question, = missing["questions"]
    assert question["field"] == "latency_unit"
    assert "20" in question["question"] and "时间单位" in question["question"]
    wrong_stat = api.stc_orch_ask(request, {"acceptance": {"latency_max_us_max": 20}},
                                  lab="演示台架")
    assert not wrong_stat["complete"]
    wrong_number = api.stc_orch_ask(request, {"acceptance": {"latency_avg_us_max": 30}},
                                    lab="演示台架")
    assert wrong_number["error"]["code"] == "E_INPUT_INVALID"
    case = api.stc_orch_prepare(request, {"latency_unit": "毫秒"},
                                lab="演示台架", out_dir=str(tmp_path))["case"]
    plan_from_case(case, api._catalog())
    assert case["intent"]["acceptance"] == {"latency_avg_us_max": 20_000}
    explicit = api.stc_orch_ask(request.replace("20 以内", "20 毫秒以内"), lab="演示台架")
    assert explicit["complete"]
