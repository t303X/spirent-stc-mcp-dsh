"""Exercise offline VLAN evidence from the saved case through public entry points."""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from stc_orchestrator import mcp_server
from stc_orchestrator.cli import main
from stc_orchestrator.mcp_client import McpClientError, McpStdioClient
from stc_orchestrator.vlan_evidence import evaluate_vlan_evidence

REQUIRED, FORBIDDEN = "1/1/2", "1/1/3"


def _json(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")
    return str(path)


@pytest.fixture
def scenario(tmp_path):
    path = tmp_path / "case"
    answers = {
        "recipe": "vlan_broadcast", "chassis": "192.0.2.10", "frame_size": 128,
        "rate_fps": 100, "duration_sec": 5, "src_mac": "02:00:00:00:00:01",
        "vlan_broadcast_flows": [
            {"flow_id": "v10", "tx_port": "1/1/1", "vlan_id": 10,
             "receivers": {REQUIRED: {"role": "required", "vlan_id": None},
                           FORBIDDEN: {"role": "forbidden"}}},
        ],
    }
    assert main(["prepare", "--requirement", "VLAN 10 broadcast isolation",
                 "--answers", _json(tmp_path / "answers.json", answers),
                 "--out", str(path)]) == 0
    case = json.loads((path / "toolkit-case.json").read_text(encoding="utf-8"))
    flow = case["execution"]["vlan_broadcast_flows"][0]
    scope = {"run_id": "synthetic-1", "window_id": "trial-1", "flow_id": flow["flow_id"]}
    identity = {**scope, **{key: flow[key] for key in ("tx_port", "vlan_id", "src_mac", "dst_mac")}}
    evidence = {
        "schema_version": "1.0", "source": "synthetic",
        "case_id": case["case_id"], "revision": case["revision"], "run_id": scope["run_id"],
        "flows": {flow["flow_id"]: {
            **scope, "generator_state": "STOPPED", "tx": {**identity, "frames": 100},
            "rx": {
                REQUIRED: {**identity, "rx_port": REQUIRED, "complete_window": True,
                           "matched_frames": 100, "egress_vlan_id": None,
                           "expected_vlan_frames": 100},
                FORBIDDEN: {**identity, "rx_port": FORBIDDEN, "complete_window": True,
                            "matched_frames": 0},
            },
        }},
    }
    return str(path), case, evidence


@pytest.mark.parametrize(("port", "changes", "status", "reason"), [
    (FORBIDDEN, {"matched_frames": 1}, "FAIL", "forbidden_port_leakage"),
    (REQUIRED, {"matched_frames": 99, "expected_vlan_frames": 99}, "FAIL", "under_delivery"),
    (REQUIRED, {"expected_vlan_frames": 99}, "FAIL", "unexpected_egress_vlan"),
    (REQUIRED, {"matched_frames": 101}, "FAIL", "over_delivery"),
    (REQUIRED, {"matched_frames": 1}, "INCONCLUSIVE", "inconsistent_rx_counts"),
    (FORBIDDEN, {"matched_frames": False}, "INCONCLUSIVE", "missing_or_invalid_matched_frames"),
    (FORBIDDEN, {"complete_window": False}, "INCONCLUSIVE", "rx_window_coverage_unconfirmed"),
    (FORBIDDEN, {"window_id": "old"}, "INCONCLUSIVE", "rx_identity_or_window_mismatch"),
    (FORBIDDEN, {"flow_id": "other"}, "INCONCLUSIVE", "rx_identity_or_window_mismatch"),
])
def test_port_decisions(scenario, port, changes, status, reason):
    _, case, evidence = scenario
    evidence["flows"]["v10"]["rx"][port].update(changes)
    result = evaluate_vlan_evidence(case, evidence)
    row = next(row for row in result["flows"][0]["ports"] if row["port"] == port)
    assert result["synthetic_status"] == row["status"] == status
    assert reason in row.get("failures", []) or row.get("reason") == reason
    assert result["acceptance_status"] == "NOT_EVALUATED"


@pytest.mark.parametrize("defect", ["missing_port", "tx_zero", "stop", "source", "revision"])
def test_unusable_observation(scenario, defect):
    _, case, evidence = scenario
    flow = evidence["flows"]["v10"]
    if defect == "missing_port":
        del flow["rx"][FORBIDDEN]
    elif defect == "tx_zero":
        flow["tx"]["frames"] = 0
    elif defect == "stop":
        flow["generator_state"] = "RUNNING"
    elif defect == "source":
        evidence["source"] = "native"
    elif defect == "revision":
        evidence["revision"] += 1
    assert evaluate_vlan_evidence(case, evidence)["synthetic_status"] == "INCONCLUSIVE"


@pytest.mark.parametrize("duplicate_key", [FORBIDDEN, "matched_frames"])
def test_cli_rejects_duplicate_fields_that_hide_leakage(scenario, tmp_path, capsys, duplicate_key):
    case_path, case, evidence = scenario
    port = evidence["flows"]["v10"]["rx"][FORBIDDEN]
    port["matched_frames"] = 1
    assert evaluate_vlan_evidence(case, evidence)["synthetic_status"] == "FAIL"
    port["matched_frames"] = 0
    if duplicate_key == FORBIDDEN:
        clean = f'{json.dumps(FORBIDDEN)}: {json.dumps(port)}'
        leaking_port = {**port, "matched_frames": 1}
        conflict = f'{json.dumps(FORBIDDEN)}: {json.dumps(leaking_port)}'
    else:
        clean = '"matched_frames": 0'
        conflict = '"matched_frames": 1'
    raw = json.dumps(evidence)
    assert raw.count(clean) == 1
    path = tmp_path / "synthetic.json"
    path.write_text(raw.replace(clean, f"{conflict}, {clean}"), encoding="utf-8")
    target = tmp_path / "result"

    assert main(["replay-vlan-evidence", "--case", case_path, "--evidence", str(path),
                 "--out", str(target)]) == 2
    assert f"重复键 {duplicate_key!r}" in capsys.readouterr().err
    assert not target.exists()


def test_cli_and_mcp_replay(scenario, tmp_path, monkeypatch):
    case, case_doc, evidence = scenario

    def unexpected(*args, **kwargs):
        pytest.fail("synthetic replay started a device runner")

    monkeypatch.setattr(mcp_server, "run_generic", unexpected)
    tools = asyncio.run(mcp_server.mcp.list_tools())
    run_tool = next(tool for tool in tools if tool.name == "stc_orch_run")
    assert "synthetic_evidence" in run_tool.inputSchema["properties"]
    cli_target = tmp_path / "cli"
    assert main(["replay-vlan-evidence", "--case", case, "--evidence",
                 _json(tmp_path / "synthetic.json", evidence), "--out", str(cli_target)]) == 0
    cli_result = json.loads((cli_target / "vlan-replay.json").read_text(encoding="utf-8"))
    reply = asyncio.run(mcp_server.stc_orch_run(
        case=case, synthetic_evidence=evidence, out_dir=str(tmp_path / "mcp"),
    ))
    assert reply["ok"] and reply["status"] == "SYNTHETIC_REPLAY"
    assert reply["synthetic_status"] == cli_result["synthetic_status"] == "PASS"
    assert reply["measurement_status"] == "NOT_MEASURED"
    assert reply["acceptance_status"] == cli_result["acceptance_status"] == "NOT_EVALUATED"
    assert "等量漏帧与重复帧" in reply["user_message"]
    scope = cli_result["count_scope"]
    assert scope in case_doc["verdict_policy"]
    assert scope in (Path(case) / "toolkit-plan.md").read_text(encoding="utf-8")
    assert scope in reply["report_md"]
    assert Path(reply["files"]["report"]).is_file()
    assert Path(reply["files"]["vlan_replay"]).is_file()
    for kwargs in ({"case": case, "fake": False}, {"case": case, "background": True}, {}):
        denied = asyncio.run(mcp_server.stc_orch_run(synthetic_evidence=evidence, **kwargs))
        assert denied["error"]["code"] == "E_VLAN_REPLAY_SCOPE"

    rfc_case = tmp_path / "rfc"
    prepared = mcp_server.stc_orch_prepare(
        "RFC2544 吞吐测试，机箱 192.0.2.10，tx 1/1/1，rx 1/1/2，目的 MAC 02:00:00:00:00:02",
        out_dir=str(rfc_case),
    )
    assert prepared["ok"]
    denied = asyncio.run(mcp_server.stc_orch_run(case=str(rfc_case), synthetic_evidence=evidence))
    assert denied["error"]["code"] == "E_VLAN_CASE_REQUIRED"


def test_stdio_replays_raw_json_without_losing_duplicate_fields(scenario, tmp_path):
    case, _, evidence = scenario
    source = Path(__file__).resolve().parents[1] / "src"
    command = [sys.executable, "-m", "stc_orchestrator.mcp_server"]
    env = {**os.environ, "PYTHONPATH": str(source), "STC_OFFLINE_ONLY": "1"}
    raw = json.dumps(evidence, indent=2)
    clean_count = '"matched_frames": 0'
    assert raw.count(clean_count) == 1
    conflicting = raw.replace(clean_count, '"matched_frames": 1,\n' + clean_count)

    async def exercise():
        async with McpStdioClient(command, env=env, cwd=str(tmp_path)) as client:
            report_dir = tmp_path / "valid"
            result = await client.call("stc_orch_run", case=case, synthetic_evidence=raw,
                                       fake=True, out_dir=str(report_dir))
            assert result["synthetic_status"] == "PASS"
            doc = json.loads((report_dir / "vlan-replay.json").read_text(encoding="utf-8"))
            assert doc["observations"] == evidence
            with pytest.raises(McpClientError) as denied:
                await client.call("stc_orch_run", case=case, synthetic_evidence=raw, fake=False)
            assert denied.value.code == "E_VLAN_REPLAY_SCOPE"
            for malformed, diagnostic in ((conflicting, "重复键 'matched_frames'"),
                                          ("{", "JSON 解析失败"), ("null", "须为对象")):
                report_dir = tmp_path / "invalid"
                with pytest.raises(McpClientError) as rejected:
                    await client.call("stc_orch_run", case=case, synthetic_evidence=malformed,
                                      fake=True, out_dir=str(report_dir))
                assert rejected.value.code == "E_VLAN_EVIDENCE_INVALID"
                assert diagnostic in str(rejected.value)
                assert not report_dir.exists()

    asyncio.run(exercise())
