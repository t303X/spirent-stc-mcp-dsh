"""Requests corresponding to committed TestCenter 5.18 exports."""

from pathlib import Path

import pytest


@pytest.fixture
def docs() -> Path:
    return Path(__file__).resolve().parents[1] / "docs"


@pytest.fixture
def vlan_broadcast() -> dict:
    return {
        "ports": ["1/1", "1/2"],
        "streams": [{
            "tx_port": "1/1", "rx_ports": ["1/2"], "frame_size": 128, "rate_pps": 10,
            "mac_src": "02:00:00:00:00:01", "mac_dst": "FF:FF:FF:FF:FF:FF",
            "vlan_id": 120, "ether_type": "88B5",
        }],
    }
