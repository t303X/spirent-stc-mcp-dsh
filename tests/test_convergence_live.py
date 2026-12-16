"""Read the 5.18 sequence and report schema without touching a chassis."""
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from spirent_mcp import convergence, runs
from spirent_mcp.vendor_runtime import VendorRuntimeError, discover_runtime


def test_setup_rejection_keeps_distinct_vendor_events(tmp_path):
    folder = tmp_path / "Spirent/TestCenter 5.18/Logs/test"
    folder.mkdir(parents=True)
    (folder / "bll.log").write_text(
        "INFO - user.Sequencer - Validating commands\n"
        "INFO - user.event           - Invalid Ingress Router\n" * 2
        + "INFO - user.event           - Invalid Egress Router\n"
        + "INFO - unrelated - Invalid Port\n",
        encoding="utf-8",
    )
    assert convergence._validation_events(tmp_path) == [
        "Invalid Ingress Router", "Invalid Egress Router",
    ]


def test_wizard_checks_locations_before_live_probe():
    tkinter = pytest.importorskip("tkinter")
    tcl = tkinter.Tcl()
    tcl.eval((runs.VENDOR / "convergence.tcl").read_text(encoding="utf-8"))
    tcl.eval("""
        set stage2_ports {p1 p2}
        set probes {}
        namespace eval stc {
            proc get {port field} {dict get {p1 //lab/2/9 p2 //lab/2/10} $port}
        }
        proc stage2_probe_chassis {args} {lappend ::probes $args}
    """)
    for ports in ("2/9", "2/10 2/9"):
        with pytest.raises(tkinter.TclError, match="convergence port"):
            tcl.eval(f"stage2_convergence_pre_attach lab {{{ports}}} peers")
    assert tcl.eval("llength $probes") == "0"
    tcl.eval("stage2_convergence_pre_attach lab {2/9 2/10} peers")
    assert tcl.eval("lindex $probes 0") == "lab {2/9 2/10} reserve peers"


def test_live_waits_on_offline_wizard(tmp_path, monkeypatch):
    try:
        discover_runtime()
    except VendorRuntimeError as exc:
        pytest.skip(f"TestCenter 5.18 unavailable: {exc}")
    monkeypatch.setattr(runs, "RUNS", tmp_path / "runs")
    original = runs.TclBridge.eval

    def configure(self, script, **kwargs):
        # Use the real offline session and inspect the wizard command before saving.
        script = script.replace("stage2_save ", "stage2_convergence_bound_waits\n"
                                "stage2_convergence_result_path\nstage2_save ")
        return original(self, script, **kwargs)

    monkeypatch.setattr(runs.TclBridge, "eval", configure)
    params = convergence.ConvergenceTest(
        protocol="ospf_convergence", ports=["1/1", "1/2"], max_convergence_sec=15,
        prefix_start="100.0.0.0", prefix_length=24, route_count=5000,
        sessions=[dict(protocol="ospf", port=f"1/{i}", intf_ip_addr=f"192.168.1{i}.2",
                       gateway_ip_addr=f"192.168.1{i}.1", intf_prefix_length=24,
                       router_id=f"192.0.0.{i}", area_id="0.0.0.0", network_type="broadcast")
                  for i in (1, 2)],
    ).model_dump(mode="json")
    result = runs.run("convergence", "offline-demo", params, "offline")
    assert result["state"] == "exported", result.get("error")
    xml = Path(result["xml"])
    assert not convergence.check_export(xml, params, live=True)["secondary_egress"]
    original = xml.read_bytes()
    xml.write_bytes(original.replace(b'Abr="TRUE"', b'Abr="FALSE"'))
    with pytest.raises(ValueError, match="RouterLsa.Abr"):
        convergence.check_export(xml, params, live=True)
    xml.write_bytes(original.replace(b'WaitTime="90"', b'WaitTime="600"', 1))
    with pytest.raises(ValueError, match="WaitTime"):
        convergence.check_export(xml, params, live=True)


def test_measurement_uses_vendor_route_times_only(tmp_path):
    db = tmp_path / "RoutingConvergence.db"
    params = {"route_count": 5000, "frame_size": 128}
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("""
            CREATE TABLE RoutingConvergenceConfiguration (TestProtocol, TestType, NumSimRoutes);
            INSERT INTO RoutingConvergenceConfiguration VALUES ('OSPFv2','Route Withdrawal',5000);
            CREATE TABLE StreamBlockInformation (FrameSize,TxCount,RxCount,LossCount);
            INSERT INTO StreamBlockInformation VALUES (128,30000,20000,10000);
            CREATE TABLE EgressPortInformation (Role,InitialRate,FinalRate,FirstLossTime);
            INSERT INTO EgressPortInformation VALUES ('Primary',1000,0,15207368);
            CREATE TABLE DetailedStreamSummary (MinConvergenceTime, MaxConvergenceTime);
            INSERT INTO DetailedStreamSummary VALUES (10.2,18.6);
            CREATE TABLE DetailedStreamInformation (StreamId,ConvergenceTime);
            INSERT INTO DetailedStreamInformation VALUES (1,10.2),(2,18.6);
        """)
        row = convergence._read_measurement(db, params)
        assert row["measurement"] == "route_specific"
        assert row["max_convergence_ms"] == 18.6
        assert row["measured_routes"] == 2
        with pytest.raises(ValueError, match="frame size"):
            convergence._read_measurement(db, {**params, "frame_size": 64})
        conn.executescript("DELETE FROM DetailedStreamInformation;")
        row = convergence._read_measurement(db, params)
        assert row["measurement"] == "no_route_specific_timing"
        assert "max_convergence_ms" not in row
        conn.executescript("UPDATE EgressPortInformation SET InitialRate=0;")
        assert convergence._read_measurement(db, params)["measurement"] == "no_forwarding_baseline"
