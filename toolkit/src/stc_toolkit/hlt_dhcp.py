"""DHCPv4 client-group operations scoped to one HLT session."""
from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any

from spirent_mcp.core.tcl import tcl_quote

from .hlt_errors import _error
from .tclparse import split_tcl_list

if TYPE_CHECKING:
    from .hltapi import HltSession

RESULTS_RELATIONS = ("children-Dhcpv4BlockResults", "resultchild-Targets")
READBACK_REVISION = 1


def dhcp_readback_valid(readback: Any) -> bool:
    """Check the shape of the site-proven readback contract."""
    return (isinstance(readback, dict) and type(readback.get("revision")) is int
            and readback["revision"] == READBACK_REVISION
            and readback.get("results_relation") in RESULTS_RELATIONS
            and isinstance(readback.get("idle_state"), str)
            and bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_ -]*", readback["idle_state"])))


def _handle(result: dict[str, Any], field: str) -> str:
    values = split_tcl_list(result.get(field, ""))
    if len(values) != 1 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", values[0]):
        raise _error("E_HLT_EVIDENCE", f"DHCPv4 未返回单个有效 {field} 句柄",
                     raw=result["raw"], state_changed="unknown")
    return values[0]


def _counter(value: str, field: str, raw: str) -> int:
    if not re.fullmatch(r"[0-9]{1,20}", value):
        raise _error("E_HLT_EVIDENCE", f"DHCPv4 缺少有效的 {field} 计数",
                     raw=raw, state_changed="unknown")
    return int(value)


def dhcp_config(self: HltSession, port: str, mac_addr: str, num_sessions: int,
                request_rate: float, release_rate: float) -> dict[str, Any]:
    """Create the client port and one untagged DHCPoE group, then sync."""
    physical = self._port(port)
    if self.recipe != "dhcpv4" or self.dhcp_port or self.recipe in self.active:
        raise _error("E_HLT_ARGS", "当前 HLT 会话不能再配置 DHCPv4 客户端组")
    if (not isinstance(mac_addr, str) or not re.fullmatch(
            r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", mac_addr)
            or int(mac_addr[:2], 16) & 1 or not int(mac_addr.replace(":", ""), 16)
            or type(num_sessions) is not int or num_sessions < 1
            or not all(type(rate) in (int, float) and 1 <= rate <= 10000
                       and math.isfinite(rate) for rate in (request_rate, release_rate))):
        raise _error("E_HLT_ARGS", "需要单播起始 MAC、正整数会话数和 1..10000 的请求/释放速率")
    low_bits = int(mac_addr[3:].replace(":", ""), 16)
    if num_sessions > (1 << 40) - low_bits:
        raise _error("E_HLT_ARGS", "DHCPv4 会话数将使递增 MAC 越过单播地址范围")
    # The 1..10000 rate range follows the offline Dhcpv4PortConfig catalog.
    self.active.add(self.recipe)
    self.dhcp_sessions = num_sessions
    port_result = self._call("emulation_dhcp_config", {
        "mode": "create", "port_handle": physical, "request_rate": request_rate,
        "release_rate": release_rate, "retry_count": 4,
        "outstanding_session_count": 1000, "broadcast_bit_flag": 1,
    }, {"dhcp_port": "handles"})
    self.dhcp_port = _handle(port_result, "dhcp_port")
    group_result = self._call("emulation_dhcp_group_config", {
        "mode": "create", "handle": self.dhcp_port, "encap": "ethernet_ii",
        "protocol": "dhcpoe", "num_sessions": num_sessions,
        "mac_addr": mac_addr.replace(":", "."), "mac_addr_step": "00.00.00.00.00.01",
    }, {"dhcp_group": "handles"})
    self.dhcp_group = _handle(group_result, "dhcp_group")
    sync = self._call("test_control", {"action": "sync"})
    initial_state = self.dhcp_state()
    if not initial_state["stopped"]:
        raise _error("E_HLT_EVIDENCE", "DHCPv4 创建后未观察到组和所有会话均空闲",
                     raw=initial_state["raw"], state_changed="unknown")
    self.active.discard(self.recipe)
    return {"port": port_result, "group": group_result, "sync": sync,
            "initial_state": initial_state}


def dhcp_control(self: HltSession, action: str) -> dict[str, Any]:
    """Issue bind to the DHCP port or release to its sole client group."""
    if self.recipe != "dhcpv4" or action not in {"bind", "release"}:
        raise _error("E_HLT_ARGS", "未知 DHCPv4 控制动作")
    if not self.dhcp_group:
        raise _error("E_HLT_EVIDENCE", "缺少 DHCPv4 客户端组句柄，请在 TestCenter 核对预约",
                     state_changed="unknown")
    if action == "bind":
        if self.recipe in self.active or self.dhcp_release_attempted:
            raise _error("E_HLT_ARGS", "DHCPv4 客户端组尚未就绪或已经启动")
        attrs = {"action": "bind", "port_handle": self.dhcp_port}
        self.active.add(self.recipe)
    else:
        if self.dhcp_release_attempted:
            raise _error("E_STOP_UNCONFIRMED", "DHCPv4 已请求释放，请观察当前会话状态",
                         state_changed="unknown")
        self.dhcp_release_attempted = True
        attrs = {"action": "release", "handle": self.dhcp_group}
    return self._call("emulation_dhcp_control", attrs)


def dhcp_stats(self: HltSession) -> dict[str, Any]:
    """Read acquisition counts for this DHCP group."""
    group = self.dhcp_group
    if self.recipe != "dhcpv4" or not group:
        raise _error("E_HLT_ARGS", "缺少本次 DHCPv4 客户端组")
    result = self._call("emulation_dhcp_stats", {
        "handle": group, "action": "collect", "mode": "session",
    }, {"attempted": f"group.{group}.total_attempted", "bound": f"group.{group}.total_bound"})
    attempted = _counter(result.get("attempted", ""), "total_attempted", result["raw"])
    bound = _counter(result.get("bound", ""), "total_bound", result["raw"])
    if bound > min(attempted, self.dhcp_sessions):
        raise _error("E_HLT_EVIDENCE", "DHCPv4 绑定数超过尝试数或配置会话数",
                     raw=result["raw"], state_changed="unknown")
    # total_attempted may include retries. The denominator is the configured client population.
    return {**result, "configured_sessions": self.dhcp_sessions, "attempted": attempted,
            "bound": bound, "all_bound": bound == self.dhcp_sessions}


def dhcp_state(self: HltSession) -> dict[str, Any]:
    """Observe independent DHCP block status and current-session counters."""
    if self.recipe != "dhcpv4" or not self.dhcp_group:
        raise _error("E_HLT_EVIDENCE", "无法观察 DHCPv4 客户端组状态", state_changed="unknown")
    if not dhcp_readback_valid(self.readback):
        raise _error("E_UNVERIFIED", "缺少 DHCPv4 组当前状态的现场读回合同")
    group = tcl_quote(self.dhcp_group)
    relation = self.readback["results_relation"]
    raw = self.bridge.eval(
        f"set __dhcp_group {group}\n"
        "if {![string equal -nocase [stc::get $__dhcp_group -objectType] Dhcpv4BlockConfig]} {\n"
        "    error {DHCP HLT handle is not a Dhcpv4BlockConfig}\n"
        "}\n"
        "set __dhcp_results [list]\n"
        f"foreach __dhcp_item [stc::get $__dhcp_group -{relation}] {{\n"
        "    if {[string equal -nocase [stc::get $__dhcp_item -objectType] Dhcpv4BlockResults]} {\n"
        "        lappend __dhcp_results $__dhcp_item\n"
        "    }\n"
        "}\n"
        "if {[llength $__dhcp_results] != 1} {error {Missing unique Dhcpv4BlockResults}}\n"
        "set __dhcp_result [lindex $__dhcp_results 0]\n"
        "list [stc::get $__dhcp_group -BlockState] "
        "[stc::get $__dhcp_result -CurrentBoundCount] "
        "[stc::get $__dhcp_result -CurrentIdleCount] "
        "[stc::get $__dhcp_result -TxReleaseCount]"
    )
    values = split_tcl_list(raw)
    if len(values) != 4 or not values[0]:
        raise _error("E_HLT_EVIDENCE", "DHCPv4 组的当前状态回执不完整",
                     raw=raw, state_changed="unknown")
    state = values[0]
    bound = _counter(values[1], "CurrentBoundCount", raw)
    idle = _counter(values[2], "CurrentIdleCount", raw)
    tx_release = _counter(values[3], "TxReleaseCount", raw)
    if bound + idle > self.dhcp_sessions:
        raise _error("E_HLT_EVIDENCE", "DHCPv4 当前绑定及空闲数超过配置会话数",
                     raw=raw, state_changed="unknown")
    stopped = state == self.readback["idle_state"] and bound == 0 and idle == self.dhcp_sessions
    if stopped and self.dhcp_release_attempted:
        self.active.discard(self.recipe)
    return {"state": state, "current_bound": bound, "current_idle": idle,
            "tx_release": tx_release, "stopped": stopped, "raw": raw}
