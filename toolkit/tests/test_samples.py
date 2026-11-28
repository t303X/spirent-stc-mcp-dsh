"""Offline tests for the shipped-sample index used by stc_api_examples."""
from __future__ import annotations

from pathlib import Path

import pytest
from stc_toolkit import samples

from spirent_mcp.core.errors import MCPError

_DEMO = """\
# Copyright (c) 2020 Spirent Communications
# Redistribution and use in source and binary forms are permitted
# Purpose: capture frames on the rx port
set hProject [stc::create project]
stc::config hProject -Name demo
stc::apply
"""

_LIB = """\
# Copyright (c) 2020 Spirent Communications
# helper procs for stream blocks
proc make_sb {} {
    set sb [stc::create StreamBlock -under hPort]
    stc::config $sb -FixedFrameLength 128
    return $sb
}
"""


def _fixture_root(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    (root / "SampleScripts").mkdir(parents=True)
    (root / "HltAPI" / "SourceCode").mkdir(parents=True)
    (root / "SampleScripts" / "demo.tcl").write_text(_DEMO, encoding="utf-8")
    (root / "HltAPI" / "SourceCode" / "lib.tcl").write_text(_LIB,
                                                            encoding="utf-8")
    return root


def test_build_index_and_search(tmp_path: Path):
    root = _fixture_root(tmp_path)
    index = samples.build_index(root, tmp_path / "samples_index.json")
    assert index.cache_path.is_file()
    assert len(index.entries) == 2
    hits = index.search("capture")
    assert hits
    assert hits[0]["path"] == "SampleScripts/demo.tcl"
    assert hits[0]["kind"] == "sample"
    assert "capture frames" in hits[0]["purpose"]


def test_index_kind_and_sequence(tmp_path: Path):
    root = _fixture_root(tmp_path)
    index = samples.build_index(root, tmp_path / "samples_index.json")
    by_path = {entry["path"]: entry for entry in index.entries}
    lib = by_path["HltAPI/SourceCode/lib.tcl"]
    assert lib["kind"] == "hltapi_source"
    assert lib["sequence"]
    assert lib["sequence"][0].startswith("set sb [stc::create StreamBlock")


def test_missing_sample_root_raises(tmp_path: Path):
    with pytest.raises(MCPError) as exc:
        samples.load_index(root=tmp_path / "nope",
                           cache_path=tmp_path / "idx.json")
    assert exc.value.code == "E_API_SAMPLES_MISSING"


def test_vendor_multiline_call_is_available_to_discovery(tmp_path: Path):
    root = tmp_path / "TestCenter"
    sample_dir = root / "HltAPI" / "SampleScripts" / "hltapi"
    sample_dir.mkdir(parents=True)
    source = "set reply [::sth::emulation_fake_config \\\n"
    source += "    -port_handle $p \\\n    -local_ip_addr 198.51.100.1]\n"
    (sample_dir / "HLTAPI_Example.tcl").write_text(source, encoding="utf-8")
    index = samples.build_index(root, tmp_path / "sample-cache.json")
    rows = index.search("emulation_fake_config")
    assert rows[0]["calls"] == [{"name": "sth::emulation_fake_config", "count": 1}]
    assert rows[0]["sequence"][0].splitlines()[-1] == "-local_ip_addr 198.51.100.1]"
