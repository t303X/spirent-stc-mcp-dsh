"""Tests for scripts/package_delivery.py clean packaging boundaries."""
from __future__ import annotations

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
    for path in files:
        assert not set(path.parts) & package_delivery.EXCLUDED_PARTS
        assert path.suffix.lower() not in package_delivery.EXCLUDED_SUFFIXES


@_REQUIRES_GIT
def test_build_and_verify_package_roundtrip(tmp_path: Path) -> None:
    archive = tmp_path / "delivery.zip"
    package_delivery.build_package(archive, ROOT)
    names = package_delivery.verify_archive(archive)
    assert any(name == "project/README.md" for name in names)
    assert not any(name.startswith("project/output/") for name in names)


def test_verify_archive_rejects_excluded_artifact(tmp_path: Path) -> None:
    for excluded_path in (
        "project/scripts/verify/node_modules/pkg/index.js",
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
