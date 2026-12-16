"""Reduced TestCenter 5.18 summary schemas. All rate columns are aggregate."""
import sqlite3
from contextlib import closing

import pytest

from spirent_mcp.live_results import collect_bench_rows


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
