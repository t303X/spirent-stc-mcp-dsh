"""Preflight a special catalog plan against the toolkit's own API metadata."""
from __future__ import annotations

import re
from typing import Any

from .case import CaseError

_HANDLE = re.compile(r"handle", re.I)
# Every other perform needs explicit start/stop ownership. These commands only
# clear/read counters or administratively stop activity; never assume unknown
# metadata describes every side effect.
_NO_START = {"generatorstop", "analyzerstop"}
_STOP_COMMAND = re.compile(r"(?:stop|down|unbind|leave|disconnect|disable)$", re.I)
_STOPPED = {"STOPPED", "IDLE", "DISABLED", "INACTIVE", "ADMIN_DOWN", "UNBOUND", "RELEASED"}


def _path(value: Any) -> tuple:
    return tuple(value.get("ref", [])) if isinstance(value, dict) else ()


async def check_catalog_plan(plan: dict, call: Any) -> dict[str, set[str]]:
    """Confirm scope and real device evidence before chassis connection."""
    metadata: dict[tuple[str, str], dict] = {}
    scope: dict[tuple, str] = {}
    datasets: dict[tuple, str] = {}
    command_targets: dict[str, set[tuple]] = {}
    evidence: dict[str, set[str]] = {}
    stop_reads: dict[str, tuple] = {}

    async def describe(name: str, kind: str) -> dict:
        if not isinstance(name, str) or not name:
            raise CaseError("缺少 catalog 类型名称", code="E_API_SCOPE")
        key = name.lower(), kind
        if key not in metadata:
            info = await call(f"preflight.{name}", "stc_api_describe",
                              {"name": name, "kind": kind})
            if info.get("error") or info.get("name", "").lower() != name.lower():
                raise CaseError(f"无可用的 {kind} 元数据 {name!r}", code="E_API_SCOPE")
            metadata[key] = info
        return metadata[key]

    def object_type(value: Any) -> str:
        kind = scope.get(_path(value))
        if kind is None:
            raise CaseError(f"句柄必须引用本次创建或从本次对象读回的子对象 {value!r}",
                            code="E_API_SCOPE")
        return kind

    def scoped_targets(values: Any, *, allow_project: bool) -> set[tuple]:
        refs = values if isinstance(values, list) else [values]
        if not refs:
            raise CaseError("显式对象范围不能为空", code="E_API_SCOPE")
        for ref in refs:
            kind = object_type(ref)
            if kind.lower() == "project" and not allow_project:
                raise CaseError("perform 需要具体设备对象句柄，不能使用 Project 默认范围",
                                code="E_API_SCOPE")
        return {_path(ref) for ref in refs}

    for group in ("steps", "stop", "collect", "cleanup"):
        for step in plan.get(group, []):
            name, tool, args = step["id"], step["tool"], step["args"]
            attrs = args.get("attrs") or {}
            if name == "project":
                scope[(name, "handle")] = "Project"
                continue
            if tool == "stc_api_perform":
                command = args["command"]
                info = await describe(command, "command")
                targets = _check_attrs(name, attrs, info, scoped_targets, command=True)
                command_targets[name] = targets
                if name not in {"attach", "detach"} and not targets:
                    raise CaseError(f"{command} 没有本次用例可约束的目标句柄", code="E_API_SCOPE")
                if (command.lower() not in _NO_START and name not in {"attach", "detach"}
                        and not (group == "steps" and name in plan["starts"])
                        and not (group == "stop" and step.get("activity") == "stop"
                                 and _STOP_COMMAND.search(command))):
                    raise CaseError(f"{command} 可能启动活动，必须绑定全部停止观测",
                                    code="E_API_ACTIVITY")
                continue
            if tool == "stc_api_create":
                object_type(args["parent"])
                kind = args["object_type"]
                if ":" not in kind:
                    info = await describe(kind, "config_type")
                    _check_attrs(name, attrs, info, scoped_targets)
                elif any(key.lower().endswith("-targets") for key in attrs):
                    raise CaseError("普通目录协议头配方不能设置未类型化关系", code="E_API_SCOPE")
                scope[(name, "handle")] = kind
            elif tool in {"stc_api_config", "stc_api_get", "stc_api_delete"}:
                kind = object_type(args["handle"])
                if tool == "stc_api_delete":
                    if group != "cleanup" or (kind in {"Port", "Project"}
                                              and name != "delete_project"):
                        raise CaseError("仅在清理阶段删除用例对象", code="E_API_SCOPE")
                    continue
                info = await describe(kind, "config_type")
                if tool == "stc_api_config":
                    if args["object_type"].lower() != kind.lower():
                        raise CaseError(f"{name} 的 object_type 与实际引用不符", code="E_API_SCOPE")
                    _check_attrs(name, attrs, info, scoped_targets)
                    continue
                if not isinstance(attrs, list) or not all(isinstance(attr, str) for attr in attrs):
                    raise CaseError(f"{name} 需要明确的读取字段", code="E_API_EVIDENCE")
                readonly = set(attrs) & set(info.get("readonly", []))
                evidence[name] = readonly
                for attr in attrs:
                    if attr.startswith("children-"):
                        child_type = attr.removeprefix("children-")
                        child = await describe(child_type, "config_type")
                        if (child["name"] not in info.get("children", [])
                                and kind not in child.get("parents", [])):
                            raise CaseError(f"{kind}.{attr} 不是已知子对象关系", code="E_API_SCOPE")
                        # Explicit indices from this read are the only eligible handles.
                        for index in _child_indices(plan, name, child_type):
                            scope[(name, "children", child_type, index)] = child["name"]
                if group == "stop" and "until" in step:
                    field = attrs[0] if len(attrs) == 1 else ""
                    expected = step["until"]["equals"]
                    if (field not in readonly or not re.search(r"state|status", field, re.I)
                            or not isinstance(expected, str) or expected not in _STOPPED
                            or kind == "Generator" and (field != "State" or expected != "STOPPED")):
                        raise CaseError(f"{name} 未读取设备明确的停止状态", code="E_API_ACTIVITY")
                    stop_reads[name] = _path(args["handle"])
            elif tool == "stc_api_subscribe":
                object_type(args["parent"])
                datasets[(name, "dataset")] = args["result_type"]
            elif tool == "stc_api_results":
                dataset = datasets.get(_path(args["dataset"]))
                if dataset is None:
                    raise CaseError(f"{name} 必须读取本次订阅的数据集", code="E_API_SCOPE")
                info = await describe(dataset, "config_type")
                if not isinstance(attrs, list) or not all(isinstance(attr, str) for attr in attrs):
                    raise CaseError(f"{name} 需要明确的结果字段", code="E_API_EVIDENCE")
                evidence[name] = set(attrs) & set(info.get("readonly", []))

    for start, check_ids in plan["stop_checks"].items():
        stopped = {stop_reads[check] for check in check_ids if check in stop_reads}
        if stopped != command_targets[start]:
            raise CaseError(f"{start} 的启动目标与停止观测目标不完全一致", code="E_API_ACTIVITY")
        commands = [name for name, targets in plan["stop_targets"].items()
                    if start in targets and name in command_targets]
        start_step = next(step for step in plan["steps"] if step["id"] == start)
        if start_step["args"]["command"].lower() == "generatorstart" and any(
                step["args"]["command"].lower() != "generatorstop"
                for step in plan["stop"] if step["id"] in commands):
            raise CaseError("GeneratorStart 必须用同一生成器的 GeneratorStop 确认终止",
                            code="E_API_ACTIVITY")
        if not commands or not command_targets[start] <= set().union(
                *(command_targets[name] for name in commands)):
            raise CaseError(f"{start} 缺少覆盖全部目标的显式停止命令", code="E_API_ACTIVITY")
        for stop in commands:
            covered = set().union(*(command_targets[other]
                                    for other in plan["stop_targets"][stop]))
            if not command_targets[stop] <= covered:
                raise CaseError(f"{stop} 操作目标超出绑定的启动对象", code="E_API_ACTIVITY")
    for name in plan["result_ids"]:
        if not evidence.get(name):
            raise CaseError(f"{name} 没有来自 catalog 只读字段的测量证据", code="E_API_EVIDENCE")
    for criterion in plan["criteria"]:
        name, *path = criterion["ref"]
        if not path or path[-1] not in evidence[name] or (
                len(path) != 2 or path[0] != "attrs") and (
                    len(path) != 4 or path[0] != "rows" or type(path[1]) is not int
                    or path[1] < 0 or path[2] != "attrs"):
            raise CaseError("产品判据必须指向实际只读属性数据", code="E_API_EVIDENCE")
    return {name: evidence[name] for name in plan["result_ids"]}


def _check_attrs(name: str, attrs: Any, info: dict, scoped_targets: Any,
                 *, command: bool = False) -> set[tuple]:
    if not isinstance(attrs, dict):
        raise CaseError(f"{name} 需要明确的参数对象", code="E_API_SCOPE")
    attrs_by_key = {key.lower(): value for key, value in attrs.items()}
    parameters = {key.lower(): spec for key, spec in info.get("writable", {}).items()}
    handles = {key for key, spec in parameters.items() if _HANDLE.search(spec.get("type", ""))}
    handles.update(key for key in attrs_by_key if key.endswith("-targets"))
    if any(key not in parameters and not key.endswith("-targets") for key in attrs_by_key):
        raise CaseError(f"{name} 包含 catalog 未知参数", code="E_API_SCOPE")
    if command and not handles <= attrs_by_key.keys():
        missing = handles - attrs_by_key.keys()
        raise CaseError(f"{name} 缺少显式 handle 参数 {', '.join(sorted(missing))}",
                        code="E_API_SCOPE")
    targets: set[tuple] = set()
    for key in handles & attrs_by_key.keys():
        targets.update(scoped_targets(attrs_by_key[key], allow_project=not command))
    return targets


def _child_indices(plan: dict, name: str, child: str) -> set[int]:
    """Collect explicit child indices used by references in this prepared plan."""
    matches: set[int] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            path = value.get("ref")
            if (isinstance(path, list) and path[:3] == [name, "children", child]
                    and len(path) == 4 and type(path[3]) is int and 0 <= path[3] < 256):
                matches.add(path[3])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(plan)
    return matches
