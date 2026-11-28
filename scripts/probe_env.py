#!/usr/bin/env python3
"""Offline environment self-check for TestCenter 5.18 and this repository.

The probe never talks to a chassis: it only loads ``SpirentTestCenter`` in a
local ``tclsh`` and calls ``stc::help``.  It is read-only apart from the JSON
report written under ``<cwd>/output`` unless ``--json`` is used.

Usage::

    python scripts/probe_env.py
    python scripts/probe_env.py --json
    python scripts/probe_env.py --tclsh ... --lib-dir ... --out output/report.json

Exit codes: 0 when every critical check passes, 2 otherwise.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import importlib.metadata
import io
import json
import math
import os
import platform
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_LIB_DIR = Path(
    r"D:\Program Files\Spirent Communications\Spirent TestCenter 5.18"
    r"\Spirent TestCenter Application"
)
DEFAULT_TCLSH_RELATIVE = Path("Tcl") / "bin" / "tclsh86.exe"
DEFAULT_TIMEOUT = 30.0

# Checks whose failure makes the probe fail.  The MCP import is reported as a
# warning, not an error: the rest of the repository can be used without it.
CRITICAL_CHECKS = (
    "python",
    "tclsh",
    "tclsh_executable",
    "lib_dir",
    "stcl_dll",
    "tcl_package_files",
    "tcl_probe",
    "tcl_package",
    "config_types",
    "commands",
    "help_streamblock",
)
# Failed checks that are informational only.
WARNING_CHECKS = {"mcp"}

TCL_FIELDS = (
    "patchlevel",
    "package",
    "config_types",
    "commands",
    "help_streamblock_len",
)

# The script is fed to tclsh on stdin; no temporary file is created.  The
# library directory is passed through the environment so paths with spaces or
# braces cannot be mangled by Tcl quoting.
TCL_PROBE_SCRIPT = r"""
fconfigure stdin  -encoding utf-8
fconfigure stdout -encoding utf-8
fconfigure stderr -encoding utf-8
set lib_dir [string trim $::env(STC_PROBE_LIB_DIR)]
if {[lsearch -exact $auto_path $lib_dir] < 0} {
    lappend auto_path $lib_dir
}
puts "TCL=[info patchlevel]"
if {[catch {package require SpirentTestCenter} err]} {
    puts "PKG_ERR=[string map [list "\n" " " "\r" " "] $err]"
    exit 0
}
puts "PKG=[package provide SpirentTestCenter]"
puts "CONFIG_TYPES=[llength [stc::help list configTypes]]"
puts "COMMANDS=[llength [stc::help list commands]]"
puts "HELP_STREAMS=[string length [stc::help StreamBlock]]"
"""


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def utc_now() -> str:
    """Return a UTC ISO-8601 timestamp ending in ``Z``."""
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_tcl_output(text: str) -> dict[str, Any]:
    """Parse the ``KEY=value`` lines printed by the Tcl probe.

    Missing numeric fields become ``None``; noise lines are ignored.  A
    ``PKG_ERR=`` line is recognised but intentionally leaves ``package`` as
    ``None``.  Raises ``ValueError`` only when no probe field is present.
    """
    result: dict[str, Any] = {field: None for field in TCL_FIELDS}
    found = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key == "TCL":
            found = True
            result["patchlevel"] = value or None
        elif key == "PKG":
            found = True
            result["package"] = value or None
        elif key == "PKG_ERR":
            found = True
        elif key == "CONFIG_TYPES":
            found = True
            result["config_types"] = _parse_int(value)
        elif key == "COMMANDS":
            found = True
            result["commands"] = _parse_int(value)
        elif key == "HELP_STREAMS":
            found = True
            result["help_streamblock_len"] = _parse_int(value)
    if not found:
        raise ValueError("no TCL=/PKG=/CONFIG_TYPES= fields in Tcl output")
    return result


def _parse_int(value: str) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _normalize_tcl(tcl_data: Mapping[str, Any] | None) -> dict[str, Any]:
    data = tcl_data if isinstance(tcl_data, Mapping) else {}
    normalized: dict[str, Any] = {}
    for field in TCL_FIELDS:
        value = data.get(field)
        if field in ("config_types", "commands", "help_streamblock_len"):
            normalized[field] = (
                value
                if isinstance(value, int) and not isinstance(value, bool)
                else None
            )
        else:
            normalized[field] = (
                value if isinstance(value, str) and value else None
            )
    return normalized


def _normalize_checks(checks: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for check in checks or []:
        if not isinstance(check, Mapping):
            continue
        normalized.append(
            {
                "name": str(check.get("name", "")),
                "ok": check.get("ok") is True,
                "detail": str(check.get("detail", "")),
            }
        )
    return normalized


def build_result(
    checks: Sequence[Mapping[str, Any]] | None,
    tcl_data: Mapping[str, Any] | None,
    python_data: Mapping[str, Any] | None,
    mcp_data: Mapping[str, Any] | None,
    paths: Mapping[str, Any] | None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble the public result dictionary.

    ``checks`` is authoritative when a check is present.  Missing critical
    checks fall back to the corresponding data/path flag so the function stays
    useful in isolation.  No filesystem access or subprocess is performed.
    """
    checks_out = _normalize_checks(checks)
    by_name = {check["name"]: check for check in checks_out}
    tcl = _normalize_tcl(tcl_data)
    python_out = dict(python_data) if isinstance(python_data, Mapping) else {}
    mcp_out = dict(mcp_data) if isinstance(mcp_data, Mapping) else {}
    paths = paths if isinstance(paths, Mapping) else {}

    def state(name: str, fallback: bool = False) -> bool:
        check = by_name.get(name)
        if check is not None:
            return check["ok"] is True
        return fallback is True

    errors: list[str] = []
    for check in checks_out:
        if check["ok"] or check["name"] in WARNING_CHECKS:
            continue
        errors.append(f"{check['name']}: {check['detail']}")
    missing = [name for name in CRITICAL_CHECKS if name not in by_name]
    ok = (
        not errors
        and not missing
        and all(by_name[name]["ok"] is True for name in CRITICAL_CHECKS)
    )

    return {
        "ok": ok,
        "generated_at": generated_at or utc_now(),
        "python": python_out,
        "mcp": mcp_out,
        "tclsh": {
            "path": str(paths.get("tclsh", "")),
            "exists": state("tclsh", bool(paths.get("tclsh_exists", False))),
            "executable": state(
                "tclsh_executable", bool(paths.get("tclsh_executable", False))
            ),
        },
        "lib_dir": {
            "path": str(paths.get("lib_dir", "")),
            "exists": state("lib_dir", bool(paths.get("lib_dir_exists", False))),
            "has_stcl_dll": state(
                "stcl_dll", bool(paths.get("has_stcl_dll", False))
            ),
            "has_package_file": state(
                "tcl_package_files", bool(paths.get("has_package_file", False))
            ),
        },
        "tcl": tcl,
        "checks": checks_out,
        "errors": errors,
    }


def _resolve_path(path: str | os.PathLike[str], base: Path | None = None) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = (base or Path.cwd()) / candidate
    try:
        return candidate.resolve(strict=False)
    except (OSError, RuntimeError):
        return candidate.absolute()


def _same_or_within(child: Path, parent: Path) -> bool:
    if child == parent:
        return True
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        pass
    if os.name == "nt":
        child_key = os.path.normcase(str(child))
        parent_key = os.path.normcase(str(parent)).rstrip("\\/")
        return child_key == parent_key or child_key.startswith(parent_key + os.sep)
    return False


def validate_out_path(path: str | os.PathLike[str], cwd: str | os.PathLike[str]) -> Path:
    """Resolve ``path`` and require it to be a file under ``<cwd>/output``.

    The returned path is absolute and symlink-resolved.  Raises ``ValueError``
    for anything outside that directory; no directory is created here.
    """
    raw = os.fspath(path)
    if not str(raw).strip():
        raise ValueError("--out must not be empty")
    if str(raw).endswith(("/", "\\")):
        raise ValueError(f"--out looks like a directory: {raw}")
    base = _resolve_path(cwd)
    output_root = _resolve_path(base / "output")
    if output_root.is_symlink():
        raise ValueError(f"output root must not be a symlink: {output_root}")
    resolved = _resolve_path(path, base)
    if resolved == output_root or not _same_or_within(resolved, output_root):
        raise ValueError(
            f"--out must resolve under {output_root}, got {resolved}"
        )
    if resolved.is_dir():
        raise ValueError(f"--out is an existing directory: {resolved}")
    return resolved


# ---------------------------------------------------------------------------
# Environment collection
# ---------------------------------------------------------------------------


def collect_python() -> dict[str, Any]:
    bits = struct.calcsize("P") * 8
    return {
        "version": platform.python_version(),
        "bits": bits,
        "is_64bit": bits == 64,
        "executable": sys.executable,
    }


def collect_mcp() -> dict[str, Any]:
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            importlib.import_module("mcp")
    except Exception as exc:  # pragma: no cover - depends on the installation
        return {
            "importable": False,
            "version": None,
            "error": f"{type(exc).__name__}: {exc}",
        }
    version: str | None = None
    error: str | None = None
    try:
        version = importlib.metadata.version("mcp")
    except Exception as exc:  # pragma: no cover - metadata may be absent
        error = f"{type(exc).__name__}: {exc}"
    return {"importable": True, "version": version, "error": error}


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def collect_path_checks(
    tclsh: Path, lib_dir: Path
) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    tclsh_exists = tclsh.is_file()
    tclsh_executable = bool(tclsh_exists and os.access(tclsh, os.X_OK))
    lib_exists = lib_dir.is_dir()
    has_stcl = bool(lib_exists and (lib_dir / "sTcl.dll").is_file())
    package_files = [
        name
        for name in ("SpirentTestCenter.tcl", "pkgIndex.tcl")
        if lib_exists and (lib_dir / name).is_file()
    ]
    checks = [
        _check("tclsh", tclsh_exists, str(tclsh)),
        _check(
            "tclsh_executable",
            tclsh_executable,
            "executable" if tclsh_executable else "not executable",
        ),
        _check("lib_dir", lib_exists, str(lib_dir)),
        _check(
            "stcl_dll",
            has_stcl,
            "sTcl.dll found" if has_stcl else "sTcl.dll missing",
        ),
        _check(
            "tcl_package_files",
            bool(package_files),
            ", ".join(package_files) if package_files else
            "SpirentTestCenter.tcl/pkgIndex.tcl missing",
        ),
    ]
    flags = {
        "tclsh_exists": tclsh_exists,
        "tclsh_executable": tclsh_executable,
        "lib_dir_exists": lib_exists,
        "has_stcl_dll": has_stcl,
        "has_package_file": bool(package_files),
    }
    return checks, flags


def _package_error(text: str) -> str | None:
    for line in text.splitlines():
        if line.strip().startswith("PKG_ERR="):
            return line.strip().split("=", 1)[1][:300]
    return None


def _first_error_line(stderr: str) -> str:
    for line in stderr.splitlines():
        if line.strip():
            return line.strip()[:300]
    return ""


def run_tcl_probe(
    tclsh: Path, lib_dir: Path, timeout: float
) -> tuple[dict[str, Any] | None, dict[str, Any], str | None]:
    """Run the Tcl probe and return ``(tcl_data, probe_check, pkg_error)``.

    Timeouts, launch failures, nonzero exits and unparsable output are turned
    into a failed check; this function never raises for them.
    """
    env = os.environ.copy()
    env["STC_PROBE_LIB_DIR"] = str(lib_dir)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [str(tclsh)],
            input=TCL_PROBE_SCRIPT,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return None, _check(
            "tcl_probe", False, f"timed out after {timeout:g}s"
        ), None
    except (OSError, subprocess.SubprocessError) as exc:
        return None, _check(
            "tcl_probe", False, f"cannot start tclsh: {exc}"
        ), None

    elapsed = time.monotonic() - started
    pkg_error = _package_error(proc.stdout)
    parsed: dict[str, Any] | None = None
    parse_error: str | None = None
    try:
        parsed = parse_tcl_output(proc.stdout)
    except ValueError as exc:
        parse_error = str(exc)

    if proc.returncode != 0:
        detail = f"exit code {proc.returncode}"
        err_line = _first_error_line(proc.stderr)
        if err_line:
            detail += f": {err_line}"
        return parsed, _check("tcl_probe", False, detail), pkg_error
    if parsed is None:
        return None, _check(
            "tcl_probe", False, f"cannot parse output: {parse_error}"
        ), pkg_error
    if parsed["patchlevel"] is None:
        return parsed, _check("tcl_probe", False, "TCL= line missing"), pkg_error
    return parsed, _check(
        "tcl_probe", True, f"completed in {elapsed:.2f}s"
    ), pkg_error


def _tcl_dependent_checks(
    tcl_data: Mapping[str, Any] | None,
    tcl_probe_check: Mapping[str, Any] | None,
    stdout_pkg_error: str | None = None,
) -> list[dict[str, Any]]:
    data = tcl_data or {}
    package = data.get("package")
    config_types = data.get("config_types")
    commands = data.get("commands")
    help_len = data.get("help_streamblock_len")

    if isinstance(package, str) and package:
        package_detail = f"SpirentTestCenter {package}"
    elif stdout_pkg_error:
        package_detail = f"package require failed: {stdout_pkg_error}"
    else:
        package_detail = "package not loaded"
        if tcl_probe_check is not None and not tcl_probe_check.get("ok"):
            package_detail = f"package not loaded ({tcl_probe_check.get('detail')})"

    return [
        _check("tcl_package", isinstance(package, str) and bool(package), package_detail),
        _check(
            "config_types",
            _positive_int(config_types),
            str(config_types) if config_types is not None else "not available",
        ),
        _check(
            "commands",
            _positive_int(commands),
            str(commands) if commands is not None else "not available",
        ),
        _check(
            "help_streamblock",
            isinstance(help_len, int) and not isinstance(help_len, bool) and help_len > 0,
            f"{help_len} chars" if help_len is not None else "not available",
        ),
    ]


def collect_checks(
    python_data: Mapping[str, Any], mcp_data: Mapping[str, Any],
    path_checks: Sequence[Mapping[str, Any]],
    tcl_data: Mapping[str, Any] | None,
    tcl_probe_check: Mapping[str, Any],
    pkg_error: str | None,
) -> list[dict[str, Any]]:
    python_version = python_data.get("version") or "unknown"
    bits = python_data.get("bits")
    py_ok = (
        bool(python_data.get("version"))
        and bool(python_data.get("executable"))
        and python_data.get("is_64bit") is True
    )
    checks: list[dict[str, Any]] = [
        _check(
            "python",
            py_ok,
            f"{python_version} ({bits}-bit)" if bits else str(python_version),
        )
    ]
    if mcp_data.get("importable"):
        version = mcp_data.get("version")
        checks.append(
            _check("mcp", True, f"mcp {version}" if version else "mcp importable")
        )
    else:
        checks.append(
            _check("mcp", False, str(mcp_data.get("error") or "not importable"))
        )
    checks.extend(dict(check) for check in path_checks)
    checks.append(dict(tcl_probe_check))
    checks.extend(_tcl_dependent_checks(tcl_data, tcl_probe_check, pkg_error))
    return checks


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_json(result: Mapping[str, Any]) -> None:
    # ASCII-safe so a cp936 console cannot raise UnicodeEncodeError.
    sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=True) + "\n")


def _write_json(result: Mapping[str, Any], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(out_path.parent), prefix=out_path.name + ".", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, out_path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _print_summary(result: Mapping[str, Any], out_path: Path | None = None) -> None:
    checks = result.get("checks", [])
    failed = [check for check in checks if not check.get("ok")]
    status = "OK" if result.get("ok") else "FAIL"
    print(f"env probe: {status} ({len(checks)} checks, {len(failed)} failed)")

    python_data = result.get("python", {})
    if python_data:
        print(
            "python:    "
            f"{python_data.get('version', '?')} "
            f"({python_data.get('bits', '?')}-bit) "
            f"{python_data.get('executable', '')}"
        )
    mcp_data = result.get("mcp", {})
    if mcp_data:
        if mcp_data.get("importable"):
            print(f"mcp:       {mcp_data.get('version') or 'importable'}")
        else:
            print("mcp:       not importable (warning)")
    tclsh = result.get("tclsh", {})
    lib_dir = result.get("lib_dir", {})
    print(f"tclsh:     {tclsh.get('path', '')}")
    print(f"lib_dir:   {lib_dir.get('path', '')}")
    tcl = result.get("tcl", {})
    print(
        "tcl:       "
        f"patchlevel={tcl.get('patchlevel')} "
        f"package={tcl.get('package')} "
        f"configTypes={tcl.get('config_types')} "
        f"commands={tcl.get('commands')}"
    )
    for check in failed:
        label = "WARN" if check.get("name") in WARNING_CHECKS else "FAIL"
        print(f"  {label} {check.get('name')}: {check.get('detail')}")
    if out_path is not None:
        print(f"wrote:     {out_path}")


def _effective_paths(
    args: argparse.Namespace,
) -> tuple[Path, Path, Path, Path]:
    cwd = Path.cwd()

    env_lib = os.environ.get("STC_TCL_LIB_DIR", "").strip()
    lib_dir = _resolve_path(args.lib_dir or env_lib or DEFAULT_LIB_DIR, cwd)

    env_tclsh = os.environ.get("STC_TCLSH", "").strip()
    tclsh_value = args.tclsh or env_tclsh or (lib_dir / DEFAULT_TCLSH_RELATIVE)
    tclsh = _resolve_path(tclsh_value, cwd)

    out_path = Path(args.out) if args.out is not None else (
        Path("output") / f"{date.today().isoformat()}_env_probe.json"
    )
    return cwd, tclsh, lib_dir, out_path


def _run(argv: Sequence[str] | None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline TestCenter 5.18 environment self-check (no chassis)."
    )
    parser.add_argument(
        "--tclsh",
        default=None,
        help="tclsh86.exe path (default: STC_TCLSH or <lib>/Tcl/bin/tclsh86.exe)",
    )
    parser.add_argument(
        "--lib-dir",
        default=None,
        help="TestCenter Application directory (default: STC_TCL_LIB_DIR or known install)",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="report path under <cwd>/output (default: output/YYYY-MM-DD_env_probe.json)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the result to stdout and do not write a file",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Tcl probe timeout in seconds (default: {DEFAULT_TIMEOUT:g})",
    )
    args = parser.parse_args(argv)
    if (not math.isfinite(args.timeout)) or args.timeout <= 0 or args.timeout > 600:
        message = "--timeout must be a finite number in (0, 600]"
        if args.json:
            result = build_result(
                [{"name": "timeout", "ok": False, "detail": message}],
                None, {}, {}, {},
            )
            _print_json(result)
            return 2
        parser.error(message)

    cwd, tclsh, lib_dir, out_value = _effective_paths(args)
    path_checks, flags = collect_path_checks(tclsh, lib_dir)

    try:
        out_path = validate_out_path(out_value, cwd)
    except ValueError as exc:
        result = build_result(
            [{"name": "out_path", "ok": False, "detail": str(exc)}],
            None,
            {},
            {},
            {"tclsh": str(tclsh), "lib_dir": str(lib_dir), **flags},
        )
        _print_json(result)
        return 2

    python_data = collect_python()
    mcp_data = collect_mcp()

    tcl_data: dict[str, Any] | None = None
    pkg_error: str | None = None
    if flags["tclsh_exists"] and flags["tclsh_executable"] and flags["lib_dir_exists"]:
        tcl_data, probe_check, pkg_error = run_tcl_probe(
            tclsh, lib_dir, args.timeout
        )
    else:
        reasons = []
        if not flags["tclsh_exists"]:
            reasons.append("tclsh missing")
        elif not flags["tclsh_executable"]:
            reasons.append("tclsh not executable")
        if not flags["lib_dir_exists"]:
            reasons.append("lib dir missing")
        probe_check = _check(
            "tcl_probe", False, "skipped: " + ", ".join(reasons)
        )

    checks = collect_checks(
        python_data, mcp_data, path_checks, tcl_data, probe_check, pkg_error
    )
    paths = {
        "tclsh": str(tclsh),
        "lib_dir": str(lib_dir),
        **flags,
    }
    result = build_result(
        checks, tcl_data, python_data, mcp_data, paths, generated_at=utc_now()
    )

    if not args.json:
        try:
            _write_json(result, out_path)
        except OSError as exc:
            result["ok"] = False
            result["errors"].append(f"cannot write report: {exc}")
            _print_summary(result)
            return 2
        _print_summary(result, out_path)
    else:
        _print_json(result)
    return 0 if result["ok"] else 2


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return _run(argv)
    except Exception as exc:  # defensive: report instead of a traceback
        result = build_result(
            [{"name": "internal", "ok": False, "detail": f"{type(exc).__name__}: {exc}"}],
            None,
            {},
            {},
            {},
        )
        _print_json(result)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
