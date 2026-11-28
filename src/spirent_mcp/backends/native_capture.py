"""Packet-capture operations for the native TestCenter backend."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.errors import MCPError


class NativeCaptureMixin:
    """CaptureStart/CaptureStop/CaptureDataSave behind the verification gate."""

    def _capture_locations(self, ports: list[str]) -> list[str]:
        self._require_verified("capture")
        self._require_connected("capture")
        locations = list(dict.fromkeys(ports))
        if not locations:
            raise MCPError("E_INVALID_ARGUMENT", "capture_ports is empty",
                           stage="capture")
        known = {port for traffic in self.traffics.values()
                 for port in traffic["locations"]}
        missing = [port for port in locations if port not in known]
        if missing:
            raise MCPError(
                "E_PORT_NOT_APPLIED",
                f"capture port(s) are not part of an applied traffic: {missing}",
                stage="capture", object=",".join(missing))
        return locations

    def capture_start(self, ports: list[str]) -> dict[str, Any]:
        locations = self._capture_locations(ports)
        text = self._eval("capture_start", timeout=120, locations=locations)
        if text.startswith("ERR\t"):
            raise MCPError("E_TCL_ERROR", text.replace("\t", " ")[:300],
                           stage="capture")
        self.capture_ports = locations
        return {"ports": locations, "state": "CAPTURING", "source": "native"}

    def capture_stop(self, ports: list[str], out_dir: str,
                     stem: str) -> dict[str, Any]:
        locations = self._capture_locations(ports)
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)
        text = self._eval("capture_stop", timeout=180, directory=str(directory),
                          stem=stem)
        if text.startswith("ERR\t"):
            raise MCPError("E_TCL_ERROR", text.replace("\t", " ")[:300],
                           stage="capture")
        parts = text.strip().split("\t")
        count = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        files = [item for item in parts[2].split(",") if item] if len(parts) > 2 else []
        self.capture_ports = []
        return {"ports": locations, "files": files, "pkt_count": count,
                "source": "native"}
