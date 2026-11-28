"""Tool-surface and offline dry-run tests for stc-toolkit."""
from __future__ import annotations

import asyncio
import json

import pytest
from stc_toolkit import gate, runtime, server, tclgen
from stc_toolkit.backend import ApiBackend

from spirent_mcp.core.errors import MCPError

EXPECTED_TOOLS = {
    "stc_api_connect", "stc_api_disconnect", "stc_api_search",
    "stc_api_describe", "stc_api_help", "stc_api_examples",
    "stc_api_recipe", "stc_api_lint", "stc_api_create",
    "stc_api_config", "stc_api_get", "stc_api_delete", "stc_api_apply",
    "stc_api_perform", "stc_api_subscribe", "stc_api_results",
}


def _tool_names() -> set[str]:
    return {tool.name for tool in asyncio.run(server.mcp.list_tools())}


def test_tool_surface_has_sixteen_tools():
    assert _tool_names() == EXPECTED_TOOLS


def test_search_offline():
    result = server.stc_api_search("StreamBlock", limit=3)
    assert result["ok"] is True
    assert result["count"] >= 1


def test_describe_unknown_returns_envelope():
    result = server.stc_api_describe("NoSuchThing")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_UNKNOWN"


def test_describe_stream_block():
    result = server.stc_api_describe("StreamBlock")
    assert result["ok"] is True
    assert result["kind"] == "config_type"
    assert result["executable"] is False


def test_create_dry_run_renders_tcl():
    result = server.stc_api_create("StreamBlock", parent="hPort",
                                   attrs={"FixedFrameLength": 128},
                                   dry_run=True)
    assert result["ok"] is True
    assert result["dry_run"] is True
    assert "stc::create StreamBlock" in result["tcl"]
    assert "128" in result["tcl"]


def test_create_rejects_unknown_attribute():
    result = server.stc_api_create("StreamBlock", attrs={"NoSuchAttr": 1},
                                   dry_run=True)
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_UNKNOWN_ATTRIBUTE"


def test_protocol_header_create_dry_run():
    result = server.stc_api_create(
        "ethernet:EthernetII", parent="sb-1",
        attrs={"srcMac": "00:11:22:33:44:55", "dstMac": "ff:ff:ff:ff:ff:ff"},
        dry_run=True)
    assert result["ok"] is True
    assert "stc::create ethernet:EthernetII" in result["tcl"]
    assert "-srcMac" in result["tcl"]


def test_protocol_header_requires_parent():
    result = server.stc_api_create("ethernet:EthernetII", dry_run=True)
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_BAD_ARGS"


def test_help_uses_backend(monkeypatch):
    class _Stub:
        def help(self, name: str) -> str:
            return f"Object: {name}\n Parents: StreamBlock"

    monkeypatch.setattr(runtime, "new_backend", lambda: _Stub())
    result = server.stc_api_help("EthernetII")
    assert result["ok"] is True
    assert result["name"] == "EthernetII"
    assert "Parents: StreamBlock" in result["help"]


def test_examples_tool_returns_hits(monkeypatch):
    class _Index:
        root = "root"
        cache_path = "cache"

        def search(self, query: str, limit: int = 5) -> list[dict]:
            return [{"path": "SampleScripts/Anatomy.tcl", "kind": "sample",
                     "purpose": "capture example", "score": 4, "sequence": []}]

    monkeypatch.setattr(server.samples, "load_index",
                        lambda refresh=False: _Index())
    result = server.stc_api_examples("capture", limit=3)
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["results"][0]["path"].endswith("Anatomy.tcl")


def test_perform_rejects_absolute_path_outside_output_dir():
    result = server.stc_api_perform(
        "CaptureDataSave",
        attrs={"FileName": "C:\\Windows\\evil.pcap"}, dry_run=True)
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_PATH_DENIED"


def test_perform_dry_run_renders_command():
    result = server.stc_api_perform("GeneratorStart", attrs={}, dry_run=True)
    assert result["ok"] is True
    assert "stc::perform GeneratorStart" in result["tcl"]


def test_apply_dry_run():
    result = server.stc_api_apply(dry_run=True)
    assert result["ok"] is True
    assert "stc::apply" in result["tcl"]


def test_generic_layer_is_gated_until_verified():
    backend = ApiBackend("tclsh", "lib", verification_file="no-such-file.json")
    with pytest.raises(MCPError) as exc:
        backend.connect("10.1.1.1")
    assert exc.value.code == "E_UNVERIFIED"


def test_per_capability_gates_are_independent(tmp_path):
    evidence = tmp_path / "api_verification.json"
    evidence.write_text(json.dumps({
        "schema_version": "1.1",
        "status": "passed",
        "catalog": {"sha256": gate.catalog_sha256()},
        "ops": {"connect": {"status": "passed"}},
    }), encoding="utf-8")
    backend = ApiBackend("tclsh", "lib", verification_file=evidence)
    backend._require("connect")
    with pytest.raises(MCPError) as exc:
        backend._require("objects")
    assert exc.value.code == "E_UNVERIFIED"


def test_catalog_change_invalidates_evidence(tmp_path):
    evidence = tmp_path / "api_verification.json"
    evidence.write_text(json.dumps({
        "schema_version": "1.1",
        "status": "passed",
        "catalog": {"sha256": "deadbeef"},
        "ops": {"connect": {"status": "passed"}},
    }), encoding="utf-8")
    backend = ApiBackend("tclsh", "lib", verification_file=evidence)
    with pytest.raises(MCPError) as exc:
        backend._require("connect")
    assert exc.value.code == "E_ENV_UNSUPPORTED"


def test_create_without_connection_reports_not_connected():
    result = server.stc_api_create("StreamBlock")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_NOT_CONNECTED"


def test_tcl_literal_escapes_substitution():
    quoted = tclgen.tcl_value('a$b[c]"d')
    assert quoted.startswith('"') and quoted.endswith('"')
    assert "\\$" in quoted
    assert "\\[" in quoted and "\\]" in quoted
    assert '\\"' in quoted


def test_list_literal_uses_list_command():
    assert tclgen.tcl_value(["1/1/1", "1/1/2"]) == '[list "1/1/1" "1/1/2"]'


def test_subscribe_interval_must_be_an_integer_second():
    script = tclgen.render_subscribe(
        "proj-1", "StreamBlock", "TxStreamResults", ["FrameCount"], 1.0)
    assert "-Interval 1]" in script
    with pytest.raises(MCPError) as excinfo:
        tclgen.render_subscribe(
            "proj-1", "StreamBlock", "TxStreamResults", ["FrameCount"], 0.5)
    assert excinfo.value.code == "E_API_BAD_VALUE"


def test_recipe_tool_lists_and_gets():
    result = server.stc_api_recipe()
    assert result["ok"] is True
    assert result["count"] >= 4
    result = server.stc_api_recipe(name="ip_flow")
    assert result["ok"] is True
    assert result["recipe"]["steps"]
    result = server.stc_api_recipe(query="capture")
    assert result["ok"] is True
    assert result["count"] >= 1
    result = server.stc_api_recipe(name="nope")
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_RECIPE_UNKNOWN"


def test_lint_tool_and_dry_run_lint():
    script = "stc::perform GeneratorStart -GeneratorList $x"
    result = server.stc_api_lint(script)
    assert result["ok"] is True
    assert result["warning_count"] >= 1
    result = server.stc_api_create("StreamBlock", attrs={}, dry_run=True)
    assert "lint" in result
    assert isinstance(result["lint"], list)


class _StubBackend:
    """Minimal ApiBackend stand-in for the object-model tool tests."""

    connected = True
    verification_file = "vf.json"

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def connect(self, chassis: str) -> dict:
        return {"chassis": chassis, "version": "stub"}

    def disconnect(self) -> dict:
        return {"disconnected": True}

    def create(self, object_type: str, parent: str, attrs: dict) -> str:
        return "h-1"

    def config(self, handle: str, attrs: dict) -> None:
        self.calls.append(("config", handle, attrs))

    def get_attr(self, handle: str, attr: str) -> str:
        return {"State": "COMPLETED", "Status": "OK",
                "FrameCount": "5"}.get(attr, "v")

    def command_attr(self, handle: str, attr: str) -> str:
        return self.get_attr(handle, attr)

    def result_attr(self, handle: str, attr: str) -> str:
        return self.get_attr(handle, attr)

    def delete(self, handle: str) -> None:
        self.calls.append(("delete", handle))

    def apply(self) -> None:
        self.calls.append(("apply",))

    def perform(self, command: str, attrs: dict) -> str:
        return "cmd-1"

    def subscribe(self, parent: str, config_type: str, result_type: str,
                  attrs: list[str], interval: float) -> str:
        return "ds-1"

    def result_handles(self, dataset: str) -> list[str]:
        return ["r-1", "r-2"]


def test_connect_and_disconnect_with_stub(monkeypatch):
    monkeypatch.setattr(runtime, "new_backend", lambda: _StubBackend())
    result = server.stc_api_connect("10.1.1.1")
    assert result["ok"] is True
    assert result["version"] == "stub"
    assert runtime.BACKEND is not None
    result = server.stc_api_disconnect()
    assert result["ok"] is True
    assert runtime.BACKEND is None


def test_object_model_tools_with_stub(monkeypatch):
    stub = _StubBackend()
    monkeypatch.setattr(runtime, "BACKEND", stub)
    assert server.stc_api_create("StreamBlock", parent="hPort")["handle"] == "h-1"
    assert server.stc_api_config("h-1", {"FixedFrameLength": 128})["ok"] is True
    assert server.stc_api_get("h-1", ["Name"])["attrs"] == {"Name": "v"}
    assert server.stc_api_apply()["applied"] is True
    assert server.stc_api_delete("h-1")["deleted"] is True


def test_perform_waits_for_completion(monkeypatch):
    monkeypatch.setattr(runtime, "BACKEND", _StubBackend())
    result = server.stc_api_perform("GeneratorStart", attrs={})
    assert result["ok"] is True
    assert result["handle"] == "cmd-1"
    assert result["state"] == "COMPLETED"
    assert result["completion"] == "completed"


class _StateBackend(_StubBackend):
    """Stub whose command state can be failed/running/unreadable."""

    def __init__(self, state: str = "FAILED", raise_on_state: bool = False):
        super().__init__()
        self.state = state
        self.raise_on_state = raise_on_state

    def get_attr(self, handle: str, attr: str) -> str:
        if attr == "State":
            if self.raise_on_state:
                raise MCPError("E_API_READ_ERROR", "boom")
            return self.state
        return super().get_attr(handle, attr)


def test_perform_failed_state_is_not_success(monkeypatch):
    monkeypatch.setattr(runtime, "BACKEND", _StateBackend("FAILED"))
    result = server.stc_api_perform("GeneratorStart", attrs={})
    assert result["ok"] is False
    assert result["error"]["code"] == "E_CMD_FAILED"


def test_perform_timeout_is_not_success(monkeypatch):
    monkeypatch.setattr(runtime, "BACKEND", _StateBackend("RUNNING"))
    monkeypatch.setattr(runtime, "WAIT_TIMEOUT_SEC", 0.05)
    result = server.stc_api_perform("GeneratorStart", attrs={})
    assert result["ok"] is False
    assert result["error"]["code"] == "E_CMD_TIMEOUT"


def test_perform_unknown_state_is_not_success(monkeypatch):
    monkeypatch.setattr(runtime, "BACKEND", _StateBackend(raise_on_state=True))
    result = server.stc_api_perform("GeneratorStart", attrs={})
    assert result["ok"] is False
    assert result["error"]["code"] == "E_CMD_STATE_UNKNOWN"


def test_results_pagination_with_stub(monkeypatch):
    class _Many(_StubBackend):
        def result_handles(self, dataset: str) -> list[str]:
            return [f"r-{index}" for index in range(1, 6)]

    monkeypatch.setattr(runtime, "BACKEND", _Many())
    page = server.stc_api_results("ds-1", ["FrameCount"], limit=2, offset=2)
    assert page["total"] == 5 and page["count"] == 2
    assert page["truncated"] is True and page["next_offset"] == 4
    assert [row["handle"] for row in page["rows"]] == ["r-3", "r-4"]
    last = server.stc_api_results("ds-1", limit=2, offset=4)
    assert last["truncated"] is False and last["next_offset"] is None


def test_describe_reports_required_capability(monkeypatch):
    monkeypatch.setattr(runtime, "BACKEND", None)
    monkeypatch.setattr(gate, "load_verified", lambda *args, **kwargs: {"objects"})
    info = server.stc_api_describe("StreamBlock")
    assert info["required_op"] == "objects"
    assert info["executable"] is True
    assert "objects" in info["verified_ops"]
    command = server.stc_api_describe("GeneratorStart")
    assert command["required_op"] == "commands"
    assert command["executable"] is False


def test_subscribe_and_results_with_stub(monkeypatch):
    monkeypatch.setattr(runtime, "BACKEND", _StubBackend())
    result = server.stc_api_subscribe("h-1", "StreamBlock",
                                      "RxStreamSummaryResults", ["FrameCount"])
    assert result["dataset"] == "ds-1"
    result = server.stc_api_results("ds-1", ["FrameCount"], limit=1)
    assert result["count"] == 1
    assert result["rows"][0]["attrs"]["FrameCount"] == "5"

