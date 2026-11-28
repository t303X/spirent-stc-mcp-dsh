"""IPv6 fixed stream requires its own verification profile and header readback."""
from __future__ import annotations

import pytest
from stc_toolkit.hlt_traffic import traffic_profile
from stc_toolkit.hltapi import HltSession

from spirent_mcp.core.errors import MCPError

ATTRS = {
    "l2_encap": "ethernet_ii", "l3_protocol": "ipv6", "rate_percent": 7.5, "frame_size": 128,
    "mac_src": "02:00:00:00:00:01", "mac_dst": "02:00:00:00:00:02",
    "ipv6_src_addr": "2001:db8::1", "ipv6_dst_addr": "2001:db8:1::2",
    "ipv6_src_mode": "fixed", "ipv6_dst_mode": "fixed",
}


class _Bridge:
    def __init__(self, readback: dict | None = None, *, rx_frames: int = 100,
                 duplicate_frames: int | str | None = 0):
        self.data = {
            "children-Generator": "generator1", "children-IPv6": "ipv6header1",
            "sourceAddr": "2001:0DB8:0:0:0:0:0:1", "destAddr": "2001:DB8:1::2",
            "FixedFrameLength": "128", "FrameLengthMode": "FIXED", **(readback or {}),
            "children-Analyzer": "analyzer2", "children-AnalyzerPortResults": "portresult2",
            "MinFrameLength": "128",
            "children-GeneratorPortResults": "genresult1", "TxDuration": "2.5",
            "ActivePhy-targets": "phy1", "LineSpeedStatus": "SPEED_1G",
        }
        self.configuration = []
        self.rx_frames = rx_frames
        self.duplicate_frames = duplicate_frames

    def eval(self, script: str) -> str:
        if "::sth::traffic_config" in script:
            self.configuration.append(script)
            return "raw {{status 1}} status 1 stream stream1"
        if "::sth::traffic_stats" in script:
            if '-mode "streams"' in script:
                assert "port1.stream.stream1.rx.duplicate_pkts" in script
                duplicates = (f" rx_duplicate_frames {self.duplicate_frames}"
                              if self.duplicate_frames is not None else "")
                return ("raw {status 1} status 1 tx_frames 100"
                        f" rx_frames {self.rx_frames}{duplicates}")
            return (f"raw {{status 1}} status 1 expected_rx {self.rx_frames}"
                    " source_rx 0 source_tx 100")
        return self.data[script.strip().rsplit(" -", 1)[1]]


def _session(bridge: _Bridge, attrs: dict = ATTRS) -> HltSession:
    session = HltSession(bridge)
    session.recipe = "traffic"
    session.ports = {"1/1/1": "port1", "1/1/2": "port2"}
    session.profiles = [{"ports": list(session.ports), "profiles": [traffic_profile(attrs)]}]
    return session


def test_ipv6_stream_configuration_and_readback():
    bridge = _Bridge()
    session = _session(bridge)
    reply = session.traffic_config("1/1/1", "1/1/2", ATTRS)
    assert reply["ipv6_readback"]["frame_size_bytes"] == 128
    script, = bridge.configuration
    assert '-ipv6_src_addr "2001:db8::1"' in script
    assert '-ipv6_dst_addr "2001:db8:1::2"' in script
    assert '-disable_signature 0' in script
    with pytest.raises(MCPError, match="只覆盖一条单向流"):
        session.traffic_config("1/1/2", "1/1/1", ATTRS)


@pytest.mark.parametrize("readback", [
    {"children-IPv6": ""}, {"sourceAddr": "2001:db8::99"},
    {"FixedFrameLength": "132"}, {"FrameLengthMode": "INCR"},
])
def test_ipv6_unconfirmed_header_or_frame_cannot_start(readback):
    session = _session(_Bridge(readback))
    with pytest.raises(MCPError) as exc:
        session.traffic_config("1/1/1", "1/1/2", ATTRS)
    assert exc.value.code == "E_HLT_EVIDENCE"
    assert not session.generators


def test_ipv4_verification_evidence_cannot_open_ipv6_stream():
    bridge = _Bridge()
    session = _session(bridge, {**ATTRS, "l3_protocol": "ipv4"})
    with pytest.raises(MCPError) as exc:
        session.traffic_config("1/1/1", "1/1/2", ATTRS)
    assert exc.value.code == "E_UNVERIFIED"
    assert not bridge.configuration


@pytest.mark.parametrize("received_length", ["128", "132"])
def test_ipv6_measured_frame_length_mismatch_preserves_counts(received_length):
    session = _session(_Bridge({"MaxFrameLength": received_length}))
    session.traffic_config("1/1/1", "1/1/2", ATTRS)
    result = session.traffic_stats("1/1/1", "1/1/2", "stream1")
    assert result["tx_frames"] == result["rx_frames"] == 100
    assert result["tx_duration_sec"] == "2.5" and result["tx_line_bps"] == 1e9
    assert result["rx_frame_length"]["MaxFrameLength"] == received_length
    assert bool(result.get("measurement_gap")) is (received_length != "128")


def test_ipv6_total_loss_is_valid_even_without_received_length_readback():
    session = _session(_Bridge({"children-Analyzer": ""}, rx_frames=0))
    session.traffic_config("1/1/1", "1/1/2", ATTRS)
    result = session.traffic_stats("1/1/1", "1/1/2", "stream1")
    assert result["tx_frames"] == 100
    assert result["rx_frames"] == 0
    assert result["loss_pct"] == 100
    assert result["rx_frame_length_status"] == "NOT_OBSERVED_NO_RX"
    assert "measurement_gap" not in result


@pytest.mark.parametrize(("raw_rx", "unique_rx", "loss_pct"), [(100, 99, 1), (101, 100, 0)])
def test_hlt_loss_uses_unique_rx_but_port_corroboration_uses_raw_rx(raw_rx, unique_rx, loss_pct):
    session = _session(_Bridge({"MaxFrameLength": "128"}, rx_frames=raw_rx, duplicate_frames=1))
    session.traffic_config("1/1/1", "1/1/2", ATTRS)

    result = session.traffic_stats("1/1/1", "1/1/2", "stream1")

    assert result["tx_frames"] == 100 and result["rx_frames"] == raw_rx
    assert result["rx_duplicate_frames"] == 1 and result["rx_unique_frames"] == unique_rx
    assert result["loss_pct"] == loss_pct


@pytest.mark.parametrize("duplicate_frames", [None, "NA", -1, 101])
def test_hlt_missing_or_invalid_duplicate_count_has_no_loss_result(duplicate_frames):
    session = _session(_Bridge(duplicate_frames=duplicate_frames))
    session.traffic_config("1/1/1", "1/1/2", ATTRS)

    with pytest.raises(MCPError) as exc:
        session.traffic_stats("1/1/1", "1/1/2", "stream1")

    assert exc.value.code == "E_HLT_EVIDENCE"
