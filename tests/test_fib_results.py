import sqlite3
from contextlib import closing

import pytest

from spirent_mcp.fib_results import judgment


def _sql(parts):
    return " ".join(p.get("static", p.get("dynamic")) for p in parts)


@pytest.mark.parametrize("change", [
    "",
    "DELETE FROM TxEotStreamResults; DELETE FROM RxEotStreamResults",
    "DELETE FROM RxEotStreamResults WHERE Comp32=2",
    "UPDATE TxEotStreamResults SET FrameCount=0 WHERE StreamId=1",
    "UPDATE TxEotStreamResults SET StreamId=1",
    "UPDATE RxEotStreamResults SET Comp32=1",
    "UPDATE RxEotStreamResults SET IsExpectedPort=0 WHERE Comp32=2",
    "UPDATE RxEotStreamResults SET SigFrameCount=9 WHERE Comp32=1",
    "UPDATE RxEotStreamResults SET FrameCount=11 WHERE Comp32=1",
    "UPDATE RxEotStreamResults SET DuplicateFrameCount=1 WHERE Comp32=2",
    "UPDATE RxEotStreamResults SET DroppedFrameCount=1 WHERE Comp32=1",
    "UPDATE RxEotStreamResults SET DuplicateFrameCount=NULL WHERE Comp32=1",
    "INSERT INTO TxEotStreamResults VALUES (1,10)",
    "INSERT INTO RxEotStreamResults VALUES (1,1,10,10,0,0)",
    "INSERT INTO TxEotStreamResults VALUES (3,10);"
    "INSERT INTO RxEotStreamResults VALUES (3,1,10,10,0,0)",
])
def test_prefix_verdict(change):
    collect, report = judgment(5000)["sql_operations"]
    current = collect["sql_statement"][1]
    assert current == {"dynamic": "5000"}
    current["dynamic"] = "2"
    verdict = report["report"]["report_verdict"]
    assert verdict["apply_test_verdict"] is True
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE TxEotStreamResults (StreamId, FrameCount);
            CREATE TABLE RxEotStreamResults (Comp32, IsExpectedPort, SigFrameCount,
                                            FrameCount, DroppedFrameCount, DuplicateFrameCount);
            INSERT INTO TxEotStreamResults VALUES (1,10),(2,20);
            INSERT INTO RxEotStreamResults VALUES (2,1,20,20,0,0),(1,1,10,10,0,0);
        """)
        db.executescript(change)
        dest = collect["db_information"]["dest_db"]["dest_table_name"]
        db.execute(f"CREATE TABLE {dest} AS " + _sql(collect["sql_statement"]))
        assert db.execute(_sql(report["sql_statement"])).fetchone()[0] == 2
        assert db.execute(_sql(verdict["sql_for_verdict"])).fetchall() == [(int(not change),)]
