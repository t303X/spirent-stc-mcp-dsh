"""Independent offline acceptance for the 2026-11-15 23:18 release.

Drives the six ``stc_orch_*`` tools over a real stdio MCP session, covering the
offline scenarios listed in ``orchestrator/dsh-adapter/README.md`` section
"DSH 离线对话验收".  No chassis is touched: every execution uses ``fake=True``.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "_acceptance"
RUNS = OUT / "runs"
REQ_VAGUE = "测一下交换机的最大转发速率"
BASE_ANSWERS = {
    "chassis": "127.0.0.1",
    "tx_port": "1/1/1",
    "rx_ports": ["1/1/2"],
    "src_mac": "02:00:00:00:00:01",
    "dst_mac": "02:00:00:00:00:02",
    "frame_sizes": [64],
    "duration_sec": 0.2,
}
BGP_ANSWERS = {
    "local_ip_addr": "10.1.1.2", "remote_ip_addr": "10.1.1.1",
    "next_hop_ip": "10.1.1.2", "local_as": 65001, "remote_as": 65002,
    "local_router_id": "2.2.2.2", "netmask": 30,
}
HOLD_ANSWERS = {
    "recipe": "bgp", "chassis": "192.0.2.10", "ports": ["1/1/1", "1/1/2"],
    "protocol_port": "1/1/1", "measurement": "traffic", "frame_size": 64,
    "duration_sec": 10, "src_mac": "02:00:00:00:00:01",
    "dst_mac": "02:00:00:00:00:02", "rate_pps": 1000,
    "src_ip": "10.1.1.2", "dst_ip": "10.1.1.3", "bgp": BGP_ANSWERS,
}
LEARNING_ANSWERS = {
    "recipe": "vendor_rfc2889_address_learning_rate", "chassis": "192.0.2.10",
    "test_port": "1/1/1", "learning_port": "1/1/2", "monitor_port": "1/1/3",
    "aging_time_sec": 300, "mac_addr_count": 2000,
    "min_learning_rate_fps": 64, "initial_learning_rate_fps": 128,
    "max_learning_rate_fps": 512, "learning_rate_resolution_fps": 2,
    "frame_size": 64, "num_trials": 1,
    "acceptance": {"learning_rate_fps_min": 512},
}
DHCP_ANSWERS = {
    "recipe": "dhcpv4", "chassis": "192.0.2.10", "ports": ["1/1/1"],
    "mac_addr": "02:00:00:00:00:01", "num_sessions": 20,
    "request_rate": 100, "release_rate": 100, "bind_timeout_sec": 60,
    "release_timeout_sec": 20, "acceptance": {"min_bound_sessions": 20},
}
COMBINED_REQ = ("测 1000 字节 IPv4 吞吐量和工作点时延，机箱 192.0.2.10，"
                "tx 1/1/1，rx 1/1/2，目的 MAC 02:00:00:00:00:02，"
                "源 IP 10.1.1.2，目的 IP 10.1.1.1")
COMBINED_ANSWERS = {"requirements": {
    "protocols": [], "address_family": "ipv4",
    "metrics": ["throughput", "latency"],
    "topology": "two_port_unidirectional", "constraints": []}}
HLT_REQ = ("机箱 192.0.2.10 tx 1/1/1 rx 1/1/2 固定流量 "
           "源 MAC 02:00:00:00:00:01 目的 MAC 02:00:00:00:00:02 "
           "64 字节 10 秒 1000fps 测丢包率 要求零丢包")


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(ROOT / "orchestrator" / "src") + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def _payload(result) -> dict:
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    for item in result.content:
        text = getattr(item, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"ok": False, "raw": text}
    return {"ok": False, "raw": repr(result)}


async def _call(session: ClientSession, tool: str, **arguments) -> dict:
    return _payload(await session.call_tool(tool, arguments))


async def _wait_run(session: ClientSession, run_id: str, timeout: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = await _call(session, "stc_orch_status", run_id=run_id)
        if last.get("status") not in ("RUNNING", "STOPPING"):
            return last
        await asyncio.sleep(0.3)
    return last


def _record(records: list[dict], name: str, ok: bool, detail: str, payload=None) -> None:
    records.append({"scenario": name, "ok": bool(ok), "detail": detail, "payload": payload})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


def _case(payload: dict) -> dict:
    return payload.get("case") or {}


def _execution(case: dict) -> dict:
    return case.get("execution") or {}


def _questions(payload: dict) -> dict[str, dict]:
    return {q.get("field"): q for q in payload.get("questions") or []}


def _settings(case: dict) -> dict:
    steps = case.get("steps") or []
    if not steps:
        return {}
    params = (steps[0].get("args") or {}).get("params") or {}
    return params.get("settings") or {}


async def main() -> int:
    records: list[dict] = []
    RUNS.mkdir(parents=True, exist_ok=True)
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "stc_orchestrator.mcp_server"],
        env=_env(), cwd=str(ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = sorted(t.name for t in (await session.list_tools()).tools)
            expected = {
                "stc_orch_list_methods", "stc_orch_ask", "stc_orch_prepare",
                "stc_orch_run", "stc_orch_status", "stc_orch_stop",
            }
            _record(records, "S0 普通入口工具面", set(tools) == expected,
                    f"{len(tools)} tools: {tools}")

            methods = await _call(session, "stc_orch_list_methods")
            method_ids = {row.get("method_id") for row in methods.get("methods") or []}
            recipes = {row.get("recipe") for row in methods.get("vendor_recipes") or []}
            _record(records, "S1 方法卡与厂商配方",
                    methods.get("ok") is True and len(method_ids) >= 7
                    and {"rfc2544.throughput", "rfc2544.frame_loss_curve",
                         "rfc2544.back_to_back", "rfc2889.forwarding_rate"} <= method_ids
                    and {"traffic", "dhcpv4", "bgp", "ospf"} <= recipes
                    and any(str(name).startswith("vendor_") for name in recipes),
                    f"methods={len(method_ids)} recipes={sorted(recipes)}", methods)

            vague = await _call(session, "stc_orch_ask", requirement=REQ_VAGUE)
            fields = _questions(vague)
            metric = fields.get("metric") or {}
            _record(records, "S2 最大转发速率集中澄清",
                    vague.get("ok") is True and vague.get("complete") is False
                    and {"metric", "chassis", "tx_port", "rx_ports"} <= set(fields)
                    and set(metric.get("options") or []) >= {"throughput", "frmol", "mfr"},
                    f"questions={sorted(fields)} metric_options={metric.get('options')}", vague)

            mfr_answers = {**BASE_ANSWERS, "metric": "mfr"}
            mfr_ask = await _call(session, "stc_orch_ask", requirement=REQ_VAGUE,
                                  answers=mfr_answers)
            mfr_fields = _questions(mfr_ask)
            _record(records, "S2b MFR 需要显式步长",
                    mfr_ask.get("ok") is True and mfr_ask.get("complete") is False
                    and "mfr_step_fps" in mfr_fields,
                    f"remaining={sorted(mfr_fields)}", mfr_ask)
            mfr_answers["mfr_step_fps"] = 1000
            mfr_ready = await _call(session, "stc_orch_ask", requirement=REQ_VAGUE,
                                    answers=mfr_answers)
            _record(records, "S2c MFR 澄清完成",
                    mfr_ready.get("ok") is True and mfr_ready.get("complete") is True,
                    f"complete={mfr_ready.get('complete')}", mfr_ready)
            mfr_prepare = await _call(session, "stc_orch_prepare", requirement=REQ_VAGUE,
                                      answers=mfr_answers, out_dir=str(RUNS / "mfr"))
            mfr_case = _case(mfr_prepare)
            _record(records, "S2d MFR 参数进入计划",
                    mfr_prepare.get("ok") is True
                    and (mfr_case.get("intent") or {}).get("metric") == "mfr"
                    and (mfr_case.get("intent") or {}).get("mfr_step_fps") == 1000,
                    f"metric={(mfr_case.get('intent') or {}).get('metric')} "
                    f"step={(mfr_case.get('intent') or {}).get('mfr_step_fps')}",
                    {"case": mfr_case})

            hlt = await _call(session, "stc_orch_prepare", requirement=HLT_REQ,
                              out_dir=str(RUNS / "hlt-traffic"))
            hlt_case = _case(hlt)
            _record(records, "S3 固定流量 HLT 预览",
                    hlt.get("ok") is True and _execution(hlt_case).get("recipe") == "traffic"
                    and bool(_execution(hlt_case).get("steps"))
                    and "## 执行步骤" in (hlt.get("case_md") or ""),
                    f"recipe={_execution(hlt_case).get('recipe')} "
                    f"steps={len(_execution(hlt_case).get('steps') or [])}", hlt)

            hold = await _call(session, "stc_orch_prepare",
                               requirement="IPv4 BGP 建邻并保持期间做工程固定流量，"
                                           "机箱 192.0.2.10，端口 1/1/1、1/1/2",
                               answers=HOLD_ANSWERS, out_dir=str(RUNS / "bgp-hold"))
            hold_case = _case(hold)
            _record(records, "S3b 协议保持 + 流量组合",
                    hold.get("ok") is True
                    and _execution(hold_case).get("recipe") == "bgp_traffic"
                    and bool(_execution(hold_case).get("steps")),
                    f"recipe={_execution(hold_case).get('recipe')} "
                    f"error={json.dumps(hold.get('error'), ensure_ascii=False)[:120]}", hold)

            hlt_run = await _call(session, "stc_orch_run", case=str(RUNS / "hlt-traffic"),
                                  fake=True, out_dir=str(RUNS / "hlt-run"), margin_sec=0.1)
            _record(records, "S3c HLT 用例 DRY-RUN 预览",
                    hlt_run.get("ok") is True and hlt_run.get("status") == "PLAN_PREVIEW"
                    and hlt_run.get("acceptance_status") == "NOT_EVALUATED",
                    f"status={hlt_run.get('status')} "
                    f"accept={hlt_run.get('acceptance_status')}", hlt_run)

            dhcp = await _call(session, "stc_orch_prepare",
                               requirement="测试 20 个 DHCPv4 客户端获取地址并释放",
                               answers=DHCP_ANSWERS, out_dir=str(RUNS / "dhcp"))
            dhcp_case = _case(dhcp)
            _record(records, "S4 DHCPv4 多客户端",
                    dhcp.get("ok") is True and _execution(dhcp_case).get("recipe") == "dhcpv4"
                    and bool(_execution(dhcp_case).get("steps")),
                    f"recipe={_execution(dhcp_case).get('recipe')} "
                    f"steps={len(_execution(dhcp_case).get('steps') or [])}", dhcp)

            mesh_ask = await _call(session, "stc_orch_ask",
                                   requirement="测全互联最大转发速率，负载20%，要求零丢包，"
                                               "机箱 192.0.2.10，端口 1/1/1、1/1/2、1/1/3")
            mesh_fields = _questions(mesh_ask)
            mesh_options = (mesh_fields.get("metric") or {}).get("options") or []
            _record(records, "S5 全互联曲线澄清",
                    mesh_ask.get("ok") is True
                    and "forwarding_rate_curve" in mesh_options,
                    f"questions={sorted(mesh_fields)} options={mesh_options}", mesh_ask)
            mesh = await _call(session, "stc_orch_prepare",
                               requirement="测全互联最大转发速率，负载20%，要求零丢包，"
                                           "机箱 192.0.2.10，端口 1/1/1、1/1/2、1/1/3",
                               answers={"metric": "forwarding_rate_curve"},
                               out_dir=str(RUNS / "mesh"))
            mesh_case = _case(mesh)
            settings = _settings(mesh_case)
            mesh_assertions = mesh_case.get("assertions") or []
            zero_loss = any(isinstance(item, dict) and item.get("max") == 0
                            for item in mesh_assertions)
            _record(records, "S5b 全互联计划保留 20% 与零丢包",
                    mesh.get("ok") is True and mesh_case.get("route") == "hltapi"
                    and settings.get("LoadList") == [20.0]
                    and (mesh_case.get("requirements") or {}).get("topology") == "full_mesh"
                    and zero_loss,
                    f"route={mesh_case.get('route')} loads={settings.get('LoadList')} "
                    f"topology={(mesh_case.get('requirements') or {}).get('topology')} "
                    f"assertions={mesh_assertions}", mesh)

            learning = await _call(session, "stc_orch_prepare",
                                   requirement="测地址学习速率，初始 128 fps，搜索最低 64 fps，"
                                               "搜索最高 512 fps",
                                   answers=LEARNING_ANSWERS, out_dir=str(RUNS / "learning"))
            learning_case = _case(learning)
            learning_settings = _settings(learning_case)
            _record(records, "S6 地址学习速率参数",
                    learning.get("ok") is True
                    and _execution(learning_case).get("recipe")
                    == "vendor_rfc2889_address_learning_rate"
                    and learning_settings.get("InitialLearningRate") == 128
                    and learning_settings.get("MinLearningRate") == 64
                    and learning_settings.get("MaxLearningRate") == 512
                    and learning_settings.get("FrameSize") == 64,
                    f"recipe={_execution(learning_case).get('recipe')} "
                    f"settings={learning_settings}", learning)

            learning_run = await _call(session, "stc_orch_run",
                                       case=str(RUNS / "learning"), fake=True,
                                       out_dir=str(RUNS / "learning-run"), margin_sec=0.1)
            _record(records, "S6b 学习速率 DRY-RUN 预览",
                    learning_run.get("ok") is True
                    and learning_run.get("status") == "PLAN_PREVIEW"
                    and learning_run.get("acceptance_status") == "NOT_EVALUATED",
                    f"status={learning_run.get('status')} "
                    f"accept={learning_run.get('acceptance_status')}", learning_run)

            combined = await _call(session, "stc_orch_prepare", requirement=COMBINED_REQ,
                                   answers=COMBINED_ANSWERS,
                                   out_dir=str(RUNS / "combined"))
            combined_case = _case(combined)
            combined_intent = combined_case.get("intent") or {}
            requirements = combined_case.get("requirements") or {}
            _record(records, "S7 多指标与自定义帧长保留",
                    combined.get("ok") is True
                    and combined_intent.get("frame_sizes") == [1000]
                    and combined_intent.get("src_ip") == "10.1.1.2"
                    and combined_intent.get("dst_ip") == "10.1.1.1"
                    and requirements.get("metrics") == ["throughput", "latency"]
                    and requirements.get("address_family") == "ipv4",
                    f"frames={combined_intent.get('frame_sizes')} "
                    f"metrics={requirements.get('metrics')} "
                    f"ips={combined_intent.get('src_ip')}/{combined_intent.get('dst_ip')}",
                    {"case": combined_case})

            unsupported = await _call(session, "stc_orch_ask",
                                      requirement="测 1000 字节 IPv4 吞吐量，要求 HTTP 应用层吞吐，"
                                                  "多邻居 BGP，机箱 192.0.2.10，tx 1/1/1，"
                                                  "rx 1/1/2，目的 MAC 02:00:00:00:00:02")
            unsupported_requirements = unsupported.get("requirements") or {}
            _record(records, "S8 未支持附加条件不被吞掉",
                    unsupported.get("ok") is True
                    and unsupported.get("route") == "toolkit"
                    and bool(unsupported.get("capability_gap"))
                    and {"http", "bgp"} <= set(unsupported_requirements.get("protocols") or []),
                    f"route={unsupported.get('route')} "
                    f"protocols={unsupported_requirements.get('protocols')} "
                    f"gap={str(unsupported.get('capability_gap'))[:80]}", unsupported)

            curve = await _call(session, "stc_orch_prepare",
                                requirement="测丢帧率曲线，机箱 192.0.2.10，tx 1/1/1，"
                                            "rx 1/1/2，目的 MAC 02:00:00:00:00:02",
                                out_dir=str(RUNS / "frame-loss-curve"))
            curve_case = _case(curve)
            curve_steps = json.dumps(curve_case.get("steps") or [], ensure_ascii=False)
            _record(records, "S9 丢帧率曲线计划",
                    curve.get("ok") is True
                    and curve_case.get("method_id") == "rfc2544.frame_loss_curve"
                    and ("学习" in curve_steps or "learn" in curve_steps.lower()),
                    f"method={curve_case.get('method_id')}", curve)

            run_dir = RUNS / "background-run"
            started = await _call(session, "stc_orch_run", requirement=REQ_VAGUE,
                                  answers={**BASE_ANSWERS, "metric": "throughput"},
                                  fake=True, background=True,
                                  out_dir=str(run_dir), margin_sec=0.1)
            run_id = started.get("run_id")
            _record(records, "S10 后台运行启动",
                    started.get("ok") is True and started.get("status") == "RUNNING"
                    and bool(run_id), f"run_id={run_id}", started)
            busy = await _call(session, "stc_orch_run", requirement=REQ_VAGUE,
                               answers={**BASE_ANSWERS, "metric": "throughput"},
                               fake=True, background=True,
                               out_dir=str(RUNS / "busy"), margin_sec=0.1)
            _record(records, "S10b 并发运行拒绝",
                    busy.get("ok") is False
                    and (busy.get("error") or {}).get("code") == "E_RUN_BUSY",
                    f"error={(busy.get('error') or {}).get('code')}", busy)
            final = await _wait_run(session, run_id) if run_id else {}
            report = Path(((final.get("files") or {}).get("report")) or "")
            _record(records, "S10c 后台运行完成",
                    final.get("ok") is True and final.get("status") == "DRY-RUN"
                    and final.get("measurement_status") == "DRY_RUN"
                    and final.get("acceptance_status") == "NOT_EVALUATED"
                    and report.is_file(),
                    f"status={final.get('status')} meas={final.get('measurement_status')} "
                    f"accept={final.get('acceptance_status')}", final)

            tampered_dir = RUNS / "stale-case"
            await _call(session, "stc_orch_prepare", requirement=REQ_VAGUE,
                        answers={**BASE_ANSWERS, "metric": "throughput"},
                        out_dir=str(tampered_dir))
            case_json = tampered_dir / "case.json"
            data = json.loads(case_json.read_text(encoding="utf-8"))
            data["parameters"]["duration_sec"] = 9.5
            case_json.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
            stale = await _call(session, "stc_orch_run", case=str(case_json), fake=True,
                                out_dir=str(RUNS / "stale-run"), margin_sec=0.1)
            _record(records, "S11 过期用例拒绝",
                    stale.get("ok") is False
                    and (stale.get("error") or {}).get("code") == "E_CASE_STALE",
                    f"error={(stale.get('error') or {}).get('code')}", stale)

            bgp = await _call(session, "stc_orch_run",
                              requirement="BGP 本地路由块配置与邻接观测，"
                                          "机箱 192.0.2.10，端口 1/1/1",
                              fake=True, background=False,
                              out_dir=str(RUNS / "bgp-discovery"), margin_sec=0.1)
            continuation = bgp.get("continuation") or {}
            continuation_answers = (continuation.get("arguments") or {}).get("answers") or {}
            vendor_recipe = (continuation_answers.get("vendor_recipe") or {}
                             if isinstance(continuation_answers, dict) else {})
            _record(records, "S12 BGP 高层配方 continuation",
                    bgp.get("ok") is True
                    and continuation.get("status") in ("needs_input", "ready")
                    and continuation_answers.get("recipe") == "vendor"
                    and vendor_recipe.get("name") == "bgp_ipv4_route_block"
                    and (continuation.get("arguments") or {}).get("requirement"),
                    f"status={continuation.get('status')} "
                    f"recipe={vendor_recipe.get('name')}", bgp)

    # Transport failure: child MCP server cannot start.
    fail_params = StdioServerParameters(
        command=sys.executable, args=["-m", "stc_orchestrator.mcp_server"],
        env={**_env(), "STC_MCP_SERVER_CMD": r"C:\nonexistent\python.exe"},
        cwd=str(ROOT),
    )
    async with stdio_client(fail_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            failed = await _call(session, "stc_orch_run", requirement=REQ_VAGUE,
                                 answers={**BASE_ANSWERS, "metric": "throughput"},
                                 fake=True, background=False,
                                 out_dir=str(RUNS / "transport"), margin_sec=0.1)
            files = failed.get("files") or {}
            evidence_path = Path(files.get("evidence") or "")
            evidence = {}
            if evidence_path.is_file():
                evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            errors = evidence.get("errors") or []
            _record(records, "S13 传输失败报告与释放标记",
                    failed.get("ok") is True
                    and failed.get("status") in ("INCONCLUSIVE", "FAIL")
                    and Path(files.get("report") or "").is_file()
                    and bool(errors)
                    and errors[0].get("code") == "E_MCP_TRANSPORT"
                    and evidence.get("released") is False,
                    f"status={failed.get('status')} "
                    f"released={evidence.get('released')}", 
                    {"payload": failed, "evidence": evidence})

    payload = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "root": str(ROOT),
               "records": records,
               "passed": sum(1 for item in records if item["ok"]),
               "total": len(records)}
    (OUT / "acceptance-evidence.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 2026-11-15 23:18 版离线对话验收（fake）", "",
             f"- 时间：{payload['generated_at']}",
             f"- 工作副本：`{ROOT}`",
             f"- 结果：{payload['passed']}/{payload['total']} 项通过", ""]
    for item in records:
        lines.append(f"- [{'PASS' if item['ok'] else 'FAIL'}] **{item['scenario']}** — "
                     f"{item['detail']}")
    lines += ["", "全部为 fake 后端，仅验证编排链路与输入合同，"
              "不构成 TestCenter 5.18 真机结论。", ""]
    (OUT / "acceptance.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\nRESULT {payload['passed']}/{payload['total']}")
    return 0 if payload["passed"] == payload["total"] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
