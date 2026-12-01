"""Tests for scripts/package_delivery.py clean packaging boundaries."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

from spirent_mcp.runs import ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import package_delivery  # noqa: E402


def test_collect_delivery_files_excludes_runtime_and_cache_artifacts() -> None:
    files = package_delivery.collect_delivery_files(ROOT)
    as_posix = {path.as_posix() for path in files}
    for required in package_delivery.REQUIRED_FILES:
        assert required in as_posix
    for path in files:
        assert path.parts[0] not in package_delivery.EXCLUDED_TOP_DIRS
        assert not set(path.parts) & package_delivery.EXCLUDED_PARTS
        assert path.suffix.lower() not in package_delivery.EXCLUDED_SUFFIXES


def test_build_and_verify_package_roundtrip(tmp_path: Path) -> None:
    archive = tmp_path / "delivery.zip"
    package_delivery.build_package(archive, ROOT)
    names = package_delivery.verify_archive(archive)
    assert any(name == "project/README.md" for name in names)
    assert not any(name.startswith("project/output/") for name in names)


def test_verify_archive_rejects_excluded_artifact(tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("project/README.md", "hi")
        zf.writestr("project/output/runs/secret.txt", "leak")
    with pytest.raises(ValueError, match="Excluded artifact"):
        package_delivery.verify_archive(bad)
