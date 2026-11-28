import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "_acceptance" / "probe4"


def env():
    e = dict(os.environ)
    e["PYTHONUTF8"] = "1"
    e["PYTHONPATH"] = str(ROOT / "orchestrator" / "src") + (
        os.pathsep + e["PYTHONPATH"] if e.get("PYTHONPATH") else "")
    return e


def payload(result):
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    for item in result.content:
        text = getattr(item, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"raw": text}
    return {"raw": repr(result)}


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "stc_orchestrator.mcp_server"],
                                   env=env(), cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            call = lambda tool, **kw: session.call_tool(tool, kw)

            ospf = payload(await call("stc_orch_run",
                                      requirement="OSPFv2 建邻并观测邻接，机箱 192.0.2.10，端口 1/1/1",
                                      fake=True, background=False,
                                      out_dir=str(OUT / "ospf")))
            print("OSPF:", json.dumps(ospf, ensure_ascii=False, default=str)[:3000])

            hold_answers = {
                "recipe": "bgp",
                "chassis": "192.0.2.10",
                "ports": ["1/1/1", "1/1/2"],
                "protocol_port": "1/1/1",
                "measurement": "traffic",
                "frame_size": 64,
                "duration_sec": 10,
                "src_mac": "02:00:00:00:00:01",
                "dst_mac": "02:00:00:00:00:02",
                "rate_pps": 1000,
                "bgp": {
                    "local_ip_addr": "10.1.1.2",
                    "remote_ip_addr": "10.1.1.1",
                    "next_hop_ip": "10.1.1.2",
                    "local_as": 65001,
                    "remote_as": 65002,
                    "local_router_id": "2.2.2.2",
                    "netmask": 30,
                },
            }
            hold = payload(await call("stc_orch_prepare",
                                      requirement="IPv4 BGP 建邻并保持期间做工程固定流量，"
                                                  "机箱 192.0.2.10，端口 1/1/1、1/1/2",
                                      answers=hold_answers,
                                      out_dir=str(OUT / "hold")))
            print("=" * 70)
            print("HOLD:", json.dumps({k: hold.get(k) for k in
                                      ["ok", "error", "route", "recipe", "questions"]},
                                     ensure_ascii=False)[:2000])
            case = hold.get("case") or {}
            print(" recipe=", (case.get("execution") or {}).get("recipe"))
            print(" steps=", json.dumps(case.get("steps"), ensure_ascii=False)[:800])

            learning_answers = {
                "recipe": "vendor_rfc2889_address_learning_rate",
                "chassis": "192.0.2.10", "test_port": "1/1/1",
                "learning_port": "1/1/2", "monitor_port": "1/1/3",
                "aging_time_sec": 300, "mac_addr_count": 2000,
                "min_learning_rate_fps": 64, "initial_learning_rate_fps": 128,
                "max_learning_rate_fps": 512, "learning_rate_resolution_fps": 2,
                "frame_size": 64, "num_trials": 1,
                "acceptance": {"learning_rate_fps_min": 512},
            }
            learning = payload(await call("stc_orch_prepare",
                                          requirement="测地址学习速率",
                                          answers=learning_answers,
                                          out_dir=str(OUT / "learning")))
            lcase = learning.get("case") or {}
            print("=" * 70)
            print("LEARNING execution:", json.dumps((lcase.get("execution") or {}),
                                                     ensure_ascii=False)[:3000])
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
