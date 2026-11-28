"""Unit tests for the generated test-case document (no MCP, no chassis)."""
from __future__ import annotations

from pathlib import Path

import pytest
from conftest import CATALOG_DIR
from stc_orchestrator.case import (
    CaseError,
    build_case,
    load_case,
    plan_from_case,
    validate_case,
    write_case,
)
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.intent import intent_from_dict
from stc_orchestrator.planner import build_plan

INTENT = {
    "test_type": "rfc2544.throughput",
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "frame_sizes": [64, 512],
    "duration_sec": 0.3,
}


def _plan():
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict(INTENT)
    return intent, build_plan(intent, catalog)


def test_case_has_course_fields_and_topology() -> None:
    intent, plan = _plan()
    case = build_case(intent, plan.entry, plan)
    for key in ("case_id", "title", "objective", "complexity", "platform",
                "topology_mermaid", "steps", "pass_criteria", "evidence_fields",
                "parameters", "feasibility"):
        assert key in case
    assert case["case_id"].startswith("TC-RFC2544-THROUGHPUT-")
    assert case["platform"].startswith("Spirent TestCenter")
    assert "flowchart LR" in case["topology_mermaid"]
    assert case["parameters"]["frame_sizes"] == [64, 512]
    expressions = " ".join(item["expression"] for item in case["pass_criteria"])
    assert "rx_frames" in expressions


def test_case_markdown_sections_and_evidence(tmp_path: Path) -> None:
    intent, plan = _plan()
    paths = write_case(intent, plan.entry, plan, tmp_path)
    text = paths["case_md"].read_text(encoding="utf-8")
    for section in ("## 1. 用例信息", "## 2. 测试拓扑", "## 3. 环境与前置条件",
                    "## 4. 测试参数", "## 5. 测试步骤", "## 6. 通过判据",
                    "## 7. 证据字段", "## 8. 风险与限制",
                    "## 9. 输入快照（执行以此为准）"):
        assert section in text
    for field_name in ("tx_frames", "rx_frames", "loss_frames",
                       "generator_state", "stopped", "evidence", "per_port"):
        assert field_name in text
    assert "| 用例版本 | rev 1（" in text
    assert "规格哈希" not in text
    assert "DRY-RUN" in text
    assert paths["case_json"].is_file()
    assert paths["topology"].is_file()


def test_case_suggests_toolkit_recipes(tmp_path: Path) -> None:
    """Capture intents point at the matching toolkit recipe."""
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({**INTENT, "capture_ports": ["1/1/2"]})
    plan = build_plan(intent, catalog)
    case = build_case(intent, plan.entry, plan)
    names = [item["name"] for item in case["related_recipes"]]
    assert "capture_filter" in names
    paths = write_case(intent, plan.entry, plan, tmp_path)
    text = paths["case_md"].read_text(encoding="utf-8")
    assert "相关 toolkit 配方（仅专家/开发入口参考" in text
    assert "`capture_filter`" in text


def test_forwarding_rate_case_suggests_per_port_recipe() -> None:
    """RFC2889 forwarding-rate cases point at the per-port-stats recipe."""
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({
        "test_type": "rfc2889.forwarding_rate",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
        "frame_sizes": [64],
        "duration_sec": 0.2,
    })
    plan = build_plan(intent, catalog)
    case = build_case(intent, plan.entry, plan)
    names = [item["name"] for item in case["related_recipes"]]
    assert names == ["per_port_stats"]


def test_back_to_back_case_steps_use_burst_size() -> None:
    """B2B cases describe burst_size starts, not duration+drain."""
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({
        "test_type": "rfc2544.back_to_back",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
        "frame_sizes": [64],
        "duration_sec": 0.2,
    })
    plan = build_plan(intent, catalog)
    case = build_case(intent, plan.entry, plan)
    steps = {item["id"]: item["detail"] for item in case["steps"]}
    assert "burst_size=N" in steps["M3"]
    assert "duration_sec=" not in steps["M3"]
    assert "tx 应等于请求的 burst_size" in steps["M4"]


def test_case_records_revision_and_input_snapshot() -> None:
    """Schema v2 stores the requirement and answers instead of a spec hash."""
    intent, plan = _plan()
    answers = {"dst_mac": "00:10:94:00:00:02"}
    case = build_case(intent, plan.entry, plan, requirement="吞吐测试",
                      answers=answers)
    assert case["schema_version"] == "2.2"
    assert case["case_kind"] == "method"
    assert case["revision"] == 1
    assert case["created_at"]
    assert case["requirement"] == "吞吐测试"
    assert case["answers"] == answers
    assert "spec_hash" not in case
    validate_case(case)


def test_revision_is_explicit_and_must_be_positive() -> None:
    intent, plan = _plan()
    first = build_case(intent, plan.entry, plan, revision=1)
    second = build_case(intent, plan.entry, plan, revision=2)
    assert first["revision"] == 1 and second["revision"] == 2
    assert first["case_id"] == second["case_id"]
    for bad in (0, -1, True, "1", 1.5):
        with pytest.raises(CaseError, match="revision"):
            validate_case({**first, "revision": bad})


@pytest.mark.parametrize("patch", [
    {"schema_version": "1.0"},
    {"spec_hash": "0" * 64},
], ids=["schema_1_0", "spec_hash"])
def test_old_case_format_is_rejected(patch: dict) -> None:
    intent, plan = _plan()
    case = {**build_case(intent, plan.entry, plan), **patch}
    with pytest.raises(CaseError, match="旧版用例"):
        validate_case(case)


def test_plan_from_case_rejects_parameter_mismatch() -> None:
    catalog = load_catalog(CATALOG_DIR)
    intent, plan = _plan()
    case = build_case(intent, plan.entry, plan)
    rebuilt_intent, rebuilt_plan = plan_from_case(case, catalog)
    assert rebuilt_intent.tx_port == intent.tx_port
    assert rebuilt_plan.duration_sec == plan.duration_sec
    case["parameters"]["duration_sec"] = plan.duration_sec + 1
    with pytest.raises(CaseError) as excinfo:
        plan_from_case(case, catalog)
    assert excinfo.value.code == "E_CASE_STALE"
    message = str(excinfo.value)
    assert "不一致" in message and "重新运行 prepare" in message


def test_plan_from_case_rejects_unknown_method() -> None:
    catalog = load_catalog(CATALOG_DIR)
    intent, plan = _plan()
    case = {**build_case(intent, plan.entry, plan), "method_id": "no.such.card"}
    with pytest.raises(CaseError) as excinfo:
        plan_from_case(case, catalog)
    assert excinfo.value.code == "E_CASE_STALE"


def test_missing_fields_and_bad_schema_are_invalid() -> None:
    intent, plan = _plan()
    case = build_case(intent, plan.entry, plan)
    broken = {key: value for key, value in case.items() if key != "steps"}
    with pytest.raises(CaseError, match="缺少字段"):
        validate_case(broken)
    with pytest.raises(CaseError, match="schema_version"):
        validate_case({**case, "schema_version": "9.9"})
    with pytest.raises(CaseError, match="case_kind"):
        validate_case({**case, "case_kind": "toolkit"})


def test_load_case_accepts_file_or_directory(tmp_path: Path) -> None:
    intent, plan = _plan()
    paths = write_case(intent, plan.entry, plan, tmp_path)
    from_file = load_case(paths["case_json"])
    from_dir = load_case(tmp_path)
    assert from_file["case_id"] == from_dir["case_id"]
    assert from_file["revision"] == from_dir["revision"] == 1
    assert from_dir["case_id"].startswith("TC-RFC2544-THROUGHPUT-")
    text = paths["case_md"].read_text(encoding="utf-8")
    assert "规格哈希" not in text
    assert "用例版本 | rev 1" in text
