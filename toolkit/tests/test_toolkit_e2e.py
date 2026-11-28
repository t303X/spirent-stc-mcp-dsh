"""Fake-bridge end-to-end for the generic toolkit (no chassis, no tclsh).

The chain mirrors a real session: connect -> create -> config -> apply ->
perform -> subscribe -> results -> get -> delete -> disconnect.  A stub bridge
answers the Tcl scripts so the whole tool surface runs through ApiBackend.
"""
from __future__ import annotations

import pytest
from stc_toolkit import backend, runtime, tools_object


class _StubBridge:
    """Minimal TclBridge stand-in that answers by script shape."""

    def __init__(self, *args, **kwargs) -> None:
        self.started = False
        self.closed = False
        self.scripts: list[str] = []

    def start(self) -> None:
        self.started = True

    def close(self) -> None:
        self.closed = True

    def kill(self) -> None:
        self.closed = True

    def eval(self, script: str, *args, **kwargs) -> str:
        self.scripts.append(script)
        if "stc::get system1 -version" in script:
            return "5.18.0296.0000"
        if "stc::create" in script:
            return "sb-1"
        if "stc::subscribe" in script:
            return "ds-1"
        if "-ResultHandleList" in script:
            return "rh-1 rh-2"
        if "-State" in script or "-Status" in script:
            return "COMPLETED"
        if "stc::get" in script:
            return "42"
        return "OK"


@pytest.fixture()
def stub_session(monkeypatch, tmp_path):
    """Patch the runtime factory with an ApiBackend over the stub bridge."""
    made: list[_StubBridge] = []

    def factory(*args, **kwargs):
        bridge = _StubBridge(*args, **kwargs)
        made.append(bridge)
        return bridge

    def new_backend():
        return backend.ApiBackend(
            "tclsh", "lib",
            verification_file=tmp_path / "api_verification.json",
            bridge_factory=factory, enforce_gate=False)

    monkeypatch.setattr(runtime, "new_backend", new_backend)
    monkeypatch.setattr(runtime, "BACKEND", None)
    monkeypatch.setattr(runtime, "audit", lambda *args, **kwargs: None)
    yield made
    monkeypatch.setattr(runtime, "BACKEND", None)


def test_toolkit_fake_bridge_round_trip(stub_session) -> None:
    connected = tools_object.stc_api_connect("127.0.0.1")
    assert connected["ok"] is True
    assert connected["version"] == "5.18.0296.0000"

    created = tools_object.stc_api_create(
        "StreamBlock", parent="hProject", attrs={"FixedFrameLength": 128})
    assert created["ok"] is True
    assert created["handle"] == "sb-1"

    configured = tools_object.stc_api_config(
        "sb-1", {"FixedFrameLength": 512}, object_type="StreamBlock")
    assert configured["ok"] is True

    assert tools_object.stc_api_apply()["applied"] is True

    started = tools_object.stc_api_perform(
        "GeneratorStart", attrs={"GeneratorList": ["hGenerator"]})
    assert started["ok"] is True
    assert started["state"] == "COMPLETED"

    subscribed = tools_object.stc_api_subscribe(
        "hProject", "Analyzer", "AnalyzerPortResults", ["TotalFrameCount"])
    assert subscribed["ok"] is True
    assert subscribed["dataset"] == "ds-1"

    results = tools_object.stc_api_results(
        "ds-1", attrs=["TotalFrameCount"], limit=5)
    assert results["ok"] is True
    assert results["count"] == 2
    assert results["rows"][0]["attrs"]["TotalFrameCount"] == "42"

    read = tools_object.stc_api_get("sb-1", ["FixedFrameLength"])
    assert read["attrs"]["FixedFrameLength"] == "42"

    assert tools_object.stc_api_delete("sb-1")["deleted"] is True
    assert tools_object.stc_api_disconnect()["disconnected"] is True
    assert stub_session and stub_session[0].closed is True


def test_toolkit_requires_connect_before_objects(stub_session) -> None:
    result = tools_object.stc_api_create("StreamBlock", parent="hProject",
                                         attrs={"FixedFrameLength": 128})
    assert result["ok"] is False
    assert result["error"]["code"] == "E_API_NOT_CONNECTED"
