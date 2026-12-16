"""Verify generic native plan policy, validation guidance, and step readback."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from spirent_mcp import native_plan, native_xml, runs


@pytest.mark.parametrize(
    "command",
    [
        "DeviceGenConfigExpand",
        "Rfc2889SetupBroadcastFrameForwardingTest",
        "Rfc2889SetupErroredFramesFilteringTest",
        "Rfc3918SetupJoinLeaveLatencyTest",
        "RoutingConvergenceSetup",
        "CreateIgmpMldHostProtocol",
    ],
)
def test_policy_allows_configuration_commands(command: str) -> None:
    assert native_plan.is_performable_command(command) is True
    assert native_plan.lookup(command, exact=True)["performable_in_plan"] is True


@pytest.mark.parametrize(
    "command",
    [
        "SaveAsXml",
        "SequencerStart",
        "ReservePort",
        "ArpNdStart",
        "RoutingConvergenceInject",
        "BgpViewRoutes",
        "SrpViewStreamInfo",
        "RunExternalProcess",
        "SetProperty",
        "SetRelation",
        "Creator",
        "AttachPorts",
        "ShutDownEquipment",
        "DbGet",
        "IfStackAdd",
        "SonetInjector",
    ],
)
def test_policy_rejects_execution_session_file_and_meta_commands(command: str) -> None:
    assert native_plan.is_performable_command(command) is False
    plan = native_plan.Objects(
        kind="objects",
        ports=["1/1"],
        steps=[{"op": "perform", "command": command}],
    )
    with pytest.raises(ValueError) as raised:
        native_plan.preview("offline-demo", plan)
    text = str(raised.value)
    assert "not allowed" in text
    assert "Configuration commands" in text


@pytest.mark.parametrize(
    "object_type",
    [
        "Project",
        "Port",
        "Sequencer",
        "PhysicalChassis",
        "spirent.methodology.stm.SessionToken",
        "BgpImportRouteTableParams",
    ],
)
def test_policy_rejects_reserved_and_file_config_types(object_type: str) -> None:
    assert native_plan.is_creatable_type(object_type) is False
    plan = native_plan.Objects(
        kind="objects",
        ports=["1/1"],
        steps=[{"name": "bad", "object_type": object_type}],
    )
    with pytest.raises(ValueError, match="not allowed"):
        native_plan.preview("offline-demo", plan)


def test_namespaced_command_rejected_with_guidance() -> None:
    with pytest.raises(ValueError) as raised:
        native_plan.Objects.model_validate({
            "kind": "objects",
            "ports": ["1/1"],
            "steps": [{"op": "perform", "command": "spirent.x"}],
        })
    text = str(raised.value)
    assert "not allowed" in text
    assert "Configuration commands" in text


def test_enum_validation_handles_mixed_case_and_canonicalizes() -> None:
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "dev", "object_type": "EmulatedDevice",
             "targets": {"AffiliationPort": ["port1"]}},
            {"name": "bgp", "object_type": "BgpRouterConfig", "parent": "dev"},
            {"name": "evpn", "object_type": "BgpEvpnIpPrefixRouteConfig", "parent": "bgp",
             "attributes": {"AssociatedIpType": "ipv6"}},
            {"op": "perform", "command": "DeviceGenConfigExpand",
             "args": {"DeleteExisting": "no"}},
        ],
    })
    preview = native_plan.preview("offline-demo", plan)
    assert preview["steps"][2]["attributes"]["AssociatedIpType"] == "Ipv6"
    assert preview["steps"][3]["args"]["DeleteExisting"] == "NO"


def test_enum_out_of_range_gives_allowed_values() -> None:
    plan = native_plan.Objects(
        kind="objects",
        ports=["1/1"],
        steps=[
            {"name": "gen", "object_type": "EmulatedDeviceGenParams",
             "targets": {"SelectedPort": ["port1"]}},
            {"op": "perform", "command": "DeviceGenConfigExpand",
             "args": {"DeleteExisting": "INVALID"}, "refs": {"GenParams": ["gen"]}},
        ],
    )
    with pytest.raises(ValueError) as raised:
        native_plan.preview("offline-demo", plan)
    text = str(raised.value)
    assert "must be one of" in text
    assert "NO" in text


@pytest.mark.parametrize(
    ("steps", "expected_hint"),
    [
        (
            [{"name": "gen", "object_type": "EmulatedDeviceGenParams",
              "attributes": {"Count": 0}, "targets": {"SelectedPort": ["port1"]}}],
            "below minimum 1",
        ),
        (
            [{"op": "perform", "command": "Rfc2889SetupErroredFramesFilteringTest",
              "args": {"NumOfTrials": 99}}],
            "exceeds maximum 60",
        ),
        (
            [{"op": "perform", "command": "Rfc2889SetupBroadcastFrameForwardingTest",
              "args": {"FrameSizeList": [10]}}],
            "below minimum 47",
        ),
        (
            [{"name": "vlan", "object_type": "VlanIf", "parent": "port1",
              "attributes": {"VlanId": "10 20"}}],
            "single numeric value",
        ),
        (
            [{"name": "eth", "object_type": "EthIIIf", "parent": "port1",
              "attributes": {"SourceMac": "not-a-mac"}}],
            "valid MAC",
        ),
        (
            [{"name": "ip", "object_type": "Ipv4If", "parent": "port1",
              "attributes": {"Address": "999.1.1.1"}}],
            "valid IPv4",
        ),
    ],
)
def test_numeric_and_scalar_validation_rejects_bad_inputs(
    steps: list[dict], expected_hint: str
) -> None:
    plan = native_plan.Objects.model_validate({"kind": "objects", "ports": ["1/1"], "steps": steps})
    with pytest.raises(ValueError, match=expected_hint):
        native_plan.preview("offline-demo", plan)


def test_numeric_float_for_integer_is_normalized_and_width_bounded() -> None:
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{
            "name": "gen",
            "object_type": "EmulatedDeviceGenParams",
            "attributes": {"Count": 2.0},
            "targets": {"SelectedPort": ["port1"]},
        }],
    })
    preview = native_plan.preview("offline-demo", plan)
    count = preview["steps"][0]["attributes"]["Count"]
    assert count == 2 and isinstance(count, int)

    bad = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{
            "name": "ip",
            "object_type": "Ipv4If",
            "parent": "port1",
            "attributes": {"Ttl": 300},
        }],
    })
    with pytest.raises(ValueError, match="exceeds maximum 255"):
        native_plan.preview("offline-demo", bad)


def test_broadcast_rejects_boolean_for_duration_and_rates() -> None:
    with pytest.raises(ValueError):
        native_plan.Broadcast.model_validate({
            "kind": "broadcast_forwarding",
            "ports": ["1/1", "1/2", "1/3"],
            "frame_sizes": [64],
            "duration_sec": True,
            "min_pct": 10,
            "initial_pct": 50,
            "max_pct": 100,
        })
    with pytest.raises(ValueError, match="not booleans"):
        native_plan.Broadcast.model_validate({
            "kind": "broadcast_forwarding",
            "ports": ["1/1", "1/2", "1/3"],
            "frame_sizes": [64],
            "duration_sec": 30,
            "min_pct": True,
            "initial_pct": 50,
            "max_pct": 100,
        })


def test_config_rejects_empty_and_port_alias() -> None:
    with pytest.raises(ValueError, match="non-empty attributes or targets"):
        native_plan.Objects.model_validate({
            "kind": "objects",
            "ports": ["1/1"],
            "steps": [
                {"name": "dev", "object_type": "EmulatedDevice",
                 "targets": {"AffiliationPort": ["port1"]}},
                {"op": "config", "ref": "dev"},
            ],
        })

    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{"op": "config", "ref": "port1", "attributes": {"Name": "bad"}}],
    })
    with pytest.raises(ValueError, match="config applies only to created objects"):
        native_plan.preview("offline-demo", plan)


def test_bind_on_command_without_return_list_fails_with_guidance() -> None:
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{
            "op": "perform",
            "command": "Rfc2889SetupBroadcastFrameForwardingTest",
            "bind": "result",
        }],
    })
    with pytest.raises(ValueError) as raised:
        native_plan.preview("offline-demo", plan)
    text = str(raised.value)
    assert "ReturnList" in text
    assert "cannot bind alias" in text


def test_handle_param_in_args_and_non_handle_in_refs_fail_with_guidance() -> None:
    bad_args = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "gen", "object_type": "EmulatedDeviceGenParams",
             "targets": {"SelectedPort": ["port1"]}},
            {"op": "perform", "command": "DeviceGenConfigExpand",
             "args": {"GenParams": "gen"}},
        ],
    })
    with pytest.raises(ValueError, match="move it from args to refs"):
        native_plan.preview("offline-demo", bad_args)

    bad_refs = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "gen", "object_type": "EmulatedDeviceGenParams",
             "targets": {"SelectedPort": ["port1"]}},
            {"op": "perform", "command": "DeviceGenConfigExpand",
             "refs": {"DeleteExisting": ["gen"]}},
        ],
    })
    with pytest.raises(ValueError, match="move it from refs to args"):
        native_plan.preview("offline-demo", bad_refs)


def test_undefined_alias_in_create_config_and_perform_fails_with_guidance() -> None:
    for steps in (
        [{"name": "dev", "object_type": "EmulatedDevice",
          "targets": {"AffiliationPort": ["port9"]}}],
        [{"op": "config", "ref": "missing", "attributes": {"Name": "x"}}],
        [{"op": "perform", "command": "DeviceGenConfigExpand",
          "refs": {"GenParams": ["missing"]}}],
    ):
        plan = native_plan.Objects.model_validate(
            {"kind": "objects", "ports": ["1/1"], "steps": steps}
        )
        with pytest.raises(ValueError) as raised:
            native_plan.preview("offline-demo", plan)
        assert "alias" in str(raised.value).lower()


def test_legacy_create_without_op_and_broadcast_expansion_pass_validation() -> None:
    legacy = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{
            "name": "node",
            "object_type": "EmulatedDevice",
            "targets": {"AffiliationPort": ["port1"]},
        }],
    })
    preview = native_plan.preview("offline-demo", legacy)
    assert preview["steps"][0]["op"] == "create"

    broadcast = native_plan.Broadcast(
        kind="broadcast_forwarding",
        ports=["1/1", "1/2", "1/3"],
        frame_sizes=[64, 512, 1518],
        duration_sec=30,
        min_pct=10,
        initial_pct=50,
        max_pct=100,
    )
    b_preview = native_plan.preview("offline-demo", broadcast)
    steps = b_preview["steps"]
    assert len(steps) == 4 * 3 + 1
    assert "steps" not in b_preview["parameters"]
    _, saved = native_plan.claim(b_preview["plan_id"], True)
    assert saved["steps"] == steps
    assert steps[-1]["op"] == "perform"
    assert steps[-1]["command"] == "Rfc2889SetupBroadcastFrameForwardingTest"


def test_readback_handles_bind_parent_config_override_consumed_and_negative_hex(
    tmp_path: Path,
) -> None:
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1", "1/2"],
        "steps": [
            {"name": "gen", "object_type": "EmulatedDeviceGenParams",
             "attributes": {"Count": 1}, "targets": {"SelectedPort": ["port1"]}},
            {"name": "dev", "object_type": "EmulatedDevice",
             "attributes": {"Name": "Before", "Active": True},
             "targets": {"AffiliationPort": ["port1"]}},
            {"op": "config", "ref": "dev",
             "attributes": {"Name": "After", "Active": False},
             "targets": {"AffiliationPort": ["port2"]}},
            {"op": "perform", "command": "DeviceGenConfigExpand",
             "args": {"DeleteExisting": "NO"}, "refs": {"GenParams": ["gen"]}, "bind": "expanded"},
            {"name": "eth", "object_type": "EthIIIf", "parent": "expanded",
             "attributes": {"SourceMac": "02:00:00:00:00:99"}},
        ],
    })
    preview = native_plan.preview("offline-demo", plan)
    _, params = native_plan.claim(preview["plan_id"], True)
    full = tmp_path / "config.xml"
    full.write_text(
        '''<StcSystem id="1">
          <Project id="2">
            <Port id="3" Location="//offline-demo/1/1"/>
            <Port id="4" Location="//offline-demo/1/2">
              <Relation type="AffiliationPort" source="5"/>
            </Port>
            <EmulatedDevice id="5" Name="After" Active="FALSE" LocalActive="FALSE"/>
            <EmulatedDevice id="6">
              <EthIIIf id="7" SourceMac="02:00:00:00:00:99"/>
            </EmulatedDevice>
          </Project>
        </StcSystem>''',
        encoding="utf-8",
    )
    (tmp_path / "1.consumed").write_text("", encoding="utf-8")
    ET.ElementTree(ET.Element("EmulatedDevice", {"id": "5"})).write(
        tmp_path / "2.xml", encoding="utf-8"
    )
    ET.ElementTree(ET.Element("EmulatedDevice", {"id": "6"})).write(
        tmp_path / "perform-4-1.xml", encoding="utf-8"
    )
    ET.ElementTree(ET.Element("EmulatedDevice", {"id": "6"})).write(
        tmp_path / "bind-4-1.xml", encoding="utf-8"
    )
    ET.ElementTree(ET.Element("EthIIIf", {"id": "7"})).write(
        tmp_path / "5.xml", encoding="utf-8"
    )

    meta = native_xml.check_objects_export(full, params, tmp_path)
    assert meta == {
        "consumed_aliases": ["gen"],
        "created_by_perform": {"4": ["EmulatedDevice"]},
        "unverified_args": [
            "DeviceGenConfigExpand.DeleteExisting",
            "DeviceGenConfigExpand.GenParams",
        ],
    }
    assert native_xml._semantic_value("Offset", "s32", "-0x10") == [
        native_xml.Decimal(-16)
    ]


def test_extended_interface_types_and_labs_profile_validation() -> None:
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "dev", "object_type": "EmulatedDevice",
             "targets": {"AffiliationPort": ["port1"]}},
            {"name": "eth", "object_type": "EthIIIf", "parent": "dev"},
            {"name": "vxlan", "object_type": "VxlanIf", "parent": "dev",
             "targets": {"StackedOnEndpoint": ["eth"]}},
        ],
    })
    assert native_plan.preview("offline-demo", plan)["state"] == "awaiting_user_confirmation"

    labs = runs.labs()
    assert "offline-demo" in labs
    assert labs["offline-demo"]["mode"] == "offline"
    assert runs.validate_lab("offline-demo", ["1/1"], "offline") == "192.0.2.10"
    with pytest.raises(ValueError, match="configured for mode='offline'"):
        runs.validate_lab("offline-demo", ["1/1"], "live")


@pytest.mark.parametrize(
    ("object_type", "attributes"),
    [
        ("Rfc2889ErroredFramesFilteringConfig", {"ExternalProcessCommand": "calc.exe"}),
        ("Rfc2889ErroredFramesFilteringConfig", {"RunExternalProcessBeforeTraffic": True}),
        ("ConvergenceGenParams", {"CommandLine": "cmd /c whoami"}),
        ("ConvergenceGenParams", {"CommandArguments": "-c id"}),
        ("ConvergenceGenParams", {"CommandWorkingDir": "C:\\temp"}),
        ("VqAnalyzerGenParams", {"DatabaseFileName": "..\\..\\pwn.db"}),
        ("RsvpFrrGenParams", {"WorkingDir": "C:\\temp"}),
        ("Ieee80211AccessPointProfile", {"TlsPrivateKeyFilePath": "C:\\key.pem"}),
    ],
)
def test_policy_blocks_external_process_and_host_path_attributes(
    object_type: str, attributes: dict
) -> None:
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{"name": "obj", "object_type": object_type, "attributes": attributes}],
    })
    with pytest.raises(ValueError, match="not allowed"):
        native_plan.preview("offline-demo", plan)


def test_perform_args_rejects_lists_on_scalar_args_and_accepts_list_args() -> None:
    bad_scalar_list = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{
            "op": "perform",
            "command": "Rfc2889SetupErroredFramesFilteringTest",
            "args": {"Duration": [10, 20]},
        }],
    })
    with pytest.raises(ValueError, match="non-empty list"):
        native_plan.preview("offline-demo", bad_scalar_list)

    ok_lists = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"op": "perform", "command": "DeviceCreate",
             "args": {"IfStack": ["EthIIIf", "Ipv4If"], "IfCount": [1, 1]}},
            {"op": "perform", "command": "Rfc2889SetupErroredFramesFilteringTest",
             "args": {"LoadList": [10, 20]}},
        ],
    })
    assert native_plan.preview("offline-demo", ok_lists)["state"] == "awaiting_user_confirmation"


def test_list_string_heuristic_does_not_match_substring_listen_and_plan_guards() -> None:
    bad_ip_list = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "dev", "object_type": "EmulatedDevice",
             "targets": {"AffiliationPort": ["port1"]}},
            {"name": "eth", "object_type": "EthIIIf", "parent": "dev"},
            {"name": "v6", "object_type": "Ipv6If", "parent": "dev",
             "attributes": {"LastEntry": "1 2"},
             "targets": {"StackedOnEndpoint": ["eth"]}},
        ],
    })
    with pytest.raises(ValueError, match="single numeric value"):
        native_plan.preview("offline-demo", bad_ip_list)

    bad_dup = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{
            "name": "dev",
            "object_type": "EmulatedDevice",
            "targets": {"AffiliationPort": ["port1", "port1"]},
        }],
    })
    with pytest.raises(ValueError, match="Duplicate target aliases"):
        native_plan.preview("offline-demo", bad_dup)

    with pytest.raises(ValueError, match="String should match pattern"):
        native_plan.Objects.model_validate({
            "kind": "objects",
            "ports": ["0/0"],
            "steps": [{"name": "dev", "object_type": "EmulatedDevice"}],
        })

    bad_mac = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{
            "name": "eth",
            "object_type": "EthIIIf",
            "parent": "port1",
            "attributes": {"SourceMac": "02:00-00:00-00:01"},
        }],
    })
    with pytest.raises(ValueError, match="valid MAC"):
        native_plan.preview("offline-demo", bad_mac)

    parentless_under_bind = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "gen", "object_type": "EmulatedDeviceGenParams",
             "targets": {"SelectedPort": ["port1"]}},
            {"op": "perform", "command": "DeviceGenConfigExpand",
             "args": {"DeleteExisting": "NO"}, "refs": {"GenParams": ["gen"]}, "bind": "devs"},
            {"name": "cap", "object_type": "StcSystem", "parent": "devs"},
        ],
    })
    with pytest.raises(ValueError, match="Allowed parents: \\[\\]"):
        native_plan.preview("offline-demo", parentless_under_bind)

    cap_under_bind = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "gen", "object_type": "EmulatedDeviceGenParams",
             "targets": {"SelectedPort": ["port1"]}},
            {"op": "perform", "command": "DeviceGenConfigExpand",
             "args": {"DeleteExisting": "NO"}, "refs": {"GenParams": ["gen"]}, "bind": "devs"},
            {"name": "cap", "object_type": "AutomationOptions", "parent": "devs"},
        ],
    })
    with pytest.raises(ValueError, match="Allowed parents: \\[\\]"):
        native_plan.preview("offline-demo", cap_under_bind)


def test_errored_filtering_readback_handles_scalar_string_list_bursts_and_missing_attr(
    tmp_path: Path,
) -> None:
    def run_errored_readback(args: dict, xml_attrs: dict[str, str]) -> dict:
        plan = native_plan.Objects.model_validate({
            "kind": "objects",
            "ports": ["1/1"],
            "steps": [{
                "op": "perform",
                "command": "Rfc2889SetupErroredFramesFilteringTest",
                "args": args,
            }],
        })
        preview = native_plan.preview("offline-demo", plan)
        _, params = native_plan.claim(preview["plan_id"], True)
        attr_text = " ".join(f'{k}="{v}"' for k, v in xml_attrs.items())
        full = tmp_path / "config.xml"
        full.write_text(
            f'''<StcSystem id="1">
              <Project id="2">
                <Port id="3" Location="//offline-demo/1/1"/>
                <Rfc2889ErroredFramesFilteringConfig id="4" {attr_text}/>
              </Project>
            </StcSystem>''',
            encoding="utf-8",
        )
        return native_xml.check_objects_export(full, params, tmp_path)

    for load_list in (50, "10 20", [10, 20]):
        meta = run_errored_readback(
            {
                "EnableCrc": True,
                "DurationMode": "BURSTS",
                "Duration": 500,
                "BurstSize": 2,
                "Crc": 64,
                "Undersize": 63,
                "Oversize": 1523,
                "LoadList": load_list,
                "LoadUnits": "PERCENT_LINE_RATE",
                "NumOfTrials": 1,
                "TrafficPattern": "MESH",
            },
            {
                "EnableCrc": "TRUE",
                "DurationMode": "BURSTS",
                "DurationBursts": "500",
                "BurstSize": "2",
                "Crc": "64",
                "Undersize": "63",
                "Oversize": "1523",
                "LoadType": "CUSTOM",
                "CustomLoadList": (
                    " ".join(map(str, load_list)) if isinstance(load_list, list) else str(load_list)
                ),
                "LoadUnits": "PERCENT_LINE_RATE",
                "NumOfTrials": "1",
            },
        )
        assert meta["unverified_args"] == ["Rfc2889SetupErroredFramesFilteringTest.TrafficPattern"]

    with pytest.raises(ValueError, match="missing from XML"):
        run_errored_readback({"EnableCrc": True}, {"DurationMode": "SECONDS"})


def test_runs_marks_xml_fields_verified_false_when_unverified_args_remain(
    monkeypatch, tmp_path: Path
) -> None:
    pending = tmp_path / "pending.xml"
    pending.write_text(
        '''<StcSystem id="1">
          <Project id="2">
            <Port id="3" Location="//offline-demo/1/1">
              <Relation type="AffiliationPort" source="4"/>
            </Port>
            <EmulatedDevice id="4"/>
          </Project>
        </StcSystem>''',
        encoding="utf-8",
    )
    (tmp_path / "1.xml").write_text('<EmulatedDevice id="4"/>', encoding="utf-8")
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "dev", "object_type": "EmulatedDevice",
             "targets": {"AffiliationPort": ["port1"]}},
            {"op": "perform", "command": "DeviceGenConfigExpand", "args": {"DeleteExisting": "NO"}},
        ],
    })
    _, params = native_plan.claim(native_plan.preview("offline-demo", plan)["plan_id"], True)
    sanity = runs._verify_export("native", pending, params, tmp_path)
    assert sanity["unverified_args"] == ["DeviceGenConfigExpand.DeleteExisting"]
    assert sanity["xml_fields_verified"] is False
