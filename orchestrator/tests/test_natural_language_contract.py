"""Product minima and unsupported repetition survive the public intake paths."""
from __future__ import annotations

import asyncio
import json

import pytest
from conftest import CATALOG_DIR
from stc_orchestrator import mcp_server
from stc_orchestrator.benchmark_plan import RECIPE as BENCHMARK_RECIPE
from stc_orchestrator.case import plan_from_case
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.executor import Executor
from stc_orchestrator.intake import parse_requirement, requirement_scope

THROUGHPUT = "测试 RFC2544 零丢包吞吐"
ANSWERS = {
    "chassis": "192.0.2.10", "tx_port": "1/1/1", "rx_ports": ["1/1/2"],
    "dst_mac": "02:00:00:00:00:02", "frame_sizes": [64], "duration_sec": 0.01,
}


@pytest.mark.parametrize("clause", [
    "至少 90% 线速", "线速九成", "九成线速", "不得低于线速的90％", "at least 90% of line rate",
])
def test_throughput_floor_is_acceptance_with_independent_search_bounds(clause, tmp_path):
    requirement = f"{THROUGHPUT}，{clause}"
    draft = parse_requirement(requirement, load_catalog(CATALOG_DIR))
    assert draft.fields["acceptance"]["throughput_min_pct"] == 90
    assert "rate_max" not in draft.fields
    preview = mcp_server.stc_orch_prepare(
        requirement, {**ANSWERS, "link_speed_bps": 1_000_000_000}, str(tmp_path))
    assert preview["ok"], preview
    assert preview["case"]["parameters"]["acceptance"]["throughput_min_pct"] == 90
    assert preview["case"]["parameters"]["rate_max"] == 100


@pytest.mark.parametrize("instruction", [
    "按默认条件给我跑一次离线演练，看报告。", "帮我运行一次。",
])
def test_one_complete_run_preserves_internal_trials(instruction, tmp_path):
    requirement = f"{THROUGHPUT}。{instruction}"
    result = mcp_server.stc_orch_prepare(requirement, ANSWERS, str(tmp_path))
    assert result["ok"], result
    assert result["case"]["parameters"]["final_check"] is True


@pytest.mark.parametrize("speed_question", ["不丢包能跑到多快", "无丢帧时最多能转发多快"])
def test_zero_loss_speed_question_selects_throughput(speed_question, monkeypatch, tmp_path):
    lab_profiles = CATALOG_DIR.parent / "examples" / "labs.example.json"
    monkeypatch.setenv("STC_LAB_PROFILES", str(lab_profiles))
    requirement = (f"帮我在演示台架上模拟一下，交换机转发 64 字节小包时，"
                   f"{speed_question}？跑完把报告给我。")
    raw_only = mcp_server.stc_orch_ask(requirement)
    assert raw_only["recognized_fields"]["test_type"] == "rfc2544.throughput"
    ask = mcp_server.stc_orch_ask(requirement, lab="演示台架")
    assert ask["ok"] and ask["complete"], ask
    assert ask["requirements"]["metrics"] == ["throughput"]
    preview = mcp_server.stc_orch_prepare(requirement, out_dir=str(tmp_path), lab="演示台架")
    assert preview["ok"], preview
    assert preview["intent"]["test_type"] == "rfc2544.throughput"
    assert preview["case"]["parameters"]["frame_sizes"] == [64]


@pytest.mark.parametrize(("requirement", "method"), [
    ("给定负载 60%，测丢包率，并核对是否无丢包", "rfc2544.frame_loss_rate"),
    ("按 60% 线速测转发率，看看不丢包时能跑多快", "rfc2889.forwarding_rate"),
])
def test_other_explicit_methods_keep_their_method(requirement, method):
    ask = mcp_server.stc_orch_ask(requirement, ANSWERS)
    assert ask["ok"] and ask["complete"], ask
    assert ask["recognized_fields"]["test_type"] == method


def test_unqualified_fastest_forwarding_still_requires_metric():
    ask = mcp_server.stc_orch_ask("交换机转发 64 字节小包时，最快转多快？", ANSWERS)
    assert ask["ok"] and not ask["complete"], ask
    assert "metric" in [question["field"] for question in ask["questions"]]


def test_floor_with_a_separate_search_bound():
    draft = parse_requirement(f"{THROUGHPUT}，至少90%线速，搜索上界 98%",
                              load_catalog(CATALOG_DIR))
    assert draft.fields["acceptance"] == {"throughput_min_pct": 90}
    assert draft.fields["rate_max"] == 98


def test_panel_rehearsal_keeps_traffic_settings_and_independent_trials(tmp_path):
    requirement = ("用 TestCenter 演示台架跑一次 64 字节零丢包吞吐离线演练，每轮 0.3 秒，"
                   "演示门槛是至少九成线速。跑完给我模拟报告，并说明真机表现还要实测。")
    wiring = {key: ANSWERS[key] for key in ("chassis", "tx_port", "rx_ports", "dst_mac")}
    wiring["link_speed_bps"] = 1_000_000_000
    preview = mcp_server.stc_orch_prepare(requirement, wiring, str(tmp_path))
    assert preview["ok"], preview
    params = preview["case"]["parameters"]
    assert params["duration_sec"] == 0.3 and params["frame_sizes"] == [64]
    assert params["final_check"] and params["acceptance"]["throughput_min_pct"] == 90
    repeated = mcp_server.stc_orch_ask(requirement + "每个帧长独立重复三次。", wiring)
    assert repeated["error"]["code"] == "E_METHOD_GAP"


@pytest.mark.parametrize(("requirement", "extra", "reason"), [
    ("单向时延，P99 时延上限 120 微秒", {"acceptance": {"latency_avg_us_max": 100}}, "百分位"),
    ("测时延，要第95百分位", {}, "百分位"),
    ("测试吞吐，丢帧率不超过0.1%，丢帧率上限0.2%", {}, "阈值"),
    ("平均时延不超过80微秒，平均时延不超过90微秒", {}, "阈值"),
    ("全互联环境做吞吐", {"topology": "two_port_unidirectional"}, "拓扑"),
    ("测吞吐，验收要求低于八成线速", {}, "比较方向"),
    ("测吞吐，验收要求低于80%线速", {}, "比较方向"),
    ("测吞吐，验收要求不超过线速的80%", {}, "比较方向"),
])
def test_explicit_unhandled_or_conflicting_conditions_block_prepare(requirement, extra, reason,
                                                                    tmp_path):
    result = mcp_server.stc_orch_prepare(requirement, {**ANSWERS, **extra}, str(tmp_path))
    assert not result["ok"] and reason in result["error"]["message"]
    assert not list(tmp_path.iterdir())


def test_fixed_colloquial_load_is_not_a_product_threshold(tmp_path):
    answers = {"chassis": ANSWERS["chassis"], "ports": ["1/1/1", "1/1/2"],
               "src_mac": "02:00:00:00:00:01", "dst_mac": ANSWERS["dst_mac"],
               "frame_sizes": [64], "duration_sec": 1}
    result = mcp_server.stc_orch_prepare("做固定流量，按六成线速发流", answers, str(tmp_path))
    assert result["ok"], result
    plan = result["case"]["execution"]
    config = next(step for step in plan["steps"] if step["args"].get("action") == "traffic_config")
    assert config["args"]["params"]["attrs"]["rate_percent"] == 60
    assert not plan["criteria"]


def test_compact_unlabelled_ports_ask_about_orientation():
    result = mcp_server.stc_orch_ask(
        "测吞吐，端口1/1/1与1/1/2，目的 MAC 02:00:00:00:00:22", {"chassis": ANSWERS["chassis"]})
    assert [question["field"] for question in result["questions"]] == ["port_orientation"]


@pytest.mark.parametrize(("ports", "speed"), [
    ("TX 端口 1/1/1，RX 端口 1/1/2", "链路标称线速 1 Gbps"),
    ("RX port 1/1/2，TX port 1/1/1", "链路线速 1 Gbps"),
])
def test_explicit_restated_port_roles_and_link_speed_need_no_clarification(ports, speed, tmp_path):
    requirement = (f"用机箱 192.0.2.10 测吞吐，{ports}，{speed}，"
                   "目的 MAC 02:00:00:00:00:02，验收至少 90% 线速")
    ask = mcp_server.stc_orch_ask(requirement)
    assert ask["ok"] and ask["complete"], ask
    assert not ask["questions"]
    preview = mcp_server.stc_orch_prepare(requirement, out_dir=str(tmp_path))
    assert preview["ok"], preview
    assert preview["intent"]["tx_port"] == "1/1/1"
    assert preview["intent"]["rx_ports"] == ["1/1/2"]
    assert preview["intent"]["link_speed_bps"] == 1_000_000_000
    assert preview["intent"]["acceptance"]["throughput_min_pct"] == 90
    assert preview["case"]["requirement"] == requirement


def test_misplaced_requirements_offer_a_nesting_fix_without_accepting_aliases():
    misplaced = mcp_server.stc_orch_ask(
        THROUGHPUT, {**ANSWERS, "protocols": [], "metrics": ["throughput"], "constraints": []})
    assert misplaced["error"]["code"] == "E_INPUT_INVALID"
    assert "answers.requirements" in misplaced["error"]["message"]
    typo = mcp_server.stc_orch_ask(THROUGHPUT, {**ANSWERS, "protcols": []})
    assert typo["error"]["code"] == "E_INPUT_INVALID"
    assert "protcols" in typo["error"]["message"]
    assert "answers.requirements" not in typo["error"]["message"]


@pytest.mark.parametrize("bad_answers", [
    {"requirements": {"protocols": ["RFC2544"]}},
    {"requirements": {"protocols": ["RFC 2889"]}},
    {"requirements": {"protocols": ["rfc-9004"]}},
    {"protocols": ["RFC2544"], "metrics": ["throughput"]},
])
def test_bad_answers_get_raw_only_link_speed_clarification(bad_answers):
    requirement = ("用机箱 192.0.2.10 测 RFC2544 吞吐，TX 端口 1/1/1，RX 端口 1/1/2，"
                   "目的 MAC 02:00:00:00:00:02，验收至少 90% 线速")
    result = mcp_server.stc_orch_ask(requirement, bad_answers)
    assert result["error"]["code"] == "E_INPUT_INVALID"
    assert "只传用户原始 requirement" in result["error"]["message"]
    assert "route" not in result
    diagnostic = result["raw_only_diagnostic"]
    assert diagnostic["requirement"] == requirement
    assert [question["field"] for question in diagnostic["questions"]] == ["link_speed_bps"]


def test_real_data_protocols_and_explicit_constraints_remain_in_structured_scope():
    scope = requirement_scope("测 RFC2544 吞吐", {
        "requirements": {"protocols": ["bgp"], "constraints": ["先观察邻居状态"]},
    })
    assert scope["protocols"] == ["bgp"]
    assert scope["constraints"] == ["先观察邻居状态"]


def test_vendor_throughput_keeps_its_existing_acceptance_contract(tmp_path):
    vendor_answers = {**ANSWERS, "recipe": BENCHMARK_RECIPE,
                      "src_mac": "02:00:00:00:00:01", "ports": ["1/1/1", "1/1/2"],
                      "rate_min": 5, "rate_max": 100, "rate_initial": 95, "duration_sec": 10,
                      "acceptance": {"throughput_rate_pct_min": 90}}
    prepared = mcp_server.stc_orch_prepare(f"{THROUGHPUT}，达到九成线速", vendor_answers,
                                            str(tmp_path / "prepare"))
    assert prepared["ok"], prepared
    criteria = prepared["case"]["execution"]["criteria"]
    assert any(item.get("min") == 90 for item in criteria)
    vendor_answers["acceptance"]["throughput_rate_pct_min"] = 80
    rejected = mcp_server.stc_orch_ask(f"{THROUGHPUT}，达到九成线速", vendor_answers)
    assert not rejected["ok"]
    assert "门槛不一致" in rejected["error"]["message"]


@pytest.mark.parametrize(("requirement", "route_answers"), [
    ("固定流量，至少九成线速", {"recipe": "traffic"}),
    ("保持 BGP 邻居期间测吞吐，至少九成线速", {"measurement": "throughput"}),
])
def test_generic_load_cannot_pass_achieved_line_rate(requirement, route_answers, tmp_path):
    result = mcp_server.stc_orch_prepare(requirement, route_answers, str(tmp_path))
    assert result["error"]["code"] == "E_METHOD_GAP"
    assert "实际吞吐线速百分比" in result["error"]["message"]
    assert not list(tmp_path.iterdir())


def test_natural_floor_with_named_lab_requires_throughput_clarification(monkeypatch, tmp_path):
    wiring = {key: ANSWERS[key] for key in ("chassis", "tx_port", "rx_ports", "dst_mac")}
    profiles = tmp_path / "profiles.json"
    profiles.write_text(json.dumps({"offline-fixture": wiring}), encoding="utf-8")
    monkeypatch.setenv("STC_LAB_PROFILES", str(profiles))
    monkeypatch.setenv("STC_OFFLINE_ONLY", "1")
    requirement = "看看这台交换机能不能跑到九成线速"

    ask = mcp_server.stc_orch_ask(requirement, lab="offline-fixture")
    assert ask["ok"] and not ask["complete"]
    assert len(ask["questions"]) == 1
    assert ask["questions"][0]["field"] == "test_type"
    assert "90% 线速" in ask["questions"][0]["question"]

    resolved = {"test_type": "rfc2544.throughput"}
    ask = mcp_server.stc_orch_ask(requirement, resolved, lab="offline-fixture")
    assert [question["field"] for question in ask["questions"]] == ["link_speed_bps"]
    missing = mcp_server.stc_orch_prepare(
        requirement, resolved, str(tmp_path / "prepare"), lab="offline-fixture")
    assert missing["error"]["code"] == "E_INTAKE_INCOMPLETE"
    preview = mcp_server.stc_orch_prepare(
        requirement, {**resolved, "link_speed_bps": 1_000_000_000},
        str(tmp_path / "prepare"), lab="offline-fixture")
    assert preview["ok"], preview
    assert preview["case"]["parameters"]["acceptance"]["throughput_min_pct"] == 90
    assert preview["case"]["parameters"]["link_speed_bps"] == 1_000_000_000
    assert "| 验收链路速率（bps） | 1000000000 |" in preview["case_md"]


def test_labeled_link_speed_preserves_independent_search_bound(tmp_path):
    requirement = f"{THROUGHPUT}，链路速率为 10 Gbps，至少 90% 线速，搜索上界 98%"
    preview = mcp_server.stc_orch_prepare(requirement, ANSWERS, str(tmp_path))
    assert preview["ok"], preview
    parameters = preview["case"]["parameters"]
    assert parameters["link_speed_bps"] == 10_000_000_000
    assert parameters["rate_key"] == "rate_pct"
    assert parameters["rate_max"] == 98
    conflict = mcp_server.stc_orch_ask(requirement, {**ANSWERS, "link_speed_bps": 1_000_000_000})
    assert not conflict["ok"] and "链路速率不一致" in conflict["error"]["message"]


def test_without_link_speed_fake_preview_can_be_reopened_but_native_cannot_start(tmp_path):
    requirement = f"{THROUGHPUT}，至少 90% 线速"
    preview = asyncio.run(mcp_server.stc_orch_run(
        requirement, ANSWERS, fake=True, out_dir=str(tmp_path), margin_sec=0.1))
    assert preview["status"] == "DRY-RUN", preview
    assert preview["acceptance_status"] == "NOT_EVALUATED"
    case = json.loads((tmp_path / "case.json").read_text(encoding="utf-8"))
    _, plan = plan_from_case(case, load_catalog(CATALOG_DIR))
    assert case["parameters"]["acceptance"]["throughput_min_pct"] == 90
    assert "待补充，真机验收前须重新准备" in (tmp_path / "case.md").read_text(encoding="utf-8")

    class NoInstrument:
        async def call(self, tool, **kwargs):
            pytest.fail(f"Unexpected native call: {tool}")

    result = asyncio.run(Executor(NoInstrument(), mode="native").run(plan))
    assert result.errors[0]["code"] == "E_INTAKE_INCOMPLETE"
    assert "重新 prepare" in result.errors[0]["message"]


def test_conflicting_floor_fails_closed_across_mcp_tools(tmp_path):
    requirement = f"{THROUGHPUT}，九成线速"
    answers = {**ANSWERS, "acceptance": {"throughput_min_pct": 80}}
    outcomes = [
        mcp_server.stc_orch_ask(requirement, answers),
        mcp_server.stc_orch_prepare(requirement, answers, str(tmp_path)),
        asyncio.run(mcp_server.stc_orch_run(requirement, answers, out_dir=str(tmp_path))),
    ]
    assert all(not outcome["ok"] and "门槛不一致" in outcome["error"]["message"]
               for outcome in outcomes)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("requirement", [
    f"{THROUGHPUT}，独立重复三次",
    f"{THROUGHPUT}，每个帧长独立跑三遍，取三次中的最差值",
    f"{THROUGHPUT}及平均时延，吞吐至少90%线速，做三次独立测试取最差结果",
    f"{THROUGHPUT}，worst-of-three acceptance",
])
def test_unsupported_repetition_never_reaches_prepare_or_run(requirement, tmp_path):
    # Method and acceptance are explicit, but they do not resolve the execution gap.
    method = "rfc2544.latency" if "时延" in requirement else "rfc2544.throughput"
    answers = {**ANSWERS, "test_type": method, "acceptance": {"throughput_min_pct": 90}}
    outcomes = [
        mcp_server.stc_orch_ask(requirement, answers),
        mcp_server.stc_orch_prepare(requirement, answers, str(tmp_path)),
        asyncio.run(mcp_server.stc_orch_run(requirement, answers, out_dir=str(tmp_path))),
    ]
    assert all(outcome["error"]["code"] == "E_METHOD_GAP" for outcome in outcomes)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("ignored_clause", ["九成线速", "独立重复三次取最差"])
def test_saved_case_cannot_drop_a_recognized_requirement(ignored_clause, tmp_path):
    prepared = tmp_path / "prepare"
    preview = mcp_server.stc_orch_prepare(THROUGHPUT, ANSWERS, str(prepared))
    assert preview["ok"], preview
    case_path = prepared / "case.json"
    case = json.loads(case_path.read_text(encoding="utf-8"))
    case["requirement"] = f"{THROUGHPUT}，{ignored_clause}"
    case_path.write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")

    output = tmp_path / "run"
    result = asyncio.run(mcp_server.stc_orch_run(case=str(case_path), out_dir=str(output)))
    assert result["error"]["code"] == "E_CASE_STALE"
    assert not output.exists()


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("saved_case", [False, True])
def test_offline_only_rejects_native_before_prepare(background, saved_case, monkeypatch, tmp_path):
    monkeypatch.setenv("STC_OFFLINE_ONLY", "1")
    output = tmp_path / "run"
    arguments = ({"case": str(tmp_path / "missing-case.json")} if saved_case else
                 {"requirement": THROUGHPUT, "answers": ANSWERS})

    result = asyncio.run(mcp_server.stc_orch_run(
        **arguments, fake=False, out_dir=str(output), background=background))

    assert result["error"]["code"] == "E_OFFLINE_ONLY"
    assert not output.exists()
