import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "_acceptance" / "probe"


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


def show(name, data, keys=None):
    print("=" * 70)
    print(name)
    if keys:
        for key in keys:
            print(f"  {key}:", json.dumps(data.get(key), ensure_ascii=False, default=str)[:2000])
    else:
        text = json.dumps(data, ensure_ascii=False, default=str)
        print(text[:4000])


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "stc_orchestrator.mcp_server"],
                                   env=env(), cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            call = lambda tool, **kw: session.call_tool(tool, kw)

            base = {"chassis": "192.0.2.10", "tx_port": "1/1/1", "rx_ports": ["1/1/2"],
                    "dst_mac": "02:00:00:00:00:02"}

            # 1) MFR complete with src_mac + step
            mfr = payload(await call("stc_orch_ask",
                                     requirement="测一下交换机的最大转发速率",
                                     answers={**base, "src_mac": "02:00:00:00:00:01",
                                              "metric": "mfr", "mfr_step_fps": 1000}))
            show("MFR complete", mfr, ["ok", "complete", "intent", "questions", "assumptions",
                                       "requirements"])

            # 2) learning rate prepare (full payload)
            learning = payload(await call("stc_orch_prepare",
                                          requirement="测地址学习速率，初始 128 fps，搜索最低 64 fps，"
                                                      "搜索最高 512 fps，机箱 192.0.2.10，"
                                                      "端口 1/1/1、1/1/2、1/1/3",
                                          out_dir=str(OUT / "learning")))
            show("Learning prepare", learning)

            # 3) combined throughput + latency prepare
            combined = payload(await call("stc_orch_prepare",
                                          requirement="测 1000 字节 IPv4 吞吐量和工作点时延，"
                                                      "机箱 192.0.2.10，tx 1/1/1，rx 1/1/2，"
                                                      "目的 MAC 02:00:00:00:00:02，"
                                                      "源 IP 10.1.1.2，目的 IP 10.1.1.1",
                                          answers={"requirements": {
                                              "protocols": [], "address_family": "ipv4",
                                              "metrics": ["throughput", "latency"],
                                              "topology": "two_port_unidirectional",
                                              "constraints": []}},
                                          out_dir=str(OUT / "combined")))
            show("Combined prepare", combined,
                 ["ok", "case", "intent", "requirements", "plan", "error"])

            # 4) DHCP single port prepare
            dhcp = payload(await call("stc_orch_prepare",
                                      requirement="测试 DHCPv4 客户端地址获取与释放，"
                                                  "机箱 192.0.2.10，端口 1/1/1，客户端 2 个",
                                      out_dir=str(OUT / "dhcp")))
            show("DHCP single-port prepare", dhcp,
                 ["ok", "case", "intent", "error", "questions"])

            # 5) full mesh prepare with metric answer
            mesh = payload(await call("stc_orch_prepare",
                                      requirement="测全互联最大转发速率，负载20%，要求零丢包，"
                                                  "机箱 192.0.2.10，端口 1/1/1、1/1/2、1/1/3",
                                      answers={"metric": "forwarding_rate_curve"},
                                      out_dir=str(OUT / "mesh")))
            show("Full-mesh prepare", mesh,
                 ["ok", "case", "intent", "requirements", "error", "questions"])

            # 6) BGP route block discovery, explicit recipe hint
            bgp = payload(await call("stc_orch_run",
                                     requirement="BGP 本地路由块配置与邻接观测，"
                                                 "机箱 192.0.2.10，tx 1/1/1，rx 1/1/2",
                                     fake=True, background=False,
                                     out_dir=str(OUT / "bgp")))
            show("BGP run", bgp,
                 ["ok", "status", "route", "continuation", "case", "capability_gap", "next"])
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
