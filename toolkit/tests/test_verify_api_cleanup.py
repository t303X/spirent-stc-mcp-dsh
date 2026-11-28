"""The first live verification may release only after observed STOPPED."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("stop_error, stopped", [(True, False), (False, False), (False, True)])
def test_verify_api_keeps_unconfirmed_resources(monkeypatch, tmp_path, stop_error, stopped):
    script = Path(__file__).resolve().parents[1] / "scripts" / "verify_api.py"
    spec = importlib.util.spec_from_file_location("verify_api_script", script)
    verify_api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verify_api)
    commands = []
    started = False
    catalog = tmp_path / "catalog.json"
    catalog.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(verify_api, "load_catalog", lambda: SimpleNamespace(
        path=catalog, data={}, entry=lambda name, kind: name,
        resolve_attrs=lambda entry, values: values,
    ))

    def perform(command, attrs):
        nonlocal started
        commands.append(command)
        if command == "GeneratorStart":
            started = True
        if command == "GeneratorStop" and stop_error:
            raise OSError("pipe lost during GeneratorStop")
        return command

    def wait_state(backend, generator, target, timeout):
        assert started
        return "STOPPED" if target == "STOPPED" and stopped else "RUNNING"

    monkeypatch.setattr(verify_api, "ApiBackend", lambda *args, **kwargs: SimpleNamespace(
        connect=lambda chassis: {"version": "5.18"},
        create=lambda kind, parent, attrs: kind + "1",
        perform=perform, config=lambda *args: None, apply=lambda: None,
        subscribe=lambda *args: "dataset1", result_handles=lambda *args: ["result1"],
        get_attr=lambda handle, attr: "1" if attr == "FrameCount" else "generator1",
        delete=lambda handle: commands.append("delete"),
        disconnect=lambda: commands.append("disconnect"),
    ))
    monkeypatch.setattr(verify_api, "_wait_state", wait_state)
    monkeypatch.setattr(verify_api.time, "sleep", lambda seconds: None)
    path = tmp_path / "verification.json"
    monkeypatch.setattr(verify_api.gate, "verification_path", lambda: path)

    assert verify_api.main(["--chassis", "192.0.2.10"]) == (0 if stopped else 1)
    assert "GeneratorStop" in commands
    assert all((command in commands) == stopped
               for command in ["DetachPorts", "delete", "disconnect"])
    evidence = json.loads(path.read_text(encoding="utf-8"))
    assert evidence["status"] == ("passed" if stopped else "failed")
    if not stopped:
        assert "generator1" in evidence["ops"]["cleanup"]["errors"][0]
    if stop_error:
        stop = evidence["ops"]["commands"]["evidence"]["generator_stop"]
        assert "pipe lost" in stop["error"]
