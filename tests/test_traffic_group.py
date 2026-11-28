"""Validate ordinary traffic destinations and observation-only loss criteria."""

import pytest
from pydantic import ValidationError

from spirent_mcp.traffic_models import Traffic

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
    with pytest.raises(ValidationError, match="conflicts"):
        Traffic.model_validate({**request, "expect": {"1/2": "receive"}})


@pytest.mark.parametrize("threshold", [-0.1, 100.1, float("nan")])
def test_invalid_loss_threshold_is_rejected(threshold):
    with pytest.raises(ValidationError, match="max_loss_pct"):
        Traffic(ports=["1/1", "1/2", "1/3"], streams=[{**BASE_STREAM, **MCAST4}],
                max_loss_pct=threshold)
