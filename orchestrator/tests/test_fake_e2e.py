"""End-to-end fake-backend tests: real MCP server subprocess, no chassis."""
from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import CATALOG_DIR, fake_server_env
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.executor import Executor, FrameSeries, RunResult, TrialEvidence
from stc_orchestrator.intent import IntentError, intent_from_dict
from stc_orchestrator.mcp_client import McpClientError, McpStdioClient
from stc_orchestrator.planner import build_plan
from stc_orchestrator.report import write_report
from stc_orchestrator.verdict import DRY_RUN, FAIL, INCONCLUSIVE, PASS, evaluate

FAKE_INTENT = {
    "test_type": "rfc2544.throughput",
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "frame_sizes": [64, 512],
    "duration_sec": 0.2,
    "rate_min": 1,
    "rate_max": 100,
    "dst_mac": "00:10:94:00:00:02",
}


def _client() -> McpStdioClient:
    return McpStdioClient([sys.executable, "-m", "spirent_mcp"],
                          env=fake_server_env(), call_timeout_sec=60)


def _run_plan(plan) -> RunResult:
    async def _go() -> RunResult:
        async with _client() as client:
            executor = Executor(client, mode="fake", drain_margin_sec=0.2)
            return await executor.run(plan)

    return asyncio.run(_go())


def _run_fake(intent_data: dict) -> tuple[RunResult, object]:
    intent = intent_from_dict(intent_data)
    plan = build_plan(intent, load_catalog(CATALOG_DIR))
    result = _run_plan(plan)
    return result, evaluate(result)


def test_warmup_sends_a_short_flow_before_measurement() -> None:
    """warmup_sec>0 sends a discarded flow first (reverse MAC learning)."""
    intent = intent_from_dict({**FAKE_INTENT, "frame_sizes": [64],
                               "duration_sec": 0.1})
    plan = replace(build_plan(intent, load_catalog(CATALOG_DIR)),
                   warmup_sec=0.05)
    result = _run_plan(plan)
    assert result.warmup is not None
    assert result.warmup["stop_confirmed"] is True
    assert result.warmup["stop"]["stopped"] == "confirmed"
    assert result.warmup["stats"]["tx_frames"] > 0
    assert result.series and result.series[0].best_rate == 100


def test_fake_throughput_end_to_end_passes_and_writes_report(tmp_path: Path) -> None:
    result, verdict = _run_fake(FAKE_INTENT)
    assert verdict.status == DRY_RUN
    # FakeBackend must never claim PASS, not even in the machine-readable per-frame rows.
    assert verdict.per_frame[0].status == DRY_RUN
    assert result.released is True
    assert [item.frame_size for item in result.series] == [64, 512]
    for series in result.series:
        assert series.stop_confirmed is True
        assert series.best_rate == 100
        assert series.trials[0].stats["loss_frames"] == 0
        assert series.trials[0].stop["stopped"] == "confirmed"
        assert series.final_check is not None
        assert series.final_check["passed"] is True
        assert series.final_check["stop"]["stopped"] == "confirmed"

    paths = write_report(result, verdict, tmp_path)
    report = paths["report"].read_text(encoding="utf-8")
    for section in ("## 1. 概述", "## 2. 拓扑", "## 3. 环境", "## 4. 方法与参数",
                    "## 5. 结果表", "## 6. 判定结论", "## 7. 附录"):
        assert section in report
    assert "DRY-RUN" in report
    assert "| 64B | DRY-RUN |" in report
    assert "| 64B | PASS |" not in report
    assert "127.0.0.1" in report
    assert "逐端口计数" in report
    assert "| 帧长 | 状态 | 最佳速率 | 最终复测 | 依据 |" in report
    assert "端口接收速率（fps" in report
    assert "| 端口 | 发送帧 | 接收帧 |" in report
    series = result.series[-1]
    best = next(
        (item for item in series.trials if item.rate == series.best_rate),
        series.trials[-1],
    )
    rows = best.stats["per_port"]
    by_port = {row["port"]: row for row in rows}
    assert by_port["1/1/1"]["tx_frames"] > 0
    assert by_port["1/1/2"]["rx_frames"] > 0
    for row in rows:
        assert f"| {row['port']} | {row['tx_frames']} | {row['rx_frames']} |" in report
    assert paths["evidence"].is_file()
    assert paths["topology"].is_file()


def test_final_check_failure_is_inconclusive() -> None:
    """A selected working point that cannot be reproduced must not be a PASS."""
    result, _verdict = _run_fake({**FAKE_INTENT, "frame_sizes": [64]})
    series = result.series[0]
    assert series.final_check is not None
    series.final_check = {"rate": series.best_rate, "passed": False,
                          "stop_confirmed": True, "stats": {}}
    verdict = evaluate(result)
    assert verdict.per_frame[0].status == INCONCLUSIVE
    assert "最终复测未通过" in verdict.per_frame[0].reason


def test_fake_forwarding_rate_sweeps_load_points(tmp_path: Path) -> None:
    result, verdict = _run_fake({
        "test_type": "rfc2889.forwarding_rate",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
        "frame_sizes": [64],
        "duration_sec": 0.2,
    })
    assert verdict.status == DRY_RUN
    series = result.series[0]
    assert len(series.trials) == 10
    assert [trial.rate for trial in series.trials] == [
        10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
    assert all(trial.passed for trial in series.trials)
    assert series.best_rate == 100.0
    paths = write_report(result, verdict, tmp_path)
    report = paths["report"].read_text(encoding="utf-8")
    assert "负载扫描" in report
    assert "最高零丢包负载" in report


def test_fake_frame_loss_rate_single_point() -> None:
    result, verdict = _run_fake({**FAKE_INTENT,
                                 "test_type": "rfc2544.frame_loss_rate",
                                 "frame_sizes": [64], "duration_sec": 0.3,
                                 "rate_min": 20, "rate_max": 20})
    assert verdict.status == DRY_RUN
    assert len(result.series) == 1
    assert result.series[0].best_rate == 20.0
    assert len(result.series[0].trials) == 1
    assert result.series[0].trials[0].rate == result.plan.flow_at(64, 20)["rate_pct"]


def test_fake_latency_card_samples_at_best_rate(tmp_path: Path) -> None:
    """RFC2544 §26.2 card: throughput search, then latency samples at best_rate."""
    result, verdict = _run_fake({**FAKE_INTENT,
                                 "test_type": "rfc2544.latency",
                                 "frame_sizes": [64], "duration_sec": 0.1})
    assert verdict.status == DRY_RUN
    series = result.series[0]
    assert series.best_rate == 100.0
    assert len(series.latency_samples) == 20
    assert all(sample["avg_us"] is not None for sample in series.latency_samples)
    assert any("时延" in note for note in verdict.notes)
    paths = write_report(result, verdict, tmp_path)
    report = paths["report"].read_text(encoding="utf-8")
    assert "时延采样" in report
    assert "平均时延(us)" in report


def test_fake_back_to_back_finds_max_burst(tmp_path: Path) -> None:
    """RFC2544 §26.4 card: binary search the max zero-loss burst length."""
    intent = {key: value for key, value in FAKE_INTENT.items()
              if key not in ("rate_min", "rate_max")}
    result, verdict = _run_fake({**intent,
                                 "test_type": "rfc2544.back_to_back",
                                 "frame_sizes": [64], "duration_sec": 0.1})
    assert verdict.status == DRY_RUN
    series = result.series[0]
    assert series.best_rate == 20.0  # FakeBackend max_burst_frames
    assert series.burst_outcome == "converged"
    assert any(trial.rate == 21 and not trial.passed for trial in series.trials)
    assert series.final_check and series.final_check["passed"]
    assert all(trial.rate is not None for trial in series.trials)
    assert "20 帧" in verdict.summary
    paths = write_report(result, verdict, tmp_path)
    report = paths["report"].read_text(encoding="utf-8")
    assert "收敛突发：**20 帧**" in report
    assert "搜索收敛并复测确认" in report
    assert "突发帧数" in report


def test_fake_capture_flows_into_report(tmp_path: Path, monkeypatch) -> None:
    """Capture requested in the intent reaches stc_start and the report."""
    monkeypatch.setenv("STC_OUTPUT_DIR", str(tmp_path))
    result, verdict = _run_fake({**FAKE_INTENT, "frame_sizes": [64],
                                 "capture_ports": ["1/1/2"]})
    assert verdict.status == DRY_RUN
    trial = result.series[0].trials[0]
    assert trial.start["capture"] == {"ports": ["1/1/2"], "state": "CAPTURING"}
    capture = trial.stop["capture"]
    assert capture["source"] == "fake"
    assert capture["files"] and capture["pkt_count"] > 0
    paths = write_report(result, verdict, tmp_path / "out")
    report = paths["report"].read_text(encoding="utf-8")
    assert "抓包文件" in report
    assert capture["files"][0] in report


def test_capture_ports_must_belong_to_case() -> None:
    with pytest.raises(IntentError):
        intent_from_dict({**FAKE_INTENT, "capture_ports": ["9/9/9"]})


def test_stop_unconfirmed_is_inconclusive_never_pass() -> None:
    result = _synthetic_result(stop_confirmed=False)
    verdict = evaluate(result)
    assert verdict.status == INCONCLUSIVE
    assert verdict.per_frame[0].status == INCONCLUSIVE
    assert "STOPPED" in verdict.per_frame[0].reason


def test_no_passing_rate_is_fail() -> None:
    result = _synthetic_result(best_rate=None)
    verdict = evaluate(result)
    assert verdict.status == DRY_RUN
    assert verdict.acceptance_status == "NOT_EVALUATED"
    assert verdict.per_frame[0].status == FAIL


def test_error_envelope_is_inconclusive() -> None:
    result = _synthetic_result(best_rate=100.0)
    result.errors.append({"stage": "apply", "code": "E_LICENSE_MISSING"})
    assert evaluate(result).status == INCONCLUSIVE


def test_native_request_but_fake_backend_is_inconclusive() -> None:
    result = _synthetic_result(best_rate=100.0, mode="native", env={"backend": "fake"})
    verdict = evaluate(result)
    assert verdict.status == INCONCLUSIVE
    assert any("backend=fake" in note for note in verdict.notes)


@pytest.mark.parametrize("environment", [{}, {"backend": "fake"}, {"backend": None}])
def test_native_backend_must_be_attested_before_discovery(environment):
    class UnknownBackend:
        async def call(self, tool):
            assert tool == "stc_env"
            return environment

    plan = build_plan(intent_from_dict(FAKE_INTENT), load_catalog(CATALOG_DIR))
    result = asyncio.run(Executor(UnknownBackend(), mode="native").run(plan))
    assert result.errors[0]["code"] == "E_BACKEND_UNCONFIRMED"
    assert not result.series
    assert evaluate(result).measurement_status == INCONCLUSIVE


def test_fake_backend_clean_run_is_dry_run_not_pass() -> None:
    result = _synthetic_result(best_rate=100.0, mode="fake", env={"backend": "fake"})
    assert evaluate(result).status == DRY_RUN


class _BrokenClient:
    """Client whose discovery fails like an unreachable chassis."""

    async def call(self, tool: str, **kwargs: object) -> dict:
        if tool == "stc_env":
            return {"ok": True, "backend": "native",
                    "native_verified_ops": ["directional_stats"]}
        raise McpClientError("Failed to connect to chassis", tool=tool,
                             envelope={"ok": False, "error": {"code": "E_TCL_ERROR"}})


def test_setup_failure_returns_inconclusive_report(tmp_path: Path) -> None:
    intent = intent_from_dict(FAKE_INTENT)
    plan = build_plan(intent, load_catalog(CATALOG_DIR))
    result = asyncio.run(Executor(_BrokenClient(), mode="native").run(plan))
    assert result.errors and not result.series and result.released is False
    verdict = evaluate(result)
    assert verdict.status == INCONCLUSIVE
    assert "端口预留未确认释放" not in verdict.notes
    paths = write_report(result, verdict, tmp_path)
    assert paths["report"].exists() and paths["evidence"].exists()


def _synthetic_result(*, stop_confirmed: bool = True,
                      best_rate: float | None = 100.0,
                      mode: str = "fake",
                      env: dict[str, str] | None = None) -> RunResult:
    intent = intent_from_dict({**FAKE_INTENT, "frame_sizes": [64]})
    plan = build_plan(intent, load_catalog(CATALOG_DIR))
    series = [FrameSeries(frame_size=64, best_rate=best_rate,
                          stop_confirmed=stop_confirmed, trials=[])]
    return RunResult(plan=plan, mode=mode, env=env or {}, discover={}, reserve={},
                     series=series, errors=[], started_at="t0", finished_at="t1",
                     released=True)


class _StatsClient:
    """Client that returns a caller-supplied stats envelope."""

    def __init__(self, stats: dict) -> None:
        self.stats = stats
        self.flow = None

    async def call(self, tool: str, **kwargs: object) -> dict:
        if tool == "stc_env":
            return {"ok": True, "backend": "fake"}
        if tool == "stc_discover":
            return {"ok": True, "session_id": "s1", "chassis": "127.0.0.1",
                    "ports": ["1/1/1", "1/1/2"], "licenses": []}
        if tool == "stc_reserve":
            return {"ok": True, "action": kwargs.get("action", "reserve"),
                    "session_id": "s1", "reservation_id": "r1",
                    "ports": ["1/1/1", "1/1/2"]}
        if tool == "stc_apply":
            self.flow = kwargs["flows"][0]
            return {"ok": True, "session_id": "s1", "traffic_id": "t1",
                    "reservation_id": "r1", "flow_count": 1,
                    "status": "APPLIED"}
        if tool == "stc_start":
            return {"ok": True, "traffic_id": "t1", "session_id": "s1",
                    "status": "RUNNING", "duration_sec": 0.2}
        if tool == "stc_stats":
            return dict(self.stats)
        if tool == "stc_stop":
            return {"ok": True, "traffic_id": "t1", "session_id": "s1",
                    "stopped": "confirmed",
                    "evidence": "Generator.State=STOPPED", "manual_steps": []}
        if tool == "stc_panic":
            return {"stopped": "unconfirmed", "manual_steps": ["检查发生器"]}
        raise AssertionError(tool)


def _flow_row(flow, tx: int, rx: int, **fields) -> dict:
    return {"id": flow["name"], "tx_port": flow["tx_port"], "rx_port": flow["rx_ports"][0],
            "tx_frames": tx, "rx_frames": rx, "loss_frames": tx - rx,
            "duplicate_frames": 0, "wrong_port_sig_frames": 0, **fields}


def _run_stats(stats: dict) -> tuple[RunResult, object]:
    intent = intent_from_dict({**FAKE_INTENT, "frame_sizes": [64]})
    plan = replace(build_plan(intent, load_catalog(CATALOG_DIR)), warmup_sec=0)
    result = asyncio.run(Executor(_StatsClient(stats), mode="fake",
                                  drain_margin_sec=0.0).run(plan))
    return result, evaluate(result)


def test_missing_stats_fields_are_not_treated_as_zero_loss() -> None:
    result, verdict = _run_stats({
        "ok": True, "generator_state": "STOPPED", "elapsed_sec": 1.0,
        "tx_frames": 1000, "rx_frames": 1000,
    })
    codes = [error["code"] for error in result.errors]
    assert "E_STATS_INCOMPLETE" in codes
    assert verdict.status == INCONCLUSIVE
    assert result.series[0].best_rate is None


def test_zero_tx_stats_are_not_treated_as_pass() -> None:
    result, verdict = _run_stats({
        "ok": True, "generator_state": "STOPPED", "elapsed_sec": 1.0,
        "tx_frames": 0, "rx_frames": 0, "loss_frames": 0, "loss_pct": 0.0,
    })
    codes = [error["code"] for error in result.errors]
    assert "E_STATS_EMPTY" in codes
    assert verdict.status == INCONCLUSIVE
    assert result.series[0].best_rate is None


class _LossAboveClient(_StatsClient):
    """Client that loses frames above a simulated rate boundary (descend branch)."""

    def __init__(self, boundary: float = 70.0) -> None:
        super().__init__({})
        self.boundary = boundary
        self.rate = 100.0

    async def call(self, tool: str, **kwargs: object) -> dict:
        if tool == "stc_apply":
            flows = kwargs.get("flows") or []
            self.rate = float(flows[0].get("rate_pct", 1))  # type: ignore[index]
        if tool == "stc_stats":
            tx = max(1, int(self.rate * 10))
            passed = self.rate <= self.boundary
            rx = tx if passed else 0
            return {"ok": True, "generator_state": "STOPPED", "elapsed_sec": 1.0,
                    "tx_frames": tx, "rx_frames": rx,
                    "loss_frames": tx - rx, "loss_pct": 0.0 if passed else 100.0,
                    "per_flow": [_flow_row(self.flow, tx, rx)]}
        return await super().call(tool, **kwargs)


def test_bisection_descends_and_finds_the_loss_boundary() -> None:
    intent = intent_from_dict({**FAKE_INTENT, "frame_sizes": [64]})
    plan = replace(build_plan(intent, load_catalog(CATALOG_DIR)), warmup_sec=0)
    result = asyncio.run(Executor(_LossAboveClient(), mode="fake",
                                  drain_margin_sec=0.0).run(plan))
    series = result.series[0]
    assert series.best_rate is not None
    assert series.best_rate <= 70.0
    assert any(not trial.passed for trial in series.trials)
    assert len(series.trials) >= 3
    assert evaluate(result).status == "DRY-RUN"


@pytest.mark.parametrize("boundary, expected", [(1.0, 1.0), (0.0, None)])
def test_bisection_verifies_lower_endpoint_within_trial_budget(boundary, expected) -> None:
    plan = replace(build_plan(intent_from_dict({**FAKE_INTENT, "frame_sizes": [64]}),
                              load_catalog(CATALOG_DIR)), warmup_sec=0)
    result = asyncio.run(Executor(_LossAboveClient(boundary), mode="fake",
                                  sleep=_no_wait).run(plan))
    series = result.series[0]
    assert [trial.rate for trial in series.trials[:2]] == [100, 1]
    assert len(series.trials) <= plan.max_rounds
    assert series.best_rate == expected
    if expected is not None:
        assert series.final_check["rate"] == 1
        assert series.final_check["passed"]


async def _no_wait(_duration: float) -> None:
    pass


def test_fake_forwarding_rate_sweep_captures_ports(tmp_path: Path) -> None:
    """The sweep branch must carry capture_ports instead of silently dropping them."""
    result, verdict = _run_fake({
        "test_type": "rfc2889.forwarding_rate",
        "chassis": "127.0.0.1",
        "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"],
        "frame_sizes": [64],
        "duration_sec": 0.2,
        "capture_ports": ["1/1/2"],
    })
    assert verdict.status == DRY_RUN
    capture = result.series[0].trials[0].stop.get("capture") or {}
    assert capture.get("source") == "fake"
    assert capture.get("files")
    report = write_report(result, verdict, tmp_path)["report"].read_text(encoding="utf-8")
    assert "抓包文件" in report


def test_report_per_port_table_covers_every_frame_size(tmp_path: Path) -> None:
    """G10: the per-port section must not silently drop the first frame size."""
    result, verdict = _run_fake({**FAKE_INTENT, "frame_sizes": [64, 512]})
    paths = write_report(result, verdict, tmp_path)
    text = paths["report"].read_text(encoding="utf-8")
    assert "帧长 64B" in text and "帧长 512B" in text



class _RecordingStatsClient(_StatsClient):
    """Record tool order so the stop -> final-stats sequence can be asserted."""

    def __init__(self) -> None:
        super().__init__({
            "ok": True, "generator_state": "STOPPED", "elapsed_sec": 1.0,
            "tx_frames": 1000, "rx_frames": 1000,
            "loss_frames": 0, "loss_pct": 0.0,
        })
        self.calls: list[str] = []

    async def call(self, tool: str, **kwargs: object) -> dict:
        self.calls.append(tool)
        receipt = await super().call(tool, **kwargs)
        if tool == "stc_stats":
            receipt["per_flow"] = [_flow_row(self.flow, 1000, 1000)]
        return receipt


def test_final_stats_snapshot_is_read_after_confirmed_stop() -> None:
    intent = intent_from_dict({**FAKE_INTENT, "frame_sizes": [64]})
    plan = build_plan(intent, load_catalog(CATALOG_DIR))
    client = _RecordingStatsClient()
    result = asyncio.run(Executor(client, mode="fake",
                                  drain_margin_sec=0.0).run(plan))
    trials = result.series[0].trials
    assert trials
    for trial in trials:
        assert trial.stats_before_stop is not None
    stop_positions = [index for index, tool in enumerate(client.calls)
                      if tool == "stc_stop"]
    assert stop_positions
    for position in stop_positions:
        assert client.calls[position + 1] == "stc_stats"


def test_explicit_loss_threshold_is_honoured() -> None:
    executor = Executor(_StatsClient({}), mode="fake")
    intent = {**FAKE_INTENT, "test_type": "rfc2544.frame_loss_rate",
              "rate_min": 50, "rate_max": 50}
    catalog = load_catalog(CATALOG_DIR)
    plan = build_plan(intent_from_dict(intent), catalog)
    stats = {"tx_frames": 1000, "rx_frames": 999,
             "loss_frames": 1, "loss_pct": 0.1, "generator_state": "STOPPED",
             "per_flow": [_flow_row(plan.flow_at(64, 50), 1000, 999)]}
    tolerant = build_plan(intent_from_dict({**intent, "loss_threshold_pct": 1.0}), catalog)
    errors: list[dict] = []
    passed, loss_pct = executor._judge_stats(stats, tolerant, 64, 50.0, errors)
    assert passed is True
    assert loss_pct == 0.1
    passed, _ = executor._judge_stats(stats, plan, 64, 50.0, errors)
    assert passed is False


def test_non_stopped_generator_state_is_not_pass() -> None:
    executor = Executor(_StatsClient({}), mode="fake")
    plan = build_plan(intent_from_dict(FAKE_INTENT), load_catalog(CATALOG_DIR))
    stats = {"tx_frames": 1000, "rx_frames": 1000, "loss_frames": 0,
             "loss_pct": 0.0, "generator_state": "RUNNING"}
    errors: list[dict] = []
    passed, _ = executor._judge_stats(stats, plan, 64, 50.0, errors)
    assert passed is False
    assert any(item["code"] == "E_STATS_STATE" for item in errors)


@pytest.mark.parametrize(("rx", "anomaly", "expected_code"), [
    (0, {}, None),
    (1000, {"rx_port": "1/1/3"}, "E_DIRECTIONAL_STATS"),
    (900, {"wrong_port_sig_frames": 100}, "E_DIRECTIONAL_ANOMALY"),
    (900, {"duplicate_frames": 100}, "E_DIRECTIONAL_ANOMALY"),
    (1000, {"duplicate_frames": 1}, "E_DIRECTIONAL_ANOMALY"),
])
def test_single_direction_requires_clean_destination_counters(rx, anomaly, expected_code):
    plan = build_plan(intent_from_dict(FAKE_INTENT), load_catalog(CATALOG_DIR))
    row = _flow_row(plan.flow_at(64, 100), 1000, rx, **anomaly)
    stats = {"tx_frames": 1000, "rx_frames": rx, "loss_frames": 1000 - rx,
             "loss_pct": (1000 - rx) / 10, "generator_state": "STOPPED", "per_flow": [row]}
    errors = []
    passed, loss = Executor(_StatsClient({}))._judge_stats(stats, plan, 64, 100, errors)
    assert not passed
    if expected_code:
        assert errors[0]["code"] == expected_code
    else:
        assert not errors and loss == 100


@pytest.mark.parametrize(("rx", "latency", "state", "valid"), [
    (0, 0.0, "STOPPED", False),
    (1000, None, "STOPPED", False),
    (1000, float("nan"), "STOPPED", False),
    (1000, 3.0, "RUNNING", False),
    (1000, 3.0, "STOPPED", True),
])
def test_latency_following_successful_search_requires_valid_sample(rx, latency, state, valid):
    class LatencyClient(_RecordingStatsClient):
        starts = 0

        async def call(self, tool, **kwargs):
            receipt = await super().call(tool, **kwargs)
            if tool == "stc_start":
                self.starts += 1
            if tool == "stc_stats" and self.starts == 3:
                receipt.update(
                    rx_frames=rx, loss_frames=1000 - rx, loss_pct=(1000 - rx) / 10,
                    generator_state=state, latency_avg_us=latency,
                    per_flow=[_flow_row(self.flow, 1000, rx, latency_avg_us=latency)],
                )
            return receipt

    intent = intent_from_dict({**FAKE_INTENT, "test_type": "rfc2544.latency",
                               "frame_sizes": [64]})
    plan = replace(build_plan(intent, load_catalog(CATALOG_DIR)), latency_samples=1)
    result = asyncio.run(Executor(LatencyClient(), sleep=_no_wait).run(plan))
    series = result.series[0]
    assert series.final_check["passed"]
    sample, = series.latency_samples
    assert sample["stats"]["rx_frames"] == rx and sample["stop"]["stopped"] == "confirmed"
    assert sample["avg_us"] == (3.0 if valid else None)
    assert evaluate(result).measurement_status == ("DRY_RUN" if valid else "INCONCLUSIVE")


@pytest.mark.parametrize(("acceptance", "expected"), [
    ({"latency_avg_us_max": 100}, "FAIL"),
    ({"latency_avg_us_max": 105}, "PASS"),
    ({"latency_max_us_max": 130}, "NOT_EVALUATED"),
])
def test_native_latency_acceptance_uses_worst_sample_direction(acceptance, expected):
    intent = intent_from_dict({**FAKE_INTENT, "test_type": "rfc2544.latency",
                               "frame_sizes": [64], "acceptance": acceptance,
                               "direction": "bidirectional", "src_mac": "02:00:00:00:00:01"})
    plan = replace(build_plan(intent, load_catalog(CATALOG_DIR)), latency_samples=1)
    series = _native_series(plan, 64, tx=100, rx=100)
    sample = series.final_check.copy()
    sample["stats"] = {
        **sample["stats"],
        "per_flow": [{**row, "latency_avg_us": average, "latency_max_us": maximum}
                     for row, average, maximum in zip(sample["stats"]["per_flow"],
                                                      (15.0, 105.0), (20.0, None), strict=True)],
    }
    series.latency_samples = [{**sample, "avg_us": 60.0}]
    result = RunResult(
        plan, "native", {"backend": "native"}, {}, {}, [series], [], "t0", "t1", released=True)
    verdict = evaluate(result)
    assert verdict.measurement_status == "VALID"
    assert verdict.acceptance_status == expected


class _UnconfirmedStopClient(_RecordingStatsClient):
    """Client whose stop never confirms, like an unobservable generator."""

    async def call(self, tool: str, **kwargs: object) -> dict:
        if tool == "stc_stop":
            self.calls.append(tool)
            return {"ok": True, "traffic_id": "t1", "session_id": "s1",
                    "stopped": "unconfirmed", "evidence": "Generator.State=RUNNING",
                    "manual_steps": ["人工检查 Generator.State"]}
        return await super().call(tool, **kwargs)


@pytest.mark.parametrize("warmup_sec", [0, 0.05], ids=["measurement", "learning"])
def test_unconfirmed_stop_aborts_the_whole_run(warmup_sec: float) -> None:
    intent = intent_from_dict({**FAKE_INTENT, "frame_sizes": [64, 512]})
    plan = replace(build_plan(intent, load_catalog(CATALOG_DIR)), warmup_sec=warmup_sec)
    client = _UnconfirmedStopClient()
    result = asyncio.run(Executor(client, mode="fake",
                                  drain_margin_sec=0.0).run(plan))
    assert result.aborted is True
    assert result.cancelled is False
    assert result.released is False
    assert client.calls.count("stc_start") == 1
    assert [series.frame_size for series in result.series] == ([] if warmup_sec else [64])
    if warmup_sec:
        assert result.warmup is not None and result.warmup["stop_confirmed"] is False
    else:
        assert result.series[0].stop_confirmed is False
    verdict = evaluate(result)
    assert verdict.execution_status == "FAILED"
    assert verdict.measurement_status == "INCONCLUSIVE"
    assert verdict.acceptance_status == "NOT_EVALUATED"
    assert verdict.status == INCONCLUSIVE
    assert any("整次运行提前终止" in note for note in verdict.notes)


def test_cancel_event_ends_the_run_before_any_frame() -> None:
    cancel = asyncio.Event()
    cancel.set()
    intent = intent_from_dict({**FAKE_INTENT, "frame_sizes": [64, 512]})
    plan = build_plan(intent, load_catalog(CATALOG_DIR))
    result = asyncio.run(Executor(_RecordingStatsClient(), mode="fake",
                                  drain_margin_sec=0.0,
                                  cancel_event=cancel).run(plan))
    assert result.cancelled is True
    assert result.series == []
    verdict = evaluate(result)
    assert verdict.execution_status == "CANCELLED"
    assert verdict.status == INCONCLUSIVE
    assert any("运行被取消" in note for note in verdict.notes)


def test_report_renders_the_three_statuses(tmp_path: Path) -> None:
    result, verdict = _run_fake(FAKE_INTENT)
    assert verdict.execution_status == "COMPLETED"
    assert verdict.measurement_status == "DRY_RUN"
    assert verdict.acceptance_status == "NOT_EVALUATED"
    text = write_report(result, verdict, tmp_path)["report"].read_text(encoding="utf-8")
    assert "三态" in text
    assert "measurement=`DRY_RUN`" in text


def _native_series(plan, frame_size, *, tx, rx, duration=1, rate=100):
    flows = plan.flows_at(frame_size, rate)
    rows = [_flow_row(flow, tx, rx, tx_duration_sec=duration) for flow in flows]
    loss_pct = 100 * (tx - rx) / tx
    stats = {"tx_frames": tx * len(rows), "rx_frames": rx * len(rows),
             "loss_frames": (tx - rx) * len(rows), "loss_pct": loss_pct,
             "generator_state": "STOPPED", "source": "native", "per_flow": rows}
    stop = {"stopped": "confirmed"}
    trial = TrialEvidence(rate, loss_pct <= plan.loss_threshold_pct, loss_pct,
                          {}, {}, stats, stop)
    return FrameSeries(frame_size, rate, True, trials=[trial], final_check=trial.to_dict())


def _native_result_with_acceptance(acceptance: dict, *, frame_sizes=(64,), tx=100, rx=100,
                                   link_speed_bps=67_200) -> RunResult:
    intent = intent_from_dict({**FAKE_INTENT, "frame_sizes": list(frame_sizes),
                               "acceptance": acceptance, "link_speed_bps": link_speed_bps})
    plan = replace(build_plan(intent, load_catalog(CATALOG_DIR)),
                   duration_sec=1.0, final_duration_sec=1.0)
    series = [_native_series(plan, size, tx=tx, rx=rx) for size in frame_sizes]
    return RunResult(plan=plan, mode="native", env={"backend": "native"},
                     discover={}, reserve={}, series=series, errors=[],
                     started_at="t0", finished_at="t1", released=True)


def test_acceptance_uses_user_thresholds_on_native() -> None:
    ok = evaluate(_native_result_with_acceptance(
        {"loss_pct_max": 1.0, "throughput_min_pct": 90}))
    assert ok.measurement_status == "VALID"
    assert ok.acceptance_status == "PASS"
    assert ok.status == PASS
    strict_result = _native_result_with_acceptance({"throughput_min_pct": 100})
    plan = strict_result.plan
    strict_result.series[0] = _native_series(plan, 64, tx=99, rx=99, rate=99)
    strict_result.series[0].trials.insert(0, _native_series(plan, 64, tx=100, rx=99).trials[0])
    strict = evaluate(strict_result)
    assert strict.acceptance_status == "FAIL"
    assert strict.status == FAIL


def test_throughput_failure_requires_full_instrument_search_trial():
    result = _native_result_with_acceptance({"throughput_min_pct": 100})
    plan = result.plan
    series = _native_series(plan, 64, tx=99, rx=99, rate=99)
    result.series[0] = series
    failed_trial = _native_series(plan, 64, tx=100, rx=99).trials[0]
    series.trials.insert(0, failed_trial)
    assert evaluate(result).acceptance_status == "FAIL"

    failed_trial.stats = _native_series(
        plan, 64, tx=50, rx=49, duration=0.5).trials[0].stats
    failed_trial.loss_pct = 2
    assert evaluate(result).acceptance_status == "NOT_EVALUATED"


def test_throughput_failure_requires_valid_selected_recheck():
    result = _native_result_with_acceptance({"throughput_min_pct": 100})
    plan = result.plan
    series = _native_series(plan, 64, tx=99, rx=99, rate=99)
    result.series[0] = series
    series.trials.insert(0, _native_series(plan, 64, tx=100, rx=99).trials[0])
    assert evaluate(result).acceptance_status == "FAIL"
    series.final_check = _native_series(
        plan, 64, tx=49, rx=49, duration=0.5, rate=99).final_check
    assert evaluate(result).acceptance_status == "NOT_EVALUATED"


@pytest.mark.parametrize("gap", ["backend", "frames", "stop", "counter", "recheck"])
def test_incomplete_native_evidence_withholds_acceptance(gap):
    result = _native_result_with_acceptance({"loss_pct_max": 0}, frame_sizes=(64, 512))
    result.series[-1] = _native_series(result.plan, 512, tx=15, rx=15)
    assert evaluate(result).status == PASS
    series = result.series[-1]
    if gap == "backend":
        result.env.clear()
    elif gap == "frames":
        result.series[-1] = result.series[0]
    elif gap == "stop":
        series.trials[0].stop = {"stopped": "unconfirmed"}
    elif gap == "counter":
        series.trials[0].stats["rx_frames"] -= 1
    else:
        series.final_check = None
    verdict = evaluate(result)
    assert verdict.measurement_status == INCONCLUSIVE
    assert verdict.acceptance_status == "NOT_EVALUATED"


@pytest.mark.parametrize("gap", ["load", "speed", "timing", "one_frame"])
def test_throughput_uses_measured_output_on_each_frame(gap):
    # At this line rate, 100 frames in one second is 100% for 64 B wire frames.
    result = _native_result_with_acceptance({"throughput_min_pct": 90}, tx=100, rx=100)
    if gap == "load":
        result = _native_result_with_acceptance({"throughput_min_pct": 90}, tx=25, rx=25)
    elif gap == "speed":
        result = _native_result_with_acceptance({"throughput_min_pct": 90},
                                                link_speed_bps=None)
    elif gap == "timing":
        result.series[0].final_check["stats"]["per_flow"][0].pop("tx_duration_sec")
    else:
        result = _native_result_with_acceptance({"throughput_min_pct": 90},
                                                frame_sizes=(64, 512), tx=100, rx=100)
        result.series[-1] = _native_series(result.plan, 512, tx=10, rx=10, rate=63)
    verdict = evaluate(result)
    assert verdict.measurement_status == ("VALID" if gap == "one_frame" else "INCONCLUSIVE")
    assert verdict.acceptance_status == "NOT_EVALUATED"
