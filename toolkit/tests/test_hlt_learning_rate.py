"""Offline address-learning result and scoped configuration contracts."""
from types import SimpleNamespace

import pytest
from stc_toolkit import hlt_caching
from stc_toolkit import hlt_learning_rate as learning

from spirent_mcp.core.errors import MCPError

SETTINGS = {
    "AgingTime": 300, "FrameSize": 64, "MacAddrCount": 100, "NumOfTrials": 1,
    "MinLearningRate": 100, "InitialLearningRate": 490, "MaxLearningRate": 500, "Resolution": 10,
}
ITERATION_FIELDS = (
    "trial", "iteration", "configured_learning_fps", "offered_learning_fps",
    "test_tx_frames", "learning_rx_frames", "test_flood_frames", "learning_flood_frames",
    "monitor_flood_frames", "first_learning_to_last_verification_sec",
)
READBACK = {
    "layout": "iterations", "revision": 1, "trial_base": 0, "iteration_base": 0,
    "generator_counter_scope": "terminal_snapshot",
    "offered_rate_scope": "learning_port_measured_tx_fps",
    "verification_scope": "test_to_learning_fixed_mac_count",
    "flood_scope": "verification_traffic_by_role", "timing_scope": "observed_learning_to_verify",
    "columns": {field: field for field in ITERATION_FIELDS},
}
SUMMARY = {
    "layout": "trial_summary", "revision": 1, "trial_base": 0, "single_trial_summary": True,
    "generator_counter_scope": "terminal_snapshot",
    "summary_scope": "vendor_final_configured_learning_fps",
    "columns": {"reported_learning_fps": "OptimalLearningRate"},
}


def _table(columns, rows):
    return {"columns": list(columns), "rows": [[str(value) for value in row] for row in rows]}


@pytest.mark.parametrize(("second_flood", "outcome"), [(1, "converged"), (0, "upper_bound")])
def test_iteration_uses_measured_learning_fps_and_role_specific_flood(second_flood, outcome):
    assert learning.learning_rate_readback_valid(READBACK)
    table = _table(ITERATION_FIELDS, [
        (0, 0, 490, 485.5, 100, 100, 0, 0, 0, 60.2),
        (0, 1, 500, 498.5, 100, 100, 0, second_flood, 0, 59),
    ])
    iterations, trials = learning.normalize_learning_rate_table(table, READBACK, SETTINGS)
    assert iterations[1]["passed_search_point"] is (second_flood == 0)
    assert trials[0]["outcome"] == outcome
    assert trials[0]["verified_lower"] == (485.5 if second_flood else 498.5)
    assert trials[0]["known_failed_upper"] == (498.5 if second_flood else None)


def test_iteration_rejects_full_window_at_the_aging_boundary():
    table = _table(ITERATION_FIELDS, [(0, 0, 490, 485.5, 100, 100, 0, 0, 0, 300)])
    with pytest.raises(ValueError, match="老化"):
        learning.normalize_learning_rate_table(table, READBACK, SETTINGS)


def test_vendor_optimal_summary_can_report_configured_fps_without_measured_bound():
    assert learning.learning_rate_readback_valid(SUMMARY)
    table = _table(["OptimalLearningRate"], [(500,)])
    points, trials = learning.normalize_learning_rate_table(table, SUMMARY, SETTINGS)
    assert points == []
    assert trials == [{"trial": 1, "configured_learning_fps": 500, "reported_learning_fps": 500,
                       "reported_rate_basis": "configured", "verified_lower": None,
                       "known_failed_upper": None, "outcome": "upper_bound"}]
    with pytest.raises(ValueError, match="唯一试次"):
        learning.normalize_learning_rate_table(table, SUMMARY, {**SETTINGS, "NumOfTrials": 2})


@pytest.mark.parametrize("bad_readback", [None, "Resolution"])
def test_configuration_checks_the_roles_and_applied_resolution(monkeypatch, bad_readback):
    calls = []
    ports = ["1/1/1", "1/1/2", "1/1/3"]
    defaults = {"CustomFrameSizeList": "64", "LearningFreqMode": "LEARN_EVERY_ITERATION",
                "LearningMode": "L2_LEARNING", "FrameSizeIterationMode": "CUSTOM",
                "EnableLearning": "TRUE", "ResultsOption": "CLASSIC",
                "L2LearningRepeatCount": "5", "DelayAfterTransmission": "15"}

    def get(handle, attr):
        if handle in {"project", "seq"}:
            return "config" if attr.startswith("children-Rfc") and calls else ""
        if handle == "result-setting":
            return "previous"
        if attr == bad_readback:
            return "0"
        return defaults[attr] if attr in defaults else str(SETTINGS[attr])

    session = SimpleNamespace(
        recipe=learning.RECIPE, active=False, benchmark_setup={}, verify=False, readback={},
        benchmark_sequencer="seq", benchmark_result_setting="result-setting", _get=get,
        _port=lambda port: f"port-{port}", _eval=lambda script: "",
    )
    monkeypatch.setattr(learning, "prepare_benchmark", lambda *_: "project")
    monkeypatch.setattr(learning, "benchmark_device", lambda _, project, port, mac: {
        "device": f"device-{port}", "eth_mac": mac,
    })
    monkeypatch.setattr(learning, "_perform",
                        lambda self, command, **attrs: calls.append((command, attrs)) or {})
    monkeypatch.setattr(learning, "_arm_role_counters", lambda *args, **kw: {})
    if bad_readback:
        with pytest.raises(MCPError, match="逐轮二层学习"):
            learning.learning_rate_config(session, *ports, SETTINGS)
        assert not session.benchmark_setup
    else:
        configured = learning.learning_rate_config(session, *ports, SETTINGS)
        assert configured["operation"]["L2LearningRepeatCount"] == "5"
        assert session.benchmark_before_file == "previous"
    assert calls == [(learning.SETUP_COMMAND, {
        **SETTINGS, "LearningFreqMode": "LEARN_EVERY_ITERATION",
        "SrcDeviceList": ["device-port-1/1/1"], "DstDeviceList": ["device-port-1/1/2"],
        "MonitorPortList": ["port-1/1/3"],
    })]


@pytest.mark.parametrize(("kind", "active", "count", "step", "changes"), [
    ("RangeModifier", "FALSE", "100", "1", False),
    ("RangeModifier", "TRUE", "1", "1", False),
    ("RangeModifier", "TRUE", "100", "0x00", False),
    ("RangeModifier", "TRUE", "100", "1", True),
    ("TableModifier", "TRUE", "", "", True),
])
def test_single_address_observation_checks_actual_mac_variation(
        monkeypatch, tmp_path, kind, active, count, step, changes):
    def get(handle, attr):
        if attr == "children-StreamBlock":
            return {"test": "test-flow", "learning": "learning-flow", "monitor": ""}[handle]
        if handle == "modifier":
            return {"OffsetReference": "eth.srcMac", "Active": active, "Data": "00 01",
                    "RecycleCount": count, "StepValue": step}[attr]
        role, peer = ("test", "learning") if handle == "test-flow" else ("learning", "test")
        if attr.startswith("children-"):
            return "modifier" if role == "learning" and attr == f"children-{kind}" else ""
        return {"FrameConfig": "<frame />", "SrcBinding-targets": f"{role}-dev",
                "DstBinding-targets": f"{peer}-dev", "ExpectedRx-targets": peer}[attr]

    snapshot = []
    monkeypatch.setattr(hlt_caching, "_perform",
                        lambda self, command, **attrs: snapshot.append(command) or {})
    session = SimpleNamespace(_get=get, _port=lambda port: port, _eval=lambda script: "dataset",
                              benchmark_result_dir=tmp_path)
    devices = ({"device": "test-dev", "eth": "test-eth"},
               {"device": "learning-dev", "eth": "learning-eth"})
    ports = ["test", "learning", "monitor"]
    if changes:
        with pytest.raises(MCPError, match="单地址配置"):
            hlt_caching._observe_roles(
                session, "project", ports, "learning-rate-sequence.xml", fixed_devices=devices)
        assert snapshot == ["SaveAsXml"]
    else:
        evidence, dataset = hlt_caching._observe_roles(
            session, "project", ports, "learning-rate-sequence.xml", fixed_devices=devices)
        assert dataset == "dataset" and evidence["learning"]["port"] == "learning"
        assert snapshot == []
