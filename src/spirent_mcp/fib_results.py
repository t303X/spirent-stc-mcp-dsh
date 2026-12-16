"""TestCenter RunSql verdict for one OSPF forwarding-scale iteration."""

# VSW_TPUT_LATENCY (34024) pairs signature streams across ports by StreamId/Comp32.
# StreamIndex alone can repeat. Keep raw row counts so extra or duplicate rows fail.
_COUNTS = """ AS PrefixCount,
    (SELECT COUNT(*) FROM TxEotStreamResults) AS TxRows,
    (SELECT COUNT(*) FROM RxEotStreamResults) AS RxRows,
    COUNT(DISTINCT tx.StreamId) AS TxStreams,
    COUNT(DISTINCT CASE WHEN tx.FrameCount > 0 AND rx.IsExpectedPort = 1
        AND tx.FrameCount = rx.SigFrameCount AND tx.FrameCount = rx.FrameCount
        AND rx.DroppedFrameCount = 0 AND rx.DuplicateFrameCount = 0
        THEN tx.StreamId END) AS PassedStreams
FROM TxEotStreamResults tx LEFT JOIN RxEotStreamResults rx ON tx.StreamId = rx.Comp32"""

_VERDICT = """SELECT CASE WHEN PrefixCount > 0 AND TxRows = PrefixCount
    AND RxRows = PrefixCount AND TxStreams = PrefixCount AND PassedStreams = PrefixCount
    THEN 1 ELSE 0 END FROM FibPrefixResults ORDER BY rowid DESC LIMIT 1"""


def judgment(count: int) -> dict:
    """Bind the iterator to sql_operations[0].sql_statement[1].dynamic after SaveResults."""
    if type(count) is not int or count < 1:
        raise ValueError("A positive prefix count is required")
    # RFC2889ADDRCACHECAPACITY (3994, 4006) uses the current count and a report
    # verdict. Keep both operations in LAST_ITERATION to isolate individual trials.
    return {"sql_operations": [
        {
            "db_information": {
                "db_name": "LAST_ITERATION",
                "dest_db": {"dest_db_name": "LAST_ITERATION",
                            "dest_table_name": "FibPrefixResults"},
            },
            "sql_statement": [{"static": "SELECT "}, {"dynamic": str(count)}, {"static": _COUNTS}],
        },
        {
            "db_information": {"db_name": "LAST_ITERATION"},
            "sql_statement": [
                {"static": "SELECT * FROM FibPrefixResults ORDER BY rowid DESC LIMIT 1"}
            ],
            "report": {
                "display_name": "OSPF forwarding by prefix",
                "report_group": "GROUP_1",
                "report_verdict": {
                    "db_name": "LAST_ITERATION",
                    "apply_test_verdict": True,
                    "passed_verdict_explanation": "All prefixes received exactly as sent.",
                    "failed_verdict_explanation": "Incomplete stream coverage or forwarding error.",
                    "sql_for_verdict": [{"static": _VERDICT}],
                },
            },
        },
    ]}
