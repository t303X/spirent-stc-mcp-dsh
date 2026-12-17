"""Verify catalog enrichment, idempotency, and split lookup tables."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from spirent_mcp import native_plan
from spirent_mcp.runs import ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import build_api_catalog  # noqa: E402
import enrich_api_catalog  # noqa: E402


def test_generated_and_shipped_catalog_omit_host_defaults(tmp_path: Path) -> None:
    source = tmp_path / "help.txt"
    source.write_text(
        """===== COMMAND CSSynchronizeFiles =====
 Writable Attributes:
  DefaultDownloadDir - Default Download Directory
   Default: C:/Users/example-account/Documents/TestCenter/
===== COMMAND CSTestSessionConnect =====
 Writable Attributes:
  OwnerId - Owner ID
      Type string Default example-account
  Port - TCP port
   Default: 80
""",
        encoding="utf-8",
    )
    target = tmp_path / "catalog.json"
    assert build_api_catalog.main(["build", str(source), str(target)]) == 0
    text = target.read_text(encoding="utf-8")
    assert "example-account" not in text
    generated = {item["name"]: item for item in json.loads(text)["commands"]}
    assert generated["CSTestSessionConnect"]["writable"]["Port"]["default"] == "80"
    for commands in (generated, native_plan.commands()):
        assert commands["CSSynchronizeFiles"]["writable"]["DefaultDownloadDir"]["default"] == ""
        assert commands["CSTestSessionConnect"]["writable"]["OwnerId"]["default"] == ""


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


def test_rebuilt_catalog_repairs_concatenations_and_types() -> None:
    types = native_plan.config_types()
    assert not any(
        not spec.get("type")
        for entry in types.values()
        for spec in entry["writable"].values()
    )
    qbv_bucket = types["AnalyzerQbvBucket"]["writable"]
    assert {"Active", "BucketIndex", "Duration", "FilterIndex", "Name", "Offset"} <= set(qbv_bucket)
    assert types["EcpriProtocolConfig"]["writable"]["DstMacAddr"]["type"] == "mac"
    avb_clear = native_plan.commands()["AvbConfigGenConfigExpand"]["writable"]["ClearExisting"]
    assert avb_clear["type"] == "enum"
    assert avb_clear["values"] == ["NO", "PROMPT", "YES"]


def test_build_and_enrich_raw_sample(tmp_path: Path) -> None:
    raw_lines = [
        "Object: TestDemoConfig",
        " Parents: Project",
        " Writable Attributes:",
        "  Active - Whether this object will be active when you call the apply function.",
        "   Values: TRUE, FALSE",
        "   Type: bool",
        "  BucketIndex - ",
        "   Range: 0 - 15",
        "   Default: 0",
        "   Type: u8",
        "  Mode   - Mode select",
        "      Type      u8",
        "       Values: FAST SLOW ",
        "      Default   FAST",
        "      Category  config",
    ]
    entry = build_api_catalog.parse_block("TYPE", "TestDemo", raw_lines)
    assert set(entry["writable"]) == {"Active", "BucketIndex", "Mode"}
    assert entry["writable"]["BucketIndex"]["type"] == "u8"
    assert entry["writable"]["Mode"]["type"] == "enum"
    assert entry["writable"]["Mode"]["values"] == ["FAST", "SLOW"]

    sample_path = tmp_path / "sample_catalog.json"
    stripped = {
        "schema_version": "1.1",
        "commands": [{
            "name": "DemoExpand",
            "object": "DemoExpandCommand",
            "description": "",
            "sequenceable": False,
            "writable": {
                "GenParams": {
                    "type": "", "values": [], "default": "0", "description": "Type handle"
                },
                "ClearExisting": {
                    "type": "u8", "values": ["NO PROMPT YES"], "default": "PROMPT",
                    "description": "",
                },
            },
            "readonly": ["ReturnList"],
            "error": "",
        }],
        "config_types": [{
            "name": "TestDemo",
            "object": "TestDemoConfig",
            "parents": ["Project"],
            "children": [],
            "relations": [],
            "description": "",
            "writable": {
                "BucketIndex": {
                    "type": "", "values": [], "default": "0", "description": "Range: 0 - 15 Type u8"
                },
            },
            "readonly": [],
            "error": "",
        }],
    }
    sample_path.write_bytes(json.dumps(stripped, separators=(",", ":")).encode("utf-8"))
    assert enrich_api_catalog.enrich_catalog(sample_path) is True
    assert enrich_api_catalog.enrich_catalog(sample_path) is False
    reloaded = json.loads(sample_path.read_text(encoding="utf-8"))
    cmd = reloaded["commands"][0]
    assert cmd["handle_args"] == ["GenParams"]
    assert cmd["writable"]["ClearExisting"]["values"] == ["NO", "PROMPT", "YES"]
    assert cmd["writable"]["ClearExisting"]["type"] == "enum"
    cfg_attr = reloaded["config_types"][0]["writable"]["BucketIndex"]
    assert cfg_attr["type"] == "u8"
    assert cfg_attr["min"] == 0 and cfg_attr["max"] == 15
