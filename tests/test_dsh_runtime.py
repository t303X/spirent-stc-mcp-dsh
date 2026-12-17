"""Check desktop discovery and version detection using disposable application layouts."""
import json
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dsh_runtime as dsh  # noqa: E402


def _desktop(folder, *, packed, missing=()):
    exe = folder / dsh.APP
    exe.touch()
    resources = folder / "resources"
    resources.mkdir()
    files = {"package.json": b'{"name":"@deepseek-ai/dsh-desktop","version":"1.2.3-rc.1"}'}
    for name in dsh.REQUIRED_MODULES:
        base = f"dsh/node_modules/@deepseek-ai/{name}/"
        files[base + "package.json"] = json.dumps({
            "name": "@deepseek-ai/" + name, "main": "./lib/index.js",
            "version": "1.2.2-beta.4" if name == "dsh-app-boot" else "1.2.2",
        }).encode()
        if name not in missing:
            files[base + "lib/index.js"] = b"export {}"
    if packed:
        index = {}
        data = bytearray()
        for path, value in files.items():
            node = index
            for key in path.split("/"):
                node = node.setdefault("files", {}).setdefault(key, {})
            node.update(size=len(value), offset=str(len(data)))
            data.extend(value)
        raw = json.dumps(index).encode()
        padded = raw + b"\0" * (-len(raw) % 4)
        header = struct.pack("<4I", 4, len(padded) + 8, len(padded) + 4, len(raw))
        (resources / "app.asar").write_bytes(header + padded + data)
    else:
        for path, value in files.items():
            file = resources / "app" / path
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_bytes(value)
    return exe


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(dsh.sys, "platform", "win32")
    monkeypatch.setattr(dsh.platform, "machine", lambda: "AMD64")
    profile = tmp_path / "新 目录"
    profile.mkdir()
    (tmp_path / "pyproject.toml").touch()
    (profile / "cordis.yml").touch()
    return tmp_path, profile


def test_discovery_prefers_explicit_paths_and_rejects_bad_overrides(tmp_path, monkeypatch):
    local = tmp_path / "Programs" / "DeepSeek Harness" / dsh.APP
    local.parent.mkdir(parents=True)
    local.touch()
    monkeypatch.setattr(dsh, "_registered_paths", lambda: iter(()))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("DSH_EXE", raising=False)
    assert dsh.desktop_executable() == local
    custom = tmp_path / dsh.APP
    custom.touch()
    monkeypatch.setenv("DSH_EXE", str(custom))
    assert dsh.desktop_executable() == custom
    assert dsh.desktop_executable(local) == local
    with pytest.raises(ValueError, match="--dsh-exe"):
        dsh.desktop_executable(tmp_path / "missing.exe")


@pytest.mark.parametrize("packed", [True, False])
def test_version_matches_plugin_host_even_if_desktop_differs(project, packed):
    root, profile = project
    exe = _desktop(root, packed=packed)
    info = dsh.preflight(root, profile, exe)
    assert info["version"] == "1.2.3-rc.1"
    assert info["runtime_version"] == "1.2.2-beta.4"
    assert "dsh-mcp-client" in info["modules"]
    assert info["missing"] == []
    assert [p.name for p in profile.iterdir()] == ["cordis.yml"]


def test_detect_missing_entry_before_installing(project):
    root, profile = project
    exe = _desktop(root, packed=True, missing={"dsh-tool-ask-user", "dsh-mcp-client"})
    assert dsh.inspect_desktop(exe)["missing"] == ["dsh-mcp-client", "dsh-tool-ask-user"]
    with pytest.raises(ValueError, match=r"1\.2\.3-rc\.1.*dsh-mcp-client.*dsh-tool-ask-user"):
        dsh.preflight(root, profile, exe)


def test_incomplete_installation(tmp_path):
    exe = _desktop(tmp_path, packed=True)
    (tmp_path / "resources/app.asar").write_bytes(b"partial")
    with pytest.raises(ValueError, match="应用清单"):
        dsh.inspect_desktop(exe)


def test_readonly_profile(project, monkeypatch):
    root, profile = project
    create_file = dsh.tempfile.TemporaryFile

    def readonly(*, dir):
        if dir == profile:
            raise PermissionError
        return create_file(dir=dir)

    monkeypatch.setattr(dsh.tempfile, "TemporaryFile", readonly)
    with pytest.raises(ValueError, match="目录不可写"):
        dsh.preflight(root, profile)


def test_preflight_environment_failures(project, monkeypatch):
    root, profile = project
    exe = _desktop(root, packed=False)
    with pytest.raises(ValueError, match="cordis.yml"):
        dsh.preflight(root, root / "missing", exe)
    monkeypatch.setattr(dsh.sys, "maxsize", 2**31 - 1)
    with pytest.raises(ValueError, match="Python"):
        dsh.preflight(root, profile, exe)
    monkeypatch.setattr(dsh.platform, "machine", lambda: "arm64")
    with pytest.raises(ValueError, match="Windows x64"):
        dsh.preflight(root, profile, exe)
