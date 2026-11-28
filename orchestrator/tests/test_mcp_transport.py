"""SDK and AnyIO errors must survive through the report evidence boundary."""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import anyio
import mcp
import pytest
from mcp.client import stdio
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData
from stc_orchestrator.catalog import default_catalog_dir, load_catalog
from stc_orchestrator.intent import intent_from_dict
from stc_orchestrator.mcp_client import McpClientError, McpStdioClient
from stc_orchestrator.pipeline import finalize, run_with_client
from stc_orchestrator.planner import build_plan

ORCH_ROOT = Path(__file__).resolve().parents[1]
MAX_FORWARDING = "测一下交换机的最大转发速率"
ANSWERS = {
    "metric": "throughput", "chassis": "192.0.2.10",
    "tx_port": "1/1/1", "rx_ports": ["1/1/2"], "dst_mac": "02:00:00:00:00:02",
    "frame_sizes": [64], "duration_sec": 0.3, "rate_min": 1, "rate_max": 2,
}
HLT_TRAFFIC = (
    "机箱 192.0.2.10 tx 1/1/1 rx 1/1/2 固定流量 "
    "源 MAC 02:00:00:00:00:01 目的 MAC 02:00:00:00:00:02 128 字节 1秒 1000fps"
)


@pytest.fixture
def dialog_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Use source-tree stdio and isolated settings, with stale package paths behind it."""
    for key in ("STC_MCP_SERVER_CMD", "STC_TOOLKIT_SERVER_CMD", "STC_API_CATALOG",
                "STC_HEADER_CATALOG", "PYTHONSAFEPATH"):
        monkeypatch.delenv(key, raising=False)
    old_source = tmp_path / "old source"
    for name in ("stc_orchestrator", "spirent_mcp", "stc_toolkit"):
        stale = old_source / name
        stale.mkdir(parents=True)
        (stale / "__init__.py").write_text("raise ImportError('stale source loaded')\n",
                                          encoding="utf-8")
    return {
        **os.environ, "STC_BACKEND": "fake", "STC_PORT_ALLOWLIST": "1/1/1,1/1/2",
        "STC_TCLSH": str(tmp_path / "no-tclsh.exe"),
        "PYTHONUTF8": "1", "PYTHONPATH": os.pathsep.join((str(ORCH_ROOT / "src"),
                                                       str(old_source))),
    }


def _dialog_client(env: dict[str, str], cwd: Path) -> McpStdioClient:
    """Launch the normal connector through the SDK using the template module entry point."""
    return McpStdioClient([sys.executable, "-m", "stc_orchestrator.mcp_server"],
                          env=env, cwd=str(cwd), call_timeout_sec=30)


def test_stdio_dialog_honors_child_cwd(tmp_path, monkeypatch) -> None:
    """Read the child working directory over a real MCP stdio session."""
    monkeypatch.chdir(tmp_path)
    child_dir = tmp_path / "child working directory"
    child_dir.mkdir()
    server = (
        "import os\n"
        "from mcp.server.fastmcp import FastMCP\n"
        "mcp = FastMCP('cwd fixture')\n"
        "@mcp.tool()\n"
        "def observe_cwd() -> dict[str, str]:\n"
        "    return {'cwd': os.getcwd()}\n"
        "mcp.run()\n"
    )

    async def exercise() -> None:
        command = [sys.executable, "-I", "-c", server]
        async with McpStdioClient(command, cwd=str(child_dir), call_timeout_sec=15) as client:
            result = await client.call("observe_cwd")
        assert Path(result["cwd"]).resolve() == child_dir.resolve()

    asyncio.run(exercise())


def test_stdio_dialog_methods_questions_and_case(dialog_env, tmp_path) -> None:
    """Read MCP schemas and save the clarified input as a case across stdio."""
    async def exercise() -> None:
        async with _dialog_client(dialog_env, tmp_path) as client:
            assert sorted(await client.list_tools()) == [
                "stc_orch_ask", "stc_orch_list_methods", "stc_orch_prepare",
                "stc_orch_run", "stc_orch_status", "stc_orch_stop",
            ]
            methods = await client.call("stc_orch_list_methods")
            assert len(methods["methods"]) == 7
            ask = await client.call("stc_orch_ask", requirement=MAX_FORWARDING)
            questions = {question["field"]: question for question in ask["questions"]}
            assert {"metric", "chassis", "tx_port", "rx_ports", "dst_mac"} <= questions.keys()
            assert set(questions["metric"]["options"]) == {"throughput", "frmol", "mfr"}
            partial = await client.call("stc_orch_ask", requirement=MAX_FORWARDING,
                                        answers={"metric": "throughput"})
            remaining = {question["field"] for question in partial["questions"]}
            assert not partial["complete"]
            assert "metric" not in remaining
            assert {"chassis", "tx_port", "rx_ports", "dst_mac"} <= remaining

            prepared = await client.call("stc_orch_prepare", requirement=MAX_FORWARDING,
                                         answers=ANSWERS, out_dir=str(tmp_path / "prepare"))
            case_path = Path(prepared["files"]["case_json"])
            case = json.loads(case_path.read_text(encoding="utf-8"))
            assert case == prepared["case"]
            assert (case["schema_version"], case["case_kind"], case["revision"]) == (
                "2.2", "method", 1)
            assert case["requirement"] == MAX_FORWARDING and case["answers"] == ANSWERS
            assert case["intent"]["test_type"] == "rfc2544.throughput"
            assert "spec_hash" not in case and "## 9. 输入快照" in prepared["case_md"]

            case["parameters"]["duration_sec"] = 10.0
            case_path.write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
            with pytest.raises(McpClientError) as stale:
                await client.call("stc_orch_run", case=str(case_path), fake=True,
                                  out_dir=str(tmp_path / "stale"))
            assert stale.value.code == "E_CASE_STALE"

    asyncio.run(exercise())


def test_stdio_dialog_hlt_preview_and_read_only_discovery(dialog_env, tmp_path) -> None:
    """Preview HLT and exercise bounded metadata calls in the actual toolkit child."""
    async def exercise() -> None:
        async with _dialog_client(dialog_env, tmp_path) as client:
            prepared = await client.call("stc_orch_prepare", requirement=HLT_TRAFFIC,
                                         out_dir=str(tmp_path / "hlt"))
            plan = prepared["case"]["execution"]
            assert prepared["route"] == "hltapi" and plan["recipe"] == "traffic"
            assert len(plan["steps"]) == 7
            preview = await client.call("stc_orch_run", fake=True,
                                        case=prepared["files"]["toolkit_case"],
                                        out_dir=str(tmp_path / "preview"))
            assert preview["status"] == "PLAN_PREVIEW"
            assert preview["execution_status"] == "NOT_RUN"
            assert preview["acceptance_status"] == "NOT_EVALUATED"

            dhcp = "测试 DHCP 地址池回收"
            ask = await client.call("stc_orch_ask", requirement=dhcp)
            assert ask["recipe"] == "discover" and ask["search_terms"] == ["dhcpv4"]
            discovered = await client.call("stc_orch_run", requirement=dhcp, fake=True,
                                           out_dir=str(tmp_path / "dhcp"))
            assert discovered["execution_status"] == "NOT_RUN"
            assert discovered["acceptance_status"] == "NOT_EVALUATED"
            data = json.loads(Path(discovered["files"]["toolkit_result"])
                              .read_text(encoding="utf-8"))
            assert data["queries"] == ["dhcpv4"]
            assert data["knowledge"]["search"][0]["query"] == "dhcpv4"
            assert all("tool" not in step for step in discovered["case"]["steps"])
            assert not data["knowledge"]["help"]
            receipts = [(row["step"], row["tool"], row["args"]) for row in data["receipts"]]
            assert receipts[0] == ("K1.recipe", "stc_api_recipe", {"query": "dhcpv4"})
            phases = {"K1.recipe", "K1.examples", "K1.search"}
            assert [row for row in receipts if row[0] in phases] == [
                ("K1.recipe", "stc_api_recipe", {"query": "dhcpv4"}),
                ("K1.examples", "stc_api_examples", {"query": "dhcpv4", "limit": 2}),
                ("K1.search", "stc_api_search", {"query": "dhcpv4", "kind": "any", "limit": 20}),
            ]
            assert "matched_hlt" not in data["knowledge"]
            assert all(receipt["tool"] in {"stc_api_recipe", "stc_api_examples", "stc_api_search",
                                          "stc_api_describe"} for receipt in data["receipts"])

            requirement = "配置本地 IPv4 BGP 路由块并观察单邻居状态"
            answers = {
                "chassis": "192.0.2.10", "ports": ["1/1/1"], "search_terms": ["bgp", "route"],
                "requirements": {"protocols": ["bgp"], "metrics": ["adjacency"],
                                 "address_family": "ipv4", "topology": "single_port"},
                "vendor_params": {
                    "config": {"local_ip_addr": "198.51.100.1", "remote_ip_addr": "198.51.100.2",
                               "next_hop_ip": "198.51.100.1", "local_router_id": "198.51.100.1",
                               "local_as": 65001, "remote_as": 65002, "netmask": 24},
                    "route_block": {"prefix": "203.0.113.5"},
                },
            }
            matched = await client.call("stc_orch_run", requirement=requirement, answers=answers,
                                        fake=True, out_dir=str(tmp_path / "bgp-discovery"))
            assert matched["status"] == "TOOLKIT-DRY-RUN"
            assert matched["case"]["answers"] == answers
            continuation = matched["continuation"]
            assert continuation["status"] == "needs_input"
            missing = [question["field"] for question in continuation["questions"]]
            assert missing == ["vendor_params"]
            arguments = continuation["arguments"]
            assert arguments["requirement"] == requirement
            next_answers = arguments["answers"]
            definition = next_answers["vendor_recipe"]
            assert definition["name"] == "bgp_ipv4_route_block"
            assert definition["kind"] == "hlt" and definition["steps"]
            assert next_answers == {
                **{key: value for key, value in answers.items() if key != "search_terms"},
                "recipe": "vendor", "vendor_recipe": definition,
            }
            evidence = json.loads(Path(matched["files"]["toolkit_result"])
                                  .read_text(encoding="utf-8"))
            assert [(row["tool"], row["args"]) for row in evidence["receipts"]] == [
                ("stc_api_recipe", {"query": "bgp"}),
                ("stc_api_recipe", {"name": definition["name"]}),
            ]

            next_answers["vendor_params"]["route_block"]["next_hop"] = "198.51.100.1"
            resumed = await client.call("stc_orch_run", **arguments, fake=True,
                                        out_dir=str(tmp_path / "bgp-preview"))
            assert resumed["status"] == "PLAN_PREVIEW"
            assert resumed["execution_status"] == "NOT_RUN"
            assert resumed["case"]["requirements"] == matched["case"]["requirements"]
            assert resumed["case"]["execution"]["recipe_definition"] == definition
            assert resumed["case"]["execution"]["vendor_params"] == next_answers["vendor_params"]
            preview_data = json.loads(Path(resumed["files"]["toolkit_result"])
                                      .read_text(encoding="utf-8"))
            assert preview_data["receipts"] == []

    asyncio.run(exercise())


def test_stdio_dialog_background_run_and_busy(dialog_env, tmp_path) -> None:
    """Run a real fake child and poll the normal connector to its report."""
    async def exercise() -> None:
        async with _dialog_client(dialog_env, tmp_path) as client:
            args = {"requirement": MAX_FORWARDING, "answers": ANSWERS, "fake": True,
                    "out_dir": str(tmp_path / "run"), "background": True}
            started = await client.call("stc_orch_run", **args)
            assert started["status"] == "RUNNING"
            with pytest.raises(McpClientError) as busy:
                await client.call("stc_orch_run", **args)
            assert busy.value.code == "E_RUN_BUSY"
            run_id = started["run_id"]
            deadline = asyncio.get_running_loop().time() + 25
            while True:
                result = await client.call("stc_orch_status", run_id=run_id)
                if result["status"] != "RUNNING":
                    break
                assert asyncio.get_running_loop().time() < deadline, result
                await asyncio.sleep(0.1)
            assert result["status"] == "DRY-RUN", result
            assert result["execution_status"] == "COMPLETED"
            assert result["measurement_status"] == "DRY_RUN"
            assert result["acceptance_status"] == "NOT_EVALUATED"
            assert Path(result["files"]["report"]).is_file()
            evidence = json.loads(Path(result["files"]["evidence"]).read_text(encoding="utf-8"))
            assert evidence["env"]["backend"] == "fake"
            assert evidence["released"] is True
            with pytest.raises(McpClientError) as unknown:
                await client.call("stc_orch_stop", run_id="run-unknown")
            assert unknown.value.code == "E_RUN_NOT_FOUND"

    asyncio.run(exercise())


def test_stdio_dialog_missing_thin_executable_reports_transport_error(dialog_env, tmp_path) -> None:
    """Exercise real subprocess startup failure through the normal run tool."""
    async def exercise() -> None:
        missing = str(tmp_path / "missing thin server.exe")
        env = {**dialog_env, "STC_MCP_SERVER_CMD": shlex.join([missing])}
        async with _dialog_client(env, tmp_path) as client:
            result = await client.call("stc_orch_run", requirement=MAX_FORWARDING,
                                       answers=ANSWERS, fake=True, out_dir=str(tmp_path / "fail"))
            assert result["status"] == "INCONCLUSIVE"
            assert result["execution_status"] == "FAILED"
            assert result["acceptance_status"] == "NOT_EVALUATED"
            data = json.loads(Path(result["files"]["evidence"]).read_text(encoding="utf-8"))
            assert data["released"] is False
            assert data["errors"][0]["tool"] == "initialize"
            assert data["errors"][0]["code"] == "E_MCP_TRANSPORT"
            report = Path(result["files"]["report"]).read_text(encoding="utf-8")
            assert "E_MCP_TRANSPORT" in report
            assert "端口预留未确认释放，请人工检查" in report

    asyncio.run(exercise())


def test_actual_sdk_error_preserves_rpc_data() -> None:
    """An SDK error stays distinct from the server's normal error envelope."""
    async def call(*args, **kwargs):
        raise McpError(ErrorData(code=-32000, message="Connection closed", data={"test": 1}))

    client = McpStdioClient(["unused"])
    client._session = SimpleNamespace(call_tool=call)
    with pytest.raises(McpClientError) as caught:
        asyncio.run(client.call("stc_stop", traffic_id="traffic1"))
    assert caught.value.tool == "stc_stop"
    assert caught.value.code == "E_MCP_RPC"
    assert caught.value.envelope["error"]["raw"]["data"] == {"test": 1}
    assert caught.value.envelope["error"]["state_changed"] == "unknown"


def test_spawn_failure_writes_normal_rfc_report(monkeypatch, tmp_path) -> None:
    @asynccontextmanager
    async def fail_spawn(*args):
        raise FileNotFoundError("missing fixture executable")
        yield

    monkeypatch.setattr(stdio, "stdio_client", fail_spawn)
    plan = build_plan(intent_from_dict({
        "test_type": "rfc2544.throughput", "chassis": "127.0.0.1", "tx_port": "1/1/1",
        "rx_ports": ["1/1/2"], "dst_mac": "02:00:00:00:00:02", "frame_sizes": [64],
        "rate_key": "rate_pct", "rate_min": 1, "rate_max": 100,
    }), load_catalog(default_catalog_dir()))
    result = asyncio.run(run_with_client(McpStdioClient(["unused"]), plan, mode="fake", margin=0))
    verdict, paths = finalize(result, tmp_path)
    evidence = json.loads(paths["evidence"].read_text(encoding="utf-8"))
    assert verdict.execution_status == "FAILED"
    assert evidence["released"] is False
    assert evidence["errors"][0]["tool"] == "initialize"
    assert evidence["errors"][0]["code"] == "E_MCP_TRANSPORT"
    assert "missing fixture executable" in paths["report"].read_text(encoding="utf-8")


@pytest.mark.parametrize("break_pipe", [False, True])
def test_anyio_stdio_scope_does_not_cancel_run_task(monkeypatch, break_pipe) -> None:
    async def exercise() -> None:
        trigger = asyncio.Event()
        scopes = []

        async def writer():
            await trigger.wait()
            raise anyio.BrokenResourceError("broken stdin")

        @asynccontextmanager
        async def stub_stdio(*args):
            async with anyio.create_task_group() as group:
                scopes.append(asyncio.current_task())
                try:
                    group.start_soon(writer)
                    yield None, None
                finally:
                    scopes.append(asyncio.current_task())
                    group.cancel_scope.cancel()

        class Session:
            def __init__(self, read, write):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def initialize(self):
                pass

            async def call_tool(self, *args, **kwargs):
                if break_pipe:
                    trigger.set()
                    await asyncio.Future()
                return SimpleNamespace(structuredContent={"ok": True})

        monkeypatch.setattr(stdio, "stdio_client", stub_stdio)
        monkeypatch.setattr(mcp, "ClientSession", Session)
        client = McpStdioClient(["unused"], call_timeout_sec=2)
        if break_pipe:
            with pytest.raises(McpClientError) as closed:
                async with client:
                    for tool in ("stc_start", "stc_stop"):
                        with pytest.raises(McpClientError) as failure:
                            await client.call(tool)
                        assert failure.value.code == "E_MCP_TRANSPORT"
                        assert failure.value.tool == tool
            assert closed.value.tool == "close"
            assert "broken stdin" in str(closed.value)
        else:
            async with client:
                assert await client.call("stc_env") == {"ok": True}
        assert len(scopes) == 2 and scopes[0] is scopes[1]
        assert scopes[0] is not asyncio.current_task()

    asyncio.run(exercise())
