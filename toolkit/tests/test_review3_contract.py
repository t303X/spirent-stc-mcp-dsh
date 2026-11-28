"""Offline contract tests for the toolkit gate and perform completion semantics.

No chassis, Tcl process, or real toolkit server is used: bridge factories are
stubs and the gate metadata files are written into ``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from stc_toolkit import gate, runtime
from stc_toolkit import tools_object as server
from stc_toolkit.backend import ApiBackend

from spirent_mcp.core.errors import MCPError

ALL_GROUPS = tuple(gate.EVIDENCE)
CATALOG_SHA = gate.catalog_sha256()


def _write_metadata(path: Path, ops: dict, sha: str | None = CATALOG_SHA,
                    schema: str = gate.SCHEMA_VERSION,
                    status: str = "passed") -> Path:
    """Write a verification file with an explicit catalog binding."""
    metadata: dict = {"schema_version": schema, "status": status,
                      "ops": ops}
    if sha is not None:
        metadata["catalog"] = {"sha256": sha}
    path.write_text(json.dumps(metadata), encoding="utf-8")
    return path


def _no_bridge(*_args, **_kwargs):
    raise AssertionError("gate must reject before a Tcl bridge is created")


class _StubBridge:
    """Minimal TclBridge stand-in used only when the gate is disabled."""

    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.started = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def close(self) -> None:
        self.closed = True

    def eval(self, script: str) -> str:
        self.scripts.append(script)
        if "version" in script:
            return "5.18.0296.0000\n"
        if "stc::create" in script:
            return "sb-1\n"
        if "stc::perform" in script:
            return "cmd-1\n"
        return "OK\n"


class _PerformBackend:
    """Backend double whose State/Status reads are scripted per test."""

    connected = True

    def __init__(self, states=("COMPLETED",), *, status: str = "OK",
                 handle: str = "cmd-1", state_error: bool = False,
                 status_error: bool = False, gate_error: bool = False,
                 gate_code: str = "E_UNVERIFIED") -> None:
        self.states = list(states)
        self.gate_error = gate_error
        self.gate_code = gate_code
        self.status = status
        self.handle = handle
        self.state_error = state_error
        self.status_error = status_error
        self.reads: list[str] = []
        self.performed: list[tuple[str, dict]] = []

    def perform(self, command: str, attrs: dict) -> str:
        self.performed.append((command, attrs))
        return self.handle

    def command_attr(self, handle: str, attr: str) -> str:
        if self.gate_error:
            raise MCPError(self.gate_code, "gate closed")
        return self.get_attr(handle, attr)

    def get_attr(self, handle: str, attr: str) -> str:
        self.reads.append(attr)
        if attr == "State":
            if self.state_error:
                raise MCPError("E_API_READ_ERROR", "state boom")
            if self.states:
                return self.states.pop(0)
            return "RUNNING"
        if self.status_error:
            raise MCPError("E_API_READ_ERROR", "status boom")
        return self.status


@pytest.fixture()
def install_perform(monkeypatch):
    """Point the tool at a stub backend and silence audit writes."""

    def _install(backend: _PerformBackend,
                 timeout: float = 30.0) -> _PerformBackend:
        monkeypatch.setattr(runtime, "BACKEND", backend)
        monkeypatch.setattr(runtime, "WAIT_TIMEOUT_SEC", timeout)
        monkeypatch.setattr(runtime, "audit", lambda *args, **kwargs: None)
        return backend

    return _install


# -- gate metadata ---------------------------------------------------------

@pytest.mark.parametrize("group", ALL_GROUPS)
def test_each_group_is_gated_independently(tmp_path, group):
    path = _write_metadata(tmp_path / "v.json",
                           {group: {"status": "passed"}})
    verified = gate.load_verified(path)
    assert verified == {group}
    gate.require_verified(verified, group)

    missing = ALL_GROUPS[(ALL_GROUPS.index(group) + 1) % len(ALL_GROUPS)]
    with pytest.raises(MCPError) as excinfo:
        gate.require_verified(verified, missing)
    assert excinfo.value.code == "E_UNVERIFIED"
    assert gate.EVIDENCE[missing] in str(excinfo.value)
    verifier = "verify_hlt.py" if missing.startswith("hlt_") else "verify_api.py"
    assert f"toolkit/scripts/{verifier}" in str(excinfo.value)
    assert excinfo.value.state_changed == "no"
    assert any(verifier in action["action"] for action in excinfo.value.next_actions)


def test_only_passed_dict_entries_count_as_verified(tmp_path):
    path = _write_metadata(tmp_path / "v.json", {
        "connect": {"status": "failed"},
        "objects": {"status": "skipped"},
        "commands": "passed",
        "results": {"status": "passed"},
        "traffic": {"status": "pending"},
        "cleanup": {"status": "PASSED"},
    })
    assert gate.load_verified(path) == {"results"}
    with pytest.raises(MCPError) as excinfo:
        gate.require_verified(gate.load_verified(path), "connect")
    assert excinfo.value.code == "E_UNVERIFIED"


def test_missing_or_malformed_verification_file_verifies_nothing(tmp_path):
    missing = tmp_path / "missing.json"
    assert gate.load_metadata(missing) == {}
    assert gate.load_verified(missing) == set()

    broken = tmp_path / "broken.json"
    broken.write_text("not json", encoding="utf-8")
    assert gate.load_metadata(broken) == {}
    assert gate.load_verified(broken) == set()

    array = tmp_path / "array.json"
    array.write_text("[]", encoding="utf-8")
    assert gate.load_metadata(array) == {}
    with pytest.raises(MCPError) as excinfo:
        gate.require_verified(gate.load_verified(missing), "objects")
    assert excinfo.value.code == "E_UNVERIFIED"


def test_catalog_hash_mismatch_is_env_unsupported(tmp_path):
    assert len(CATALOG_SHA) == 64
    bound = "deadbeef" * 8
    path = _write_metadata(tmp_path / "v.json",
                           {"connect": {"status": "passed"}}, bound)
    metadata = gate.load_metadata(path)
    assert metadata["catalog"]["sha256"] == bound

    with pytest.raises(MCPError) as excinfo:
        gate.require_catalog_match(metadata)
    assert excinfo.value.code == "E_ENV_UNSUPPORTED"
    assert bound[:12] in str(excinfo.value)
    assert CATALOG_SHA[:12] in str(excinfo.value)
    assert "重新运行" in str(excinfo.value)
    assert excinfo.value.state_changed == "no"
    assert excinfo.value.next_actions


def test_missing_catalog_binding_is_unverified(tmp_path):
    path = _write_metadata(tmp_path / "v.json",
                           {"connect": {"status": "passed"}}, sha=None)
    metadata = gate.load_metadata(path)
    assert "catalog" not in metadata
    with pytest.raises(MCPError) as excinfo:
        gate.require_catalog_match(metadata)
    assert excinfo.value.code == "E_UNVERIFIED"
    assert "旧格式" in str(excinfo.value)


# -- backend gate wiring ---------------------------------------------------

def test_backend_denies_gated_ops_before_creating_a_bridge(tmp_path):
    created: list = []

    def factory(*args, **kwargs):
        created.append((args, kwargs))
        return _StubBridge()

    backend = ApiBackend("tclsh", "lib",
                         verification_file=tmp_path / "missing.json",
                         bridge_factory=factory)
    with pytest.raises(MCPError) as excinfo:
        backend.connect("127.0.0.1")
    assert excinfo.value.code == "E_UNVERIFIED"
    assert created == []
    assert backend.connected is False

    with pytest.raises(MCPError) as excinfo:
        backend.perform("GeneratorStart", {})
    assert excinfo.value.code == "E_UNVERIFIED"
    assert created == []


def test_objects_group_covers_create_config_get_delete_apply(tmp_path):
    path = _write_metadata(tmp_path / "v.json",
                           {"objects": {"status": "passed"}})
    backend = ApiBackend("tclsh", "lib", verification_file=path,
                         bridge_factory=_no_bridge)
    calls = [
        lambda: backend.create("StreamBlock", "p-1", {"Name": "x"}),
        lambda: backend.config("sb-1", {"Name": "y"}),
        lambda: backend.get_attr("sb-1", "Name"),
        lambda: backend.apply(),
    ]
    for call in calls:
        with pytest.raises(MCPError) as excinfo:
            call()
        # The group gate passed; only the missing bridge stopped the call.
        assert excinfo.value.code == "E_API_NOT_CONNECTED"

    for call in (
        lambda: backend.perform("GeneratorStart", {}),
        lambda: backend.delete("sb-1"),
        lambda: backend.subscribe("p-1", "StreamBlock", "Generator",
                                  ["TxFrameCount"], 1.0),
        lambda: backend.result_handles("ds-1"),
        lambda: backend.connect("127.0.0.1"),
    ):
        with pytest.raises(MCPError) as excinfo:
            call()
        assert excinfo.value.code == "E_UNVERIFIED"


def test_backend_maps_perform_to_commands_and_subscribe_to_results(tmp_path):
    path = _write_metadata(tmp_path / "v.json",
                           {"commands": {"status": "passed"}})
    backend = ApiBackend("tclsh", "lib", verification_file=path,
                         bridge_factory=_no_bridge)
    with pytest.raises(MCPError) as excinfo:
        backend.perform("GeneratorStart", {})
    assert excinfo.value.code == "E_UNVERIFIED"

    with pytest.raises(MCPError) as excinfo:
        backend.subscribe("p-1", "StreamBlock", "Generator",
                          ["TxFrameCount"], 1.0)
    assert excinfo.value.code == "E_UNVERIFIED"

    results = _write_metadata(tmp_path / "r.json",
                              {"results": {"status": "passed"}})
    backend = ApiBackend("tclsh", "lib", verification_file=results,
                         bridge_factory=_no_bridge)
    with pytest.raises(MCPError) as excinfo:
        backend.result_handles("ds-1")
    assert excinfo.value.code == "E_API_NOT_CONNECTED"


def test_unverified_group_wins_over_stale_catalog(tmp_path):
    path = _write_metadata(tmp_path / "v.json", {}, "deadbeef" * 8)
    backend = ApiBackend("tclsh", "lib", verification_file=path,
                         bridge_factory=_no_bridge)
    with pytest.raises(MCPError) as excinfo:
        backend.create("StreamBlock", "p-1", {"Name": "x"})
    assert excinfo.value.code == "E_UNVERIFIED"


def test_stale_catalog_rejects_verified_group(tmp_path):
    ops = {group: {"status": "passed"} for group in ALL_GROUPS}
    path = _write_metadata(tmp_path / "v.json", ops, "deadbeef" * 8)
    backend = ApiBackend("tclsh", "lib", verification_file=path,
                         bridge_factory=_no_bridge)
    with pytest.raises(MCPError) as excinfo:
        backend.perform("GeneratorStart", {})
    assert excinfo.value.code == "E_ENV_UNSUPPORTED"


def test_enforce_gate_false_skips_evidence_and_runs_calls(tmp_path):
    bridges: list[_StubBridge] = []

    def factory(tclsh, lib_dir):
        bridge = _StubBridge()
        bridges.append(bridge)
        return bridge

    backend = ApiBackend(
        "tclsh", "lib",
        verification_file=tmp_path / "missing.json",
        bridge_factory=factory,
        enforce_gate=False,
    )
    info = backend.connect("127.0.0.1")
    assert info == {"chassis": "127.0.0.1", "version": "5.18.0296.0000"}
    assert backend.connected is True
    assert backend.chassis == "127.0.0.1"
    assert bridges[0].started is True
    assert "stc::get system1 -version" in bridges[0].scripts[0]

    assert backend.create("StreamBlock", "p-1", {"Name": "x"}) == "sb-1"
    assert any("stc::create StreamBlock" in script
               for script in bridges[0].scripts)
    assert backend.perform("GeneratorStart", {}) == "cmd-1"
    assert any("stc::perform GeneratorStart" in script
               for script in bridges[0].scripts)

    assert backend.disconnect() == {"disconnected": True}
    assert bridges[0].closed is True
    assert backend.connected is False


# -- perform completion contract ------------------------------------------

def test_perform_completed_is_the_only_success_state(install_perform):
    backend = install_perform(_PerformBackend(("COMPLETED",), status="OK"))
    result = server.stc_api_perform("GeneratorStart")
    assert result["ok"] is True
    assert result["completion"] == "completed"
    assert result["state"] == "COMPLETED"
    assert result["status"] == "OK"
    assert result["handle"] == "cmd-1"
    assert backend.reads == ["State", "Status"]


@pytest.mark.parametrize("state", ["FAILED", "ABORTED", "CANCELLED"])
def test_perform_terminal_failure_states_are_errors(install_perform, state):
    backend = install_perform(_PerformBackend((state,), status="ERR"))
    result = server.stc_api_perform("GeneratorStart")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_CMD_FAILED"
    assert result["error"]["object"] == "cmd-1"
    assert result["error"]["state_changed"] == "unknown"
    assert state in result["error"]["message"]
    assert "未成功完成" in result["error"]["message"]
    assert result["error"]["next_actions"]
    assert backend.reads == ["State", "Status"]


def test_perform_wait_timeout_is_not_success(install_perform):
    backend = install_perform(_PerformBackend(("RUNNING",) * 100),
                              timeout=0.05)
    result = server.stc_api_perform("GeneratorStart")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_CMD_TIMEOUT"
    assert result["error"]["object"] == "cmd-1"
    assert backend.reads.count("State") >= 2


def test_perform_state_read_error_is_state_unknown(install_perform):
    backend = install_perform(
        _PerformBackend((), state_error=True, status_error=True))
    result = server.stc_api_perform("GeneratorStart")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_CMD_STATE_UNKNOWN"
    assert result["error"]["state_changed"] == "unknown"
    assert "state=None" in result["error"]["message"]
    assert backend.reads == ["State", "Status"]


def test_perform_wait_false_returns_accepted_without_polling(install_perform):
    backend = install_perform(_PerformBackend(("COMPLETED",)))
    result = server.stc_api_perform("GeneratorStart", wait=False)
    assert result["ok"] is True
    assert result["completion"] == "accepted"
    assert result["state"] is None
    assert result["status"] is None
    assert result["handle"] == "cmd-1"
    assert backend.reads == []


def test_perform_empty_handle_with_wait_is_state_unknown(install_perform):
    backend = install_perform(_PerformBackend(handle=""))
    result = server.stc_api_perform("GeneratorStart")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_CMD_STATE_UNKNOWN"
    assert result["error"]["state_changed"] == "unknown"
    assert backend.reads == []


def test_perform_empty_handle_without_wait_is_unverified(install_perform):
    backend = install_perform(_PerformBackend(handle=""))
    result = server.stc_api_perform("GeneratorStart", wait=False)
    assert result["ok"] is True
    assert result["completion"] == "accepted"
    assert result["verified"] is False
    assert result["handle"] == ""
    assert result["next_actions"]
    assert backend.reads == []


def test_perform_gate_error_is_not_reported_as_state_unknown(install_perform):
    install_perform(_PerformBackend(("RUNNING",), gate_error=True))
    result = server.stc_api_perform("GeneratorStart")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_UNVERIFIED"


def test_traffic_commands_also_require_the_traffic_group(tmp_path):
    commands = _write_metadata(tmp_path / "c.json",
                               {"commands": {"status": "passed"}})
    backend = ApiBackend("tclsh", "lib", verification_file=commands,
                         bridge_factory=_no_bridge)
    with pytest.raises(MCPError) as excinfo:
        backend.perform("GeneratorStart", {})
    assert excinfo.value.code == "E_UNVERIFIED"

    both = _write_metadata(tmp_path / "b.json",
                           {"commands": {"status": "passed"},
                            "traffic": {"status": "passed"}})
    backend = ApiBackend("tclsh", "lib", verification_file=both,
                         bridge_factory=_no_bridge)
    with pytest.raises(MCPError) as excinfo:
        backend.perform("GeneratorStart", {})
    assert excinfo.value.code == "E_API_NOT_CONNECTED"


def test_failed_verification_run_opens_no_gate(tmp_path):
    ops = {group: {"status": "passed"} for group in ALL_GROUPS}
    path = _write_metadata(tmp_path / "v.json", ops, status="failed")
    assert gate.load_verified(path) == set()


def test_legacy_evidence_without_top_level_status_opens_no_gate(tmp_path):
    path = tmp_path / "v.json"
    path.write_text(json.dumps({
        "schema_version": "1.1",
        "catalog": {"sha256": CATALOG_SHA},
        "ops": {"connect": {"status": "passed"}},
    }), encoding="utf-8")
    assert gate.load_verified(path) == set()
