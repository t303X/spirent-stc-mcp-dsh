"""Emergency control and evidence helpers for the native TestCenter backend.

These operations are the last line of defence (panic) or read-only evidence
helpers; they live apart from the main backend so that file stays inside the
300-line budget.
"""
from __future__ import annotations

from typing import Any

from ..core.errors import MCPError
from .native_support import PANIC_STEPS


class NativeControlMixin:
    """Panic/stop-evidence operations; relies on NativeTclBackend state."""

    def stop_evidence(self) -> dict[str, Any]:
        running = [tid for tid, traffic in self.traffics.items()
                   if traffic["status"] == "RUNNING"]
        if not running:
            return {"traffic_stopped": True, "evidence": "no traffic is RUNNING"}
        return {"traffic_stopped": False,
                "evidence": f"RUNNING traffic: {','.join(running)}"}

    def panic(self, release_ports: bool = False) -> dict[str, Any]:
        reserved = [f"{self.chassis}/{port}"
                    for ports in self.reservations.values() for port in ports]
        stopped, ports_released = "unconfirmed", False
        released: list[str] = []
        evidence = "tclsh is not running"
        if self.connected:
            try:
                text = self._eval("panic", timeout=60, csps=reserved,
                                  release_ports=release_ports)
                head, _, tail = text.partition("\t")
                stopped = head
                flag, _, evidence = tail.partition("\t")
                ports_released = flag == "TRUE"
                if ports_released:
                    released = [csp.split("/", 1)[1] for csp in reserved]
                    self.reservations.clear()
            except MCPError as exc:
                evidence = f"panic command failed: {exc.message}"
        if stopped == "confirmed":
            for traffic in self.traffics.values():
                traffic["status"] = "STOPPED"
        self._stop_unconfirmed = stopped != "confirmed"
        return {
            "stopped": stopped, "ports_released": ports_released,
            "released_ports": released, "evidence": evidence,
            "manual_steps": [] if stopped == "confirmed" else list(PANIC_STEPS)}
