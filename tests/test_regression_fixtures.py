"""Golden vendor XML regression tests backed only by docs/regression.

Each fixture is a real TestCenter offline export (gzip, infoset preserved). The
tests unpack it into ``tmp_path`` so the checkers see the same XML the vendor
produced, then assert the verified scope and paths recorded in the README.
"""

import gzip
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from spirent_mcp import benchmark_xml, native_xml

GOLDEN = Path(__file__).resolve().parents[1] / "docs" / "regression"

RFC2544_SCOPE = ["ports", "topology", "generated_stream_bindings", "sequencer"]
RFC2889_PAIR_SCOPE = [*RFC2544_SCOPE, "monitor_port"]

# case, method, test_type, expected traffic paths, expected verified_scope
RFC_CASES = [
    ("rfc2544", "back-to-back", "rfc2544", "back_to_back", ["1/1 -> 1/2"], RFC2544_SCOPE),
    ("rfc2544", "frame-loss", "rfc2544", "frame_loss", ["1/1 -> 1/2"], RFC2544_SCOPE),
    ("rfc2544", "latency", "rfc2544", "latency", ["1/1 -> 1/2"], RFC2544_SCOPE),
    ("rfc2544", "throughput-bidir", "rfc2544", "throughput",
     ["1/1 -> 1/2", "1/2 -> 1/1"], RFC2544_SCOPE),
    ("rfc2889", "addr-caching", "rfc2889", "addr_caching", ["1/1 -> 1/2"], RFC2889_PAIR_SCOPE),
    ("rfc2889", "addr-learning", "rfc2889", "addr_learning", ["1/1 -> 1/2"],
     RFC2889_PAIR_SCOPE),
    ("rfc2889", "forwarding", "rfc2889", "forwarding", ["1/1 -> 1/2"], RFC2889_PAIR_SCOPE),
    ("rfc2889", "forwarding-mesh", "rfc2889", "forwarding",
     ["1/1 -> 1/2", "1/1 -> 1/3", "1/2 -> 1/1", "1/2 -> 1/3", "1/3 -> 1/1", "1/3 -> 1/2"],
     RFC2544_SCOPE),
    ("rfc2889", "max-forwarding", "rfc2889", "max_forwarding", ["1/1 -> 1/2"],
     RFC2889_PAIR_SCOPE),
]


def _declared_encoding(raw: bytes) -> str:
    match = re.search(rb'encoding\s*=\s*["\']([^"\']+)', raw[:100])
    return match[1].decode("ascii") if match else "utf-8"


def _xml_bytes(path: Path) -> bytes:
    raw = gzip.decompress(path.read_bytes())
    assert b"<!--" not in raw, "golden XML keeps the minified form without comments"
    return raw


def load_case(group: str, case: str) -> tuple[bytes, dict]:
    raw = _xml_bytes(GOLDEN / group / f"{case}.xml.gz")
    params = json.loads((GOLDEN / group / f"{case}.params.json").read_text(encoding="utf-8"))
    return raw, params


def write_case(tmp_path: Path, group: str, case: str) -> tuple[Path, dict, bytes]:
    raw, params = load_case(group, case)
    target = tmp_path / f"{case}.xml"
    target.write_bytes(raw)
    return target, params, raw


def test_readme_manifest_matches_checked_in_files():
    text = (GOLDEN / "README.md").read_text(encoding="utf-8")
    match = re.search(r"<!-- MANIFEST:BEGIN -->\n(.*?)\n<!-- MANIFEST:END -->", text, re.S)
    assert match is not None
    manifest = json.loads(match[1])
    assert manifest["source_commit"] == "774e94d"
    listed = {entry["path"]: entry for entry in manifest["files"]}
    actual = {
        path.relative_to(GOLDEN).as_posix()
        for path in GOLDEN.rglob("*")
        if path.is_file() and path.name != "README.md"
    }
    assert actual == set(listed)
    total = (GOLDEN / "README.md").stat().st_size
    for entry in manifest["files"]:
        data = (GOLDEN / entry["path"]).read_bytes()
        assert len(data) == entry["bytes"], entry["path"]
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], entry["path"]
        total += len(data)
    assert total <= manifest.get("budget_bytes", 200 * 1024)


@pytest.mark.parametrize(("group", "case", "method", "kind", "paths", "scope"), RFC_CASES)
def test_golden_rfc_export_verifies(
    tmp_path, group, case, method, kind, paths, scope,
):
    target, params, raw = write_case(tmp_path, group, case)
    assert params["test_type"] == kind
    root = ET.fromstring(raw.decode(_declared_encoding(raw)))
    assert root.tag == "StcSystem"
    config_name = benchmark_xml.CONFIGS[kind] + "Config"
    assert root.find(f"./Project/{config_name}") is not None
    assert benchmark_xml.check_export(target, params) == paths
    assert benchmark_xml.verified_scope(method, params) == scope
    assert "generated_stream_bindings" in scope


def test_golden_native_objects_export_verifies(tmp_path):
    full = tmp_path / "full-config.xml"
    full.write_bytes(_xml_bytes(GOLDEN / "native" / "full-config.xml.gz"))
    params = json.loads((GOLDEN / "native" / "params.json").read_text(encoding="utf-8"))
    index = json.loads((GOLDEN / "native" / "scoped" / "index.json").read_text(encoding="utf-8"))
    scoped = tmp_path / "scoped"
    scoped.mkdir()
    for entry in index["objects"]:
        source = GOLDEN / "native" / "scoped" / f"{entry['index']}.xml.gz"
        raw = _xml_bytes(source)
        (scoped / f"{entry['index']}.xml").write_bytes(raw)
        root = ET.fromstring(raw.decode(_declared_encoding(raw)))
        assert root.tag == entry["object_type"]
        assert root.attrib["id"] == entry["id"]
        step = params["steps"][entry["index"] - 1]
        assert step["name"] == entry["alias"]
        assert step["object_type"] == entry["object_type"]
    native_xml.check_objects_export(full, params, scoped)
    assert native_xml.verified_scope() == [
        "ports", "native_objects", "relations_and_attributes",
    ]


@pytest.mark.parametrize(("group", "case"), [
    ("rfc2544", "throughput-bidir"),
    ("rfc2889", "forwarding-mesh"),
])
def test_generated_stream_scope_checks_bindings_not_frames(tmp_path, group, case):
    target, params, raw = write_case(tmp_path, group, case)
    expected_paths = benchmark_xml.check_export(target, params)
    assert "generated_stream_bindings" in benchmark_xml.verified_scope(
        "rfc2544" if group == "rfc2544" else "rfc2889", params,
    )

    # Frame fields of generated streams are wizard defaults the RFC commands override.
    root = ET.fromstring(raw.decode(_declared_encoding(raw)))
    for stream in root.iter("StreamBlock"):
        stream.set("FrameLengthMode", "RANDOM")
        stream.set("FixedFrameLength", "9999")
    frames = tmp_path / f"{case}-frames.xml"
    ET.ElementTree(root).write(frames, encoding="utf-8")
    assert benchmark_xml.check_export(frames, params) == expected_paths

    # A changed generated-stream port binding must still fail the export check.
    broken = ET.fromstring(raw.decode(_declared_encoding(raw)))
    stream = broken.find("./Project/Port").findall("StreamBlock")[0]
    dst = stream.findall("Relation[@type='DstBinding']")[0]
    stream.remove(dst)
    changed = tmp_path / f"{case}-bindings.xml"
    ET.ElementTree(broken).write(changed, encoding="utf-8")
    with pytest.raises(ValueError, match="generated traffic port paths"):
        benchmark_xml.check_export(changed, params)
