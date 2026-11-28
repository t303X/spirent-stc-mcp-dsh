"""Address-caching result contracts without a device."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from stc_toolkit import hlt_benchmark, hlt_caching
from stc_toolkit.hlt_caching import (
    RECIPE,
    RESULT_FIELDS,
    SUMMARY_FIELDS,
    caching_readback_valid,
    normalize_caching_table,
)
from stc_toolkit.hltapi import HltSession, run_hlt_action

from spirent_mcp.core.errors import MCPError

SETTINGS = {"MinNumAddrs": 10, "MaxNumAddrs": 100, "NumOfTrials": 2, "Resolution": 1}
CONTRACT = {
    "revision": 1, "layout": "iterations", "trial_base": 0, "iteration_base": 0,
    "include_test_port": False, "address_scope": "including_fixed", "fixed_addresses": 2,
    "test_tx_scope": "test_port_verification",
    "learning_rx_scope": "learning_port_correct_verification",
    "monitor_scope": "monitor_port_verification_flood",
    "configured_address_scope": "including_fixed",
    "generator_counter_scope": "terminal_snapshot",
    "sequence_observation": "fixture: mapped roles, aged FDB then learned and verified",
    "columns": {field: field for field in RESULT_FIELDS},
}


def _table(fields, rows):
    return {"columns": list(fields), "rows": [[str(value) for value in row] for row in rows]}


def test_iteration_counts_keep_scope_and_output_observed_bounds():
    assert caching_readback_valid(CONTRACT)
    result = _table(RESULT_FIELDS, [
        (0, 0, 51, 49, 49, 0), (0, 3, 52, 50, 50, 150), (1, 1, 100, 98, 98, 0),
    ])
    points, trials = normalize_caching_table(result, CONTRACT, SETTINGS)
    assert [point["varying_addresses"] for point in points] == [49, 50, 98]
    assert trials == [
        {"trial": 1, "verified_lower": 51, "known_failed_upper": 52, "outcome": "converged"},
        {"trial": 2, "verified_lower": 100, "known_failed_upper": None, "outcome": "upper_bound"},
    ]


def test_instrument_summary_only_reports_a_site_qualified_lower_bound():
    readback = {
        **CONTRACT, "layout": "trial_summary", "trial_base": 1,
        "columns": {field: field for field in SUMMARY_FIELDS},
        "summary_scope": "vendor_final_capacity",
    }
    assert caching_readback_valid(readback)
    result = _table(SUMMARY_FIELDS, [(1, 52), (2, 100)])
    iterations, trials = normalize_caching_table(result, readback, SETTINGS)
    assert iterations == []
    assert trials[0]["verified_lower"] == 52 and trials[0]["outcome"] == "vendor_measured"
    assert trials[0]["reported_capacity"] == 52
    assert all(trial["known_failed_upper"] is None for trial in trials)
    assert not caching_readback_valid({**readback, "summary_scope": "vendor_passed_state"})


def test_result_total_can_include_fixed_addresses_beyond_the_configured_varying_limit():
    readback = {**CONTRACT, "configured_address_scope": "varying_only"}
    result = _table(RESULT_FIELDS, [(0, 0, 102, 100, 100, 0), (1, 0, 102, 100, 100, 0)])
    _, trials = normalize_caching_table(result, readback, SETTINGS)
    assert trials[0]["verified_lower"] == 102 and trials[0]["outcome"] == "upper_bound"


@pytest.mark.parametrize("rows", [
    [(0, 0, 10, 8, 8, 0)],
    [(0, 0, 10, 10, 10, 0), (1, 0, 10, 8, 8, 0)],
    [(0, 0, 10, 8, 8, 0), (0, 0, 10, 8, 8, 0), (1, 0, 10, 8, 8, 0)],
    [(0, 0, 10, 8, 8, 1), (0, 1, 100, 98, 98, 0), (1, 0, 10, 8, 8, 0)],
])
def test_duplicate_missing_inconsistent_or_nonmonotonic_points_are_invalid(rows):
    with pytest.raises(ValueError):
        normalize_caching_table(_table(RESULT_FIELDS, rows), CONTRACT, SETTINGS)


@pytest.mark.parametrize("failure", [None, "monitor_stream", "device_port", "monitor_tx",
                                    "learning_counter_reset", "clear_stale", "stop_stale"])
def test_fixed_vendor_actions_use_three_scoped_generators(tmp_path, monkeypatch, failure):
    ports = ["1/1/1", "1/1/2", "1/1/3"]
    settings = {**SETTINGS, "AgingTime": 300, "LearningRate": 50, "InitialNumAddrs": 50,
                "FrameSize": 64}
    calls = []
    states = iter(["IDLE", "RUNNING", "IDLE"])
    active_state = "IDLE"
    reading_results = False
    expanded = 0
    created = 0
    snapshots = 0
    cleared = False
    clock = [0.0]
    generator_frames = (60, 0 if failure == "learning_counter_reset" else 65,
                        4 if failure == "monitor_tx" else 0)
    monkeypatch.setattr(hlt_benchmark, "CONFIG", type("Config", (), {"output_dir": tmp_path})())

    def sleep(seconds):
        clock[0] += seconds

    fake_time = SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
    monkeypatch.setattr(hlt_caching, "time", fake_time)

    class ScriptedSession(HltSession):
        def _get(self, handle, attr):
            nonlocal snapshots
            if handle == "system1":
                return {"children-Project": "p", "children-Sequencer": "seq"}[attr]
            if handle == "seq":
                return ""
            if handle == "p":
                if attr == "children-Port":
                    return "port1 port2 port3"
                if attr == "children-TestResultSetting":
                    return "result-setting"
                assert attr == "children-Rfc2889AddrCachingCapacityConfig"
                return "config" if expanded == 2 else ""
            if handle.startswith("port"):
                idx = int(handle[-1])
                if attr == "children-Generator":
                    return f"generator{idx}"
                assert attr == "children-StreamBlock"
                if idx == 3 and failure != "monitor_stream":
                    return ""
                return f"stream{idx}"
            if handle.startswith("generator"):
                return "STOPPED"
            if handle.startswith("params"):
                return "port" + handle[-1]
            if handle.startswith("device"):
                if attr == "AffiliationPort-targets":
                    return "port" + ("3" if failure == "device_port" else handle[-1])
                return "eth" + handle[-1]
            if handle.startswith("eth"):
                return "02:00:00:00:00:0" + handle[-1]
            if handle == "config":
                defaults = {"CustomFrameSizeList": "64",
                            "LearningFreqMode": "LEARN_EVERY_ITERATION",
                            "LearningMode": "L2_LEARNING", "LearningRateMode": "FPS",
                            "FrameSizeIterationMode": "CUSTOM", "EnableLearning": "TRUE",
                            "ResultsOption": "CLASSIC", "EnableIncludeTestPortAddr": "FALSE"}
                return defaults[attr] if attr in defaults else str(settings[attr])
            if handle.startswith("stream"):
                idx = int(handle[-1])
                return {"children-RangeModifier": f"modifier{idx}", "children-TableModifier": "",
                        "FrameConfig": "<frame />", "SrcBinding-targets": f"device{idx}",
                        "DstBinding-targets": f"device{3 - idx}",
                        "ExpectedRx-targets": f"port{3 - idx}"}[attr]
            if handle.startswith("modifier"):
                return {"OffsetReference": "eth.dstMac" if handle.endswith("1") else "eth.srcMac",
                        "Active": "TRUE", "Data": "0", "RecycleCount": "51", "StepValue": "1"}[attr]
            if handle == "dataset":
                snapshots += 1
                return "" if snapshots == 1 else "row1 row2 row3"
            if handle.startswith("row"):
                idx = int(handle[-1])
                if attr == "ResultChild-sources":
                    return f"generator{idx}"
                return str(generator_frames[idx - 1] if reading_results else 0)
            if handle == "result-setting":
                return str(self.benchmark_result_dir / "out.db") if reading_results else ""
            raise AssertionError((handle, attr))

        def _eval(self, script):
            nonlocal active_state, cleared, created, expanded, reading_results, snapshots
            calls.append(script)
            if script.startswith("list ") and "CounterTimestamp" in script:
                idx = next(index for index in (1, 2, 3) if f"row{index}" in script)
                if reading_results:
                    timestamp = "first-stop" if snapshots <= 2 or failure == "stop_stale" else (
                        "refreshed-stop")
                    return f"{generator_frames[idx - 1]} {timestamp}"
                if cleared and snapshots > 2 and failure != "clear_stale":
                    return "0 after-clear"
                return "0 before-clear"
            if script.startswith("list "):
                active_state = next(states, active_state)
                if not reading_results and active_state == "IDLE" and self.benchmark_started:
                    snapshots = 0
                reading_results = active_state == "IDLE" and self.benchmark_started
                return f"{active_state} OK PASSED"
            if "stc::create EmulatedDeviceGenParams" in script:
                created += 1
                return f"params{created}"
            if "DeviceGenConfigExpand" in script:
                expanded += 1
                return f"-State COMPLETED -ReturnList {{device{expanded}}}"
            if "stc::subscribe" in script:
                return "dataset"
            if "ResultsClearAll" in script:
                cleared = True
                snapshots = 0
                return "-State COMPLETED"
            if "QueryResult" in script:
                columns = " ".join(RESULT_FIELDS)
                return f"-Columns {{{columns}}} -Output {{{{0 0 51 49 49 0}} {{1 0 100 98 98 0}}}}"
            return "-State COMPLETED"

    session = ScriptedSession(verify=False)
    session.recipe = RECIPE
    session.ports = {port: f"port{index}" for index, port in enumerate(ports, start=1)}
    session.readback = CONTRACT
    arguments = dict(zip(("test_port", "learning_port", "monitor_port"), ports, strict=True))
    if failure in {"monitor_stream", "device_port", "clear_stale"}:
        with pytest.raises(MCPError, match="监视端口|可确认归属|清零后未"):
            run_hlt_action(session, "caching_config", {**arguments, "settings": settings})
        assert RECIPE in session.active
        with pytest.raises(MCPError, match="保留预约"):
            session.close()
        assert not any("SequencerStart" in script for script in calls)
        if failure == "clear_stale":
            assert sum("ResultsClearAll" in script for script in calls) == 1
        return
    configured = run_hlt_action(session, "caching_config", {**arguments, "settings": settings})
    assert configured["test"]["port_handle"] == "port1"
    assert configured["learning"]["port_handle"] == "port2"
    assert expanded == 2
    assert configured["generator_before_clear"][ports[2]]["timestamp"] == "before-clear"
    assert configured["generator_baseline"][ports[2]]["timestamp"] == "after-clear"
    assert sum("ResultsClearAll" in script for script in calls) == 1
    run_hlt_action(session, "benchmark_start", {})
    assert not run_hlt_action(session, "benchmark_state", {})["finished"]
    assert run_hlt_action(session, "benchmark_stopped", {})["stopped"]
    result = run_hlt_action(session, "caching_results", {})
    assert not session.active
    if failure == "monitor_tx":
        assert result["measurement_gap"] == "监视端口实际发送了帧"
    elif failure == "stop_stale":
        assert "停流后刷新未" in result["measurement_gap"]
        assert "first-stop" in result["measurement_gap"]
    else:
        assert [trial["outcome"] for trial in result["trials"]] == ["bounded", "upper_bound"]
        assert result["generator_counts"][ports[2]]["timestamp"] == "refreshed-stop"
