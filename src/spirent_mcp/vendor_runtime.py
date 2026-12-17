"""Manage the Windows TestCenter 5.18 Tcl runtime for local configuration."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._paths import OUTPUT, ROOT
from .bridge.job_object import JobObject, confined_flags, contain

_PACKAGE_DIRS = ("tclx8.6", "tdom0.9.6", "tcllib")
_CHECK_SCRIPT = r"""
foreach dir [lrange $argv 1 end] {lappend auto_path [file normalize $dir]}
if {[catch {
    if {$tcl_platform(pointerSize) != 8 || ![package vsatisfies [info patchlevel] 8.6-8.7]} {
        error "Expected the 64-bit TestCenter Tcl 8.6 interpreter"
    }
    puts "RUNTIME tcl [info patchlevel]"
    if {[lindex $argv 0]} {
        puts "Starting TestCenter loopback"
        flush stdout
        puts "RUNTIME SpirentTestCenter [package require -exact SpirentTestCenter 5.18]"
        flush stdout
        set info [stc::perform CSGetBllInfo]
        if {![dict get $info -Connected] ||
            ![string match {*127.0.0.1:*} [dict get $info -Description]]} {
            error "Expected a local TestCenter session: $info"
        }
        puts "RUNTIME testcenter [stc::get system1 -Version]"
    }
    foreach {name version} {Tclx 8.6 tdom 0.9.6 json 1.3.6 rest 1.8} {
        puts "RUNTIME $name [package require -exact $name $version]"
        flush stdout
    }
    if {[lindex $argv 0]} {
        puts "RUNTIME SpirentHltApi [package require -exact SpirentHltApi 5.18]"
    }
} reason]} {
    puts stderr $reason
    exit 1
}
"""


class VendorRuntimeError(RuntimeError):
    """The registered TestCenter installation or its Tcl packages are unusable."""


@dataclass(frozen=True)
class VendorRuntime:
    """TestCenter executable, application directory, and managed Tcl package paths."""

    tclsh: Path
    app: Path
    lib_paths: tuple[Path, ...]

    def environment(self, work_dir: Path) -> dict[str, str]:
        """Set up the vendor process for a local TestCenter session."""
        env = {
            key: value for key, value in os.environ.items()
            if not key.upper().startswith(("STC_", "SPIRENTD_", "TCL"))
        }
        env.update({
            "STC_SESSION_LOOPBACK": "true",
            "ALLOW_SPIRENT_ANALYTICS": "false",
            "STC_INIT_ARGS": (
                "--telemetry.enable=false --system.serverAllowTelemetry=false "
                "--dutcollector.enable=false --apolloLogShipper.enable=false "
                "--system.enableEnhancedResults=false --system.enableEnhancedL47=false"
            ),
            "STC_USER_DATA_PATH": str(work_dir.resolve()),
            "TCL_LIBRARY": str(self.app / "Tcl" / "lib" / "tcl8.6"),
            "PATH": os.pathsep.join((str(self.tclsh.parent), str(self.app), env.get("PATH", ""))),
        })
        return env

    def check(self, *, verify_application: bool = True) -> dict[str, Any]:
        """Load exact runtime packages and optionally verify the local vendor session."""
        holder = None
        try:
            scratch = work_root(OUTPUT) if verify_application else None
            holder = tempfile.TemporaryDirectory(prefix="stc-", dir=scratch)
            work = Path(holder.name).resolve()
            script = work / "check.tcl"
            script.write_text(_CHECK_SCRIPT, encoding="ascii")
            command = [str(self.tclsh), str(script), str(int(verify_application)),
                       str(self.app), *map(str, self.lib_paths)]
            flags = confined_flags()
            with (work / "stdout.log").open("w+b") as out, (work / "stderr.log").open(
                "w+b"
            ) as err:
                job = JobObject(required=True)
                try:
                    with subprocess.Popen(
                        command, cwd=work, env=self.environment(work),
                        stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                        creationflags=flags,
                    ) as process:
                        _contain_check_process(job, process, flags)
                        try:
                            process.wait(timeout=150 if verify_application else 15)
                        except subprocess.TimeoutExpired as exc:
                            job.close()  # KILL_ON_JOB_CLOSE stops the whole vendor tree
                            process.kill()
                            try:
                                process.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                pass
                            out.seek(0)
                            detail = out.read().decode("utf-8", errors="replace").strip()[-1200:]
                            raise VendorRuntimeError(
                                f"TestCenter runtime check timed out: {detail}"
                            ) from exc
                finally:
                    job.close()
                out.seek(0)
                err.seek(0)
                stdout = out.read().decode("utf-8", errors="replace")
                stderr = err.read().decode("utf-8", errors="replace")
        except OSError as exc:
            raise VendorRuntimeError(f"Could not check TestCenter runtime: {exc}") from exc
        finally:
            if holder is not None:
                _cleanup_work_dir(holder)
        versions = dict(
            line.split(maxsplit=2)[1:] for line in stdout.splitlines()
            if line.startswith("RUNTIME ") and len(line.split(maxsplit=2)) == 3
        )
        loaded = {"tcl", "Tclx", "tdom", "json", "rest"} <= versions.keys()
        application_ready = (
            versions.get("testcenter", "").startswith("5.18.")
            and versions.get("SpirentHltApi") == "5.18"
        )
        if process.returncode != 0 or not loaded or (verify_application and not application_ready):
            detail = stderr.strip() or stdout.strip() or str(process.returncode)
            raise VendorRuntimeError(f"TestCenter runtime check failed: {detail[-1200:]}")
        result = {
            "ok": True,
            "tclsh": str(self.tclsh),
            "application": str(self.app),
            "lib_paths": [str(path) for path in self.lib_paths],
            "versions": versions,
        }
        if verify_application:
            result["session"] = "loopback"
        return result


def _contain_check_process(job: JobObject, process: subprocess.Popen, flags: int) -> None:
    """Assign the suspended check process to its Job Object before it can fork."""
    try:
        contain(job, process, flags)
    except OSError as exc:
        process.kill()
        raise VendorRuntimeError(
            f"Could not isolate the TestCenter runtime check process: {exc}"
        ) from exc


def _cleanup_work_dir(holder: tempfile.TemporaryDirectory) -> None:
    """Remove the check work directory, recording leftovers instead of hiding them."""
    try:
        holder.cleanup()
    except OSError as exc:
        _log_check_warning(f"could not remove {holder.name}: {exc}")
        return
    if Path(holder.name).exists():
        _log_check_warning(f"leftover check directory: {holder.name}")


def _log_check_warning(message: str) -> None:
    """Append a runtime check warning under the per-user system temp directory."""
    try:
        path = Path(tempfile.gettempdir()) / "SpirentSTCMCP" / "vendor-check.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(message.rstrip("\n") + "\n")
    except OSError:
        pass


def _runtime_directory() -> Path:
    local = ROOT / "runtime" / "5.18"
    if local.is_dir():
        return local
    return Path.home() / "AppData" / "Local" / "SpirentSTCMCP" / "runtime" / "5.18"


def work_root(preferred: Path) -> Path:
    """TestCenter 5.18 needs ASCII paths for native file operations."""
    for path in (preferred, Path(tempfile.gettempdir())):
        if str(path).isascii():
            path.mkdir(parents=True, exist_ok=True)
            return path
    raise VendorRuntimeError(
        "TestCenter 5.18 requires an ASCII working path. Set TEMP to a writable ASCII path."
    )


def _installed_tcl_defaults() -> dict[str, str]:
    """Read TestCenter Automation paths from the Windows 5.18 installer registration."""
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


def _registered_application() -> tuple[Path, Path]:
    paths = _installed_tcl_defaults()
    if not paths:
        raise VendorRuntimeError("Install the registered 64-bit Spirent TestCenter 5.18 client.")
    app = Path(paths["tcl_lib_dir"])
    if not (app / "HltAPI" / "SourceCode").is_dir() or not (app / "sTcl.dll").is_file():
        raise VendorRuntimeError(f"TestCenter 5.18 Automation/HltAPI files are missing in {app}.")
    return Path(paths["tclsh"]), app


def discover_runtime() -> VendorRuntime:
    """Find the installed 5.18 application and per-user Tcl dependencies."""
    tclsh, app = _registered_application()
    root = _runtime_directory()
    libs = tuple(root / name for name in _PACKAGE_DIRS)
    missing = [path.name for path in libs if not (path / "pkgIndex.tcl").is_file()]
    if missing:
        raise VendorRuntimeError(
            f"Missing Tcl packages in {root}: {', '.join(missing)}. "
            "Run python -m spirent_mcp.vendor_runtime install --help for setup."
        )
    return VendorRuntime(tclsh, app, (root, root / "tcllib"))


def _install(tclx: Path, tclx_license: Path, magicsplat: Path) -> dict[str, Any]:
    """Stage approved local packages, check them, and publish the validated tree."""
    tclsh, app = _registered_application()
    target = _runtime_directory()
    if target.is_dir():
        return discover_runtime().check(verify_application=False)

    tdom, tcllib = (magicsplat / "lib" / name for name in _PACKAGE_DIRS[1:])
    for path in (tclx, tdom, tcllib):
        if not (path / "pkgIndex.tcl").is_file():
            raise VendorRuntimeError(f"Missing package index: {path / 'pkgIndex.tcl'}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="staging-", dir=target.parent) as directory:
        root = Path(directory) / target.name
        root.mkdir()
        packages = tuple(root / name for name in _PACKAGE_DIRS)
        for source, dest in zip((tclx, tdom, tcllib), packages, strict=True):
            shutil.copytree(source, dest)
        # Magicsplat 1.18.0 ships rest 1.8 with a 1.7 package index entry.
        rest_dir = root / "tcllib" / "rest"
        index = rest_dir / "pkgIndex.tcl"
        old_entry = b"package ifneeded rest 1.7 "
        new_version = b"package provide rest 1.8"
        index_data = index.read_bytes()
        if (old_entry in index_data
                and new_version in (rest_dir / "rest.tcl").read_bytes().splitlines()):
            index.write_bytes(index_data.replace(old_entry, b"package ifneeded rest 1.8 "))
        notices = root / "licenses"
        notices.mkdir()
        shutil.copyfile(tclx_license, notices / "tclx-license.txt")
        for name in ("-license.txt", "tdom-license.txt", "tdom-gumbo-license.txt",
                     "tcllib-license.txt"):
            shutil.copyfile(magicsplat / "licenses" / name, notices / name)
        result = VendorRuntime(tclsh, app, (root, root / "tcllib")).check(verify_application=False)
        try:
            root.rename(target)
        except FileExistsError:
            # A concurrent installer may have validated and published first.
            return discover_runtime().check(verify_application=False)
    result["lib_paths"] = [str(target), str(target / "tcllib")]
    return result


def main() -> int:
    """Install package copies or verify an existing local runtime."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install", help="copy and verify local Tcl package files")
    install.add_argument("--tclx", type=Path, required=True, help="built x64 TclX 8.6 package dir")
    install.add_argument("--tclx-license", type=Path, required=True, help="TclX license.terms file")
    install.add_argument("--magicsplat", type=Path, required=True, help="Magicsplat Tcl8.6 root")
    check = commands.add_parser("check", help="load the registered TestCenter and managed packages")
    check.add_argument("--packages-only", action="store_true", help="check Tcl packages only")
    args = parser.parse_args()
    try:
        result = (
            _install(args.tclx, args.tclx_license, args.magicsplat)
            if args.command == "install"
            else discover_runtime().check(verify_application=not args.packages_only)
        )
    except (OSError, VendorRuntimeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
