"""Run the shipped result reader in Tcl with local instrument result rows."""
import subprocess
from pathlib import Path

import pytest

from spirent_mcp.backends import native_stats
from spirent_mcp.backends.native_support import jitter_fields, latency_fields
from spirent_mcp.config import CONFIG
from spirent_mcp.core.tcl import tcl_value


def read_stats(tmp_path, rx_rows):
    tcl = Path(CONFIG.tclsh)
    if not tcl.is_file():
        pytest.skip("requires a Tcl shell")
    reader = Path(native_stats.__file__).parent / "tcl_scripts" / "stats.tcl"
    rows = {"txds": {"-ResultHandleList": "sent"}, "sent": {"-FrameCount": 100},
            "rxds": {"-ResultHandleList": " ".join(rx_rows)}, **rx_rows}
    setup = ["set mcp_directional 0", "set mcp_txds txds", "set mcp_rxds rxds"]
    for handle, attributes in rows.items():
        for name, value in attributes.items():
            setup.append(f"dict set model {handle} {name} {tcl_value(str(value))}")
    setup.extend(["namespace eval stc {}",
                  "proc stc::get {handle key} {dict get $::model $handle $key}",
                  "puts [source [lindex $argv 0]]"])
    driver = tmp_path / "read-results.tcl"
    driver.write_text("\n".join(setup), encoding="utf-8")
    return subprocess.run([str(tcl), str(driver), str(reader)], capture_output=True,
                          encoding="utf-8", timeout=10)


def test_native_timing_fields_use_all_received_streams(tmp_path):
    first = {"-FrameCount": 40, "-TotalLatency": 200, "-MinLatency": 1, "-MaxLatency": 9,
             "-AvgJitter": 2, "-MinJitter": 1, "-MaxJitter": 6}
    second = {"-FrameCount": 60, "-TotalLatency": 600, "-MinLatency": 5, "-MaxLatency": 13,
              "-AvgJitter": 4, "-MinJitter": 1, "-MaxJitter": 8}
    result = read_stats(tmp_path, {"a": first, "b": second, "idle": {"-FrameCount": 0}})
    assert result.returncode == 0, result.stderr
    fields = result.stdout.splitlines()[0].split("\t")
    assert latency_fields(fields[3:6]) == (8, 1, 13)
    assert jitter_fields(fields[6:9]) == (3.2, 1, 8)

    del second["-TotalLatency"]
    second.update({"-MaxLatency": "", "-AvgJitter": "NaN", "-MaxJitter": "Inf"})
    result = read_stats(tmp_path, {"a": first, "b": second})
    assert result.returncode == 0, result.stderr
    fields = result.stdout.splitlines()[0].split("\t")
    assert fields[:2] == ["100", "100"]
    assert latency_fields(fields[3:6]) == (None, 1, None)
    assert jitter_fields(fields[6:9]) == (None, 1, None)


def test_zero_measurement_is_distinct_from_missing_or_invalid_samples(tmp_path):
    result = read_stats(tmp_path, {"a": {"-FrameCount": 100, "-TotalLatency": 0}})
    assert result.returncode == 0, result.stderr
    fields = result.stdout.splitlines()[0].split("\t")
    assert latency_fields(fields[3:6]) == (0, None, None)
    assert jitter_fields(fields[6:9]) == (None, None, None)
    result = read_stats(tmp_path, {"a": {"-FrameCount": -1}})
    assert result.returncode != 0 and "invalid RX FrameCount" in result.stderr
    assert latency_fields(["-1", "nan", "inf"]) == (None, None, None)
