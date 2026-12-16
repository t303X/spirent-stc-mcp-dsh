"""Validate ordinary traffic destinations and live observation criteria."""

import pytest
from pydantic import ValidationError

from spirent_mcp.report_docx import _build_result_table_data, build_case_record
from spirent_mcp.traffic_models import Traffic
from spirent_mcp.verdict import evaluate_verdict

BASE_STREAM = {"tx_port": "1/1", "rx_ports": ["1/2", "1/3"], "frame_size": 128,
               "rate_pps": 70, "mac_src": "02:00:00:00:00:01"}
IPV4 = {"l3_protocol": "ipv4", "ip_src_addr": "192.0.2.1"}
IPV6 = {"l3_protocol": "ipv6", "ipv6_src_addr": "2001:db8::1"}
MCAST4 = {**IPV4, "ip_dst_addr": "239.129.2.3", "mac_dst": "01:00:5E:01:02:03"}
MCAST6 = {**IPV6, "ipv6_dst_addr": "ff3e::c001:203", "mac_dst": "33:33:c0:01:02:03"}
LIMITED = {**IPV4, "ip_dst_addr": "255.255.255.255", "mac_dst": "ff:ff:ff:ff:ff:ff"}
DIRECTED = {**LIMITED, "ip_dst_addr": "198.51.100.79", "ip_dst_prefix_length": 28}


@pytest.mark.parametrize("destination", [MCAST4, MCAST6, LIMITED, DIRECTED])
def test_ordinary_group_traffic_retains_addresses_and_loss_expectation(destination):
    stream = {**BASE_STREAM, **destination}
    traffic = Traffic(ports=["1/1", "1/2", "1/3"], streams=[stream], max_loss_pct=0.1)
    params = traffic.model_dump(mode="json", exclude_none=True)
    assert params["streams"] == [stream]
    assert params["max_loss_pct"] == 0.1


@pytest.mark.parametrize(
    ("destination", "message"),
    [
        ({**MCAST4, "mac_dst": "01:00:5e:01:02:04"}, "01:00:5e:01:02:03"),
        ({**MCAST6, "mac_dst": "33:33:c0:01:02:04"}, "33:33:c0:01:02:03"),
        ({**MCAST4, "ip_src_addr": "239.1.1.1"}, "unicast source"),
        ({**MCAST6, "ipv6_dst_addr": "ff3e::c001:203%12"}, "unicast destination"),
        ({**LIMITED, "mac_dst": "01:00:5e:01:02:03"}, "IPv4 broadcast"),
        ({**DIRECTED, "ip_dst_addr": "198.51.100.78"}, "for the supplied prefix"),
        ({**LIMITED, "ip_dst_addr": "198.51.100.79"}, "unicast destination"),
    ],
)
def test_ordinary_group_traffic_rejects_inconsistent_addresses(destination, message):
    with pytest.raises(ValidationError, match=message):
        Traffic(ports=["1/1", "1/2", "1/3"], streams=[{**BASE_STREAM, **destination}])


def test_expected_full_drop_keeps_silent_port_out_of_stream_receivers():
    stream = {**BASE_STREAM, "mac_dst": "02:00:00:00:00:02", "rx_ports": []}
    request = {"ports": ["1/1", "1/2"], "streams": [stream], "expect": {"1/2": "silent"}}
    params = Traffic.model_validate(request).model_dump(mode="json", exclude_none=True)
    assert params == request
    with pytest.raises(ValidationError, match="max_loss_pct requires"):
        Traffic.model_validate({**request, "max_loss_pct": 0})
    with pytest.raises(ValidationError, match="max_latency_us requires"):
        Traffic.model_validate({**request, "max_latency_us": 20})
    with pytest.raises(ValidationError, match="conflicts"):
        Traffic.model_validate({**request, "expect": {"1/2": "receive"}})


@pytest.mark.parametrize("threshold", [-0.1, 100.1, float("nan")])
def test_invalid_loss_threshold_is_rejected(threshold):
    with pytest.raises(ValidationError, match="max_loss_pct"):
        Traffic(ports=["1/1", "1/2", "1/3"], streams=[{**BASE_STREAM, **MCAST4}],
                max_loss_pct=threshold)


@pytest.mark.parametrize("limit", [-1, True, "20", float("nan"), float("inf")])
def test_invalid_latency_threshold_is_rejected(limit):
    with pytest.raises(ValidationError, match="max_latency_us"):
        Traffic(ports=["1/1", "1/2", "1/3"], streams=[{**BASE_STREAM, **MCAST4}],
                max_latency_us=limit)


def test_fixed_ipv4_stream_keeps_rate_and_both_limits():
    stream = {
        "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128,
        "l3_protocol": "ipv4", "ip_src_addr": "192.168.1.2", "ip_dst_addr": "192.168.2.2",
        "mac_src": "00:10:94:00:01:02", "mac_dst": "00:10:94:00:02:02",
    }
    request = {
        "ports": ["1/1", "1/2"], "expect": {"1/2": "receive"},
        "max_latency_us": 20.5, "max_loss_pct": 0,
    }
    for rate in ({"rate_bps": 500_000_000}, {"rate_percent": 50}):
        params = Traffic(**request, streams=[{**stream, **rate}]).model_dump(
            mode="json", exclude_none=True,
        )
        assert params == {**request, "streams": [{**stream, **rate}]}
    with pytest.raises(ValidationError, match="exactly one"):
        Traffic(**request, streams=[{**stream, "rate_bps": 500_000_000, "rate_percent": 50}])

    record = build_case_record({"method": "traffic", "params": params, "mode": "offline",
                                "sanity": {"thresholds_in_xml": False}})
    assert "最大时延 ≤ 20.5 µs" in record["expected"]
    assert "丢包率 ≤ 0" in record["expected"]
    assert "原厂 XML 不包含" in record["actual"]
    assert record["verdict"] == "NOT_EVALUATED"
    row = {"row_type": "stream", "rx_ports": ["1/2"]}
    record["rows"] = [row]
    assert _build_result_table_data(record)[1][0][-1] == "缺测"
    row["max_latency_us"] = 20.51
    assert _build_result_table_data(record)[1][0][-1] == "20.51"


def test_traffic_max_latency_cannot_be_replaced_with_average_or_empty_measurements():
    params = {"max_latency_us": 20.5}
    row = {"row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2"],
           "tx_frames": 10, "rx_frames": 10, "avg_latency_us": 10}
    assert evaluate_verdict("traffic", params, [row])[0] == "NOT_EVALUATED"
    for value in (None, False, -1, float("nan"), float("inf")):
        measured = {**row, "max_latency_us": value}
        assert evaluate_verdict("traffic", params, [measured])[0] == "NOT_EVALUATED"
    for count in (0, None):
        measured = {**row, "max_latency_us": 0, "rx_frames": count}
        assert evaluate_verdict("traffic", params, [measured])[0] == "NOT_EVALUATED"
    row["max_latency_us"] = 20.5
    assert evaluate_verdict("traffic", params, [row])[0] == "PASS"
    assert evaluate_verdict("traffic", {**params, "max_latency_us": 0}, [row])[0] == "FAIL"
    protocol = {**params, "require_protocol_up": False, "streams": [row]}
    assert evaluate_verdict("protocol", protocol, [row])[0] == "PASS"


def test_maximum_latency_is_per_stream_even_with_aggregate_loss():
    base = {"row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2"],
            "tx_frames": 100, "rx_frames": 100, "frame_lost": 0, "frame_loss_pct": 0}
    rows = [
        {"row_type": "port", "port": "1/2", "rx_sig_frames": 200},
        {**base, "name": "first", "max_latency_us": 4},
        {**base, "name": "second", "max_latency_us": 20},
        {**base, "rx_ports": [], "rx_frames": 0},
    ]
    params = {"expect": {"1/2": "receive"}, "max_loss_pct": 0, "max_latency_us": 20,
              "loss_scope": "aggregate"}
    assert evaluate_verdict("traffic", params, rows)[0] == "PASS"
    rows[2]["max_latency_us"] = 20.01
    result, details = evaluate_verdict("traffic", params, rows)
    assert result == "FAIL"
    assert details["failures"][0]["stream"] == "second"
    assert details["failures"][0]["max_latency_us"] == 20.01
    rows[2]["max_latency_us"] = None
    assert evaluate_verdict("traffic", params, rows)[0] == "NOT_EVALUATED"
    rows[1].update(frame_lost=1, rx_frames=99)
    assert evaluate_verdict("traffic", params, rows)[0] == "FAIL"


def test_aggregate_loss_uses_expected_frames_and_excludes_dropped_streams():
    base = {"row_type": "stream", "tx_port": "1/1", "rx_ports": ["1/2"]}
    rows = [
        {**base, "tx_frames": 99000, "rx_frames": 99000, "frame_lost": 0, "frame_loss_pct": 0},
        {**base, "tx_frames": 1000, "rx_frames": 998, "frame_lost": 2, "frame_loss_pct": 0.2},
        {**base, "rx_ports": [], "tx_frames": 9999},
    ]
    params = {"max_loss_pct": 0.1}
    assert evaluate_verdict("traffic", params, rows)[0] == "FAIL"
    params["loss_scope"] = "aggregate"
    result, details = evaluate_verdict("traffic", params, rows)
    assert result == "PASS"
    assert details["frame_loss_pct"] == 0.002
    assert details["expected_rx_frames"] == 100000
    assert evaluate_verdict("traffic", {**params, "max_loss_pct": 0.001}, rows)[0] == "FAIL"
    rows[1]["frame_lost"] = None
    assert evaluate_verdict("traffic", params, rows)[0] == "NOT_EVALUATED"


def test_multicast_cannot_pass_on_port_totals_alone():
    params = {"expect": {"1/2": "receive", "1/3": "receive"}}
    stream = {"row_type": "stream", "rx_ports": ["1/2", "1/3"], "tx_frames": 100}
    rows = [
        {"row_type": "port", "port": p, "rx_sig_frames": 100} for p in params["expect"]
    ] + [
        {**stream, "rx_by_port": {"1/2": 100, "1/3": 100}},
        {**stream, "rx_by_port": {}, "rx_frames": 0},
    ]
    assert evaluate_verdict("traffic", params, rows)[0] == "FAIL"
    rows[-1]["rx_frames"] = 200
    assert evaluate_verdict("traffic", params, rows)[0] == "NOT_EVALUATED"
    rows[-1]["rx_by_port"] = {"1/2": 110, "1/3": 90}
    assert evaluate_verdict("traffic", params, rows)[0] == "PASS"
    for row in rows[-2:]:
        row["frame_lost"] = 0
    params.update(max_loss_pct=2, loss_scope="aggregate")
    result, details = evaluate_verdict("traffic", params, rows)
    assert result == "FAIL"
    assert details["frame_loss_pct"] == 2.5
