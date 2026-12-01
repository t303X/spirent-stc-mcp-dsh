"""Native plans require matching vendor XML before publication."""

import gzip
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from spirent_mcp import benchmark_xml, native_plan
from spirent_mcp.native_xml import check_objects_export


@pytest.fixture
def objects_xml(tmp_path):
    plan = native_plan.Objects(
        kind="objects", ports=["1/2", "1/1"], steps=[
            {"name": "node", "object_type": "EmulatedDevice", "attributes": {"Name": "Same"},
             "targets": {"AffiliationPort": ["port1"]}},
            {"name": "Node", "object_type": "EmulatedDevice",
             "attributes": {"Name": "Same", "Active": False},
             "targets": {"AffiliationPort": ["port2"]}},
            {"name": "CON", "object_type": "EthIIIf", "parent": "node",
             "attributes": {"SourceMac": "02:00:AB:00:00:01"}},
            {"name": "vlan", "object_type": "VlanIf", "parent": "node",
             "attributes": {"VlanId": 120}, "targets": {"StackedOnEndpoint": ["CON"]}},
            {"name": "ip", "object_type": "Ipv4If", "parent": "node",
             "attributes": {"Address": "192.0.2.10", "PrefixLength": 24},
             "targets": {"StackedOnEndpoint": ["vlan"]}},
            {"name": "ipv6", "object_type": "Ipv6If", "parent": "Node",
             "attributes": {"Address": "2001:0db8:0000:0000:0000:0000:0000:0001"}},
            {"name": "stream", "object_type": "StreamBlock", "parent": "port1",
             "attributes": {"Load": 10.0, "LoadUnit": "FRAMES_PER_SECOND"},
             "targets": {"ExpectedRx": ["port2"]}},
            {"name": "benchmark", "object_type": "Rfc2889BroadcastFrameForwardingConfig",
             "attributes": {"CustomFrameSizeList": "64  512", "SearchMode": "BINARY"}},
        ],
    )
    preview = native_plan.preview("offline-demo", plan)
    _, params = native_plan.claim(preview["plan_id"], True)
    # Aliases use vendor IDs from the scoped snapshots. Document order, location order,
    # presentation names and Windows filenames do not identify those objects.
    root = ET.fromstring('''<StcSystem id="100">
        <Project id="101">
          <Port id="102" Location="//192.0.2.10/1/1">
            <Relation type="AffiliationPort" source="2"/>
          </Port>
          <Port id="103" Location="//192.0.2.10/1/2">
            <Relation type="AffiliationPort" source="1"/>
            <StreamBlock id="7">
              <Relation type="ExpectedRx" target="102"/>
              <Relation type="AffiliationStreamBlockLoadProfile" target="104"/>
              <StreamBlockLoadProfile id="104" Load="10" LoadUnit="FRAMES_PER_SECOND"/>
            </StreamBlock>
          </Port>
          <EmulatedDevice id="2" Name="Same" Active="FALSE" LocalActive="FALSE">
            <Ipv6If id="6" Address="2001:db8::1"/>
          </EmulatedDevice>
          <EmulatedDevice id="1" Name="Same">
            <EthIIIf id="3" SourceMac="02:00:ab:00:00:01"/>
            <VlanIf id="4" VlanId="120"><Relation type="StackedOnEndpoint" target="3"/></VlanIf>
            <Ipv4If id="5" Address="192.0.2.10" PrefixLength="24">
              <Relation type="StackedOnEndpoint" target="4"/>
            </Ipv4If>
          </EmulatedDevice>
          <Rfc2889BroadcastFrameForwardingConfig id="8" CustomFrameSizeList="64 512"
                                                 SearchMode="BINARY"/>
        </Project>
    </StcSystem>''')
    for index, row in enumerate(params["steps"], 1):
        scoped = ET.Element(row["object_type"], {"id": str(index)})
        ET.ElementTree(scoped).write(tmp_path / f"{index}.xml", encoding="utf-8")
    path = tmp_path / "config.xml"
    ET.ElementTree(root).write(path, encoding="utf-8")
    return path, params, root


def test_objects_resolve_all_exported_types_and_requested_fields(objects_xml):
    path, params, _ = objects_xml
    check_objects_export(path, params, path.parent)


@pytest.mark.parametrize(
    ("xpath", "attribute", "replacement", "error"),
    [
        (".//EmulatedDevice[@id='1']", "tag", "VlanIf", "node object type"),
        (".//Ipv6If", "parent", "1", "ipv6 parent ID"),
        (".//EmulatedDevice[@id='2']", "LocalActive", "TRUE", "Node.Active"),
        (".//EthIIIf", "SourceMac", "02:00:ff:00:00:01", "CON.SourceMac"),
        (".//VlanIf", "VlanId", "121", "vlan.VlanId"),
        (".//Ipv4If", "PrefixLength", "25", "ip.PrefixLength"),
        (".//Ipv6If", "Address", "2001:db8::2", "ipv6.Address"),
        (".//StreamBlockLoadProfile", "Load", "11", "stream.Load"),
        (".//Relation[@type='ExpectedRx']", "target", "103", "stream.ExpectedRx"),
        (".//Relation[@source='2']", "source", "1", "node.AffiliationPort"),
        (".//Rfc2889BroadcastFrameForwardingConfig", "CustomFrameSizeList", "64", "benchmark"),
    ],
)
def test_objects_rejects_drift_in_full_vendor_export(
    objects_xml, xpath, attribute, replacement, error,
):
    path, params, root = objects_xml
    changed = root.find(xpath)
    if attribute == "tag":
        changed.tag = replacement
    elif attribute == "parent":
        root.find(".//EmulatedDevice[@id='2']").remove(changed)
        root.find(f".//EmulatedDevice[@id='{replacement}']").append(changed)
    else:
        changed.set(attribute, replacement)
    ET.ElementTree(root).write(path, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        check_objects_export(path, params, path.parent)


@pytest.mark.parametrize("mutation", ["unreachable-load", "writer-outside-loop"])
def test_broadcast_rejects_wrong_executable_sequence(docs, tmp_path, mutation):
    requested = native_plan.Broadcast(
        kind="broadcast_forwarding", ports=["1/4", "1/2", "1/1", "1/3"], frame_sizes=[128, 512],
        duration_sec=17, min_pct=9, initial_pct=41, max_pct=83,
    )
    preview = native_plan.preview("offline-demo", requested)
    _, params = native_plan.claim(preview["plan_id"], True)
    endpoints = params["endpoints"]
    assert len({row["mac"] for row in endpoints.values()}) == 4
    assert len({row["ipv4"] for row in endpoints.values()}) == 4
    source = docs / "pre-stage5" / "native-2889-broadcast.xml"
    benchmark_xml.check_broadcast_export(source, params)
    root = benchmark_xml.xml_root(source)
    group = root.find("./Sequencer/Rfc2889BroadcastFrameForwardingSequencerGroupCommand")
    loop = group.find(".//SequencerLoopCommand[BenchmarkThroughputLoadSizeCommand]")
    if mutation == "unreachable-load":
        command_id = loop.find("BenchmarkThroughputLoadSizeCommand").attrib["id"]
        expected_error = "BenchmarkThroughputLoadSizeCommand"
    else:
        writer = loop.find("BenchmarkRfc2889ResultsWriteIterationCommand")
        command_id = writer.attrib["id"]
        loop.remove(writer)
        group.append(writer)
        command_ids = group.attrib["CommandList"].split()
        command_ids.insert(-1, command_id)
        group.set("CommandList", " ".join(command_ids))
        expected_error = "results writer enclosing loop"
    remaining = [entry for entry in loop.attrib["CommandList"].split() if entry != command_id]
    loop.set("CommandList", " ".join(remaining))
    changed = tmp_path / "broadcast.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8")
    with pytest.raises(ValueError, match=expected_error):
        benchmark_xml.check_broadcast_export(changed, params)


def test_broadcast_rejects_archived_duplicate_endpoints(docs):
    params = {"ports": ["1/1", "1/2", "1/3"], "frame_sizes": [128, 512], "duration_sec": 17,
              "min_pct": 9, "initial_pct": 41, "max_pct": 83}
    archived = docs / "stage3-4" / "native-2889-broadcast.xml"
    with pytest.raises(ValueError, match="distinct broadcast source MACs"):
        benchmark_xml.check_broadcast_export(archived, params)


@pytest.mark.parametrize(
    ("tag", "attribute", "error"),
    [("EthIIIf", "SourceMac", "distinct broadcast source MACs"),
     ("Ipv4If", "Address", "distinct broadcast IPv4 addresses")],
)
def test_broadcast_requires_unique_endpoints_without_expected_map(
    docs, tmp_path, tag, attribute, error,
):
    params = {"ports": ["1/4", "1/2", "1/1", "1/3"], "frame_sizes": [128, 512], "duration_sec": 17,
              "min_pct": 9, "initial_pct": 41, "max_pct": 83}
    original = docs / "pre-stage5" / "native-2889-broadcast.xml"
    benchmark_xml.check_broadcast_export(original, params)
    root = benchmark_xml.xml_root(original)
    source, receiver, *_ = root.findall(f"./Project/EmulatedDevice/{tag}")
    receiver.set(attribute, source.attrib[attribute])
    changed = tmp_path / "duplicate.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        benchmark_xml.check_broadcast_export(changed, params)


def test_broadcast_rejects_mismatched_affiliation_port(docs, tmp_path):
    requested = native_plan.Broadcast(
        kind="broadcast_forwarding", ports=["1/4", "1/2", "1/1", "1/3"], frame_sizes=[128, 512],
        duration_sec=17, min_pct=9, initial_pct=41, max_pct=83,
    )
    preview = native_plan.preview("offline-demo", requested)
    _, params = native_plan.claim(preview["plan_id"], True)
    original = docs / "pre-stage5" / "native-2889-broadcast.xml"
    root = benchmark_xml.xml_root(original)
    project = root.find("Project")
    ports = {
        "/".join(port.attrib["Location"].rsplit("/", 2)[-2:]): port
        for port in project.findall("Port")
    }
    rel1 = ports["1/4"].find("Relation[@type='AffiliationPort']")
    rel2 = ports["1/2"].find("Relation[@type='AffiliationPort']")
    rel1.attrib["source"], rel2.attrib["source"] = rel2.attrib["source"], rel1.attrib["source"]
    changed = tmp_path / "wrong-port-binding.xml"
    ET.ElementTree(root).write(changed, encoding="utf-8")
    with pytest.raises(ValueError, match="1/4 Ethernet source MAC"):
        benchmark_xml.check_broadcast_export(changed, params)


GOLDEN = Path(__file__).resolve().parents[1] / "docs" / "regression"


def golden_native(tmp_path):
    """Unpack the real three-step native export from docs/regression."""
    full = tmp_path / "full-config.xml"
    full.write_bytes(gzip.decompress((GOLDEN / "native" / "full-config.xml.gz").read_bytes()))
    scoped = tmp_path / "scoped"
    scoped.mkdir()
    for number in (1, 2, 3):
        source = GOLDEN / "native" / "scoped" / f"{number}.xml.gz"
        (scoped / f"{number}.xml").write_bytes(gzip.decompress(source.read_bytes()))
    params = json.loads((GOLDEN / "native" / "params.json").read_text(encoding="utf-8"))
    return full, scoped, params


def test_golden_scoped_readback_resolves_alias_ids(tmp_path):
    full, scoped, params = golden_native(tmp_path)
    check_objects_export(full, params, scoped)


def test_missing_scoped_readback_names_file_and_alias(tmp_path):
    full, scoped, params = golden_native(tmp_path)
    (scoped / "2.xml").unlink()
    with pytest.raises(ValueError) as error:
        check_objects_export(full, params, scoped)
    assert "Missing scoped readback 2.xml for alias eth" in str(error.value)


def test_scoped_readback_without_root_id_names_file(tmp_path):
    full, scoped, params = golden_native(tmp_path)
    root = benchmark_xml.xml_root(scoped / "3.xml")
    del root.attrib["id"]
    ET.ElementTree(root).write(scoped / "3.xml", encoding="utf-8")
    with pytest.raises(ValueError) as error:
        check_objects_export(full, params, scoped)
    assert "Scoped readback 3.xml for alias ip has no root id" in str(error.value)


def test_scoped_readback_with_wrapper_root_names_file(tmp_path):
    full, scoped, params = golden_native(tmp_path)
    root = ET.Element("StcSystem", {"id": "1"})
    root.append(ET.Element("Ipv4If", {"id": "7343"}))
    ET.ElementTree(root).write(scoped / "3.xml", encoding="utf-8")
    with pytest.raises(ValueError) as error:
        check_objects_export(full, params, scoped)
    message = str(error.value)
    assert "3.xml root object type" in message
    assert "expected 'Ipv4If', got 'StcSystem'" in message


def test_unparsable_scoped_readback_names_file(tmp_path):
    full, scoped, params = golden_native(tmp_path)
    (scoped / "1.xml").write_bytes(b"<EmulatedDevice id='7341'")
    with pytest.raises(ValueError) as error:
        check_objects_export(full, params, scoped)
    assert "Cannot parse scoped readback 1.xml for alias node" in str(error.value)
