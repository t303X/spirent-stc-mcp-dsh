"""Tests for scripts/package_delivery.py clean packaging boundaries."""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

from spirent_mcp.runs import ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import package_delivery  # noqa: E402

_REQUIRES_GIT = pytest.mark.skipif(
    not (ROOT / ".git").exists(),
    reason="git-tracked delivery packaging requires a git checkout",
)


@_REQUIRES_GIT
def test_collect_delivery_files_excludes_runtime_and_cache_artifacts() -> None:
    files = package_delivery.collect_delivery_files(ROOT)
    as_posix = {path.as_posix() for path in files}
    for required in package_delivery.REQUIRED_FILES:
        assert required in as_posix
    assert {p for p in as_posix if p.startswith("scripts/")} == {
        "scripts/register_dsh.py", "scripts/setup_dsh.py",
        "scripts/dsh_runtime.py", "scripts/check_dsh.mjs",
    }
    assert not any(p.startswith(("tests/", "output/", "runtime/")) for p in as_posix)


@_REQUIRES_GIT
def test_build_and_verify_package_roundtrip(tmp_path: Path) -> None:
    archive = tmp_path / "delivery.zip"
    package_delivery.build_package(archive, ROOT)
    names = package_delivery.verify_archive(archive)
    assert "project/TestCenter.cmd" in names
    with zipfile.ZipFile(archive) as package:
        manifest = json.loads(package.read("project/dsh/package.json"))
        assert manifest["main"] == manifest["exports"]["."] == "./skill.mjs"
        assert package.read("project/dsh/skill.mjs")
    assert not any(name.startswith("project/output/") for name in names)


@_REQUIRES_GIT
def test_delivery_includes_only_requested_runtime_with_notices(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    for name in (*package_delivery.TCL_REQUIRED, "tcllib/json/json.tcl", "licenses/local.txt",
                 "tdom0.9.6/session.log", "secrets/foo.tcl"):
        path = runtime / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    archive = package_delivery.build_package(tmp_path / "pkg.zip", tcl_runtime=runtime)
    names = package_delivery.verify_archive(archive)
    assert "project/runtime/5.18/tcllib/json/json.tcl" in names
    assert not any(n.endswith(("local.txt", "session.log", "foo.tcl")) for n in names)
    (runtime / "licenses/tclx-license.txt").unlink()
    with pytest.raises(ValueError, match="tclx-license"):
        package_delivery.build_package(archive, tcl_runtime=runtime)


def test_embedded_runtime_needs_dependencies_and_excludes_build_launchers(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="--python-embed and --wheels"):
        package_delivery.build_package(tmp_path / "out.zip", python_embed=tmp_path / "embed.zip")
    allowed = package_delivery._is_clean_relative
    assert allowed(Path("runtime/python/Lib/site-packages/mcp/server/__init__.py"))
    assert not allowed(Path("runtime/python/Lib/site-packages/bin/mcp.exe"))
    assert not allowed(Path("runtime/python/Lib/site-packages/mcp/__pycache__/server.pyc"))
    assert not allowed(Path("runtime/python/pyvenv.cfg"))
    with zipfile.ZipFile(tmp_path / "partial.zip", "w") as archive:
        for name in package_delivery.REQUIRED_FILES:
            archive.writestr(f"project/{name}", "ok")
        archive.writestr("project/runtime/python/python.exe", "incomplete")
    with pytest.raises(ValueError, match="python311.dll"):
        package_delivery.verify_archive(tmp_path / "partial.zip")


def test_verify_archive_rejects_excluded_artifact(tmp_path: Path) -> None:
    for excluded_path in (
        "project/scripts/verify/node_modules/pkg/index.js",
        "project/scripts/verify/start.py",
        "project/dsh/cordis.patch.yml",
        "project/.dsh/.credentials.yaml",
        "project/config/labs-live.json",
        "project/tests/data/stage5-prompts.json",
        "project/.git/HEAD",
        "project/.venv/Scripts/python.exe",
        "project/output/runs/run1/config.xml",
        "project/extra.zip",
    ):
        bad = tmp_path / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            for req in package_delivery.REQUIRED_FILES:
                zf.writestr(f"project/{req}", "ok")
            zf.writestr(excluded_path, "leak")
        with pytest.raises(ValueError, match="Excluded artifact"):
            package_delivery.verify_archive(bad)

    missing_req = tmp_path / "missing_req.zip"
    with zipfile.ZipFile(missing_req, "w") as zf:
        for req in package_delivery.REQUIRED_FILES[1:]:
            zf.writestr(f"project/{req}", "ok")
    with pytest.raises(ValueError, match="missing required files"):
        package_delivery.verify_archive(missing_req)

    missing_prefix = tmp_path / "noprefix.zip"
    with zipfile.ZipFile(missing_prefix, "w") as zf:
        zf.writestr("README.md", "hi")
    with pytest.raises(ValueError, match="expected project/ root"):
        package_delivery.verify_archive(missing_prefix)

    good = tmp_path / "good.zip"
    with zipfile.ZipFile(good, "w") as zf:
        for req in package_delivery.REQUIRED_FILES:
            zf.writestr(f"project/{req}", "ok")
    assert len(package_delivery.verify_archive(good)) == len(package_delivery.REQUIRED_FILES)
