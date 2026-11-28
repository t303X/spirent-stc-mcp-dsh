"""Vendor protocol operations using the existing HLT port session."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from spirent_mcp.core.tcl import tcl_quote

from . import recipes
from .hlt_errors import _error
from .hlt_traffic import _matching_profile
from .tclparse import split_tcl_list

if TYPE_CHECKING:
    from .hltapi import HltSession

def protocol_config(self: HltSession, port: str, attrs: dict[str, Any]) -> dict[str, Any]:
    """Create the one router used by the BGP or OSPFv2 adjacency recipe."""
    port_handle = self._port(port)
    protocol = self.recipe.split("_", 1)[0]
    if (self.routers or self.vendor_options
            or not (self.vendor_recipe or protocol in {"bgp", "ospf"})):
        raise _error("E_HLT_ARGS", "当前会话需要单个 HLT 协议对象")
    self.protocol_port = port
    if self.recipe.endswith("_traffic") and self.verify and not any(
            _matching_profile(self, item) for item in self.profiles):
        raise _error("E_UNVERIFIED", "该组合的协议端口尚未现场验证", state_changed="no")
    if self.vendor_recipe:
        config = self.vendor_recipe["steps"][0]
        try:
            options = recipes.vendor_parameters(config, attrs)
        except recipes.RecipeError as exc:
            raise _error(exc.code, str(exc), state_changed="no") from exc
        self.active.add(self.recipe)
        result = self._call(config["command"], {**options, "port_handle": port_handle},
                            {"router": config["handle_field"]})
    else:
        bgp = protocol == "bgp"
        mode = ({"mode": "enable", "ip_version": 4, "active_connect_enable": 1,
                 "ipv4_unicast_nlri": 1} if bgp
                else {"mode": "create", "session_type": "ospfv2"})
        command = f"emulation_{protocol}_config"
        options = self._fields(command, attrs)
        self.active.add(self.recipe)
        result = self._call(command, {
            **options, **mode, "count": 1,
            "port_handle": port_handle,
        }, {"router": "handles" if bgp else "handle"})
    routers = split_tcl_list(result.get("router", ""))
    if len(routers) != 1:
        raise _error("E_HLT_EVIDENCE", "HLTAPI 未返回单个 router 句柄",
                     raw=result["raw"], state_changed="unknown")
    self.routers[port] = routers[0]
    return {**result, "initial_state": _initial_state(self, port)}


def _initial_state(self: HltSession, port: str) -> dict[str, Any]:
    self._call("test_control", {"action": "sync"})
    state = self.protocol_state(port)
    if not state["stopped"]:
        raise _error("E_HLT_EVIDENCE", "配方创建后未处于已验证的停止状态",
                     raw=state["state"], state_changed="unknown")
    return state


def vendor_config(self: HltSession, port: str, step_id: str) -> dict[str, Any]:
    """Configure the next installed step with inputs fixed at connect time."""
    port_handle = self._port(port)
    if not self.vendor_options or not all(self.vendor_handles.values()):
        raise _error("E_HLT_ARGS", "该会话没有待执行的高层配置步骤", state_changed="no")
    steps = self.vendor_recipe["steps"][:-3]
    index = len(self.vendor_handles)
    if index == len(steps) or step_id != steps[index]["id"]:
        raise _error("E_HLT_ARGS", "高层配置步骤必须按已安装顺序执行", state_changed="no")
    step = steps[index]
    handles = ({key: self.vendor_handles[ref] for key, ref in step["handle_refs"].items()}
               if index else {"port_handle": port_handle})
    self.active.add(self.recipe)
    self.vendor_handles[step_id] = ""  # A failed write cannot be replayed in this session.
    result = self._call(step["command"], {**self.vendor_options[step_id], **handles},
                        {"handle": step["handle_field"]})
    values = split_tcl_list(result.get("handle", ""))
    if (len(values) != 1 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", values[0])
            or values[0] in self.vendor_handles.values() or values[0] == port_handle):
        raise _error("E_HLT_EVIDENCE", f"高层步骤 {step_id} 未返回唯一的新对象句柄",
                     raw=result["raw"], state_changed="unknown")
    handle = self.vendor_handles[step_id] = values[0]
    if not index:
        self.routers[port] = handle
    if index + 1 == len(steps):
        result["initial_state"] = _initial_state(self, port)
        self.vendor_configured = True
        self.active.discard(self.recipe)
    return result

def protocol_control(self: HltSession, action: str) -> dict[str, Any]:
    """Start or stop the router created during this run."""
    if (not self.routers or action not in {"start", "stop"}
            or action == "start" and self.vendor_options and not self.vendor_configured):
        raise _error("E_HLT_ARGS", "缺少协议配置或未知控制动作", state_changed="no")
    if action == "start":
        self.active.add(self.recipe)
    if self.vendor_options:
        self.vendor_stop_attempted = action == "stop"
    if self.vendor_recipe:
        control = self.vendor_recipe["steps"][-3 if action == "start" else -2]
        command, attrs = control["command"], control["attrs"]
    else:
        command = f"emulation_{self.recipe.split('_', 1)[0]}_control"
        attrs = {"mode": action}
    values = {port: self._call(command, {**attrs, "handle": handle})
              for port, handle in self.routers.items()}
    return {"ports": values}

def protocol_state(self: HltSession, port: str) -> dict[str, Any]:
    """Observe ready/stopped through a field/value pair verified on this instrument."""
    router = self.routers.get(port)
    if not router:
        raise _error("E_HLT_ARGS", f"{port} 未配置 router")
    bgp = self.recipe.split("_", 1)[0] == "bgp"
    allowed = {"RouterState", "V4RouterState"} if bgp else {
        "RouterState", "AdjacencyStatus", "NeighborState"}
    field = self.readback.get("field")
    if ((not self.vendor_recipe and field not in allowed) or not self.readback.get("ready")
            or not self.readback.get("stopped")):
        raise _error("E_HLT_EVIDENCE", "缺少该协议现场确认的就绪/停协议状态字段")
    kind = (self.readback["object_type"] if self.vendor_recipe else
            "BgpRouterConfig" if bgp else "Ospfv2RouterConfig")
    script = (
        f"set __hlt_router {tcl_quote(router)}\n"
        f"set __hlt_kind {tcl_quote(kind)}\n"
        "set __hlt_rl [stc::get $__hlt_router -objectType]\n"
        "if {![string equal -nocase $__hlt_rl $__hlt_kind]} {\n"
        "    set __hlt_rl [stc::get $__hlt_router -children-$__hlt_kind]\n"
        "    if {[llength $__hlt_rl] != 1} { error {Missing unique router config} }\n"
        "    set __hlt_router [lindex $__hlt_rl 0]\n"
        "}\n"
        f"stc::get $__hlt_router -{field}"
    )
    state = self.bridge.eval(script).strip()
    stopped = state == self.readback["stopped"]
    if stopped and (not self.vendor_options or self.vendor_stop_attempted):
        self.active.discard(self.recipe)
    return {"state": state, "field": field, "ready": state == self.readback["ready"],
            "stopped": stopped}

