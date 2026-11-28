"""Evaluate synthetic, flow-matched receive observations for saved VLAN cases."""
from __future__ import annotationsimport jsonfrom pathlib import Pathfrom typing import Anyfrom .case import CaseErrorfrom .verdict import FAIL, INCONCLUSIVE, PASSfrom .vlan_plan import COUNT_SCOPE
_IDENTITY_KEYS = ("tx_port", "vlan_id", "src_mac", "dst_mac")


def _unique_observation_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in pairs:
        if key in fields:
            raise CaseError(f"合成观测 JSON 出现重复键 {key!r}。",
                            code="E_VLAN_EVIDENCE_INVALID")
        fields[key] = value
    return fields


def load_vlan_evidence(path: Path) -> dict[str, Any]:
    """Read a UTF-8 file containing synthetic observations."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeError as exc:
        raise CaseError("合成观测文件需要 UTF-8 编码。",
                        code="E_VLAN_EVIDENCE_INVALID") from exc
    return parse_vlan_evidence(text)


def parse_vlan_evidence(text: str) -> dict[str, Any]:
    """Parse raw synthetic observations and reject duplicate fields at every level."""
    try:
        evidence = json.loads(text.removeprefix("\ufeff"),
                              object_pairs_hook=_unique_observation_fields)
    except json.JSONDecodeError as exc:
        raise CaseError(f"合成观测 JSON 解析失败（{exc}）。",
                        code="E_VLAN_EVIDENCE_INVALID") from exc
    if not isinstance(evidence, dict):
        raise CaseError("合成观测 JSON 须为对象。", code="E_VLAN_EVIDENCE_INVALID")
    return evidence


def evaluate_vlan_evidence(case: dict[str, Any], evidence: Any) -> dict[str, Any]:
    """Replay observations against a validated case without issuing a product verdict."""
    result: dict[str, Any] = {
        "case_id": case["case_id"],
        "revision": case["revision"],
        "evidence_source": "synthetic_replay",
        "synthetic_status": INCONCLUSIVE,
        "measurement_status": "NOT_MEASURED",
        "acceptance_status": "NOT_EVALUATED",
        "count_scope": COUNT_SCOPE,
        "flows": [],
    }
    plan = (case.get("execution") or {}).get("vlan_broadcast_flows")
    if not plan:
        raise CaseError("合成观测回放需要已保存的 VLAN 用例", code="E_VLAN_CASE_REQUIRED")
    if (not isinstance(evidence, dict) or evidence.get("schema_version") != "1.0"
            or evidence.get("source") != "synthetic"
            or evidence.get("case_id") != case["case_id"]
            or type(evidence.get("revision")) is not int
            or evidence["revision"] != case["revision"]):
        return {**result, "reason": "evidence_schema_source_or_case_mismatch"}
    observed = evidence.get("flows")
    run_id = evidence.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip() or not isinstance(observed, dict):
        return {**result, "reason": "invalid_run_or_flow_observations"}
    result["run_id"] = run_id
    expected_ids = {flow["flow_id"] for flow in plan}
    result["flows"] = rows = [
        _evaluate_flow(flow, observed.get(flow["flow_id"]), run_id) for flow in plan
    ]
    if set(observed) - expected_ids:
        return {**result, "reason": "unexpected_flow_observations"}
    result["synthetic_status"] = _combined_status(rows)
    return result


def _combined_status(rows: list[dict[str, Any]]) -> str:
    statuses = {row["status"] for row in rows}
    if not statuses or INCONCLUSIVE in statuses:
        return INCONCLUSIVE
    return FAIL if FAIL in statuses else PASS


def _same_identity(observation: dict[str, Any], expected: dict[str, Any]) -> bool:
    return all(
        key in observation and type(observation[key]) is type(value)
        and observation[key] == value
        for key, value in expected.items()
    )


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _evaluate_flow(flow: dict[str, Any], observation: Any, run_id: str) -> dict[str, Any]:
    flow_id = flow["flow_id"]
    result: dict[str, Any] = {
        "flow_id": flow_id, "status": INCONCLUSIVE, "ports": [],
    }
    if not isinstance(observation, dict):
        return {**result, "reason": "missing_flow_observation"}
    window_id = observation.get("window_id")
    if not isinstance(window_id, str) or not window_id.strip():
        return {**result, "reason": "missing_window_identity"}
    scope = {"run_id": run_id, "window_id": window_id, "flow_id": flow_id}
    result["window_id"] = window_id
    if not _same_identity(observation, scope) or observation.get("generator_state") != "STOPPED":
        return {**result, "reason": "flow_scope_or_stop_unconfirmed"}
    traffic_identity = {key: flow[key] for key in _IDENTITY_KEYS}
    tx = observation.get("tx")
    if not isinstance(tx, dict) or not _same_identity(tx, {**scope, **traffic_identity}):
        return {**result, "reason": "tx_identity_or_window_mismatch"}
    count = tx.get("frames")
    if not _count(count) or count == 0:
        return {**result, "reason": "missing_or_nonpositive_tx"}
    result["tx_frames"] = count
    receivers = flow["receivers"]
    rx = observation.get("rx")
    if not isinstance(rx, dict):
        return {**result, "reason": "missing_rx_observations"}
    result["ports"] = ports = [
        _evaluate_port(port, expected, rx.get(port), {**scope, **traffic_identity}, count)
        for port, expected in receivers.items()
    ]
    if set(rx) - set(receivers):
        return {**result, "reason": "unexpected_rx_ports"}
    result["status"] = _combined_status(ports)
    return result


def _evaluate_port(
    port: str, expected: dict[str, Any], rx: Any, identity: dict[str, Any], tx_frames: int,
) -> dict[str, Any]:
    role = expected["role"]
    result = {"port": port, "role": role, "status": INCONCLUSIVE}
    if not isinstance(rx, dict) or not _same_identity(rx, {**identity, "rx_port": port}):
        return {**result, "reason": "rx_identity_or_window_mismatch"}
    if rx.get("complete_window") is not True:
        return {**result, "reason": "rx_window_coverage_unconfirmed"}
    total = rx.get("matched_frames")
    if not _count(total):
        return {**result, "reason": "missing_or_invalid_matched_frames"}
    result["matched_frames"] = total
    if role == "forbidden":
        return {**result, "status": FAIL, "reason": "forbidden_port_leakage"} if total else {
            **result, "status": PASS,
        }
    vlan_id = expected["vlan_id"]
    result["expected_egress_vlan_id"] = vlan_id
    correct = rx.get("expected_vlan_frames")
    if not _same_identity(rx, {"egress_vlan_id": vlan_id}) or not _count(correct):
        return {**result, "reason": "missing_or_invalid_egress_vlan_observation"}
    if correct > total:
        return {**result, "reason": "inconsistent_rx_counts"}
    result["expected_vlan_frames"] = correct
    failures = []
    if correct < tx_frames:
        failures.append("under_delivery")
    if total > tx_frames:
        failures.append("over_delivery")
    if total > correct:
        failures.append("unexpected_egress_vlan")
    return {**result, "status": FAIL if failures else PASS, "failures": failures}


def write_vlan_replay(
    case: dict[str, Any], evidence: Any, target: Path,
) -> tuple[dict[str, Any], str, dict[str, str]]:
    """Save the supplied synthetic observations and replay assessment."""
    result = evaluate_vlan_evidence(case, evidence)
    lines = [
        "# VLAN 流量合成观测回放", "",
        f"- 用例 {result['case_id']} · r{result['revision']}",
        f"- 合成逐口计数结果 {result['synthetic_status']}",
        f"- 测量状态 {result['measurement_status']}",
        f"- 产品验收 {result['acceptance_status']}",
        "", result["count_scope"], "",
    ]
    if reason := result.get("reason"):
        lines.append(f"- 回放证据缺口 `{reason}`")
    for flow in result["flows"]:
        lines.extend([f"## 流 {flow['flow_id']}", "", f"- 合成结果 {flow['status']}"])
        if "tx_frames" in flow:
            lines.append(f"- 实际模拟 TX 帧数 {flow['tx_frames']}")
        if reason := flow.get("reason"):
            lines.append(f"- 流证据缺口 `{reason}`")
        for port in flow["ports"]:
            lines.append(f"- 端口 {port['port']} · {port['role']} · {port['status']} "
                         f"`{json.dumps(port, ensure_ascii=False)}`")
        lines.append("")
    lines.extend(["输入观测及逐口判据见 vlan-replay.json。", ""])
    report = "\n".join(lines)
    target.mkdir(parents=True, exist_ok=True)
    evidence_path = target / "vlan-replay.json"
    report_path = target / "vlan-replay.md"
    evidence_path.write_text(
        json.dumps({**result, "observations": evidence}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    report_path.write_text(report, encoding="utf-8")
    return result, report, {"vlan_replay": str(evidence_path), "report": str(report_path)}
