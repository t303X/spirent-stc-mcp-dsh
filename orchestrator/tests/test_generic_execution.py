"""Regressions for the same generic execution paths used by DSH."""
from __future__ import annotations

import asyncio
import json
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest
from stc_orchestrator import generic_runner, mcp_server
from stc_orchestrator.cli import main as cli_main
from stc_orchestrator.generic_runner import run_live
from stc_orchestrator.mcp_client import McpClientError

TRAFFIC = ("机箱 192.0.2.10 tx 1/1/1 rx 1/1/2 固定流量 "
           "源 MAC 02:00:00:00:00:01 目的 MAC 02:00:00:00:00:02 128 字节 1秒 1000fps")
DHCP = "测试 DHCPv4 地址获取和释放"
DHCP_ARGS = {
    "chassis": "192.0.2.10", "ports": ["1/1/1"], "mac_addr": "02:00:00:00:00:01",
    "num_sessions": 20, "request_rate": 50, "release_rate": 100, "bind_timeout_sec": 1,
}


class HltClient:
    def __init__(self, cancel=None, *, unconfirmed=False):
        self.calls = []
        self.cancel = cancel
        self.running = False
        self.unconfirmed = unconfirmed

    async def call(self, tool, **kwargs):
        self.calls.append((tool, kwargs))
        if tool == "stc_hlt_connect":
            return {"ok": True}
        if tool == "stc_hlt_cleanup":
            return {"ok": True, "released": True}
        action = kwargs["action"]
        params = kwargs["params"]
        if action == "traffic_config":
            return {"stream": f"stream-{params['tx']}"}
        if action == "traffic_control":
            self.running = params["action"] == "run"
            if self.running and self.cancel is not None:
                self.cancel.set()
            return {"status": "1", "raw": "vendor receipt"}
        if action == "traffic_state":
            if not self.running and self.unconfirmed:
                raise McpClientError("STOPPED unavailable", tool=tool)
            return {"state": "RUNNING" if self.running else "STOPPED"}
        if action == "traffic_stats":
            assert params["stream"] == f"stream-{params['tx']}"
            return {"stream": params["stream"], "tx_port": params["tx"], "rx_port": params["rx"],
                    "tx_duration_sec": 1, "tx_frames": 1000, "rx_frames": 950,
                    "rx_duplicate_frames": 0, "rx_unique_frames": 950, "loss_pct": 5.0,
                    "raw": "{status 1}"}
        raise AssertionError(action)


def test_compiled_hlt_route_and_case_consistency(tmp_path):
    prepared = mcp_server.stc_orch_prepare(TRAFFIC, out_dir=str(tmp_path))
    assert prepared["ok"] and prepared["route"] == "hltapi", prepared
    assert prepared["questions"] == [] and "questions_md" not in prepared
    case = prepared["case"]
    assert case["execution"]["recipe"] == "traffic"
    assert case["execution"]["ports"] == ["1/1/1", "1/1/2"]
    assert case["execution"]["steps"][0]["args"]["params"]["attrs"]["rate_pps"] == 1000
    assert case["execution"]["steps"][0]["args"]["params"]["attrs"]["l3_protocol"] == "none"
    case["execution"]["ports"].reverse()
    name = tmp_path / "toolkit-case.json"
    name.write_text(json.dumps(case), encoding="utf8")
    result = asyncio.run(mcp_server.stc_orch_run(case=str(name)))
    assert result["error"]["code"] == "E_CASE_STALE"


def test_hlt_counts_threshold_and_release(tmp_path):
    prepared = mcp_server.stc_orch_prepare(
        TRAFFIC, {"max_loss_pct": 1}, out_dir=str(tmp_path))
    client = HltClient()
    result = asyncio.run(run_live(prepared["case"], client))
    assert result["execution_status"] == "COMPLETED"
    assert result["measurement_status"] == "VALID"
    assert result["acceptance_status"] == "FAIL"
    assert result["released"] is True
    assert result["measurements"]["stream_1_result"]["observed_tx_fps"] == 1000
    assert client.calls[-1][0] == "stc_hlt_cleanup"


def test_saved_r8_hlt_guard_uses_requested_hardware_window(tmp_path):
    prepared = mcp_server.stc_orch_prepare(TRAFFIC, out_dir=str(tmp_path / "saved"))
    path = tmp_path / "saved" / "toolkit-case.json"
    case = prepared["case"]
    start = next(step for step in case["execution"]["steps"] if step["id"] == "start")
    assert start["args"]["params"]["duration"] == 1
    start["args"]["params"]["duration"] = 16
    path.write_text(json.dumps(case), encoding="utf8")
    result = asyncio.run(mcp_server.stc_orch_run(case=str(path), fake=True,
                                                out_dir=str(tmp_path / "output")))
    assert result["ok"], result
    updated = json.loads((tmp_path / "output" / "toolkit-case.json").read_text(encoding="utf8"))
    step = next(step for step in updated["execution"]["steps"] if step["id"] == "start")
    assert step["args"]["params"]["duration"] == 1
    start["args"]["params"]["duration"] = 15
    path.write_text(json.dumps(case), encoding="utf8")
    invalid = asyncio.run(mcp_server.stc_orch_run(case=str(path), fake=True))
    assert invalid["error"]["code"] == "E_CASE_STALE"


@pytest.mark.parametrize(("override", "expected"), [
    ({}, "PASS"),
    ({"tx_frames": 10, "rx_frames": 10}, "NOT_EVALUATED"),
    ({"tx_duration_sec": 0.2, "tx_frames": 200, "rx_frames": 200}, "NOT_EVALUATED"),
    ({"tx_duration_sec": None}, "NOT_EVALUATED"),
    ({"rx_port": "1/1/3"}, "NOT_EVALUATED"),
    ({"rx_frames": 950, "loss_pct": 0}, "NOT_EVALUATED"),
    ({"rx_frames": 950, "loss_pct": 5}, "FAIL"),
    ({"rx_duplicate_frames": 1, "loss_pct": 0.1}, "FAIL"),
    ({"rx_unique_frames": 1100}, "NOT_EVALUATED"),
    ({"rx_duplicate_frames": None}, "NOT_EVALUATED"),
])
def test_only_judge_hlt_loss_at_the_measured_load(tmp_path, override, expected, monkeypatch):
    case = mcp_server.stc_orch_prepare(TRAFFIC, {"max_loss_pct": 0}, str(tmp_path))["case"]

    async def elapsed(awaitable, timeout):
        awaitable.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(generic_runner.asyncio, "wait_for", elapsed)

    class Client(HltClient):
        async def call(self, tool, **kwargs):
            row = await super().call(tool, **kwargs)
            if kwargs.get("action") == "traffic_stats":
                row.update(rx_frames=1000, rx_unique_frames=1000, loss_pct=0)
                row.update(override)
                if "rx_unique_frames" not in override and row["rx_duplicate_frames"] is not None:
                    row["rx_unique_frames"] = row["rx_frames"] - row["rx_duplicate_frames"]
            return row

    result = asyncio.run(run_live(case, Client()))
    assert result["released"] and result["acceptance_status"] == expected
    measured = result["measurements"]["stream_1_result"]
    if expected == "NOT_EVALUATED":
        assert measured["measurement_gap"] and result["measurement_status"] == "INCONCLUSIVE"
    else:
        assert measured["observed_load"] == measured["requested_load"] == 1000


def test_hlt_cancel_waits_for_stop_and_keeps_unconfirmed_port(tmp_path):
    prepared = mcp_server.stc_orch_prepare(TRAFFIC, out_dir=str(tmp_path))

    async def run():
        cancel = asyncio.Event()
        client = HltClient(cancel, unconfirmed=True)
        result = await run_live(prepared["case"], client, cancel)
        assert not result["released"]
        assert any(error["code"] == "E_STOP_UNCONFIRMED" for error in result["errors"])
        assert [tool for tool, _ in client.calls].count("stc_hlt_cleanup") == 0
        assert [kwargs["params"].get("action") for tool, kwargs in client.calls
                if tool == "stc_hlt_action" and kwargs["action"] == "traffic_control"
                ] == ["run", "stop"]

    asyncio.run(run())


def test_protocol_adjacency_routes_high_level_and_asks_once():
    for name in ("BGP", "OSPF"):
        result = mcp_server.stc_orch_ask(f"建立 {name} 邻居")
        assert result["route"] == "hltapi"
        assert {item["field"] for item in result["questions"]} == {
            "ports", "chassis", name.lower(),
        }


def test_dhcpv4_routes_high_level_and_asks_once():
    asked = mcp_server.stc_orch_ask(DHCP)
    assert asked["route"] == "hltapi" and asked["recipe"] == "dhcpv4"
    assert {item["field"] for item in asked["questions"]} == {
        "chassis", "ports", "mac_addr", "num_sessions", "request_rate", "release_rate",
    }


@pytest.mark.parametrize("bound,minimum,expected", [
    (0, None, "NOT_EVALUATED"), (7, 10, "FAIL"), (20, 10, "PASS"),
])
def test_dhcpv4_deadline_keeps_valid_observed_counts(tmp_path, monkeypatch, bound,
                                                   minimum, expected):
    args = dict(DHCP_ARGS)
    if minimum is not None:
        args["acceptance"] = {"min_bound_sessions": minimum}
    prepared = mcp_server.stc_orch_prepare(DHCP, args, str(tmp_path))
    assert prepared["ok"] and prepared["recipe"] == "dhcpv4", prepared
    clock = [0.0]
    monkeypatch.setattr(generic_runner, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def advance(awaitable, timeout):
        awaitable.close()
        clock[0] += timeout
        raise asyncio.TimeoutError

    monkeypatch.setattr(generic_runner.asyncio, "wait_for", advance)
    calls = []

    class Client:
        async def call(self, tool, **kwargs):
            action = kwargs.get("action")
            calls.append((tool, action))
            if tool == "stc_hlt_cleanup":
                return {"released": True}
            if action == "dhcp_config":
                assert kwargs["params"]["num_sessions"] == 20
                return {"initial_state": {"stopped": True}}
            if action == "dhcp_stats":
                return {"configured_sessions": 20, "attempted": 20 if bound else 0,
                        "bound": bound, "all_bound": bound == 20}
            if action == "dhcp_state":
                return {"stopped": True, "current_bound": 0, "current_idle": 20}
            return {"ok": True}

    result = asyncio.run(run_live(prepared["case"], Client()))
    assert result["measurement_status"] == "VALID", result
    assert result["acceptance_status"] == expected and result["released"]
    assert result["measurements"]["acquisition"]["bound"] == bound
    assert calls.count(("stc_hlt_action", "dhcp_stats")) == (1 if bound == 20 else 2)
    assert calls[-3:] == [
        ("stc_hlt_action", "dhcp_control"), ("stc_hlt_action", "dhcp_state"),
        ("stc_hlt_cleanup", None),
    ]


@pytest.mark.parametrize("initial", [None, 7])
def test_dhcp_samples_returned_after_deadline_are_evidence_only(tmp_path, monkeypatch, initial):
    prepared = mcp_server.stc_orch_prepare(
        DHCP, {**DHCP_ARGS, "acceptance": {"min_bound_sessions": 10}}, str(tmp_path))
    clock = [0.0]
    calls = []
    monkeypatch.setattr(generic_runner, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def advance(awaitable, timeout):
        awaitable.close()
        clock[0] += timeout
        raise asyncio.TimeoutError

    monkeypatch.setattr(generic_runner.asyncio, "wait_for", advance)

    class Client:
        async def call(self, tool, **kwargs):
            action = kwargs.get("action")
            if tool == "stc_hlt_cleanup":
                return {"released": True}
            if action == "dhcp_state":
                return {"stopped": True, "current_bound": 0, "current_idle": 20}
            if action == "dhcp_stats":
                calls.append(clock[0])
                if initial is not None and len(calls) == 1:
                    return {"bound": initial, "all_bound": False}
                clock[0] += 2
                return {"bound": 20, "all_bound": True}
            return {"ok": True}

    result = asyncio.run(run_live(prepared["case"], Client()))
    assert calls == ([0.0] if initial is None else [0.0, 0.5])
    assert result["released"]
    assert any(row.get("payload", {}).get("bound") == 20 for row in result["receipts"])
    if initial is None:
        assert result["measurement_status"] == "INCONCLUSIVE"
        assert result["acceptance_status"] == "NOT_EVALUATED"
        assert any(err["code"] == "E_INSUFFICIENT_SAMPLES" for err in result["errors"])
    else:
        assert result["measurements"]["acquisition"]["bound"] == initial
        assert result["acceptance_status"] == "FAIL"


def test_dhcpv4_partial_configuration_retains_ports_if_stop_unconfirmed(
        tmp_path, monkeypatch):
    prepared = mcp_server.stc_orch_prepare(DHCP, DHCP_ARGS, str(tmp_path))
    assert prepared["ok"] and prepared["recipe"] == "dhcpv4", prepared
    ticks = count(0, 100)
    monkeypatch.setattr(generic_runner, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    calls = []

    class Client:
        async def call(self, tool, **kwargs):
            action = kwargs.get("action")
            calls.append((tool, action))
            if action == "dhcp_config":
                raise McpClientError("sync failed after group creation", tool=tool)
            if action == "dhcp_control":
                assert kwargs["params"]["action"] == "release"
            if action == "dhcp_state":
                return {"stopped": False}
            return {"ok": True}

    result = asyncio.run(run_live(prepared["case"], Client()))
    assert not result["released"] and result["active_unconfirmed"] == ["configure"], result
    assert any(error["code"] == "E_STOP_UNCONFIRMED" for error in result["errors"])
    assert calls == [("stc_hlt_connect", None), ("stc_hlt_action", "dhcp_config"),
                     ("stc_hlt_action", "dhcp_control"), ("stc_hlt_action", "dhcp_state")]


def test_native_requirement_runs_saved_plan_without_second_confirmation(tmp_path, monkeypatch):
    async def fake_generic(case, **kwargs):
        assert kwargs["fake"] is False
        saved = json.loads((tmp_path / "toolkit-case.json").read_text(encoding="utf8"))
        assert saved == case
        return {"status": "COMPLETED", "mode": "native", "route": "hltapi",
                "measurements": {}, "errors": [], "acceptance_status": "NOT_EVALUATED"}

    monkeypatch.setattr(mcp_server, "run_generic", fake_generic)
    result = asyncio.run(mcp_server.stc_orch_run(
        requirement=TRAFFIC, fake=False, out_dir=str(tmp_path)))
    assert result["status"] == "COMPLETED"


def test_background_generic_holds_common_latch_and_finishes(tmp_path, monkeypatch):
    async def exercise():
        release = asyncio.Event()

        async def fake_generic(case, **kwargs):
            assert kwargs["fake"] is False
            await release.wait()
            return {"status": "COMPLETED", "mode": "native", "route": case["route"]}

        monkeypatch.setattr(mcp_server, "run_generic", fake_generic)
        run = await mcp_server.stc_orch_run(
            requirement=TRAFFIC, fake=False, out_dir=str(tmp_path), background=True)
        assert run["status"] == "RUNNING"
        busy = await mcp_server.stc_orch_run(requirement=TRAFFIC)
        assert busy["error"]["code"] == "E_RUN_BUSY"
        release.set()
        await mcp_server._RUNS[run["run_id"]]["task"]
        result = await mcp_server.stc_orch_status(run["run_id"])
        assert result["status"] == "COMPLETED", result

    asyncio.run(exercise())


def test_special_catalog_uses_only_run_scoped_references(tmp_path):
    prepared = mcp_server.stc_orch_prepare(
        "测专有报文字段", {"recipe": "catalog", "chassis": "192.0.2.10",
                    "ports": ["1/1/1"], "catalog_reason": "固定专有字段仅目录可读",
                    "steps": [{"id": "read", "tool": "stc_api_get",
                               "args": {"handle": {"ref": ["port_1", "handle"]},
                                        "attrs": ["Location"]}}],
                    "result_ids": ["read"]}, str(tmp_path))
    assert prepared["ok"] and prepared["route"] == "catalog"
    case = prepared["case"]
    assert case["execution"]["steps"][2]["args"]["command"] == "AttachPorts"
    args = case["answers"]
    args["steps"][0]["args"]["handle"] = "port1"
    bad = mcp_server.stc_orch_prepare("测专有报文字段", args, str(tmp_path))
    assert bad["ok"] is False and "引用" in bad["error"]["message"]


def test_catalog_preserves_explicit_execution_contract(tmp_path):
    read = {"id": "read", "tool": "stc_api_get",
            "args": {"handle": {"ref": ["port_1", "handle"]}, "attrs": ["Location"]}}
    fields = {
        "steps": [read], "starts": [], "stop": [], "stop_checks": {}, "stop_targets": {},
        "collect": [], "cleanup": [], "result_ids": ["read"], "criteria": [],
    }
    answers = {"recipe": "catalog", "chassis": "192.0.2.10", "ports": ["1/1/1"],
               "catalog_reason": "专有端口属性经目录读取", **fields}
    prepared = mcp_server.stc_orch_prepare("读取专有端口位置", answers, str(tmp_path))
    assert prepared["ok"] and prepared["route"] == "catalog", prepared
    for field, value in fields.items():
        assert prepared["case"]["answers"][field] == value
    failed = mcp_server.stc_orch_prepare(
        "读取专有端口位置", {**answers, "result_id": "read"}, str(tmp_path))
    assert failed["error"]["code"] == "E_INPUT_INVALID"
    unimplemented = mcp_server.stc_orch_prepare(
        "读取专有端口位置", {**answers, "criteria": [
            {"ref": ["read", "attrs", "Location"], "max": 100, "percentile": 99},
        ]}, str(tmp_path))
    assert unimplemented["error"]["code"] == "E_METHOD_GAP"
    assert "percentile" in unimplemented["error"]["message"]


@pytest.mark.parametrize("attrs,status", [
    ({"SigFrameCount": "1000"}, "PASS"),
    ({}, "INCONCLUSIVE"),
])
def test_catalog_executes_reference_measurement_and_cleanup(tmp_path, attrs, status):
    case = mcp_server.stc_orch_prepare(
        "读取专有接口指标", {
            "recipe": "catalog", "chassis": "192.0.2.10", "ports": ["1/1/1"],
            "catalog_reason": "专有端口属性无厂商高层配方",
            "steps": [{"id": "child", "tool": "stc_api_get",
                       "args": {"handle": {"ref": ["port_1", "handle"]},
                                "attrs": ["children-AnalyzerPortResults"]}},
                      {"id": "read", "tool": "stc_api_get",
                       "args": {"handle": {"ref": ["child", "children", "AnalyzerPortResults", 0]},
                                "attrs": ["SigFrameCount"]}}],
            "result_ids": ["read"],
            "criteria": [{"ref": ["read", "attrs", "SigFrameCount"], "min": 100}],
        }, str(tmp_path))["case"]
    calls = []

    class Client:
        async def call(self, tool, **kwargs):
            calls.append((tool, kwargs))
            if tool == "stc_api_describe":
                name = kwargs["name"]
                return {"name": name, "parents": ["Port"] if name == "AnalyzerPortResults" else [],
                        "readonly": ["SigFrameCount"] if name == "AnalyzerPortResults" else [],
                        "writable": ({"PortList": {"type": "handle"},
                                      "AutoConnect": {"type": "bool"}}
                                     if name in {"AttachPorts", "DetachPorts"} else
                                     {"Location": {"type": "string"}})}
            if kwargs.get("dry_run"):
                return {"ok": True, "lint": []}
            if tool == "stc_api_connect":
                assert kwargs["ports"] == ["1/1/1"]
                return {"ok": True}
            if tool == "stc_api_create":
                if kwargs["object_type"] == "Port":
                    assert kwargs["parent"] == "project1"
                    assert kwargs["attrs"]["Location"] == "//192.0.2.10/1/1/1"
                    return {"handle": "port1"}
                return {"handle": "project1"}
            if tool == "stc_api_perform":
                assert kwargs["attrs"]["PortList"] == ["port1"]
                return {"completion": "completed"}
            if tool == "stc_api_get":
                if kwargs["handle"] == "port1":
                    return {"children": {"AnalyzerPortResults": ["results1"]}}
                assert kwargs["handle"] == "results1"
                return {"attrs": attrs}
            if tool == "stc_api_delete":
                assert kwargs["handle"] == "project1"
            if tool == "stc_api_disconnect":
                return {"disconnected": True}
            return {"ok": True}

    result = asyncio.run(run_live(case, Client()))
    assert result["status"] == status and result["released"] is True
    if attrs:
        assert result["checks"][0]["actual"] == 1000
    else:
        assert result["errors"][0]["code"] == "E_API_EVIDENCE"
    assert calls[-1][0] == "stc_api_disconnect"
    assert [args["command"] for tool, args in calls
            if tool == "stc_api_perform" and not args.get("dry_run")] == [
        "AttachPorts", "DetachPorts",
    ]

def test_fixed_load_with_loss_condition_uses_hlt_and_keeps_load(tmp_path):
    text = TRAFFIC.replace("1000fps", "20%负载") + "，测丢包率，要求零丢包"
    prepared = mcp_server.stc_orch_prepare(text, out_dir=str(tmp_path))
    plan = prepared["case"]["execution"]
    assert plan["recipe"] == "traffic"
    assert plan["steps"][0]["args"]["params"]["attrs"]["rate_percent"] == 20
    assert plan["criteria"][0]["max"] == 0
    assert "拓扑" in prepared["case_md"] and "前置条件" in prepared["case_md"]


def test_unknown_protocol_discovery_is_bounded_and_does_not_choose_catalog_write():
    response = mcp_server.stc_orch_ask("测试 DHCP 地址池回收")
    assert response["recipe"] == "discover" and response["search_terms"] == ["dhcpv4"]
    assert response["questions"] == []
    assert "questions_md" not in response


@pytest.mark.parametrize("requirement,answers,reason", [
    ("测 HTTP 吞吐", {"test_type": "rfc2544.throughput"}, "http"),
    ("测 IPv6 丢帧率曲线", {"test_type": "rfc2544.frame_loss_curve"}, "ipv6"),
    ("测 QoS 加吞吐", {}, "qos"),
    ("测吞吐与背靠背", {}, "back_to_back"),
    ("测吞吐和丢帧率曲线", {}, "frame_loss"),
    ("测交换性能", {"test_type": "rfc2544.throughput", "requirements": {
        "protocols": ["http"], "metrics": ["throughput"]}}, "http"),
    ("测吞吐", {"requirements": {"constraints": ["等待真实路由宣告"]}}, "真实路由宣告"),
])
def test_explicit_method_does_not_drop_other_required_dimensions(
        tmp_path, requirement, answers, reason):
    prepared = mcp_server.stc_orch_prepare(requirement, answers, str(tmp_path))
    assert prepared["recipe"] == "discover", prepared
    assert reason.casefold() in prepared["capability_gap"].casefold()
    assert prepared["case"]["answers"] == answers
    assert "stc_api_" not in prepared["case_md"]
    assert all("tool" not in step for step in prepared["case"]["steps"])


def test_bgp_with_explicit_throughput_keeps_adjacency_and_scopes_lookup():
    asked = mcp_server.stc_orch_ask("建立 BGP 邻接并测吞吐",
                                  {"test_type": "rfc2544.throughput"})
    assert asked["recipe"] == "bgp_traffic"
    blocked = mcp_server.stc_orch_ask("BGP 路由宣告后测吞吐",
                                    {"test_type": "rfc2544.throughput"})
    assert blocked["recipe"] == "discover"
    assert blocked["search_terms"] == ["bgp"]


def test_explicit_ipv4_requires_data_endpoints_and_l2_conflicts_with_ips(tmp_path):
    for requirement in (TRAFFIC, TRAFFIC.replace("固定流量", "测吞吐")):
        ipv4 = mcp_server.stc_orch_ask(requirement, {"requirements": {"address_family": "ipv4"}})
        assert {item["field"] for item in ipv4["questions"]} == {"src_ip", "dst_ip"}
        l2 = mcp_server.stc_orch_prepare(requirement, {
            "requirements": {"address_family": "l2"},
            "src_ip": "192.0.2.1", "dst_ip": "198.51.100.1",
        }, str(tmp_path))
        assert l2["error"]["code"] == "E_INPUT_INVALID"
    dhcp = mcp_server.stc_orch_ask(DHCP, {"requirements": {"address_family": "ipv4"}})
    assert {"src_ip", "dst_ip"}.isdisjoint(item["field"] for item in dhcp["questions"])


def test_structured_mfr_also_selects_concrete_metric(tmp_path):
    prepared = mcp_server.stc_orch_prepare(TRAFFIC.replace("固定流量", "测转发性能")
                                           .replace(" 1000fps", ""), {
        "requirements": {"metrics": ["mfr"]}, "mfr_step_fps": 1000,
    }, str(tmp_path))
    assert prepared["ok"], prepared
    assert prepared["intent"]["metric"] == "mfr"
    assert prepared["intent"]["test_type"] == "rfc2889.forwarding_rate"


def test_structured_throughput_overrides_a_tentative_forwarding_method(tmp_path):
    requirement = TRAFFIC.replace("固定流量", "测转发性能").replace(" 1000fps", "")
    prepared = mcp_server.stc_orch_prepare(
        requirement, {"requirements": {"metrics": ["throughput"]}}, str(tmp_path))
    assert prepared["ok"], prepared
    assert prepared["case"]["method_id"] == "rfc2544.throughput"


def test_mfr_shorthand_cannot_override_structured_frmol():
    blocked = mcp_server.stc_orch_ask(
        "测转发性能", {"requirements": {"metrics": ["frmol"]}, "metric": "mfr"})
    assert blocked["error"]["code"] == "E_METHOD_CONFLICT"
    assert not blocked.get("questions")


@pytest.mark.parametrize("requirement", [DHCP, "建立 BGP 邻接"])
@pytest.mark.parametrize("answers", [
    {"address_family": "l2"}, {"requirements": {"address_family": "l2"}},
])
def test_protocol_recipe_rejects_l2_regardless_of_input_form(requirement, answers):
    result = mcp_server.stc_orch_ask(requirement, answers)
    assert result["recipe"] == "discover", result
    assert "只覆盖 IPv4" in result["capability_gap"]
    assert not result["questions"]


@pytest.mark.parametrize("change,code", [
    ({"typo_field": 64}, "E_INPUT_INVALID"),
    ({"rate_percent": "20"}, "E_INPUT_INVALID"),
    ({"duration_sec": "10"}, "E_INPUT_INVALID"),
    ({"frame_sizes": [64, 512], "frame_size": 64}, "E_METHOD_GAP"),
    ({"capture_ports": ["1/1/2"]}, "E_METHOD_GAP"),
    ({"l4": {"protocol": "tcp", "src_port": 1, "dst_port": 2, "tcp_flags": "SYN"},
      "src_ip": "192.0.2.1", "dst_ip": "198.51.100.1"}, "E_METHOD_GAP"),
])
def test_known_bad_or_unconsumed_answers_do_not_become_questions(change, code, tmp_path):
    failed = mcp_server.stc_orch_prepare(TRAFFIC, change, str(tmp_path))
    assert failed["error"]["code"] == code
    assert not failed.get("questions")


def test_explicit_bps_reports_gap_when_hlt_does_not_support_unit(tmp_path):
    failed = mcp_server.stc_orch_prepare(TRAFFIC.replace("1000fps", "100 Mbps"),
                                       out_dir=str(tmp_path))
    assert failed["error"]["code"] == "E_METHOD_GAP"


def test_adjacency_two_explicit_ports_is_not_reported_as_missing():
    failed = mcp_server.stc_orch_ask("建立 BGP 邻接", {"ports": ["1/1/1", "1/1/2"]})
    assert failed["error"]["code"] == "E_METHOD_GAP"
    assert not failed.get("questions")


def test_generic_long_duration_and_other_explicit_frame_size(tmp_path):
    request = TRAFFIC.replace("128 字节 1秒", "1000 字节 3600秒")
    prepared = mcp_server.stc_orch_prepare(request, out_dir=str(tmp_path))
    assert prepared["ok"], prepared
    steps = {step["id"]: step for step in prepared["case"]["execution"]["steps"]}
    assert steps["stream_1"]["args"]["params"]["attrs"]["frame_size"] == 1000
    assert steps["start"]["args"]["params"]["duration"] == 3600
    assert steps["measure"]["args"]["seconds"] == 3600


def test_combined_rfc_metrics_keep_both_thresholds_and_revalidate_saved_scope(tmp_path):
    request = TRAFFIC.replace("固定流量", "测吞吐和平均时延不超过 50 微秒")
    answers = {"test_type": "rfc2544.throughput", "acceptance": {"throughput_min_pct": 75},
               "link_speed_bps": 1_000_000_000}
    prepared = mcp_server.stc_orch_prepare(request, answers, str(tmp_path))
    assert prepared["ok"], prepared
    case = prepared["case"]
    assert case["method_id"] == "rfc2544.latency"
    assert case["parameters"]["acceptance"] == {
        "throughput_min_pct": 75, "latency_avg_us_max": 50,
    }
    cli_args = ["run", "--case", str(tmp_path), "--fake", "--dry-run"]
    assert cli_main(cli_args) == 0
    case["answers"]["requirements"] = {"protocols": ["http"]}
    (tmp_path / "case.json").write_text(json.dumps(case), encoding="utf8")
    assert cli_main(cli_args) == 2


@pytest.mark.parametrize("requirement", [TRAFFIC, TRAFFIC.replace("固定流量", "测吞吐")])
def test_cli_ask_keeps_scope_and_supplied_frames_in_same_draft(requirement, tmp_path):
    answer_fields = {
        "frame_sizes": [1000],
        "requirements": {"address_family": "ipv4", "topology": "two_port_unidirectional"},
    }
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(answer_fields), encoding="utf8")
    assert cli_main(["ask", "--requirement", requirement.replace("128 字节 ", ""),
                     "--answers", str(answers),
                     "--out", str(tmp_path)]) == 0
    output = json.loads((tmp_path / "draft.json").read_text(encoding="utf8"))
    assert output["requirements"]["address_family"] == "ipv4"
    assert output["fields"]["frame_sizes"] == [1000]
    assert {item["field"] for item in output["questions"]} == {"src_ip", "dst_ip"}
    assert not any("帧长采用方法卡默认" in assumption for assumption in output["assumptions"])
    assert "帧长采用方法卡默认" not in (tmp_path / "questions.md").read_text(encoding="utf8")


@pytest.mark.parametrize("requirement,recipe", [
    ("建立BGP邻居", "bgp"),
    ("建立BGPv4邻居", "bgp"),
    ("BGP端口1/2/3 邻居", "bgp"),
    ("建立OSPF邻接", "ospf"),
    ("建立OSPFv2邻接", "ospf"),
    ("建立OSPFv2邻居", "ospf"),
    ("建立OSPFv3邻接", "discover"),
    ("建立BGPv4的IPv6邻居", "discover"),
    ("BGP建立20个邻居", "discover"),
    ("建立100个OSPFv2邻居", "discover"),
    ("establish 2 OSPFv2 neighbors", "discover"),
])
def test_adjacent_protocol_names_and_scope(requirement, recipe):
    response = mcp_server.stc_orch_ask(requirement)
    assert response["recipe"] == recipe, response


@pytest.mark.parametrize("requirement,gap", [
    ("严格按RFC2544做时延", "标记帧"),
    ("按 RFC 2544 标准做完整背靠背", "重复统计"),
    ("按 RFC2544 §26.3 测丢帧率曲线，满足全篇所有试验条件", "整套 RFC 条件"),
    ("执行 RFC2544 §26.2", "标记帧"),
])
def test_strict_rfc_measurements_discover_without_engineering_substitution(
        tmp_path, requirement, gap):
    prepared = mcp_server.stc_orch_prepare(requirement, out_dir=str(tmp_path))
    assert prepared["recipe"] == "discover", prepared
    assert prepared["questions"] == []
    assert gap in prepared["capability_gap"]
    assert prepared["case"]["requirement"] == requirement
    assert "execution" not in prepared["case"]
    assert "RFC2544" in prepared["case"]["queries"]


def test_neighbor_is_alive_during_the_same_hlt_session(tmp_path):
    args = {
        "recipe": "bgp", "measurement": "traffic", "protocol_port": "1/1/1",
        "bgp": {"local_ip_addr": "198.51.100.1", "remote_ip_addr": "198.51.100.2",
                "next_hop_ip": "198.51.100.2", "local_router_id": "198.51.100.1",
                "local_as": 65000, "remote_as": 65001, "netmask": "255.255.255.0"},
    }
    prepared = mcp_server.stc_orch_prepare(TRAFFIC, args, str(tmp_path))

    class Client(HltClient):
        ready = False

        async def call(self, tool, **kwargs):
            action = kwargs.get("action")
            if action in {"protocol_config", "protocol_control", "protocol_state"}:
                self.calls.append((tool, kwargs))
                if action == "protocol_config":
                    return {"initial_state": {"stopped": True}}
                if action == "protocol_control":
                    assert not self.running
                    self.ready = kwargs["params"]["action"] == "start"
                    return {"status": "1"}
                return {"ready": self.ready, "stopped": not self.ready}
            if action and action.startswith("traffic"):
                assert self.ready
            return await super().call(tool, **kwargs)

    assert prepared["recipe"] == "bgp_traffic", prepared
    client = Client()
    result = asyncio.run(run_live(prepared["case"], client))
    assert result["status"] == "COMPLETED", result
    assert not client.ready
    assert [tool for tool, _ in client.calls].count("stc_hlt_connect") == 1
    assert [tool for tool, _ in client.calls].count("stc_hlt_cleanup") == 1


def test_catalog_rejects_write_as_measurement_and_ok_as_stop(tmp_path):
    base = {"recipe": "catalog", "chassis": "192.0.2.10", "ports": ["1/1/1"],
            "catalog_reason": "少见端口只读属性",
            "steps": [{"id": "write", "tool": "stc_api_config",
                       "args": {"object_type": "Port", "attrs": {"Name": "echo"},
                                "handle": {"ref": ["port_1", "handle"]}}}],
            "result_ids": ["write"]}
    payload = mcp_server.stc_orch_prepare("专有属性", base, str(tmp_path))
    assert payload["error"]["code"] == "E_API_EVIDENCE"
    ref = {"ref": ["port_1", "handle"]}
    payload = mcp_server.stc_orch_prepare("专有属性", {
        **base, "steps": [
            {"id": "start", "tool": "stc_api_perform", "activity": "start",
             "args": {"command": "GeneratorStart", "attrs": {"GeneratorList": [ref]}}},
            {"id": "read", "tool": "stc_api_get", "args": {"handle": ref, "attrs": ["Online"]}},
        ], "result_ids": ["read"], "starts": ["start"],
        "stop_checks": {"start": ["confirm"]}, "stop_targets": {"confirm": ["start"]},
        "stop": [{"id": "confirm", "tool": "stc_api_get",
                  "args": {"handle": ref, "attrs": ["State"]},
                  "until": {"path": ["ok"], "equals": True, "timeout_sec": 1}}],
    }, str(tmp_path))
    assert not payload["ok"] and "停止观测" in payload["error"]["message"]

@pytest.mark.parametrize("handles,activity,code", [
    ({"ObjectList": "bfdRouterConfig1"}, "none", "E_API_SCOPE"),
    ({}, "none", "E_API_SCOPE"),
    ({"ObjectList": [{"ref": ["device", "handle"]}]}, "none", "E_API_ACTIVITY"),
])
def test_preflight_rejects_implicit_foreign_and_untracked_start_handles(
        tmp_path, handles, activity, code):
    ref = {"ref": ["port_1", "handle"]}
    args = {"recipe": "catalog", "chassis": "192.0.2.10", "ports": ["1/1/1"],
            "catalog_reason": "专有对象调试",
            "steps": [
                {"id": "device", "tool": "stc_api_create",
                 "args": {"object_type": "EmulatedDevice", "parent": ref}},
                {"id": "command", "tool": "stc_api_perform", "activity": activity,
                 "args": {"command": "BfdAdminUp", "attrs": handles}},
                {"id": "read", "tool": "stc_api_get",
                 "args": {"handle": ref, "attrs": ["Online"]}},
            ], "result_ids": ["read"]}

    class Metadata:
        async def call(self, tool, **kwargs):
            assert tool == "stc_api_describe", (tool, kwargs)
            name = kwargs["name"]
            attrs = {"Port": {"Location": {"type": "string"}},
                     "AttachPorts": {"AutoConnect": {"type": "bool"},
                                     "PortList": {"type": "handle"}},
                     "BfdAdminUp": {"ObjectList": {"type": "handle"}}}.get(name, {})
            return {"name": name, "writable": attrs, "readonly": ["Online"]}

    prepared = mcp_server.stc_orch_prepare("专有对象调试", args, str(tmp_path))
    assert prepared["ok"], prepared
    result = asyncio.run(run_live(prepared["case"], Metadata()))
    assert result["errors"][0]["code"] == code
    assert not result["released"]


def test_read_only_preflight_rejects_configured_attribute_echo(tmp_path):
    ref = {"ref": ["flow", "handle"]}
    args = {"recipe": "catalog", "chassis": "192.0.2.10", "ports": ["1/1/1"],
            "catalog_reason": "专有流配置",
            "steps": [
                {"id": "flow", "tool": "stc_api_create",
                 "args": {"object_type": "StreamBlock", "parent": {"ref": ["port_1", "handle"]},
                          "attrs": {"Load": 10, "LoadUnit": "PERCENT_LINE_RATE"}}},
                {"id": "read", "tool": "stc_api_get", "args": {"handle": ref, "attrs": ["Load"]}},
            ], "result_ids": ["read"], "criteria": [{"ref": ["read", "attrs", "Load"], "min": 10}]}

    class Metadata:
        async def call(self, tool, **kwargs):
            assert tool == "stc_api_describe", (tool, kwargs)
            name = kwargs["name"]
            attrs = {"Port": {"Location": {"type": "string"}},
                     "AttachPorts": {"AutoConnect": {"type": "bool"},
                                     "PortList": {"type": "handle"}},
                     "DetachPorts": {"PortList": {"type": "handle"}},
                     "StreamBlock": {"Load": {"type": "double"},
                                     "LoadUnit": {"type": "enum"}}}.get(name, {})
            return {"name": name, "writable": attrs, "readonly": ["State"]}

    prepared = mcp_server.stc_orch_prepare("专有流配置", args, str(tmp_path))
    assert prepared["ok"], prepared
    result = asyncio.run(run_live(prepared["case"], Metadata()))
    assert result["errors"][0]["code"] == "E_API_EVIDENCE"
    assert result["acceptance_status"] == "NOT_EVALUATED"


@pytest.mark.parametrize("valid", [False, True])
def test_catalog_subscription_requires_typed_fields_and_actual_rows(tmp_path, valid):
    ref = {"ref": ["project", "handle"]}
    view = {"config_type": "Port", "result_type": "AnalyzerPortResults",
            "attrs": ["SigFrameCount"]}
    options = {
        "recipe": "catalog", "catalog_reason": "读取专有统计计数",
        "chassis": "192.0.2.10", "ports": ["1/1/1"], "result_ids": ["read"],
        "steps": [
            {"id": "results", "tool": "stc_api_subscribe",
             "args": {"parent": ref, **(view if valid else {})}},
            {"id": "read", "tool": "stc_api_results",
             "args": {"dataset": {"ref": ["results", "dataset"]}, "attrs": ["SigFrameCount"]}},
        ],
    }
    prepared = mcp_server.stc_orch_prepare("读取专有统计计数", options, str(tmp_path))
    if not valid:
        assert not prepared["ok"] and "config_type" in prepared["error"]["message"]
        return

    class Client:
        def __init__(self, rows):
            self.rows = rows

        async def call(self, tool, **kwargs):
            if tool == "stc_api_describe":
                name = kwargs["name"]
                attrs = {"Port": {"Location": {"type": "string"}},
                         "AttachPorts": {"AutoConnect": {"type": "bool"},
                                         "PortList": {"type": "handle"}},
                         "DetachPorts": {"PortList": {"type": "handle"}}}.get(name, {})
                return {"name": name, "writable": attrs, "readonly": ["SigFrameCount"]}
            if kwargs.get("dry_run"):
                return {"lint": []}
            if tool == "stc_api_create":
                return {"handle": kwargs["object_type"].lower() + "1"}
            if tool == "stc_api_subscribe":
                return {"dataset": "dataset1"}
            if tool == "stc_api_results":
                return {"rows": self.rows, "count": len(self.rows)}
            if tool == "stc_api_disconnect":
                return {"disconnected": True}
            return {"ok": True}

    assert prepared["ok"], prepared
    for rows, status in [([], "INCONCLUSIVE"),
                         ([{"attrs": {}}], "INCONCLUSIVE"),
                         ([{"attrs": {"SigFrameCount": "0"}}], "COMPLETED")]:
        result = asyncio.run(run_live(prepared["case"], Client(rows)))
        assert result["status"] == status, result


def test_installed_vendor_definition_is_saved_for_exact_preflight(tmp_path):
    definition = {
        "name": "vendor_example", "kind": "hlt", "revision": 2,
        "summary": "单协议实例就绪检查",
        "steps": [{"id": "config", "command": "emulation_bgp_config",
                   "parameters": {"local_as": {"type": "int"}}},
                  {"id": "start"}, {"id": "stop"}, {"id": "state"}],
    }
    opts = {"recipe": "vendor", "vendor_recipe": definition, "vendor_params": {"local_as": 65001},
            "chassis": "192.0.2.10", "ports": ["1/1/1"]}
    prepared = mcp_server.stc_orch_prepare("厂商单对象状态", opts, str(tmp_path))
    assert prepared["ok"] and prepared["route"] == "hltapi"
    plan = prepared["case"]["execution"]
    assert plan["recipe"] == "vendor:vendor_example"
    assert plan["recipe_definition"] == definition
    assert plan["steps"][0]["args"]["params"]["attrs"] == {"local_as": 65001}

    tagged = {**definition, "steps": [
        {**definition["steps"][0], "attrs": {"vlan_id": 100}}, *definition["steps"][1:]]}
    prepared = mcp_server.stc_orch_prepare("建立 BGP 邻居，VLAN100",
                                           {**opts, "vendor_recipe": tagged}, str(tmp_path))
    assert prepared["ok"], prepared
    assert prepared["case"]["execution"]["recipe_definition"]["steps"][0]["attrs"]["vlan_id"] == 100

    scoped = {**opts, "requirements": {"protocols": ["bgp"], "metrics": ["adjacency"],
                                    "topology": "single_port"}}
    assert mcp_server.stc_orch_prepare("厂商单对象状态", scoped, str(tmp_path))["ok"]
    scoped["requirements"]["metrics"] = ["throughput"]
    blocked = mcp_server.stc_orch_prepare("厂商单对象状态", scoped, str(tmp_path))
    assert blocked["error"]["code"] == "E_METHOD_GAP"
    assert "throughput" in blocked["error"]["message"]


@pytest.mark.parametrize("failed", [False, True])
def test_staged_hlt_case_binds_snapshot_and_stops_after_configuration_failure(tmp_path, failed):
    recipe = (Path(__file__).resolve().parents[2] / "toolkit" / "recipes"
              / "bgp_ipv4_route_block.json")
    definition = json.loads(recipe.read_text(encoding="utf-8"))
    params = {
        "config": {"local_ip_addr": "198.51.100.1", "remote_ip_addr": "198.51.100.2",
                   "next_hop_ip": "198.51.100.2", "local_router_id": "198.51.100.1",
                   "local_as": 65001, "remote_as": 65002, "netmask": 24},
        "route_block": {"prefix": "203.0.113.5", "next_hop": "198.51.100.1"},
    }
    answers = {"recipe": "vendor", "vendor_recipe": definition, "vendor_params": params,
               "chassis": "192.0.2.10", "ports": ["1/1/1"]}
    requirement = "配置本地 IPv4 BGP 路由块并观察单邻居状态"
    prepared = mcp_server.stc_orch_prepare(requirement, answers, str(tmp_path))
    assert prepared["ok"] and prepared["route"] == "hltapi", prepared
    case = prepared["case"]
    assert case["execution"]["vendor_params"] == params
    assert [step["id"] for step in case["execution"]["steps"]][:3] == [
        "configure", "configure_route_block", "start"]
    blocked = mcp_server.stc_orch_prepare(requirement + "和 DUT 路由学习", answers, str(tmp_path))
    assert blocked["error"]["code"] == "E_METHOD_GAP"
    for suffix, condition in (("，VLAN100", "vlan_id=100"), ("，DSCP46", "dscp=46"),
                              ("，PCP5", "vlan_priority=5")):
        blocked = mcp_server.stc_orch_prepare(requirement + suffix, answers, str(tmp_path))
        assert blocked["error"]["code"] == "E_METHOD_GAP"
        assert condition in blocked["error"]["message"]

    class Client:
        actions = []
        running = False

        async def call(self, tool, **kwargs):
            if tool == "stc_hlt_connect":
                assert kwargs["recipe_definition"] == definition
                assert kwargs["vendor_params"] == params
                return {"ok": True}
            if tool == "stc_hlt_cleanup":
                self.actions.append("cleanup")
                return {"ok": True, "released": True}
            action, args = kwargs["action"], kwargs["params"]
            if action == "vendor_config":
                step = args["step_id"]
                assert args == {"port": "1/1/1", "step_id": step}
                self.actions.append(step)
                if step == "config":
                    return {"handle": "router1"}
                if failed:
                    raise McpClientError("route config failed", tool=tool)
                return {"handle": "route1", "initial_state": {"stopped": True}}
            if action == "protocol_control":
                self.actions.append(args["action"])
                self.running = args["action"] == "start"
                return {"ok": True}
            assert action == "protocol_state"
            return {"ready": self.running, "stopped": not self.running}

    client = Client()
    result = asyncio.run(run_live(case, client))
    assert result["released"] is True
    expected = [] if failed else ["start"]
    assert client.actions == ["config", "route_block", *expected, "stop", "cleanup"]
    assert result["status"] == ("INCONCLUSIVE" if failed else "COMPLETED")
    assert result["acceptance_status"] == "NOT_EVALUATED"
    assert result["measurements"] == ({} if failed else {
        "established": {"ready": True, "stopped": False}})


def test_catalog_reason_does_not_override_unmapped_protocol_requirement(tmp_path):
    blocked = mcp_server.stc_orch_prepare("测 HTTP 吞吐", {
        "recipe": "catalog", "catalog_reason": "无高层方案",
        "chassis": "192.0.2.10", "ports": ["1/1/1"],
        "steps": [{"id": "read", "tool": "stc_api_get",
                   "args": {"handle": {"ref": ["port_1", "handle"]}, "attrs": ["Location"]}}],
        "result_ids": ["read"],
    }, str(tmp_path))
    assert blocked["error"]["code"] == "E_METHOD_GAP"
    assert not blocked.get("questions")

def test_two_running_generators_require_both_stop_observations(tmp_path):
    gen = [{"ref": [f"children_{number}", "children", "Generator", 0]} for number in (1, 2)]
    ports = [{"ref": [f"port_{number}", "handle"]} for number in (1, 2)]
    read_id = "first_state"
    args = {
        "recipe": "catalog", "chassis": "192.0.2.10", "ports": ["1/1/1", "1/1/2"],
        "catalog_reason": "专有生成器结果诊断",
        "steps": [
            *[{"id": f"children_{number}", "tool": "stc_api_get",
               "args": {"handle": port, "attrs": ["children-Generator"]}}
              for number, port in enumerate(ports, 1)],
            {"id": "start", "tool": "stc_api_perform", "activity": "start",
             "args": {"command": "GeneratorStart", "attrs": {"GeneratorList": gen}}},
            {"id": read_id, "tool": "stc_api_get",
             "args": {"handle": gen[0], "attrs": ["State"]}},
        ],
        "result_ids": [read_id],
        "starts": ["start"],
        "stop_checks": {"start": ["left", "right"]},
        "stop_targets": {"stop": ["start"], "left": ["start"], "right": ["start"]},
        "stop": [
            {"id": "stop", "tool": "stc_api_perform", "activity": "stop",
             "args": {"command": "GeneratorStop", "attrs": {"GeneratorList": gen}}},
            *[{"id": label, "tool": "stc_api_get",
               "args": {"handle": handle, "attrs": ["State"]},
               "until": {"path": ["attrs", "State"], "equals": "STOPPED", "timeout_sec": 0.1}}
              for label, handle in zip(("left", "right"), gen, strict=True)],
        ],
    }

    class Client:
        def __init__(self):
            self.invocations = []
            self.port_number = 0

        async def call(self, tool, **kwargs):
            self.invocations.append((tool, kwargs))
            if tool == "stc_api_describe":
                name = kwargs["name"]
                attrs = {"Port": {"Location": {"type": "string"}},
                         "AttachPorts": {"AutoConnect": {"type": "bool"},
                                         "PortList": {"type": "handle"}},
                         "DetachPorts": {"PortList": {"type": "handle"}},
                         "GeneratorStart": {"GeneratorList": {"type": "handle"}},
                         "GeneratorStop": {"GeneratorList": {"type": "handle"}}}.get(name, {})
                return {"name": name, "writable": attrs,
                        "children": ["Generator"] if name == "Port" else [],
                        "readonly": ["State"] if name == "Generator" else []}
            if kwargs.get("dry_run"):
                return {"lint": []}
            if tool == "stc_api_create":
                if kwargs["object_type"] == "Project":
                    return {"handle": "project1"}
                self.port_number += 1
                return {"handle": f"port{self.port_number}"}
            if tool == "stc_api_get":
                if kwargs["attrs"] == ["children-Generator"]:
                    return {"children": {"Generator": [kwargs["handle"].replace("port", "gen")]}}
                return {"attrs": {"State": "STOPPED" if kwargs["handle"] == "gen1" else "RUNNING"}}
            return {"ok": True, "completion": "completed"}

    prepared = mcp_server.stc_orch_prepare("专有生成器结果诊断", args, str(tmp_path))
    assert prepared["ok"], prepared
    client = Client()
    result = asyncio.run(run_live(prepared["case"], client))
    assert result["active_unconfirmed"] == ["start"]
    assert result["acceptance_status"] == "NOT_EVALUATED"
    assert all(call.get("command") != "DetachPorts" for _, call in client.invocations)
    assert all(tool != "stc_api_disconnect" for tool, _ in client.invocations)


def test_engineering_throughput_search_refines_then_retests_same_session(tmp_path, monkeypatch):
    args = {
        "recipe": "ospf", "measurement": "throughput", "protocol_port": "1/1/1",
        "rate_min": 10, "rate_max": 100, "max_rounds": 3,
        "acceptance": {"throughput_rate_pct_min": 50},
        "ospf": {"intf_ip_addr": "198.51.100.1", "router_id": "198.51.100.1",
                 "gateway_ip_addr": "198.51.100.2", "intf_prefix_length": 24,
                 "area_id": "0.0.0.0", "network_type": "ptop",
                 "mac_address_start": "02:00:00:00:00:01"},
    }
    ticks = count(0, 100)
    monkeypatch.setattr(generic_runner, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    text = TRAFFIC.replace(" 固定流量 ", " 邻居保持期间测工程吞吐 ").replace(" 1000fps", "")
    prepared = mcp_server.stc_orch_prepare(text, args, str(tmp_path))
    assert prepared["recipe"] == "ospf_traffic", prepared

    class Client(HltClient):
        ready = False
        rate = 100

        async def call(self, tool, **kwargs):
            action = kwargs.get("action")
            if action in {"protocol_config", "protocol_control", "protocol_state",
                          "traffic_rate", "traffic_stats"}:
                self.calls.append((tool, kwargs))
                if action == "protocol_config":
                    return {"initial_state": {"stopped": True}}
                if action == "protocol_control":
                    self.ready = kwargs["params"]["action"] == "start"
                    return {"status": "1"}
                if action == "protocol_state":
                    return {"ready": self.ready, "stopped": not self.ready}
                assert self.ready and not self.running
                if action == "traffic_rate":
                    self.rate = kwargs["params"]["rate_percent"]
                    return {"rate_percent": self.rate}
                seconds = next(args["params"]["duration"] for _, args in reversed(self.calls)
                               if args.get("params", {}).get("action") == "run")
                tx = int(1e9 * self.rate / 100 * seconds / ((128 + 20) * 8))
                rx = tx if self.rate <= 60 else tx - 1
                params = kwargs["params"]
                return {"tx_frames": tx, "rx_frames": rx, "loss_pct": 100 * (tx - rx) / tx,
                        "rx_unique_frames": rx, "rx_duplicate_frames": 0,
                        "tx_duration_sec": seconds, "tx_line_bps": 1e9,
                        "stream": params["stream"], "tx_port": params["tx"],
                        "rx_port": params["rx"]}
            return await super().call(tool, **kwargs)

    client = Client()
    result = asyncio.run(run_live(prepared["case"], client))
    assert result["status"] == "PASS", result
    assert result["search_outcome"]["termination"] == "round_budget"
    assert result["search_outcome"]["verified_offered_pct"] == pytest.approx(55)
    assert [row["rate_pct"] for row in result["search_trials"]] == [100, 10, 55]
    runs = [args["params"]["duration"] for _, args in client.calls
            if args.get("action") == "traffic_control" and args["params"]["action"] == "run"]
    assert runs == [1, 1, 1, 60]
    assert [tool for tool, _ in client.calls].count("stc_hlt_connect") == 1
    assert [tool for tool, _ in client.calls].count("stc_hlt_cleanup") == 1
