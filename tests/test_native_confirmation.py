"""Check native relationship validation and confirmation receipts."""

import asyncio
from typing import get_args
from unittest.mock import Mock

import pytest

from spirent_mcp import native_plan, runs, server


def test_native_lookup_marks_catalog_only_entries_and_preserves_search_names():
    result = native_plan.lookup("broadcastframeforwarding", exact=False)
    supported = "Rfc2889BroadcastFrameForwardingConfig"
    command = "Rfc2889SetupBroadcastFrameForwardingTest"
    assert supported in result["matches"]
    assert command in result["matches"]
    assert result["creatable_types"] == list(get_args(native_plan.ObjectType))
    assert result["creatable_in_plan"] == {
        name: name in result["creatable_types"] for name in result["matches"]
    }
    assert result["creatable_in_plan"][supported] is True
    assert result["creatable_in_plan"][command] is False

    for name in (supported, command):
        description = native_plan.lookup(name, exact=True)
        assert description == {
            **native_plan.catalog()[name],
            "creatable_in_plan": result["creatable_in_plan"][name],
            "creatable_types": result["creatable_types"],
        }
        assert "creatable_in_plan" not in native_plan.catalog()[name]


def object_stack() -> native_plan.Objects:
    return native_plan.Objects.model_validate({
        "kind": "objects",
        "ports": ["1/1"],
        "steps": [
            {"name": "device", "object_type": "EmulatedDevice",
             "targets": {"AffiliationPort": ["port1"]}},
            {"name": "eth", "object_type": "EthIIIf", "parent": "device"},
            {"name": "vlan", "object_type": "VlanIf", "parent": "device",
             "attributes": {"VlanId": 300}, "targets": {"StackedOnEndpoint": ["eth"]}},
            {"name": "ip", "object_type": "Ipv4If", "parent": "device",
             "attributes": {"Address": "192.168.30.2", "PrefixLength": 24},
             "targets": {"StackedOnEndpoint": ["vlan"]}},
        ],
    })


@pytest.mark.parametrize(
    "relation", ["StackedOnEndpoint", "OptionallyStackedOnEndpoint", "TopLevelIf"],
)
@pytest.mark.parametrize(
    ("alias", "target_type"),
    [("device", "EmulatedDevice"), ("port1", "Port"), ("project", "Project")],
)
def test_native_plan_rejects_ethernet_relation_to_noninterface(relation, alias, target_type):
    plan = object_stack()
    plan.steps[1].targets[relation] = [alias]
    with pytest.raises(ValueError, match=rf"{alias} \({target_type}\) for eth\.{relation}"):
        native_plan.preview("offline-demo", plan)


def test_native_plan_requires_port_as_affiliation_target():
    plan = object_stack()
    plan.steps[0].targets["AffiliationPort"] = ["project"]
    with pytest.raises(ValueError, match=r"project \(Project\) for device\.AffiliationPort"):
        native_plan.preview("offline-demo", plan)


def test_native_failure_keeps_original_receipt_and_requires_fresh_confirmation(monkeypatch):
    failure = {
        "state": "error",
        "run_id": "20261128T184311Z-4407aff8a18b",
        "error": "TestCenter rejected the configuration",
    }
    runner = Mock(return_value=failure)
    monkeypatch.setattr(runs, "run", runner)

    async def exercise():
        preview = server.Preview(action="plan", lab="offline-demo", plan=object_stack())
        original = await server.stc_api(preview)
        assert "fresh approval" in original["confirmation_guidance"]
        confirm = server.Confirm(
            action="confirm", plan_id=original["plan_id"], confirmed_by_user=True,
        )
        result = await server.stc_api(confirm)
        assert result == {
            **failure,
            "plan_id": original["plan_id"],
            "confirmation_guidance": (
                f"This plan ID has been consumed. {native_plan.CONFIRMATION_FAILURE_GUIDANCE}"
            ),
        }
        with pytest.raises(ValueError, match="already used.*Stop immediately"):
            await server.stc_api(confirm)
        revised = await server.stc_api(preview)
        assert revised["plan_id"] != original["plan_id"]
        with pytest.raises(ValueError, match="explicit confirmation.*Stop immediately"):
            await server.stc_api(confirm.model_copy(
                update={"plan_id": revised["plan_id"], "confirmed_by_user": False},
            ))
        runner.assert_called_once_with("native", "offline-demo", original["parameters"], "offline")

    asyncio.run(exercise())


def test_native_confirm_raised_error_preserves_cause_and_stop_guidance(monkeypatch):
    failure = OSError("TestCenter worker failed")
    monkeypatch.setattr(runs, "run", Mock(side_effect=failure))
    original = native_plan.preview("offline-demo", object_stack())
    confirm = server.Confirm(
        action="confirm", plan_id=original["plan_id"], confirmed_by_user=True,
    )

    with pytest.raises(RuntimeError, match="TestCenter worker failed") as raised:
        asyncio.run(server.stc_api(confirm))
    assert raised.value.__cause__ is failure
    assert "Stop immediately" in str(raised.value)
    assert "subsequent turn" in str(raised.value)
    with pytest.raises(ValueError, match="already used.*Stop immediately"):
        asyncio.run(server.stc_api(confirm))
