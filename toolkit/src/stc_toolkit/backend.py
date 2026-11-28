"""Generic TestCenter backend: one Tcl session plus catalog-driven operations."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from spirent_mcp.bridge.tcl_bridge import TclBridge
from spirent_mcp.core.errors import MCPError
from spirent_mcp.core.safety import validate_chassis

from . import gate, tclgen

TRAFFIC_COMMANDS = frozenset({
    "GeneratorStart", "GeneratorStop", "AnalyzerStart", "AnalyzerStop",
    "CaptureStart", "CaptureStop", "DeviceStart", "DeviceStop",
    "StreamBlockStart", "StreamBlockStop",
})


class ApiBackend:
    """Thin wrapper that executes validated catalog operations over TclBridge."""

    def __init__(self, tclsh: str, lib_dir: str,
                 verification_file: str | Path | None = None,
                 bridge_factory: Any = TclBridge,
                 enforce_gate: bool = True,
                 catalog_path: str | Path | None = None) -> None:
        self.tclsh = str(tclsh)
        self.lib_dir = str(lib_dir)
        self.verification_file = (Path(verification_file)
                                  if verification_file else gate.VERIFICATION_FILE)
        self.verified = gate.load_verified(self.verification_file)
        self.verification = gate.load_metadata(self.verification_file)
        self.enforce_gate = enforce_gate
        self.catalog_path = Path(catalog_path) if catalog_path else None
        self._bridge_factory = bridge_factory
        self._bridge: Any = None
        self._help_bridge: Any = None
        self.chassis = ""

    @property
    def connected(self) -> bool:
        return self._bridge is not None

    def _require(self, op: str) -> None:
        """Check the per-capability gate before issuing *op*."""
        if not self.enforce_gate:
            return
        gate.require_verified(self.verified, op)
        gate.require_catalog_match(self.verification, self.catalog_path)

    def _eval(self, script: str) -> str:
        if self._bridge is None:
            raise MCPError("E_API_NOT_CONNECTED",
                           "通用 API 层未连接：先调用 stc_api_connect",
                           stage="api", state_changed="no")
        return self._bridge.eval(script)

    # -- session --------------------------------------------------------
    def connect(self, chassis: str) -> dict:
        """Start the Tcl bridge and connect to *chassis*."""
        self._require("connect")
        validate_chassis(chassis)
        bridge = self._bridge_factory(self.tclsh, self.lib_dir)
        try:
            bridge.start()
            version = bridge.eval(tclgen.render_version()).strip()
            bridge.eval(tclgen.render_connect(chassis))
        except MCPError:
            bridge.close()
            raise
        self._bridge = bridge
        self.chassis = chassis
        return {"chassis": chassis, "version": version}

    def disconnect(self) -> dict:
        """Disconnect and stop the Tcl bridge."""
        if self._bridge is None:
            return {"disconnected": False}
        try:
            if self.chassis:
                self._bridge.eval(tclgen.render_disconnect(self.chassis))
        finally:
            self._bridge.close()
            self._bridge = None
            if self._help_bridge is not None:
                self._help_bridge.close()
                self._help_bridge = None
        self.chassis = ""
        return {"disconnected": True}

    # -- object model ---------------------------------------------------
    def create(self, object_type: str, parent: str, attrs: dict[str, Any]) -> str:
        self._require("objects")
        handle = self._eval(tclgen.render_create(object_type, parent,
                                                 attrs)).strip()
        if not handle:
            raise MCPError("E_API_EMPTY_RESULT",
                           f"stc::create {object_type} 没有返回 handle",
                           stage="api", state_changed="unknown")
        return handle

    def config(self, handle: str, attrs: dict[str, Any]) -> str:
        self._require("objects")
        self._eval(tclgen.render_config(handle, attrs))
        return handle

    def get_attr(self, handle: str, attr: str) -> str:
        self._require("objects")
        return self._eval(tclgen.render_get(handle, attr)).strip()

    def delete(self, handle: str) -> None:
        self._require("cleanup")
        self._eval(tclgen.render_delete(handle))

    def apply(self) -> None:
        self._require("objects")
        self._eval(tclgen.render_apply())

    def perform(self, command: str, attrs: dict[str, Any]) -> str:
        self._require("commands")
        if command in TRAFFIC_COMMANDS:
            self._require("traffic")
        handle = self._eval(tclgen.render_perform(command, attrs)).strip()
        if not handle:
            raise MCPError(
                "E_API_EMPTY_RESULT",
                f"stc::perform {command} 没有返回命令 handle，完成状态未知",
                stage="api", state_changed="unknown")
        return handle

    def command_attr(self, handle: str, attr: str) -> str:
        """Read a command result attribute; gated by the commands group."""
        self._require("commands")
        return self._eval(tclgen.render_get(handle, attr)).strip()

    def result_attr(self, handle: str, attr: str) -> str:
        """Read a result attribute; gated by the results group only."""
        self._require("results")
        return self._eval(tclgen.render_get(handle, attr)).strip()

    def subscribe(self, parent: str, config_type: str, result_type: str,
                  attrs: list[str], interval: float) -> str:
        self._require("results")
        dataset = self._eval(tclgen.render_subscribe(
            parent, config_type, result_type, attrs, interval)).strip()
        if not dataset:
            raise MCPError("E_API_EMPTY_RESULT",
                           "stc::subscribe 没有返回 dataset",
                           stage="api", state_changed="unknown")
        return dataset

    def result_handles(self, dataset: str) -> list[str]:
        self._require("results")
        raw = self._eval(tclgen.render_result_handles(dataset))
        return raw.split()

    def help(self, name: str) -> str:
        """Return ``stc::help <name>``; the Tcl package works without a chassis.

        The ephemeral bridge is cached: booting tclsh + the TestCenter package
        takes seconds, and help lookups come in batches.
        """
        bridge = self._bridge
        if bridge is None:
            if self._help_bridge is None:
                self._help_bridge = self._bridge_factory(self.tclsh, self.lib_dir)
            bridge = self._help_bridge
            bridge.start()
        return bridge.eval(tclgen.render_help(name))
