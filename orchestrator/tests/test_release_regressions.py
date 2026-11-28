"""Release regressions with an in-memory client; never connect to a chassis."""

import asyncio
import math
from dataclasses import replace

import pytest
from conftest import CATALOG_DIR
from stc_orchestrator import mcp_server
from stc_orchestrator.case import CaseError, build_case, load_case, plan_from_case, write_case
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.executor import Executor
from stc_orchestrator.intent import intent_from_dict
from stc_orchestrator.mcp_client import McpClientError
from stc_orchestrator.planner import build_plan
from stc_orchestrator.report import render_report
from stc_orchestrator.verdict import evaluate

INPUT = {
    "test_type": "rfc2544.throughput",
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "frame_sizes": [64, 128],
    "duration_sec": 0.2,
}


def plan(**overrides):
    return build_plan(intent_from_dict({**INPUT, **overrides}), load_catalog(CATALOG_DIR))


class Client:
    def __init__(self, *, cancel=None, cancel_at=None, bad_stop_at=None, lose_above=100,
                 recheck_load_scale=1):
        self.calls = []
        self.cancel = cancel
        self.cancel_at = cancel_at
        self.bad_stop_at = bad_stop_at
        self.lose_above = lose_above
        self.recheck_load_scale = recheck_load_scale
        self.rate = 100
        self.starts = 0

    async def call(self, tool, **args):
        self.calls.append((tool, args))
        if tool == "stc_env":
            return {"backend": "native", "native_verified_ops": ["directional_stats"]}
        if tool == "stc_discover":
            return {"session_id": "s1"}
        if tool == "stc_reserve":
            return {"reservation_id": "r1"}
        if tool == "stc_apply":
            self.flow = args["flows"][0]
            self.rate = self.flow.get("rate_pct", 100)
            return {"traffic_id": "t1"}
        if tool == "stc_start":
            self.starts += 1
            self.duration = args["duration_sec"]
            if self.starts == self.cancel_at:
                self.cancel.set()
            return {}
        if tool == "stc_stop":
            if self.starts == self.bad_stop_at:
                raise McpClientError("stop timeout", tool="stc_stop",
                                     envelope={"error": {"code": "E_TIMEOUT"}})
            return {"stopped": "confirmed"}
        if tool == "stc_panic":
            return {"stopped": "unconfirmed", "manual_steps": ["Inspect generator."]}
        if tool == "stc_stats":
            loss = int(self.rate > self.lose_above)
            frame_bits = self.flow["frame_size_bytes"] * 8
            if "rate_fps" in self.flow:
                fps = self.flow["rate_fps"]
            elif "rate_l2_bps" in self.flow:
                fps = self.flow["rate_l2_bps"] / frame_bits
            else:
                fps = 67_200 * (self.rate / 100) / (frame_bits + 160)
            scale = self.recheck_load_scale if self.duration >= 60 else 1
            tx = max(1, int(fps * self.duration * scale))
            return {"tx_frames": tx, "rx_frames": tx - loss, "loss_frames": loss,
                    "loss_pct": 100 * loss / tx, "generator_state": "STOPPED", "per_flow": [{
                        "id": self.flow["name"], "tx_port": self.flow["tx_port"],
                        "rx_port": self.flow["rx_ports"][0], "tx_frames": tx,
                        "rx_frames": tx - loss, "loss_frames": loss,
                        "duplicate_frames": 0, "wrong_port_sig_frames": 0,
                        "tx_duration_sec": self.duration,
                    }]}
        raise AssertionError(tool)


async def no_wait(_duration):
    pass


def run(client, measurement_plan):
    return asyncio.run(Executor(client, mode="native", sleep=no_wait,
                                cancel_event=client.cancel).run(measurement_plan))


@pytest.mark.parametrize("cancel_at", [1, 2, 3])
def test_cancel_prevents_next_stage_and_releases_confirmed_ports(cancel_at):
    client = Client(cancel=asyncio.Event(), cancel_at=cancel_at)
    result = run(client, replace(plan(), latency_samples=20))
    assert client.starts == cancel_at
    assert len([tool for tool, _ in client.calls if tool == "stc_apply"]) == cancel_at
    assert len([tool for tool, _ in client.calls if tool == "stc_stop"]) == cancel_at
    assert client.calls[-1][1]["action"] == "release"
    assert result.cancelled and result.released


def test_failed_final_stop_with_unconfirmed_panic_holds_reservation():
    client = Client(bad_stop_at=2)
    result = run(client, plan())
    assert client.starts == 2
    assert result.aborted and not result.released
    assert result.series[0].stop_confirmed is False
    assert client.calls[-1] == ("stc_panic", {"session_id": "s1", "release_ports": False})


def test_throughput_learning_final_duration_and_acceptance():
    client = Client(lose_above=80)
    result = run(client, plan(dst_mac="02:00:00:00:00:02", link_speed_bps=67_200,
                              acceptance={"throughput_min_pct": 70, "loss_pct_max": 0}))
    learning = next(args["flows"][0] for tool, args in client.calls if tool == "stc_apply")
    assert learning["tx_port"] == "1/1/2" and learning["rx_ports"] == ["1/1/1"]
    assert learning["src_mac"] == "02:00:00:00:00:02"
    assert learning["dst_mac"] == "FF:FF:FF:FF:FF:FF"
    assert any(args["duration_sec"] == 60 for tool, args in client.calls if tool == "stc_start")
    assert any(not trial.passed for trial in result.series[0].trials)
    assert evaluate(result).acceptance_status == "PASS"


@pytest.mark.parametrize(("recheck_duration", "acceptance"), [
    (0.2, "NOT_EVALUATED"),
    (58.79, "NOT_EVALUATED"),
    (58.8, "PASS"),
    (61.2, "PASS"),
    (61.21, "NOT_EVALUATED"),
    (120, "NOT_EVALUATED"),
    (float("nan"), "NOT_EVALUATED"),
])
def test_throughput_acceptance_requires_full_instrument_recheck(recheck_duration, acceptance):
    result = run(Client(), plan(frame_sizes=[64], link_speed_bps=67_200,
                                acceptance={"throughput_min_pct": 90}))
    assert evaluate(result).acceptance_status == "PASS"
    final = result.series[0].final_check
    row = final["stats"]["per_flow"][0]
    if math.isfinite(recheck_duration):
        count = round(100 * recheck_duration)
        for counters in (row, final["stats"]):
            counters.update(tx_frames=count, rx_frames=count)
    row["tx_duration_sec"] = recheck_duration
    verdict = evaluate(result)
    assert verdict.measurement_status == ("VALID" if acceptance == "PASS" else "INCONCLUSIVE")
    assert verdict.acceptance_status == acceptance


def test_throughput_loss_only_acceptance_requires_full_instrument_recheck():
    class ShortRecheckClient(Client):
        async def call(self, tool, **args):
            if tool == "stc_start" and args["duration_sec"] == 60:
                args = {**args, "duration_sec": 0.2}
            return await super().call(tool, **args)

    result = run(ShortRecheckClient(), plan(frame_sizes=[64], link_speed_bps=67_200,
                                            acceptance={"loss_pct_max": 0}))
    final = result.series[0].final_check
    assert final["duration_sec"] == 60
    assert final["stats"]["per_flow"][0]["tx_duration_sec"] == 0.2
    assert final["loss_pct"] == 0
    verdict = evaluate(result)
    assert (verdict.measurement_status, verdict.acceptance_status) == (
        "INCONCLUSIVE", "NOT_EVALUATED")
    assert "计划 60s" in verdict.per_frame[0].reason
    assert "| 丢包判据满足 | 最终复测的仪表分向发送时长" in render_report(result, verdict)


@pytest.mark.parametrize(("rate_key", "peak", "speed"), [
    ("rate_pct", 100, 67_200),
    ("rate_fps", 100, None),
    ("rate_l2_bps", 51_200, None),
])
def test_throughput_final_load_matches_observed_tx_in_each_supported_unit(rate_key, peak, speed):
    measurement = plan(frame_sizes=[64], acceptance={"loss_pct_max": 0},
                       rate_key=rate_key, rate_min=peak / 2, rate_max=peak,
                       link_speed_bps=speed)
    good = evaluate(run(Client(), measurement))
    assert (good.measurement_status, good.acceptance_status) == ("VALID", "PASS")
    assert good.per_frame[0].best_rate == peak
    nearby = evaluate(run(Client(recheck_load_scale=0.99), measurement))
    assert nearby.acceptance_status == "PASS"
    assert nearby.per_frame[0].best_rate == pytest.approx(peak * 0.99)

    result = run(Client(recheck_load_scale=0.01), measurement)
    final = result.series[0].final_check
    row, = final["stats"]["per_flow"]
    assert (row["tx_duration_sec"], row["tx_frames"], final["loss_pct"]) == (60, 60, 0)
    verdict = evaluate(result)
    assert (verdict.measurement_status, verdict.acceptance_status) == (
        "INCONCLUSIVE", "NOT_EVALUATED")
    assert verdict.per_frame[0].best_rate is None
    report = render_report(result, verdict)
    assert f"搜索选定的配置速率：**{peak:g} {rate_key}**" in report
    assert "| 64B | INCONCLUSIVE | — |" in report


@pytest.mark.parametrize("method", ["rfc2544.throughput", "rfc2544.frame_loss_rate"])
def test_underloaded_search_or_fixed_loss_trial_is_inconclusive(method):
    measurement = plan(test_type=method, frame_sizes=[64], rate_key="rate_fps",
                       rate_min=500, rate_max=1000, acceptance={"loss_pct_max": 0})
    result = run(Client(), measurement)
    assert evaluate(result).acceptance_status == "PASS"
    # Change only the instrument counts in the initial trial, keeping the clean final check.
    trial = result.series[0].trials[0]
    trial.stats = {**trial.stats, "tx_frames": 2, "rx_frames": 2,
                   "per_flow": [{**trial.stats["per_flow"][0], "tx_frames": 2, "rx_frames": 2}]}
    verdict = evaluate(result)
    assert (verdict.measurement_status, verdict.acceptance_status) == (
        "INCONCLUSIVE", "NOT_EVALUATED")
    assert "偏离配置" in verdict.per_frame[0].reason


def test_percentage_loss_only_acceptance_requires_confirmed_line_speed():
    measurement = plan(frame_sizes=[64], acceptance={"loss_pct_max": 0})
    verdict = evaluate(run(Client(), measurement))
    assert verdict.measurement_status == "INCONCLUSIVE"
    assert verdict.acceptance_status == "NOT_EVALUATED"
    assert verdict.per_frame[0].best_rate is None
    assert "link_speed_bps" in verdict.per_frame[0].reason


def test_throughput_minimum_requires_a_verified_working_point():
    measurement = plan(frame_sizes=[64], link_speed_bps=67_200,
                       acceptance={"throughput_min_pct": 90})
    assert evaluate(run(Client(recheck_load_scale=0.99), measurement)).acceptance_status == "PASS"
    verdict = evaluate(run(Client(recheck_load_scale=0.95), measurement))
    assert verdict.measurement_status == "INCONCLUSIVE"
    assert verdict.acceptance_status == "NOT_EVALUATED"


def test_note_only_acceptance_is_not_a_product_limit():
    verdict = evaluate(run(Client(), plan(link_speed_bps=67_200,
                                          acceptance={"note": "measurement only"})))
    assert verdict.status == "COMPLETED"
    assert verdict.measurement_status == "VALID"
    assert verdict.acceptance_status == "NOT_EVALUATED"


class DirectionalClient(Client):
    def __init__(self, *, measured_fps=True):
        super().__init__()
        self.measurement_flows = []
        self.measured_fps = measured_fps

    async def call(self, tool, **args):
        if tool == "stc_env":
            return {"backend": "native", "native_verified_ops": ["directional_stats"]}
        if tool == "stc_apply":
            self.flows = args["flows"]
            if not self.flows[0]["name"].startswith("learning-"):
                self.measurement_flows.append(self.flows)
            self.calls.append((tool, args))
            return {"traffic_id": "t1"}
        if tool == "stc_start":
            self.duration = args["duration_sec"]
        if tool == "stc_stats":
            rows = []
            for flow in self.flows:
                fps = flow.get("rate_fps", 1000 * flow.get("rate_pct", 100) / 100)
                tx = max(1, int(fps * self.duration))
                # Measured forwarding peaks ABOVE throughput but BELOW MOL.
                rx = (tx if fps <= 600 else
                      min(tx - 1, int((700 if fps <= 850 else 500) * self.duration)))
                if flow["name"].endswith("-reverse"):
                    rx = tx
                rows.append({
                    "id": flow["name"], "tx_port": flow["tx_port"],
                    "rx_port": flow["rx_ports"][0], "tx_frames": tx, "rx_frames": rx,
                    "loss_frames": tx - rx, "duplicate_frames": 0, "wrong_port_sig_frames": 0,
                    "tx_duration_sec": self.duration if self.measured_fps else None,
                })
            tx = sum(row["tx_frames"] for row in rows)
            rx = sum(row["rx_frames"] for row in rows)
            return {"tx_frames": tx, "rx_frames": rx,
                    "loss_frames": tx - rx, "loss_pct": 100 * (tx - rx) / tx,
                    "generator_state": "STOPPED", "per_flow": rows}
        return await super().call(tool, **args)


MACS = {"src_mac": "02:00:00:00:00:01", "dst_mac": "02:00:00:00:00:02"}


def test_forwarding_report_converts_actual_frames_per_direction():
    measurement = plan(**MACS, test_type="rfc2889.forwarding_rate", metric="frmol",
                       duration_sec=1, frame_sizes=[64], link_speed_bps=1_000_000)
    result = run(DirectionalClient(), measurement)
    verdict = evaluate(result)
    assert "| 500 | 0.256 | 33.6 |" in render_report(result, verdict)
    row = result.series[0].forwarding["points"][0]["trial"]["stats"]["per_flow"][0]
    row["tx_duration_sec"] = 0.01
    assert "| 500 | 0.256 | 33.6 |" not in render_report(result, verdict)


def test_mfr_uses_measured_peak_and_only_selected_loss_for_acceptance():
    measurement = plan(
        **MACS, test_type="rfc2889.forwarding_rate", metric="mfr",
        mfr_step_fps=100, duration_sec=1, frame_sizes=[64],
        acceptance={"loss_pct_max": 25},
    )
    client = DirectionalClient()
    result = run(client, measurement)
    data = result.series[0].forwarding
    assert data["mol"]["offered_fps"] == 1000
    assert data["start_fps"] <= 600
    selected = data["points"][data["selected"]]
    assert 600 < selected["offered_fps"] < 1000
    assert selected["forwarding_fps"] == 700
    assert selected["loss_pct"] > 0
    assert evaluate(result).acceptance_status == "PASS"
    assert len(result.learning_trials) == len(client.measurement_flows)


@pytest.mark.parametrize("measured_fps", [False, True])
def test_frmol_requires_measured_duration_and_does_not_require_zero_loss(measured_fps):
    measurement = plan(**MACS, test_type="rfc2889.forwarding_rate",
                       metric="frmol", duration_sec=1, frame_sizes=[64])
    result = run(DirectionalClient(measured_fps=measured_fps), measurement)
    verdict = evaluate(result)
    assert verdict.acceptance_status == "NOT_EVALUATED"
    assert verdict.measurement_status == ("VALID" if measured_fps else "INCONCLUSIVE")
    if measured_fps:
        point = result.series[0].forwarding["points"][0]
        assert (point["offered_fps"], point["forwarding_fps"]) == (1000, 500)


def test_bidirectional_trial_preserves_reverse_flow_and_checks_worst_loss():
    measurement = plan(**MACS, direction="bidirectional", frame_sizes=[64], duration_sec=1)
    client = DirectionalClient()
    result = run(client, measurement)
    forward, reverse = client.measurement_flows[0]
    assert reverse["tx_port"] == forward["rx_ports"][0]
    assert reverse["src_mac"] == forward["dst_mac"]
    assert result.series[0].trials[0].loss_pct == 50
    assert result.series[0].final_check["passed"]


def test_plan_drift_and_revision(tmp_path):
    original = plan(dst_mac="02:00:00:00:00:02")
    case = build_case(original.intent, original.entry, original)
    case["parameters"]["warmup_sec"] = 0
    with pytest.raises(CaseError, match="warmup_sec"):
        plan_from_case(case, load_catalog(CATALOG_DIR))
    for revision in (1, 2):
        files = write_case(original.intent, original.entry, original, tmp_path)
        assert load_case(files["case_json"])["revision"] == revision


def test_background_blocks_sync_and_background(tmp_path, monkeypatch):
    async def scenario():
        entered = asyncio.Event()

        async def holder(_plan, _mode, _out, _margin, cancel):
            entered.set()
            await cancel.wait()
            return await Executor(Client(cancel=cancel), mode="native",
                                  sleep=no_wait, cancel_event=cancel).run(_plan)

        monkeypatch.setattr(mcp_server, "_execute_run", holder)
        measurement = plan()
        paths = write_case(measurement.intent, measurement.entry, measurement, tmp_path / "case")
        args = {"case": str(paths["case_json"]), "out_dir": str(tmp_path / "out")}
        active = await mcp_server.stc_orch_run(**args, background=True)
        await entered.wait()
        try:
            for background in (False, True):
                rejected = await mcp_server.stc_orch_run(**args, background=background)
                assert rejected["error"]["code"] == "E_RUN_BUSY"
        finally:
            stopped = await mcp_server.stc_orch_stop(active["run_id"])
        assert stopped["execution_status"] == "CANCELLED"

    asyncio.run(scenario())


def test_prepare_response_revision_matches_disk(tmp_path):
    requirement = ("RFC2544 吞吐测试，机箱 127.0.0.1，tx 1/1/1，rx 1/1/2，"
                   "帧长 64 字节，每轮 1 秒，目的 MAC 02:00:00:00:00:02")
    for revision in (1, 2):
        response = mcp_server.stc_orch_prepare(requirement, out_dir=str(tmp_path))
        assert response["ok"], response
        assert response["case"] == load_case(response["files"]["case_json"])
        assert response["case"]["revision"] == revision
        assert f"rev {revision}" in response["case_md"]


@pytest.mark.parametrize("metric", ["mfr", "frmol"])
def test_bidirectional_forwarding_retains_both_instrument_directions(metric):
    measurement = plan(
        **MACS, test_type="rfc2889.forwarding_rate", metric=metric, direction="bidirectional",
        frame_sizes=[64], duration_sec=1, **({"mfr_step_fps": 100} if metric == "mfr" else {}),
    )
    data = run(DirectionalClient(), measurement).series[0].forwarding
    point = data["points"][data["selected"]]
    assert len(point["directions"]) == 2
    assert point["forwarding_fps"] == sum(row["rx_fps"] for row in point["directions"])
    assert all(row["tx_duration_sec"] == 1 for row in point["directions"])
