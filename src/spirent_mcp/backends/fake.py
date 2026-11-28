"""Offline state-machine backend for the thin v0 tools and tests.

It mirrors the call primitives of a real TestCenter session without touching a
chassis: connect/discover, reserve/release, apply/start/stop/stats and an
emergency panic.  Faults are injected through :class:`FakeScenario`; planning,
jobs, checkpoints and verdicts are THIN_V0 non-goals and are not implemented.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from ..core.errors import MCPError
from .fake_capture import FakeCaptureMixin
from .fake_support import FakeScenario, traffic_stats

_STOP_MANUAL_STEPS = (
    "GUI: Stop All Traffic",
    "TestCenter Session Manager: disconnect stale session",
)


class FakeBackend(FakeCaptureMixin):
    """Deterministic in-memory TestCenter session.

    States: ``DISCONNECTED`` -> ``CONNECTED`` -> ``RESERVED`` -> ``RUNNING``.
    Every public method is serialised by ``_lock`` so tools can share a session.
    """

    def __init__(self, scenario: FakeScenario | None = None):
        self.sc = scenario or FakeScenario()
        self.state = "DISCONNECTED"
        self.resv: dict[str, list[str]] = {}
        self.traffics: dict[str, dict[str, Any]] = {}
        self.capture_ports: list[str] = []
        self._lock = threading.RLock()

    def _require(self, *states: str) -> None:
        if self.state not in states:
            raise MCPError("E_BACKEND_STATE", f"illegal transition: state={self.state}, "
                           f"expected one of {states}", stage="backend")

    def _stopped_state(self) -> str:
        return "RESERVED" if self.resv else "CONNECTED"

    def connect(self, chassis: str) -> dict[str, Any]:
        with self._lock:
            if self.state not in ("CONNECTED", "RESERVED"):
                self._require("DISCONNECTED")
                self.state = "CONNECTED"
            return {"chassis": chassis, "version": "5.18-fake"}

    def disconnect(self) -> None:
        with self._lock:
            self.state = "DISCONNECTED"
            self.resv.clear()
            self.traffics.clear()

    def inventory(self) -> list[dict[str, Any]]:
        with self._lock:
            self._require("CONNECTED", "RESERVED")
            return [{"location": port,
                     "reserved_by": "other" if port in self.sc.bus_ports else None,
                     "link": "up"} for port in self.sc.ports]

    def licenses(self) -> list[str]:
        with self._lock:
            packages = ["PACKET GENERATOR AND ANALYZER BASE PACKAGE A"]
            if not self.sc.license_missing:
                packages += ["RFC-2544 WITH VLAN NETWORK DEVICE BENCHMARK TEST PACKAGE",
                             "RFC-2889 WITH VLAN SWITCHING BENCHMARK TEST PACKAGE",
                             "UNICAST ROUTING BASE PACKAGE B"]
            return packages

    def reserve(self, locations: list[str], *, force: bool = False) -> str:
        with self._lock:
            self._require("CONNECTED", "RESERVED")
            wanted = set(locations)
            for resv_id, held in self.resv.items():
                if set(held) == wanted:
                    return resv_id
            if self.resv:
                raise MCPError(
                    "E_PORT_BUSY",
                    f"session already holds reservations {sorted(self.resv)}; "
                    f"requested locations {locations} differ",
                    stage="preflight", object=",".join(locations),
                    next_actions=[{"tool": "stc_discover", "args": {}}])
            for location in locations:
                if location not in self.sc.ports:
                    raise MCPError("E_PORT_NOT_FOUND", f"port {location} not found",
                                   stage="preflight", object=location)
                if location in self.sc.bus_ports and not force:
                    raise MCPError(
                        "E_PORT_BUSY",
                        f"port {location} is reserved by another session",
                        stage="preflight", object=location,
                        next_actions=[{"tool": "stc_discover", "args": {}}])
            resv_id = "resv-" + uuid.uuid4().hex[:12]
            self.resv[resv_id] = list(locations)
            self.state = "RESERVED"
            return resv_id

    def release(self, resv_id: str) -> None:
        with self._lock:
            if resv_id not in self.resv:
                raise MCPError("E_NOT_RESERVED", f"reservation {resv_id} not found",
                               stage="preflight", object=resv_id)
            if self.state == "RUNNING":
                raise MCPError("E_TRAFFIC_RUNNING",
                               "stop traffic before releasing its ports",
                               stage="preflight", object=resv_id)
            del self.resv[resv_id]
            if not self.resv:
                self.state = "CONNECTED"

    def apply(self, flows: list[dict[str, Any]]) -> str:
        with self._lock:
            self._require("RESERVED")
            if self.sc.license_missing:
                raise MCPError("E_LICENSE_MISSING",
                               "apply failed: feature license not present on chassis",
                               stage="apply", raw="License check error: No valid License found")
            held = {port for ports in self.resv.values() for port in ports}
            for flow in flows:
                ports = [flow["tx_port"], *flow["rx_ports"]]
                missing = [port for port in ports if port not in held]
                if missing:
                    raise MCPError("E_PORT_NOT_RESERVED", f"flow {flow.get('id')} uses "
                                   f"unreserved ports {missing}", stage="apply",
                                   object=",".join(missing))
            traffic_id = "traffic-" + uuid.uuid4().hex[:12]
            self.traffics[traffic_id] = {
                "flows": list(flows), "status": "APPLIED", "started_at": None,
                "stopped_at": None, "duration_sec": None}
            return traffic_id

    def start(self, traffic_id: str, duration_sec: float,
              burst_size: int | None = None) -> dict[str, Any]:
        with self._lock:
            self._require("RESERVED", "RUNNING")
            traffic = self.traffics.get(traffic_id)
            if traffic is None:
                raise MCPError("E_TRAFFIC_NOT_FOUND", f"traffic {traffic_id} not found",
                               stage="traffic", object=traffic_id)
            if traffic["status"] == "RUNNING":
                raise MCPError("E_TRAFFIC_STATE",
                               f"traffic {traffic_id} is already RUNNING",
                               stage="traffic", object=traffic_id)
            traffic["status"] = "RUNNING"
            traffic["started_at"] = time.monotonic()
            traffic["stopped_at"] = None
            traffic["duration_sec"] = duration_sec
            traffic["burst_size"] = burst_size
            self.state = "RUNNING"
            status = "BURST" if burst_size is not None else "RUNNING"
            return {"traffic_id": traffic_id, "status": status,
                    "duration_sec": duration_sec, "burst_size": burst_size}

    def _refresh(self, traffic: dict[str, Any]) -> None:
        """Flip an elapsed RUNNING traffic to STOPPED at its scheduled time."""
        if traffic["status"] != "RUNNING":
            return
        if traffic.get("burst_size") is not None:
            traffic["status"] = "STOPPED"
            traffic["stopped_at"] = traffic["started_at"]
            self.state = self._stopped_state()
            return
        stopped_at = traffic["started_at"] + traffic["duration_sec"]
        if time.monotonic() >= stopped_at:
            traffic["status"] = "STOPPED"
            traffic["stopped_at"] = stopped_at
            self.state = self._stopped_state()

    def stats(self, traffic_id: str) -> dict[str, Any]:
        with self._lock:
            traffic = self.traffics.get(traffic_id)
            if traffic is None:
                raise MCPError("E_TRAFFIC_NOT_FOUND", f"traffic {traffic_id} not found",
                               stage="traffic", object=traffic_id)
            self._refresh(traffic)
            if traffic["status"] == "APPLIED":
                raise MCPError("E_TRAFFIC_NOT_STARTED",
                               f"traffic {traffic_id} has not been started",
                               stage="traffic", object=traffic_id)
            if traffic["status"] == "RUNNING":
                elapsed = time.monotonic() - traffic["started_at"]
                generator_state = "RUNNING"
            else:
                elapsed = traffic["stopped_at"] - traffic["started_at"]
                generator_state = "STOPPED"
            return traffic_stats(
                self.sc, traffic["flows"], elapsed, generator_state, traffic.get("burst_size"))

    def stop(self, traffic_id: str) -> dict[str, Any]:
        with self._lock:
            traffic = self.traffics.get(traffic_id)
            if traffic is None:
                raise MCPError("E_TRAFFIC_NOT_FOUND", f"traffic {traffic_id} not found",
                               stage="traffic", object=traffic_id)
            self._refresh(traffic)
            if traffic["status"] == "APPLIED":
                raise MCPError("E_TRAFFIC_NOT_STARTED",
                               f"traffic {traffic_id} has not been started",
                               stage="traffic", object=traffic_id)
            if traffic["status"] == "STOPPED":
                return {"stopped": "confirmed",
                        "evidence": "Generator.State=STOPPED (already stopped)",
                        "manual_steps": []}
            if self.sc.stop_unconfirmed:
                return {"stopped": "unconfirmed",
                        "evidence": "stop requested but Generator.State could not "
                                    "be observed",
                        "manual_steps": list(_STOP_MANUAL_STEPS)}
            traffic["status"] = "STOPPED"
            traffic["stopped_at"] = time.monotonic()
            self.state = self._stopped_state()
            return {"stopped": "confirmed", "evidence": "Generator.State=STOPPED",
                    "manual_steps": []}

    def stop_evidence(self) -> dict[str, Any]:
        with self._lock:
            for traffic in self.traffics.values():
                self._refresh(traffic)
            running = [traffic_id for traffic_id, traffic in self.traffics.items()
                       if traffic["status"] == "RUNNING"]
            if running:
                return {"traffic_stopped": False,
                        "evidence": f"RUNNING traffic: {','.join(running)}"}
            return {"traffic_stopped": True, "evidence": f"state={self.state}"}

    def panic(self, release_ports: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            for traffic in self.traffics.values():
                if traffic["status"] == "RUNNING":
                    traffic["status"] = "STOPPED"
                    traffic["stopped_at"] = now
            released: list[str] = []
            if release_ports:
                released = [port for ports in self.resv.values() for port in ports]
                self.resv.clear()
                if self.state != "DISCONNECTED":
                    self.state = "CONNECTED"
            elif self.state != "DISCONNECTED":
                self.state = self._stopped_state()
            evidence = self.stop_evidence()
            confirmed = evidence["traffic_stopped"]
            return {
                "stopped": "confirmed" if confirmed else "unconfirmed",
                "ports_released": release_ports, "released_ports": released,
                "evidence": evidence["evidence"],
                "manual_steps": [] if confirmed else list(_STOP_MANUAL_STEPS)}
