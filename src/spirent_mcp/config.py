"""Runtime configuration: environment > JSON file > built-in defaults.

Environment variables (each overrides the JSON file):
  STC_BACKEND, STC_TCLSH, STC_TCL_LIB_DIR, STC_OUTPUT_DIR, STC_DEVICE,
  STC_PORT_ALLOWLIST (comma separated)

The default file is ./config.json and is ignored when absent; an explicitly
passed path must exist. Invalid JSON, unknown keys or wrong value types raise
MCPError("E_CONFIG_INVALID", ..., stage="config").

Module-level CONFIG is kept for backward compatibility (CONFIG = load_config()).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .core.errors import MCPError

DEFAULT_CONFIG_FILE = "config.json"

REPO_ROOT = Path(__file__).resolve().parents[2]


def repo_root() -> Path:
    """Return the repository root that contains ``pyproject.toml``."""
    return REPO_ROOT


def verification_path(name: str) -> Path:
    """Return an evidence-file path under the repository ``output/`` directory."""
    return REPO_ROOT / "output" / name


_DEFAULTS: dict[str, Any] = {
    "backend": "fake",
    "tclsh": (
        r"D:\Program Files\Spirent Communications\Spirent TestCenter 5.18"
        r"\Spirent TestCenter Application\Tcl\bin\tclsh86.exe"
    ),
    "tcl_lib_dir": (
        r"D:\Program Files\Spirent Communications\Spirent TestCenter 5.18"
        r"\Spirent TestCenter Application"
    ),
    "output_dir": "output",
    "chassis": "10.132.238.189",
    "port_allowlist": [],
}

_ENV_VARS: dict[str, str] = {
    "backend": "STC_BACKEND",
    "tclsh": "STC_TCLSH",
    "tcl_lib_dir": "STC_TCL_LIB_DIR",
    "output_dir": "STC_OUTPUT_DIR",
    "chassis": "STC_DEVICE",
    "port_allowlist": "STC_PORT_ALLOWLIST",
}


@dataclass
class Config:
    backend: str = _DEFAULTS["backend"]
    tclsh: str = _DEFAULTS["tclsh"]
    tcl_lib_dir: str = _DEFAULTS["tcl_lib_dir"]
    output_dir: Path = Path(_DEFAULTS["output_dir"])
    chassis: str = _DEFAULTS["chassis"]
    port_allowlist: list[str] = field(default_factory=list)


def _config_error(message: str, path: Path | None = None,
                  obj: str | None = None) -> MCPError:
    return MCPError("E_CONFIG_INVALID", message, stage="config",
                    object=obj if obj is not None else (str(path) if path else None))


def _check_backend(value: str, path: Path | None, source: str) -> str:
    backend = value.strip().lower()
    if backend not in ("fake", "native"):
        raise _config_error(
            f"backend must be 'fake' or 'native' ({source}): {value!r}",
            path, "backend")
    return backend


def _validate(data: dict[str, Any], path: Path) -> dict[str, Any]:
    """Type-check file values and normalise them into Config field values."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key == "port_allowlist":
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                raise _config_error(
                    f"port_allowlist must be a list of strings in {path}",
                    path, key)
            out[key] = [x.strip() for x in value if x.strip()]
        elif key == "output_dir":
            if not isinstance(value, str) or not value.strip():
                raise _config_error(
                    f"output_dir must be a non-empty string in {path}", path, key)
            out[key] = Path(value)
        elif not isinstance(value, str):
            raise _config_error(f"{key} must be a string in {path}", path, key)
        elif key == "backend":
            out[key] = _check_backend(value, path, f"config file {path}")
        else:
            out[key] = value
    return out


def _read_file(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise _config_error(f"cannot read config file {path}: {exc}", path) from exc
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise _config_error(f"invalid JSON in {path}: {exc}", path) from exc
    if not isinstance(data, dict):
        raise _config_error(f"config root must be a JSON object: {path}", path)
    unknown = sorted(set(data) - set(_DEFAULTS))
    if unknown:
        raise _config_error(f"unknown config keys {unknown} in {path}", path,
                            ",".join(unknown))
    return _validate(data, path)


def _from_env() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, var in _ENV_VARS.items():
        raw = os.environ.get(var)
        if raw is None:
            continue
        value = raw.strip()
        if not value:  # blank/whitespace environment values are ignored
            continue
        if key == "port_allowlist":
            out[key] = [x.strip() for x in value.split(",") if x.strip()]
        elif key == "output_dir":
            out[key] = Path(value)
        elif key == "backend":
            out[key] = _check_backend(value, None, f"environment variable {var}")
        else:
            out[key] = value
    return out


def _installed_tcl_defaults() -> dict[str, str]:
    """Return paths from the Windows TestCenter 5.18 installer registration."""
    try:
        import winreg
    except ImportError:
        return {}

    key_path = r"SOFTWARE\Spirent Communications\Spirent TestCenter x64\5.18"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as key:
            target, value_type = winreg.QueryValueEx(key, "TARGETDIR")
        if value_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not target.strip():
            return {}
        application = Path(os.path.expandvars(target)) / "Spirent TestCenter Application"
        tclsh = application / "Tcl" / "bin" / "tclsh86.exe"
        if (application.is_absolute() and tclsh.is_file()
                and (application / "pkgIndex.tcl").is_file()
                and (application / "SpirentTestCenter.tcl").is_file()):
            return {"tclsh": str(tclsh), "tcl_lib_dir": str(application)}
    except OSError:
        return {}
    return {}


def load_config(path: str | Path | None = None) -> Config:
    """Build a Config from environment over JSON file over defaults."""
    values: dict[str, Any] = {
        "backend": _DEFAULTS["backend"],
        "tclsh": _DEFAULTS["tclsh"],
        "tcl_lib_dir": _DEFAULTS["tcl_lib_dir"],
        "output_dir": Path(_DEFAULTS["output_dir"]),
        "chassis": _DEFAULTS["chassis"],
        "port_allowlist": [],
    }
    explicit = path is not None
    cfg_path = Path(path) if explicit else Path(DEFAULT_CONFIG_FILE)
    overrides = {}
    if cfg_path.is_file():
        overrides = _read_file(cfg_path)
    elif explicit and cfg_path.exists():
        raise _config_error(f"config path is not a file: {cfg_path}", cfg_path)
    elif explicit:
        raise _config_error(f"config file not found: {cfg_path}", cfg_path)
    overrides.update(_from_env())
    if (overrides.get("backend", values["backend"]) == "native"
            and ("tclsh" not in overrides or "tcl_lib_dir" not in overrides)):
        values.update(_installed_tcl_defaults())
    values.update(overrides)
    return Config(**values)


CONFIG = load_config()
