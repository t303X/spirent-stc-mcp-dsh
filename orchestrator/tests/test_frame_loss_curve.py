"""Offline regressions for the RFC 2544 descending-load measurement."""
from __future__ import annotations

import asyncio

import pytest
from conftest import CATALOG_DIR
from stc_orchestrator import mcp_server
from stc_orchestrator.catalog import FRAME_LOSS_CURVE, load_catalog
from stc_orchestrator.executor import Executor
from stc_orchestrator.intent import intent_from_dict
from stc_orchestrator.planner import PlanError, build_plan
from stc_orchestrator.report import render_report
from stc_orchestrator.verdict import evaluate

INTENT = {
    "test_type": FRAME_LOSS_CURVE,
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "frame_sizes": [64],
    "src_mac": "00:10:94:00:00:01",
    "dst_mac": "00:10:94:00:00:02",
}
ANSWERS = {key: value for key, value in INTENT.items() if key != "test_type"}


class CurveClient:
    """Scripted device replies for existing thin calls, without a subprocess."""

    def __init__(self, losses, *, failed_at=None, failure=None, line_bps=None):
        self.losses = dict(zip(range(100, 0, -10), losses, strict=False))
        self.rates = []
        self.flows = []
        self.learning = False
        self.duration = 0.0
        self.failed_at = failed_at
        self.failure = failure
        self.stopped = False
        self.line_bps = line_bps

    async def call(self, tool, **args):
        if tool == "stc_env":
            return {"backend": "fake"}
        if tool == "stc_discover":
            return {"session_id": "session"}
        if tool in {"stc_reserve", "stc_panic"}:
            return {"reservation_id": "reservation", "stopped": "confirmed"}
        if tool == "stc_apply":
            self.flows = args["flows"]
            self.learning = self.flows[0]["name"].startswith("learning-")
            self.stopped = False
            if self.learning:
                return {"traffic_id": "learning"}
            self.rates.append(self.flows[0]["rate_pct"])
            if self.rates[-1] == self.failed_at and self.failure == "apply":
                return {}
            return {"traffic_id": "traffic"}
        if self.learning:
            if tool == "stc_start":
                return {"traffic_id": "learning", "status": "RUNNING",
                        "duration_sec": args["duration_sec"]}
            if tool == "stc_stop":
                return {"traffic_id": "learning", "stopped": "confirmed"}
            assert tool == "stc_stats"
            return {"tx_frames": 100 * len(self.flows), "per_flow": [
                {"id": f["name"], "tx_port": f["tx_port"], "rx_port": f["rx_ports"][0],
                 "tx_frames": 100, "rx_frames": 100, "loss_frames": 0,
                 "duplicate_frames": 0, "wrong_port_sig_frames": 0}
                for f in self.flows
            ]}
        fault = self.failure if self.rates[-1] == self.failed_at else None
        if tool == "stc_start":
            self.duration = args["duration_sec"]
            return {"traffic_id": "traffic", "status": "RUNNING",
                    "duration_sec": None if fault == "start" else args["duration_sec"]}
        if tool == "stc_stop":
            self.stopped = fault != "stop"
            return {"traffic_id": "traffic",
                    "stopped": "confirmed" if self.stopped else "unconfirmed"}
        assert tool == "stc_stats"
        loss = self.losses[self.rates[-1]]
        losses = loss if isinstance(loss, tuple) else (loss,)
        tx_per_flow = (100 if self.line_bps is None else
                       int(self.line_bps * self.rates[-1] / 100 * self.duration / 672 / 100) * 100)
        rows = [
            {"id": flow["name"], "tx_port": flow["tx_port"], "rx_port": flow["rx_ports"][0],
             "tx_frames": tx_per_flow, "rx_frames": tx_per_flow - tx_per_flow * lost // 100,
             "loss_frames": tx_per_flow * lost // 100,
             "duplicate_frames": 0, "wrong_port_sig_frames": 0,
             "tx_duration_sec": 1.0 if fault == "duration" else self.duration}
            for flow, lost in zip(self.flows, losses, strict=True)
        ]
        tx = sum(row["tx_frames"] for row in rows)
        rx = sum(row["rx_frames"] for row in rows)
        return {"traffic_id": "traffic", "tx_frames": tx, "rx_frames": rx,
                "loss_frames": tx - rx, "loss_pct": 100 * (tx - rx) / tx,
                "generator_state": "STOPPED" if self.stopped else "RUNNING",
                "per_flow": [] if self.stopped and fault == "stats" else rows}


def _run(client, *, cancel_after_waits=None, **changes):
    plan = build_plan(intent_from_dict({**INTENT, **changes}), load_catalog(CATALOG_DIR))
    waits = []

    async def run():
        cancel = asyncio.Event()

        async def sleep(duration):
            waits.append(duration)
            if len(waits) == cancel_after_waits:
                cancel.set()

        return await Executor(client, sleep=sleep, cancel_event=cancel).run(plan)

    result = asyncio.run(run())
    return result, evaluate(result), waits


@pytest.mark.parametrize("losses,expected", [
    ([0, 0], [100, 90]),
    ([3, 0, 0], [100, 90, 80]),
    ([0, 5, 0, 0], [100, 90, 80, 70]),
])
def test_curve_stops_only_after_two_adjacent_valid_zero_loss_points(losses, expected):
    client = CurveClient(losses)
    result, verdict, waits = _run(client, acceptance={"loss_pct_max": 0})
    series = result.series[0]
    assert client.rates == expected
    assert waits == [1.3, 2, 62, *([5, 1.3, 2, 62] * (len(expected) - 1))]
    assert [warmup["measurement_load_pct"] for warmup in result.learning_trials] == expected
    assert series.curve == {"complete": True, "reason": "two_consecutive_zero_loss",
                            "valid_points": len(expected), "consecutive_zero_loss": 2}
    assert series.best_rate is None and series.final_check is None
    assert verdict.status == "DRY-RUN"
    assert verdict.acceptance_status == "NOT_EVALUATED"
    assert "达到连续两档零丢帧" in render_report(result, verdict)


def test_exhausting_points_leaves_partial_curve_even_with_one_zero():
    client = CurveClient([2] * 9 + [0])
    result, verdict, _ = _run(client, duration_sec=0.2)
    report = render_report(result, verdict)
    assert client.rates == list(range(100, 0, -10))
    assert result.series[0].curve["reason"] == "load_points_exhausted"
    assert result.series[0].curve["valid_points"] == 10
    assert verdict.status == "INCONCLUSIVE"
    assert "缩短时长" in report and "未达到连续两档零丢帧" in report


@pytest.mark.parametrize("failure,reason,valid,released", [
    ("stats", "invalid_evidence", 1, True),
    ("apply", "invalid_evidence", 1, True),
    ("start", "invalid_evidence", 1, True),
    ("duration", "invalid_evidence", 1, True),
    ("stop", "stop_unconfirmed", 1, False),
    (None, "cancelled", 1, True),
])
def test_invalid_second_sample_cannot_complete_curve(failure, reason, valid, released):
    client = CurveClient([0, 0], failed_at=90, failure=failure)
    result, verdict, _ = _run(client, cancel_after_waits=7 if failure is None else None)
    assert client.rates == [100, 90]
    assert result.series[0].curve["reason"] == reason
    assert result.series[0].curve["valid_points"] == valid
    assert not result.series[0].curve["complete"]
    assert result.released is released
    assert verdict.status == "INCONCLUSIVE"
    if failure != "apply":
        assert result.to_dict()["series"][0]["trials"][-1]["loss_pct"] is None


def test_bidirectional_curve_uses_worst_direction_and_keeps_product_limit_separate():
    client = CurveClient([(0, 7), (0, 0), (0, 0)], line_bps=1e9)
    result, verdict, _ = _run(client, direction="bidirectional", link_speed_bps=1e9,
                              acceptance={"loss_pct_max": 5})
    assert client.rates == [100, 90, 80]
    assert [trial.loss_pct for trial in result.series[0].trials] == [7, 0, 0]
    assert verdict.status == "DRY-RUN"
    assert verdict.acceptance_status == "NOT_EVALUATED"
    result.mode = "native"
    result.env["backend"] = "native"
    verdict = evaluate(result)
    assert verdict.measurement_status == "VALID"
    assert verdict.acceptance_status == "FAIL"


def test_curve_rejects_nominal_load_without_matching_wire_rate():
    client = CurveClient([0, 0], line_bps=1e7)
    result, _, _ = _run(client, link_speed_bps=1e9, acceptance={"loss_pct_max": 0})
    result.mode = "native"
    result.env["backend"] = "native"
    verdict = evaluate(result)
    assert verdict.measurement_status == "INCONCLUSIVE"
    assert verdict.acceptance_status == "NOT_EVALUATED"


@pytest.mark.parametrize("requirement", [
    "测完整丢帧率曲线",
    "按 RFC2544 标准执行丢包率测试",
    "执行 RFC2544 §26.3",
])
def test_prepare_curve_uses_descending_plan(requirement, tmp_path):
    prepared = mcp_server.stc_orch_prepare(requirement, ANSWERS, str(tmp_path))
    assert prepared["ok"], prepared
    case = prepared["case"]
    assert case["method_id"] == FRAME_LOSS_CURVE
    assert case["parameters"]["duration_sec"] == 60
    assert case["parameters"]["load_points"] == list(range(100, 0, -10))
    assert not case["parameters"]["final_check"]


def test_prepare_curve_accepts_its_explicit_start_step_and_end(tmp_path):
    request = "固定帧长64字节，测丢帧率曲线，从 100% 起，每轮递减 10 个百分点，降至 10%"
    prepared = mcp_server.stc_orch_prepare(request, ANSWERS, str(tmp_path))
    assert prepared["ok"], prepared
    conflict = mcp_server.stc_orch_prepare(request.replace("10 个百分点", "5 个百分点"),
                                           ANSWERS, str(tmp_path))
    assert not conflict["ok"]


def test_preparation_preserves_single_point_and_rejects_conflicting_fixed_rate(tmp_path):
    request = "测固定负载 20% 下的丢帧率"
    single = mcp_server.stc_orch_prepare(request, ANSWERS, str(tmp_path))
    assert single["ok"], single
    assert single["case"]["method_id"] == "rfc2544.frame_loss_rate"
    assert single["case"]["parameters"]["rate_min"] == 20
    conflict = mcp_server.stc_orch_prepare(request + "曲线", ANSWERS, str(tmp_path))
    assert not conflict["ok"]
    assert "不能指定固定速率" in conflict["error"]["message"]


@pytest.mark.parametrize("conflict", [{"metric": "frmol"}, {"loss_threshold_pct": 0.1}])
def test_curve_rejects_incompatible_metric_or_zero_loss_override(conflict):
    with pytest.raises(PlanError):
        build_plan(intent_from_dict({**INTENT, **conflict}), load_catalog(CATALOG_DIR))
