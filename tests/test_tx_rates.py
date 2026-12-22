"""TestCenter stream rate readback, independent of chassis availability."""
import csv
import json
from unittest.mock import Mock

import pytest

from spirent_mcp import runs
from spirent_mcp.report_docx import _build_actual
from spirent_mcp.tx_rates import TxRates, attach_rates


def test_rate_samples_use_distinct_vendor_updates_and_the_requested_unit(tmp_path):
    samples = TxRates()
    for stamp, fps in [(10, 0), (11, 99), (11, 500), (9, 900), (12, 101)]:
        samples.observe({"CounterTimestamp": stamp, "FrameRate": fps,
                         "BitRate": fps * 1024, "L1BitRate": fps * 1184})
    # Different targets on the same port. Use HLT bindings even if results are reordered.
    streams = [{"tx_port": "2/9", **rate} for rate in [
        {"rate_pps": 100}, {"rate_bps": 120_000}, {"rate_percent": 0.01184},
    ]]
    rows = [{"row_type": "stream", "stream_id": f"sb{i}", "request_index": i,
             "tx_port": "2/9", "tx_frames": 320} for i in (1, 2, 0)]
    attach_rates(rows, {"sb1": samples, "sb2": samples, "sb0": samples},
                 streams, {"2/9": 1_000_000_000})
    bps, percent, pps = rows
    assert bps["tx_rate_error_pct"] == pytest.approx(-4 / 3)
    assert bps["tx_l1_bps"] == 118400 and bps["tx_bps"] == 102400
    assert percent["tx_target_bps"] == pytest.approx(118400)
    assert percent["tx_rate_error_pct"] == pytest.approx(0)
    assert pps["tx_rate_samples"] == 2 and pps["tx_counter_timestamp"] == 12
    assert (pps["tx_rate_min"], pps["tx_pps"], pps["tx_rate_max"]) == (99, 100, 101)
    assert pps["tx_rate_error_pct"] == 0
    assert "request_index" not in pps
    path = runs._export_csv(tmp_path / "rates.csv", rows)
    with path.open(encoding="utf-8-sig") as f:
        assert list(csv.DictReader(f))[2]["tx_rate_error_pct"] == "0.0"
    ports = [{"row_type": "port", "port": f"1/{i}"} for i in range(1, 9)]
    actual = _build_actual({"mode": "live", "rows": ports + rows, "params": {"duration_sec": 3}})
    assert "实发均值 100 pps" in actual and "有效样本 2 个" in actual
    assert "范围 99–101 pps" in actual


def test_missing_or_stale_measurements_are_not_zero_error():
    series = TxRates()
    for stamp, value in [(None, 200), (0, 0), (10, 20), (11, None), (12, float("nan")),
                         (13, -1), (14, 0), (14, 64000)]:
        series.observe({"CounterTimestamp": stamp, "L1BitRate": value, "BitRate": 64000})
    row = series.summary({"rate_bps": 64000}, None)
    assert row["tx_rate_samples"] == 1
    assert row["tx_rate_status"] == "insufficient_samples" and row["tx_rate_error_pct"] is None
    assert series.summary({"rate_pps": 100}, None)["tx_pps"] is None
    series.observe({"CounterTimestamp": 15, "L1BitRate": 0})
    assert series.summary({"rate_bps": 64000}, None)["tx_rate_error_pct"] == -100
    missing = series.summary({"rate_percent": 0.0064}, None)
    assert missing["tx_rate_status"] == "missing_line_speed"
    assert missing["tx_rate_error_pct"] is None


def test_short_low_rate_count_is_only_a_reference():
    stream = {"tx_port": "1/1", "frame_size": 128, "rate_bps": 50000}
    row = {"row_type": "stream", "stream_id": "sb", "request_index": 0,
           "tx_port": "1/1", "tx_frames": 427}
    raw = TxRates()
    raw.observe({"CounterTimestamp": None, "L1BitRate": 50000})
    attach_rates([row], {"sb": raw}, [stream], {}, 10)
    assert row["tx_rate_status"] == "insufficient_samples"
    assert row["tx_rate_reason"] == "no_counter_timestamp"
    assert row["tx_rate_samples_required"] == 2
    assert row["tx_pps"] is row["tx_l1_bps"] is row["tx_rate_error_pct"] is None
    assert row["tx_estimate_source"] == "tx_frames/configured_duration"
    assert row["tx_estimate_pps"] == pytest.approx(42.7)
    assert row["tx_estimate_l1_bps"] == pytest.approx(50556.8)
    text = _build_actual({"mode": "live", "rows": [row]})
    assert "按配置时长估算 42.7 pps" in text and "未计算偏差" in text


def test_tcl_poll_preserves_one_snapshot_per_running_fixed_stream():
    tcl = pytest.importorskip("tkinter").Tcl()
    for script in ("session.tcl", "traffic.tcl"):
        tcl.eval((runs.VENDOR / script).read_text(encoding="utf-8"))
    tcl.eval("""
        set stage2_tx_indices {p1 {sb1 0 sb2 1 sb3 2} p2 {sb4 3}}
        namespace eval stc {
            proc get {h {attr ""}} {
                switch -- "$h:$attr" {
                    p1:-Location {return //lab/1/1}
                    p2:-Location {return //lab/1/2}
                    p1:-children-Generator {return g1}
                    p2:-children-Generator {return g2}
                    g1:-State {return RUNNING}
                    g2:-State {return STOPPED}
                    sb1:-children-TxStreamResults {return tr1}
                    sb2:-children-TxStreamResults {return {tr2 tr3}}
                    sb4:-children-TxStreamResults {return tr1}
                    tr1: {return {-FrameRate 100 -BitRate 102400 -L1BitRate 118400
                                  -CounterTimeStamp 1700000000000000123}}
                    default {error "unavailable"}
                }
            }
        }
    """)
    poll = json.loads(tcl.eval("stage2_traffic_live_poll {p1 p2}"))
    assert poll["tx_rates"] == {
        "sb1": {"CounterTimestamp": 1700000000000000123, "FrameRate": 100,
                "BitRate": 102400, "L1BitRate": 118400},
        "sb2": None,
    }


@pytest.mark.parametrize("method", ["traffic", "protocol"])
def test_polling_attaches_rates_only_to_the_matching_round(method, tmp_path, monkeypatch):
    clock = 0

    def advance(job, seconds):
        nonlocal clock
        clock += seconds

    monkeypatch.setattr(runs.time, "monotonic", lambda: clock)
    monkeypatch.setattr(runs, "_wait_poll_slice", advance)
    links = json.dumps([{"port": p, "online": "true", "link_status": "UP",
                         "line_speed_status": "SPEED_1G"} for p in ("1/1", "1/2")])
    stream = {"tx_port": "1/1", "rx_ports": ["1/2"], "rate_pps": 100}
    params = {"ports": ["1/1", "1/2"], "duration_sec": 3, "streams": [stream]}
    rows = json.dumps([{"row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2"],
                        "stream_id": "sb", "request_index": 0, "tx_frames": 320}])

    def round_data(pps):
        updates = [
            json.dumps({"tx_rates": {"sb": {"FrameRate": pps, "CounterTimestamp": stamp}}})
            for stamp in (1, 2, 3)
        ]
        return ["{}", *updates, rows]

    if method == "traffic":
        params["prelearn"] = True
        before = [*round_data(90), "OK"]
    else:
        before = ["OK", '{"all_up":true}']
    bridge = Mock()
    bridge.eval.side_effect = [links, *before, *round_data(100)]
    sanity = {}
    final = runs._run_live_execution(bridge, runs.Job(), method, params, sanity, tmp_path / "log")
    assert final[0]["tx_pps"] == 100
    assert final[0]["tx_rate_samples"] == 2
    assert final[0]["tx_rate_error_pct"] == 0
    if method == "traffic":
        assert sanity["prelearn"]["rows"][0]["tx_rate_error_pct"] == -10
