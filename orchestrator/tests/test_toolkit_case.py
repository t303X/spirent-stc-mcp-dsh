"""Unit tests for the structured toolkit case and its offline runner."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from conftest import CATALOG_DIR
from stc_orchestrator import mcp_server
from stc_orchestrator.case import CaseError
from stc_orchestrator.catalog import load_catalog
from stc_orchestrator.intake import parse_requirement
from stc_orchestrator.mcp_client import McpClientError
from stc_orchestrator.toolkit_case import (
    OFFLINE_STATUS,
    build_toolkit_case,
    is_toolkit_case,
    load_toolkit_case,
    render_toolkit_report,
    result_stub,
    run_offline,
    validate_toolkit_case,
    write_toolkit_outputs,
)

OSPF = "测一下 OSPF 路由收敛，机箱 10.132.238.189，tx 1/1/1，rx 1/1/2"


def _draft():
    return parse_requirement(OSPF, load_catalog(CATALOG_DIR))


class _StubClient:
    """Canned toolkit responses: enough to exercise every offline step."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_recipe = False
        self.fail_describe = False

    async def call(self, tool: str, /, **args: Any) -> dict[str, Any]:
        self.calls.append((tool, args))
        if tool == "stc_api_describe" and self.fail_describe:
            raise McpClientError(
                "catalog miss", tool=tool,
                envelope={"ok": False,
                          "error": {"code": "E_API_UNKNOWN",
                                    "message": "not in catalog"}})
        if tool == "stc_api_search":
            query = args["query"]
            return {"ok": True, "query": query, "kind": "any", "count": 2,
                    "results": [
                        {"name": f"{query}Config", "kind": "config_type",
                         "summary": "cfg"},
                        {"name": f"{query}Start", "kind": "command",
                         "summary": "cmd"},
                    ]}
        if tool == "stc_api_describe":
            kind = args["kind"]
            writable = {} if kind == "command" else {"Mode": {"values": ["ON", "OFF"]}}
            return {"ok": True, "name": args["name"], "kind": kind,
                    "required_op": "commands" if kind == "command" else "objects",
                    "executable": False,
                    "parents": ["port"], "children": [],
                    "writable": writable, "readonly": []}
        if tool == "stc_api_help":
            return {"ok": True, "name": args["name"],
                    "help": "Object: X\n Attributes:\n  name - "}
        if tool == "stc_api_examples":
            return {"ok": True, "query": args["query"], "count": 1,
                    "results": [{"path": "SampleScripts/bgp.tcl",
                                 "purpose": "BGP sample"}]}
        if tool == "stc_api_recipe":
            if self.fail_recipe:
                raise McpClientError(
                    "recipe 返回错误信封", tool=tool,
                    envelope={"ok": False,
                              "error": {"code": "E_API_RECIPE_UNKNOWN"}})
            if "name" in args:
                return {"ok": True, "recipe": {"name": args["name"], "title": "OSPF",
                                               "steps": [{"tool": "stc_api_create"}]}}
            return {"ok": True, "query": args["query"], "count": 1,
                    "results": [{"name": "ospf_router", "title": "OSPF",
                                 "step_count": 8}]}
        raise AssertionError(f"unexpected tool {tool}")


def test_build_toolkit_case_is_structured_and_gated() -> None:
    case = build_toolkit_case(_draft())
    assert case["case_id"].startswith("TC-TOOLKIT-")
    assert case["route"] == "toolkit"
    assert case["queries"] == ["ospf"]
    ids = [step["id"] for step in case["steps"]]
    assert ids == ["K1"]
    gated = [step for step in case["steps"] if step["requires_gate"]]
    assert {step["id"] for step in gated} == set()
    assert len(case["assertions"]) == 5
    assert any("TOOLKIT-DRY-RUN" in item for item in case["verdict_policy"])


def test_offline_runner_records_receipts_and_stays_dry_run() -> None:
    case = build_toolkit_case(_draft())
    client = _StubClient()
    result = asyncio.run(run_offline(case, client))
    assert result["status"] == OFFLINE_STATUS
    assert result["errors"] == []
    assert result["gate"]["closed"] is True
    assert {item["executable"] for item in result["gate"]["candidates"]} == {False}
    for name in ("search", "describe", "examples", "recipes"):
        assert result["knowledge"][name], name
    assert result["knowledge"]["help"] == [], "known classes need no Tcl help"
    assert result["knowledge"]["describe"][0]["writable"]["Mode"]["values"] == ["ON", "OFF"]
    assert result["knowledge"]["recipes"][0]["results"][0]["steps"]
    assert set(result["pending_steps"]) == set()
    assert len(result["receipts"]) == len(client.calls)
    report = render_toolkit_report(result)
    for section in ("## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6."):
        assert section in report
    assert OFFLINE_STATUS in report


def test_offline_discovery_does_not_launch_tcl_help_for_unknown_class() -> None:
    """Ordinary capability discovery stays independent of the STC install."""
    client = _StubClient()
    client.fail_describe = True
    result = asyncio.run(run_offline(build_toolkit_case(_draft()), client))
    assert not any(tool == "stc_api_help" for tool, _ in client.calls)
    assert not result["knowledge"]["help"]
    assert result["status"] == "INCONCLUSIVE"


def test_offline_runner_error_becomes_inconclusive() -> None:
    case = build_toolkit_case(_draft())
    client = _StubClient()
    client.fail_recipe = True
    result = asyncio.run(run_offline(case, client))
    assert result["status"] == "INCONCLUSIVE"
    assert {error["code"] for error in result["errors"]} == {"E_API_RECIPE_UNKNOWN"}


def test_write_toolkit_outputs(tmp_path: Path) -> None:
    case = build_toolkit_case(_draft())
    result = asyncio.run(run_offline(case, _StubClient()))
    paths = write_toolkit_outputs(case, result, tmp_path)
    assert paths["toolkit_case"].is_file()
    assert paths["toolkit_result"].is_file()
    report = paths["toolkit_report"].read_text(encoding="utf-8")
    assert "# 通用 API 层（toolkit）测试报告" in report
    assert OFFLINE_STATUS in report

def test_toolkit_case_records_v2_revision_and_input_snapshot() -> None:
    case = build_toolkit_case(_draft())
    assert case["case_kind"] == "toolkit"
    assert case["schema_version"] == "2.0"
    assert case["revision"] == 1
    assert case["created_at"]
    assert case["requirement"] == OSPF
    assert case["answers"] == {}
    assert "spec_hash" not in case
    assert "generated_at" not in case
    validate_toolkit_case(case)

    second = build_toolkit_case(_draft(), {"chassis": "10.132.238.189"},
                                revision=2)
    assert second["revision"] == 2
    assert second["answers"] == {"chassis": "10.132.238.189"}
    assert second["case_id"] != case["case_id"]
    for bad in (0, -1, True, "1"):
        with pytest.raises(CaseError, match="revision"):
            validate_toolkit_case({**case, "revision": bad})


@pytest.mark.parametrize("patch", [
    {"schema_version": "1.0"},
    {"spec_hash": "0" * 64},
], ids=["schema_1_0", "spec_hash"])
def test_old_toolkit_case_format_is_rejected(patch: dict) -> None:
    case = {**build_toolkit_case(_draft()), **patch}
    with pytest.raises(CaseError, match="旧版 toolkit 用例"):
        validate_toolkit_case(case)


def test_toolkit_case_missing_field_and_roundtrip(tmp_path: Path) -> None:
    case = build_toolkit_case(_draft())
    broken = {key: value for key, value in case.items() if key != "assertions"}
    with pytest.raises(CaseError) as excinfo:
        validate_toolkit_case(broken)
    assert "缺少字段" in str(excinfo.value)

    target = tmp_path / "toolkit-case.json"
    target.write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
    assert is_toolkit_case(target) is True
    assert load_toolkit_case(target)["case_id"] == case["case_id"]
    assert load_toolkit_case(target)["revision"] == 1
    assert is_toolkit_case(tmp_path / "missing.json") is False


def test_result_stub_is_complete_and_inconclusive() -> None:
    case = build_toolkit_case(_draft())
    stub = result_stub(case, {"code": "E_TOOLKIT_UNREACHABLE", "tool": "",
                             "message": "down"})
    assert stub["status"] == "INCONCLUSIVE"
    assert stub["steps"] == case["steps"]
    assert stub["pending_steps"] == [
        step["id"] for step in case["steps"] if step["requires_gate"]]
    assert stub["assertion_results"] == []
    assert stub["errors"][0]["code"] == "E_TOOLKIT_UNREACHABLE"
    report = render_toolkit_report(stub)
    assert "INCONCLUSIVE" in report
    assert "## 4. 结构化步骤状态" in report


class _ZeroHitClient(_StubClient):
    async def call(self, tool: str, /, **args: Any) -> dict[str, Any]:
        if tool == "stc_api_search":
            self.calls.append((tool, args))
            return {"ok": True, "query": args["query"], "count": 0, "results": []}
        return await super().call(tool, **args)


def test_zero_hit_search_is_env_unsupported() -> None:
    case = build_toolkit_case(_draft())
    client = _ZeroHitClient()
    result = asyncio.run(run_offline(case, client))
    assert result["status"] == "INCONCLUSIVE"
    assert any(error["code"] == "E_ENV_UNSUPPORTED" for error in result["errors"])
    a1 = [item for item in result["assertion_results"] if item["id"] == "A1"][0]
    assert a1["status"] == "failed"


_BGP_ROUTE = "配置本地 IPv4 BGP 路由块并观察单邻居状态"


class _HltLookupClient(_ZeroHitClient):
    def __init__(self, *, summary_only: bool = False) -> None:
        super().__init__()
        source = (Path(__file__).resolve().parents[2] / "toolkit" / "recipes"
                  / "bgp_ipv4_route_block.json")
        self.definition = json.loads(source.read_text(encoding="utf-8"))
        self.summary = {key: self.definition[key] for key in ("name", "kind", "summary")}
        self.summary_only = summary_only

    async def call(self, tool: str, /, **args: Any) -> dict[str, Any]:
        if tool != "stc_api_recipe":
            return await super().call(tool, **args)
        self.calls.append((tool, args))
        if "query" in args:
            return {"ok": True, "results": [self.summary]}
        assert args["name"] == self.definition["name"]
        return {"ok": True, "recipe": self.summary if self.summary_only else self.definition}


def test_discovery_short_circuits_on_complete_high_level_match() -> None:
    case = build_toolkit_case(parse_requirement(_BGP_ROUTE, load_catalog(CATALOG_DIR)),
                              {"search_terms": ["bgp", "route"]})
    client = _HltLookupClient()
    result = asyncio.run(run_offline(case, client))
    name = client.definition["name"]
    assert client.calls == [("stc_api_recipe", {"query": "bgp"}),
                            ("stc_api_recipe", {"name": name})]
    assert result["status"] == OFFLINE_STATUS and not result["errors"]
    assert result["knowledge"]["matched_hlt"] == name
    assert result["knowledge"]["recipes"] == [{"query": "bgp", "results": [client.definition]}]
    assert not result["knowledge"]["search"]
    assert result["gate"]["status"] == "not_checked"
    continuation = result["continuation"]
    assert continuation["status"] == "needs_input"
    assert {item["field"] for item in continuation["questions"]} == {
        "chassis", "ports", "vendor_params",
    }
    assert continuation["arguments"] == {
        "requirement": _BGP_ROUTE,
        "answers": {"recipe": "vendor", "vendor_recipe": client.definition},
    }
    assert result["assertion_results"][0]["status"] == "not_applicable"
    assert f"verify_hlt.py --recipe vendor:{name}" in render_toolkit_report(result)


@pytest.mark.parametrize(("suffix", "answers", "summary_only"), [
    ("", {}, True),
    ("", {"requirements": {"metrics": ["route_learning"]}}, False),
    ("和 DUT 路由学习", {}, False),
    ("和路由收敛", {}, False),
    ("并抓包检查", {}, False),
    ("，VLAN100", {}, False),
    ("，DSCP 46", {}, False),
    ("，PCP 5", {}, False),
    ("", {"ports": ["1/1/1", "1/1/2"]}, False),
])
def test_discovery_checks_catalog_for_incomplete_high_level_match(suffix, answers, summary_only):
    case = build_toolkit_case(parse_requirement(_BGP_ROUTE + suffix, load_catalog(CATALOG_DIR)),
                              {**answers, "search_terms": ["bgp", "route"]})
    client = _HltLookupClient(summary_only=summary_only)
    result = asyncio.run(run_offline(case, client))
    assert [args["query"] for tool, args in client.calls if tool == "stc_api_search"] == [
        "bgp", "route"]
    assert sum(tool == "stc_api_recipe" and "name" in args for tool, args in client.calls) == 1
    assert "matched_hlt" not in result["knowledge"]
    assert "continuation" not in result
    assert result["assertion_results"][0]["status"] == "failed"
    assert {item["code"] for item in result["errors"]} == {"E_ENV_UNSUPPORTED"}


@pytest.mark.parametrize("missing_param", [False, True])
def test_public_discovery_continuation_reuses_complete_inputs_and_runs_existing_preview(
        tmp_path, monkeypatch, missing_param):
    client = _HltLookupClient()

    class Channel:
        async def __aenter__(self):
            return client

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr("stc_orchestrator.generic_runner.McpStdioClient",
                        lambda *a, **kw: Channel())
    params = {
        "config": {"local_ip_addr": "198.51.100.1", "remote_ip_addr": "198.51.100.2",
                   "next_hop_ip": "198.51.100.1", "local_router_id": "198.51.100.1",
                   "local_as": 65001, "remote_as": 65002, "netmask": 24},
        "route_block": {"prefix": "203.0.113.5", "next_hop": "198.51.100.1"},
    }
    given_params = {**params, "route_block": {"prefix": "203.0.113.5"}} if missing_param else params
    supplied = {"requirements": {"protocols": ["bgp"], "metrics": ["adjacency"],
                                 "topology": "single_port", "address_family": "ipv4"},
                "chassis": "192.0.2.10", "ports": ["1/1/1"],
                "search_terms": ["bgp", "route"], "vendor_params": given_params}
    discovered = asyncio.run(mcp_server.stc_orch_run(
        _BGP_ROUTE, supplied, out_dir=str(tmp_path / "discovery")))
    assert discovered["status"] == OFFLINE_STATUS, discovered
    assert discovered["case"]["answers"] == supplied
    next_step = discovered["continuation"]
    assert next_step["status"] == ("needs_input" if missing_param else "ready")
    assert {item["field"] for item in next_step["questions"]} == (
        {"vendor_params"} if missing_param else set())
    arguments = next_step["arguments"]
    assert arguments["requirement"] == _BGP_ROUTE
    assert arguments["answers"] == {
        **{key: value for key, value in supplied.items() if key != "search_terms"},
        "recipe": "vendor", "vendor_recipe": client.definition,
    }
    if missing_param:
        arguments["answers"]["vendor_params"] = params

    resumed = asyncio.run(mcp_server.stc_orch_run(
        **arguments, fake=True, out_dir=str(tmp_path / "preview")))
    assert resumed["status"] == "PLAN_PREVIEW", resumed
    assert resumed["case"]["execution"]["recipe_definition"] == client.definition
    assert resumed["case"]["execution"]["vendor_params"] == params
    assert resumed["case"]["requirements"] == discovered["case"]["requirements"]
    assert [tool for tool, _ in client.calls] == ["stc_api_recipe", "stc_api_recipe"]
