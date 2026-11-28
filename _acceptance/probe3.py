import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "_acceptance" / "probe3"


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


def brief(data, keys):
    print(json.dumps({k: data.get(k) for k in keys}, ensure_ascii=False, default=str)[:2500])


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "stc_orchestrator.mcp_server"],
                                   env=env(), cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            call = lambda tool, **kw: session.call_tool(tool, kw)

            hold = payload(await call("stc_orch_prepare",
                                      requirement="IPv4 BGP 建邻并保持期间做工程固定流量，"
                                                  "机箱 192.0.2.10，端口 1/1/1、1/1/2，"
                                                  "帧长 64 字节，10 秒，1000fps",
                                      out_dir=str(OUT / "hold")))
            print("=" * 70)
            print("Protocol-hold prepare:", brief(hold, ["ok", "error", "route", "recipe"]))
            case = hold.get("case") or {}
            print(" recipe=", (case.get("execution") or {}).get("recipe"),
                  "keys=", sorted(case.keys())[:20])
            print(" steps=", json.dumps(case.get("steps"), ensure_ascii=False)[:600])

            ospf = payload(await call("stc_orch_run",
                                      requirement="OSPFv2 建邻并观测邻接，机箱 192.0.2.10，端口 1/1/1",
                                      fake=True, background=False,
                                      out_dir=str(OUT / "ospf")))
            print("=" * 70)
            print("OSPF single-port run:", brief(ospf, ["ok", "status", "route"]))
            continuation = ospf.get("continuation") or {}
            print(" continuation status=", continuation.get("status"),
                  " recipe=", ((continuation.get("arguments") or {}).get("answers") or {}).get("vendor_recipe", {}).get("name")
                  if isinstance((continuation.get("arguments") or {}).get("answers"), dict) else None)
            print(" continuation keys=", sorted(continuation.keys()))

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
                                          requirement="测地址学习速率，初始 128 fps，搜索最低 64 fps，搜索最高 512 fps",
                                          answers=learning_answers,
                                          out_dir=str(OUT / "learning")))
            lcase = learning.get("case") or {}
            print("=" * 70)
            print("Learning:", brief(learning, ["ok", "error"]))
            print(" recipe=", (lcase.get("execution") or {}).get("recipe"))
            print(" intent=", json.dumps(lcase.get("intent"), ensure_ascii=False)[:900])
            print(" execution keys=", sorted((lcase.get("execution") or {}).keys()))

            mesh = payload(await call("stc_orch_prepare",
                                      requirement="测全互联最大转发速率，负载20%，要求零丢包，"
                                                  "机箱 192.0.2.10，端口 1/1/1、1/1/2、1/1/3",
                                      answers={"metric": "forwarding_rate_curve"},
                                      out_dir=str(OUT / "mesh")))
            mcase = mesh.get("case") or {}
            print("=" * 70)
            print("Mesh:", brief(mesh, ["ok", "error"]))
            print(" route=", mcase.get("route"), "topology=",
                  (mcase.get("requirements") or {}).get("topology"))
            print(" step0=", json.dumps((mcase.get("steps") or [{}])[0], ensure_ascii=False)[:800])
            print(" assertions=", json.dumps(mcase.get("assertions"), ensure_ascii=False)[:400])
            print(" case keys=", sorted(mcase.keys())[:20])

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
            ccase = combined.get("case") or {}
            print("=" * 70)
            print("Combined:", brief(combined, ["ok", "error"]))
            print(" requirements=", json.dumps(ccase.get("requirements"), ensure_ascii=False)[:400])
            print(" answers=", json.dumps(ccase.get("answers"), ensure_ascii=False)[:600])
            print(" intent frames=", (ccase.get("intent") or {}).get("frame_sizes"),
                  " ips=", (ccase.get("intent") or {}).get("src_ip"),
                  (ccase.get("intent") or {}).get("dst_ip"))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
