"""Packet-capture simulation for the offline backend (evidence is marked fake)."""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

from ..core.errors import MCPError

_PCAP_HEADER = struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
_FAKE_PAYLOAD = b"STC-MCP fake capture"


def write_fake_pcap(path: Path, frame_size: int, count: int = 3) -> int:
    """Write a tiny PCAP of zero-padded fake frames; returns the frame count."""
    path.parent.mkdir(parents=True, exist_ok=True)
    size = max(frame_size, 60)
    payload = (_FAKE_PAYLOAD + bytes(size))[:size]
    records = bytearray()
    for index in range(count):
        stamp = 1_700_000_000 + index
        records += struct.pack("<IIII", stamp, index * 1000, size, size)
        records += payload
    path.write_bytes(_PCAP_HEADER + bytes(records))
    return count


class FakeCaptureMixin:
    """Capture start/stop for :class:`FakeBackend`; never claims real packets."""

    def _require_capture_port(self, port: str) -> None:
        if port not in self.sc.ports:
            raise MCPError("E_PORT_NOT_FOUND",
                           f"port {port} is not part of this fake chassis",
                           stage="capture", object=port)

    def capture_start(self, ports: list[str]) -> dict[str, Any]:
        with self._lock:
            self._require("RESERVED", "RUNNING")
            for port in ports:
                self._require_capture_port(port)
            self.capture_ports = list(dict.fromkeys(ports))
            return {"ports": self.capture_ports, "state": "CAPTURING",
                    "source": "fake"}

    def capture_stop(self, ports: list[str], out_dir: str,
                     stem: str) -> dict[str, Any]:
        with self._lock:
            captured = list(self.capture_ports or ports)
            files: list[str] = []
            total = 0
            for index in range(len(captured)):
                path = Path(out_dir) / f"{stem}_{index}.pcap"
                total += write_fake_pcap(path, frame_size=64)
                files.append(str(path))
            self.capture_ports = []
            return {"ports": captured, "files": files, "pkt_count": total,
                    "source": "fake"}
