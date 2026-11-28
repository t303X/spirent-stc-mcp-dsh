"""Review-2 regression tests: case, report, verdict, intent and planner.

All tests are offline: the single end-to-end case uses the fake backend through a
real ``python -m spirent_mcp`` subprocess, everything else is synthetic.
"""
from __future__ import annotations

import asyncio
import sys

import pytest
from conftest import CATALOG_DIR, fake_server_env
from stc_orchestrator.case import build_case, render_case_md, write_case
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.executor import Executor, FrameSeries, RunResult, TrialEvidence
from stc_orchestrator.intent import IntentError, intent_from_dict
from stc_orchestrator.mcp_client import McpStdioClient
from stc_orchestrator.planner import PlanError, build_plan
from stc_orchestrator.report import render_report
from stc_orchestrator.verdict import DRY_RUN, EXEC_COMPLETED, INCONCLUSIVE, evaluate

INTENT = {
    "test_type": "rfc2544.throughput",
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "frame_sizes": [64],
    "duration_sec": 0.2,
    "rate_min": 1,
    "rate_max": 100,
    "link_speed_bps": 1_000_000_000,
}


def _plan(intent_data: dict | None = None):
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict(intent_data or INTENT)
    return intent, build_plan(intent, catalog)


def _trial(rate: float, stats: dict) -> TrialEvidence:
    return TrialEvidence(rate=rate, passed=True, loss_pct=0.0, apply={}, start={},
                         stats=stats, stop={"stopped": "confirmed"})


def _stats(per_port: list | None = None) -> dict:
    stats = {"tx_frames": 100, "rx_frames": 100, "loss_frames": 0, "loss_pct": 0.0}
    if per_port is not None:
        stats["per_port"] = per_port
    return stats


def _series(*, stop_confirmed: bool = True, best_rate: float | None = 100.0,
            per_port: list | None = None) -> FrameSeries:
    _, plan = _plan()
    rate = best_rate if best_rate is not None else 1.0
    flow = plan.flows_at(64, rate)[0]
    stats = _stats(per_port)
    frames = round(plan.duration_sec * 1_000_000_000 * rate / 100 / ((64 + 20) * 8))
    stats.update(tx_frames=frames, rx_frames=frames)
    if best_rate is None:
        stats.update(rx_frames=frames - 1, loss_frames=1, loss_pct=100 / frames)
    stats.update(generator_state="STOPPED", per_flow=[{
        "id": flow["name"], "tx_port": flow["tx_port"], "rx_port": flow["rx_ports"][0],
        "tx_frames": stats["tx_frames"], "rx_frames": stats["rx_frames"],
        "tx_duration_sec": plan.duration_sec,
        "loss_frames": stats["loss_frames"], "duplicate_frames": 0, "wrong_port_sig_frames": 0,
    }])
    trial = _trial(rate, stats)
    trial.passed = best_rate is not None
    trial.loss_pct = stats["loss_pct"]
    final = None
    if trial.passed:
        final = trial.to_dict()
        final_tx = round(plan.final_duration_sec * 1e9 * rate / 100 / ((64 + 20) * 8))
        final["stats"] = {**stats, "tx_frames": final_tx, "rx_frames": final_tx, "per_flow": [
            {**stats["per_flow"][0], "tx_frames": final_tx, "rx_frames": final_tx,
             "tx_duration_sec": plan.final_duration_sec}]}
    return FrameSeries(frame_size=64, best_rate=best_rate,
                       stop_confirmed=stop_confirmed, trials=[trial],
                       final_check=final)


def _result(series: FrameSeries, *, mode: str = "fake",
            env: dict | None = None) -> RunResult:
    _, plan = _plan()
    return RunResult(plan=plan, mode=mode, env=env or {"backend": "fake"},
                     discover={}, reserve={}, series=[series], errors=[],
                     started_at="t0", finished_at="t1", released=True)


# --- A1: case build / determinism / recipe hint -------------------------------

def test_case_id_is_stable_and_capture_recipe_is_hinted(tmp_path) -> None:
    intent, plan = _plan({**INTENT, "capture_ports": ["1/1/2"]})
    first = build_case(intent, plan.entry, plan)
    second = build_case(intent, plan.entry, plan)
    assert first["case_id"] == second["case_id"]
    assert first["case_id"].startswith("TC-RFC2544-THROUGHPUT-")

    recipes = {item["name"]: item["why"] for item in first["related_recipes"]}
    assert "capture_filter" in recipes
    assert "抓包" in recipes["capture_filter"]
    assert first["parameters"]["capture_ports"] == ["1/1/2"]

    fields = {item["field"]: item for item in first["evidence_fields"]}
    assert fields["per_port"]["source"] == "stc_stats.per_port"
    assert "逐端口" in fields["per_port"]["meaning"]
    assert fields["capture_files"]["source"] == "stc_stop.capture.files"

    paths = write_case(intent, plan.entry, plan, tmp_path)
    text = paths["case_md"].read_text(encoding="utf-8")
    assert "相关 toolkit 配方（仅专家/开发入口参考" in text
    assert "- `capture_filter`：本用例要抓包：配方给出 capture 配置、启停与保存顺序" in text
    assert "| `per_port` | `stc_stats.per_port` |" in text
    assert "| `capture_files` | `stc_stop.capture.files` |" in text


def test_case_without_capture_has_no_capture_recipe_or_field() -> None:
    intent, plan = _plan()
    case = build_case(intent, plan.entry, plan)
    assert case["related_recipes"] == []
    fields = {item["field"] for item in case["evidence_fields"]}
    assert "per_port" in fields
    assert "capture_files" not in fields
    text = render_case_md(case)
    assert "stc_api_recipe" not in text
    assert "capture_filter" not in text


# --- A2: per-port table in the report ---------------------------------------

def test_report_per_port_table_uses_the_last_trial() -> None:
    first = [{"port": "1/1/1", "tx_frames": 10, "rx_frames": 9},
             {"port": "1/1/2", "tx_frames": 0, "rx_frames": 10}]
    last = [{"port": "1/1/1", "tx_frames": 77, "rx_frames": 77},
            {"port": "1/1/2", "tx_frames": 0, "rx_frames": 77}]
    series = FrameSeries(frame_size=64, best_rate=100.0, stop_confirmed=True,
                         trials=[_trial(50.0, _stats(first)),
                                 _trial(100.0, _stats(last))])
    report = render_report(_result(series), evaluate(_result(series)))

    assert "### 逐端口计数（帧长 64B，速率 100 rate_pct）" in report
    assert "| 端口 | 发送帧 | 接收帧 |" in report
    assert "| 1/1/1 | 77 | 77 |" in report
    assert "| 1/1/2 | 0 | 77 |" in report
    assert "| 1/1/1 | 10 | 9 |" not in report
    assert report.index("## 5. 结果表") < report.index("逐端口计数") \
        < report.index("## 6. 判定结论")


def test_report_per_port_does_not_estimate_missing_or_invalid_counters() -> None:
    series = _series(per_port=[
        {"port": "1/1/1", "tx_frames": 77, "rx_frames": None},
        {"port": "1/1/2", "rx_frames": 0},
        {"port": "1/1/3", "tx_frames": -1, "rx_frames": -1},
    ])
    series.trials[0].stats["elapsed_sec"] = 1.0
    result = _result(series)
    report = render_report(result, evaluate(result))

    assert "| 1/1/1 | 77 | — |" in report
    assert "| 1/1/2 | — | 0 |" in report
    assert "| 1/1/3 | — | — |" in report
    estimates = [line for line in report.splitlines() if line.startswith("端口接收速率")]
    assert len(estimates) == 1
    assert estimates[0].endswith("1/1/2 0.0")


def test_report_omits_per_port_table_without_data() -> None:
    report = render_report(_result(_series()), evaluate(_result(_series())))
    assert "逐端口计数" not in report
    assert "发送帧" not in report

    empty_result = _result(_series(per_port=[]))
    empty = render_report(empty_result, evaluate(empty_result))
    assert "逐端口计数" not in empty


def test_fake_run_per_port_table_matches_last_trial() -> None:
    intent, plan = _plan()
    client = McpStdioClient([sys.executable, "-m", "spirent_mcp"],
                            env=fake_server_env(), call_timeout_sec=60)

    async def _go() -> RunResult:
        async with client:
            return await Executor(client, mode="fake", drain_margin_sec=0.2).run(plan)

    result = asyncio.run(_go())
    verdict = evaluate(result)
    assert verdict.status == DRY_RUN
    report = render_report(result, verdict)

    rows = result.series[0].trials[-1].stats["per_port"]
    assert {row["port"] for row in rows} == {"1/1/1", "1/1/2"}
    assert "### 逐端口计数（帧长" in report
    assert "| 端口 | 发送帧 | 接收帧 |" in report
    for row in rows:
        tx = int(row["tx_frames"])
        rx = int(row["rx_frames"])
        expected = f"| {row['port']} | {tx} | {rx} |"
        assert expected in report


# --- A3: verdict logic ignores per_port -------------------------------------

@pytest.mark.parametrize(
    ("mode", "env", "stop_confirmed", "best_rate", "expected"),
    [
        ("native", {"backend": "native"}, True, 100.0, EXEC_COMPLETED),
        ("native", {"backend": "native"}, True, None, EXEC_COMPLETED),
        ("fake", {"backend": "fake"}, True, 100.0, DRY_RUN),
        ("fake", {"backend": "fake"}, False, 100.0, INCONCLUSIVE),
    ],
)
def test_verdict_status_is_independent_of_per_port(mode, env, stop_confirmed,
                                                   best_rate, expected) -> None:
    per_port = [{"port": "1/1/1", "tx_frames": 100, "rx_frames": 100},
                {"port": "1/1/2", "tx_frames": 0, "rx_frames": 100}]
    plain = evaluate(_result(_series(stop_confirmed=stop_confirmed,
                                     best_rate=best_rate), mode=mode, env=env))
    rich = evaluate(_result(_series(stop_confirmed=stop_confirmed,
                                    best_rate=best_rate, per_port=per_port),
                            mode=mode, env=env))
    assert plain.status == expected
    assert rich.status == expected
    assert [item.status for item in plain.per_frame] == \
        [item.status for item in rich.per_frame]
    assert plain.per_frame[0].best_rate == rich.per_frame[0].best_rate


# --- A4: capture_ports validation -------------------------------------------

def test_capture_ports_accepts_test_ports_and_normalizes_to_tuple() -> None:
    intent = intent_from_dict({**INTENT, "capture_ports": ["1/1/2", "1/1/1"]})
    assert intent.capture_ports == ("1/1/2", "1/1/1")
    assert intent.to_dict()["capture_ports"] == ["1/1/2", "1/1/1"]
    assert intent_from_dict(INTENT).capture_ports is None


def test_capture_ports_rejects_duplicates() -> None:
    with pytest.raises(IntentError, match="重复"):
        intent_from_dict({**INTENT, "capture_ports": ["1/1/2", "1/1/2"]})


def test_capture_ports_rejects_ports_outside_the_case() -> None:
    with pytest.raises(IntentError, match="只能使用本用例端口"):
        intent_from_dict({**INTENT, "capture_ports": ["9/9/9"]})


@pytest.mark.parametrize("value", ["1/1/2", 7, {"1/1/2": True}, []])
def test_capture_ports_rejects_non_list_and_empty(value) -> None:
    with pytest.raises(IntentError, match="非空数组"):
        intent_from_dict({**INTENT, "capture_ports": value})


def test_capture_ports_rejects_bad_location_format() -> None:
    with pytest.raises(IntentError, match="capture_ports 端口格式"):
        intent_from_dict({**INTENT, "capture_ports": ["1/1"]})


# --- A5: catalog / planner ---------------------------------------------------

def test_catalog_loads_seven_method_cards() -> None:
    catalog = load_catalog(CATALOG_DIR)
    assert set(catalog) == {
        "rfc2544.throughput",
        "rfc2544.frame_loss_rate",
        "rfc2544.frame_loss_curve",
        "rfc2544.latency",
        "rfc2544.back_to_back",
        "rfc2889.forwarding_rate",
        "rfc2889.address_caching_capacity",
    }
    for method_id, entry in catalog.items():
        assert entry.method_id == method_id
        assert entry.feasibility in {"supported", "partial", "missing"}


def test_forwarding_rate_sweeps_explicit_load_points() -> None:
    catalog = load_catalog(CATALOG_DIR)
    entry = catalog["rfc2889.forwarding_rate"]
    assert entry.feasibility == "supported"
    assert entry.execution is not None
    base = {key: value for key, value in INTENT.items()
            if key not in ("rate_min", "rate_max")}
    intent = intent_from_dict({**base, "test_type": "rfc2889.forwarding_rate"})
    plan = build_plan(intent, catalog)
    assert plan.rate_key == "rate_pct"
    assert plan.search_kind == "sweep"
    assert plan.load_points == (10.0, 20.0, 30.0, 40.0, 50.0,
                                60.0, 70.0, 80.0, 90.0, 100.0)
    assert plan.rate_min == plan.rate_max == 100.0


def test_latency_is_supported_and_plans_throughput_then_samples() -> None:
    catalog = load_catalog(CATALOG_DIR)
    entry = catalog["rfc2544.latency"]
    assert entry.feasibility == "supported"
    assert entry.execution is not None
    intent = intent_from_dict({**INTENT, "test_type": "rfc2544.latency"})
    plan = build_plan(intent, catalog)
    assert plan.search_kind == "binary"
    assert plan.latency_samples == 20
    assert plan.rate_key == "rate_pct"


def test_address_caching_capacity_is_still_refused() -> None:
    catalog = load_catalog(CATALOG_DIR)
    entry = catalog["rfc2889.address_caching_capacity"]
    assert entry.execution is None
    intent = intent_from_dict({**INTENT, "test_type": "rfc2889.address_caching_capacity"})
    with pytest.raises(PlanError) as excinfo:
        build_plan(intent, catalog)
    assert "当前不可执行" in str(excinfo.value)
