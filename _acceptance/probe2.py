import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "_acceptance" / "probe2"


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

            for label, req in [
                ("BGP single-port", "BGP 本地路由块配置与邻接观测，机箱 192.0.2.10，端口 1/1/1"),
                ("BGP single-port tx", "BGP 本地路由块配置与邻接观测，机箱 192.0.2.10，tx 1/1/1"),
            ]:
                data = payload(await call("stc_orch_run", requirement=req,
                                          fake=True, background=False,
                                          out_dir=str(OUT / label.replace(" ", "_"))))
                print("=" * 70)
                print(label, "ok=", data.get("ok"), "status=", data.get("status"),
                      "route=", data.get("route"))
                print(" continuation:", json.dumps(data.get("continuation"),
                                                   ensure_ascii=False)[:1500])

            learning_answers = {
                "recipe": "vendor_rfc2889_address_learning_rate",
                "chassis": "192.0.2.10",
                "test_port": "1/1/1",
                "learning_port": "1/1/2",
                "monitor_port": "1/1/3",
                "aging_time_sec": 300,
                "mac_addr_count": 2000,
                "min_learning_rate_fps": 64,
                "initial_learning_rate_fps": 128,
                "max_learning_rate_fps": 512,
                "learning_rate_resolution_fps": 2,
                "frame_size": 64,
                "num_trials": 1,
                "acceptance": {"learning_rate_fps_min": 512},
            }
            learning = payload(await call("stc_orch_prepare",
                                          requirement="测地址学习速率，初始 128 fps，搜索最低 64 fps，搜索最高 512 fps",
                                          answers=learning_answers,
                                          out_dir=str(OUT / "learning")))
            print("=" * 70)
            print("Learning prepare ok=", learning.get("ok"), "error=",
                  json.dumps(learning.get("error"), ensure_ascii=False))
            case = learning.get("case") or {}
            print(" recipe=", (case.get("execution") or {}).get("recipe"),
                  "intent=", json.dumps(learning.get("intent"), ensure_ascii=False)[:600])

            dhcp_answers = {
                "recipe": "dhcpv4",
                "chassis": "192.0.2.10",
                "ports": ["1/1/1"],
                "mac_addr": "02:00:00:00:00:01",
                "num_sessions": 20,
                "request_rate": 100,
                "release_rate": 100,
                "bind_timeout_sec": 60,
                "release_timeout_sec": 20,
                "acceptance": {"min_bound_sessions": 20},
            }
            dhcp = payload(await call("stc_orch_prepare",
                                      requirement="测试 20 个 DHCPv4 客户端获取地址并释放",
                                      answers=dhcp_answers,
                                      out_dir=str(OUT / "dhcp")))
            print("=" * 70)
            print("DHCP prepare ok=", dhcp.get("ok"), "error=",
                  json.dumps(dhcp.get("error"), ensure_ascii=False))
            dhcp_case = dhcp.get("case") or {}
            print(" recipe=", (dhcp_case.get("execution") or {}).get("recipe"))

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
            case = combined.get("case") or {}
            case_path = Path((combined.get("files") or {}).get("case") or "")
            print("=" * 70)
            print("Combined prepare ok=", combined.get("ok"), "method=", case.get("method_id"))
            print(" parameters.metric=", (case.get("parameters") or {}).get("metric"))
            print(" case keys:", sorted(case.keys())[:30])
            if case_path.is_file():
                raw = json.loads(case_path.read_text(encoding="utf-8"))
                print(" case.json answers:", json.dumps(raw.get("answers"), ensure_ascii=False)[:800])
                print(" case.json requirements:", json.dumps(raw.get("requirements"), ensure_ascii=False)[:400])
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
