"""Exercise functional VLAN intake and the offline-only execution boundary."""
from __future__ import annotations

import asyncio
import json

import pytest
from stc_orchestrator import generic_runner
from stc_orchestrator.catalog import default_catalog_dir, load_catalog
from stc_orchestrator.intake import parse_requirement
from stc_orchestrator.mcp_server import stc_orch_ask, stc_orch_prepare, stc_orch_run
from stc_orchestrator.toolkit_case import build_toolkit_case


def _answers(tx="1/1/1", vlan=10):
    return {
        "chassis": "192.0.2.10", "src_mac": "02:00:00:00:00:01",
        "frame_size": 128, "rate_fps": 100, "duration_sec": 5,
        "vlan_broadcast_flows": [
            {"flow_id": "v10", "tx_port": tx, "vlan_id": vlan,
             "receivers": {"1/2/1": {"role": "required", "vlan_id": None},
                           "1/3/1": {"role": "forbidden"}}},
        ],
    }


def test_unspecified_frame_class_and_receiver_roles_are_questions():
    result = stc_orch_ask("VLAN 数据帧转发功能测试")
    assert result["route"] == "functional"
    assert not result["complete"]
    assert {"frame_kind", "vlan_broadcast_flows"} <= {
        question["field"] for question in result["questions"]}
    assert "测试广播还是已知单播转发？" in result["user_message"]
    assert "ff:ff:ff:ff:ff:ff" not in result["user_message"]


@pytest.mark.parametrize("requirement", [
    "同 VLAN 的口都能收到广播吗？",
    "发个普通广播，看看哪些口能收到",
])
def test_broadcast_reachability_asks_for_observation_ports(requirement):
    result = stc_orch_ask(requirement)
    assert result["route"] == "functional" and not result["complete"], result
    assert "哪些端口应该收到" in result["user_message"]
    assert "是否带 VLAN 标签" in result["user_message"]
    assert not {"metric", "frame_kind"} & {item["field"] for item in result["questions"]}


@pytest.mark.parametrize(("requirement", "followup", "vlan_id"), [
    ("显示最大广播转发速率", {"metric": "throughput"}, None),
    ("测 VLAN 20 的广播最大转发速率", {"requirements": {"metrics": ["throughput"]}}, 20),
])
def test_broadcast_maximum_clarifies_and_preserves_packet_type(requirement, followup, vlan_id,
                                                             tmp_path):
    wiring = {"chassis": "192.0.2.10", "tx_port": "1/1/1", "rx_ports": ["1/1/2"]}
    asked = stc_orch_ask(requirement)
    assert asked["ok"] and not asked["complete"], asked
    assert [item["field"] for item in asked["questions"]] == ["metric"]
    assert asked["questions"][0]["options"] == ("throughput", "frmol", "mfr")
    assert not asked["questions"][0]["example"]
    assert all(term in asked["user_message"] for term in ("不丢包", "满载时每秒", "各档负载"))
    next_step = stc_orch_ask(requirement, followup)
    assert next_step["ok"] and not next_step["complete"], next_step
    assert {q["field"] for q in next_step["questions"]} == {"chassis", "tx_port", "rx_ports"}

    answers = {**wiring, **followup}
    confirmed = stc_orch_ask(requirement, answers)
    assert confirmed["ok"] and confirmed["complete"], confirmed
    planned = stc_orch_prepare(requirement, answers, str(tmp_path))
    assert planned["ok"] and planned["intent"]["test_type"] == "rfc2544.throughput", planned
    flow = planned["case"]["parameters"]["flows"][0][0]
    assert flow["dst_mac"] == "ff:ff:ff:ff:ff:ff"
    assert flow.get("vlan_id") == vlan_id


@pytest.mark.parametrize(("requirement", "answers", "code", "detail"), [
    ("测广播最大转发速率", {"metric": "mfr"}, "E_METHOD_GAP", "仅支持单播"),
    ("测广播 FRMOL", {}, "E_METHOD_GAP", "仅支持单播"),
    ("测 VLAN 20 的广播最大转发速率", {"recipe": "vlan_broadcast"},
     "E_METHOD_CONFLICT", "确认 metric"),
    ("测 VLAN 20 的广播吞吐量", {"dst_mac": "02:00:00:00:00:02"},
     "E_METHOD_CONFLICT", "与广播性能需求冲突"),
    ("测 VLAN 20 的广播吞吐量", {"rx_ports": ["1/1/2", "1/1/3"]},
     "E_METHOD_GAP", "多接收口"),
])
def test_broadcast_performance_does_not_change_requested_scope(requirement, answers, code, detail):
    result = stc_orch_ask(requirement, answers)
    assert result["error"]["code"] == code and detail in result["error"]["message"], result


def test_broadcast_domain_alone_sets_no_destination_mac():
    result = stc_orch_ask("测同一广播域内的吞吐量")
    assert result["recognized_fields"]["test_type"] == "rfc2544.throughput"
    assert "dst_mac" in {item["field"] for item in result["questions"]}


def test_broadcast_ask_has_no_scalar_examples_for_required_inputs():
    requirement = "看看交换机的广播有没有串到别的口。"
    result = stc_orch_ask(requirement)
    assert result["ok"] and not result["complete"], result
    assert result["assumptions"] == []
    questions = {question["field"]: question for question in result["questions"]}
    assert questions.keys() == {
        "chassis", "frame_size", "rate_fps", "duration_sec", "vlan_broadcast_flows", "src_mac",
    }
    examples = {field: question["example"] for field, question in questions.items()
                if question["example"]}
    assert examples.keys() == {"vlan_broadcast_flows"}
    assert "receivers" in json.loads(examples["vlan_broadcast_flows"])[0]
    for field, unit in (("frame_size", "字节"), ("rate_fps", "帧/秒"), ("duration_sec", "秒")):
        assert "确认" in questions[field]["question"]
        assert unit in questions[field]["question"]
        assert field not in result["recognized_fields"]
    assert "帧长、速率、时长都需要用户明确确认" in result["next"]
    assert "将 user_message 原样转给用户并等待补答" in result["next"]
    message = result["user_message"]
    for phrase in ("哪个端口发送", "哪些端口应该收到", "哪些端口必须收不到", "VLAN 标签",
                   "字节，含 FCS", "帧/秒", "时长（秒）",
                   "二层广播的目的 MAC 为 ff:ff:ff:ff:ff:ff"):
        assert phrase in message
    for example in ("1/1/1", "192.0.2.10", "02:00:00:00:00:01", "128", "100", "224", "null"):
        assert example not in message

    answers = _answers()
    del answers["duration_sec"]
    follow_up = stc_orch_ask(requirement, answers)
    assert not follow_up["complete"]
    assert [question["field"] for question in follow_up["questions"]] == ["duration_sec"]
    assert follow_up["user_message"] == (
        "请补充本次测试缺少的信息。\n\n- 请确认本次测试的每流送流时长（秒）。")


def test_broadcast_partial_reply_asks_only_for_missing_input_before_saving(tmp_path):
    requirement = "核对广播有没有串口，先保存测试用例。"
    reply = (
        "机箱 192.0.2.10。入口 1/1/1 发无标签广播，源 MAC 02:00:00:00:00:01。"
        "1/1/2 应收且无标签，1/1/3 禁收。128 字节，100 fps。"
    )
    answers = {"vlan_reply": reply}
    remaining = stc_orch_ask(requirement, answers)
    assert [question["field"] for question in remaining["questions"]] == ["duration_sec"]
    incomplete = stc_orch_prepare(requirement, answers, str(tmp_path / "pending"))
    assert incomplete["error"]["code"] == "E_INTAKE_INCOMPLETE"
    assert incomplete["user_message"] == remaining["user_message"]
    assert not (tmp_path / "pending").exists()

    draft = parse_requirement(requirement, load_catalog(default_catalog_dir()))
    saved_draft = tmp_path / "draft.json"
    saved_draft.write_text(json.dumps(build_toolkit_case(draft, answers)), encoding="utf-8")
    blocked = asyncio.run(stc_orch_run(case=str(saved_draft)))
    assert blocked["user_message"] == remaining["user_message"]

    answers["duration_sec"] = 3
    prepared = stc_orch_prepare(requirement, answers, str(tmp_path / "complete"))
    assert prepared["ok"] and prepared["complete"], prepared
    assert "计划预览" in prepared["user_message"] and "测试尚未运行" in prepared["user_message"]
    case = prepared["case"]
    assert case["requirement"] == requirement and case["answers"] == answers
    assert case["execution"]["duration_sec"] == 3
    assert case["execution"]["vlan_broadcast_flows"][0]["dst_mac"] == "ff:ff:ff:ff:ff:ff"


def test_colloquial_broadcast_leakage_and_tagged_ingress_with_untagged_receiver(tmp_path):
    initial = "看看我们交换机的广播有没有串到别的口。先给我看用例。"
    asked = stc_orch_ask(initial)
    assert asked["route"] == "functional", asked
    assert "禁收口" in next(question for question in asked["questions"]
                          if question["field"] == "vlan_broadcast_flows")["why"]
    answers = _answers(vlan=120)
    answers["duration_sec"] = 1
    answers["vlan_broadcast_flows"][0]["receivers"] = {
        "1/1/2": {"role": "required", "vlan_id": 120},
        "1/1/3": {"role": "required", "vlan_id": None},
        "1/1/4": {"role": "forbidden"},
    }
    follow_up = (
        "机箱 192.0.2.10。入口 1/1/1 发带 VLAN 120 的广播，"
        "源 MAC 02:00:00:00:00:01。1/1/2 应收且带 120 标签，"
        "1/1/3 应收且去标签，1/1/4 禁收。128 字节，100 fps，1 秒。"
    )
    for requirement, supplied in ((initial, answers), (initial + follow_up, answers),
                                  (initial, {"vlan_reply": follow_up})):
        result = stc_orch_prepare(requirement, supplied, str(tmp_path))
        assert result["ok"] and result["complete"], result
        assert result["case"]["execution"]["vlan_broadcast_flows"][0]["vlan_id"] == 120
        assert "必收（无标签）" in result["case_md"]
        assert result["case"]["answers"] == supplied
    mismatch = stc_orch_ask(initial, {"vlan_reply": follow_up, "rate_fps": 200})
    assert mismatch["error"]["code"] == "E_METHOD_CONFLICT", mismatch
    extra = stc_orch_ask(initial, {"vlan_reply": follow_up + "重复三次。"})
    assert extra["error"]["code"] == "E_METHOD_GAP", extra
    inferred = stc_orch_ask(initial, {"requirements": {"metrics": ["broadcast_isolation"]}})
    assert inferred["error"]["code"] == "E_METHOD_GAP", inferred
    assert "vlan_reply" in inferred["error"]["message"], inferred


def test_prepared_tagged_and_untagged_flows_remain_independent(tmp_path):
    answers = _answers()
    answers["vlan_broadcast_flows"].append({
        **answers["vlan_broadcast_flows"][0],
        "flow_id": "native20", "vlan_id": None, "bridge_vlan_id": 20,
    })
    result = stc_orch_prepare(
        "VLAN 10 带标签广播和 VLAN 20 无标签广播转发及隔离", answers, str(tmp_path))
    assert result["ok"], result
    plan = result["case"]["execution"]
    first, second = plan["vlan_broadcast_flows"]
    assert first["vlan_id"] == 10
    assert second["vlan_id"] is None
    assert second["bridge_vlan_id"] == 20
    assert first["dst_mac"] == second["dst_mac"] == "ff:ff:ff:ff:ff:ff"
    assert plan["ports"] == ["1/1/1", "1/2/1", "1/3/1"]
    assert "禁收" in result["case_md"]
    assert "PVID 20" in result["case_md"]


def test_known_unicast_and_isolation_roles(tmp_path):
    answers = _answers()
    answers["vlan_broadcast_flows"][0]["dst_mac"] = "02:00:00:00:00:12"
    result = stc_orch_prepare("VLAN 10 已知单播转发及隔离", answers, str(tmp_path))
    assert result["ok"], result
    assert "FDB" in result["case_md"]
    del answers["vlan_broadcast_flows"][0]["receivers"]["1/3/1"]
    result = stc_orch_ask("VLAN 10 已知单播转发及隔离", answers)
    assert result["error"]["code"] == "E_METHOD_CONFLICT"


def test_named_fixture_can_supply_wiring_but_needs_receiver_roles(tmp_path, monkeypatch):
    path = tmp_path / "labs.json"
    path.write_text(json.dumps({"lab": {
        "chassis": "192.0.2.10", "tx_port": "1/1/1", "rx_ports": ["1/2/1"],
        "src_mac": "02:00:00:00:00:01", "dst_mac": "02:00:00:00:00:02",
        "link_speed_bps": 1_000_000_000,
    }}))
    monkeypatch.setenv("STC_LAB_PROFILES", str(path))
    requirement = "VLAN 10 广播转发与隔离"
    result = stc_orch_ask(requirement, lab="lab")
    assert "vlan_broadcast_flows" in {question["field"] for question in result["questions"]}
    answers = _answers()
    del answers["chassis"], answers["src_mac"]
    result = stc_orch_prepare(requirement, answers, str(tmp_path), lab="lab")
    assert result["ok"], result
    assert result["case"]["execution"]["vlan_broadcast_flows"][0]["src_mac"] == "02:00:00:00:00:01"


def test_explicit_receiver_roles_cannot_be_reversed():
    for requirement in (
        "VLAN 10 广播隔离，禁收口 1/2/1，必收口 1/3/1",
        "VLAN 10 广播转发与隔离，1/2/1 不应接收，1/3/1 应接收",
        "VLAN 10 broadcast isolation, 1/2/1 must not receive, 1/3/1 must receive",
    ):
        result = stc_orch_ask(requirement, _answers())
        assert result["error"]["code"] == "E_METHOD_CONFLICT", result
    correct = stc_orch_ask("VLAN 10 广播隔离，禁收口 1/3/1，必收口 1/2/1", _answers())
    assert correct["complete"], correct


def test_forwarding_requires_positive_receive_expectation():
    answers = _answers()
    del answers["vlan_broadcast_flows"][0]["receivers"]["1/2/1"]
    result = stc_orch_ask("VLAN 10 广播转发和隔离", answers)
    assert result["error"]["code"] == "E_METHOD_CONFLICT", result
    isolation = stc_orch_ask("VLAN 10 广播隔离", answers)
    assert isolation["complete"], isolation


def test_preview_and_native_block_do_not_open_toolkit(tmp_path, monkeypatch):
    def forbid_client(*args, **kwargs):
        raise AssertionError("VLAN planning must not open a toolkit client")

    monkeypatch.setattr(generic_runner, "McpStdioClient", forbid_client)
    prepared = stc_orch_prepare("VLAN 10 broadcast forwarding", _answers(), str(tmp_path))
    assert prepared["ok"], prepared
    case = prepared["case"]
    preview = asyncio.run(generic_runner.run_generic(case, fake=True, timeout=1))
    assert preview["status"] == "PLAN_PREVIEW"
    assert preview["execution_status"] == "NOT_RUN"
    blocked = asyncio.run(generic_runner.run_generic(case, fake=False, timeout=1))
    assert blocked["errors"][0]["code"] == "E_NOT_IMPLEMENTED"
    assert blocked["receipts"] == []
    for result in (preview, blocked):
        assert result["measurement_status"] == "NOT_MEASURED"
        assert result["acceptance_status"] == "NOT_EVALUATED"
