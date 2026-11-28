"""Fixed vendor throughput uses the normal prepare and generic execution routes."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from stc_orchestrator.benchmark_plan import RECIPE
from stc_orchestrator.catalog import default_catalog_dir, load_catalog
from stc_orchestrator.generic_plan import select_generic
from stc_orchestrator.generic_runner import run_live
from stc_orchestrator.intake import parse_requirement
from stc_orchestrator.toolkit_case import build_toolkit_case

ANSWERS = {
    "recipe": RECIPE, "chassis": "192.0.2.10", "ports": ["1/1/1", "1/1/2"],
    "src_mac": "02:00:00:00:00:01", "dst_mac": "02:00:00:00:00:02",
    "frame_sizes": [64, 512], "rate_min": 5, "rate_max": 80,
    "rate_initial": 55, "duration_sec": 20, "num_trials": 2,
    "acceptance": {"throughput_rate_pct_min": 40},
}


class _Device:
    def __init__(self, *, gap: str = "", cancel: asyncio.Event | None = None):
        self.calls = []
        self.gap = gap
        self.cancel = cancel

    async def call(self, tool: str, /, **args: Any) -> dict:
        action = args.get("action", tool)
        params = args.get("params", {})
        self.calls.append(action)
        if tool == "stc_hlt_cleanup":
            return {"released": True}
        if action == "benchmark_state" and params.get("completion"):
            if self.cancel:
                self.cancel.set()
                return {"finished": False}
            return {"finished": True}
        if action == "benchmark_state":
            return {"idle": True}
        if action == "benchmark_stopped":
            return {"stopped": True}
        if action == "benchmark_results":
            if self.gap:
                return {"raw_output": "{opaque table}", "measurement_gap": self.gap}
            return {"min_throughput_pct": 62, "max_loss_pct": 0}
        return {}


def _case(answers: dict | None = None) -> dict:
    draft = parse_requirement("RFC2544 吞吐测试", load_catalog(default_catalog_dir()))
    return build_toolkit_case(draft, ANSWERS if answers is None else answers)


def test_defaults_to_rfc_and_selects_vendor_only_for_request():
    draft = parse_requirement("RFC2544 吞吐测试", load_catalog(default_catalog_dir()))
    assert select_generic(draft, {}) == ""
    assert select_generic(draft, {"search_mode": "STEP"}) == RECIPE
    case = _case()
    plan = case["execution"]
    config = plan["steps"][0]["args"]["params"]
    assert case["route"] == "hltapi"
    assert config["settings"]["FrameSizeList"] == [64, 512]
    assert config["settings"]["NumOfTrials"] == 2
    assert config["attrs"]["rate_percent"] == config["settings"]["RateInitial"] == 55


@pytest.mark.parametrize("gap", ["", "unknown columns"])
def test_results_and_product_acceptance_are_independent(gap):
    device = _Device(gap=gap)
    result = asyncio.run(run_live(_case(), device))
    assert device.calls[-2:] == ["benchmark_results", "stc_hlt_cleanup"]
    if gap:
        assert result["measurement_status"] == "INCONCLUSIVE"
        assert result["acceptance_status"] == "NOT_EVALUATED"
        assert result["measurements"]["throughput_result"]["raw_output"] == "{opaque table}"
    else:
        assert result["measurement_status"] == "VALID"
        assert result["acceptance_status"] == "PASS"


def test_cancel_runs_ordered_stops_and_omits_results():
    async def execute() -> tuple[dict, _Device]:
        cancel = asyncio.Event()
        device = _Device(cancel=cancel)
        return await run_live(_case(), device, cancel), device

    result, device = asyncio.run(execute())
    assert result["execution_status"] == "CANCELLED"
    assert result["measurements"] == {}
    assert device.calls[-5:] == ["benchmark_stop_sequence", "benchmark_state",
                                 "benchmark_stop_generators", "benchmark_stopped",
                                 "stc_hlt_cleanup"]


def test_loss_only_threshold_is_reported_as_product_check():
    case = _case({**ANSWERS, "acceptance": {"loss_pct_max": 0.1}})
    result = asyncio.run(run_live(case, _Device()))
    assert result["acceptance_status"] == "PASS"
    assert result["checks"] == [{"ref": ["throughput_result", "max_loss_pct"], "max": 0.1,
                                 "actual": 0.0, "passed": True}]
