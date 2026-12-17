"""Check the installed library layout without TestCenter, pip or network access."""
import shutil
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest

from spirent_mcp._paths import _roots

PROJECT = Path(__file__).resolve().parents[1]


def test_editable_install_uses_the_project_directory():
    assert _roots(PROJECT / "src/spirent_mcp") == (PROJECT, PROJECT / "output")


@pytest.mark.skipif(find_spec("setuptools") is None, reason="needs the project build backend")
def test_installed_resources_and_user_output(tmp_path, monkeypatch):
    source = tmp_path / "source"
    for folder in ("src/spirent_mcp", "config", "capabilities"):
        shutil.copytree(PROJECT / folder, source / folder)
    shutil.copyfile(PROJECT / "pyproject.toml", source / "pyproject.toml")
    (source / "config/local.json").write_text("{}")
    lib = tmp_path / "site-packages"
    subprocess.run(
        [sys.executable, "-I", "-c", "from setuptools import setup; setup()",
         "-q", "build_py", "--build-lib", str(lib)],
        cwd=source, check=True,
    )
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "user"))
    root, output = _roots(lib / "spirent_mcp")
    assert output == tmp_path / "user/SpirentSTCMCP/output"
    assert not (root / "config/local.json").exists()
    for name in ("config/labs.json", "capabilities/api_catalog.json",
                 "capabilities/command_policy.json", "capabilities/methodologies.json"):
        assert (root / name).read_bytes() == (PROJECT / name).read_bytes()
    for name in ("bridge/boot.tcl", "vendor/session.tcl", "templates/testcase_template.docx"):
        assert (root / name).is_file()
