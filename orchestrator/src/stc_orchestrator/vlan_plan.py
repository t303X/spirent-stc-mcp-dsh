"""Plan explicit per-flow VLAN forwarding observations offline."""
from __future__ import annotations

import math
import re
from typing import Any

from .case import CaseError
from .intake import _LOCATION_RE, _RX_RE, _TX_RE, _VLAN_RE, Draft, Question, _parse_rate

RECIPE = "vlan_broadcast"
BROADCAST = "ff:ff:ff:ff:ff:ff"
SCOPE_URL = "https://standards.ieee.org/ieee/802.1q/10323/"
ISOLATION = re.compile(r"隔离|串流|串到|串口|泄漏|漏到|\bisolat\w*\b|\bleak\w*\b", re.I)
UNTAGGED = re.compile(r"无标签|不带标签|去标签|\buntagged\b", re.I)
TAGGED = re.compile(r"带标签|有标签|\btagged\b", re.I)
EGRESS_CONTEXT = re.compile(
    r"(?:转发到|转发至|出口|出端口|接收口|接收端口|\begress\b|\breceiv\w*\b)[^，。；,;\n]*",
    re.I)
BCAST = re.compile(r"广播(?!域)|泛洪|\bbroadcast\b(?!\s+domain)", re.I)
UCAST = re.compile(r"单播|\bunicast\b", re.I)
FORWARDING = re.compile(r"转发|泛洪|\bforward\w*\b|\bflood\w*\b", re.I)
RECEPTION = re.compile(r"(?:哪些|哪个|哪几个)(?:出口|端口|口)|(?:能|是否|能否)(?:接)?收到|"
                       r"收得到|能不能发出去")
_PORT_TEXT = r"(?<![A-Za-z0-9_/])\d+/\d+/\d+(?![A-Za-z0-9_/])"
_ROLE_TEXT = {
    "required": r"必收|应收|必须接收|应当接收|(?<!不)应接收|must\s+receive|required",
    "forbidden": r"禁收|不得接收|不应接收|禁止接收|不能接收|must\s+not\s+receive|forbidden",
}

NATIVE_GAP = ("尚缺对应 TestCenter 版本和端口映射的独立逐端口逐流证据，"
              "包括流标识与窗口、标签和匹配帧计数、禁收端口覆盖、停流验证及清理。")
EVIDENCE = ("每流单独发送并使用可跨标签变化识别的帧签名；记录同窗实际 TX、"
            "每个观察口的独立匹配帧计数及线上标签。禁收口须证明观测覆盖，"
            "缺失行不能解释成零。")
CRITERIA = ("每流实际 TX 大于零；每个必收口的正确标签匹配帧数等于 TX 且无其它标签副本；"
            "每个禁收口的所有标签状态匹配帧数为零。")
COUNT_SCOPE = ("判据核对每流每口的匹配帧总数、预期标签帧数和禁收口零计数。"
               "等量漏帧与重复帧可使总数相等，确认逐帧完整性需要逐帧标识。")


def matches(text: str) -> bool:
    """Identify functional VLAN forwarding, including plain untagged broadcasts."""
    return bool(
        re.search(r"vlan|802\s*\.\s*1q", text, re.I)
        and re.search(r"转发|隔离|广播|泛洪|\bforward\w*\b|\bisolat\w*\b|\bbroadcast\b",
                      text, re.I)
        or BCAST.search(text) and (UNTAGGED.search(text) or FORWARDING.search(text)
                                   or ISOLATION.search(text) or RECEPTION.search(text))
    )


def _invalid(message: str) -> CaseError:
    return CaseError(message, code="E_INPUT_INVALID")


def _conflict(message: str) -> CaseError:
    return CaseError(message, code="E_METHOD_CONFLICT")


def _vlan(value: Any) -> bool:
    return value is None or type(value) is int and 1 <= value <= 4094


def _mac(value: Any) -> bool:
    return (isinstance(value, str) and re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}",
                                                  value) is not None
            and not int(value[:2], 16) & 1 and value != "00:00:00:00:00:00")


def _port(value: Any) -> bool:
    return isinstance(value, str) and _LOCATION_RE.fullmatch(value) is not None


def _text_receiver_roles(text: str) -> dict[str, set[str]]:
    """Keep explicit port expectations from either side of the port label."""
    roles: dict[str, set[str]] = {}
    for role, label in _ROLE_TEXT.items():
        before = rf"(?<![a-z])(?:{label})\s*(?:端口|口|ports?)?\s*[:：=]?\s*({_PORT_TEXT})"
        after = rf"({_PORT_TEXT})\s*(?:端口|口|ports?)?\s*[:：=]?\s*(?:{label})(?![a-z])"
        for pattern in (before, after):
            for match in re.finditer(pattern, text, re.I):
                roles.setdefault(match[1], set()).add(role)
    return roles


def _reply_inputs(reply: Any) -> dict[str, Any]:
    """Parse only complete, explicitly labeled single-broadcast reply clauses."""
    if not isinstance(reply, str) or not reply.strip():
        raise _invalid("vlan_reply 必须为用户逐字补答的非空字符串")
    patterns = {
        "chassis": r"机箱(?:地址)?\s*[:：]?\s*([A-Za-z0-9_.:-]+)",
        "ingress": (rf"入口\s*({_PORT_TEXT})\s*(?:发送|发)\s*"
                    r"(?:带\s*VLAN\s*(\d+)\s*(?:标签)?\s*的?|无标签(?:的)?)\s*广播(?:帧)?"),
        "src_mac": r"源\s*MAC\s*[:：]?\s*((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})",
        "rx_tagged": rf"({_PORT_TEXT})\s*(?:应收|必收)且带\s*(?:VLAN\s*)?(\d+)\s*标签",
        "rx_untagged": rf"({_PORT_TEXT})\s*(?:应收|必收)且(?:去标签|无标签)",
        "rx_forbidden": rf"({_PORT_TEXT})\s*(?:禁收|不得接收)",
        "frame_size": r"(\d+)\s*(?:字节|bytes?|B)",
        "rate_fps": r"(\d+)\s*(?:fps|pps|帧/秒)",
        "duration_sec": r"(\d+(?:\.\d+)?)\s*(?:秒|s)",
    }
    fields: dict[str, Any] = {}
    receivers: dict[str, dict] = {}
    for clause in re.split(r"[，,。；;\n]+", reply):
        clause = clause.strip()
        if not clause:
            continue
        matched = [(key, match) for key, pattern in patterns.items()
                   if (match := re.fullmatch(pattern, clause, re.I))]
        if not matched:
            raise CaseError(
                f"无法无歧义解析补答片段 {clause!r}。请用 vlan_broadcast_flows 明确完整参数。",
                code="E_METHOD_GAP")
        key, match = matched[0]
        if key.startswith("rx_"):
            port = match[1]
            if port in receivers:
                raise _conflict(f"补答为 {port} 重复指定观察角色")
            receivers[port] = ({"role": "forbidden"} if key == "rx_forbidden" else {
                "role": "required", "vlan_id": int(match[2]) if key == "rx_tagged" else None,
            })
        elif key in fields:
            raise _conflict(f"补答重复指定 {key}")
        elif key == "ingress":
            fields[key] = (match[1], int(match[2]) if match[2] is not None else None)
        elif key in {"frame_size", "rate_fps", "duration_sec"}:
            fields[key] = float(match[1]) if key == "duration_sec" else int(match[1])
        else:
            fields[key] = match[1]
    if "ingress" not in fields or not receivers:
        raise CaseError(
            "补答须明确入口、标签状态和每个观察口的角色。也可填写 vlan_broadcast_flows。",
            code="E_METHOD_GAP")
    tx, vlan_id = fields.pop("ingress")
    return {**fields, "frame_kind": "broadcast", "vlan_broadcast_flows": [{
        "flow_id": "broadcast-1", "tx_port": tx, "vlan_id": vlan_id, "receivers": receivers,
    }]}


def _apply_reply(answers: dict[str, Any]) -> dict[str, Any]:
    """Merge verbatim-derived inputs without discarding supplied constraints."""
    if "vlan_reply" not in answers:
        return answers
    parsed = _reply_inputs(answers["vlan_reply"])
    for key in answers.keys() & parsed.keys():
        given = answers[key]
        if (key == "vlan_broadcast_flows" and isinstance(given, list) and len(given) == 1
                and isinstance(given[0], dict)):
            given = [{**given[0], "flow_id": "broadcast-1"}]
        if given != parsed[key]:
            raise _conflict(f"{key} 与逐字补答不一致")
    return {**parsed, **answers}


def vlan_plan(draft: Draft, answers: dict[str, Any]) -> tuple[dict | None, list[Question]]:
    """Build traffic definitions and assertions without naming unverified native tools."""
    allowed = {"recipe", "requirements", "address_family", "chassis", "src_mac", "frame_size",
               "frame_sizes", "duration_sec", "rate_fps", "rate_pps", "vlan_broadcast_flows",
               "frame_kind", "lab_fixture", "vlan_reply"}
    if extra := answers.keys() - allowed:
        raise CaseError("VLAN 功能方案未覆盖参数：" + "、".join(sorted(extra)) +
                        "。如果这些字段来自模型推断，请只传 answers.vlan_reply，逐字保留用户补答。",
                        code="E_METHOD_GAP")
    answers = _apply_reply(answers)
    fields = draft.fields
    raw = draft.requirement
    if (fields.keys() & {"src_ip", "dst_ip", "direction", "acceptance", "capture_ports"}
            or re.search(r"qinq|802\.1ad|vlan\s+translation|vlan\s*转换|"
                         r"pvlan|private vlan|storm control|风暴抑制|unknown unicast|未知单播",
                         raw, re.I)):
        raise CaseError("本功能方案范围为单标签或无标签的广播/已知单播及隔离",
                        code="E_METHOD_GAP")
    questions = []
    values = {**fields, **answers}
    fixture = answers.get("lab_fixture")
    if fixture is not None and (
            not isinstance(fixture, dict) or fixture.keys() != {"tx_port", "rx_port", "src_mac"}
            or not _port(fixture["tx_port"]) or not _port(fixture["rx_port"])
            or not _mac(fixture["src_mac"])):
        raise _invalid("台架快照中的收发端口或源 MAC 无效")
    frame_sizes = values.get("frame_sizes")
    if ("frame_sizes" in fields and "frame_sizes" in answers
            and fields["frame_sizes"] != answers["frame_sizes"]):
        raise _conflict("frame_sizes 与原始需求不一致")
    if frame_sizes is not None and (not isinstance(frame_sizes, list) or len(frame_sizes) != 1):
        raise CaseError("本功能方案每个用例使用一个帧长", code="E_METHOD_GAP")
    if frame_sizes and "frame_size" in values and frame_sizes[0] != values["frame_size"]:
        raise _conflict("frame_size 与已指定的帧长不一致")
    if frame_sizes:
        values.setdefault("frame_size", frame_sizes[0])
    rate = _parse_rate(raw)
    if rate and rate[0] != "rate_fps":
        raise CaseError("VLAN 功能方案使用显式帧每秒速率", code="E_METHOD_GAP")
    rates = [answers[key] for key in ("rate_fps", "rate_pps") if key in answers]
    if rate:
        rates.append(rate[1])
    if rates and any(item != rates[0] for item in rates):
        raise _conflict("显式帧每秒速率不一致")
    if rates:
        values["rate_fps"] = rates[0]
    for key, label in (("chassis", "TestCenter 机箱"),
                       ("frame_size", "以太网帧长（字节，含 FCS）"),
                       ("rate_fps", "每流发送速率（帧/秒）"),
                       ("duration_sec", "每流送流时长（秒）")):
        if key not in values:
            questions.append(Question(key, f"请确认本次测试的{label}。", "", ""))
            continue
        value = values[key]
        if key in fields and key in answers and fields[key] != answers[key]:
            raise _conflict(f"{key} 与原始需求不一致")
        low, high = {"frame_size": (64, 9216), "rate_fps": (1, 10**9),
                     "duration_sec": (0.01, 3600)}.get(key, (0, 0))
        valid = (isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.:-]+", value))
                 if key == "chassis" else
                 type(value) in {int, float} and low <= value <= high and math.isfinite(value)
                 and (key == "duration_sec" or int(value) == value))
        if not valid:
            raise _invalid(f"{key} 格式或范围不正确")

    text_kinds = {kind for kind, pattern in (("broadcast", BCAST), ("unicast", UCAST))
                  if pattern.search(raw)}
    kind = answers.get("frame_kind")
    if kind is not None and kind not in ("broadcast", "unicast"):
        raise _invalid("frame_kind 必须为 broadcast 或 unicast")
    if kind and text_kinds and kind not in text_kinds:
        raise _conflict("frame_kind 与原始要求不一致")
    if kind is None and len(text_kinds) == 1:
        kind = next(iter(text_kinds))
    raw_flows = answers.get("vlan_broadcast_flows")
    if kind is None and (not isinstance(raw_flows, list)
                         or any(isinstance(row, dict) and "frame_kind" not in row
                                for row in raw_flows)):
        questions.append(Question("frame_kind", "测试广播还是已知单播转发？",
                                  "两种都测时分别给每条流指定 frame_kind。",
                                  "", ("broadcast", "unicast")))
    if raw_flows is None:
        flow_question = (
            "每条流从哪个端口发送？哪些端口应该收到，哪些端口必须收不到？"
            "请说明发送口和应收口的帧是否带 VLAN 标签，带标签时请给出 VLAN ID。"
        )
        if kind == "broadcast":
            flow_question += f"二层广播的目的 MAC 为 {BROADCAST}。"
        elif "dst_mac" not in fields:
            flow_question += "使用已知单播的流还需要给出目的 MAC。"
        questions.append(Question(
            "vlan_broadcast_flows", flow_question,
            "请按 DUT 实际 VLAN 成员和出口接线填写。无标签入口可用 bridge_vlan_id"
            "指明 DUT 的 PVID。隔离测试须指定禁收口，可用 member_vlan_id 描述其 VLAN。"
            "必收口的无标签帧使用 vlan_id=null。示例仅说明结构，端口和 VLAN 号以实际接线为准。",
            '[{"flow_id":"v10","tx_port":"1/1/1","vlan_id":10,'
            '"receivers":{"1/2/1":{"role":"required","vlan_id":null},'
            '"1/3/1":{"role":"forbidden"}}}]'))
        if "src_mac" not in values:
            questions.append(Question("src_mac", "请确认发送帧的源 MAC（须为单播地址）。", "", ""))
        return None, questions
    if not isinstance(raw_flows, list) or not raw_flows:
        raise _invalid("vlan_broadcast_flows 必须为非空数组")
    flows = []
    seen = set()
    ports = set()
    for row in raw_flows:
        required = {"flow_id", "tx_port", "vlan_id", "receivers"}
        if (not isinstance(row, dict) or required - row.keys()
                or row.keys() - required - {"src_mac", "dst_mac", "frame_kind", "bridge_vlan_id"}):
            raise _invalid("每流须有 flow_id、tx_port、vlan_id 和 receivers")
        flow_id, tx, vlan_id = (row[key] for key in ("flow_id", "tx_port", "vlan_id"))
        if (not isinstance(flow_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", flow_id)
                or flow_id in seen or not _port(tx) or not _vlan(vlan_id)):
            raise _invalid("流 ID 须唯一，发送口和入口 VLAN 标签须明确且有效")
        seen.add(flow_id)
        bridge_vlan = row.get("bridge_vlan_id")
        if (not _vlan(bridge_vlan)
                or bridge_vlan is not None and vlan_id not in (None, bridge_vlan)):
            raise _invalid(
                f"{flow_id} 的 bridge_vlan_id 须与入口标签一致，或指明无标签入口 PVID")
        flow_kind = row.get("frame_kind", kind)
        if flow_kind is not None and flow_kind not in ("broadcast", "unicast"):
            raise _invalid(f"{flow_id} 的 frame_kind 无效")
        if flow_kind and text_kinds and flow_kind not in text_kinds:
            raise _conflict(f"{flow_id} 的帧类型与原始需求不一致")
        src = row.get("src_mac", values.get("src_mac"))
        if src is None and not any(question.field == "src_mac" for question in questions):
            questions.append(Question("src_mac", "请确认缺少源 MAC 的流所用单播源 MAC。",
                                      "多发送口可在各流中分别填写 src_mac。", ""))
        if src is not None and not _mac(src):
            raise _invalid(f"{flow_id} 的源 MAC 必须为单播地址")
        if src and fields.get("src_mac") and src.lower() != fields["src_mac"].lower():
            raise _conflict(f"{flow_id} 的源 MAC 与原始需求不一致")
        dst = row.get("dst_mac", fields.get("dst_mac"))
        if flow_kind == "broadcast":
            if dst not in (None, BROADCAST):
                raise _conflict(f"{flow_id} 的目的 MAC 与广播帧冲突")
            dst = BROADCAST
        elif flow_kind == "unicast" and (not _mac(dst) or src and dst.lower() == src.lower()):
            raise _invalid(f"{flow_id} 的已知单播目的 MAC 必须为不同于源的单播地址")
        if (dst and _mac(fields.get("dst_mac")) and isinstance(dst, str)
                and dst.lower() != fields["dst_mac"].lower()):
            raise _conflict(f"{flow_id} 的目的 MAC 与原始需求不一致")
        receivers = row["receivers"]
        if not isinstance(receivers, dict) or not receivers:
            raise _invalid(f"{flow_id} 必须列出观察端口")
        for port, role in receivers.items():
            if (not _port(port) or port == tx or not isinstance(role, dict)
                    or role.get("role") not in ("required", "forbidden")
                    or (role["role"] == "required"
                        and (role.keys() != {"role", "vlan_id"} or not _vlan(role["vlan_id"])))
                    or (role["role"] == "forbidden"
                        and (role.keys() - {"role", "member_vlan_id"}
                             or not _vlan(role.get("member_vlan_id"))))):
                raise _invalid(f"{flow_id} 的观察口或标签/角色配置无效：{port!r}")
        required_rx = sum(role["role"] == "required" for role in receivers.values())
        egress_vlans = {role["vlan_id"] for role in receivers.values()
                        if role["role"] == "required" and role["vlan_id"] is not None}
        if len(egress_vlans) > 1 or ((vlan_id or bridge_vlan) is not None
                                    and egress_vlans - {vlan_id or bridge_vlan}):
            raise _conflict(f"{flow_id} 的带标签出口必须属于同一逻辑 VLAN")
        if flow_kind == "unicast" and required_rx > 1:
            raise _invalid(f"{flow_id} 已知单播最多配置一个必收口")
        if ISOLATION.search(raw) and required_rx == len(receivers):
            raise _conflict(f"{flow_id} 的隔离场景缺少实际禁收观察口")
        if fixture and (tx != fixture["tx_port"] or fixture["rx_port"] not in receivers
                        or not src or src.lower() != fixture["src_mac"].lower()):
            raise _conflict(f"{flow_id} 与已命名台架的源 MAC 或收发接线不一致")
        ports.update({tx, *receivers})
        flows.append({**row, "frame_kind": flow_kind, "src_mac": src.lower() if src else None,
                      "dst_mac": dst.lower() if isinstance(dst, str) else None})

    named_vlans = {int(match) for match in _VLAN_RE.findall(raw)}
    planned_vlans = {row["vlan_id"] for row in flows} | {
        role.get("vlan_id", role.get("member_vlan_id"))
        for row in flows for role in row["receivers"].values()
    } | {row.get("bridge_vlan_id") for row in flows}
    if named_vlans - planned_vlans:
        raise _conflict("流与出口标签未覆盖原始需求中的 VLAN ID；若指无标签口 PVID，"
                        "请在流中明确补充对应的实际 VLAN 观察条件")
    ingress_vlans = {row["vlan_id"] for row in flows}
    ingress_text = EGRESS_CONTEXT.sub("", raw)
    ingress_text = re.sub(rf"{_PORT_TEXT}\s*(?:端口|口)?\s*(?:"
                          rf"{_ROLE_TEXT['required']}|{_ROLE_TEXT['forbidden']})[^，。；,;\n]*",
                          "", ingress_text, flags=re.I)
    if UNTAGGED.search(ingress_text) and None not in ingress_vlans:
        raise _conflict("原始需求包含无标签发送，至少需要一条 vlan_id=null 的入口流")
    if TAGGED.search(UNTAGGED.sub("", ingress_text)) and ingress_vlans == {None}:
        raise _conflict("原始需求包含带标签发送，至少需要一条入口 VLAN ID 已指定的流")
    if text_kinds - {row["frame_kind"] for row in flows} and not questions:
        raise _conflict("当前流未覆盖原始需求点名的全部帧类型")
    if ({m[1] for m in _TX_RE.finditer(raw)} - {row["tx_port"] for row in flows}
            or {m[1] for m in _RX_RE.finditer(raw)}
            - {port for row in flows for port in row["receivers"]}
            or set(_LOCATION_RE.findall(raw)) - ports):
        raise _conflict("流与观察口未覆盖原始需求中的端口或明确的收发角色")
    roles_by_port: dict[str, set[str]] = {}
    for row in flows:
        for port, expected in row["receivers"].items():
            roles_by_port.setdefault(port, set()).add(expected["role"])
    for port, roles in _text_receiver_roles(raw).items():
        if roles_by_port.get(port) != roles:
            raise _conflict(f"{port} 的必收或禁收角色与原始需求不一致")
    if FORWARDING.search(raw) and not any("required" in roles for roles in roles_by_port.values()):
        raise _conflict("转发测试须提供至少一个实际必收观察口；禁收口可用于验证隔离")
    if questions:
        return None, questions
    return {
        "recipe": RECIPE, "reason": "IEEE 802.1Q 适用范围内的工程功能方案",
        "source_url": SCOPE_URL, "chassis": values["chassis"], "ports": sorted(ports),
        "frame_size": int(values["frame_size"]), "rate_fps": int(values["rate_fps"]),
        "duration_sec": values["duration_sec"], "vlan_broadcast_flows": flows,
        "evidence_contract": EVIDENCE, "functional_criteria": CRITERIA, "native_gap": NATIVE_GAP,
        "steps": [], "stop": [], "result_ids": [], "criteria": [], "stop_checks": {},
    }, []
