"""Mesh summary evidence must preserve matrix coverage, scope and direction."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from stc_toolkit.hlt_forwarding import (
    RESULT_VIEW,
    _independent_counts,
    _match_calibration,
    _observe_sequence,
    forwarding_profile_valid,
    forwarding_readback_valid,
    forwarding_results,
    normalize_forwarding_table,
)

from spirent_mcp.core.errors import MCPError

READBACK = {
    "revision": 1, "trial_base": 0, "single_trial": False, "single_load": False,
    "link_up": "UP", "full_duplex": "TRUE", "tx_duration_unit": "microseconds",
    "columns": {"frame_size_bytes": "FrameSize", "trial": "Trial",
                "intended_load_pct": "IntendedLoad(%)", "tx_frames": "TxSignatureFrameCount",
                "rx_frames": "RxFrameCount", "offered_fps": "OfferedLoad(fps)",
                "forwarding_fps": "ForwardingRate(fps)"},
}
SETTINGS = {"FrameSizeList": [64], "NumOfTrials": 2, "LoadList": [25, 50], "Duration": 10}


def _result() -> dict:
    return {"columns": list(READBACK["columns"].values()), "rows": [
        # 25% across all ports offers 1.1 Mfps in theory. Flow control lowers actual load.
        ["64", "0", "25", "2000000", "1000000", "200000", "100000"],
        ["64", "0", "50", "3000000", "2000000", "300000", "200000"],
        ["64", "1", "25", "2000000", "2000000", "200000", "200000"],
        ["64", "1", "50", "3000000", "0", "300000", "0"],
    ]}


def test_complete_matrix_preserves_reduced_offered_load_and_zero_rx():
    assert forwarding_readback_valid(READBACK)
    points = normalize_forwarding_table(_result(), SETTINGS, READBACK, ports=3, line_bps=1e9)
    assert points[0]["intended_load_per_port_pct"] == 25
    assert points[0]["aggregate_offered_capacity_pct"] == pytest.approx(4.48)
    assert points[0]["aggregate_forwarding_fps"] == 100000
    assert points[-1]["loss_pct"] == 100
    assert points[-1]["correct_rx_frames"] == 0


@pytest.mark.parametrize(("project_enabled", "sequence_enabled"),
                         [("FALSE", "FALSE"), ("TRUE", "FALSE"), ("FALSE", "TRUE")])
def test_sequence_verifies_disabled_traffic_precheck_independent_of_frequency(
        tmp_path, monkeypatch, project_enabled, sequence_enabled):
    attrs = {"CustomFrameSizeList": "64", "FrameSizeIterationMode": "CUSTOM",
             "CustomLoadList": "25 50", "LoadType": "CUSTOM", "NumOfTrials": "2",
             "DurationSeconds": "10", "DurationMode": "SECONDS", "EnableLearning": "TRUE",
             "LearningMode": "L2_LEARNING", "LearningFreqMode": "LEARN_EVERY_ITERATION",
             "LoadUnits": "PERCENT_LINE_RATE", "ResultsOption": "CLASSIC",
             "EnableTrafficVerification": project_enabled,
             "TrafficVerificationFreqMode": "VERIFY_EVERY_ITERATION",
             "BurstSizeIterationMode": "STEP", "BurstSizeStart": "1", "BurstSizeEnd": "1"}
    config_type = "Rfc2889MaxForwardingRateConfig"
    export = ET.Element("System")
    sequencer = ET.SubElement(export, "Sequencer")
    group = ET.SubElement(sequencer, "Rfc2889MaxForwardingRateSequencerGroupCommand")
    method = ET.SubElement(group, "Rfc2889MaxForwardingRateCommand")
    ET.SubElement(method, config_type, {**attrs, "EnableTrafficVerification": sequence_enabled})

    def save(_session, command, **params):
        assert command == "SaveAsXml"
        ET.ElementTree(export).write(params["FileName"])

    def get(handle, key):
        if handle == "project" and key == f"children-{config_type}":
            return "config"
        assert handle == "config"
        return attrs.get(key, "")

    monkeypatch.setattr("stc_toolkit.hlt_forwarding._perform", save)
    session = SimpleNamespace(_get=get, benchmark_result_dir=tmp_path)
    if project_enabled == sequence_enabled == "FALSE":
        result = _observe_sequence(session, "project", SETTINGS)
        assert result["sequence_config"]["EnableTrafficVerification"] == "FALSE"
    else:
        with pytest.raises(MCPError, match="执行参数"):
            _observe_sequence(session, "project", SETTINGS)


@pytest.mark.parametrize(("change", "message"), [
    ("duplicate", "重复"), ("missing", "不完整"), ("truncated", "截断"),
    ("wrong_window", "发流时长"), ("outside_load", "配置负载"),
    ("overoffered", "超过"),
])
def test_bad_matrix_cannot_produce_sample_peak(change, message):
    result = _result()
    rows = result["rows"]
    if change == "duplicate":
        rows[1] = rows[0][:]
    elif change == "missing":
        rows.pop()
    elif change == "truncated":
        rows[0].pop()
    elif change == "wrong_window":
        rows[0][-2] = "100000"
    elif change == "outside_load":
        rows[0][2] = "26"
    else:
        rows[0][3:] = ["20000000", "10000000", "2000000", "1000000"]
    with pytest.raises(ValueError, match=message):
        normalize_forwarding_table(result, SETTINGS, READBACK, ports=3, line_bps=1e9)


def test_negative_calibration_requires_actual_wrong_egress_excluded_from_database():
    independent = {"paths": {"a": ("P1", "P3"), "b": ("P2", "P1")},
                   "tx": {"a": 100, "b": 100},
                   "rx": [{"stream": "a", "port": "P2", "unique_signatures": 100},
                          {"stream": "b", "port": "P1", "unique_signatures": 99}],
                   "tx_windows_sec": {"P1": 10, "P2": 10}}
    row = {"tx_frames": 200, "correct_rx_frames": 99,
           "aggregate_offered_fps": 20, "vendor_forwarding_fps": 9.9}
    proof = _match_calibration(row, independent, 10)
    assert proof["wrong_egress_frames"] == 100
    assert forwarding_profile_valid({"ports": ["a", "b", "c"],
                                     "aggregate_calibration": proof}, ["c", "a", "b"])
    with pytest.raises(ValueError, match="厂商汇总"):
        _match_calibration({**row, "correct_rx_frames": 199}, independent, 10)
    correct_only = deepcopy(independent)
    correct_only["rx"].pop(0)
    with pytest.raises(ValueError, match="错口签名帧"):
        _match_calibration(row, correct_only, 10)


def test_calibration_reads_reused_result_handles_before_turning_page(monkeypatch):
    pages = {"tx": 1, "rx": 1}
    refresh = []

    def perform(_session, command, **params):
        assert command == "RefreshResultView"
        dataset = params["ResultDataSet"]
        refresh.append((dataset, pages[dataset]))

    def configure(dataset, attrs):
        pages[dataset] = attrs["PageNumber"]
        return ""

    def get(handle, attr):
        if handle in pages:
            return str(pages[handle]) if attr == "PageNumber" else (
                "2" if attr == "TotalPageCount" else f"{handle}_row")
        if handle == "tx_row":
            return ("first" if pages["tx"] == 1 else "second") if attr == "parent" else "100"
        if handle == "rx_row":
            return ("first" if pages["rx"] == 1 else "second") if attr == "parent" else "rx_child"
        if handle == "rx_child":
            return {"parent": "analyzer", "SigFrameCount": "50", "DuplicateFrameCount": "1"}[attr]
        if handle == "analyzer":
            return "p2" if pages["rx"] == 1 else "p1"
        if handle == "windows":
            return "window1 window2 window3"
        if handle.startswith("window"):
            return "10" if attr == "TxDuration" else f"g{handle[-1]}"
        assert handle == "first"
        return {"ExpectedRx-targets": "p3", "DstBinding-targets": "device2"}[attr]

    monkeypatch.setattr("stc_toolkit.hlt_forwarding._perform", perform)
    monkeypatch.setattr("stc_toolkit.hlt_forwarding.tclgen.render_config", configure)
    ports = {f"P{i}": f"p{i}" for i in (1, 2, 3)}
    session = SimpleNamespace(
        _get=get, _port=ports.__getitem__, _eval=lambda _: None, ports=ports,
        benchmark_generators={f"P{i}": f"g{i}" for i in (1, 2, 3)},
        readback={"tx_duration_unit": "seconds"},
        forwarding_calibration={
            "paths": {"P1": {"P2": ["first"]}, "P2": {"P1": ["second"]}},
            "datasets": {"tx": "tx", "rx": "rx", "window": "windows"},
            "probe": ("first", "P2", "P3", "device2"),
        },
    )
    observed = _independent_counts(session)
    assert observed["tx"] == {"first": 100, "second": 100}
    assert observed["rx"] == [
        {"stream": "first", "port": "P2", "unique_signatures": 49},
        {"stream": "second", "port": "P1", "unique_signatures": 49},
    ]
    assert refresh == [("tx", 1), ("tx", 2), ("rx", 1), ("rx", 2)]


def test_low_rate_display_tolerance_cannot_inflate_product_sample_peak(monkeypatch):
    result = {"columns": list(READBACK["columns"].values()),
              "rows": [["64", "0", "25", "1", "1", "0.1", "0.6"]]}

    def table(_session, view, **_kwargs):
        assert view == RESULT_VIEW
        return result

    monkeypatch.setattr("stc_toolkit.hlt_forwarding.benchmark_result_table", table)
    session = SimpleNamespace(
        forwarding_calibration={}, readback=READBACK, ports=["p1", "p2", "p3"],
        forwarding_line_bps=1e9, benchmark_setup={**SETTINGS, "LoadList": [25], "NumOfTrials": 1},
    )
    measured = forwarding_results(session)
    assert measured["points"][0]["vendor_forwarding_fps"] == 0.6
    assert measured["min_aggregate_sample_peak_fps"] == pytest.approx(0.1)
    assert measured["min_aggregate_sample_peak_fps"] < 0.5
