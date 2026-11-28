"""Session and object-model tools (native, gated until real-chassis verification)."""
from __future__ import annotations

import time
from typing import Any

from spirent_mcp.config import CONFIG
from spirent_mcp.core.errors import MCPError
from spirent_mcp.core.safety import allowlisted, validate_locations

from . import runtime, tclgen, tclparse
from .catalog import (
    CatalogError,
    ethernet_mac_attrs,
    ethernet_mac_name,
    is_ethernet_ii_handle,
    is_ethernet_ii_type,
    resolve_header_attrs,
)

mcp = runtime.mcp


@mcp.tool()
@runtime.guard
def stc_api_connect(chassis: str, ports: list[str] | None = None) -> dict:
    """连接 TestCenter 机箱并建立通用 API 会话（需先通过真机验证闸门）。"""
    if ports is not None:
        allowlisted(validate_locations(ports), CONFIG.port_allowlist)
    with runtime.LOCK:
        if runtime.BACKEND is not None and runtime.BACKEND.connected:
            runtime.BACKEND.disconnect()
        backend = runtime.new_backend()
        if ports is not None:
            for group in ("objects", "commands", "results", "traffic", "cleanup"):
                backend._require(group)
        info = backend.connect(chassis)
        runtime.BACKEND = backend
    runtime.audit("stc_api_connect", {"chassis": chassis})
    return {"ok": True, **info,
            "verification_file": str(backend.verification_file)}


@mcp.tool()
@runtime.guard
def stc_api_disconnect() -> dict:
    """断开通用 API 会话并关闭 Tcl 桥。"""
    with runtime.LOCK:
        backend = runtime.BACKEND
        runtime.BACKEND = None
        info = backend.disconnect() if backend is not None else {
            "disconnected": False}
    runtime.audit("stc_api_disconnect", {})
    return {"ok": True, **info}


@mcp.tool()
@runtime.guard
def stc_api_create(object_type: str, parent: str = "",
                   attrs: dict[str, Any] | None = None,
                   dry_run: bool = False) -> dict:
    """按目录创建 TestCenter 对象，返回 handle。dry_run=true 只渲染 Tcl。

    协议头类型（含 ``:``，如 ``ethernet:EthernetII``、``ipv4:IPv4``）用离线
    ``header_catalog.json`` 校验属性名/枚举值（未收录的类只做 Tcl 转义）；
    必须提供 parent，先用 stc_api_help 查属性。
    """
    ethernet_ii = is_ethernet_ii_type(object_type)
    if ethernet_ii and ":" not in object_type:
        object_type = "ethernet:EthernetII"
    if ":" in object_type:
        if not parent:
            raise MCPError("E_API_BAD_ARGS",
                           "协议头对象必须提供 parent（例如 streamBlock handle）",
                           stage="api")
        values = dict(attrs or {})
        header_name = "EthernetII" if ethernet_ii else object_type.split(":", 1)[1]
        header = runtime.headers().get(header_name)
        note = "协议头类型未收录 header catalog，属性名/取值未做目录校验"
        if header is not None:
            values = resolve_header_attrs(header, values)
            note = (f"协议头 {header['name']} 已按离线 dump 校验属性名/枚举值")
        elif ethernet_ii:
            values = ethernet_mac_attrs(values)
        runtime.check_paths(values)
        script = tclgen.render_create(object_type, parent, values)
        if dry_run:
            return {**runtime.dry_run(script), "object_type": object_type,
                    "attrs": values, "note": note}
        backend = runtime.require_backend()
        handle = backend.create(object_type, parent, values)
        runtime.audit("stc_api_create", {"object_type": object_type,
                                         "parent": parent, "attrs": values})
        return {"ok": True, "object_type": object_type, "handle": handle,
                "attrs": values, "note": note}
    catalog = runtime.catalog()
    entry = catalog.entry(object_type, "config_type")
    values = catalog.resolve_attrs(entry, attrs or {})
    runtime.check_paths(values)
    script = tclgen.render_create(entry["name"], parent, values)
    if dry_run:
        return {**runtime.dry_run(script), "object_type": entry["name"],
                "attrs": values}
    backend = runtime.require_backend()
    handle = backend.create(entry["name"], parent, values)
    runtime.audit("stc_api_create", {"object_type": entry["name"],
                                     "parent": parent, "attrs": values})
    return {"ok": True, "object_type": entry["name"], "handle": handle,
            "attrs": values}


@mcp.tool()
@runtime.guard
def stc_api_config(handle: str, attrs: dict[str, Any],
                   object_type: str = "", dry_run: bool = False) -> dict:
    """配置已有对象的属性；提供 object_type 时按目录校验属性名/枚举值。"""
    if not attrs:
        raise MCPError("E_API_BAD_ARGS", "attrs 不能为空", stage="api")
    ethernet_ii = is_ethernet_ii_type(object_type) or (
        not object_type and is_ethernet_ii_handle(handle))
    if ethernet_ii:
        header = runtime.headers().get("EthernetII")
        values = (resolve_header_attrs(header, attrs) if header is not None
                  else ethernet_mac_attrs(attrs))
    elif ":" in object_type:
        header = runtime.headers().get(object_type.split(":", 1)[1])
        values = (resolve_header_attrs(header, attrs) if header is not None
                  else dict(attrs))
    else:
        catalog = runtime.catalog()
        values = (catalog.resolve_attrs(catalog.entry(object_type, "config_type"),
                                        attrs) if object_type else dict(attrs))
    runtime.check_paths(values)
    script = tclgen.render_config(handle, values)
    if dry_run:
        return {**runtime.dry_run(script), "handle": handle, "attrs": values}
    backend = runtime.require_backend()
    backend.config(handle, values)
    runtime.audit("stc_api_config", {"handle": handle, "attrs": values})
    return {"ok": True, "handle": handle, "attrs": values}


@mcp.tool()
@runtime.guard
def stc_api_get(handle: str, attrs: list[str] | None = None, object_type: str = "") -> dict:
    """读取指定属性，返回原始 Tcl 字符串值。attrs 为空时拒绝（避免全量读取）。

    EthernetII 的旧属性名可通过实际句柄或 object_type 识别，返回键沿用请求名称。
    """
    if not attrs:
        raise MCPError("E_API_BAD_ARGS",
                       "attrs 不能为空：请列出要读取的属性名", stage="api")
    backend = runtime.require_backend()
    ethernet_ii = is_ethernet_ii_type(object_type) or (
        not object_type and is_ethernet_ii_handle(handle))
    values = {attr: backend.get_attr(handle, ethernet_mac_name(attr) if ethernet_ii else attr)
              for attr in attrs}
    runtime.audit("stc_api_get", {"handle": handle, "attrs": list(attrs)})
    children = {key.removeprefix("children-"): tclparse.split_tcl_list(value)
                for key, value in values.items() if key.startswith("children-")}
    return {"ok": True, "handle": handle, "attrs": values, "children": children}


@mcp.tool()
@runtime.guard
def stc_api_delete(handle: str, dry_run: bool = False) -> dict:
    """删除对象（含其子对象）。dry_run=true 只渲染 Tcl。"""
    script = tclgen.render_delete(handle)
    if dry_run:
        return {**runtime.dry_run(script), "handle": handle}
    backend = runtime.require_backend()
    backend.delete(handle)
    runtime.audit("stc_api_delete", {"handle": handle})
    return {"ok": True, "handle": handle, "deleted": True}


@mcp.tool()
@runtime.guard
def stc_api_apply(dry_run: bool = False) -> dict:
    """把当前待生效配置下发到机箱（stc::apply，协议头/流量配置后必调）。"""
    script = tclgen.render_apply()
    if dry_run:
        return runtime.dry_run(script)
    backend = runtime.require_backend()
    backend.apply()
    runtime.audit("stc_api_apply", {})
    return {"ok": True, "applied": True}


@mcp.tool()
@runtime.guard
def stc_api_perform(command: str, attrs: dict[str, Any] | None = None,
                    wait: bool = True, dry_run: bool = False) -> dict:
    """执行 TestCenter 命令（GeneratorStart/ReservePort/...），返回命令 handle。"""
    catalog = runtime.catalog()
    entry = catalog.entry(command, "command")
    values = catalog.resolve_attrs(entry, attrs or {})
    runtime.check_paths(values)
    script = tclgen.render_perform(entry["name"], values)
    if dry_run:
        return {**runtime.dry_run(script), "command": entry["name"],
                "attrs": values}
    backend = runtime.require_backend()
    raw = backend.perform(entry["name"], values)
    reply = tclparse.parse_command_reply(raw)
    state = status = None
    completion = "accepted"
    return_list: list[str] = []
    if reply["attrs"]:
        # TestCenter 5.18: perform is synchronous and returns the command
        # object's attribute list instead of a command handle.
        state = reply["state"] or None
        status = reply["status"] or None
        return_list = reply["return_list"]
        handle = return_list[0] if return_list else ""
        if wait:
            if state == "COMPLETED":
                completion = "completed"
            elif state in ("FAILED", "ABORTED", "CANCELLED"):
                completion = "failed"
            elif state:
                completion = "timed_out"
            else:
                completion = "state_unknown"
    else:
        # Older packages return a bare command handle; poll its State.
        handle = (raw or "").strip()
        if wait and not handle:
            raise MCPError(
                "E_CMD_STATE_UNKNOWN",
                f"{entry['name']} 没有返回 handle，无法确认完成状态；"
                "命令可能已经下发，请核对设备状态，不要当作成功，也不要盲目重放",
                stage="api", object=entry["name"], state_changed="unknown",
                next_actions=[{"action": "检查设备与命令状态",
                               "reason": "空 handle 无法轮询完成状态"}],
            )
        if wait:
            deadline = time.monotonic() + runtime.WAIT_TIMEOUT_SEC
            while True:
                try:
                    state = backend.command_attr(handle, "State")
                except MCPError as exc:
                    if exc.code in ("E_UNVERIFIED", "E_ENV_UNSUPPORTED"):
                        raise
                    completion = "state_unknown"
                    break
                if state == "COMPLETED":
                    completion = "completed"
                    break
                if state in ("FAILED", "ABORTED", "CANCELLED"):
                    completion = "failed"
                    break
                if time.monotonic() >= deadline:
                    completion = "timed_out"
                    break
                time.sleep(0.2)
            try:
                status = backend.command_attr(handle, "Status")
            except MCPError as exc:
                if exc.code in ("E_UNVERIFIED", "E_ENV_UNSUPPORTED"):
                    raise
                status = None
    runtime.audit("stc_api_perform", {"command": entry["name"], "attrs": values})
    payload = {"command": entry["name"], "handle": handle, "state": state,
               "status": status, "completion": completion,
               "return_list": return_list,
               "reply": "attrs" if reply["attrs"] else "handle",
               "verified": completion == "completed", "attrs": values}
    if completion == "accepted":
        payload["next_actions"] = [
            "命令已下发但未确认完成；需要完成回执时用 wait=True 重新核对状态",
        ]
    problem = {
        "failed": ("E_CMD_FAILED", "命令执行失败，不能当作成功"),
        "timed_out": ("E_CMD_TIMEOUT", "等待命令完成超时，完成状态未知"),
        "state_unknown": ("E_CMD_STATE_UNKNOWN", "读不到命令状态，完成状态未知"),
    }.get(completion)
    if problem:
        code, hint = problem
        raise MCPError(
            code,
            f"{entry['name']} 未成功完成：state={state!r} status={status!r}；{hint}；"
            f"请先核对命令回执与设备状态，不要盲目重放",
            stage="api",
            object=handle,
            state_changed="unknown",
            next_actions=[
                {"action": "检查 State/Status 与设备状态", "reason": hint},
                {"action": "必要时人工清理半完成对象",
                 "reason": "避免重复 create/start"},
            ],
        )
    return {"ok": True, **payload}


@mcp.tool()
@runtime.guard
def stc_api_subscribe(parent: str, config_type: str, result_type: str,
                      attrs: list[str], interval: float = 1.0,
                      dry_run: bool = False) -> dict:
    """订阅结果对象并返回 dataset handle。"""
    catalog = runtime.catalog()
    config_name = catalog.entry(config_type, "config_type")["name"]
    try:
        result_name = catalog.entry(result_type, "config_type")["name"]
    except CatalogError:
        result_name = tclgen._check_type(result_type)
    script = tclgen.render_subscribe(parent, config_name, result_name,
                                     list(attrs), interval)
    if dry_run:
        return {**runtime.dry_run(script), "config_type": config_name,
                "result_type": result_name, "attrs": list(attrs)}
    backend = runtime.require_backend()
    dataset = backend.subscribe(parent, config_name, result_name,
                                list(attrs), interval)
    runtime.audit("stc_api_subscribe", {"parent": parent,
                                        "config_type": config_name,
                                        "result_type": result_name,
                                        "attrs": list(attrs)})
    return {"ok": True, "dataset": dataset, "config_type": config_name,
            "result_type": result_name, "attrs": list(attrs)}


@mcp.tool()
@runtime.guard
def stc_api_results(dataset: str, attrs: list[str] | None = None,
                    limit: int = 50, offset: int = 0) -> dict:
    """读取订阅数据集的结果句柄，可按属性取值；用 offset/next_offset 翻页。"""
    backend = runtime.require_backend()
    all_handles = backend.result_handles(dataset)
    total = len(all_handles)
    start = max(0, int(offset))
    size = max(1, min(int(limit), 200))
    handles = all_handles[start:start + size]
    rows: list[dict[str, Any]] = []
    for handle in handles:
        row: dict[str, Any] = {"handle": handle}
        if attrs:
            row["attrs"] = {attr: backend.result_attr(handle, attr)
                            for attr in attrs}
        rows.append(row)
    next_offset = start + len(rows)
    has_more = next_offset < total
    runtime.audit("stc_api_results", {"dataset": dataset,
                                      "attrs": list(attrs or []),
                                      "count": len(rows)})
    return {"ok": True, "dataset": dataset, "count": len(rows),
            "total": total, "offset": start, "truncated": has_more,
            "next_offset": next_offset if has_more else None, "rows": rows}
