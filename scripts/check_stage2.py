"""Run the stage 2 acceptance cases through the project's real MCP stdio entry."""
import argparse
import asyncio
import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from xml.etree import ElementTree

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from spirent_mcp.benchmark_xml import check_export

ROOT = Path(__file__).resolve().parents[1]
PORTS = ["1/1", "1/2"]
LAB = "offline-demo"
RFC = {
    "rfc2544": ["throughput", "latency", "frame_loss", "back_to_back"],
    "rfc2889": ["forwarding", "max_forwarding", "addr_caching", "addr_learning"],
}
CASES = {key: ("stc_" + group, {"ports": PORTS, "test_type": key})
         for group, keys in RFC.items() for key in keys}
CASES.update({
    "tagged": ("stc_rfc2544", {"ports": PORTS, "test_type": "throughput", "frame_sizes": [128, 512],
              "duration_sec": 60, "search": {"min_pct": 10, "start_pct": 50, "max_pct": 90},
              "stream": {"src_mac": "02:00:00:00:01:01", "dst_mac": "02:00:00:00:01:02",
                         "vlan_id": 120, "vlan_pcp": 3,
                         "src_ip": "192.0.2.11", "dst_ip": "192.0.2.22"}}),
    "monitor": ("stc_rfc2889", {"ports": [*PORTS, "1/3"], "test_type": "addr_caching"}),
    "vlan": ("stc_traffic", {"ports": PORTS, "streams": [{"tx_port": "1/1", "rx_ports": ["1/2"],
             "mac_src": "02:00:00:00:00:01", "mac_dst": "FF:FF:FF:FF:FF:FF", "vlan_id": 120,
             "rate_pps": 10, "frame_size": 128, "ether_type": "88B5"}]}),
    "bgp": ("stc_protocol", {"protocol": "bgp", "ports": ["1/1"], "port": "1/1",
            "local_as": 64512, "remote_as": 64513, "local_ip_addr": "192.0.2.2",
            "remote_ip_addr": "192.0.2.1", "next_hop_ip": "192.0.2.1", "netmask": 24,
            "local_router_id": "192.0.2.2"}),
    "ospf": ("stc_protocol", {"protocol": "ospf", "ports": ["1/1"], "port": "1/1",
             "intf_ip_addr": "192.0.2.2", "gateway_ip_addr": "192.0.2.1",
             "intf_prefix_length": 24, "router_id": "192.0.2.2", "area_id": "0.0.0.0",
             "network_type": "broadcast"}),
    "dhcp": ("stc_protocol", {"protocol": "dhcp", "ports": ["1/1"], "port": "1/1",
             "mac_addr": "02:00:00:00:00:01", "num_sessions": 4, "request_rate": 5,
             "release_rate": 5}),
})


async def call(client, name, **args):
    reply = await client.call_tool(name, args, read_timeout_seconds=timedelta(minutes=8))
    if reply.isError:
        raise ValueError(reply.content)
    return reply.structuredContent or json.loads(reply.content[0].text)


async def check(names, concurrency):
    server = StdioServerParameters(command=sys.executable, args=["-m", "spirent_mcp"],
                                   cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        tools = [tool.name for tool in (await client.list_tools()).tools]
        assert set(tools) == {"stc_labs", "stc_methods", "stc_rfc2544", "stc_rfc2889",
                              "stc_traffic", "stc_protocol", "stc_status", "stc_stop",
                              "stc_panic", "stc_api"}
        assert LAB in (await call(client, "stc_labs"))["labs"]
        assert (await call(client, "stc_methods"))["broadcast"]["requires_user_confirmed_plan"]
        preview = await call(client, "stc_api", request={"action": "plan", "lab": LAB, "plan": {
            "kind": "broadcast_forwarding", "ports": [*PORTS, "1/3"], "frame_sizes": [128],
            "duration_sec": 60, "min_pct": 10, "initial_pct": 50, "max_pct": 90}})
        assert preview["state"] == "awaiting_user_confirmation"
        rejected = await client.call_tool("stc_api", {"request": {"action": "confirm",
            "plan_id": preview["plan_id"], "confirmed_by_user": False}})
        assert rejected.isError
        assert (await call(client, "stc_panic"))["runs"] == []
        print("stdio: ten tools; local lab; broadcast plan awaits user confirmation", flush=True)
        if not names:
            packages = await call(client, "stc_labs", check_runtime=True)
            assert packages["runtime"]["ok"]
            tool, params = CASES["throughput"]
            tasks = [asyncio.create_task(call(client, tool, lab=LAB, params=params))
                     for _ in range(2)]
            for _ in range(80):
                ids = (await call(client, "stc_status"))["active_in_this_service"]
                if len(ids) == 2:
                    break
                await asyncio.sleep(0.05)
            states = [await call(client, "stc_status", run_id=key) for key in ids]
            queued = next(state["run_id"] for state in states if state["state"] == "queued")
            assert (await call(client, "stc_stop", run_id=queued))["state"] == "stopped"
            await call(client, "stc_panic")
            for result in await asyncio.gather(*tasks):
                assert result["state"] == "stopped"
                assert not (Path(result["directory"]) / "config.xml").exists()
            print("Stopped queued and active offline work; no XML was published.", flush=True)
            return
        limit = asyncio.Semaphore(concurrency)

        async def example(name):
            async with limit:
                tool, params = CASES[name]
                result = await call(client, tool, lab=LAB, mode="offline", params=params)
                if result.get("state") != "exported":
                    raise ValueError(f"{name}: {result}")
                assert result["sanity"]["xml_fields_verified"]
                assert result["verdict"] == "NOT_EVALUATED"
                folder = Path(result["directory"])
                for file in ("params.json", "config.xml", "results.json", "run.log"):
                    assert (folder / file).stat().st_size, file
                xml = (folder / "config.xml").read_bytes()
                ElementTree.fromstring(xml.decode("gbk"))
                assert b"5.18." in xml[:1200]
                assert "CONNECT {offline 1}" in (folder / "run.log").read_text(errors="replace")
                saved = await call(client, "stc_status", run_id=result["run_id"])
                assert saved["xml"] == result["xml"]
                if tool in {"stc_rfc2544", "stc_rfc2889"}:
                    check_export(folder / "config.xml", saved["params"])
                print(f"{name} {result['xml']}", flush=True)
                return result["xml"]

        results = await asyncio.gather(*(example(n) for n in names), return_exceptions=True)
        for name, result in zip(names, results, strict=True):
            if isinstance(result, BaseException):
                print(f"FAILED {name} {result}", flush=True)
        if any(isinstance(r, BaseException) for r in results):
            raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", help="case names, default: all")
    parser.add_argument("--controls-only", action="store_true",
                        help="Check cancellation of a real active export and a queued one")
    parser.add_argument("--concurrency", type=int, default=2, choices=range(1, 5))
    args = parser.parse_args()
    if set(args.cases) - CASES.keys():
        parser.error("Unknown case")
    asyncio.run(check([] if args.controls_only else args.cases or list(CASES), args.concurrency))
