"""Read the actual Methodology packages without loading or running vendor commands."""
from pathlib import Path
from runpy import run_path

import pytest


def test_installed_methodology_inheritance_and_iteration_targets():
    scanner = run_path(str(Path(__file__).parents[1] / "scripts/inventory_methodologies.py"))
    folder = scanner["PACKAGES"]
    if not (folder / "RTRSCALEBGP/meta.json").is_file():
        pytest.skip("TestCenter 5.18 Methodology packages unavailable")
    index = {row["key"]: row for row in scanner["inventory"](folder)}
    bgp, ospf = index["RTRSCALEBGP"], index["RTRSCALEOSPFV2"]
    assert bgp["source"] == "RTR_ROUTE_SCALE" and bgp["overlap"]
    assert ospf["source"] == "RTRSCALE"
    assert len([x for x in bgp["loops"] if x.startswith("二分")]) == 2
    assert len([x for x in ospf["loops"] if x.startswith("二分")]) == 1
    assert not index["SILVER_PEAK_POC"]["loops"]
    assert "分轮" in index["RFC2889EFF"]["scope"]
