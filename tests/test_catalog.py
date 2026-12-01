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

    # Fallback type parsing catches commands whose Type appears only in description.
    avb = native_plan.commands()["AvbConfigGenConfigExpand"]
    assert "GenParams" in avb["handle_args"]
    srp = native_plan.commands()["SrpViewStreamInfo"]
    assert "FileName" in srp["file_args"]

    # Polluted concatenated descriptions on Active/Name must not scrape unrelated bounds.
    qbv_active = native_plan.config_types()["AnalyzerQbvFilter"]["writable"]["Active"]
    assert "min" not in qbv_active and "max" not in qbv_active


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
        assert described["command_spec"] == cmds[name]
        assert "performable_in_plan" in described


def test_search_balances_types_and_commands_without_starvation() -> None:
    for term in ("Rfc2889", "Bgp", "Ospf"):
        result = native_plan.lookup(term, exact=False)
        assert result["performable_in_plan"], f"search({term!r}) starved commands"
        assert result["creatable_in_plan"], f"search({term!r}) missing types"
        assert "truncated" in result


def test_enrich_api_catalog_is_idempotent(tmp_path: Path) -> None:
    source = ROOT / "capabilities" / "api_catalog.json"
    copy = tmp_path / "api_catalog.json"
    shutil.copy2(source, copy)
    assert enrich_api_catalog.enrich_catalog(copy) is False
    first = copy.read_bytes()
    assert enrich_api_catalog.enrich_catalog(copy) is False
    assert copy.read_bytes() == first
