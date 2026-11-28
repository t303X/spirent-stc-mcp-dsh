"""Test native Tcl path discovery with an offline Windows registry stub."""
from __future__ import annotations

import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

from spirent_mcp.config import Config, load_config


def test_registered_testcenter_is_only_a_native_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("STC_BACKEND", "STC_TCLSH", "STC_TCL_LIB_DIR"):
        monkeypatch.delenv(name, raising=False)
    installation = tmp_path / "TestCenter 5.18"
    app = installation / "Spirent TestCenter Application"
    tclsh = app / "Tcl" / "bin" / "tclsh86.exe"
    tclsh.parent.mkdir(parents=True)
    for file in (tclsh, app / "pkgIndex.tcl", app / "SpirentTestCenter.tcl"):
        file.touch()
    registry = SimpleNamespace(
        HKEY_LOCAL_MACHINE=1, KEY_READ=2, KEY_WOW64_32KEY=4, REG_SZ=1, REG_EXPAND_SZ=2,
        OpenKey=Mock(return_value=nullcontext("registry key")),
        QueryValueEx=Mock(return_value=(str(installation), 2)),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)

    fake = load_config()
    assert fake.backend == "fake"
    assert fake.tclsh == Config().tclsh
    registry.OpenKey.assert_not_called()

    monkeypatch.setenv("STC_BACKEND", "native")
    native = load_config()
    assert native.tclsh == str(tclsh)
    assert native.tcl_lib_dir == str(app)
    registry.OpenKey.assert_called_once_with(
        1, r"SOFTWARE\Spirent Communications\Spirent TestCenter x64\5.18", 0, 2 | 4)
    registry.QueryValueEx.assert_called_once_with("registry key", "TARGETDIR")

    (app / "SpirentTestCenter.tcl").unlink()
    fallback = load_config()
    assert fallback.tclsh == Config().tclsh
    assert fallback.tcl_lib_dir == Config().tcl_lib_dir

    (app / "SpirentTestCenter.tcl").touch()
    settings = tmp_path / "config.json"
    settings.write_text('{"tclsh":"json-tcl"}', encoding="utf-8")
    partial = load_config()
    assert partial.tclsh == "json-tcl"
    assert partial.tcl_lib_dir == str(app)
    settings.write_text('{"tcl_lib_dir":"override-lib","tclsh":"json-tcl"}', encoding="utf-8")
    assert load_config().tclsh == "json-tcl"
    monkeypatch.setenv("STC_TCLSH", "env-tcl")
    overridden = load_config()
    assert overridden.tclsh == "env-tcl"
    assert overridden.tcl_lib_dir == "override-lib"
