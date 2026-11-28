"""Vendor HLTAPI sessions backed by the existing framed Tcl bridge."""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

from spirent_mcp.bridge.tcl_bridge import TclBridge
from spirent_mcp.config import CONFIG
from spirent_mcp.core.safety import allowlisted, validate_chassis, validate_locations
from spirent_mcp.core.tcl import tcl_quote

from . import gate, recipes, tclgen
from .hlt_benchmark import (
    SETUPS as BENCHMARK_SETUPS,
)
from .hlt_benchmark import (
    benchmark_config,
    benchmark_readback_valid,
    benchmark_results,
    benchmark_start,
    benchmark_state,
    benchmark_stop_generators,
    benchmark_stop_sequence,
    benchmark_stopped,
)
from .hlt_caching import RECIPE as CACHING_RECIPE
from .hlt_caching import caching_config, caching_readback_valid, caching_results
from .hlt_dhcp import dhcp_config, dhcp_control, dhcp_readback_valid, dhcp_state, dhcp_stats
from .hlt_errors import _error
from .hlt_forwarding import RECIPE as FORWARDING_RECIPE
from .hlt_forwarding import (
    forwarding_config,
    forwarding_profile_valid,
    forwarding_readback_valid,
    forwarding_results,
)
from .hlt_learning_rate import RECIPE as LEARNING_RECIPE
from .hlt_learning_rate import (
    learning_rate_config,
    learning_rate_readback_valid,
    learning_rate_results,
)
from .hlt_protocol import protocol_config, protocol_control, protocol_state, vendor_config
from .hlt_traffic import (
    traffic_config,
    traffic_control,
    traffic_rate,
    traffic_state,
    traffic_stats,
)
from .hlt_traffic import (
    traffic_profile as traffic_profile,
)
from .tclparse import split_tcl_list

_FIELDS = {
    "traffic_config": frozenset({
        "l2_encap", "vlan_id", "vlan_user_priority", "mac_src", "mac_dst", "frame_size",
        "rate_pps", "rate_percent", "l3_protocol", "ip_src_addr", "ip_dst_addr", "ip_dscp",
        "ipv6_src_addr", "ipv6_dst_addr", "ipv6_src_mode", "ipv6_dst_mode",
        "l4_protocol", "tcp_src_port", "tcp_dst_port", "udp_src_port", "udp_dst_port",
    }),
    "emulation_bgp_config": frozenset({
        "local_ip_addr", "remote_ip_addr", "next_hop_ip", "local_as",
        "local_router_id", "remote_as", "netmask", "vlan_id",
    }),
    "emulation_ospf_config": frozenset({
        "intf_ip_addr", "router_id", "gateway_ip_addr", "intf_prefix_length",
        "area_id", "network_type", "mac_address_start",
    }),
}
_SEQUENCER_RECIPES = frozenset(
    (*BENCHMARK_SETUPS, CACHING_RECIPE, LEARNING_RECIPE, FORWARDING_RECIPE))
_RECIPES = {name: f"hlt_{name}" for name in
            ("traffic", "bgp", "ospf", "bgp_traffic", "ospf_traffic", "dhcpv4",
             *_SEQUENCER_RECIPES)}


def _unpack(reply: str) -> dict[str, str]:
    parts = split_tcl_list(reply)
    if len(parts) % 2:
        raise _error("E_HLT_EVIDENCE", "HLTAPI 桥回复不是成对的字段", raw=reply)
    return dict(zip(parts[::2], parts[1::2], strict=True))


class HltSession:
    """One HLT project, with port handles resolved by the vendor connect call."""

    def __init__(self, bridge: Any = None, *, verify: bool = True) -> None:
        self.bridge = bridge or TclBridge(CONFIG.tclsh, CONFIG.tcl_lib_dir)
        self.verify = verify
        self.ports: dict[str, str] = {}
        self.locations: dict[str, str] = {}
        self.readback: dict[str, Any] = {}
        self.profiles: list[dict[str, Any]] = []
        self.configured_profiles: list[str] = []
        self.ipv6_frame_size: int | None = None
        self.version_stc = ""
        self.unknown_reservation = False
        self.generators: dict[str, str] = {}
        self.streams: dict[str, tuple[str, str]] = {}
        self.percent_streams: set[str] = set()
        self.routers: dict[str, str] = {}
        self.active: set[str] = set()
        self.recipe = ""
        self.version = ""
        self.vendor_recipe: dict[str, Any] | None = None
        self.vendor_options: dict[str, dict[str, Any]] = {}
        self.vendor_handles: dict[str, str] = {}
        self.vendor_configured = False
        self.vendor_stop_attempted = False
        self.protocol_port = ""
        self.dhcp_port = ""
        self.dhcp_group = ""
        self.dhcp_sessions = 0
        self.dhcp_release_attempted = False
        self.benchmark_sequencer = ""
        self.benchmark_result_setting = ""
        self.benchmark_result_dir = None
        self.benchmark_before_file = ""
        self.benchmark_setup: dict[str, Any] = {}
        self.benchmark_generators: dict[str, str] = {}
        self.benchmark_configuring = False
        self.benchmark_started = False
        self.benchmark_saw_running = False
        self.benchmark_stop_attempted: set[str] = set()
        self.caching_role_evidence: dict[str, Any] = {}
        self.caching_counter_dataset = ""
        self.caching_counter_baseline: dict[str, dict[str, Any]] = {}
        self.forwarding_calibration: dict[str, Any] = {}
        self.forwarding_line_bps = 0.0

    def _call(self, command: str, attrs: dict[str, Any],
              fields: dict[str, str] | None = None) -> dict[str, Any]:
        """Return full vendor evidence plus fields selected using TclX keyed-list access."""
        extracts = "".join(
            f"\nif {{[keylget __hlt_ret {tcl_quote(key)} __hlt_value]}} "
            f"{{lappend __hlt_out {tcl_quote(name)} $__hlt_value}}"
            for name, key in (fields or {}).items()
        )
        reply = self._eval(
            f"set __hlt_ret [::sth::{command} {tclgen.attr_clause(attrs)}]\n"
            "set __hlt_out [list raw $__hlt_ret status [keylget __hlt_ret status]]"
            f"{extracts}\nset __hlt_out"
        )
        result = _unpack(reply)
        if result.get("status") != "1":
            raise _error("E_HLT_API", f"sth::{command} 未返回成功状态",
                         raw=result.get("raw"), state_changed="unknown")
        return result

    def connect(self, chassis: str, locations: list[str], recipe: str,
                *, port_map: dict[str, str] | None = None,
                readback: dict[str, Any] | None = None,
                recipe_definition: dict[str, Any] | None = None,
                vendor_params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Reserve only the named ports through HLTAPI."""
        if recipe.startswith("vendor:"):
            name = recipe.removeprefix("vendor:")
            try:
                self.vendor_recipe = recipes.vendor_recipe(name)
            except recipes.RecipeError as exc:
                raise _error(exc.code, str(exc), state_changed="no") from exc
            definition = self.vendor_recipe
            legacy_definition = {key: value for key, value in definition.items()
                                 if key != "coverage"}
            legacy_match = (recipe_definition == legacy_definition
                            and "address_family" not in definition["coverage"])
            if self.verify and recipe_definition != definition and not legacy_match:
                raise _error("E_CASE_STALE", "已安装 HLT 配方已改变，请重新查找并准备",
                             state_changed="no")
            if len(definition["steps"]) > 4:
                try:
                    self.vendor_options = recipes.vendor_step_options(definition, vendor_params)
                except recipes.RecipeError as exc:
                    raise _error(exc.code, str(exc), state_changed="no") from exc
            verification_op = f"hlt_vendor_{name}"
        elif recipe in _RECIPES:
            verification_op = _RECIPES[recipe]
        else:
            raise _error("E_HLT_RECIPE", f"未知 HLTAPI 配方 {recipe!r}")
        target = validate_chassis(chassis)
        locations = validate_locations(locations)
        allowlisted(locations, CONFIG.port_allowlist)
        metadata = gate.load_metadata()
        evidence = (metadata.get("ops") or {}).get(verification_op, {})
        if self.verify and evidence.get("status") != "passed":
            gate.require_verified(set(), verification_op)
        if (recipe.endswith("traffic") or recipe in BENCHMARK_SETUPS) and len(locations) != 2:
            raise _error("E_HLT_ARGS", "固定流量配方需要两个仪表端口")
        if recipe in {CACHING_RECIPE, LEARNING_RECIPE} and len(locations) != 3:
            raise _error("E_HLT_ARGS", "地址基准配方需要测试、学习和监视三个仪表端口")
        if recipe == FORWARDING_RECIPE and len(locations) < 3:
            raise _error("E_HLT_ARGS", "全互联转发率配方需要至少三个端口")
        if (recipe in {"bgp", "ospf", "dhcpv4"} or self.vendor_recipe) and len(locations) != 1:
            raise _error("E_HLT_ARGS", "该协议配方需要一个仪表端口")
        site = (evidence.get("sites") or {}).get(target, {})
        if self.verify:
            if site.get("status") != "passed":
                gate.require_verified(set(), verification_op)
            port_map = site.get("port_map")
            readback = site.get("readback")
            if self.vendor_recipe and (
                    site.get("recipe_revision") != self.vendor_recipe["revision"]
                    or site.get("recipe_definition") != self.vendor_recipe["steps"]
                    or site.get("recipe_coverage", {
                        key: value for key, value in self.vendor_recipe["coverage"].items()
                        if key != "address_family"
                    }) != self.vendor_recipe["coverage"]):
                raise _error("E_UNVERIFIED", "已安装高层配方修订尚未通过现场验证",
                             state_changed="no")
        if self.vendor_recipe:
            state = self.vendor_recipe["steps"][-1]
            if "ready" in state:
                readback = state
            elif not self.verify and isinstance(readback, dict):
                readback = {**readback, "object_type": state["object_type"],
                            "field": state["field"]}
            if not recipes.vendor_readback_valid(state, readback):
                raise _error("E_UNVERIFIED", "该高层配方缺少现场就绪与停止读回值",
                             state_changed="no")
        if recipe == "dhcpv4" and not dhcp_readback_valid(readback):
            gate.require_verified(set(), verification_op)
        if recipe in BENCHMARK_SETUPS and (
                self.verify and (not benchmark_readback_valid(readback, recipe)
                                 or not any(item.get("ports") == locations
                                            for item in site.get("traffic_profiles", [])))):
            gate.require_verified(set(), verification_op)
        role_validators = {CACHING_RECIPE: caching_readback_valid,
                           LEARNING_RECIPE: learning_rate_readback_valid}
        if recipe in role_validators and self.verify and (
                not role_validators[recipe](readback)
                or not any(item.get("ports") == locations
                           for item in site.get("traffic_profiles", []))):
            gate.require_verified(set(), verification_op)
        if recipe == FORWARDING_RECIPE and (
                not forwarding_readback_valid(readback) or self.verify and not any(
                    forwarding_profile_valid(item, locations)
                    for item in site.get("traffic_profiles", []))):
            gate.require_verified(set(), verification_op)
        self.readback = readback or {}
        self.profiles = site.get("traffic_profiles", [])
        if not port_map or any(port not in port_map for port in locations):
            raise _error("E_HLT_PORT_MAP", "请现场验证本机端口三段编号到 HLT 地址的映射")
        vendor = [port_map[port] for port in locations]
        if (len(set(vendor)) != len(vendor)
                or not all(re.fullmatch(r"\d+/\d+(?:/\d+)?", code) for code in vendor)):
            raise _error("E_HLT_PORT_MAP", "HLT 端口映射包含重复或无效地址")
        self.bridge.start()
        install = os.environ.get("STC_HLTAPI_DIR", "").strip()
        if install:
            self.bridge.eval(f"lappend auto_path {tcl_quote(install)}")
        self.version = self.bridge.eval("package require SpirentHltApi").strip()
        self.version_stc = self.bridge.eval(tclgen.render_version()).strip()
        if self.verify and (site.get("hlt_version") != self.version
                            or site.get("stc_version") != self.version_stc):
            raise _error("E_ENV_UNSUPPORTED",
                         f"HLTAPI 版本 {self.version} 与现场验证记录不一致")
        self.recipe = recipe
        if recipe in _SEQUENCER_RECIPES:
            self.bridge.eval("set ::mcp_rfc2544_session 1")
        self.unknown_reservation = True
        # Use TclX key enumeration to handle literal dotted chassis keys.
        args = tclgen.attr_clause({"device": target, "port_list": vendor, "timeout": 20})
        listing = self._eval(
            f"set __hlt_ret [::sth::connect {args}]\n"
            "set __hlt_out [list raw $__hlt_ret status [keylget __hlt_ret status]]\n"
            "if {[keylget __hlt_ret port_handle __hlt_chassis]} {\n"
            "    foreach __hlt_pair $__hlt_chassis {\n"
            f"        if {{[lindex $__hlt_pair 0] eq {tcl_quote(target)}}} {{\n"
            "            set __hlt_physical [lindex $__hlt_pair 1]\n"
            "            break\n"
            "        }\n"
            "    }\n"
            f"    if {{![info exists __hlt_physical]}} {{ catch {{set __hlt_physical "
            f"[keylget __hlt_chassis {tcl_quote(target)}]}} }}\n"
            "    if {[info exists __hlt_physical]} {\n"
            "        lappend __hlt_out port_handles $__hlt_physical\n"
            "        unset __hlt_physical\n"
            "    }\n"
            "}\nset __hlt_out"
        )
        result = _unpack(listing)
        physical = {}
        for row in split_tcl_list(result.get("port_handles", "")):
            pair = split_tcl_list(row)
            if len(pair) == 2:
                physical[pair[0]] = pair[1]
        if result.get("status") != "1":
            raise _error("E_HLT_API", "sth::connect 未返回成功状态",
                         raw=result.get("raw"), state_changed="unknown")
        result.update({port: physical[address] for port, address in zip(
            locations, vendor, strict=True) if address in physical})
        self.ports = {port: result[port] for port in locations if result.get(port)}
        if len(self.ports) != len(locations):
            raise _error("E_HLT_PORT_MAP", "connect 没有返回全部指定端口的句柄",
                         raw=result["raw"], state_changed="unknown")
        self.unknown_reservation = False
        self.locations = {port: self._get(handle, "Location")
                          for port, handle in self.ports.items()}
        expected = site.get("locations", {}) if self.verify else self.locations
        if any(not location or location != expected.get(port)
               for port, location in self.locations.items()):
            raise _error("E_HLT_PORT_MAP", "HLT 端口 Location 与真机已验证映射不一致",
                         raw=str(self.locations), state_changed="yes")
        return {"ports": dict(self.ports), "locations": self.locations,
                "hlt_version": self.version, "stc_version": self.version_stc,
                "raw": result["raw"]}

    def _port(self, port: str) -> str:
        if port not in self.ports:
            raise _error("E_PORT_INVALID", f"端口 {port!r} 不在本次 HLTAPI 会话范围内")
        return self.ports[port]

    @staticmethod
    def _fields(command: str, attrs: dict[str, Any]) -> dict[str, Any]:
        unknown = sorted(attrs.keys() - _FIELDS[command])
        if unknown:
            raise _error("E_HLT_ARGS", f"sth::{command} 参数未列入配方：{unknown}")
        return attrs

    traffic_config = traffic_config
    traffic_control = traffic_control
    traffic_rate = traffic_rate
    traffic_state = traffic_state
    traffic_stats = traffic_stats
    protocol_config = protocol_config
    protocol_control = protocol_control
    protocol_state = protocol_state
    vendor_config = vendor_config
    dhcp_config = dhcp_config
    dhcp_control = dhcp_control
    dhcp_state = dhcp_state
    dhcp_stats = dhcp_stats
    benchmark_config = benchmark_config
    benchmark_start = benchmark_start
    benchmark_state = benchmark_state
    benchmark_stop_sequence = benchmark_stop_sequence
    benchmark_stop_generators = benchmark_stop_generators
    benchmark_stopped = benchmark_stopped
    benchmark_results = benchmark_results
    caching_config = caching_config
    caching_results = caching_results
    learning_rate_config = learning_rate_config
    learning_rate_results = learning_rate_results
    forwarding_config = forwarding_config
    forwarding_results = forwarding_results

    def _eval(self, script: str) -> str:
        if self.recipe in _SEQUENCER_RECIPES:
            # TclBridge may restart a dead process and give old handles new meanings.
            script = (
                "if {![info exists ::mcp_rfc2544_session]} {error {benchmark session lost}}\n"
                + script
            )
        return self.bridge.eval(script)

    def _get(self, handle: str, attr: str) -> str:
        return self._eval(tclgen.render_get(handle, attr)).strip()

    def close(self) -> dict[str, Any]:
        """Release reservations only after the configured activity was observed stopped."""
        if self.active:
            raise _error("E_STOP_UNCONFIRMED",
                         "活动状态尚未确认停止；保留预约并在 TestCenter 现场核对和停止活动",
                         state_changed="unknown")
        result: dict[str, Any] = {}
        if self.ports:
            result = self._call("cleanup_session", {"port_list": list(self.ports.values())})
            self.ports.clear()
        self.bridge.close()
        if self.unknown_reservation:
            raise _error("E_HLT_PORT_MAP", "连接回执不完整，请核对未映射端口预约",
                         state_changed="unknown")
        return {"released": bool(result), **result}


def run_hlt_action(session: HltSession, action: str, args: dict[str, Any]) -> dict[str, Any]:
    """Call only operations supported by the selected recipe."""
    actions: dict[str, Callable[..., dict[str, Any]]] = {
        "traffic_config": session.traffic_config, "traffic_control": session.traffic_control,
        "traffic_state": session.traffic_state, "traffic_stats": session.traffic_stats,
        "traffic_rate": session.traffic_rate,
        "protocol_config": session.protocol_config, "protocol_control": session.protocol_control,
        "protocol_state": session.protocol_state,
        "dhcp_config": session.dhcp_config, "dhcp_control": session.dhcp_control,
        "dhcp_state": session.dhcp_state, "dhcp_stats": session.dhcp_stats,
    }
    if session.recipe in _SEQUENCER_RECIPES:
        actions = {
            "benchmark_start": session.benchmark_start,
            "benchmark_state": session.benchmark_state,
            "benchmark_stop_sequence": session.benchmark_stop_sequence,
            "benchmark_stop_generators": session.benchmark_stop_generators,
            "benchmark_stopped": session.benchmark_stopped,
        }
        if session.recipe == CACHING_RECIPE:
            actions.update(caching_config=session.caching_config,
                           caching_results=session.caching_results)
        elif session.recipe == LEARNING_RECIPE:
            actions.update(learning_rate_config=session.learning_rate_config,
                           learning_rate_results=session.learning_rate_results)
        elif session.recipe == FORWARDING_RECIPE:
            actions.update(forwarding_config=session.forwarding_config,
                           forwarding_results=session.forwarding_results)
        else:
            actions.update(benchmark_config=session.benchmark_config,
                           benchmark_results=session.benchmark_results)
    elif session.vendor_options:
        actions = {"vendor_config": session.vendor_config,
                   "protocol_control": session.protocol_control,
                   "protocol_state": session.protocol_state}
    if action not in actions:
        raise _error("E_HLT_ARGS", f"未知 HLTAPI 操作 {action!r}")
    try:
        return actions[action](**args)
    except TypeError as exc:
        raise _error("E_HLT_ARGS", f"{action} 参数不匹配：{exc}") from exc
