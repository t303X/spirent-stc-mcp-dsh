"""Check the 5.18 package metadata and overrides without loading vendor commands."""
import pytest
from pydantic import ValidationError

from spirent_mcp import methodology, native_plan
from spirent_mcp.methodology_models import (
    PACKAGES,
    MethodologyPlan,
    MethodologyTest,
    default_value,
    exclusion,
    inventory,
    metadata,
    resource_only,
    setting_specs,
)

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
    for key in ("../RTRSCALEBGP", "DDOS"):
        with pytest.raises(ValueError):
            setting_specs(key)
        with pytest.raises(ValidationError):
            MethodologyTest(methodology=key, ports=PORTS)


def test_portless_packages_have_no_machines_or_resource_bindings():
    keys = [k for k in inventory() if resource_only(k)]
    assert len(keys) == 13
    for key in keys:
        with pytest.raises(ValidationError, match="ports"):
            MethodologyPlan(kind="methodology", methodology=key, ports=["1/1"])
        plan = MethodologyPlan(kind="methodology", methodology=key, ports=[])
        preview = native_plan.preview("offline-demo", plan)
        assert preview["steps"][0]["offline_session_ports"] == ["1/1"]
        assert preview["steps"][0]["resource_bindings"] == []
        assert preview["steps"][0]["machine_bindings"] == []
        _, params, _ = native_plan.claim_entry(preview["plan_id"], True)
        assert params["ports"] == [] and params["port_groups"] == {}
        case = methodology.test_case(params)
        assert case["port_groups"] == []
        assert all(not g["resource_list"] for g in case.get("resource_groups", []))
        assert all(not g["machines"] for g in case["machine_groups"])
        if key == "NFVI_ANALYTICS":
            assert params["settings"] == {}
            continue
        assert params["settings"] == {"EnableEotDeleteInstances": False}
        props = {s["property"]: s for g in case["property_groups"] for s in g["test_properties"]}
        assert props["EnableEotDeleteInstances"]["property_value"] == "False"
        assert props["NtpServerAddr"]["property_value"] == ""


def test_cloud_load_changes_only_the_requested_column():
    key = "CLOUDSTRESS_CPUBENCHMARK_FIXEDCOUNT"
    args = dict(kind="methodology", methodology=key, ports=[])
    for settings in ({"EnableEotDeleteInstances": True}, {"CpuTemplateId": "host"},
                     {"NtpServerAddr": "192.0.2.1"}, {"MaxCpuLoad": 101},
                     {"MinCpuLoad": 90, "MaxCpuLoad": 50}):
        with pytest.raises(ValidationError):
            MethodologyPlan(**args, settings=settings)
    plan = MethodologyPlan(**args, settings={"MinCpuLoad": 25})
    case = methodology.test_case(plan.model_dump(exclude_none=True))
    table = next(p["table"] for g in case["property_groups"] for p in g["test_properties"]
                 if p["property"] == "MinMaxCpuLoadParam")
    assert table == [["25", "100.00", "", "", "", "Default"]]
    with pytest.raises(ValidationError, match="ports"):
        MethodologyPlan(kind="methodology", methodology="PING_TEST", ports=[])
    with pytest.raises(ValueError):
        native_plan.preview("offline-demo", plan, "live")


@pytest.mark.parametrize("key", ["PPPOXRATE", "PPPOXSCALE"])
def test_pppoe_server_switch_applied_before_ip_version(key):
    plan = MethodologyPlan(kind="methodology", methodology=key, ports=PORTS)
    case = methodology.test_case(plan.model_dump(exclude_none=True))
    names = [p["property"] for g in case["property_groups"] for p in g["test_properties"]]
    switch = "EnablePppoxServer" if key == "PPPOXRATE" else "ServerEnablePppox"
    assert names.index(switch) < names.index("IpVersion")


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


def test_port_packages_round_trip_installed_scalar_collection_and_table_defaults():
    keys = [key for key in inventory() if not exclusion(key) and not resource_only(key)]
    assert len(keys) == 61
    for key in keys:
        meta = metadata(key)
        groups = meta["port_groups"]
        count = sum(len(g["ports"]) for g in groups)
        ports = [f"1/{i+1}" for i in range(count)]
        settings = {k: default_value(spec) for k, spec in setting_specs(key).items()}
        plan = MethodologyPlan(kind="methodology", methodology=key, ports=ports, settings=settings)
        case = methodology.test_case(plan.model_dump(mode="json", exclude_none=True))
        assert all(not g["bring_online"] for g in case["port_groups"])
        assert [p["location"] for g in case["port_groups"] for p in g["ports"]] == [
            f"//(Offline)/{port}" for port in ports
        ]
        assert not case.get("machine_groups")
        assert not any(g["resource_list"] for g in case.get("resource_groups", []))
        actual = {s["property"]: s for g in case["property_groups"] for s in g["test_properties"]}
        assert all(default_value(actual[k]) == v for k, v in settings.items()), key


def test_port_pool_tags_and_table_endpoints_survive_location_replacement():
    key = "RFC6349"
    table = "ConnectionConfigurationTable"
    rows = default_value(setting_specs(key)[table])
    plan = MethodologyPlan(kind="methodology", methodology=key, ports=["1/3", "1/1"],
                           settings={table: rows})
    case = methodology.test_case(plan.model_dump(mode="json"))
    assert case["port_groups"][0]["ports"] == [
        {"location": "//(Offline)/1/3", "tag_name": "Client"},
        {"location": "//(Offline)/1/1", "tag_name": "Server"},
    ]
    rows[0][2] = "Missing"
    with pytest.raises(ValidationError, match="ClientPortTag"):
        MethodologyPlan(kind="methodology", methodology=key, ports=PORTS, settings={table: rows})
    with pytest.raises(ValidationError, match="named endpoint"):
        MethodologyPlan(kind="methodology", methodology=key, ports=["1/1"])


def test_custom_port_groups_follow_declared_order_and_cannot_overlap():
    request = dict(kind="methodology", methodology="DSCPQOSV4", ports=["1/4", "1/2", "1/1", "1/3"])
    groups = {"DscpQosRxPortGroup": ["1/4", "1/2"], "DscpQosTxLoadPortGroup": ["1/1"],
              "DscpQosTxTestPortGroup": ["1/3"]}
    plan = MethodologyPlan(**request, port_groups=groups)
    assert native_plan.preview("offline-demo", plan)["parameters"]["port_groups"] == groups
    for invalid in (None, {}, {**groups, "DscpQosTxLoadPortGroup": ["1/2"]},
                    {**groups, "DscpQosRxPortGroup": ["1/2", "1/4"]}):
        with pytest.raises(ValidationError):
            MethodologyPlan(**request, port_groups=invalid)


def test_generic_overrides_are_typed_and_cannot_expose_execution_or_file_settings():
    params = dict(kind="methodology", methodology="RFC2544THROUGHPUT", ports=PORTS)
    for name in ("EnableUserScript", "EnableRunOnRemoteMachine", "RemoteMachineAddr",
                 "ScriptFileName", "UserName", "Password", "Params", "Destdir"):
        with pytest.raises(ValidationError, match="Unsupported"):
            MethodologyPlan(**params, settings={name: True})
    for invalid in ([64, True], ["64"], [], [[64]], 64):
        with pytest.raises(ValidationError):
            MethodologyPlan(**params, settings={"FrameSizeList": invalid})
    for table in ([["192.0.2.1"]], [["not-an-ip", "192.0.2.3", 1, 1]], []):
        with pytest.raises(ValidationError):
            MethodologyPlan(kind="methodology", methodology="PING_TEST", ports=PORTS,
                            settings={"PingConfiguration": table})
