"""Check native relationship validation and confirmation receipts."""

import asyncio
from unittest.mock import Mock

import pytest

from spirent_mcp import native_plan, runs, server


def test_native_lookup_marks_catalog_only_entries_and_preserves_search_names():
    result = native_plan.lookup("broadcastframeforwarding", exact=False)
    supported = "Rfc2889BroadcastFrameForwardingConfig"
    command = "Rfc2889SetupBroadcastFrameForwardingTest"
    denied_command = "SaveAsXml"
    assert supported in result["matches"]
    assert command in result["matches"]
    assert "creatable_types" not in result
    assert result["creatable_in_plan"][supported] is True
    assert result["performable_in_plan"][command] is True

    type_desc = native_plan.lookup(supported, exact=True)
    assert "creatable_types" not in type_desc
    assert type_desc == {
        **native_plan.config_types()[supported],
        "creatable_in_plan": True,
    }
    assert "creatable_in_plan" not in native_plan.config_types()[supported]

    for name, expected in ((command, True), (denied_command, False)):
        cmd_desc = native_plan.lookup(name, exact=True)
        assert "creatable_types" not in cmd_desc
        assert cmd_desc == {
            **native_plan.commands()[name],
            "performable_in_plan": expected,
        }
        assert "performable_in_plan" not in native_plan.commands()[name]


def test_native_lookup_unknown_exact_names_object_and_suggests_search():
    with pytest.raises(ValueError, match="Unknown object") as raised:
        native_plan.lookup("DefinitelyNotAVendorObject", exact=True)
    assert 'use action="search"' in str(raised.value)


def test_native_unconfirmed_claim_raises_without_popping_plan():
    plan = native_plan.preview("offline-demo", object_stack())
    with pytest.raises(ValueError, match="explicit confirmation"):
        native_plan.claim(plan["plan_id"], False)
    lab, parameters = native_plan.claim(plan["plan_id"], True)
    assert lab == "offline-demo"
    assert parameters == {**plan["parameters"], "steps": plan["steps"]}


def test_native_expired_plan_is_popped_and_must_be_previewed_again(monkeypatch):
    plan = native_plan.preview("offline-demo", object_stack())
    monkeypatch.setattr(native_plan, "PENDING_TTL_SECONDS", 60)
    with native_plan._lock:
        stale = native_plan._pending[plan["plan_id"]]
        native_plan._pending[plan["plan_id"]] = native_plan.PlanEntry(
            stale.created_at - 61, stale.lab, stale.parameters,
        )
    with pytest.raises(ValueError, match="plan expired"):
        native_plan.claim(plan["plan_id"], True)
    with pytest.raises(ValueError, match="already used"):
        native_plan.claim(plan["plan_id"], True)


def test_native_pending_plans_are_capped_and_fifo_evicted():
    with native_plan._lock:
        native_plan._pending.clear()
    try:
        plan_ids = [
            native_plan.preview("offline-demo", object_stack())["plan_id"] for _ in range(33)
        ]
        with native_plan._lock:
            assert len(native_plan._pending) <= native_plan.PENDING_MAX
            assert isinstance(native_plan._pending[plan_ids[-1]], native_plan.PlanEntry)
        with pytest.raises(ValueError, match="already used"):
            native_plan.claim(plan_ids[0], True)
        assert native_plan.claim(plan_ids[-1], True)[0] == "offline-demo"
    finally:
        with native_plan._lock:
            native_plan._pending.clear()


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
        runner.assert_called_once_with(
            "native", "offline-demo", {**original["parameters"], "steps": original["steps"]},
            "offline",
            include_charts=True, save_raw_results=True,
        )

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


def test_native_plan_allows_primary_if_to_interface_and_rejects_noninterface():
    plan = object_stack()
    plan.steps.append(native_plan.Config(
        op="config",
        ref="device",
        targets={"TopLevelIf": ["ip"], "PrimaryIf": ["ip"]},
    ))
    preview = native_plan.preview("offline-demo", plan)
    assert preview["state"] == "awaiting_user_confirmation"

    bad = object_stack()
    bad.steps.append(native_plan.Config(
        op="config", ref="device", targets={"PrimaryIf": ["port1"]},
    ))
    with pytest.raises(ValueError, match=r"port1 \(Port\) for device\.PrimaryIf"):
        native_plan.preview("offline-demo", bad)
