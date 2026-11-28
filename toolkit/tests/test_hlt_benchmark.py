"""Independent sequence/generator stop and current-run summary contracts."""
from __future__ import annotations

from pathlib import Path

import pytest
from stc_toolkit.hlt_benchmark import RECIPE
from stc_toolkit.hltapi import HltSession

from spirent_mcp.core.errors import MCPError


class _Bridge:
    def __init__(self, result_file: Path):
        self.state = "IDLE"
        self.generators = ["STOPPED", "STOPPED"]
        self.result_file = result_file
        self.columns = "{Frame Size} Trial {Percent Wire} Tx Rx"
        self.rows = "{64 1 60 1500 1500} {128 1 55 1000 1000}"
        self.writes = []

    def eval(self, script: str) -> str:
        assert "::mcp_rfc2544_session" in script
        if '"sequencer1" -TestState' in script:
            return f"{self.state} {{}} PASSED"
        if '"generator1" -State' in script:
            return self.generators[0]
        if '"generator2" -State' in script:
            return self.generators[1]
        if "-CurrentResultFileName" in script:
            return str(self.result_file)
        if "stc::perform QueryResult" in script:
            return f"-Columns {{{self.columns}}} -Output {{{self.rows}}}"
        if "stc::perform" in script:
            self.writes.append(script)
            return "-State COMPLETED -Status {}"
        raise AssertionError(script)


def _session(tmp_path: Path) -> tuple[HltSession, _Bridge]:
    bridge = _Bridge(tmp_path / "current.db")
    session = HltSession(bridge, verify=False)
    session.recipe = RECIPE
    session.ports = {"1/1/1": "port1", "1/1/2": "port2"}
    session.benchmark_generators = {"1/1/1": "generator1", "1/1/2": "generator2"}
    session.benchmark_sequencer = "sequencer1"
    session.benchmark_result_setting = "setting1"
    session.benchmark_configuring = True
    session.benchmark_setup = {
        "FrameSizeList": [64, 128], "NumOfTrials": 1, "RateLowerLimit": 50, "RateUpperLimit": 80,
    }
    session.benchmark_result_dir = tmp_path
    session.readback = {
        "revision": 1, "trial_base": 1, "throughput_unit": "percent_line_rate",
        "rx_scope": "expected_rx_port",
        "columns": {"frame_size_bytes": "Frame Size", "trial": "Trial",
                    "throughput_pct": "Percent Wire", "tx_frames": "Tx", "rx_frames": "Rx"},
    }
    return session, bridge


def test_pause_cannot_finish_and_generators_are_stopped_only_after_idle(tmp_path):
    session, bridge = _session(tmp_path)
    session.benchmark_start()
    assert not session.benchmark_state(completion=True)["finished"]
    bridge.state = "RUNNING"
    assert session.benchmark_state(completion=True)["observed_running"]
    bridge.state = "PAUSE"
    with pytest.raises(MCPError, match="暂停"):
        session.benchmark_state(completion=True)
    session.benchmark_stop_sequence()
    session.benchmark_stop_sequence()
    assert len(bridge.writes) == 2
    assert '-SequencerTestState "NO_CHANGE"' in bridge.writes[-1]
    bridge.generators = ["RUNNING", "RUNNING"]
    session.benchmark_stop_generators()
    assert len(bridge.writes) == 2
    bridge.state = "IDLE"
    session.benchmark_stop_generators()
    assert '-GeneratorList [list "generator1" "generator2"]' in bridge.writes[-1]
    bridge.generators[0] = "STOPPED"
    assert not session.benchmark_stopped()["stopped"]
    with pytest.raises(MCPError, match="保留预约"):
        session.close()
    bridge.generators[1] = "STOPPED"
    assert session.benchmark_stopped()["stopped"]
    assert not session.active


@pytest.mark.parametrize("rows", [
    "{64 1 60 1500 1500}",
    "{64 1 60 1500 1500} {64 1 55 1000 1000}",
    "{64 1 60 1500 1500} {128 1 55 1000 999}",
])
def test_invalid_or_incomplete_result_retains_raw_rows(tmp_path, rows):
    session, bridge = _session(tmp_path)
    session.benchmark_started = session.benchmark_saw_running = True
    bridge.rows = rows
    result = session.benchmark_results()
    assert result["raw_output"] == rows
    assert result["measurement_gap"]
    assert "min_throughput_pct" not in result


def test_result_uses_exact_columns_and_does_not_query_old_file(tmp_path):
    session, bridge = _session(tmp_path)
    session.benchmark_started = session.benchmark_saw_running = True
    result = session.benchmark_results()
    assert result["min_throughput_pct"] == 55
    assert result["samples"][1]["frame_size_bytes"] == 128
    session.benchmark_before_file = str(bridge.result_file)
    stale = session.benchmark_results()
    assert stale["measurement_gap"]
    assert "raw_output" not in stale


@pytest.mark.parametrize(("rate", "valid"), [(40, False), (49.999, True), (49.998, False),
                                             (80.001, True), (80.002, False)])
def test_result_must_match_search_bounds_with_rounding_tolerance(tmp_path, rate, valid):
    session, bridge = _session(tmp_path)
    session.benchmark_started = session.benchmark_saw_running = True
    bridge.rows = f"{{64 1 {rate} 1500 1500}} {{128 1 55 1000 1000}}"
    result = session.benchmark_results()
    assert result["raw_output"] == bridge.rows
    if valid:
        assert result["min_throughput_pct"] == min(rate, 55)
    else:
        assert result["measurement_gap"] == "结果吞吐超出本次搜索负载范围"
        assert "min_throughput_pct" not in result
