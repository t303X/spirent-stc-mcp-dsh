"""Independent burst searches and per-direction latency statistics."""
from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from conftest import CATALOG_DIR
from stc_orchestrator.case import build_case, plan_from_case
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.executor import Executor, _latency_summary
from stc_orchestrator.intent import intent_from_dict
from stc_orchestrator.planner import build_plan
from stc_orchestrator.report import render_report
from stc_orchestrator.verdict import evaluate

INTENT = {
    "test_type": "rfc2544.back_to_back", "chassis": "127.0.0.1",
    "tx_port": "1/1/1", "rx_ports": ["1/1/2"], "frame_sizes": [64],
    "src_mac": "00:10:94:00:00:01", "dst_mac": "00:10:94:00:00:02",
    "duration_sec": 0.1, "burst_repetitions": 2,
}


class BurstClient:
    """Return counters for each new independent search and optional failure."""

    def __init__(self, thresholds, failure=None):
        self.thresholds = thresholds
        self.failure = failure
        self.bursts = []
        self.learning = 0
        self.starts = ()

    async def call(self, tool, **args):
        if tool == "stc_env":
            return {"backend": "fake"}
        if tool == "stc_discover":
            return {"session_id": "session"}
        if tool == "stc_reserve":
            return {"reservation_id": "reserved"}
        if tool == "stc_apply":
            self.flow = args["flows"][0]
            return {"traffic_id": "traffic"}
        if tool == "stc_start":
            burst = args.get("burst_size")
            if burst is None:
                self.learning += 1
                self.bursts.append([])
            else:
                self.bursts[-1].append(burst)
            self.starts = (self.learning, len(self.bursts[-1]), burst)
            return {"burst_size": burst}
        if tool == "stc_panic":
            return {"stopped": "confirmed"}
        if tool == "stc_stop":
            unconfirmed = self.failure == ("stop", *self.starts[:2])
            return {"stopped": "unconfirmed" if unconfirmed else "confirmed"}
        assert tool == "stc_stats"
        repetition, trial, burst = self.starts
        tx = burst or 100
        rx = tx if not burst else min(tx, self.thresholds[repetition - 1])
        if self.failure == ("recheck", repetition, trial):
            rx -= 1
        row = {
            "id": self.flow["name"], "tx_port": self.flow["tx_port"],
            "rx_port": self.flow["rx_ports"][0], "tx_frames": tx, "rx_frames": rx,
            "loss_frames": tx - rx, "duplicate_frames": 0, "wrong_port_sig_frames": 0,
        }
        return {**row, "loss_pct": 100 * (tx - rx) / tx,
                "per_flow": [row], "generator_state": "STOPPED"}


def run_bursts(thresholds, *, failure=None, max_rounds=12, cancel_on=None):
    catalog = load_catalog(CATALOG_DIR)
    plan = build_plan(intent_from_dict(INTENT), catalog)
    plan = replace(plan, burst_max=8, max_rounds=max_rounds)
    client = BurstClient(thresholds, failure)

    async def run():
        cancelled = asyncio.Event()

        async def sleep(_):
            if client.starts == cancel_on:
                cancelled.set()

        return await Executor(client, sleep=sleep, cancel_event=cancelled).run(plan)

    result = asyncio.run(run())
    return result, client


def test_repeated_burst_searches_restart_and_summarize_converged_points():
    result, client = run_bursts([3, 5])
    frame = result.series[0]
    assert client.bursts == [[8, 1, 4, 2, 3, 3], [8, 1, 4, 6, 5, 5]]
    assert frame.burst_summary["statistics"] == {
        "mean": 4, "min": 3, "max": 5, "population_stddev": 1,
    }
    assert frame.burst_summary["planned"] == frame.burst_summary["valid"] == 2
    assert all(run.final_check["passed"] for run in frame.burst_runs)
    assert [trial["burst_repetition"] for trial in result.learning_trials] == [1, 2]
    assert evaluate(result).status == "DRY-RUN"


@pytest.mark.parametrize("thresholds,rounds,outcomes,valid", [
    ([3, 9], 12, ["converged", "upper_bound"], 1),
    ([3, 5], 2, ["budget_exhausted", "budget_exhausted"], 0),
])
def test_censored_or_budget_limited_runs_are_visible_and_excluded(
        thresholds, rounds, outcomes, valid):
    result, _ = run_bursts(thresholds, max_rounds=rounds)
    frame = result.series[0]
    assert frame.burst_summary["completed"] == 2
    assert frame.burst_summary["valid"] == valid
    assert [run.burst_outcome for run in frame.burst_runs] == outcomes
    verdict = evaluate(result)
    assert verdict.status == "INCONCLUSIVE"
    report = render_report(result, verdict)
    assert "已观测工作点" in report and "有效收敛" in report


@pytest.mark.parametrize("failure,released,outcome", [
    (("recheck", 1, 6), True, "recheck_failed"),
    (("stop", 1, 2), False, "invalid_evidence"),
])
def test_stop_or_recheck_failure_preserves_partial_run(failure, released, outcome):
    result, client = run_bursts([3, 5], failure=failure)
    frame = result.series[0]
    assert client.learning == 1
    assert result.released is released
    assert frame.burst_runs[0].burst_outcome == outcome
    assert frame.burst_summary["valid"] == 0
    assert not frame.burst_summary["complete"]


def test_cancellation_keeps_completed_burst_and_abandons_current_repeat():
    result, client = run_bursts([3, 5], cancel_on=(2, 1, 8))
    assert client.bursts == [[8, 1, 4, 2, 3, 3], [8]]
    frame = result.series[0]
    assert [run.burst_outcome for run in frame.burst_runs] == ["converged", "cancelled"]
    assert frame.burst_summary["valid"] == frame.burst_summary["completed"] == 1
    assert result.cancelled and result.released
    assert evaluate(result).status == "INCONCLUSIVE"


def test_burst_repetitions_round_trip_through_case_snapshot():
    catalog = load_catalog(CATALOG_DIR)
    intent = intent_from_dict({**INTENT, "burst_repetitions": 60})
    plan = build_plan(intent, catalog)
    case = build_case(intent, plan.entry, plan)
    assert case["parameters"]["burst_repetitions"] == 60
    sources = {item["field"]: item["source"] for item in case["evidence_fields"]}
    assert sources["final_check"] == "evidence.json:series[*].burst_runs[*].final_check"
    assert sources["burst_runs"] == "evidence.json:series[*].burst_runs"
    assert sources["burst_summary"] == "evidence.json:series[*].burst_summary"
    assert plan_from_case(case, catalog)[1].burst_repetitions == 60
    single = build_plan(replace(intent, burst_repetitions=None), catalog)
    sources = {item["field"]: item["source"]
               for item in build_case(single.intent, single.entry, single)["evidence_fields"]}
    assert sources["final_check"] == "evidence.json:series[*].final_check"


def test_latency_summary_uses_equal_weight_windows_per_direction():
    intent = intent_from_dict({
        **{key: value for key, value in INTENT.items() if key != "burst_repetitions"},
        "test_type": "rfc2544.latency", "direction": "bidirectional",
    })
    plan = build_plan(intent, load_catalog(CATALOG_DIR))

    def sample(forward, reverse, rx_frames, stop_confirmed=True):
        return {"stop_confirmed": stop_confirmed, "avg_us": (forward + reverse) / 2,
                "per_flow": [
                    {"tx_port": "1/1/1", "rx_port": "1/1/2", "latency_avg_us": forward,
                     "rx_frames": rx_frames},
                    {"tx_port": "1/1/2", "rx_port": "1/1/1", "latency_avg_us": reverse,
                     "rx_frames": rx_frames},
                ]}
    samples = [sample(4, 9, 50), sample(6, 11, 200), sample(90, 100, 300, False)]
    first, second = _latency_summary(samples, plan, 64)
    assert first["valid"] == second["valid"] == 2
    assert first["planned"] == second["planned"] == 20
    assert first["window_mean_us"] == {"mean": 5, "min": 4, "max": 6, "population_stddev": 1}
    assert second["window_mean_us"] == {"mean": 10, "min": 9, "max": 11, "population_stddev": 1}
