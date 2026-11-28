"""Build a concrete HLTAPI or catalog test from the requirement and its answers."""
from __future__ import annotations

import math
import re
from typing import Any

from .benchmark_plan import ANSWERS as BENCHMARK_ANSWERS
from .benchmark_plan import FRAME_LOSS as BENCHMARK_FRAME_LOSS
from .benchmark_plan import LATENCY as BENCHMARK_LATENCY
from .benchmark_plan import METHOD as BENCHMARK_METHOD
from .benchmark_plan import METHODS as BENCHMARK_METHODS
from .benchmark_plan import RECIPE as BENCHMARK_RECIPE
from .benchmark_plan import (
    TIMEOUT_MAX_SEC,
    benchmark_plan,
    benchmark_settings,
    matrix_load_text,
    matrix_settings,
)
from .caching_plan import ANSWERS as CACHING_ANSWERS
from .caching_plan import METHOD as CACHING_METHOD
from .caching_plan import METRIC as CACHING_METRIC
from .caching_plan import RECIPE as CACHING_RECIPE
from .caching_plan import caching_plan, caching_text_fields
from .case import CaseError
from .catalog import FRAME_LOSS_CURVE
from .custom_design import IP_FORWARDING, MAC_LEARNING, MAC_LEARNING_FUNCTION, course_design
from .forwarding_plan import ANSWERS as FORWARDING_ANSWERS
from .forwarding_plan import METRIC as FORWARDING_METRIC
from .forwarding_plan import RECIPE as FORWARDING_RECIPE
from .forwarding_plan import forwarding_plan
from .intake import (
    _FRAME_RE,
    _FRAME_UNIT_RE,
    _FULL_MESH,
    _LOSS_MAX_RE,
    _LOSS_STRICT_RE,
    _RFC2544_SECTION,
    _STRICT_RFC,
    _VLAN_RE,
    _ZERO_LOSS_REQUIREMENT,
    ANSWER_KEYS,
    CATALOG_ANSWER_KEYS,
    GENERIC_ANSWER_KEYS,
    Draft,
    Question,
    _as_ipv6,
    _ip_endpoints,
    _normalise_metric,
    _parse_duration,
    _parse_ports,
    _parse_rate,
    address_family_questions,
    metric_conflict,
    relative_load_design_note,
    relative_load_increase_pct,
    repetition_gap,
    requirement_scope,
    resolve_method,
    throughput_minimum,
)
from .intent import _validate_ipv4
from .learning_rate_plan import _MINIMUM_TEXT as _LEARNING_PRODUCT_RATE
from .learning_rate_plan import ANSWERS as LEARNING_ANSWERS
from .learning_rate_plan import METHOD as LEARNING_METHOD
from .learning_rate_plan import METRIC as LEARNING_METRIC
from .learning_rate_plan import RECIPE as LEARNING_RECIPE
from .learning_rate_plan import learning_rate_plan, learning_rate_text_fields
from .vlan_plan import BCAST, BROADCAST, vlan_plan
from .vlan_plan import RECIPE as VLAN_RECIPE
from .vlan_plan import matches as vlan_matches

_HLT_TRAFFIC = (
    "固定流量", "固定单向流量", "单向固定流量", "定流量", "定速流量", "流量冒烟", "qos", "dscp",
    "packet forwarding",
    "fixed traffic", "traffic smoke", "hltapi traffic",
)
_HLT_BGP = ("邻居", "邻接", "会话", "peer", "neighbor", "session", "hltapi")
_PROTOCOL_NAME = re.compile(r"(?<![a-z0-9])(bgp|ospf)(?:[ -]?v(\d+))?(?![a-z0-9])")
_ADJACENCY_VERSION = {"bgp": "4", "ospf": "2"}
_ROUTE_BLOCK = re.compile(r"路由块|\broute block\b")
_ROUTE_MEASUREMENT = re.compile(
    r"路由学习|学习到的路由|路由(?:宣告|发布|通告|注入|灌入|表|计数|条数|接收|安装)|"
    r"\b(?:route (?:learning|advertisement|injection|count|table)|advertis\w*|"
    r"(?:learn(?:ed)?|receiv\w*|install\w*) routes?)\b"
)
_NEIGHBOR_SCALE = re.compile(
    r"多邻居|多会话|规模|收敛|震荡|\b(?:convergence|scale|flap\w*)\b|"
    r"(?<![\d./v])(?:[2-9]|[1-9]\d+)\s*(?:个\s*)?"
    r"(?:(?:bgp|ospf)(?:[ -]?v\d+)?\s*)?(?:邻居|会话|peers|neighbors|sessions)"
)
_DHCP_NAME = re.compile(r"\bdhcp(?:[ -]?v?[46])?\b", re.ASCII)
_DHCP_ACQUISITION = re.compile(
    r"地址.{0,8}(?:获取|分配|释放)|(?:获取|分配|释放).{0,8}地址|租约|"
    r"\b(?:bind|release|lease|acquir\w*|address allocation|client)\b")
_DHCP_UNSUPPORTED = re.compile(
    r"dhcp[ -]?v?6|ipv6|续租|重绑|中继|仿真服务端|模拟服务端|地址池回收|服务器侧|"
    r"流量|转发|吞吐|时延|vlan|qinq|option|选项|"
    r"\b(?:renew\w*|rebind\w*|relay|traffic|forwarding|throughput|latency|"
    r"emulat\w* (?:a )?server|server.side)\b", re.ASCII)
_RFC_METHOD_GAPS = {
    "rfc2544.latency": "需要按 RFC2544 §26.2 验证标记帧 A/B 时间戳及转发时延定义",
    "rfc2544.back_to_back": "需要按 RFC2544 §26.4 验证完整试验周期及重复统计",
}
_FULL_RFC = re.compile(
    r"全篇|全文|所有.{0,8}(?:试验|测试|条款|条件)|全部.{0,8}(?:试验|测试|条款|条件)"
    r"|\b(?:entire|all)\s+(?:rfc|requirements|conditions|tests|sections)\b"
)
_LATENCY_STANDARD_PROCEDURE = re.compile(
    r"标记帧|带标签.{0,5}帧|时间戳\s*[ab]|吞吐(?:率|点|工作点)?\s*(?:下|处|时)"
    r"|(?:标定|测得|实测|已知).{0,8}吞吐"
    r"|\b(?:marked frames?|tagged frames?|timestamp\s*[ab]|at throughput)\b",
    re.ASCII)
_PORT = re.compile(r"\d+/\d+/\d+")
_MAC = re.compile(r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}")
CATALOG_TOOLS = frozenset({
    "stc_api_create", "stc_api_config", "stc_api_get", "stc_api_delete",
    "stc_api_apply", "stc_api_perform", "stc_api_subscribe", "stc_api_results",
})
_DANGEROUS_COMMAND = re.compile(
    r"^(?:attach|detach|reserve|release|reset|reboot|save|load|install|upgrade|"
    r"disconnect|connect|clear|chassis|system)", re.IGNORECASE,
)
_COMMON_ANSWERS = {"recipe", "requirements", "chassis", "ports", "tx_port", "rx_ports", "notes"}
_VENDOR_ANSWERS = _COMMON_ANSWERS | {"vendor_recipe", "vendor_params", "ready_timeout_sec",
                                      "address_family", "topology"}
_ADJACENCY_ANSWERS = {"address_family", "route_dependency", "neighbor_count", "ready_timeout_sec"}
_TRAFFIC_ANSWERS = {
    "duration_sec", "topology", "direction", "src_mac", "dst_mac", "reverse_mac", "src_ip",
    "dst_ip", "vlan_id", "vlan_priority", "dscp", "l4", "frame_sizes", "frame_size",
    "rate_key", "rate_min", "rate_max", "rate_pps", "rate_percent", "acceptance", "max_loss_pct",
}
_SEARCH_ANSWERS = {"min_throughput_pct", "final_duration_sec", "max_rounds", "tolerance_pct"}
_BENCHMARK_ONLY = BENCHMARK_ANSWERS - {"test_type", "metric", "min_throughput_pct"}
_MATRIX_ANSWERS = {"load_points_pct", "num_trials", "benchmark_timeout_sec", "test_type", "metric"}
_LATENCY_CEILINGS = {"latency_avg_us_max", "latency_max_us_max"}
_TRAFFIC_MARKING = re.compile(
    r"\b(dscp|pcp)(?![a-z_])(?:\s*[:：=]?\s*(\d+)(?![\d.a-z_]))?", re.ASCII | re.I)
_IPV6_UNSUPPORTED = re.compile(
    r"\b(?:vlan|qinq|tcp|udp|icmpv6|ndp|ppp(?:oe|ox)?|slaac|nat64|mpls)(?![a-z_])"
    r"|扩展头|流标签|跳数限制|组播|邻居发现|双栈"
    r"|\b(?:extension headers?|hop limit|multicast|dual stack)\b"
    r"|ipv[46]\s*(?:/|和|与|及|\band\b)\s*ipv[46]"
    r"|\b(?:route (?:learning|advertisement|injection)|neighbor discovery)\b",
    re.ASCII,
)
_DHCP_ANSWERS = {"address_family", "topology", "duration_sec", "mac_addr", "num_sessions",
                 "request_rate", "release_rate", "bind_timeout_sec", "release_timeout_sec",
                 "acceptance"}
HLT_DURATION_MAX = 3600
MAC_LEARNING_CLARIFICATION = "mac_learning_metric"
_MESH_OUTSIDE = re.compile(
    r"单向|成对|单对|主干|组播|广播流|泛洪|抓包|发送端口|接收端口|发送口|接收口|"
    r"\b(?:pair(?:ed)?|backbone|unidirectional|qinq|vlan|dscp|tcp|udp|multicast|pcap)\b",
    re.ASCII)


class UnknownAnswerFields(CaseError):
    """Structured answers contain unsupported field names."""


def select_generic(draft: Draft, answers: dict[str, Any] | None) -> str:
    """Select a vendor recipe where its scope matches the requested measurement."""
    values = answers or {}
    unknown = values.keys() - set(ANSWER_KEYS) - GENERIC_ANSWER_KEYS - {"requirements"}
    if unknown:
        message = f"未知回答字段：{', '.join(sorted(unknown))}"
        nested = unknown & {"protocols", "metrics", "constraints"}
        if nested:
            message += "。将这些字段放在 answers.requirements 内：" + "、".join(sorted(nested))
        raise UnknownAnswerFields(message, code="E_INPUT_INVALID")
    scope = requirement_scope(draft.requirement, answers)
    raw = draft.requirement.lower()
    explicit = values.get("recipe")
    selected_method = values.get("test_type")
    if selected_method is not None and not isinstance(selected_method, str):
        raise CaseError("test_type 必须是方法卡名称", code="E_INPUT_INVALID")
    if values.get("metric") is not None and not isinstance(values["metric"], str):
        raise CaseError("metric 必须为指标名称", code="E_INPUT_INVALID")
    if explicit is not None and (not isinstance(explicit, str) or explicit not in {
            "traffic", "bgp", "ospf", "dhcpv4", "catalog", "vendor", CACHING_RECIPE,
            LEARNING_RECIPE, FORWARDING_RECIPE, VLAN_RECIPE, *BENCHMARK_METHODS}):
        raise CaseError(f"未知通用配方 {explicit!r}", code="E_INPUT_INVALID")
    if explicit in {"traffic", "dhcpv4", "catalog", "vendor"} and (
            selected_method or values.get("metric")):
        raise CaseError("recipe 与显式 RFC test_type/metric 冲突", code="E_METHOD_CONFLICT")
    if relative_load_design_note(raw, answers):
        if explicit:
            raise CaseError("已内置配方未覆盖按实测吞吐计算第二阶段负载", code="E_METHOD_GAP")
        return "discover"
    relative_load_increase_pct(raw, answers)
    vendor_sequence = "rfc2544" in raw and re.search(
        r"厂商.{0,12}(?:序列|runner)|\bvendor (?:sequencer|runner)\b", raw)
    _, multi_load = matrix_load_text(raw)
    ipv6 = scope.get("address_family") == "ipv6"
    matrix_requested = (explicit in {BENCHMARK_FRAME_LOSS, BENCHMARK_LATENCY}
                        or (explicit is None and (ipv6 or multi_load or vendor_sequence
                                                  or "load_points_pct" in values
                                                  or "latency_type" in values)))
    metric = values.get("metric")
    matrix_method = ({"frame_loss": BENCHMARK_METHODS[BENCHMARK_FRAME_LOSS],
                      "latency": BENCHMARK_METHODS[BENCHMARK_LATENCY]}.get(metric)
                     if matrix_requested else None)
    if matrix_method is None:
        conflict = metric_conflict(scope, metric)
        if conflict:
            raise CaseError(conflict, code="E_METHOD_CONFLICT")
    elif scope["metrics"] and metric not in scope["metrics"]:
        raise CaseError(f"metric={metric!r} 与需求指标不一致", code="E_METHOD_CONFLICT")
    method = resolve_method(draft.fields.get("test_type"), scope, answers) or matrix_method
    ambiguous_metric = any(question.field == "metric" for question in draft.questions)
    scenario = course_design(raw, answers).get("scenario")
    bare_mac_learning = (MAC_LEARNING.search(raw) and not draft.fields.get("test_type")
                         and not requirement_scope(raw)["metrics"])
    if bare_mac_learning or scenario == "mac_learning":
        mac_metrics = set(scope["metrics"]) | ({_normalise_metric(metric)} if metric else set())
        if (mac_metrics - {MAC_LEARNING_FUNCTION, CACHING_METRIC, LEARNING_METRIC}
                or method not in {None, CACHING_METHOD, LEARNING_METHOD}):
            raise CaseError("所选指标与 MAC 学习需求冲突。", code="E_METHOD_CONFLICT")
        if scenario == "mac_learning" and (mac_metrics & {CACHING_METRIC, LEARNING_METRIC}
                or method in {CACHING_METHOD, LEARNING_METHOD}):
            raise CaseError("已有方案需分别验证定向转发、地址表容量或学习速率。",
                            code="E_METHOD_CONFLICT")
        if not (scenario or mac_metrics or method or explicit):
            return MAC_LEARNING_CLARIFICATION
    wants_vlan = (explicit == VLAN_RECIPE
                  or bool({"vlan_broadcast_flows", "vlan_reply"} & values.keys())
                  or (explicit is None and vlan_matches(raw) and not method and not ambiguous_metric
                      and scenario != "mac_learning"
                      and not any(token in raw for token in
                                  ("固定流量", "流量冒烟", "fixed traffic", "traffic smoke"))))
    if wants_vlan:
        if explicit not in (None, VLAN_RECIPE) or selected_method or metric:
            raise CaseError("VLAN 功能方案与显式配方或指标冲突", code="E_METHOD_CONFLICT")
        if ambiguous_metric:
            raise CaseError("需求包含待确认的性能指标，请先确认 metric。",
                            code="E_METHOD_CONFLICT")
        if (method or scenario == "mac_learning" or scope["metrics"]
                or scope["protocols"] or scope["constraints"]
                or scope.get("address_family") not in {None, "l2"}
                or scope.get("topology") not in {None, "two_port", "multi_port"}
                or _STRICT_RFC.search(raw) or _FULL_RFC.search(raw)):
            raise CaseError(
                "VLAN 功能方案仅覆盖二层独立转发和隔离验证。"
                "如果额外 requirements 来自模型推断，请只传 answers.vlan_reply，逐字保留用户补答。",
                code="E_METHOD_GAP")
        return VLAN_RECIPE
    if BCAST.search(raw) and (method or ambiguous_metric or metric):
        if (set(scope["metrics"]) & {"mfr", "frmol"}
                or _normalise_metric(metric) in {"mfr", "frmol"}):
            raise CaseError("当前 MFR/FRMOL 方法仅支持单播，缺少针对广播帧的同指标测量方法。",
                            code="E_METHOD_GAP")
        receivers = values.get("rx_ports", draft.fields.get("rx_ports"))
        direction = values.get("direction", draft.fields.get("direction"))
        if ((isinstance(receivers, (list, tuple)) and len(receivers) > 1)
                or direction == "bidirectional"
                or scope.get("topology") == "two_port_bidirectional"):
            raise CaseError("当前广播性能测量仅覆盖单向单接收口，尚无多接收口或双向测量方法。",
                            code="E_METHOD_GAP")
        destination = values.get("dst_mac", draft.fields.get("dst_mac"))
        if (isinstance(destination, str)
                and destination.strip().lower() not in {"broadcast", BROADCAST}
                and "广播" not in destination):
            raise CaseError("目的 MAC 与广播性能需求冲突，广播目的 MAC 是 ff:ff:ff:ff:ff:ff。",
                            code="E_METHOD_CONFLICT")
    if gap := cited_rfc_gap(raw, method):
        if explicit:
            raise CaseError(gap, code="E_METHOD_GAP")
        return "discover"
    if gap := repetition_gap(raw, method, answers):
        raise CaseError(gap, code="E_METHOD_GAP")
    text_minimum = throughput_minimum(draft, answers)
    if text_minimum is not None and explicit == "traffic":
        raise CaseError("固定流量配方只配置发送负载，缺少验证实际吞吐线速百分比的测量",
                        code="E_METHOD_GAP")
    if scenario and scenario != "ip_forwarding":
        if explicit not in {None, "vendor"}:
            raise CaseError("所选配方无法覆盖本次完整的功能或测量证据", code="E_METHOD_GAP")
        if explicit is None:
            return "discover"
    if scenario == "ip_forwarding" and (
            re.search(r"\bttl\b|跳数|报头改写|抓包", raw)
            or values.keys() & {"ip_ttl", "capture_ports"}):
        if explicit == "traffic":
            raise CaseError("逐包报头核验需要出口报文证据", code="E_METHOD_GAP")
        if explicit is None:
            return "discover"
    mesh = scope.get("topology") in {"mesh", "full_mesh"} or _FULL_MESH.search(raw)
    metrics = set(scope["metrics"])
    curve = (metric == FORWARDING_METRIC or FORWARDING_METRIC in metrics
             or mesh and method == "rfc2889.forwarding_rate"
             and not (metrics & {"mfr", "frmol"}) and metric is None
             and not any(phrase in raw for phrase in ("最大转发速率", "maximum forwarding rate")))
    if explicit == FORWARDING_RECIPE or explicit is None and curve:
        if (metrics - {FORWARDING_METRIC} or metric not in {None, FORWARDING_METRIC}
                or method not in {None, "rfc2889.forwarding_rate"} and selected_method):
            raise CaseError("工程样本曲线无法覆盖同一需求中的其它测量指标",
                            code="E_METHOD_CONFLICT")
        if (scope["protocols"] or scope["constraints"] or draft.unsupported or draft.toolkit_routes
                or scope.get("address_family") not in {None, "l2"}
                or scope.get("topology") not in {None, "mesh", "full_mesh"}
                or _MESH_OUTSIDE.search(raw) or _FULL_RFC.search(raw)
                or _STRICT_RFC.search(_FULL_MESH.sub("", raw))):
            raise CaseError("厂商转发率曲线仅覆盖同速全双工、无标签的全互联工程测量",
                            code="E_METHOD_GAP")
        return FORWARDING_RECIPE
    supplied_ports = values.get("ports")
    multi_port = (isinstance(supplied_ports, list) and len(supplied_ports) > 2
                  or len(draft.fields.get("rx_ports", [])) > 1)
    if (mesh or multi_port) and (metrics & {"mfr", "frmol"} or metric in {"mfr", "frmol"}):
        raise CaseError("当前全互联仅覆盖显式负载曲线，尚缺全互联零丢帧基准及 MOL 搜索",
                        code="E_METHOD_GAP")
    if mesh and explicit is None and metric is None and not metrics and (
            "最大转发速率" in raw or "maximum forwarding rate" in raw):
        return "forwarding_metric"
    address_recipes = {CACHING_RECIPE: (CACHING_METHOD, CACHING_METRIC),
                       LEARNING_RECIPE: (LEARNING_METHOD, LEARNING_METRIC)}
    for address_recipe, (address_method, address_metric) in address_recipes.items():
        if explicit != address_recipe and (explicit is not None
                or method != address_method and metric != address_metric
                and address_metric not in metrics):
            continue
        if (method not in (None, address_method) or metric not in
                (None, address_metric) or metrics - {address_metric}):
            raise CaseError("指定地址基准配方与需求指标冲突", code="E_METHOD_CONFLICT")
        if (scope["protocols"] or scope["constraints"] or draft.unsupported or draft.toolkit_routes
                or scope.get("address_family") not in (None, "l2")
                or scope.get("topology") not in (None, "three_port", address_method.split(".")[1],
                                               f"three_port_{address_method.split('.')[1]}",
                                               "three_port_address_caching"
                                               if address_recipe == CACHING_RECIPE else None)
                or _FULL_RFC.search(raw)):
            raise CaseError("地址基准配方覆盖同一无标签广播域的三角色端口实验",
                            code="E_METHOD_GAP")
        return address_recipe
    ipv6_path = _ipv6_route(draft, answers, scope, method) if ipv6 else ""
    benchmark = explicit if explicit in BENCHMARK_METHODS else ""
    if explicit is None:
        if ipv6_path in BENCHMARK_METHODS:
            benchmark = ipv6_path
        elif not ipv6 and method == BENCHMARK_METHOD and (
                values.keys() & _BENCHMARK_ONLY or vendor_sequence):
            benchmark = BENCHMARK_RECIPE
        elif not ipv6 and matrix_requested:
            benchmark = next((name for name in (BENCHMARK_FRAME_LOSS, BENCHMARK_LATENCY)
                              if BENCHMARK_METHODS[name] == method), "")
    if benchmark:
        metric = {BENCHMARK_RECIPE: "throughput", BENCHMARK_FRAME_LOSS: "frame_loss",
                  BENCHMARK_LATENCY: "latency"}[benchmark]
        metrics = set(scope["metrics"])
        if benchmark == BENCHMARK_LATENCY and metrics == {"throughput", "latency"}:
            raise CaseError("厂商全窗工程时延没有覆盖同时请求的吞吐测量",
                            code="E_METHOD_GAP")
        if (method not in {None, BENCHMARK_METHODS[benchmark]}
                or values.get("metric") not in {None, metric} or metrics - {metric}):
            raise CaseError("指定厂商序列与需求指标冲突", code="E_METHOD_CONFLICT")
        if (scope["protocols"] or scope["constraints"] or draft.unsupported
                or draft.toolkit_routes
                or scope.get("address_family") not in {None, "ipv4", "ipv6", "l2"}
                or scope.get("topology") not in {None, "two_port_unidirectional"}
                or _FULL_RFC.search(raw) or rfc_method_gap(draft, answers)
                or (benchmark == BENCHMARK_FRAME_LOSS and _STRICT_RFC.search(raw))
                or (benchmark == BENCHMARK_LATENCY and _LATENCY_STANDARD_PROCEDURE.search(raw))):
            raise CaseError("当前厂商序列只覆盖无附加协议的两端口单向验证范围",
                            code="E_METHOD_GAP")
        if ipv6 and ipv6_path != benchmark:
            raise CaseError("当前 IPv6 厂商基准仅覆盖 Ethernet II 单向基础报文",
                            code="E_METHOD_GAP")
        return benchmark
    if matrix_method is not None and not ipv6:
        raise CaseError(f"当前厂商矩阵无法覆盖 metric={metric!r}", code="E_METHOD_CONFLICT")
    if ipv6 and explicit not in {"vendor", "catalog"}:
        return ipv6_path or "discover"
    if (draft.fields.get("test_type") == FRAME_LOSS_CURVE
            and selected_method not in {None, FRAME_LOSS_CURVE}):
        raise CaseError("需求指定丢帧率曲线，与所选 test_type 冲突", code="E_METHOD_CONFLICT")
    if explicit not in {"vendor", "catalog"} and (
            rfc_method_gap(draft, answers) or scope_gap(draft, answers)):
        return "discover"
    versioned_protocols = _PROTOCOL_NAME.findall(raw)
    protocol_hits = [name for name in scope["protocols"] if name in _ADJACENCY_VERSION]
    unsupported_version = any(version and version != _ADJACENCY_VERSION[name]
                              for name, version in versioned_protocols)
    if explicit in {"bgp", "ospf"}:
        protocol = explicit
    elif len(protocol_hits) == 1 and (any(word in raw for word in _HLT_BGP)
                                     or selected_method or scope["metrics"]):
        protocol = protocol_hits[0]
    else:
        protocol = ""
    if explicit in {"catalog", "vendor"}:
        if explicit == "catalog" and any(scope.values()):
            items = [name for name, value in scope.items() if value]
            raise CaseError("目录方案尚无以下条件到具体调用的覆盖依据：" + "、".join(items),
                            code="E_METHOD_GAP")
        return explicit
    dhcp = "dhcpv4" in scope["protocols"] or _DHCP_NAME.search(raw)
    if explicit == "dhcpv4" or dhcp:
        if (explicit not in {None, "dhcpv4"} or method or protocol_hits
                or values.get("measurement") or values.get("metric") or _STRICT_RFC.search(raw)
                or _DHCP_UNSUPPORTED.search(raw)
                or scope.get("address_family", "ipv4") != "ipv4"):
            return "discover"
        return "dhcpv4" if (explicit or "dhcp_acquisition" in scope["metrics"]
                            or _DHCP_ACQUISITION.search(raw)) else "discover"
    if method == FRAME_LOSS_CURVE and not protocol_hits and not draft.toolkit_routes:
        if explicit == "traffic":
            raise CaseError("丢帧率曲线与固定流量配方冲突", code="E_METHOD_CONFLICT")
        return ""
    if protocol:
        if (unsupported_version or len(protocol_hits) > 1
                or protocol_hits and protocol not in protocol_hits
                or scope.get("address_family", "ipv4") != "ipv4"
                or _outside_adjacency(raw, values)):
            return "discover"
        measure = values.get("measurement")
        fixed = any(word in raw for word in _HLT_TRAFFIC)
        if measure not in {None, "traffic", "throughput"}:
            raise CaseError("measurement 仅支持 traffic 或 throughput")
        if (measure == "traffic" and (selected_method or "throughput" in scope["metrics"])
                or measure == "throughput" and selected_method not in {None, "rfc2544.throughput"}):
            raise CaseError("measurement 与显式 RFC test_type 冲突", code="E_METHOD_CONFLICT")
        if values.get("metric") not in {None, "throughput"} or (
                method and method != "rfc2544.throughput" and not (fixed or measure == "traffic")):
            return "discover"
        if measure or fixed or method or values.get("metric") == "throughput" or (
                "throughput" in scope["metrics"] or "traffic" in scope["metrics"]):
            if _outside_fixed_traffic(raw) or (
                    method not in {None, "rfc2544.frame_loss_rate", "rfc2544.throughput"}
                    or (method == "rfc2544.throughput" and "rfc2544" in raw
                        and not measure)):
                return "discover"
            return f"{protocol}_traffic"
        return protocol
    if explicit == "traffic":
        if (protocol_hits or draft.toolkit_routes or _outside_fixed_traffic(raw)
                or set(scope["metrics"]) - {"traffic", "qos", "frame_loss"}):
            return "discover"
        return "traffic"
    if draft.unsupported:
        return ""
    if selected_method or values.get("metric") or draft.fields.get("metric"):
        if method in {"rfc2544.throughput", "rfc2544.back_to_back"} and re.search(
                r"(?:允许|容许|allow).{0,24}(?:丢包|丢帧|loss).{0,30}(?:搜索|吞吐|search)",
                raw):
            raise CaseError("本方法的搜索试验必须零丢包，容损搜索需匹配其他方法",
                            code="E_METHOD_UNAVAILABLE")
        return ""
    if protocol_hits or draft.toolkit_routes or values.get("search_terms"):
        return "discover"
    if scope["metrics"] == ["traffic"] or any(word in raw for word in _HLT_TRAFFIC):
        if "throughput" in scope["metrics"]:
            return ""
        return "discover" if _outside_fixed_traffic(raw) else "traffic"
    if method or text_minimum is not None or ambiguous_metric:
        return ""
    if values.get("steps"):
        raise CaseError("目录步骤必须显式声明 recipe=catalog")
    return "discover"


def scope_gap(draft: Draft, answers: dict[str, Any] | None) -> str:
    """Explain a recognized requirement outside the selected method's coverage."""
    values = answers or {}
    scope = requirement_scope(draft.requirement, answers)
    protocols = set(scope["protocols"])
    metrics = set(scope["metrics"])
    if scope["constraints"]:
        return "现有方法尚未覆盖附加约束：" + "、".join(scope["constraints"])
    method = resolve_method(draft.fields.get("test_type"), scope, answers)
    if scope.get("address_family") == "ipv6":
        if _ipv6_route(draft, answers, scope, method):
            return ""
        return "当前 IPv6 高层配方仅覆盖无协议依赖的两端口单向基础流量及可执行厂商矩阵"
    if scope.get("address_family") not in {None, "ip", "ipv4", "l2"}:
        return f"现有配方未覆盖地址族 {scope['address_family']}"
    if scope.get("topology") not in {
            None, "two_port_unidirectional", "two_port_bidirectional", "single_port"}:
        return f"现有配方未覆盖拓扑 {scope['topology']}"
    if protocols - {"bgp", "ospf", "dhcpv4"} or len(protocols) > 1:
        return "现有方法未覆盖协议组合：" + "、".join(sorted(protocols))
    selected = values.get("test_type")
    if (metrics == {"throughput", "latency"} and not protocols and not values.get("recipe")
            and method == "rfc2544.latency"):
        return ("当前数据流测量需要两端口" if scope.get("topology") == "single_port" else "")
    if metrics & {"qos", "jitter"} and metrics != {"qos"}:
        return "现有方法未覆盖指标组合：" + "、".join(sorted(metrics))
    allowed = {"throughput", "latency", "frame_loss", "back_to_back", "mfr", "frmol",
               "dhcp_acquisition", "adjacency", "traffic", "qos"}
    if len(metrics) > 1 or metrics - allowed:
        return "现有方法未覆盖指标：" + "、".join(sorted(metrics))
    if metrics == {"qos"} and (selected or values.get("metric") or protocols):
        return "现有方法未覆盖所选方法与 QoS 的组合"
    known_metrics = {
        FRAME_LOSS_CURVE: "frame_loss", "rfc2544.frame_loss_rate": "frame_loss",
        "rfc2544.latency": "latency", "rfc2544.throughput": "throughput",
        "rfc2544.back_to_back": "back_to_back", "rfc2889.forwarding_rate": "mfr",
    }
    if method in known_metrics and metrics and (
            known_metrics[method] not in metrics
            and not (method == "rfc2889.forwarding_rate" and metrics == {"frmol"})
            and not (metrics == {"qos"} and not selected and not protocols)):
        return "所选方法无法覆盖指标：" + "、".join(sorted(metrics))
    if (protocols or values.get("recipe") in {"bgp", "ospf", "dhcpv4"}) and (
            scope.get("address_family", "ipv4") != "ipv4"):
        return "当前协议配方只覆盖 IPv4"
    if protocols & {"bgp", "ospf"} and metrics - {"adjacency", "traffic", "throughput"}:
        return "当前邻接配方未覆盖指标：" + "、".join(sorted(metrics))
    if protocols == {"dhcpv4"} and metrics - {"dhcp_acquisition"}:
        return "当前 DHCPv4 配方仅覆盖地址获取与释放"
    if scope.get("topology") == "single_port" and (
            metrics & {"throughput", "latency", "frame_loss", "traffic"} or selected
            or draft.fields.get("test_type")):
        return "当前数据流测量需要两端口"
    return ""


def _ipv6_route(draft: Draft, answers: dict[str, Any] | None, scope: dict[str, Any],
                method: str | None) -> str:
    values = {**draft.fields, **(answers or {})}
    raw = draft.requirement.lower()
    recipe = values.get("recipe")
    metrics = set(scope["metrics"])
    if (scope["protocols"] or scope["constraints"] or draft.unsupported or draft.toolkit_routes
            or scope.get("topology") not in {None, "two_port_unidirectional"}
            or values.get("direction") not in {None, "unidirectional"}
            or values.keys() & {"l4", "dscp", "vlan_id", "vlan_priority", "reverse_mac",
                                "ip_ttl", "capture_ports"}
            or _IPV6_UNSUPPORTED.search(raw) or _TRAFFIC_MARKING.search(raw)
            or _outside_fixed_traffic(raw)
            or _FULL_RFC.search(raw) or rfc_method_gap(draft, answers)):
        return ""
    if (method in {None, BENCHMARK_METHOD} and metrics <= {"throughput"}
            and recipe in {None, BENCHMARK_RECIPE}
            and (method == BENCHMARK_METHOD or recipe == BENCHMARK_RECIPE
                 or values.get("metric") == "throughput")):
        return BENCHMARK_RECIPE
    if (method in {None, BENCHMARK_METHODS[BENCHMARK_FRAME_LOSS]}
            and metrics <= {"frame_loss"} and recipe in {None, BENCHMARK_FRAME_LOSS}
            and not _STRICT_RFC.search(raw)
            and (method == BENCHMARK_METHODS[BENCHMARK_FRAME_LOSS]
                 or recipe == BENCHMARK_FRAME_LOSS)):
        return BENCHMARK_FRAME_LOSS
    if (method in {None, BENCHMARK_METHODS[BENCHMARK_LATENCY]}
            and metrics <= {"latency"} and recipe in {None, BENCHMARK_LATENCY}
            and not _LATENCY_STANDARD_PROCEDURE.search(raw)
            and (method == BENCHMARK_METHODS[BENCHMARK_LATENCY] or recipe == BENCHMARK_LATENCY)):
        return BENCHMARK_LATENCY
    fixed_traffic = (recipe == "traffic" or metrics == {"traffic"}
                     or any(word in raw for word in _HLT_TRAFFIC))
    if (method is None and metrics <= {"traffic"}
            and recipe in {None, "traffic"} and fixed_traffic):
        return "traffic"
    return ""


def validate_rfc_answers(answers: dict[str, Any] | None) -> None:
    """Reject answers that a method-card plan does not consume."""
    ignored = (answers or {}).keys() - set(ANSWER_KEYS) - {"requirements", "address_family"}
    if ignored:
        raise CaseError(f"当前方法卡未覆盖参数：{', '.join(sorted(ignored))}", code="E_METHOD_GAP")


_RFC_REFERENCE = re.compile(
    r"rfc[\s-]*(\d{3,5})(?!\d)(?:\s*(?:§\s*|section\s+|第\s*|(?=\d+\.\d))"
    r"(\d+(?:\.\d+)*)(?:\s*节)?)?", re.I)


def cited_rfc_gap(text: str, method: str | None) -> str:
    """Preserve explicitly named RFCs even when another keyword matches a working test."""
    supported_sections = {
        "2544": {"26.1": {"throughput"}, "26.2": {"latency"},
                 "26.3": {"frame_loss_curve", "frame_loss_rate"}, "26.4": {"back_to_back"}},
        "2889": {"5.1.4.2": {"forwarding_rate"}, "5.6": {"forwarding_rate"},
                 "5.7": {"address_caching_capacity"}, "5.8": {"address_learning_rate"}},
    }
    for number, section in _RFC_REFERENCE.findall(text):
        citation = f"RFC {number}" + (f" §{section}" if section else "")
        if (number not in supported_sections
                or (section and section not in supported_sections[number])):
            return f"待设计专用用例：当前方法尚未覆盖明确指定的 {citation}，需核对原文和仪表证据。"
        if method and method.startswith("rfc") and not method.startswith(f"rfc{number}."):
            return f"指定的 {citation} 与当前匹配的方法 {method} 不一致。"
        if (section and method and method.startswith(f"rfc{number}.")
                and method.split(".", 1)[1] not in supported_sections[number][section]):
            return f"指定的 {citation} 不涵盖所选方法 {method}。"
        if method != FRAME_LOSS_CURVE and _FULL_RFC.search(text):
            return f"当前方法仅覆盖单项测量，无法据此验证 {citation} 的完整范围。"
    return ""


def rfc_method_gap(draft: Draft, answers: dict[str, Any] | None) -> str:
    """Identify standard procedure requirements outside the engineering methods."""
    raw = draft.requirement.lower()
    scope = requirement_scope(draft.requirement, answers)
    method = resolve_method(draft.fields.get("test_type"), scope, answers)
    if gap := cited_rfc_gap(raw, method):
        return gap
    if method == FRAME_LOSS_CURVE and _FULL_RFC.search(raw):
        return "方法卡覆盖 RFC2544 §26.3 递减过程，未覆盖所要求的整套 RFC 条件"
    section = _RFC2544_SECTION.search(raw)
    if section:
        section_method = {"2": "rfc2544.latency", "4": "rfc2544.back_to_back"}.get(section[1])
        return _RFC_METHOD_GAPS.get(section_method, "")
    if not _STRICT_RFC.search(raw):
        return ""
    if not isinstance(method, str):
        return ""
    return _RFC_METHOD_GAPS.get(method, "")


def _outside_adjacency(raw: str, values: dict[str, Any]) -> bool:
    return (values.get("neighbor_count", 1) != 1
            or values.get("route_dependency", "adjacency") != "adjacency"
            or _ROUTE_BLOCK.search(raw) is not None
            or _ROUTE_MEASUREMENT.search(raw) is not None
            or _NEIGHBOR_SCALE.search(raw) is not None
            or any(word in raw for word in ("ipv6", "ospfv3", "ospf route")))


def _vendor_configuration(requirement: str, scope: dict[str, Any], definition: Any,
                          fields: dict[str, Any], params: Any) -> list[dict[str, Any]] | None:
    """Read the installed config steps and reject uncovered adjacency requirements."""
    raw = requirement.lower()
    if scope["constraints"]:
        raise CaseError("单对象高层配方未覆盖附加条件：" + "、".join(scope["constraints"]),
                        code="E_METHOD_GAP")
    if _ROUTE_MEASUREMENT.search(raw):
        raise CaseError("此类高层配方只测邻接状态，未覆盖路由学习或宣告测量",
                        code="E_METHOD_GAP")
    if _NEIGHBOR_SCALE.search(raw):
        raise CaseError("单对象高层配方未覆盖多邻居、收敛或震荡测量", code="E_METHOD_GAP")
    if re.search(r"\brfc\s*(?:2544|2889)\b", raw) or _FULL_RFC.search(raw):
        raise CaseError("单对象高层配方未覆盖指定 RFC 方法", code="E_METHOD_GAP")
    if re.search(r"抓包|流量|转发|\b(?:pcap|packet capture|traffic|forwarding)\b", raw):
        raise CaseError("单对象高层配方未覆盖抓包或数据流转发", code="E_METHOD_GAP")
    if not isinstance(definition, dict) or definition.get("kind") != "hlt":
        return None
    steps, name = definition.get("steps"), definition.get("name")
    if (not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name)
            or not isinstance(steps, list) or len(steps) < 4
            or not all(isinstance(step, dict) for step in steps)
            or steps[0].get("id") != "config"
            or [step.get("id") for step in steps[-3:]] != ["start", "stop", "state"]
            or not all(isinstance(step.get("id"), str)
                       and isinstance(step.get("parameters"), dict) for step in steps[:-3])):
        raise CaseError("缺少已安装高层配方的有效定义", code="E_HLT_RECIPE")
    if _ROUTE_BLOCK.search(raw) and not any(
            step.get("command") == "emulation_bgp_route_config" for step in steps[1:-3]):
        raise CaseError("当前高层配方未设置本地 BGP 路由块", code="E_METHOD_GAP")
    coverage = definition.get("coverage", {})
    command = steps[0].get("command")
    match = (re.fullmatch(r"emulation_([a-z][a-z0-9_]*)_config", command)
             if isinstance(command, str) else None)
    if not isinstance(coverage, dict) or not match:
        raise CaseError("已安装配方缺少可核对的单对象覆盖范围", code="E_METHOD_GAP")
    covered = {"protocols": [match[1]], "metrics": ["adjacency"], "topology": "single_port",
               "address_family": coverage.get("address_family")}
    gaps = [f"{key}={value}" for key, value in scope.items() if value
            and (any(item not in covered.get(key, ()) for item in value)
                 if isinstance(value, list) else value != covered.get(key))]
    if gaps:
        raise CaseError("当前已安装配方未覆盖：" + "、".join(gaps), code="E_METHOD_GAP")
    root = steps[0]
    attrs = root.get("attrs", {})
    attrs = attrs if isinstance(attrs, dict) else {}
    root_params = params.get("config") if len(steps) > 4 and isinstance(params, dict) else params
    root_params = root_params if isinstance(root_params, dict) else {}
    # Unlabelled IPv4 addresses in BGP text can be router or peer addresses.
    packet = {key: fields[key] for key in ("vlan_id", "src_mac", "dst_mac", "ip_ttl")
              if key in fields}
    packet.update(_ip_endpoints(requirement))
    if (vlan := _VLAN_RE.search(requirement)) and "vlan_id" not in packet:
        packet["vlan_id"] = int(vlan[1])
    markings = [("dscp" if keyword == "dscp" else "vlan_priority", int(number) if number else None)
                for keyword, number in _TRAFFIC_MARKING.findall(raw)]
    for key, wanted in [*packet.items(), *markings]:
        configured = root_params.get(key) if key in root["parameters"] else attrs.get(key)
        if wanted is None or type(configured) is not type(wanted) or configured != wanted:
            raise CaseError(f"当前已安装配方未覆盖报文条件 {key}={wanted}", code="E_METHOD_GAP")
    return steps[:-3]


def discovery_hlt_match(requirement: str, scope: dict[str, Any], answers: dict[str, Any],
                        definition: Any, fields: dict[str, Any]) -> bool:
    """Match a canonical recipe returned by the toolkit's named lookup."""
    raw = requirement.lower()
    if (cited_rfc_gap(raw, None) or not scope.get("protocols") or not (scope.get("metrics") or any(
            word in raw for word in _HLT_BGP if word != "hltapi"))
            or answers.get("recipe") not in (None, "vendor")
            or answers.keys() - _VENDOR_ANSWERS - {"search_terms"}):
        return False
    _, rx, _, _ = _parse_ports(requirement)
    rx = answers.get("rx_ports", rx)
    if not isinstance(rx, list) or rx:
        return False
    ports = answers.get("ports")
    if "ports" in answers and (not _ports(ports) or len(ports) != 1):
        return False
    try:
        steps = _vendor_configuration(requirement, scope, definition, fields,
                                      answers.get("vendor_params"))
    except CaseError:
        return False
    if not steps:
        return False
    coverage = definition.get("coverage", {})
    start, stop, state = definition["steps"][-3:]
    return (type(definition.get("revision")) is int and definition["revision"] > 0
            and isinstance(definition.get("source"), str) and bool(definition["source"].strip())
            and all(isinstance(step.get("attrs"), dict) and step.get("handle_field")
                    for step in steps)
            and all(step.get("command") and isinstance(step.get("attrs"), dict)
                    for step in (start, stop))
            and bool(state.get("object_type") and state.get("field"))
            and coverage.get("protocols") == scope["protocols"]
            and coverage.get("metrics") == ["adjacency"]
            and coverage.get("topology") == "single_port")


def _outside_fixed_traffic(raw: str) -> bool:
    return any(word in raw for word in ("调度", "队列", "queue", "拥塞", "congestion"))


def _ref(step: str, *keys: str | int) -> dict[str, list]:
    return {"ref": [step, *keys]}


def _step(name: str, tool: str, **args: Any) -> dict[str, Any]:
    return {"id": name, "tool": tool, "args": args}


def _hlt(name: str, operation: str, **params: Any) -> dict[str, Any]:
    return _step(name, "stc_hlt_action", action=operation, params=params)


def _wait(step: dict[str, Any], path: list, equals: Any, seconds: float) -> dict[str, Any]:
    return {**step, "until": {"path": path, "equals": equals, "timeout_sec": seconds}}


def _valid_number(value: Any, low: float, high: float) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and low <= value <= high)


def _ports(value: Any) -> bool:
    return (isinstance(value, list) and 1 <= len(value) <= 16
            and all(isinstance(port, str) and _PORT.fullmatch(port) for port in value)
            and len(value) == len(set(value)))


def _question(field: str, label: str, example: str) -> Question:
    return Question(field, label, "生成可执行的用例", example)


def generic_plan(draft: Draft, answers: dict[str, Any] | None,
                 recipe: str) -> tuple[dict[str, Any] | None, list[Question]]:
    """Resolve normalized route inputs, gather missing fields, and compile exact calls."""
    if recipe == "discover":
        return None, []
    if recipe == VLAN_RECIPE:
        return vlan_plan(draft, answers or {})
    if recipe == MAC_LEARNING_CLARIFICATION:
        return None, [Question(
            "metric", "要验证学到指定 MAC 后只向目标口转发，还是测地址表容量或 MAC 学习速率？",
            "容量按可学习并保留的地址数衡量，学习速率按每秒成功学习的地址数衡量。",
            "", (MAC_LEARNING_FUNCTION, CACHING_METRIC, LEARNING_METRIC))]
    if recipe == "forwarding_metric":
        return None, [Question(
            "metric", "要测指定负载点的全互联转发率曲线，还是某一项标准指标？",
            "可执行工程曲线并报告各帧长/试次的聚合样本峰值。全互联的零丢帧吞吐、"
            "FRMOL 和 MFR 尚缺对应试验方法。",
            FORWARDING_METRIC, (FORWARDING_METRIC, "throughput", "frmol", "mfr"))]
    values = {**draft.fields, **(answers or {})}
    scope = requirement_scope(draft.requirement, answers)
    text_minimum = throughput_minimum(draft, answers)
    if text_minimum is not None:
        if recipe != BENCHMARK_RECIPE:
            raise CaseError("所选配方缺少验证实际吞吐线速百分比的测量，无法判断给出的最低门槛",
                            code="E_METHOD_GAP")
        limits = {**draft.fields["acceptance"], **(answers or {}).get("acceptance", {})}
        limits.pop("throughput_min_pct")
        limits["throughput_rate_pct_min"] = text_minimum
        values["acceptance"] = limits
    if recipe == FORWARDING_RECIPE:
        unconsumed = ((answers or {}).keys() - FORWARDING_ANSWERS) | (
            draft.fields.keys() & {"vlan_id", "src_mac", "dst_mac", "src_ip", "dst_ip",
                                   "ip_ttl", "capture_ports", "mol_fps", "mfr_step_fps"})
        if unconsumed:
            raise CaseError("全互联配方未覆盖参数：" + "、".join(sorted(unconsumed)),
                            code="E_METHOD_GAP")
        if values.get("direction") not in {None, "bidirectional"}:
            raise CaseError("全互联覆盖所有有向端口对", code="E_METHOD_GAP")
        supplied_limits = (answers or {}).get("acceptance", {})
        if not isinstance(supplied_limits, dict):
            raise CaseError("acceptance 必须是对象", code="E_INPUT_INVALID")
        parsed_limits = draft.fields.get("acceptance", {})
        if _ZERO_LOSS_REQUIREMENT.search(draft.requirement):
            if parsed_limits.get("loss_pct_max", 0) != 0:
                raise CaseError("零丢包要求与文本中的丢帧上限不一致", code="E_METHOD_CONFLICT")
            parsed_limits = {**parsed_limits, "loss_pct_max": 0}
        if any(parsed_limits[key] != supplied_limits[key]
               for key in parsed_limits.keys() & supplied_limits.keys()):
            raise CaseError("需求与补答的同一产品门槛不一致", code="E_METHOD_CONFLICT")
        values["acceptance"] = {**parsed_limits, **supplied_limits}
        compiled, questions = forwarding_plan(
            values, answers or {}, draft.requirement, _valid_number)
        if compiled is not None:
            _validate(compiled)
        return compiled, questions
    if recipe in {CACHING_RECIPE, LEARNING_RECIPE}:
        learning = recipe == LEARNING_RECIPE
        allowed = (LEARNING_ANSWERS if learning else CACHING_ANSWERS) | {
            "recipe", "requirements", "chassis", "notes", "topology", "address_family"}
        unconsumed = ((answers or {}).keys() - allowed) | (
            draft.fields.keys() & {"vlan_id", "src_mac", "dst_mac", "src_ip", "dst_ip",
                                   "ip_ttl", "capture_ports", "direction", "rate_key",
                                   "rate_min", "rate_max"})
        parse_roles = learning_rate_text_fields if learning else caching_text_fields
        parsed, rest = parse_roles(draft.requirement)
        if learning:
            rest = _LEARNING_PRODUCT_RATE.sub("", rest)
            supplied = (answers or {}).keys() & {"frame_sizes", "frame_size"}
            if "frame_sizes" not in supplied:
                values.pop("frame_sizes", None)
            if not supplied:
                observed_frames = sorted({int(size) for expression in (_FRAME_UNIT_RE, _FRAME_RE)
                                          for size in expression.findall(rest)})
                if observed_frames:
                    values["frame_sizes"] = observed_frames
        if _parse_rate(rest) is not None:
            unconsumed.add("独立验证流负载")
        if _parse_duration(rest) is not None:
            unconsumed.add("duration_sec")
        if any(_parse_ports(rest)[:2]):
            unconsumed.add("未关联角色的端口")
        if unconsumed:
            raise CaseError("地址基准配方未覆盖参数：" + "、".join(sorted(unconsumed)),
                            code="E_METHOD_GAP")
        compile_roles = learning_rate_plan if learning else caching_plan
        compiled, questions = compile_roles({**parsed, **values}, draft.requirement)
        if compiled is not None:
            _validate(compiled)
        return compiled, questions
    if "topology" in scope:
        values["topology"] = scope["topology"]
    if "address_family" in scope:
        values["address_family"] = scope["address_family"]
    if ("ports" not in values and values.get("tx_port")
            and isinstance(values.get("rx_ports", []), list)):
        values["ports"] = [values["tx_port"], *values.get("rx_ports", [])]
    questions: list[Question] = []
    protocol = recipe.split("_", 1)[0] if recipe.startswith(("bgp", "ospf")) else ""
    combined = recipe.endswith("_traffic")
    benchmark = recipe in BENCHMARK_METHODS
    matrix = benchmark and recipe != BENCHMARK_RECIPE
    has_traffic = recipe == "traffic" or combined or benchmark
    measurement = "traffic"
    if combined:
        measurement = values.get("measurement") or (
            "throughput" if (values.get("test_type") == "rfc2544.throughput"
                             or values.get("metric") == "throughput"
                             or "throughput" in scope["metrics"]) else "traffic")
        if (answers or {}).get("test_type") == "rfc2544.throughput":
            measurement = "throughput"
    allowed_answers = set(_COMMON_ANSWERS)
    if protocol:
        allowed_answers.update(_ADJACENCY_ANSWERS | {protocol, "topology"})
    if has_traffic:
        allowed_answers.update(_TRAFFIC_ANSWERS | {"address_family"})
    if combined:
        allowed_answers.update({"protocol_port", "measurement", "test_type", "metric"})
    if measurement == "throughput":
        allowed_answers.update(_SEARCH_ANSWERS)
    if benchmark:
        allowed_answers.update(_MATRIX_ANSWERS if matrix else
                               BENCHMARK_ANSWERS | {"loss_threshold_pct"})
        allowed_answers.difference_update({"rate_pps", "rate_percent", "reverse_mac"})
    if recipe == BENCHMARK_LATENCY:
        allowed_answers.add("latency_type")
    if recipe == "dhcpv4":
        allowed_answers.update(_DHCP_ANSWERS)
    if recipe == "vendor":
        allowed_answers.update(_VENDOR_ANSWERS)
    if recipe == "catalog":
        allowed_answers.update(CATALOG_ANSWER_KEYS)
    unconsumed = (answers or {}).keys() - allowed_answers
    if unconsumed:
        raise CaseError(f"当前 {recipe} 配方未覆盖参数：{', '.join(sorted(unconsumed))}",
                        code="E_METHOD_GAP")
    if scope.get("topology") and not has_traffic and scope["topology"] != "single_port":
        raise CaseError("当前配方只使用一个仪表端口", code="E_METHOD_GAP")
    if "ports" in (answers or {}) and {"tx_port", "rx_ports"} & (answers or {}).keys():
        rx_ports = values.get("rx_ports", [])
        if not isinstance(rx_ports, list) or values["ports"] != [values.get("tx_port"), *rx_ports]:
            raise CaseError("ports 与 tx_port/rx_ports 不一致", code="E_INPUT_INVALID")
    chassis = values.get("chassis")
    if chassis is not None and (not isinstance(chassis, str) or not chassis.strip()):
        raise CaseError("chassis 必须为非空设备地址", code="E_INPUT_INVALID")
    if not isinstance(chassis, str) or not chassis.strip():
        questions.append(_question("chassis", "使用哪台 TestCenter 机箱？", "192.0.2.10"))
    ports = values.get("ports")
    if ports is not None and not _ports(ports):
        raise CaseError("ports 必须为互不重复的 slot/port/index 字符串数组",
                        code="E_INPUT_INVALID")
    if recipe == "dhcpv4" and (not _ports(ports) or len(ports) != 1):
        if ports is not None:
            raise CaseError("DHCPv4 配方只覆盖一个仪表端口", code="E_METHOD_GAP")
        questions.append(_question("ports", "使用哪个客户端仪表端口接入 DUT DHCPv4 服务？",
                                   '["1/1/1"]'))
    elif not _ports(ports) or (has_traffic and len(ports) != 2):
        if ports is not None:
            raise CaseError("当前 HLT 流量配方覆盖两端口", code="E_METHOD_GAP")
        questions.append(_question("ports", "本次测试使用哪些仪表端口？",
                                   '["1/1/1","1/1/2"]'))
    if protocol and not combined and (
            {"acceptance", "max_loss_pct", "min_throughput_pct"} & values.keys()):
        raise CaseError("单邻居配方仅验证建立/停止状态；未覆盖给出的数值验收",
                        code="E_METHOD_GAP")
    settings: dict[str, Any] = {}
    minimum = None
    loss_ceiling = None
    latency_ceilings = {}
    if has_traffic:
        questions.extend(address_family_questions(scope, values))
        ip_forwarding = IP_FORWARDING.search(draft.requirement.lower()) is not None
        if scope.get("address_family") == "ipv6":
            if _ipv6_route(
                    draft, answers, scope,
                    resolve_method(draft.fields.get("test_type"), scope, answers)) != recipe:
                raise CaseError("当前配方未覆盖给出的 IPv6 地址族和报文组合", code="E_METHOD_GAP")
            for field in ("src_ip", "dst_ip"):
                value = values.get(field)
                if value is not None:
                    address = _as_ipv6(value)
                    if address is None or address.scope_id is not None:
                        raise CaseError(f"{field} 必须是无接口区号的 IPv6 地址",
                                        code="E_INPUT_INVALID")
                    if (address.is_multicast or address.is_unspecified or address.is_loopback
                            or address.ipv4_mapped is not None):
                        raise CaseError(f"{field} 需要指定单播 IPv6 地址", code="E_METHOD_GAP")
                    values[field] = str(address)
        directions = {"two_port_unidirectional": "unidirectional",
                      "two_port_bidirectional": "bidirectional"}
        topology = values.get("topology")
        direction = values.get("direction")
        if topology is not None and topology not in directions:
            raise CaseError("当前 HLT 流量配方使用两端口拓扑", code="E_METHOD_GAP")
        if topology and direction and direction != directions[topology]:
            raise CaseError("topology 与 direction 冲突", code="E_METHOD_CONFLICT")
        values["direction"] = direction or directions.get(topology, "unidirectional")
        if values["direction"] not in {"unidirectional", "bidirectional"}:
            raise CaseError("当前流量配方仅支持单向或双向端口配对", code="E_METHOD_GAP")
        raw_lower = draft.requirement.lower()
        threshold = _LOSS_MAX_RE.search(raw_lower)
        generic_acceptance = values.get("acceptance", {})
        if generic_acceptance is None:
            generic_acceptance = {}
        allowed_acceptance = {"loss_pct_max", "max_loss_pct"}
        if measurement == "throughput" or recipe == BENCHMARK_RECIPE:
            allowed_acceptance.add("throughput_rate_pct_min")
        if recipe == BENCHMARK_LATENCY:
            allowed_acceptance.update(_LATENCY_CEILINGS)
        if not isinstance(generic_acceptance, dict) or set(generic_acceptance) - allowed_acceptance:
            raise CaseError("当前 HLT 流量配方仅支持显式 max_loss_pct，其他验收条件需能力查找",
                            code="E_METHOD_GAP")
        if "max_loss_pct" not in values:
            if generic_acceptance.keys() & {"loss_pct_max", "max_loss_pct"}:
                values["max_loss_pct"] = generic_acceptance.get(
                    "max_loss_pct", generic_acceptance.get("loss_pct_max"))
            elif threshold:
                values["max_loss_pct"] = float(threshold.group(1))
            elif _ZERO_LOSS_REQUIREMENT.search(raw_lower):
                values["max_loss_pct"] = 0.0
            elif _LOSS_STRICT_RE.search(raw_lower):
                questions.append(_question("max_loss_pct", "当前配方判据为小于等于，需要明确上限。",
                                           "0.01"))
        explicit_answers = answers or {}
        if ("rate_pps" not in values and "rate_percent" not in values
                and measurement == "traffic" and not benchmark):
            if (explicit_answers.get("rate_key") in {"rate_pct", "rate_fps"}
                    and explicit_answers.get("rate_min") == explicit_answers.get("rate_max")
                    and explicit_answers.get("rate_min") is not None):
                key = {"rate_pct": "rate_percent", "rate_fps": "rate_pps"}[values["rate_key"]]
                values[key] = values["rate_min"]
            rate = _parse_rate(draft.requirement)
            if ((rate and rate[0] == "rate_l2_bps")
                    or explicit_answers.get("rate_key") == "rate_l2_bps"):
                raise CaseError("此 HLT 配方尚未覆盖显式 bps 负载", code="E_METHOD_GAP")
            if (rate is not None and rate[0] in {"rate_fps", "rate_pct"}
                    and not {"rate_pps", "rate_percent"} & values.keys()):
                key = "rate_pps" if rate[0] == "rate_fps" else "rate_percent"
                values[key] = rate[1]
        duration = values.get("duration_sec")
        if duration is None:
            prompt = "每个负载点发流多少秒？" if benchmark else "固定流量持续多久？"
            questions.append(_question("duration_sec", prompt, "60" if benchmark else "10"))
        elif not _valid_number(duration, 1, 86400):
            raise CaseError("duration_sec 必须在 1..86400 秒", code="E_INPUT_INVALID")
        elif duration > HLT_DURATION_MAX or not float(duration).is_integer():
            raise CaseError("此 HLT 配方只覆盖 1..3600 整数秒", code="E_METHOD_GAP")
        if benchmark:
            if values["direction"] != "unidirectional":
                raise CaseError("厂商基准只覆盖两端口单向流", code="E_METHOD_GAP")
            if ("capture_ports" in values or "ip_ttl" in values
                    or (not matrix and re.search(r"(?:允许|容许|allow).{0,24}(?:丢包|丢帧|loss)"
                                 r".{0,30}(?:搜索|吞吐|search)", raw_lower))):
                raise CaseError("厂商基准未覆盖本次附加采集、报头或容损搜索要求",
                                code="E_METHOD_GAP")
            if matrix:
                loads_from_text, multi_load = matrix_load_text(raw_lower)
                explicit_loads = "load_points_pct" in explicit_answers
                if explicit_loads or multi_load:
                    for bound in ("rate_min", "rate_max"):
                        if bound not in explicit_answers:
                            values.pop(bound, None)
                    if not explicit_loads:
                        values["load_points_pct"] = loads_from_text
                elif not values.keys() & {"rate_min", "rate_max"}:
                    parsed_load = _parse_rate(draft.requirement)
                    if parsed_load is not None:
                        values["rate_key"], values["rate_min"] = parsed_load
            if "max_loss_pct" in values:
                loss_ceiling = values["max_loss_pct"]
                if not _valid_number(loss_ceiling, 0, 100):
                    raise CaseError("max_loss_pct 必须在 0..100 内", code="E_INPUT_INVALID")
                if any(generic_acceptance[key] != loss_ceiling
                       for key in generic_acceptance.keys() & {"loss_pct_max", "max_loss_pct"}):
                    raise CaseError("给出的丢帧上限互相冲突", code="E_METHOD_CONFLICT")
            nested_min = generic_acceptance.get("throughput_rate_pct_min")
            minimum = values.get("min_throughput_pct", nested_min)
            if ({"min_throughput_pct"} & values.keys() or
                    "throughput_rate_pct_min" in generic_acceptance):
                if not _valid_number(minimum, 0, 100):
                    raise CaseError("吞吐产品门槛必须在 0..100 内", code="E_INPUT_INVALID")
                if ("throughput_rate_pct_min" in generic_acceptance and nested_min != minimum):
                    raise CaseError("给出的吞吐门槛互相冲突", code="E_METHOD_CONFLICT")
            for key in _LATENCY_CEILINGS & generic_acceptance.keys():
                value = generic_acceptance[key]
                if not _valid_number(value, 0, 1e30):
                    raise CaseError(f"{key} 需要有限且非负的微秒值", code="E_INPUT_INVALID")
                latency_ceilings[key] = value
            settings, missing = (matrix_settings(recipe, values, _valid_number) if matrix else
                                 benchmark_settings(values, _valid_number))
            questions.extend(missing)
            if settings:
                values["rate_percent"] = (
                    settings["LoadList"][0] if matrix else settings["RateInitial"])
        elif measurement == "throughput":
            if "throughput_rate_pct_min" in generic_acceptance:
                values.setdefault(
                    "min_throughput_pct", generic_acceptance["throughput_rate_pct_min"])
            for key in ("rate_min", "rate_max"):
                if values.get(key) is None:
                    questions.append(_question(key, "给出搜索负载百分比边界。", "1 或 100"))
                elif not _valid_number(values[key], 0.000001, 100):
                    raise CaseError(f"{key} 必须为 0..100 内的正数", code="E_INPUT_INVALID")
            if values.get("rate_key", "rate_pct") != "rate_pct" or (
                    {"rate_pps", "rate_percent"} & values.keys()):
                raise CaseError("邻居保持吞吐搜索仅支持百分比范围，不能同时指定固定速率")
            if not questions:
                if values["rate_min"] >= values["rate_max"]:
                    raise CaseError("吞吐搜索下界必须小于上界")
                values["rate_percent"] = values["rate_max"]
        elif "min_throughput_pct" in values:
            raise CaseError("固定流量不能评价吞吐搜索验收条件", code="E_METHOD_CONFLICT")
        else:
            for key, low, high in (("rate_pps", 1, 1e12), ("rate_percent", 0.000001, 100)):
                if key in values and not _valid_number(values[key], low, high):
                    raise CaseError(f"{key} 必须在 {low:g}..{high:g}", code="E_INPUT_INVALID")
            if not {"rate_pps", "rate_percent"} & values.keys():
                questions.append(_question("rate_pps", "每个发送端口的速率？可用 rate_percent。",
                                           "1000"))
        for marking in _TRAFFIC_MARKING.finditer(raw_lower):
            keyword, number = marking.groups()
            if number is not None:
                values.setdefault("dscp" if keyword == "dscp" else "vlan_priority", int(number))
        frames = values.get("frame_sizes")
        if frames is not None:
            if (not isinstance(frames, list) or not frames
                    or any(type(size) is not int or not 64 <= size <= 9216 for size in frames)):
                raise CaseError("frame_sizes 必须是 64..9216 整数帧长数组", code="E_INPUT_INVALID")
            if not benchmark and len(frames) != 1:
                raise CaseError("此 HLT 配方只覆盖一个固定帧长", code="E_METHOD_GAP")
            if benchmark and len(set(frames)) != len(frames):
                raise CaseError("帧长矩阵不能重复", code="E_INPUT_INVALID")
            if "frame_size" in values and frames != [values["frame_size"]]:
                raise CaseError("frame_size 与 frame_sizes 不一致", code="E_INPUT_INVALID")
            values["frame_size"] = frames[0]
        frame = values.get("frame_size")
        if frame is None:
            if benchmark:
                questions.append(_question(
                    "frame_sizes", "测哪些帧长（字节）？", "[64, 128, 1518]"))
            else:
                questions.append(_question("frame_size", "使用多大的固定帧长（字节）？", "128"))
        elif type(frame) is not int or not 64 <= frame <= 9216:
            raise CaseError("frame_size 必须为 64..9216 的整数", code="E_INPUT_INVALID")
        if benchmark and frame is not None and frames is None:
            values["frame_sizes"] = [frame]
        for field in ("src_mac", "dst_mac"):
            val = values.get(field)
            if val is None:
                prompt = ("入方向 DUT 网关的单播 MAC 是什么？"
                          if field == "dst_mac" and ip_forwarding
                          else f"{field} 使用哪个 MAC？")
                questions.append(_question(field, prompt, "02:00:00:00:00:01"))
            elif not isinstance(val, str) or not _MAC.fullmatch(val):
                raise CaseError(f"{field} 必须是有效 MAC", code="E_INPUT_INVALID")
            elif (scope.get("address_family") == "ipv6" or ip_forwarding) and int(val[:2], 16) & 1:
                raise CaseError(f"{field} 需要指定单播 MAC", code="E_METHOD_GAP")
    if protocol:
        bgp_fields = {"local_ip_addr", "remote_ip_addr", "next_hop_ip", "local_as",
                    "remote_as", "local_router_id", "netmask"}
        ospf_fields = {"intf_ip_addr", "router_id", "gateway_ip_addr", "intf_prefix_length",
                       "area_id", "network_type", "mac_address_start"}
        required = bgp_fields if protocol == "bgp" else ospf_fields
        params = values.get(protocol)
        if params is not None and not isinstance(params, dict):
            raise CaseError(f"{protocol} 必须是 JSON 对象", code="E_INPUT_INVALID")
        if isinstance(params, dict) and (params.keys() - required):
            unknown = ", ".join(sorted(params.keys() - required))
            raise CaseError(f"当前 {protocol} 配方未覆盖参数：{unknown}", code="E_METHOD_GAP")
        if not isinstance(params, dict) or not required <= params.keys():
            missing = required - params.keys() if isinstance(params, dict) else required
            questions.append(_question(protocol, f"请给出 {protocol.upper()} 建邻参数，缺少 "
                                       + ", ".join(sorted(missing)), "按字段提供 JSON 对象"))
        if combined:
            if not isinstance(values.get("protocol_port"), str) or (
                    _ports(ports) and values["protocol_port"] not in ports):
                questions.append(_question("protocol_port", "哪一个测试端口建立并保持邻居？",
                                           "1/1/1"))
            if values.get("direction") == "bidirectional":
                raise CaseError("组合配方只接受单向数据流", code="E_METHOD_GAP")
            if not {"src_ip", "dst_ip"} <= (answers or {}).keys() and any(
                    key in draft.fields for key in ("src_ip", "dst_ip")):
                for key in ("src_ip", "dst_ip"):
                    if key not in (answers or {}):
                        questions.append(_question(
                            key, "单独标明数据流的 IPv4 地址或 null（纯二层）。", "198.51.100.10"))

        elif _ports(ports) and len(ports) != 1:
            raise CaseError("单邻居配方只覆盖一个仪表端口", code="E_METHOD_GAP")
    if recipe == "catalog":
        if not isinstance(values.get("steps"), list) or not values["steps"]:
            questions.append(_question(
                "steps", "需要一个具体目录操作计划。先按检索结果选择对象、结果及清理动作。",
                '{"id":"read","tool":"stc_api_get","args":{"handle":{"ref":["port_1","handle"]},'
                '"attrs":["Location"]}}',
            ))
    if recipe == "vendor":
        # Full definition returned by read-only discovery; toolkit revalidates
        # against the installed file and site evidence before connecting.
        definition = values.get("vendor_recipe")
        params = values.get("vendor_params", {})
        config_steps = _vendor_configuration(draft.requirement, scope, definition,
                                             draft.fields, params)
        if config_steps is None:
            questions.append(_question("vendor_recipe", "使用能力查找返回的已安装 HLT 配方。",
                                       "knowledge.recipes 中的完整配方"))
        else:
            staged = len(config_steps) > 1
            required = ({step["id"]: step["parameters"] for step in config_steps}
                        if staged else config_steps[0]["parameters"])
            missing = not isinstance(params, dict) or not required.keys() <= params.keys()
            if not missing and staged:
                missing = any(not isinstance(params[key], dict)
                              or not fields.keys() <= params[key].keys()
                              for key, fields in required.items())
            if missing:
                questions.append(_question("vendor_params", "按配方补齐 HLT 参数。",
                                           str(required)))
        if _ports(ports) and len(ports) != 1:
            raise CaseError("此高层配方只覆盖一个测试端口", code="E_METHOD_GAP")
    if recipe == "catalog" and not values.get("catalog_reason"):
        questions.append(_question("catalog_reason", "记录标准方法与厂商高层接口不能覆盖的部分。",
                                   "目标专有报文字段只可经目录对象设置"))
    if recipe == "dhcpv4":
        questions.extend(_dhcp_questions(draft.requirement, values))
    if questions:
        return None, questions
    if recipe == "traffic":
        compiled = _traffic(values)
    elif benchmark:
        compiled = benchmark_plan(recipe, values, _traffic_options(values), settings,
                                  minimum=minimum, loss_ceiling=loss_ceiling,
                                  latency_ceilings=latency_ceilings)
    elif combined:
        compiled = _combined(values, protocol, measurement)
    elif protocol:
        compiled = _protocol(values, protocol)
    elif recipe == "dhcpv4":
        compiled = _dhcp(values)
    elif recipe == "vendor":
        definition = values["vendor_recipe"]
        params = values.get("vendor_params", {})
        config_steps = definition["steps"][:-3]
        compiled = _protocol({**values, "vendor": params}, "vendor",
                             config_steps=config_steps if len(config_steps) > 1 else None)
        if len(config_steps) > 1:
            compiled["vendor_params"] = params
        compiled["recipe_definition"] = definition
        compiled["reason"] = str(definition.get("summary") or definition["name"])
        recipe = f"vendor:{definition['name']}"
    else:
        compiled = _catalog(values)
    compiled.update({"recipe": recipe, "chassis": chassis.strip(), "ports": ports})
    _validate(compiled)
    return compiled, []


def _traffic_options(values: dict[str, Any]) -> dict[str, Any]:
    """Build the HLT packet header and stream load used by both traffic recipes."""
    unit = set(values).intersection({"rate_pps", "rate_percent"})
    if len(unit) != 1:
        raise CaseError("请选择 rate_pps 或 rate_percent 中的一个，表示每发送端口的速率")
    rate = unit.pop()
    if rate == "rate_pps" and not float(values[rate]).is_integer():
        raise CaseError("HLTAPI PPS 负载必须是正整数")
    for field, low, high in (("vlan_id", 1, 4094), ("vlan_priority", 0, 7), ("dscp", 0, 63)):
        if field in values and (type(values[field]) is not int or not low <= values[field] <= high):
            raise CaseError(f"{field} 必须在 {low}..{high} 范围内")
    if "vlan_priority" in values and "vlan_id" not in values:
        raise CaseError("802.1p PCP 需要指定 VLAN ID")
    if "max_loss_pct" in values and not _valid_number(values["max_loss_pct"], 0, 100):
        raise CaseError("max_loss_pct 必须在 0..100 范围内")
    options = {
        "l2_encap": "ethernet_ii_vlan" if values.get("vlan_id") else "ethernet_ii",
        "mac_src": values["src_mac"], "mac_dst": values["dst_mac"],
        "frame_size": values["frame_size"], rate: values[rate], "l3_protocol": "none",
    }
    for source, target in (("vlan_id", "vlan_id"), ("vlan_priority", "vlan_user_priority"),
                           ("dscp", "ip_dscp")):
        if source in values:
            options[target] = values[source]
    if values.get("address_family") == "ipv6":
        options.update(l3_protocol="ipv6", ipv6_src_addr=values["src_ip"],
                       ipv6_dst_addr=values["dst_ip"], ipv6_src_mode="fixed",
                       ipv6_dst_mode="fixed")
        return options
    ip_src = _validate_ipv4(values.get("src_ip"), "src_ip")
    ip_dst = _validate_ipv4(values.get("dst_ip"), "dst_ip")
    if ip_src and ip_dst:
        options.update(l3_protocol="ipv4", ip_src_addr=ip_src, ip_dst_addr=ip_dst)
    elif ip_src or ip_dst or "l4" in values or "dscp" in values:
        raise CaseError("IP、DSCP 或 TCP/UDP 流量需要明确 IPv4 源地址与目的地址")
    l4 = values.get("l4")
    if l4 is not None:
        if not isinstance(l4, dict) or l4.get("protocol") not in {"tcp", "udp"}:
            raise CaseError("l4 必须给出 protocol=tcp/udp、src_port、dst_port")
        if l4.keys() - {"protocol", "src_port", "dst_port"}:
            raise CaseError("当前 HLT 流量未覆盖提供的附加 TCP/UDP 字段",
                            code="E_METHOD_GAP")
        protocol = l4["protocol"]
        if not all(type(l4.get(p)) is int and 1 <= l4[p] <= 65535
                   for p in ("src_port", "dst_port")):
            raise CaseError("TCP/UDP 源端口与目的端口必须是 1..65535 的整数")
        options.update({"l4_protocol": protocol, f"{protocol}_src_port": l4["src_port"],
                        f"{protocol}_dst_port": l4["dst_port"]})
    return options


def _traffic(values: dict[str, Any]) -> dict[str, Any]:
    tx, rx = values["ports"]
    options = _traffic_options(values)
    ip_src, ip_dst = options.get("ip_src_addr"), options.get("ip_dst_addr")
    l4 = values.get("l4")
    flows = {"stream_1": (tx, rx, options)}
    if values.get("direction") == "bidirectional":
        if (values["src_mac"] == values["dst_mac"]
                or any(int(values[key][:2], 16) & 1 for key in ("src_mac", "dst_mac"))):
            raise CaseError("固定双向需要两个独立单播 MAC，并用 reverse_mac 给出三层反向路径")
        reverse = {**options, "mac_src": options["mac_dst"], "mac_dst": options["mac_src"]}
        if ip_src:
            reverse_mac = values.get("reverse_mac")
            if (not isinstance(reverse_mac, list) or len(reverse_mac) != 2
                    or not all(isinstance(mac, str) and _MAC.fullmatch(mac)
                               and not int(mac[:2], 16) & 1 for mac in reverse_mac)):
                raise CaseError("三层双向固定流量需要 reverse_mac=[源MAC, 目的MAC]")
            reverse.update(ip_src_addr=ip_dst, ip_dst_addr=ip_src,
                           mac_src=reverse_mac[0], mac_dst=reverse_mac[1])
        if l4 is not None:
            protocol = l4["protocol"]
            reverse.update({f"{protocol}_src_port": l4["dst_port"],
                            f"{protocol}_dst_port": l4["src_port"]})
        flows["stream_2"] = (rx, tx, reverse)
    for key in ("ip_ttl", "capture_ports"):
        if key in values:
            raise CaseError(f"当前固定流量配方未覆盖 {key}", code="E_METHOD_GAP")
    duration = values["duration_sec"]
    stop = [
        _hlt("stop", "traffic_control", action="stop"),
        _wait(_hlt("stopped", "traffic_state"), ["state"], "STOPPED", 10),
    ]
    # The stop steps also run on cancellation or error after traffic may have started.
    return {
        "steps": [
            *(_hlt(name, "traffic_config", tx=source, rx=destination, attrs=attrs)
              for name, (source, destination, attrs) in flows.items()),
            _hlt("start", "traffic_control", action="run", duration=int(duration)),
            _wait(_hlt("running", "traffic_state"), ["state"], "RUNNING", 10),
            _step("measure", "delay", seconds=duration),
            *stop,
            *(_hlt(f"{name}_result", "traffic_stats", tx=source, rx=destination,
                   stream=_ref(name, "stream"))
              for name, (source, destination, _) in flows.items()),
        ],
        "starts": ["start"], "stop": stop, "stop_checks": {"start": ["stopped"]},
        "stop_targets": {step["id"]: ["start"] for step in stop}, "cleanup": [],
        "result_ids": [f"{name}_result" for name in flows],
        "criteria": [{"ref": [f"{name}_result", "loss_pct"], "max": values["max_loss_pct"]}
                     for name in flows] if "max_loss_pct" in values else [],
    }


def _protocol(values: dict[str, Any], recipe: str, *,
              config_steps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    port = values["ports"][0]
    readiness = values.get("ready_timeout_sec", 60)
    stop = [
        _hlt("stop", "protocol_control", action="stop"),
        _wait(_hlt("stopped", "protocol_state", port=port), ["stopped"], True, 20),
    ]
    ready = _wait(_hlt("established", "protocol_state", port=port), ["ready"], True, readiness)
    if config_steps:
        configure = [_hlt("configure" if index == 0 else f"configure_{step['id']}",
                          "vendor_config", port=port, step_id=step["id"])
                     for index, step in enumerate(config_steps)]
    else:
        configure = [_hlt("configure", "protocol_config", port=port, attrs=values[recipe])]
    return {
        "steps": [
            *configure,
            _hlt("start", "protocol_control", action="start"), ready, *stop,
        ],
        "starts": ["configure", "start"], "stop": stop,
        "stop_checks": {"configure": ["stopped"], "start": ["stopped"]},
        "stop_targets": {step["id"]: ["configure", "start"] for step in stop},
        "cleanup": [],
        "result_ids": ["established"], "criteria": [],
    }



def _dhcp_questions(requirement: str, values: dict[str, Any]) -> list[Question]:
    questions = []
    sessions = re.search(
        r"(?<![\d./v])(\d+)\s*(?:个\s*)?(?:dhcp(?:v4)?\s*)?(?:客户端|会话|clients?|sessions?)",
        requirement, re.I)
    if sessions:
        values.setdefault("num_sessions", int(sessions[1]))
    mac = values.get("mac_addr")
    if mac is None:
        questions.append(_question("mac_addr", "客户端组的单播起始 MAC？", "02:00:00:00:00:01"))
    elif (not isinstance(mac, str) or not _MAC.fullmatch(mac)
            or int(mac[:2], 16) & 1 or not int(mac.replace(":", ""), 16)):
        raise CaseError("mac_addr 必须是非零单播地址", code="E_INPUT_INVALID")
    count = values.get("num_sessions")
    if count is None:
        questions.append(_question("num_sessions", "客户端组需要多少个 DHCPv4 会话？", "20"))
    elif type(count) is not int or count < 1:
        raise CaseError("num_sessions 必须是正整数", code="E_INPUT_INVALID")
    elif mac is not None and count > (1 << 40) - (int(mac.replace(":", ""), 16) % (1 << 40)):
        raise CaseError("会话的递增 MAC 会进入组地址范围", code="E_INPUT_INVALID")
    for name, label in (("request_rate", "每秒 DHCP 请求数"), ("release_rate", "每秒释放会话数")):
        if values.get(name) is None:
            questions.append(_question(name, f"{label}（1..10000）？", "100"))
        elif not _valid_number(values[name], 1, 10000):
            raise CaseError(f"{name} 必须在 1..10000 范围内", code="E_INPUT_INVALID")
    values.setdefault("bind_timeout_sec", values.get("duration_sec", 60))
    values.setdefault("release_timeout_sec", 20)
    for name, label in (("bind_timeout_sec", "绑定观察窗口"),
                        ("release_timeout_sec", "释放等待窗口")):
        if not _valid_number(values.get(name), 0.1, 300):
            raise CaseError(f"{label}必须在 0.1..300 秒内", code="E_INPUT_INVALID")
    acceptance = values.get("acceptance", {})
    if not isinstance(acceptance, dict) or acceptance.keys() - {"min_bound_sessions"}:
        raise CaseError("当前 DHCPv4 配方仅支持最少绑定会话数门槛", code="E_METHOD_GAP")
    if "min_bound_sessions" in acceptance:
        minimum = acceptance["min_bound_sessions"]
        if type(minimum) is not int or minimum < 0 or (type(count) is int and minimum > count):
            raise CaseError("最少绑定会话数必须在 0 和配置会话数之间")
    elif re.search(r"(?:至少|不少于|不低于|at least|minimum|\d+\s*%|全部|所有|\ball\b)",
                   requirement, re.I):
        questions.append(_question("acceptance", "按绑定会话数确认产品验收门槛。",
                                   '{"min_bound_sessions":20}'))
    return questions


def _dhcp(values: dict[str, Any]) -> dict[str, Any]:
    port = values["ports"][0]
    stop = [
        _hlt("release", "dhcp_control", action="release"),
        _wait(_hlt("released", "dhcp_state"), ["stopped"], True, values["release_timeout_sec"]),
    ]
    acquire = _wait(_hlt("acquisition", "dhcp_stats"), ["all_bound"], True,
                    values["bind_timeout_sec"])
    acquire["until"]["accept_last_sample"] = True
    minimum = values.get("acceptance", {}).get("min_bound_sessions")
    return {
        "steps": [
            _hlt("configure", "dhcp_config", port=port, mac_addr=values["mac_addr"],
                 num_sessions=values["num_sessions"], request_rate=values["request_rate"],
                 release_rate=values["release_rate"]),
            _hlt("bind", "dhcp_control", action="bind"), acquire, *stop,
        ],
        "starts": ["configure", "bind"], "stop": stop,
        "stop_checks": {"configure": ["released"], "bind": ["released"]},
        "stop_targets": {step["id"]: ["configure", "bind"] for step in stop},
        "cleanup": [], "result_ids": ["acquisition", "released"],
        "criteria": [] if minimum is None else [{"ref": ["acquisition", "bound"], "min": minimum}],
    }


def _combined(values: dict[str, Any], protocol: str, measurement: str) -> dict[str, Any]:
    """Keep the single IPv4 neighbor active throughout the same HLT traffic session."""
    port = values["protocol_port"]
    proto = _protocol({**values, "ports": [port]}, protocol)
    renamed = {"start": "protocol_start", "stop": "protocol_stop", "stopped": "protocol_stopped"}
    for step in proto["steps"]:
        step["id"] = renamed.get(step["id"], step["id"])
    flow = _traffic(values)
    before_trial = proto["steps"][:3] + [flow["steps"][0]]
    trial_steps = flow["steps"][1:]
    stop = flow["stop"] + proto["stop"]
    flow.update(
        steps=before_trial,
        starts=["configure", "protocol_start", "start"], stop=stop,
        stop_checks={"configure": ["protocol_stopped"], "protocol_start": ["protocol_stopped"],
                     "start": ["stopped"]},
        stop_targets={**flow["stop_targets"], "protocol_stop": ["configure", "protocol_start"],
                      "protocol_stopped": ["configure", "protocol_start"]},
        protocol_port=port,
        result_ids=proto["result_ids"] + flow["result_ids"],
        reason="同一 HLT 会话单 IPv4 邻居保持期间测量独立配置的显式流量",
    )
    # Search and fixed mode share traffic and protocol operations and stop handling.
    flow["trial_steps"] = trial_steps
    flow["measurement"] = measurement
    if measurement == "throughput":
        final = values.get("final_duration_sec", max(60, values["duration_sec"]))
        rounds = values.get("max_rounds", 12)
        tolerance = values.get("tolerance_pct", 1.0)
        if (type(rounds) is not int or not 2 <= rounds <= 30
                or not _valid_number(final, 60, HLT_DURATION_MAX) or not float(final).is_integer()
                or not _valid_number(tolerance, 0.01, 100)):
            raise CaseError("吞吐搜索须提供 2..30 轮、60..3600 整数秒终验及 0.01..100% 精度")
        flow["search"] = {"low": values["rate_min"], "high": values["rate_max"],
                          "max_rounds": rounds, "tolerance_pct": tolerance,
                          "final_duration_sec": final}
        floor = values.get("min_throughput_pct")
        if floor is not None:
            if not _valid_number(floor, 0.000001, 100):
                raise CaseError("min_throughput_pct 必须为 0..100% 内的正数")
            flow["criteria"].append({"ref": ["stream_1_result", "verified_offered_pct"],
                                     "min": floor})
    return flow


def _catalog(values: dict[str, Any]) -> dict[str, Any]:
    chassis, ports = values["chassis"], values["ports"]
    root = [_step("project", "stc_api_create", object_type="Project", parent="system1",
                  attrs={"Name": "stc-orchestrator-test"})]
    project = _ref("project", "handle")
    port_handles = [_ref(f"port_{i}", "handle") for i in range(1, len(ports) + 1)]
    for i, port in enumerate(ports, 1):
        root.append(_step(f"port_{i}", "stc_api_create", object_type="Port", parent=project,
                          attrs={"Location": f"//{chassis}/{port}"}))
    root.append(_step("attach", "stc_api_perform", command="AttachPorts",
                      attrs={"PortList": port_handles, "AutoConnect": True}))
    why = values.get("catalog_reason")
    if not isinstance(why, str) or not why.strip():
        raise CaseError("特殊目录用例要给出 catalog_reason，说明 RFC 与高层 API 的具体缺口")
    user_steps = values["steps"]
    cleanup = values.get("cleanup", [])
    collect = values.get("collect", [])
    stop = values.get("stop", [])
    if not all(isinstance(group, list) for group in (user_steps, cleanup, stop, collect)):
        raise CaseError("steps、stop、collect、cleanup 必须是步骤数组")
    starts = values.get("starts", [])
    checks = values.get("stop_checks", {})
    targets = values.get("stop_targets", {})
    result_ids = values.get("result_ids", [])
    if (not isinstance(result_ids, list) or not result_ids
            or not all(isinstance(key, str) for key in result_ids)):
        raise CaseError("目录用例至少需要一个只读 result_ids 证据步骤")
    if not isinstance(starts, list) or not all(isinstance(name, str) for name in starts):
        raise CaseError("starts 必须列出所有启动活动的步骤 id")
    for step in (*user_steps, *stop, *collect, *cleanup):
        _validate_catalog_step(step)
    step_index = {step["id"]: step for step in user_steps}
    stop_index = {step["id"]: step for step in stop}
    if (len(set(starts)) != len(starts) or not set(starts) <= step_index.keys()
            or not isinstance(checks, dict) or checks.keys() != set(starts)
            or not isinstance(targets, dict) or targets.keys() != stop_index.keys()):
        raise CaseError("每个启动步骤需要 stop_checks；每个停止步骤需要 stop_targets")
    for stop_id, start_ids in targets.items():
        if (not isinstance(start_ids, list) or not start_ids
                or not all(isinstance(name, str) and name in starts for name in start_ids)):
            raise CaseError(f"{stop_id} 的 stop_targets 必须引用启动步骤")
    for start, check_ids in checks.items():
        if (not isinstance(check_ids, list) or not check_ids
                or not all(isinstance(name, str) and name in stop_index
                           and start in targets[name] for name in check_ids)):
            raise CaseError(f"{start} 的 stop_checks 必须指向本活动的停止观测步骤")
        if step_index[start]["tool"] != "stc_api_perform":
            raise CaseError("目录启动活动必须是有目标句柄的 perform")
        for name in check_ids:
            check = stop_index[name]
            attrs = check["args"].get("attrs")
            until = check.get("until")
            if (check["tool"] != "stc_api_get" or not isinstance(until, dict)
                    or not isinstance(attrs, list) or len(attrs) != 1
                    or until.get("path") != ["attrs", attrs[0]]):
                raise CaseError("停止观测必须对指定目标读取一个实际状态字段")
    for step in user_steps:
        if step["tool"] == "stc_api_perform":
            if step["id"] in starts and step.get("activity") != "start":
                raise CaseError(f"{step['id']} 需声明 activity=start")
            if step["id"] not in starts and step.get("activity") != "none":
                raise CaseError(f"{step['id']} 需明确声明 activity；启动活动列入 starts")
    for start, checks_for_start in checks.items():
        stop_commands = [index for index, step in enumerate(stop)
                         if step["tool"] == "stc_api_perform" and start in targets[step["id"]]]
        stop_reads = [index for index, step in enumerate(stop) if step["id"] in checks_for_start]
        if not stop_commands or max(stop_commands) >= min(stop_reads):
            raise CaseError("每项活动须先发停止命令，再读取全部停止状态")
    for step in (*stop, *cleanup, *collect):
        effect = step.get("activity")
        if step["tool"] == "stc_api_perform" and (
                effect != ("stop" if step["id"] in stop_index else "none")):
            raise CaseError(f"{step['id']} 的 perform 必须声明对应的停止或无活动影响")
    if any(step["tool"] not in {"stc_api_perform", "stc_api_get"}
           for step in stop):
        raise CaseError("目录停止阶段只接受具体目标的停止命令和只读状态")
    for name in result_ids:
        evidence = {**step_index, **{step["id"]: step for step in collect}}.get(name, {})
        if evidence.get("tool") not in {"stc_api_get", "stc_api_results"}:
            raise CaseError("result_ids 只能引用设备只读 get/results 回执", code="E_API_EVIDENCE")
    return {
        "steps": [*root, *user_steps], "starts": starts, "stop": stop,
        "stop_checks": checks, "stop_targets": targets,
        "collect": collect,
        "cleanup": [
            *cleanup, _step("detach", "stc_api_perform", command="DetachPorts",
                            attrs={"PortList": port_handles}),
            _step("delete_project", "stc_api_delete", handle=project),
        ],
        "result_ids": result_ids, "criteria": values.get("criteria", []),
        "reason": why.strip(),
    }


def _validate_catalog_step(step: Any) -> None:
    if (not isinstance(step, dict) or not isinstance(step.get("args"), dict)
            or not isinstance(step.get("tool"), str) or not isinstance(step.get("id"), str)):
        raise CaseError("目录步骤必须提供 id、tool 和 args")
    tool, args = step.get("tool"), step["args"]
    if (tool not in CATALOG_TOOLS and tool != "delay") or "dry_run" in args:
        raise CaseError(f"目录测试不支持此步骤 {tool!r}")
    if tool == "stc_api_perform":
        command = args.get("command")
        if not isinstance(command, str) or _DANGEROUS_COMMAND.match(command):
            raise CaseError(f"目录测试不支持直接操作会话/机箱的命令 {command!r}")
        if args.get("wait") is False:
            raise CaseError("目录用例必须确认 perform 的完成状态")
    if tool in {"stc_api_create", "stc_api_config", "stc_api_get",
                "stc_api_delete", "stc_api_subscribe", "stc_api_results"}:
        handle_key = {"stc_api_create": "parent", "stc_api_subscribe": "parent",
                      "stc_api_results": "dataset"}.get(tool, "handle")
        if not isinstance(args.get(handle_key), dict) or "ref" not in args[handle_key]:
            raise CaseError(f"{tool}.{handle_key} 必须引用本次用例的回执")
    attrs = args.get("attrs")
    if tool == "stc_api_subscribe" and not all(
            isinstance(args.get(key), str) and args[key].strip()
            for key in ("config_type", "result_type")):
        raise CaseError("目录 subscribe 需要非空 config_type 和 result_type")
    if tool in {"stc_api_get", "stc_api_subscribe", "stc_api_results"} and not (
            isinstance(attrs, list) and attrs
            and all(isinstance(attr, str) and attr.strip() for attr in attrs)):
        raise CaseError(f"{tool}.attrs 需要非空字段列表")
    if tool == "stc_api_create" and str(args.get("object_type")).lower() == "streamblock":
        keys = {str(key).lstrip("-").lower() for key in (attrs or {})}
        if not {"load", "loadunit"} <= keys:
            raise CaseError("创建 StreamBlock 时必须显式给出 Load 和 LoadUnit")
    if isinstance(attrs, dict) and any(str(key).lower() == "location" for key in attrs):
        raise CaseError("本次端口位置只能通过 ports 指定")
    if tool == "stc_api_config" and not isinstance(args.get("object_type"), str):
        raise CaseError("目录 config 需要 object_type 以校验可写属性")
    if tool == "stc_api_create" and (not isinstance(args.get("object_type"), str)
            or args["object_type"].lower() in {
        "project", "port", "system", "physicalchassis", "physicalport",
    }):
        raise CaseError("目录测试通过用例端口和 project 引用建立设备作用域")


def _validate(plan: dict[str, Any]) -> None:
    def refs(value: Any, known: set[str]) -> None:
        if isinstance(value, dict):
            if "ref" in value:
                path = value["ref"]
                if (set(value) != {"ref"} or not isinstance(path, list)
                        or len(path) < 2 or not isinstance(path[0], str) or path[0] not in known
                        or any(type(key) not in {int, str} for key in path)):
                    raise CaseError(f"无效或尚不可用的回执引用 {value!r}")
            else:
                for item in value.values():
                    refs(item, known)
        elif isinstance(value, list):
            for item in value:
                refs(item, known)

    known: set[str] = set()
    for group in ("steps", "trial_steps", "stop", "collect", "cleanup"):
        for step in plan.get(group, []):
            name = step.get("id")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", name):
                raise CaseError(f"无效步骤 id {name!r}")
            if name in known and not (group == "stop" and
                                      step in (plan["steps"] + plan.get("trial_steps", []))):
                raise CaseError(f"重复步骤 id {name!r}")
            refs(step["args"], known)
            known.add(name)
            if step["tool"] == "delay" and not _valid_number(
                    step["args"].get("seconds"), 0.01, 3600):
                raise CaseError(f"{name} 等待时长必须在 (0, 3600] 秒")
            if group == "collect" and step["tool"] not in {"stc_api_results", "stc_api_get"}:
                raise CaseError(f"{name} 的 collect 步骤必须读取设备证据")
            if "until" in step:
                until = step["until"]
                max_wait = (
                    TIMEOUT_MAX_SEC if name == "sequence_complete"
                    and plan["recipe"] in {
                        *BENCHMARK_METHODS, CACHING_RECIPE, LEARNING_RECIPE, FORWARDING_RECIPE}
                    else 300)
                if (not isinstance(until, dict) or "equals" not in until
                        or not isinstance(until.get("path"), list)
                        or not _valid_number(until.get("timeout_sec"), 0.1, max_wait)):
                    raise CaseError(
                        f"{name} 需要有限状态等待路径、等值条件和 0.1..{max_wait} 秒超时")
                if step["tool"] not in {"stc_api_get", "stc_api_results", "stc_hlt_action"}:
                    raise CaseError(f"{name} 只能轮询只读状态或结果")
    for step in plan["result_ids"]:
        if not isinstance(step, str) or step not in known:
            raise CaseError(f"证据步骤不存在 {step!r}")
    if not isinstance(plan["criteria"], list):
        raise CaseError("criteria 必须是数组")
    for criterion in plan["criteria"]:
        if not isinstance(criterion, dict) or "ref" not in criterion:
            raise CaseError("判据必须指定数值回执引用")
        extra = criterion.keys() - {"ref", "min", "max"}
        if extra:
            raise CaseError("当前数值判据未覆盖：" + "、".join(sorted(extra)),
                            code="E_METHOD_GAP")
        refs({"ref": criterion["ref"]}, set(plan["result_ids"]))
        bounds = criterion.keys() & {"min", "max"}
        if not bounds or not all(_valid_number(criterion[key], -1e30, 1e30) for key in bounds):
            raise CaseError("验收条件需要至少一个有限数值 min 或 max")
