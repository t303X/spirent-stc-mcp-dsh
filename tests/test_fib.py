"""Check the exported Summary LSA pool against its matching traffic modifier."""

import xml.etree.ElementTree as ET

import pytest
from pydantic import ValidationError

from spirent_mcp import native_plan
from spirent_mcp.fib import FibSearch, FibTest, check_export


def request():
    return {
        "protocol": "ospf_fib", "ports": ["1/1", "1/2"],
        "prefix_start": "100.0.0.0", "prefix_length": 24, "route_count": 5000,
        "frame_size": 128, "rate_pps": 10000,
        "sessions": [
            {"protocol": "ospf", "port": f"1/{i}", "intf_ip_addr": subnet + ".2",
             "gateway_ip_addr": subnet + ".1", "intf_prefix_length": 30,
             "router_id": ".".join([str(i)] * 4), "area_id": "0.0.0.0", "network_type": "ptop"}
            for i, subnet in enumerate(["192.0.2", "198.51.100"], 1)
        ],
    }


def test_fib_requires_two_ports_and_explicit_finite_load():
    for invalid in ({"ports": ["1/1", "1/2", "1/3"]}, {"rate_pps": 0}, {"metric": 16777215},
                    {"prefix_start": "100.0.0.1"}, {"prefix_start": "192.0.2.0"}):
        with pytest.raises(ValidationError):
            FibTest.model_validate({**request(), **invalid})


def test_search_plan_binds_upper_bound_and_cannot_bypass_preview():
    raw = dict(request(), kind="ospf_fib_search", duration_s=10)
    with pytest.raises(ValidationError):
        FibTest.model_validate(raw)
    search = FibSearch.model_validate(raw)
    plan = native_plan.preview("offline-demo", search)
    assert plan["steps"][1] == {
        "op": "ObjectIterator", "mode": "BINARY", "min": 1, "max": 5000,
        "step": 1, "bind": ["NetworkCount", "RecycleCount"],
    }
    assert plan["steps"][2]["duration_s"] == 10
    assert plan["parameters"]["settle_s"] == 5
    with pytest.raises(ValueError):
        native_plan.preview("offline-demo", search, mode="live")
    with pytest.raises(ValueError):
        native_plan.claim_entry(plan["plan_id"], False)
    assert native_plan.claim_entry(plan["plan_id"], True) == (
        "offline-demo", plan["parameters"], "offline"
    )
    for invalid in ({"min_routes": 5000}, {"min_routes": 0}, {"duration_s": 0},
                    {"rate_pps": 499}, {"route_count": 65536}, {"settle_s": -1}):
        with pytest.raises(ValidationError):
            FibSearch.model_validate({**raw, **invalid})


# Reduced from the offline 5.18 export. Keep both affiliations and the IPv4 PDU name.
XML = """<Project>
<Port id="7240" Location="//192.0.2.10/1/1">
 <Relation type="AffiliationPort" source="7341"/>
 <StreamBlock FrameLengthMode="FIXED" FixedFrameLength="128" InsertSig="TRUE"
              EnableResolveDestMacAddress="TRUE">
  <Relation type="ExpectedRx" target="7291"/>
  <Relation type="AffiliationStreamBlockLoadProfile" target="7480"/>
  <RangeModifier Data="100.0.0.1" ModifierMode="INCR" Mask="255.255.255.255"
    StepValue="0.0.1.0" RecycleCount="5000" RepeatCount="0" EnableStream="TRUE"
    Offset="0" OffsetReference="ipv4_7516.destAddr"/>
 </StreamBlock>
</Port>
<Port id="7291" Location="//192.0.2.10/1/2"><Relation type="AffiliationPort" source="7455"/></Port>
<Router id="7341" DeviceCount="1" RouterId="1.1.1.1">
 <EthIIIf SourceMac="00:10:94:00:00:02"/>
 <Ipv4If id="7342" Address="192.0.2.2" PrefixLength="30" Gateway="192.0.2.1"/>
 <Ospfv2RouterConfig AreaId="0.0.0.0" NetworkType="P2P">
  <Relation type="UsesIf" target="7342"/>
 </Ospfv2RouterConfig>
</Router>
<Router id="7455" DeviceCount="1" RouterId="2.2.2.2">
 <Ipv4If id="7456" Address="198.51.100.2" PrefixLength="30" Gateway="198.51.100.1"/>
 <Ospfv2RouterConfig AreaId="0.0.0.0" NetworkType="P2P">
  <Relation type="UsesIf" target="7456"/>
  <RouterLsa AdvertisingRouterId="2.2.2.2" LinkStateId="2.2.2.2" Abr="TRUE"/>
  <SummaryLsaBlock Metric="1" AdvertisingRouterId="2.2.2.2">
   <Ipv4NetworkBlock StartIpList="100.0.0.0" PrefixLength="24"
                     NetworkCount="5000" AddrIncrement="1"/>
  </SummaryLsaBlock>
 </Ospfv2RouterConfig>
</Router>
<StreamBlockLoadProfile id="7480" Load="10000" LoadUnit="FRAMES_PER_SECOND"/>
</Project>"""
HEADER = """<frame><config><pdus>
<pdu name="ethernet_7507" pdu="ethernet:EthernetII"><srcMac>00:10:94:00:00:02</srcMac></pdu>
<pdu name="ipv4_7516" pdu="ipv4:IPv4"><sourceAddr>192.0.2.2</sourceAddr>
<destAddr>100.0.0.1</destAddr><gateway>192.0.2.1</gateway></pdu>
</pdus></config></frame>"""


def test_fib_checks_route_count_and_each_destination_binding(tmp_path):
    params = FibTest.model_validate(request()).model_dump(mode="json")
    root = ET.fromstring(XML)
    for item in root.iter():
        item.attrib.update(Active="TRUE", LocalActive="TRUE")
    root.find(".//StreamBlock").set("FrameConfig", HEADER)
    xml = tmp_path / "config.xml"
    original = ET.tostring(root)
    xml.write_bytes(original)
    sanity = check_export(xml, params)
    assert sanity["first_destination"] == "100.0.0.1"
    assert sanity["last_destination"] == "100.19.135.1"
    for before, after in (
        (b'RecycleCount="5000"', b'RecycleCount="1"'),
        (b'NetworkCount="5000"', b'NetworkCount="2"'),
        (b"ipv4_7516.destAddr", b"ipv4_7516.sourceAddr"),
        (b"0.0.1.0", b"0.0.0.1"),
        (b'target="7456"', b'target="7342"'),
        (b'AdvertisingRouterId="2', b'AdvertisingRouterId="1'),
        (b'LinkStateId="2', b'LinkStateId="1'),
        (b'Abr="TRUE"', b'Abr="FALSE"'),
    ):
        xml.write_bytes(original.replace(before, after))
        with pytest.raises(ValueError):
            check_export(xml, params)
