"""Exercise the registered stdio service and native plan confirmation."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from spirent_mcp import native_plan, runs, server

BENCHMARK_TOOLS = {"stc_rfc2544", "stc_rfc2889", "stc_traffic", "stc_protocol"}
EXPECTED_TOOLS = BENCHMARK_TOOLS | {
    "stc_labs", "stc_methods", "stc_status", "stc_stop", "stc_panic", "stc_api",
}
BROADCAST = {
    "kind": "broadcast_forwarding", "ports": ["1/1", "1/2", "1/3"],
    "frame_sizes": [128], "duration_sec": 60, "min_pct": 10,
    "initial_pct": 50, "max_pct": 90,
}


def test_real_stdio_surface_and_offline_guards():
    async def exercise():
        root = Path(__file__).resolve().parents[1]
        config = StdioServerParameters(
            command=sys.executable, args=["-m", "spirent_mcp"], cwd=root,
            env={"PYTHONPATH": str(root / "src"),
                 "STC_LABS_FILE": str(root / "config/labs.json")},
        )
        async with stdio_client(config) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = {row.name: row.inputSchema for row in (await client.list_tools()).tools}
            assert tools.keys() == EXPECTED_TOOLS

            async def call(name, **arguments):
                result = await client.call_tool(name, arguments)
                assert not result.isError, result.content
                return result.structuredContent

            labs = await call("stc_labs")
            assert not labs["can_add_local_lab"]
            blocked = await client.call_tool("stc_labs", {
                "action": "add", "chassis": "192.0.2.45", "ports": ["2/1"],
                "confirmed_by_user": True,
            })
            assert blocked.isError and "STC_LABS_FILE" in blocked.content[0].text
            assert labs["available_modes"] == ["offline"]
            assert labs["supports_custom_chassis_in_live"] is False
            assert labs["labs"]["offline-demo"]["ports"] == ["1/1", "1/2", "1/3", "1/4"]
            demo = labs["labs"]["offline-demo"]
            assert demo["port_speed_bps"] == dict.fromkeys(demo["ports"])
            eight = labs["labs"]["offline-8"]
            assert eight["ports"] == [f"1/{i}" for i in range(1, 9)]
            assert eight["port_speed_bps"] == dict.fromkeys(eight["ports"])
            methods = await call("stc_methods")
            assert methods["supports_custom_chassis_in_live"] is False
            assert set(methods["methods"]) == BENCHMARK_TOOLS
            assert "throughput" in methods["methods"]["stc_rfc2544"]
            assert "$defs" not in str(methods)
            detailed = await call("stc_methods", detail=True)
            assert detailed["methods"] == {name: tools[name] for name in BENCHMARK_TOOLS}
            assert methods["broadcast"]["requires_user_confirmed_plan"] is True
            index = await call("stc_methods", methodology="*")
            keys = [k for group in index["groups"].values() for k in group]
            assert len(set(keys)) == len(keys) == index["total"] == 75
            assert set(index["offline_plans"]).isdisjoint(index["catalog_only"])
            assert set(index["offline_plans"]) | set(index["catalog_only"]) == set(keys)
            assert "settings" not in index
            assert "DDOS" in index["catalog_only"]
            if "NFVI_ANALYTICS" in index["offline_plans"]:
                nfvi = await call("stc_methods", methodology="NFVI_ANALYTICS")
                assert nfvi["port_groups"] == [] and nfvi["settings"] == {}
                assert "ports=[]" in nfvi["offline_scope"]
                assert nfvi["offline_controls"] == {
                    "EnableResourceCheck": False, "EnableSequencerStart": False,
                    "machine_bindings": [], "resource_bindings": [],
                }
                plan = await call("stc_api", request={
                    "action": "plan", "lab": "offline-demo", "mode": "offline",
                    "plan": {"kind": "methodology", "methodology": "NFVI_ANALYTICS",
                             "ports": [], "settings": {}},
                })
                assert plan["parameters"]["ports"] == []
                assert plan["steps"][0]["offline_session_ports"] == ["1/1"]
            if "Y1564TEST" in index["offline_plans"]:
                y = await call("stc_methods", methodology="Y1564TEST")
                full = await call("stc_methods", methodology="Y1564TEST", fields=["SvcList"])
                summary = y["settings"]["SvcList"]
                spec = full["settings"]["SvcList"]
                assert summary["default"] == spec["default"]
                assert summary["column_names"] == [c["property"] for c in spec["columns"]]
            if "PING_TEST" in index["offline_plans"]:
                ping = await call("stc_methods", methodology="PING_TEST")
                assert ping["settings"]["PingConfiguration"]["type"] == "TABLE"
                assert len(ping["port_groups"]) == 2
                m = await call("stc_api", request={
                    "action": "plan", "lab": "offline-demo",
                    "plan": {"kind": "methodology", "methodology": "PING_TEST",
                             "ports": ["1/2", "1/1"], "settings": {
                                 "PingConfiguration": [["192.0.2.1", "192.0.2.2", 1, 2]]
                             }},
                })
                assert m["state"] == "awaiting_user_confirmation"
                assert m["parameters"]["ports"] == ["1/2", "1/1"]
            route = await call("stc_methods", methodology="#27")
            assert "methods" not in route and "state" not in route
            assert route["routes"][0]["kind"] == "ospf_fib_search"
            if "PPPOXRATE" in index["offline_plans"]:
                head = await call("stc_methods", methodology="PPPOXRATE")
                full = await call("stc_methods", methodology="PPPOXRATE", detail=True)
                assert 0 < len(head["settings"]) < head["setting_count"] == len(full["settings"])
                specs = await call("stc_methods", methodology="PPPOXRATE", fields=["IpVersion"])
                assert specs["settings"] == {"IpVersion": full["settings"]["IpVersion"]}
                pp = await call("stc_api", request={
                    "action": "plan", "lab": "offline-demo",
                    "plan": {"kind": "methodology", "methodology": "PPPOXRATE",
                             "ports": ["1/1", "1/2"], "settings": {"TrafficLoad": 15}},
                })
                assert pp["effective_settings"]["TrafficLoad"] == 15
                assert pp["effective_settings"]["IpVersion"] == "IPv4"
                assert pp["parameters"]["settings"] == {"TrafficLoad": 15}
                for args in ({"fields": ["IpVersion"]},
                             {"fields": ["UnknownField"], "methodology": "PPPOXRATE"}):
                    assert (await client.call_tool("stc_methods", args)).isError
            assert route["matches"]["RTRSCALEOSPFV2"]["base"] == "RTRSCALE"
            assert route["matches"]["RTRSCALEBGP"]["base"] == "RTR_ROUTE_SCALE"
            exact = await call("stc_methods", methodology="rtrscale")
            assert list(exact["matches"]) == ["RTRSCALE"]
            missing = await call("stc_methods", methodology="NO_SUCH_PACKAGE")
            assert missing["matches"] == {}
            traffic_schema = tools["stc_traffic"]
            expect_desc = traffic_schema["$defs"]["Traffic"]["properties"]["expect"]["description"]
            assert "transmit-only" in expect_desc
            assert "receive" in expect_desc and "silent" in expect_desc
            rfc2544_schema = tools["stc_rfc2544"]
            stream_desc = rfc2544_schema["$defs"]["RFC2544"]["properties"]["stream"]["description"]
            assert "IPv4" in stream_desc and "IPv6" in stream_desc and "L4" in stream_desc

            matches = await call("stc_api", request={"action": "search", "query": "broadcast"})
            assert "Rfc2889BroadcastFrameForwardingConfig" in matches["matches"]
            described = await call(
                "stc_api",
                request={"action": "describe", "query": "Rfc3918SetupJoinLeaveLatencyTest"},
            )
            assert described["name"] == "Rfc3918SetupJoinLeaveLatencyTest"
            assert described["performable_in_plan"] is True

            plan = await call("stc_api", request={
                "action": "plan", "lab": "offline-demo", "plan": BROADCAST,
            })
            assert plan["state"] == "awaiting_user_confirmation"
            params = plan["parameters"].copy()
            endpoints = params.pop("endpoints")
            assert "steps" not in params
            steps = plan["steps"]
            assert params == BROADCAST
            assert len(steps) == 4 * len(BROADCAST["ports"]) + 1
            assert steps[-1]["op"] == "perform"
            assert steps[-1]["command"] == "Rfc2889SetupBroadcastFrameForwardingTest"
            assert set(endpoints) == set(BROADCAST["ports"])
            for field in ("mac", "ipv4"):
                assert len({e[field] for e in endpoints.values()}) == len(BROADCAST["ports"])
            for confirmation in (False, "true", "yes", 1):
                denied = await client.call_tool("stc_api", {"request": {
                    "action": "confirm", "plan_id": plan["plan_id"],
                    "confirmed_by_user": confirmation,
                }})
                assert denied.isError, confirmation

            for confirmed_flag in (False, True):
                live = await client.call_tool("stc_rfc2544", {
                    "lab": "offline-demo", "mode": "live", "confirmed_by_user": confirmed_flag,
                    "params": {"ports": ["1/1", "1/2"], "test_type": "throughput"},
                })
                assert live.isError
            for name in BENCHMARK_TOOLS:
                assert tools[name]["properties"]["mode"]["enum"] == ["offline", "live"]
                assert tools[name]["properties"]["mode"]["default"] == "offline"
                assert "confirmed_by_user" in tools[name]["properties"]
                assert tools[name]["properties"]["include_charts"]["default"] is True
                assert tools[name]["properties"]["save_raw_results"]["default"] is True
            assert await call("stc_status") == {"active_in_this_service": []}
            assert await call("stc_panic") == {"mode": "offline", "runs": []}
            unknown = await client.call_tool("stc_stop", {"run_id": "not-a-run"})
            assert unknown.isError

    asyncio.run(asyncio.wait_for(exercise(), timeout=20))


def test_bind_peers_checks_current_inventory_and_preserves_local_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "LOCAL_LABS", tmp_path)
    monkeypatch.delenv("STC_LABS_FILE", raising=False)
    ip = "192.0.2.45"
    ports = ["2/1", "2/2"]
    pairs = {"2/1": ["R1", "Gi0/0"], "2/2": ["R2", "Gi0/0"]}
    read = Mock(return_value={"ports": [
        dict(port=p, peer_chassis=ch, peer_port=iface, peer_alive="true",
             available_for_live=False, reason="peer_not_registered")
        for p, (ch, iface) in pairs.items()
    ]})
    monkeypatch.setattr(runs, "_read_chassis", read)
    name = runs.add_lab(ip, ports, True)["name"]
    read.assert_not_called()
    assert "bind_peers" in runs.probe_chassis(ip)["peer_guidance"]
    args = dict(action="bind_peers", chassis=ip, expected_peers=pairs)
    preview = asyncio.run(server.stc_labs(**args))
    assert not preview["peer_binding"]["saved"]
    assert "expected_peers" not in runs.labs()[name]
    read.return_value["ports"][1]["peer_alive"] = "false"
    with pytest.raises(ValueError, match="Peer mismatch"):
        asyncio.run(server.stc_labs(**args, confirmed_by_user=True))
    assert "expected_peers" not in runs.labs()[name]
    read.return_value["ports"][1]["peer_alive"] = "true"
    for port, pair in pairs.items():
        assert runs.bind_peers(ip, {port: pair}, True)["saved"]
    assert runs.labs()[name]["ports"] == ports
    assert runs.labs()[name]["expected_peers"] == pairs
    read.reset_mock()
    with pytest.raises(runs.MCPError):
        runs.bind_peers(ip, {"1/1": ["R3", "Gi0/0"]}, True)
    monkeypatch.setenv("STC_LABS_FILE", str(tmp_path / "external.json"))
    with pytest.raises(ValueError, match="STC_LABS_FILE"):
        runs.bind_peers(ip, pairs, True)
    read.assert_not_called()


def test_add_local_lab_via_stdio_survives_restart(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    config = StdioServerParameters(
        command=sys.executable, args=["-m", "spirent_mcp"], cwd=root,
        env={"PYTHONPATH": str(root / "src"), "LOCALAPPDATA": str(tmp_path)},
    )
    ip = "192.0.2.45"
    ports = [f"2/{i}" for i in range(1, 17)]
    add = {"action": "add", "chassis": ip, "ports": ports}
    directory = tmp_path / "SpirentSTCMCP/labs"

    async def exercise():
        async with stdio_client(config) as streams, ClientSession(*streams) as client:
            await client.initialize()
            preview = (await client.call_tool("stc_labs", add)).structuredContent
            assert preview["can_add_local_lab"] and not preview["lab_addition"]["saved"]
            assert preview["available_modes"] == ["offline"]
            for invalid in ({"ports": []}, {"ports": ["2/0"]}, {"ports": ["2/1", "2/1"]},
                            {"chassis": "../lab"}, {"chassis": "127.0.0.1"},
                            {"action": "list"}, {"confirmed_by_user": "true"}):
                res = await client.call_tool("stc_labs", {**add, "confirmed_by_user": True,
                                                          **invalid})
                assert res.isError, invalid
            assert not directory.exists()
            saved = await client.call_tool("stc_labs", {**add, "confirmed_by_user": True})
            assert not saved.isError, saved.content
            assert saved.structuredContent["lab_addition"]["saved"]
            assert "chassis_inventory" not in saved.structuredContent

        async with stdio_client(config) as streams, ClientSession(*streams) as client:
            await client.initialize()
            duplicate = await client.call_tool("stc_labs", {
                **add, "confirmed_by_user": True, "ports": ["1/1"],
            })
            assert duplicate.isError
            result = (await client.call_tool("stc_labs", {})).structuredContent
            assert result["available_modes"] == ["offline", "live"]
            assert set(result["labs"]) == {"offline-demo", "offline-8", f"live-{ip}"}
            assert result["labs"][f"live-{ip}"]["ports"] == ports

    asyncio.run(exercise())
    monkeypatch.setattr(runs, "LOCAL_LABS", directory)
    monkeypatch.delenv("STC_LABS_FILE", raising=False)
    assert runs.validate_lab(ip, ["2/16"], "live") == ip
    with pytest.raises(runs.MCPError, match="not in lab allowlist"):
        runs.validate_lab(f"live-{ip}", ["1/1"], "live")


def test_confirm_consumes_exact_preview_once(monkeypatch):
    runner = Mock(return_value={"state": "exported"})
    monkeypatch.setattr(runs, "run", runner)

    async def exercise():
        preview = server.Preview(action="plan", lab="offline-demo", plan=BROADCAST)
        result = await server.stc_api(preview)
        runner.assert_not_called()
        request = server.Confirm(
            action="confirm", plan_id=result["plan_id"], confirmed_by_user=True,
        )
        with pytest.raises(ValueError, match="explicit confirmation"):
            await server.stc_api(request.model_copy(update={"confirmed_by_user": False}))
        runner.assert_not_called()
        assert await server.stc_api(request) == {"state": "exported"}
        runner.assert_called_once_with(
            "native", "offline-demo", {**result["parameters"], "steps": result["steps"]},
            "offline",
            include_charts=True, save_raw_results=True,
        )
        with pytest.raises(ValueError, match="already used"):
            await server.stc_api(request)
        runner.assert_called_once()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("updates", "error"),
    [
        ({"parent": "port1"}, "Invalid alias or parent"),
        ({"attributes": {"Nonexistent": "value"}}, "Unknown writable attribute"),
        ({"targets": {"AffiliationPort": ["port2"]}}, "Unknown relation or target"),
    ],
)
def test_native_plan_rejects_steps_outside_catalog(updates, error):
    plan = native_plan.Objects(kind="objects", ports=["1/1"], steps=[
        {"name": "device", "object_type": "EmulatedDevice", **updates},
    ])
    with pytest.raises(ValueError, match=error):
        native_plan.preview("offline-demo", plan)


def test_old_methodology_receipt_reconciles_conflicts_without_rewriting(monkeypatch, tmp_path):
    monkeypatch.setattr(runs, "RUNS", tmp_path)
    folder = tmp_path / "20261216T000000Z-123456abcdef"
    folder.mkdir()
    original = {"method": "methodology", "state": "exported", "sanity": {
        "xml_fields_verified": True, "different_defaults": ["IpVersion"],
    }}
    path = folder / "results.json"
    runs.save_json(path, original)
    before = path.read_bytes()
    result = server.stc_status(folder.name)
    assert result["state"] == "exported"
    assert result["sanity"]["xml_fields_verified"] is False
    assert result["sanity"]["xml_verification"] == "mismatch"
    assert result["sanity"]["different_defaults"] == ["IpVersion"]
    assert path.read_bytes() == before
