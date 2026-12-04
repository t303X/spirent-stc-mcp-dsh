"""Validate method-specific parameters and planned traffic observations."""

import pytest
from pydantic import ValidationError

from spirent_mcp.bench_models import RFC2544, RFC2889
from spirent_mcp.traffic_models import Protocol, Traffic


@pytest.mark.parametrize(
    ("model", "params", "error"),
    [
        (RFC2544, {"test_type": "throughput", "search": {"min_pct": 90}}, "search rates"),
        (RFC2544, {"test_type": "throughput", "loads_pct": [100]}, "loads_pct applies"),
        (RFC2544, {"test_type": "latency", "ports": ["1/1", "1/1"]}, "distinct"),
        (RFC2544, {"test_type": "latency", "threshold": {
            "metric": "throughput_pct", "comparison": "at_least", "value": 90,
        }}, "Expected threshold metric latency_us"),
        (RFC2889, {"test_type": "addr_caching", "duration_sec": 1}, "duration_sec applies"),
        (RFC2889, {"test_type": "addr_learning", "learning_rate": {"max_fps": 10}},
         "learning rates"),
        (RFC2889, {"test_type": "forwarding", "monitor_port": "1/4"}, "included in ports"),
        (RFC2889, {"test_type": "addr_caching", "topology": "mesh"}, "require pair topology"),
    ],
)
def test_benchmarks_reject_inconsistent_parameters(model, params, error):
    with pytest.raises(ValidationError, match=error):
        model.model_validate({"ports": ["1/1", "1/2"], **params})


def test_benchmark_custom_bidir_ethernet_vlan_and_back_to_back_duration():
    request = RFC2544(
        ports=["1/1", "1/2"], test_type="back_to_back", direction="bidirectional", learning="l2",
        stream={"src_mac": "02:00:00:00:00:01", "dst_mac": "02:00:00:00:00:02",
                "vlan_id": 120, "vlan_pcp": 3, "ether_type": "88b5"},
    ).model_dump(mode="json", exclude_none=True)
    assert request["duration_sec"] == 10
    assert request["stream"] == {
        "src_mac": "02:00:00:00:00:01", "dst_mac": "02:00:00:00:00:02",
        "vlan_id": 120, "vlan_pcp": 3, "ether_type": "88B5",
    }


def test_benchmark_topology_keeps_multiple_ports_and_dedicated_monitor():
    request = RFC2889(
        ports=["1/1", "1/2", "1/3", "1/4"], test_type="forwarding",
        topology="backbone", monitor_port="1/2",
    )
    assert request.ports == ["1/1", "1/2", "1/3", "1/4"]
    assert request.monitor_port == "1/2"


def test_traffic_retains_silent_port_and_observation_duration(vlan_broadcast):
    request = Traffic.model_validate({
        **vlan_broadcast, "ports": ["1/1", "1/2", "1/3"],
        "expect": {"1/2": "receive", "1/3": "silent"}, "duration_sec": 12,
    }).model_dump(mode="json", exclude_none=True)
    assert request["ports"] == ["1/1", "1/2", "1/3"]
    assert request["streams"][0]["rx_ports"] == ["1/2"]
    assert request["expect"] == {"1/2": "receive", "1/3": "silent"}
    assert request["duration_sec"] == 12


@pytest.mark.parametrize(
    ("updates", "error"),
    [
        ({"ports": ["1/1", "1/2", "1/3"]}, "each referenced slot/port"),
        ({"expect": {"1/2": "silent"}}, "conflicts with the stream receiving ports"),
        ({"ports": ["1/1", "1/2", "1/3"], "expect": {"1/3": "receive"}},
         "conflicts with the stream receiving ports"),
        ({"expect": {"1/3": "silent"}}, "each referenced slot/port"),
    ],
)
def test_traffic_rejects_inconsistent_observation_ports(vlan_broadcast, updates, error):
    with pytest.raises(ValidationError, match=error):
        Traffic.model_validate({**vlan_broadcast, **updates})


def test_traffic_rejects_silent_for_transmit_only_port(vlan_broadcast):
    with pytest.raises(ValidationError, match="transmit-only port"):
        Traffic.model_validate({**vlan_broadcast, "expect": {"1/1": "silent"}})


def test_traffic_accepts_receive_for_expected_receiver(vlan_broadcast):
    request = Traffic.model_validate({**vlan_broadcast, "expect": {"1/2": "receive"}})
    assert request.expect == {"1/2": "receive"}


def test_traffic_accepts_silent_for_observation_port(vlan_broadcast):
    request = Traffic.model_validate({
        **vlan_broadcast, "ports": ["1/1", "1/2", "1/3"], "expect": {"1/3": "silent"},
    })
    assert request.expect == {"1/3": "silent"}


@pytest.mark.parametrize(
    ("updates", "error"),
    [
        ({"rate_pps": None}, "exactly one"),
        ({"rate_bps": 1000}, "exactly one"),
        ({"rx_ports": ["1/1"]}, "exclude tx_port"),
        ({"ether_type": "0500"}, "at least 0600"),
        ({"vlan_id": None, "vlan_user_priority": 1}, "requires vlan_id"),
        ({"l4_protocol": "udp", "udp_src_port": 100, "udp_dst_port": 200},
         "udp requires IP"),
        ({"typographical_error": 1}, "Extra inputs are not permitted"),
    ],
)
def test_traffic_rejects_unusable_stream_fields(vlan_broadcast, updates, error):
    stream = {**vlan_broadcast["streams"][0], **updates}
    with pytest.raises(ValidationError, match=error):
        Traffic.model_validate({**vlan_broadcast, "streams": [stream]})


@pytest.mark.parametrize(
    "protocol",
    [
        {"protocol": "bgp", "local_as": 64512, "remote_as": 64513,
         "local_ip_addr": "192.0.2.2", "remote_ip_addr": "192.0.2.1",
         "next_hop_ip": "192.0.2.1", "netmask": 24, "local_router_id": "192.0.2.2"},
        {"protocol": "ospf", "intf_ip_addr": "192.0.2.2", "gateway_ip_addr": "192.0.2.1",
         "intf_prefix_length": 24, "router_id": "192.0.2.2", "area_id": "0.0.0.0",
         "network_type": "broadcast"},
        {"protocol": "dhcp", "mac_addr": "02:00:00:00:00:01", "num_sessions": 4,
         "request_rate": 5, "release_rate": 5},
    ],
    ids=["bgp", "ospf", "dhcp"],
)
def test_protocol_discriminator_and_port_scope(protocol):
    params = {**protocol, "ports": ["1/1"], "port": "1/1"}
    assert Protocol.model_validate(params).model_dump(mode="json", exclude_none=True) == {
        **params, "streams": [],
    }
    with pytest.raises(ValidationError, match="each referenced slot/port"):
        Protocol.model_validate({**params, "port": "1/2"})
    with pytest.raises(ValidationError, match="at least one stream"):
        Protocol.model_validate({**params, "duration_sec": 10})


def test_protocol_rejects_silent_for_the_protocol_port():
    params = {
        "protocol": "bgp", "ports": ["1/1", "1/2"], "port": "1/1",
        "local_as": 64512, "remote_as": 64513,
        "local_ip_addr": "192.0.2.2", "remote_ip_addr": "192.0.2.1",
        "next_hop_ip": "192.0.2.1", "netmask": 24, "local_router_id": "192.0.2.2",
        "expect": {"1/1": "silent"},
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128,
            "rate_pps": 1000,
            "mac_src": "00:10:94:00:01:01", "mac_dst": "00:10:94:00:02:01",
        }],
    }
    with pytest.raises(ValidationError, match="protocol emulation port"):
        Protocol.model_validate(params)


def test_benchmark_stream_and_rfc2889_strict_validation() -> None:
    base_stream = {"src_mac": "02:00:00:00:00:01", "dst_mac": "02:00:00:00:00:02"}
    with pytest.raises(ValidationError, match="vlan_pcp requires vlan_id"):
        RFC2544.model_validate({
            "ports": ["1/1", "1/2"], "test_type": "throughput",
            "stream": {**base_stream, "vlan_pcp": 0},
        })
    valid_pcp0 = RFC2544.model_validate({
        "ports": ["1/1", "1/2"], "test_type": "throughput",
        "stream": {**base_stream, "vlan_id": 0, "vlan_pcp": 0},
    })
    assert valid_pcp0.stream is not None and valid_pcp0.stream.vlan_id == 0

    for bad_stream in (
        {"src_mac": "01:00:5e:00:00:01", "dst_mac": "02:00:00:00:00:02"},
        {"src_mac": "02:00:00:00:00:01", "dst_mac": "00:00:00:00:00:00"},
        {**base_stream, "src_ip": "127.0.0.1", "dst_ip": "192.0.2.2"},
        {**base_stream, "src_ip": "192.0.2.1", "dst_ip": "0.0.0.0"},
    ):
        with pytest.raises(ValidationError):
            RFC2544.model_validate({
                "ports": ["1/1", "1/2"], "test_type": "throughput", "stream": bad_stream,
            })

    for bad_num in (True, "64"):
        with pytest.raises(ValidationError):
            RFC2544.model_validate({
                "ports": ["1/1", "1/2"], "test_type": "throughput", "frame_sizes": [bad_num],
            })
        with pytest.raises(ValidationError):
            RFC2544.model_validate({
                "ports": ["1/1", "1/2"], "test_type": "throughput",
                "search": {"min_pct": bad_num, "start_pct": 10, "max_pct": 100},
            })

    with pytest.raises(ValidationError, match="unidirectional"):
        RFC2889.model_validate({
            "ports": ["1/1", "1/2"], "test_type": "addr_learning", "direction": "bidirectional",
        })
    with pytest.raises(ValidationError, match="unidirectional"):
        RFC2889.model_validate({
            "ports": ["1/1", "1/2"], "test_type": "addr_caching", "direction": "bidirectional",
        })


def test_traffic_l3_hosts_gateway_and_arp_resolve_validation():
    valid = Traffic.model_validate({
        "ports": ["1/1", "1/2"],
        "hosts": [
            {
                "port": "1/1", "ip_addr": "192.168.10.2", "prefix_length": 24,
                "gateway": "192.168.10.1", "mac_addr": "00:10:94:00:00:11",
                "vlan_id": 10, "vlan_user_priority": 0, "enable_ping_response": True,
            },
            {
                "port": "1/2", "ip_addr": "192.168.20.2", "prefix_length": 24,
                "gateway": "192.168.20.1", "mac_addr": "00:10:94:00:00:22",
            },
        ],
        "streams": [{
            "name": "High",
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_percent": 30,
            "mac_src": "00:10:94:00:00:11", "l3_protocol": "ipv4",
            "ip_src_addr": "192.168.10.2", "ip_dst_addr": "192.168.20.2",
            "gateway": "192.168.10.1", "ip_dscp": 46,
        }],
        "arp_resolve": True,
        "expect": {"1/2": "receive"},
    }).model_dump(mode="json", exclude_none=True)
    assert valid["streams"][0]["gateway"] == "192.168.10.1"
    assert "mac_dst" not in valid["streams"][0]
    assert len(valid["hosts"]) == 2

    base_stream = {
        "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 100,
        "mac_src": "00:10:94:00:00:11",
    }
    for bad_req, err in (
        ({"ports": ["1/1", "1/2"], "streams": [base_stream]}, "mac_dst is required"),
        (
            {"ports": ["1/1", "1/2"], "streams": [{
                **base_stream, "mac_dst": "00:10:94:00:00:22", "gateway": "192.168.10.1",
            }]},
            "gateway requires l3_protocol=ipv4",
        ),
        (
            {"ports": ["1/1", "1/2"], "streams": [{
                **base_stream, "l3_protocol": "ipv4",
                "ip_src_addr": "192.168.10.2", "ip_dst_addr": "224.0.0.10",
                "mac_dst": "01:00:5e:00:00:0a", "gateway": "192.168.10.1",
            }]},
            "unicast ip_dst_addr",
        ),
        (
            {"ports": ["1/1", "1/2"], "arp_resolve": True, "streams": [{
                **base_stream, "mac_dst": "00:10:94:00:00:22",
            }]},
            "arp_resolve=true requires hosts",
        ),
        (
            {
                "ports": ["1/1", "1/2", "1/3"],
                "hosts": [{
                    "port": "1/3", "ip_addr": "192.168.30.2",
                    "gateway": "192.168.30.1", "mac_addr": "00:10:94:00:00:33",
                }],
                "expect": {"1/2": "receive", "1/3": "silent"},
                "streams": [{**base_stream, "mac_dst": "00:10:94:00:00:22"}],
            },
            "configured L3 host",
        ),
        (
            {
                "ports": ["1/1", "1/2"],
                "hosts": [{
                    "port": "1/1", "ip_addr": "192.168.10.1",
                    "gateway": "192.168.10.1", "mac_addr": "00:10:94:00:00:11",
                }],
                "streams": [{**base_stream, "mac_dst": "00:10:94:00:00:22"}],
            },
            "must differ",
        ),
        (
            {
                "ports": ["1/1", "1/2"],
                "hosts": [{
                    "port": "1/1", "ip_addr": "192.168.10.2",
                    "gateway": "192.168.10.1", "mac_addr": "01:10:94:00:00:11",
                }],
                "streams": [{**base_stream, "mac_dst": "00:10:94:00:00:22"}],
            },
            "unicast MAC",
        ),
    ):
        with pytest.raises(ValidationError, match=err):
            Traffic.model_validate(bad_req)
