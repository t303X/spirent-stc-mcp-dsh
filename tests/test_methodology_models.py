"""Check the 5.18 package metadata and overrides without loading vendor commands."""
import pytest
from pydantic import ValidationError

from spirent_mcp import methodology, native_plan
from spirent_mcp.methodology_models import PACKAGES, MethodologyPlan, MethodologyTest, setting_specs

PORTS = ["1/1", "1/2"]
pytestmark = pytest.mark.skipif(
    not (PACKAGES / "RTRSCALEBGP/meta.json").is_file(),
    reason="TestCenter 5.18 Methodology packages unavailable",
)


@pytest.mark.parametrize(("key", "settings"), [
    ("RTRSCALEBGP", {
        "SessionsSearchMode": "Fixed Minimum", "MinSessions": 1, "MaxSessions": 1,
        "BinarySearchStepValue": 1, "ExpectedSessionsPerPort": 1,
        "RoutesSearchMode": "Binary Search", "MinRoutes": 1000, "MaxRoutes": 5000,
        "RoutesBinarySearchStepValue": 500, "ExpectedRoutesPerPort": 3000,
        "WestEnableTraffic": False, "EastEnableTraffic": False,
    }),
    ("DHCPRATE", {
        "DhcpSessionCount": 10000, "MinRequestRate": 100, "MaxRequestRate": 1000,
        "BenchmarkStabilityIteratorStepValue": 100, "ExpectedSessionRate": 500,
        "EnableTraffic": True, "TrafficDuration": 30, "TrafficLoad": 10,
        "TrafficLoadUnit": "Percent (%)",
    }),
    ("DHCPSCALE", {
        "DhcpPortRequestRate": 100, "MinDeviceCount": 100, "MaxDeviceCount": 5000,
        "BenchmarkStabilityIteratorStepValue": 100, "ExpectedSessionCount": 3000,
        "EnableTraffic": True, "TrafficDuration": 30, "TrafficLoad": 100,
        "TrafficLoadUnit": "FRAMES_PER_SECOND",
    }),
])
def test_vendor_settings_round_trip_without_expanding_defaults(key, settings):
    assert MethodologyTest(methodology=key, ports=PORTS).settings == {}
    request = {"methodology": key, "ports": PORTS, "settings": settings}
    assert MethodologyTest.model_validate(request).model_dump(mode="json") == request


def test_package_and_port_scope():
    for ports in (["1/1"], ["1/1", "1/1"], ["1/1", "1/2", "1/3"], ["1/1", "//(Offline)/1/2"]):
        with pytest.raises(ValidationError):
            MethodologyTest(methodology="DHCPRATE", ports=ports)
    for key in ("RTR_ROUTE_SCALE", "../RTRSCALEBGP", "RFC2544THROUGHPUT"):
        with pytest.raises(ValueError):
            setting_specs(key)
        with pytest.raises(ValidationError):
            MethodologyTest(methodology=key, ports=PORTS)


def test_bgp_rejects_customer_scripts_machine_credentials_and_base_overrides():
    for key in (
        "EnableUserScript", "ScriptFileName", "MethodName", "MethodStaticString",
        "EnableRunOnRemoteMachine", "RemoteMachineIpv4Addr", "UserName", "Password", "DestDir",
        "EnableBgpProtocol", "EnableOspfv2Protocol", "PortGroupWestPortGroup",
    ):
        with pytest.raises(ValidationError, match="Unsupported"):
            MethodologyTest(methodology="RTRSCALEBGP", ports=PORTS, settings={key: True})


@pytest.mark.parametrize(("key", "settings"), [
    ("RTRSCALEBGP", {"WestAsNumber": 65536}),
    ("RTRSCALEBGP", {"WestIpv4Addr": "1.2.3.4; exit"}),
    ("RTRSCALEBGP", {"EastMacAddr": "01:00:5E:00:00:01"}),
    ("RTRSCALEBGP", {"WestEnableTraffic": "False"}),
    ("RTRSCALEBGP", {"RoutesSearchMode": "Fixed"}),
    ("RTRSCALEBGP", {"MinRoutes": 3001}),
    ("RTRSCALEBGP", {"MinSessions": 2, "MaxSessions": 1}),
    ("RTRSCALEBGP", {"SessionsSearchMode": "Fixed Minimum", "ExpectedSessionsPerPort": 51}),
    ("DHCPRATE", {"DhcpPortRequestRate": 10}),
    ("DHCPRATE", {"DhcpSessionCount": 0}),
    ("DHCPRATE", {"MinRequestRate": True}),
    ("DHCPRATE", {"MaxRequestRate": "1000"}),
    ("DHCPRATE", {"MaxRequestRate": 10001}),
    ("DHCPRATE", {"MinRequestRate": 100, "MaxRequestRate": 50}),
    ("DHCPRATE", {"TrafficLoad": 100.01}),
    ("DHCPRATE", {"ClientIpv6GwAddr": "fe80::1%[exit]"}),
    ("DHCPSCALE", {"ExpectedSessionCount": 201, "MaxDeviceCount": 200}),
    ("DHCPSCALE", {"TrafficDuration": 3601}),
    ("DHCPRATE", {"TrafficDuration": 0}),
    ("DHCPSCALE", {"TrafficLoadUnit": "Percent (%)"}),
    ("DHCPSCALE", {"TrafficLoad": float("inf")}),
    ("DHCPSCALE", {"TrafficLoad": 10**500}),
    ("DHCPSCALE", {"BenchmarkStabilityIteratorStepValue": 0}),
])
def test_reject_invalid_vendor_overrides(key, settings):
    with pytest.raises(ValidationError):
        MethodologyTest(methodology=key, ports=PORTS, settings=settings)


@pytest.mark.parametrize("key", ["RTRSCALEBGP", "DHCPRATE", "DHCPSCALE"])
def test_preview_and_vendor_json_keep_both_ports_offline(key):
    plan = MethodologyPlan(kind="methodology", methodology=key, ports=PORTS)
    preview = native_plan.preview("offline-demo", plan)
    assert preview["steps"][1] == {
        "op": "RunMethodologyTest", "EnableResourceCheck": False, "EnableSequencerStart": False
    }
    lab, params, mode = native_plan.claim_entry(preview["plan_id"], True)
    assert (lab, mode) == ("offline-demo", "offline")
    assert params["settings"] == plan.effective_settings()
    case = methodology.test_case(params)
    for group, port in zip(case["port_groups"], PORTS, strict=True):
        assert group["bring_online"] is False
        assert group["ports"] == [{"location": f"//(Offline)/{port}"}]
    assert not case.get("machine_groups")
    props = {p["property"]: p.get("property_value") for g in case["property_groups"]
             for p in g["test_properties"]}
    for name, value in params["settings"].items():
        assert props[name] == str(value)
    for name in ("EnableUserScript", "EnableRunOnRemoteMachine"):
        assert props.get(name, "False") == "False"
    if key == "DHCPSCALE":
        assert props["DhcpEncapsulation"] == "IPv4"
        assert "FrontEndDhcpv6ClientEmulationMode" not in props
        assert "FrontEndDhcpv6ServerEmulationMode" not in props
