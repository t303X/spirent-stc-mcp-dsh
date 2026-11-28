"""Native TestCenter backend: real ``stc::`` commands behind a verification gate.

The fragments in ``tcl_scripts/`` come from the offline TestCenter 5.18 Tcl API
and the shipped sample scripts, but were never observed on a live chassis.
THIN_V0 forbids pretending success, so every operation except the bootstrap and
the emergency ``panic`` raises ``E_NOT_IMPLEMENTED`` until
``scripts/verify_native.py`` records it in ``output/native_verification.json``.
"""
from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from ..bridge.tcl_bridge import TclBridge
from ..config import verification_path
from ..core.errors import MCPError
from ..core.tcl import tcl_value
from .native_capture import NativeCaptureMixin
from .native_control import NativeControlMixin
from .native_stats import NativeStatsMixin
from .native_support import (
    EVIDENCE,
    RATE_KEYS,
    STOP_STEPS,
    load_verification,
    nonempty_lines,
    tx_duration_scale,
    zero_rx_states,
)

_SCRIPTS = Path(__file__).with_name("tcl_scripts")
_VERIFICATION = verification_path("native_verification.json")


class NativeTclBackend(NativeControlMixin, NativeCaptureMixin,
                       NativeStatsMixin):
    """Backend that drives a real tclsh; unverified operations fail loudly."""

    def __init__(self, tclsh: str, lib_dir: str,
                 verification_file: str | Path | None = None):
        self.tclsh = tclsh
        self.lib_dir = lib_dir
        self.bridge = TclBridge(tclsh, lib_dir)
        self.verification_file = (
            Path(verification_file) if verification_file else _VERIFICATION)
        self.verified = load_verification(self.verification_file)
        self.tx_duration_units_per_second = tx_duration_scale(self.verification_file)
        self.zero_rx_states = zero_rx_states(self.verification_file)
        self.chassis = ""
        self.connected = False
        self.reservations: dict[str, list[str]] = {}
        self.traffics: dict[str, dict[str, Any]] = {}
        self.capture_ports: list[str] = []
        self._stop_unconfirmed = False

    def _require_verified(self, operation: str) -> None:
        if operation not in self.verified:
            raise MCPError(
                "E_NOT_IMPLEMENTED",
                f"native {operation} is implemented but not verified on a live "
                f"TestCenter 5.18 chassis; missing evidence: {EVIDENCE[operation]}. "
                "Run scripts/verify_native.py to enable it.",
                stage=operation)

    def _require_ready(self) -> None:
        missing = [text for text, path in (
            (f"tclsh not found: {self.tclsh}", self.tclsh),
            (f"Tcl lib dir not found: {self.lib_dir}", self.lib_dir),
        ) if not Path(path).exists()]
        if missing:
            raise MCPError("E_NATIVE_NOT_READY", "; ".join(missing), stage="discover")

    def _require_connected(self, stage: str) -> None:
        if not self.connected:
            raise MCPError("E_BACKEND_STATE", "native backend is not connected",
                           stage=stage)

    def _eval(self, name: str, *, timeout: float = 60.0, **args: Any) -> str:
        lines = [f"set ::mcp_{key} {tcl_value(value)}" for key, value in args.items()]
        fragment = (_SCRIPTS / f"{name}.tcl").read_text(encoding="utf-8")
        # The procedure boundary converts ordinary Tcl return into a successful
        # result. Keep global evaluation to share instrument handles across calls.
        lines.append("apply {{script} {uplevel #0 $script}} {\n" + fragment + "\n}")
        return self.bridge.eval("\n".join(lines), timeout)

    def _traffic(self, traffic_id: str) -> dict[str, Any]:
        traffic = self.traffics.get(traffic_id)
        if traffic is None:
            raise MCPError("E_TRAFFIC_NOT_FOUND", f"traffic {traffic_id} not found",
                           stage="traffic", object=traffic_id)
        return traffic

    def connect(self, chassis: str) -> dict[str, Any]:
        self._require_ready()
        self.bridge.start()
        version = self.bridge.eval("stc::get system1 -version", 30).strip()
        self.bridge.eval(f"stc::connect {tcl_value(chassis)}", 120)
        self.chassis = chassis
        self.connected = True
        return {"chassis": chassis, "version": version}

    def disconnect(self) -> None:
        if self.connected and not self._stop_unconfirmed:
            try:
                self.bridge.eval(f"stc::disconnect {tcl_value(self.chassis)}", 30)
            except MCPError:
                pass
        self.connected = False
        self.bridge.close()

    def inventory(self) -> list[dict[str, Any]]:
        self._require_verified("inventory")
        self._require_connected("inventory")
        return [{"location": line.partition("\t")[0],
                 "reserved_by": line.partition("\t")[2] or None,
                 "link": "unknown"}
                for line in nonempty_lines(self._eval("inventory"))]

    def licenses(self) -> list[str]:
        self._require_verified("licenses")
        self._require_connected("licenses")
        text = self._eval("licenses", timeout=120)
        if text.startswith("ERR\t"):
            raise MCPError("E_TCL_ERROR", text.replace("\t", " ")[:300],
                           stage="licenses")
        return nonempty_lines(text)

    def reserve(self, locations: list[str], *, force: bool = False) -> str:
        self._require_verified("reserve")
        self._require_connected("reserve")
        csps = [f"{self.chassis}/{location}" for location in locations]
        text = self._eval("reserve", timeout=180, csps=csps, force=force)
        if text.startswith("ERR\t"):
            raise MCPError("E_TCL_ERROR", text.replace("\t", " ")[:300],
                           stage="reserve")
        resv_id = "resv-" + uuid.uuid4().hex[:12]
        self.reservations[resv_id] = list(locations)
        return resv_id

    def release(self, resv_id: str) -> None:
        self._require_verified("release")
        self._require_connected("release")
        locations = self.reservations.get(resv_id)
        if locations is None:
            raise MCPError("E_NOT_RESERVED", f"reservation {resv_id} not found",
                           stage="preflight", object=resv_id)
        if self._stop_unconfirmed:
            raise MCPError("E_TRAFFIC_RUNNING", "confirm all generators STOPPED before release",
                           stage="release", state_changed="unknown")
        csps = [f"{self.chassis}/{location}" for location in locations]
        text = self._eval("release", csps=csps)
        if text.startswith("ERR\t"):
            raise MCPError("E_TCL_ERROR", text.replace("\t", " ")[:300],
                           stage="release")
        del self.reservations[resv_id]

    def apply(self, flows: list[dict[str, Any]]) -> str:
        self._require_verified("apply")
        self._require_connected("apply")
        directional = "directional_stats" in self.verified
        if len(flows) > 1:
            self._require_verified("directional_stats")
        held = {port for ports in self.reservations.values() for port in ports}
        locations: list[str] = []
        for flow in flows:
            for port in [flow["tx_port"], *flow["rx_ports"]]:
                if port not in held:
                    raise MCPError(
                        "E_PORT_NOT_RESERVED",
                        f"flow {flow.get('id')} uses unreserved port {port}",
                        stage="apply", object=port)
                if port not in locations:
                    locations.append(port)
        traffic_id = "traffic-" + uuid.uuid4().hex[:12]
        rows = []
        for index, flow in enumerate(flows):
            rate_key = next(key for key in RATE_KEYS if key in flow)
            rows.append([f"sb_{traffic_id[-6:]}_{index}",
                         locations.index(flow["tx_port"]),
                         int(flow["frame_size_bytes"]), rate_key,
                         float(flow[rate_key]),
                         flow.get("src_mac", "00:00:20:00:00:00"),
                         flow.get("dst_mac", "FF:FF:FF:FF:FF:FF"),
                         "" if "vlan_id" not in flow else int(flow["vlan_id"]),
                         flow.get("src_ip", ""),
                         flow.get("dst_ip", ""),
                         "" if "ip_ttl" not in flow else int(flow["ip_ttl"])])
        text = self._eval("apply", timeout=180, chassis=self.chassis,
                          locations=locations, flows=rows, directional=int(directional))
        if text.strip() != "OK":
            raise MCPError("E_TCL_ERROR", text[:300], stage="apply")
        self.traffics.clear()
        self.traffics[traffic_id] = {
            "flows": list(flows), "locations": locations, "status": "APPLIED",
            "directional": directional,
            "started_at": None, "stopped_at": None, "duration_sec": None}
        return traffic_id

    def start(self, traffic_id: str, duration_sec: float,
              burst_size: int | None = None) -> dict[str, Any]:
        self._require_verified("start")
        if burst_size is not None:
            self._require_verified("burst")
        traffic = self._traffic(traffic_id)
        if burst_size is not None and len(traffic["flows"]) > 1:
            self._require_verified("directional_burst")
        if traffic["status"] == "RUNNING":
            raise MCPError("E_TRAFFIC_STATE",
                           f"traffic {traffic_id} is already RUNNING",
                           stage="traffic", object=traffic_id)
        burst = "" if burst_size is None else int(burst_size)
        self._stop_unconfirmed = True
        text = self._eval("start", timeout=120, duration=float(duration_sec),
                          burst=burst)
        if text.startswith("ERR\t"):
            raise MCPError("E_TCL_ERROR", text.replace("\t", " ")[:300],
                           stage="start")
        states = [state for state in text.split(",") if state]
        expected_states = {flow["tx_port"] for flow in traffic["flows"]}
        if len(states) != len(expected_states):
            raise MCPError(
                "E_TRAFFIC_STATE",
                "GeneratorStart did not return a state for each transmitting port",
                stage="start", object=traffic_id)
        if burst_size is None and not all(state == "RUNNING" for state in states):
            raise MCPError(
                "E_TRAFFIC_STATE",
                "GeneratorStart did not reach RUNNING: Generator.State="
                + ",".join(states),
                stage="start", object=traffic_id)
        if burst_size is not None:
            # A BURSTS generator may already be STOPPED after the burst drained;
            # RUNNING is also acceptable at this sampling instant.
            bad = [state for state in states if state not in ("RUNNING", "STOPPED")]
            if bad:
                raise MCPError(
                    "E_TRAFFIC_STATE",
                    "burst generator is not RUNNING/STOPPED: Generator.State="
                    + ",".join(bad),
                    stage="start", object=traffic_id)
            confirmed = all(state == "STOPPED" for state in states)
            traffic.update(status="STOPPED" if confirmed else "RUNNING",
                           started_at=time.monotonic(),
                           stopped_at=time.monotonic() if confirmed else None,
                           duration_sec=float(duration_sec),
                           burst_size=burst_size)
            return {"traffic_id": traffic_id, "status": "BURST",
                    "duration_sec": float(duration_sec),
                    "burst_size": burst_size}
        traffic.update(status="RUNNING", started_at=time.monotonic(),
                       stopped_at=None, duration_sec=float(duration_sec),
                       burst_size=burst_size)
        return {"traffic_id": traffic_id, "status": "RUNNING",
                "duration_sec": float(duration_sec),
                "burst_size": burst_size}

    def stop(self, traffic_id: str) -> dict[str, Any]:
        self._require_verified("stop")
        traffic = self._traffic(traffic_id)
        if traffic["status"] == "APPLIED":
            raise MCPError("E_TRAFFIC_NOT_STARTED",
                           f"traffic {traffic_id} has not been started",
                           stage="traffic", object=traffic_id)
        text = self._eval("stop", timeout=120, wait_ms=10000)
        if text.startswith("ERR\t"):
            raise MCPError("E_TCL_ERROR", text.replace("\t", " ")[:300],
                           stage="stop")
        states = [state for state in text.split(",") if state]
        expected_states = {flow["tx_port"] for flow in traffic["flows"]}
        if len(states) == len(expected_states) and all(state == "STOPPED" for state in states):
            traffic.update(status="STOPPED", stopped_at=time.monotonic())
            self._stop_unconfirmed = False
            return {"stopped": "confirmed",
                    "evidence": f"Generator.State={','.join(states)}",
                    "manual_steps": []}
        if states:
            traffic.update(status="RUNNING", stopped_at=None)
        return {"stopped": "unconfirmed",
                "evidence": f"Generator.State={','.join(states)}",
                "manual_steps": list(STOP_STEPS)}

