"""Reduced TestCenter 5.18 summary schemas. All rate columns are aggregate."""
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest

from spirent_mcp import runs
from spirent_mcp.live_results import collect_bench_rows, rfc2544_analysis
from spirent_mcp.report_docx import _build_actual


@pytest.mark.parametrize(("test_type", "table"), [
    ("throughput", "Rfc2544ThroughputPerFrameSizeResult"),
    ("latency", "Rfc2544LatencyPerLoadResult"),
    ("frame_loss", "Rfc2544FrameLossPerLoadResult"),
])
def test_rfc2544_uses_wire_rates_from_same_result_row(tmp_path, test_type, table):
    path = tmp_path / "Summary.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"CREATE TABLE {table} (IntendedBpsLoad, OfferedBpsLoad, OfferedFPSLoad,"
                   " IntendedLoad, OfferedLoad, ThroughputRate, MbpsLineRate)")
        db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?)", [
            # Same rounded percent load. The actual 128 B bidirectional rates differ.
            (200_000_000, 200_000_490.667, 168919.333, 10, 10, 0, 200),
            (64_000, 63_968, 54.027, 0.0064, 0.0064, 0, 0.064),
        ])
    first, second = collect_bench_rows(path, "rfc2544", {"test_type": test_type})
    assert first["tx_rate_source"] == "rfc2544_aggregate"
    assert first["tx_target_bps"] == 200_000_000
    assert first["tx_l1_bps"] == 200_000_490.667
    assert first["tx_pps"] == 168919.333
    assert first["tx_rate_error_pct"] == pytest.approx(0.0002453335)
    assert second["tx_rate_error_pct"] == pytest.approx(-0.05)
    if test_type == "throughput":
        assert first["throughput_pct"] == 0
        assert first["throughput_mbps"] == 200  # legacy vendor field


def test_rfc2544_no_rate_estimates_from_percent_or_missing_counters(tmp_path):
    path = tmp_path / "Summary.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE Rfc2544LatencyPerLoadResult "
                   "(IntendedBpsLoad, OfferedBpsLoad, IntendedLoad, TxSigFrameCount)")
        db.executemany("INSERT INTO Rfc2544LatencyPerLoadResult VALUES (?, ?, 10, 320)", [
            (None, None), (0, 3), (-1, 3), (64_000, None), (64_000, -1),
            (64_000, float("inf")), (64_000, 0),
        ])
    rows = collect_bench_rows(path, "rfc2544", {"test_type": "latency"})
    assert rows[0] == {"load_pct": 10, "tx_frames": 320}
    assert all("tx_rate_error_pct" not in row for row in rows[:-1])
    assert all("tx_pps" not in row for row in rows)
    assert rows[-1]["tx_rate_error_pct"] == -100


def test_short_zero_loss_reports_forwarding_separately_without_changing_vendor_rows():
    params = dict(test_type="throughput", duration_sec=20, trials=1,
                  stream={"src_ip": "192.0.2.5", "dst_ip": "198.51.100.5"})
    rows = [dict(frame_size=1518, trial=1, tx_pps=24.15, throughput_fps=20.88,
                 throughput_pct=0.297, throughput_mbps=0.296562, frame_loss_pct=0,
                 min_latency_us=48278.88, max_latency_us=3137054.72),
            dict(frame_size=64, trial=1, tx_pps=587.35, throughput_fps=584.58,
                 frame_loss_pct=0, min_latency_us=1953.85, max_latency_us=96097.28)]
    original = deepcopy(rows)
    analysis = rfc2544_analysis(params, rows)
    assert rows == original
    assert analysis["warnings"] == ["short_duration", "buffer_suspected"]
    first, second = analysis["derived"]
    assert first["buffer_suspected"] and "buffer_suspected" not in second
    assert first["effective_l1_bps_from_fps"] == pytest.approx(256907.52)
    assert first["ip_datagram_bps_estimate"] == pytest.approx(250560)
    text = _build_actual(dict(mode="live", params=params, rows=rows, rate_analysis=analysis))
    assert "排队缓冲" in text and "MbpsLineRate" in text and "转发 20.88" in text
    params["duration_sec"] = 60
    params["stream"]["vlan_id"] = 0
    tagged = rfc2544_analysis(params, [rows[1]])
    assert not tagged["warnings"]
    assert "ip_datagram_bps_estimate" not in tagged["derived"][0]
    assert not rfc2544_analysis(dict(params, test_type="latency"), rows)
    del rows[0]["throughput_fps"]
    assert "frame_fps" not in rfc2544_analysis(params, rows)["derived"][0]


def test_progress_keeps_last_committed_load_if_summary_is_busy(tmp_path):
    path = tmp_path / "Summary#1.db"
    params = {"test_type": "throughput", "frame_sizes": [64], "trials": 1}
    job = runs.Job(mode="live")
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE Rfc2544ThroughputPerLoadResult(FrameSize, RxFrameCount)")
        db.execute("INSERT INTO Rfc2544ThroughputPerLoadResult VALUES (64, 0)")
        db.commit()
        runs._refresh_loads(job, tmp_path, "rfc2544", params)
        db.execute("BEGIN EXCLUSIVE")
        db.execute("INSERT INTO Rfc2544ThroughputPerLoadResult VALUES (64, 7)")
        runs._refresh_loads(job, tmp_path, "rfc2544", params)
        assert job.details["progress"]["last_load"]["rx_frames"] == 0
        db.commit()
        runs._refresh_loads(job, tmp_path, "rfc2544", params)
        assert job.details["progress"]["observed_loads"] == 2
        assert job.details["progress"]["last_load"]["rx_frames"] == 7
