"""FIB trial readback uses per-signature counts, including the iterator's feedback."""

import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing

import pytest

from spirent_mcp.fib import _check_trial, _read_trial, evaluate


def test_trial_waits_for_router_handles():
    # Reduced from the 5.18 export. Only the iterator adds a RunSql step.
    tx = ET.fromstring('<Port id="7415"><Generator id="7418"/></Port>')
    rx = ET.fromstring('<Port id="7466"><Analyzer id="7471"/></Port>')
    routers = [ET.Element("Router", id=rid) for rid in ("7520", "7634")]
    stream = ET.Element("StreamBlock", id="7658")
    steps = ET.fromstring("""
        <Sequencer>
          <DeviceStartCommand DeviceList="7520 7634"/>
          <WaitForRouterStateCommand ObjectList="7520 7634" WaitRouterState="PROTOCOL_UP"
                                     WaitTime="60" ErrorOnFailure="TRUE"/>
          <WaitCommand WaitTime="5"/>
          <ArpNdStartOnAllStreamBlocksCommand PortList="7415" WaitForArpToFinish="TRUE"/>
          <StreamBlockWaitForResolveCommand WaitTime="30" ObjectList="7658" ErrorOnFailure="TRUE"/>
          <ResultsClearAllCommand PortList="7415 7466"/>
          <AnalyzerStartCommand AnalyzerList="7471"/>
          <GeneratorStartCommand GeneratorList="7418"/>
          <WaitCommand WaitTime="10"/>
          <GeneratorStopCommand GeneratorList="7418"/>
          <WaitCommand WaitTime="2"/>
          <AnalyzerStopCommand AnalyzerList="7471"/>
          <SaveResultsCommand SaveDetailedResults="TRUE" CollectResult="TRUE"
                              LoopMode="APPEND" ResultFileName="OspfFib.db"/>
          <DeviceStopCommand DeviceList="7520 7634"/>
        </Sequencer>
    """)
    for node in steps:
        node.attrib.update(Active="TRUE", LocalActive="TRUE")
    args = (steps, {"1/1": tx, "1/2": rx}, routers, stream, {"ports": ["1/1", "1/2"]})
    _check_trial(*args, search=False)
    steps[1].set("ObjectList", "7415 7466")
    with pytest.raises(ValueError, match="ObjectList"):
        _check_trial(*args, search=False)


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript("""
            CREATE TABLE Ospfv2RouterConfig (Handle, AdjacencyStatus);
            INSERT INTO Ospfv2RouterConfig VALUES (1,'FULL'), (2,'FULL');
            CREATE TABLE SummaryLsaBlock (Handle);
            INSERT INTO SummaryLsaBlock VALUES (123);
            CREATE TABLE Ipv4NetworkBlock (ParentHnd, NetworkCount);
            INSERT INTO Ipv4NetworkBlock VALUES (123,2);
            CREATE TABLE RangeModifier (RecycleCount);
            INSERT INTO RangeModifier VALUES (2);
            CREATE TABLE TxEotStreamResults (StreamId, FrameCount, OffsetInStreamBlock);
            CREATE TABLE RxEotStreamResults (Comp32, IsExpectedPort, SigFrameCount,
                                            FrameCount, DroppedFrameCount, DuplicateFrameCount);
            INSERT INTO TxEotStreamResults VALUES (11,10,0),(27,20,1);
            INSERT INTO RxEotStreamResults VALUES (27,1,20,20,0,0),(11,1,10,10,0,0);
        """)
        yield conn


def test_fixed_fib_uses_signatures_not_totals(db):
    params = {"route_count": 2}
    row = _read_trial(db, params)
    assert row["tx_frames"] == row["rx_frames"] == 30
    assert evaluate(params, [row])[0] == "PASS"
    db.execute("UPDATE RxEotStreamResults SET Comp32=11")
    assert evaluate(params, [_read_trial(db, params)])[0] == "FAIL"
    db.execute("DELETE FROM TxEotStreamResults")
    assert evaluate(params, [_read_trial(db, params)])[0] == "NOT_EVALUATED"


def test_fib_applied_configuration_and_offsets(db):
    params = {"route_count": 2}
    db.execute("UPDATE TxEotStreamResults SET OffsetInStreamBlock=0")
    assert not _read_trial(db, params)["passed"]
    db.execute("UPDATE Ospfv2RouterConfig SET AdjacencyStatus='EXSTART' WHERE Handle=2")
    assert evaluate(params, [_read_trial(db, params)])[0] == "NOT_EVALUATED"
    db.execute("UPDATE RangeModifier SET RecycleCount=1")
    with pytest.raises(ValueError, match="Applied FIB sizes"):
        _read_trial(db, params)


def test_search_rechecks_iterator_feedback_and_distinguishes_ceiling(db):
    params = {"kind": "ospf_fib_search", "min_routes": 1, "route_count": 2}
    assert _read_trial(db, params) is None  # setup database without iteration feedback
    db.executescript("""
        CREATE TABLE FibPrefixResults (PrefixCount, TxRows, RxRows, TxStreams, PassedStreams);
        INSERT INTO FibPrefixResults VALUES (2,2,2,2,2);
    """)
    row = _read_trial(db, params)
    verdict, info = evaluate(params, [row])
    assert verdict == "OBSERVED" and info["upper_bound_passed"]
    assert info["largest_passing_count"] == 2 and not info["smallest_failing_count"]
    db.execute("UPDATE RxEotStreamResults SET DroppedFrameCount=1 WHERE Comp32=11")
    with pytest.raises(ValueError, match="disagrees"):
        _read_trial(db, params)
    db.execute("UPDATE FibPrefixResults SET PassedStreams=1")
    assert evaluate(params, [row, _read_trial(db, params)])[1]["conflicting_trials"]
    db.execute("UPDATE FibPrefixResults SET PrefixCount=9")
    with pytest.raises(ValueError, match="outside"):
        _read_trial(db, params)
