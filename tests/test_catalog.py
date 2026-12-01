"""Verify catalog enrichment, idempotency, and split lookup tables."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from spirent_mcp import native_plan
from spirent_mcp.runs import ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import enrich_api_catalog  # noqa: E402


def test_enriched_catalog_bounds_and_command_indexes() -> None:
    frame_list = native_plan.config_types()["Rfc3918Config"]["writable"][
        "CustomMulticastFrameSizeList"
    ]
    assert frame_list["min"] == 47
    assert frame_list["max"] == 16383

    errored = native_plan.commands()["Rfc2889SetupErroredFramesFilteringTest"]
    assert "SrcDeviceList" in errored["handle_args"]
    assert "DstDeviceList" in errored["handle_args"]

    expand = native_plan.commands()["DeviceGenConfigExpand"]
    assert "ReturnList" in expand["readonly"]


def test_config_types_and_commands_do_not_overwrite_duplicates() -> None:
    types = native_plan.config_types()
    cmds = native_plan.commands()
    duplicates = set(types) & set(cmds)
    assert {"EoamContChkRemoteResults", "Ieee80211ConfigParams", "MplsTpOamCcRemoteResults"} <= (
        duplicates
    )
    for name in duplicates:
        described = native_plan.lookup(name, exact=True)
        assert described["description"] == types[name]["description"]
        assert "parents" in described


def test_enrich_api_catalog_is_idempotent(tmp_path: Path) -> None:
    source = ROOT / "capabilities" / "api_catalog.json"
    copy = tmp_path / "api_catalog.json"
    shutil.copy2(source, copy)
    assert enrich_api_catalog.enrich_catalog(copy) is False
    first = copy.read_bytes()
    assert enrich_api_catalog.enrich_catalog(copy) is False
    assert copy.read_bytes() == first
