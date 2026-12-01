"""Verify generic native plan policy, validation guidance, and step readback."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from spirent_mcp import native_plan, native_xml


@pytest.mark.parametrize(
    "command",
    [
        "DeviceGenConfigExpand",
        "Rfc2889SetupBroadcastFrameForwardingTest",
        "Rfc2889SetupErroredFramesFilteringTest",
        "Rfc3918SetupJoinLeaveLatencyTest",
        "RoutingConvergenceSetup",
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
    ],
)
def test_policy_rejects_execution_session_and_file_commands(command: str) -> None:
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
    ],
)
def test_numeric_out_of_range_reports_bounds(steps: list[dict], expected_hint: str) -> None:
    plan = native_plan.Objects.model_validate({"kind": "objects", "ports": ["1/1"], "steps": steps})
    with pytest.raises(ValueError, match=expected_hint):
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


def test_config_on_port_alias_fails_with_guidance() -> None:
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [{"op": "config", "ref": "port1", "attributes": {"Name": "bad"}}],
    })
    with pytest.raises(ValueError, match="config applies only to created objects"):
        native_plan.preview("offline-demo", plan)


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
    steps = b_preview["parameters"]["steps"]
    assert len(steps) == 4 * 3 + 1
    assert steps == b_preview["steps"]
    assert steps[-1]["op"] == "perform"
    assert steps[-1]["command"] == "Rfc2889SetupBroadcastFrameForwardingTest"


def test_readback_handles_consumed_config_and_perform_files(tmp_path: Path) -> None:
    plan = native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "gen", "object_type": "EmulatedDeviceGenParams",
             "attributes": {"Count": 1}, "targets": {"SelectedPort": ["port1"]}},
            {"name": "dev", "object_type": "EmulatedDevice",
             "targets": {"AffiliationPort": ["port1"]}},
            {"op": "config", "ref": "dev", "attributes": {"Active": False}},
            {"op": "perform", "command": "DeviceGenConfigExpand",
             "args": {"DeleteExisting": "NO"}, "refs": {"GenParams": ["gen"]}, "bind": "expanded"},
        ],
    })
    preview = native_plan.preview("offline-demo", plan)
    _, params = native_plan.claim(preview["plan_id"], True)
    full = tmp_path / "config.xml"
    full.write_text(
        '''<StcSystem id="1">
          <Project id="2">
            <Port id="3" Location="//offline-demo/1/1">
              <Relation type="AffiliationPort" source="4"/>
            </Port>
            <EmulatedDevice id="4" Active="FALSE" LocalActive="FALSE"/>
            <EmulatedDevice id="5"/>
          </Project>
        </StcSystem>''',
        encoding="utf-8",
    )
    (tmp_path / "1.consumed").write_text("", encoding="utf-8")
    ET.ElementTree(ET.Element("EmulatedDevice", {"id": "4"})).write(tmp_path / "2.xml")
    ET.ElementTree(ET.Element("EmulatedDevice", {"id": "5"})).write(tmp_path / "perform-4-1.xml")

    meta = native_xml.check_objects_export(full, params, tmp_path)
    assert meta == {
        "consumed_aliases": ["gen"],
        "created_by_perform": {"4": ["EmulatedDevice"]},
        "unverified_args": [
            "DeviceGenConfigExpand.DeleteExisting",
            "DeviceGenConfigExpand.GenParams",
        ],
    }
