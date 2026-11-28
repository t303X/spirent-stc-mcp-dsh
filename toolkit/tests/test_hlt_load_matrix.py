"""Check matrix rows against vendor mode, actual send point and receive counts."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from stc_toolkit import hlt_benchmark
from stc_toolkit.hlt_load_matrix import (
    FRAME_LOSS,
    LATENCY,
    configure_matrix,
    matrix_fields,
    read_matrix,
)

from spirent_mcp.core.errors import MCPError

SETTINGS = {"FrameSizeList": [128], "NumOfTrials": 1, "LoadList": [50, 90]}
CONTRACT = {"trial_base": 0, "offered_tolerance_pp": 0.1, "latency_unit": "ns"}


def _row(load: str, rx: str = "100", **extra: str) -> dict:
    return {"frame_size_bytes": "128", "trial": "0", "configured_load_pct": load,
            "offered_load_pct": load, "tx_frames": "100", "rx_frames": rx,
            "latency_min": "2000", "latency_avg": "4000", "latency_max": "8000", **extra}


def test_frame_loss_matrix_preserves_100_percent_loss():
    samples, gaps = read_matrix(FRAME_LOSS, SETTINGS, CONTRACT, [_row("50", "0"), _row("90", "80")])
    assert not gaps
    assert [row["loss_pct"] for row in samples] == [100, 20]


def test_latency_matrix_converts_units_and_keeps_partial_no_receive_evidence():
    samples, gaps = read_matrix(LATENCY, SETTINGS, CONTRACT, [_row("50", "0"), _row("90", "80")])
    assert gaps and "未收到帧" in gaps[0]
    assert samples[0]["latency_avg_us"] is None
    assert samples[1]["latency_avg_us"] == 4
    assert samples[1]["latency_max_us"] == 8


@pytest.mark.parametrize("rows", [
    [_row("50"), _row("50")],
    [_row("50"), _row("80")],
    [_row("50", offered_load_pct="55"), _row("90")],
    [_row("50", "101"), _row("90")],
])
def test_reject_duplicate_off_matrix_wrong_actual_load_or_inconsistent_counters(rows):
    with pytest.raises(ValueError):
        read_matrix(FRAME_LOSS, SETTINGS, CONTRACT, rows)


def test_missing_trial_matrix_is_a_measurement_gap():
    samples, gaps = read_matrix(FRAME_LOSS, SETTINGS, CONTRACT, [_row("50")])
    assert len(samples) == 1
    assert gaps == ["结果表未覆盖本次全部帧长、试次和负载"]


class _Sequence:
    recipe = FRAME_LOSS
    benchmark_sequencer = "sequencer1"

    def __init__(self, *, stale_load: bool = False, extra_root: bool = False):
        self.stale_load = stale_load
        self.extra_root = extra_root
        self.expanded = self.removed = False
        self.commands = []

    def _eval(self, tcl: str) -> str:
        self.commands.append(tcl)
        return "OK"

    def _get(self, handle: str, attr: str) -> str:
        if attr == "BenchmarkingTestCaseRootCommand-targets":
            return "root2" if self.expanded else "root1"
        if attr == "children-Rfc2544FrameLossSequencerGroupCommand":
            return "root2" if self.removed else "root1 root2" if self.expanded else "root1"
        if attr == "children":
            return "metadata1 root2" + (" unrelated" if self.extra_root else "")
        if attr == "children-BenchmarkSequenceableCommandProperties":
            return "metadata1"
        if attr == "children-SequencerLoopCommand":
            return {"root2": "loop1", "loop1": "loop2", "loop2": "loop3", "loop3": "loop4"}[handle]
        relations = {
            "children-Rfc2544FrameLossConfig": ("projectconfig" if handle == "project" else
                                               "sequenceconfig"),
            "children-Rfc2544FrameLossCommand": "testcommand",
            "children-Rfc2544FrameLossProfile": "profile",
            "StreamBlockBinding-targets": "stream1",
            "children-BenchmarkIterateTrialCommand": "trial",
            "children-BenchmarkIterateFrameSizeCommand": "frame",
            "children-BenchmarkIterateWeightedLoadSizeCommand": "load",
            "children-SetDurationCommand": "duration",
            "TrafficGroupList": "trafficgroup",
            "AffiliationTrafficGroup-targets": "stream1",
        }
        if attr in relations:
            return relations[attr]
        if handle == "load" and attr == "CustomLoadList" and self.stale_load:
            return "50 80"
        attrs = {
            "LoadType": "CUSTOM", "CustomLoadList": "50 90", "FrameSizeIterationMode": "CUSTOM",
            "CustomFrameSizeList": "128", "NumOfTrials": "1", "DurationSeconds": "60",
            "DurationMode": "SECONDS", "LoadUnits": "PERCENT_LINE_RATE",
            "UseThroughputRates": "FALSE", "UseExistingStreamBlocks": "TRUE",
            "EnableFrameSizeOnTest": "TRUE", "EnableDetailedResultsCollection": "TRUE",
            "ResultsOption": "CLASSIC", "EnableLoadLoopShortCircuit": "FALSE",
            "NumTrials": "1", "IterationCount": "1", "FrameSizeType": "CUSTOM",
        }
        return attrs[attr]

    def one(self, obj: _Sequence, handle: str, attr: str) -> str:
        value = self._get(handle, attr)
        assert len(value.split()) == 1
        return value

    def perform(self, obj: _Sequence, command: str, **args) -> dict:
        self.commands.append((command, args))
        if command == "ExpandBenchmarkConfig":
            self.expanded = True
        elif command == "SequencerRemove":
            self.removed = True
        return {"state": "COMPLETED"}


@pytest.mark.parametrize(("stale_load", "extra_root"), [(False, False), (True, False),
                                                       (False, True)])
def test_verify_actual_load_loop_and_remove_only_scoped_wizard_root(stale_load, extra_root):
    sequence = _Sequence(stale_load=stale_load, extra_root=extra_root)
    settings = {**SETTINGS, "Duration": 60}
    if stale_load or extra_root:
        with pytest.raises(MCPError, match="生成序列|根命令"):
            configure_matrix(sequence, "project", "stream1", settings, sequence.perform,
                             sequence.one, {"metadata1"})
    else:
        result = configure_matrix(sequence, "project", "stream1", settings, sequence.perform,
                                  sequence.one, {"metadata1"})
        assert result["sequence_root"] == "root2"
        assert result["load_loop"]["CustomLoadList"] == "50 90"
    assert ("SequencerRemove", {"CommandList": ["root1"], "DoDestroy": True}) in sequence.commands


def test_unsupported_result_columns_keep_full_raw_table_inventory(monkeypatch):
    fields = matrix_fields(FRAME_LOSS)
    mapping = dict(zip(fields, ("bytes", "trial", "target", "actual", "sent", "received"),
                       strict=True))
    result_table = {
        "columns": ["bytes", "summary", "target", "actual", "sent", "received"],
        "rows": [["128", "0", "50", "50", "100", "80"]],
        "raw_columns": "bytes summary target actual sent received",
        "raw_output": "{128 0 50 50 100 80}",
    }
    contract = {**CONTRACT, "revision": 1, "load_unit": "percent_line_rate",
                "rx_scope": "expected_rx_port", "complete_test_states": ["PASSED"],
                "columns": mapping}
    monkeypatch.setattr(hlt_benchmark, "benchmark_result_table", lambda *_: result_table)
    session = SimpleNamespace(recipe=FRAME_LOSS, readback=contract, benchmark_setup=SETTINGS)
    result = hlt_benchmark.benchmark_results(session)
    assert result["raw_columns"] == result_table["raw_columns"]
    assert result["raw_output"] == result_table["raw_output"]
    assert result["measurement_gap"]
    assert "max_loss_pct" not in result


@pytest.mark.parametrize(("calibrated", "rows", "valid"), [
    (False, "{128 0 50 50 100 80} {128 0 90 90 100 60}", False),
    (True, "{128 0 50 50 100 80} {128 0 90 90 100 60}", True),
    (True, "{128 0 50 50 100 100} {128 0 90 90 100 100}", False),
    (True, "{128 0 50 50 100 80}", False),
])
def test_terminal_failed_needs_loss_contract_and_complete_positive_loss(
        monkeypatch, tmp_path, calibrated, rows, valid):
    fields = matrix_fields(FRAME_LOSS)
    columns = "bytes trial target actual sent received"
    mapping = dict(zip(fields, columns.split(), strict=True))
    monkeypatch.setattr(hlt_benchmark, "benchmark_stopped",
                        lambda _: {"finished": True, "stopped": True, "test_state": "FAILED"})
    monkeypatch.setattr(hlt_benchmark, "_perform",
                        lambda *_args, **_kwargs: {"attrs": {"Columns": columns, "Output": rows}})
    contract = {**CONTRACT, "revision": 1, "load_unit": "percent_line_rate",
                "rx_scope": "expected_rx_port", "columns": mapping,
                "complete_test_states": ["PASSED", "FAILED"] if calibrated else ["PASSED"]}
    session = SimpleNamespace(
        recipe=FRAME_LOSS, readback=contract, benchmark_setup=SETTINGS,
        benchmark_before_file="", benchmark_result_dir=tmp_path,
        benchmark_result_setting="results1", _get=lambda *_: str(tmp_path / "live.db"),
    )
    result = hlt_benchmark.benchmark_results(session)
    assert result["raw_output"] == rows and result["sequence"]["test_state"] == "FAILED"
    if valid:
        assert result["max_loss_pct"] == 40
        assert "measurement_gap" not in result
    else:
        assert result["measurement_gap"] and "max_loss_pct" not in result
