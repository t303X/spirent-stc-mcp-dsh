"""Turn a free-form Chinese requirement into a draft intent plus questions.

The intake step never guesses a rate and never invents ports: anything that is
not clearly stated becomes a question for the user.  Answers are merged back
through the same strict :class:`TestIntent` validation, so this layer cannot
produce an intent that the planner would have rejected.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from ipaddress import IPv6Address
from typing import Any

from .catalog import FRAME_LOSS_CURVE, CatalogEntry
from .custom_design import IP_FORWARDING, MAC_LEARNING_FUNCTION
from .intent import IntentError, TestIntent, intent_from_dict

_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IP_DATA_TEST = re.compile(
    r"(?<![a-z0-9_])ip\s*(?:转发|吞吐|丢[包帧]|时延|延时|数据[包帧流]|报文|"
    r"throughput\b|forwarding\b|latency\b|packet.loss\b)", re.I)
_RELATIVE_THROUGHPUT_LOAD = re.compile(
    r"(?:超(?:过|出)?|高于|大于)\s*(?:已测|实测|实际)?吞吐(?:量|率)?"
    r"(?:\s*的?\s*(?:\d+(?:\.\d+)?|x)\s*[%％])?"
    r"|(?:以|按)\s*(?:已测|实测|实际)吞吐(?:量|率)?\s*的?\s*\d+(?:\.\d+)?\s*[%％]", re.I)
_IP_ENDPOINT = re.compile(
    r"(?<![A-Za-z_])(?P<side>src_ip|dst_ip|源\s*(?:ipv6|ip|地址)|"
    r"目的\s*(?:ipv6|ip|地址)|(?:src|source|dst|dest(?:ination)?)\s+(?:ipv6|ip))"
    r"\s*[:：=]?\s*\[?(?P<address>[0-9a-f.:]+)(?![0-9a-z_.%:/])", re.I)
_LOCATION_RE = re.compile(r"(?<![A-Za-z0-9_/])\d+/\d+/\d+(?![A-Za-z0-9_/])")
_FRAME_RE = re.compile(r"\b(?:64|128|256|512|1024|1280|1518|2048|4096|9000|9216)\b")
_FRAME_UNIT_RE = re.compile(r"(?<![\d./])([0-9]+)\s*(?:字节|bytes?\b|[bB]\b)", re.I)
_FRAME_RANGE_RE = re.compile(r"(?<![\d/])(\d{2,4})\s*(?:到|至|~|～|—|－)\s*(\d{2,4})(?![\d/])")
RFC_FRAME_SIZES = (64, 128, 256, 512, 1024, 1280, 1518)
_MINUTE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:分钟|min(?:ute)?s?\b)", re.IGNORECASE)
_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:秒钟|秒|sec(?:ond)?s?\b|s\b)", re.IGNORECASE)
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_STRICT_RFC = re.compile(
    r"严格|完整.{0,12}rfc|符合.{0,12}rfc|按.{0,4}rfc\s*2544.{0,6}(?:规定|标准|要求)"
    r"|\b(?:full|strict|compliance|conformance)\b"
)
_RFC2544_SECTION = re.compile(r"rfc\s*2544\s*(?:§|section\s*)?\s*26\.([234])(?!\d)")
_FLR_CURVE = re.compile(
    r"(?:丢包|丢帧)(?:率)?曲线|逐级负载.{0,8}(?:丢包|丢帧)"
    r"|(?:frame.loss|loss.rate)\s+curve"
)
_CURVE_STEP = re.compile(
    r"(?:每(?:轮|档)\s*(?:递减|降低|降)|步长|步进|step)\s*[:：=]?\s*"
    r"(\d+(?:\.\d+)?)\s*(?:%|个百分点)", re.I)
_CURVE_END = re.compile(
    r"(?:降至|降到|最低(?:负载)?|下限|down to)\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*%", re.I)
_LOSS_METRIC = r"(?:丢包率|丢帧率|frame loss rate|loss rate)"
_LOSS_NUMBER = r"\s*(\d+(?:\.\d+)?)\s*%"
_LOSS_MAX_RE = re.compile(
    rf"{_LOSS_METRIC}\s*(?:不得超过|不超过|小于等于|<=|≤|(?:上限|限值|阈值)\s*[:：=]?)"
    rf"{_LOSS_NUMBER}", re.I)
_LOSS_STRICT_RE = re.compile(rf"{_LOSS_METRIC}\s*(?:小于(?!等于)|低于|少于|<(?![=]))", re.I)
_ZERO_LOSS_REQUIREMENT = re.compile(r"(?:要求|必须|验收).{0,8}零丢包")
_LOSS_CEILING_RE = re.compile(
    rf"{_LOSS_MAX_RE.pattern}|{_LOSS_STRICT_RE.pattern}{_LOSS_NUMBER}", re.I)
_LINE_RATE = r"(?:线速|(?<![a-z])line[ -]rate(?![a-z]))"
_MINIMUM_OPERATOR = (r"(?:至少|不得低于|不低于|最低(?:达到|为)?|达到|大于等于|≥|>=|"
                     r"(?<![a-z])(?:at least|no less than|minimum(?: of)?)(?![a-z]))")
_PERCENT = r"\d+(?:\.\d+)?"
_LINE_RATE_PERCENT_FIRST = rf"\s*[%％]\s*(?:(?:的|of)\s*)?(?:the\s+)?{_LINE_RATE}"
_LINE_RATE_PERCENT_LAST = rf"{_LINE_RATE}\s*(?:的\s*)?"
_LINE_RATE_MINIMUM = re.compile(
    rf"{_MINIMUM_OPERATOR}\s*(?P<percent>{_PERCENT}){_LINE_RATE_PERCENT_FIRST}"
    rf"|{_MINIMUM_OPERATOR}\s*{_LINE_RATE_PERCENT_LAST}(?P<line_percent>{_PERCENT})\s*[%％]"
    rf"|{_LINE_RATE}\s*(?:的\s*)?(?P<after>[一二三四五六七八九十1-9])\s*成"
    rf"|(?P<before>[一二三四五六七八九十1-9])\s*成\s*(?:的\s*)?{_LINE_RATE}", re.I)
_LINE_RATE_LOAD_PREFIX = re.compile(r"(?:按|以|用)\s*$")
_LINE_RATE_LOAD_SUFFIX = re.compile(r"\s*(?:发流|打流|发送)")
_LINE_RATE_UNSUPPORTED_OPERATOR = re.compile(
    r"(?:不超过|不高于|不大于|(?<![不得])(?:低于|小于(?:等于)?|高于|大于(?!等于))|"
    r"(?<!不)超过|不到|<=|[≤＜＞]|[<>](?!=))\s*$")
_LINE_RATE_PERCENT_RE = re.compile(
    rf"{_PERCENT}{_LINE_RATE_PERCENT_FIRST}|{_LINE_RATE_PERCENT_LAST}{_PERCENT}\s*[%％]", re.I)
_LATENCY_PERCENTILE = re.compile(
    r"(?<![a-z0-9])p\s*\d+(?:\.\d+)?(?![a-z0-9])|第?\s*\d+(?:\.\d+)?\s*(?:百分位|分位|分位数)"
    r"|\bpercentiles?\b", re.I)
_LATENCY_METRIC = r"(平均|最大|avg(?:erage)?|max(?:imum)?)?\s*(?:时延|延时|latency)"
_TIME_UNITS = {"us": 1, "μs": 1, "µs": 1, "微秒": 1, "ms": 1000, "毫秒": 1000,
               "纳秒": 0.001, "ns": 0.001, "秒": 1_000_000, "s": 1_000_000}
_LATENCY_VALUE = r"(\d+(?:\.\d+)?)\s*(微秒|毫秒|纳秒|秒|[μµumn]s|s)?"
_LATENCY_LIMITS = (
    re.compile(_LATENCY_METRIC + r"\s*(?:不得超过|不超过|小于等于|<=|≤|上限\s*[:：=]?)\s*"
               + _LATENCY_VALUE, re.I),
    re.compile(_LATENCY_METRIC + r"\s*[,，]?\s*" + _LATENCY_VALUE
               + r"\s*(?:以内|之内|以下|及以下)", re.I),
)


def _latency_limits(text: str) -> Iterator[tuple[str | None, float, str | None]]:
    """Yield explicit upper limits, retaining any missing statistic or unit."""
    for pattern in _LATENCY_LIMITS:
        for match in pattern.finditer(text):
            statistic, number, unit = match.groups()
            field = None
            if statistic:
                field = ("latency_avg_us_max" if statistic.lower() in {"平均", "avg", "average"}
                         else "latency_max_us_max")
            yield field, float(number), unit.lower() if unit else None


_TRIAL_COUNT = r"(?:\d+|[一二两三四五六七八九十百]+)"
_SINGLE_WORKFLOW = re.compile(
    r"(?:跑|执行|运行)\s*(?:一|1)\s*(?:次|遍)\s*(?:(?:离线|模拟)\s*(?:演练|测试|用例)"
    r"|(?:整个|完整的?|这个|该)(?:测试流程|用例)"
    r"|(?=[^，,。；;！!\n]{1,64}(?:离线|模拟)演练))"
    r"|(?:请|帮我|给我)\s*(?:跑|运行|执行)\s*(?:一|1)\s*(?:次|遍)(?=\s*(?:[，,。；;！!]|$))")
_INDEPENDENT_TRIALS = re.compile(
    rf"(?:重复|运行|执行|试验|测(?:试|量)?|跑)\s*(?:做|试验|测试|测|跑)?\s*{_TRIAL_COUNT}\s*[次轮遍组]"
    rf"|{_TRIAL_COUNT}\s*[次轮遍组](?:的)?\s*(?:独立|重复)"
    rf"|\b(?:independent(?:ly)?\s+(?:trials?|runs?|tests?)|(?:run|repeat|test)\s+(?:each\s+)?"
    rf"(?:\d+|two|three|four|five)\s+times|(?:\d+|two|three|four|five)\s+repetitions?)\b", re.I)
_WORST_TRIALS = re.compile(
    rf"(?:取|采用|以|按|用|记录)\s*(?:其中|{_TRIAL_COUNT}\s*[次轮遍组](?:中|里|的)?)?"
    rf"\s*最差(?!\s*(?:方向|端口|负载点|窗口))"
    rf"|最差\s*(?:试次|一次|一轮)|\bworst[- ]of[- ](?:the\s+)?(?:\d+|two|three|four|five)\b", re.I)
_BURST_REPETITIONS = re.compile(r"重复\s*(\d+)\s*次|\b(\d+)\s+repetitions?\b", re.I)
_GBPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:Gbps|Gb/s|G/s)", re.IGNORECASE)
_MBPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:Mbps|Mb/s|M/s)", re.IGNORECASE)
_EXPLICIT_LINK_SPEED = re.compile(
    r"(?:链路\s*(?:速率|速度|(?:标称\s*)?线速)|端口(?:速率|速度|线速)|\b(?:link|port)\s+speed\b)"
    r"\s*(?:(?:是|为|is|equals)\s*)?[:：=]?\s*(\d+(?:\.\d+)?)\s*"
    r"(?:([kMGT])(?:b(?:its?)?(?:ps|/s)|/s)?|b(?:its?)?(?:ps|/s))"
    r"(?![a-z0-9.])", re.IGNORECASE,
)
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:fps|pps)", re.IGNORECASE)
_MFR_STEP_RE = re.compile(
    r"(?:mfr_step_fps|fps 步长|步进|步长|step)\s*[:：=]?\s*(\d+)(?![\d.])",
    re.IGNORECASE,
)
_MOL_RE = re.compile(
    r"(?:mol_fps|最大提供负载|\bmol)\s*[:：=]?\s*(\d+)\s*(?:fps|pps)",
    re.IGNORECASE,
)
_TX_RE = re.compile(
    r"(?:(?<![a-z0-9_])tx(?:\s*(?:端口|port))?|发送端口|发送口|源端口)"
    r"\s*[:：=]?\s*(\d+/\d+/\d+)(?![\d/])", re.IGNORECASE,
)
_RX_RE = re.compile(
    r"(?:(?<![a-z0-9_])rx(?:\s*(?:端口|port))?|接收端口|接收口|目的端口)"
    r"\s*[:：=]?\s*(\d+/\d+/\d+)(?![\d/])", re.IGNORECASE,
)
_CHASSIS_RE = re.compile(
    r"(?:机箱|仪表|chassis)\s*(?:地址|IP地址|IP(?=[\s:：=为是]))?\s*(?:为|是)?\s*(?:模拟地址)?"
    r"\s*[:：=]?\s*([A-Za-z0-9][A-Za-z0-9._-]{0,62})", re.IGNORECASE
)
_MAC_RE = re.compile(
    r"\b(?:[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}"
    r"|[0-9A-Fa-f]{2}(?:\.[0-9A-Fa-f]{2}){5}"
    r"|[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2})\b"
)
_VLAN_RE = re.compile(r"(?:vlan\s*(?:id)?\s*[:：=]?\s*)(\d{1,4})", re.IGNORECASE)
_TTL_RE = re.compile(r"(?:ttl\s*[:：=]?\s*)(\d{1,3})", re.IGNORECASE)

ANSWER_KEYS: tuple[str, ...] = (
    "test_type", "chassis", "tx_port", "rx_ports", "frame_sizes", "duration_sec",
    "rate_key", "rate_min", "rate_max", "loss_threshold_pct", "capture_ports",
    "src_mac", "dst_mac", "vlan_id", "src_ip", "dst_ip", "ip_ttl",
    "metric", "topology", "direction", "link_speed_bps", "acceptance", "latency_unit",
    "mfr_step_fps", "mol_fps", "burst_repetitions",
    "reverse_src_mac", "reverse_dst_mac",
    "port_orientation", "notes",
)
CATALOG_ANSWER_KEYS = frozenset({
    "steps", "catalog_reason", "stop", "collect", "cleanup", "starts", "stop_checks",
    "stop_targets", "result_ids", "criteria",
})
GENERIC_ANSWER_KEYS = CATALOG_ANSWER_KEYS | frozenset({
    "recipe", "ports", "measurement", "protocol_port", "bgp", "ospf",
    "ready_timeout_sec", "neighbor_count", "route_dependency", "address_family",
    "rate_pps", "rate_percent", "frame_size", "dscp", "vlan_priority", "max_loss_pct",
    "min_throughput_pct", "l4", "reverse_mac", "final_duration_sec", "max_rounds",
    "tolerance_pct", "vendor_recipe", "vendor_params",
    "search_terms", "mac_addr", "num_sessions", "request_rate", "release_rate",
    "bind_timeout_sec", "release_timeout_sec",
    "rate_initial", "search_mode", "num_trials", "resolution_pct", "rate_step", "backoff_pct",
    "benchmark_timeout_sec", "load_points_pct", "latency_type",
    "test_port", "learning_port", "monitor_port", "aging_time_sec", "learning_rate_fps",
    "initial_addresses", "min_addresses", "max_addresses", "resolution_addresses",
    "mac_addr_count", "initial_learning_rate_fps", "min_learning_rate_fps",
    "max_learning_rate_fps", "learning_rate_resolution_fps", "port_macs",
    "vlan_broadcast_flows", "vlan_reply", "frame_kind", "lab_fixture", "rate_fps",
    "relative_load_increase_pct",
})
_REQUIREMENT_LISTS = ("protocols", "metrics", "constraints")
_REQUIREMENT_FIELDS = frozenset((*_REQUIREMENT_LISTS, "address_family", "topology"))
_NETWORK_HINTS = {
    "http": r"(?<![a-z])https?(?![a-z])",
    "dns": r"(?<![a-z])dns(?![a-z])",
    "bgp": r"(?<![a-z])bgp(?:v4)?(?![a-z])",
    "ospf": r"(?<![a-z])ospf(?:v[23])?(?![a-z])",
    "isis": r"(?<![a-z])is-?is(?![a-z])",
    "dhcpv4": r"(?<![a-z])dhcp(?:[ -]?v?4)?(?![a-z0-9])",
    "dhcpv6": r"(?<![a-z])dhcp[ -]?v?6(?![a-z0-9])",
}
_ZERO_LOSS_SPEED = re.compile(
    r"(?:零丢[包帧]|(?:没有|不发生|无|不)丢[包帧]|不掉[包帧])(?!率)"
    r"[^。！？!?；;\n]{0,24}"
    r"(?:(?:跑|转发|转|达到|到|有|是)\s*(?:到\s*)?多快|速率\s*(?:有)?多快"
    r"|最高\s*(?:转发|发送)?\s*速率|最大\s*(?:转发|发送)?\s*速率)"
)

_METRIC_HINTS = {
    "latency": r"时延|延时|\blatency\b",
    "throughput": r"吞吐|\bthroughput\b",
    "qos": r"\bqos\b|调度|队列|拥塞|\b(?:queue|congestion)\b",
    "jitter": r"抖动|\bjitter\b",
    "back_to_back": r"背靠背|最大无丢包突发|\b(?:back-to-back|b2b)\b",
    "mfr": r"\bmfr\b",
    "frmol": r"\bfrmol\b|最大提供负载.{0,8}转发",
    "address_caching_capacity": r"(?:mac\s*(?:地址)?|地址)\s*(?:表|缓存)\s*(?:容量|大小)|"
                               r"(?:学|学到|学习)\s*(?:几|多少)\s*(?:条|个)?\s*mac\s*(?:地址)?|"
                               r"\baddress cach(?:e|ing) capacit(?:y|ies)\b|"
                               r"\brfc\s*2889\s*(?:§|section\s*)?\s*5\.7(?!\d)",
    "address_learning_rate": r"(?:mac|地址)\s*(?:地址)?(?:表)?学习(?:速率|率|帧率)|"
                             r"\baddress learning rate\b|"
                             r"\brfc\s*2889\s*(?:§|section\s*)?\s*5\.8(?!\d)",
    "forwarding_rate_curve": r"转发(?:速率|率|性能)曲线|\bforwarding rate curve\b|"
                             r"(?:负载点|样本)(?:中的)?(?:最高转发速率|峰值转发|峰值)"
                             r"|\baggregate sample peak\b",
}
_FLR_MEASUREMENT = re.compile(
    r"(?:测(?:试|量)?|以及|同时测|并测|和|及)\s*(?:一下[\s，,]*)?"
    rf"{_LOSS_METRIC}"
    r"(?!\s*(?:不得超过|不超过|小于|低于|上限|限值|阈值|<=|≤|<))"
)
_FULL_MESH = re.compile(r"全互联|全网状|全连接|\b(?:full[ -]?)?mesh(?:ed)?\b", re.ASCII)


class BenchmarkInProtocols(IntentError):
    """A benchmark identifier was supplied as a traffic protocol."""


def requirement_scope(text: str, answers: dict[str, Any] | None = None) -> dict[str, Any]:
    """Retain structured requirements together with recognized wording."""
    provided = (answers or {}).get("requirements", {})
    if not isinstance(provided, dict) or provided.keys() - _REQUIREMENT_FIELDS:
        raise IntentError(
            "requirements 仅接受 protocols、address_family、metrics、topology、constraints")
    scope: dict[str, Any] = {}
    for key in _REQUIREMENT_LISTS:
        items = provided.get(key, [])
        if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip()
                                               for item in items):
            raise IntentError(f"requirements.{key} 必须是非空字符串组成的数组")
        scope[key] = list(dict.fromkeys(item.strip().lower() for item in items))
    benchmarks = [name for name in scope["protocols"]
                  if re.fullmatch(r"rfc[\s-]*(?:2544|2889|9004)", name)]
    if benchmarks:
        raise BenchmarkInProtocols(
            "answers.requirements.protocols 只填用户确认的数据协议。"
            f"{'、'.join(benchmarks)} 是测试方法，请保留在原始 requirement 中；"
            "没有明确数据协议时省略 protocols，不要猜测。")
    for key in ("address_family", "topology"):
        if key in provided:
            value = provided[key]
            if not isinstance(value, str) or not value.strip():
                raise IntentError(f"requirements.{key} 必须是非空字符串")
            scope[key] = value.strip().lower()
    for key in ("address_family", "topology"):
        value = (answers or {}).get(key)
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise IntentError(f"{key} 必须是非空字符串")
            if key in scope and scope[key] != value:
                raise IntentError(f"{key} 与 requirements.{key} 冲突")
            scope[key] = value
    lowered = text.lower()
    packet_families = {"ipv4", "ipv6"}.intersection(scope["protocols"])
    if packet_families:
        if len(packet_families) > 1 or (
                "address_family" in scope and scope["address_family"] not in packet_families):
            raise IntentError("数据协议中的 IPv4/IPv6 与所选地址族冲突，请按地址族分别建用例")
        scope["address_family"] = next(iter(packet_families))
        scope["protocols"] = [p for p in scope["protocols"] if p not in packet_families]
    endpoints = _ip_endpoints(text)
    endpoints.update({field: answers[field] for field in ("src_ip", "dst_ip")
                      if answers and field in answers})
    ipv6 = re.search(r"ipv6|ospfv3", lowered) or any(_as_ipv6(v) for v in endpoints.values())
    ipv4 = re.search(r"(?<![a-z0-9_])ipv4(?![a-z0-9_])", lowered) or any(
        isinstance(v, str) and _IPV4_RE.fullmatch(v) for v in endpoints.values())
    if ipv4 and ipv6:
        if (not re.search(r"双栈|dual[ -]stack|ipv[46]\s*[/和与+]\s*ipv[46]", lowered)
                or scope.get("address_family") not in {None, "dual_stack"}):
            raise IntentError("同一数据流同时指定了 IPv4 和 IPv6，请按地址族分别建用例")
        scope["address_family"] = "dual_stack"
    elif ipv6:
        if scope.get("address_family") not in {None, "ipv6"}:
            raise IntentError("IPv6 需求与显式地址族参数冲突")
        scope["address_family"] = "ipv6"
    elif ipv4:
        if scope.get("address_family") not in {None, "ipv4"}:
            raise IntentError("IPv4 需求与显式地址族参数冲突")
        scope["address_family"] = "ipv4"
    if _IP_DATA_TEST.search(text):
        if scope.get("address_family") not in {None, "ip", "ipv4", "ipv6", "dual_stack"}:
            raise IntentError("IP 数据流需要 IPv4 或 IPv6，与显式地址族冲突")
        scope.setdefault("address_family", "ip")
    for key, patterns in (("protocols", _NETWORK_HINTS), ("metrics", _METRIC_HINTS)):
        scope[key] = list(dict.fromkeys(
            [*scope[key], *(name for name, pattern in patterns.items()
                            if re.search(pattern, lowered.replace("最大吞吐", "")
                                         if name == "throughput" else lowered))]))
    if "throughput" not in scope["metrics"] and _zero_loss_speed_request(lowered):
        scope["metrics"].append("throughput")
    if IP_FORWARDING.search(lowered) and not scope["metrics"]:
        scope["metrics"] = ["traffic"]
    if _FULL_MESH.search(lowered):
        if scope.get("topology") not in {None, "mesh", "full_mesh"}:
            raise IntentError("需求中的全互联拓扑与结构化拓扑冲突")
        scope.setdefault("topology", "full_mesh")
    measure = _LOSS_CEILING_RE.sub("", lowered)
    if (_FLR_CURVE.search(measure) or FRAME_LOSS_CURVE in measure
            or _FLR_MEASUREMENT.search(measure)):
        if "frame_loss" not in scope["metrics"]:
            scope["metrics"].append("frame_loss")
    if relative := _RELATIVE_THROUGHPUT_LOAD.search(text):
        constraint = f"以实测吞吐量为基准计算发送负载（{relative.group().strip()}）"
        if constraint not in scope["constraints"]:
            scope["constraints"].append(constraint)
        if re.search(r"丢[包帧]率|丢多少[包帧]", text) and "frame_loss" not in scope["metrics"]:
            scope["metrics"].append("frame_loss")
    return scope


def relative_load_increase_pct(text: str, answers: dict[str, Any] | None) -> float | None:
    """Resolve percentage points above the measured baseline for an engineering draft."""
    relative = _RELATIVE_THROUGHPUT_LOAD.search(text)
    supplied = (answers or {}).get("relative_load_increase_pct")
    if relative is None:
        if supplied is not None:
            raise IntentError("relative_load_increase_pct 仅适用于相对实测吞吐的用例")
        return None
    clause = relative.group()
    match = re.search(r"(\d+(?:\.\d+)?)\s*[%％]", clause)
    written = float(match[1]) if match else None
    if written is not None and clause.startswith(("以", "按")):
        written -= 100
    for value in (written, supplied):
        if value is not None and (type(value) not in (int, float) or not 0 < value < math.inf):
            raise IntentError("相对实测吞吐的增幅必须为大于 0 的有限百分数")
    if written is not None and supplied is not None and written != supplied:
        raise IntentError("补答增幅与原需求中的相对实测吞吐负载冲突")
    return written if written is not None else supplied


def relative_load_design_note(text: str, answers: dict[str, Any] | None = None) -> str:
    """Tell the caller which part of a throughput-relative trial still needs design."""
    if not _RELATIVE_THROUGHPUT_LOAD.search(text):
        return ""
    note = "需要先测零丢包吞吐，再按该实测值计算发流负载并核对端口容量。当前需要专用用例。"
    if relative_load_increase_pct(text, answers) is None:
        note += "请问要比实测吞吐高多少，例如高 10%？"
    return note


def saved_scope_matches(saved: Any, current: dict[str, Any], *, ipv4_plan: bool) -> bool:
    """Older IPv4 plans could bind the packet addresses without the derived family field."""
    if (ipv4_plan and isinstance(saved, dict) and "address_family" not in saved
            and current.get("address_family") == "ipv4"):
        saved = {**saved, "address_family": "ipv4"}
    return saved == current

_TEST_TYPE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("rfc2544.back_to_back", ("背靠背", "back-to-back", "b2b", "突发帧数", "burst")),
    ("rfc2544.throughput", ("吞吐", "throughput")),
    ("rfc2544.frame_loss_rate", ("丢包率", "丢帧率", "frame loss", "loss rate")),
    ("rfc2544.latency", ("时延", "延时", "latency")),
    ("rfc2889.forwarding_rate", ("转发速率", "转发率", "forwarding rate", "转发性能")),
)

#: 「最大转发速率」在业内至少对应三个不同指标，必须先问清楚再选方法卡。
_AMBIGUOUS_METRIC_KEYWORDS: tuple[str, ...] = (
    "最大转发速率", "最大速率", "最大吞吐", "峰值转发", "最高转发", "转多快",
    "最大广播转发速率", "最高广播转发速率", "maximum forwarding rate",
    "maximum broadcast forwarding rate")
_METRIC_TO_TEST_TYPE: dict[str, str] = {
    "throughput": "rfc2544.throughput",
    "frmol": "rfc2889.forwarding_rate",
    "mfr": "rfc2889.forwarding_rate",
}
_METRIC_LABELS: dict[str, str] = {
    "throughput": "零丢包最高吞吐量（RFC2544 §26.1 搜索）",
    "frmol": "最大提供负载下的转发速率 FRMOL（RFC2889）",
    "mfr": "最大转发速率 MFR（RFC2889 §5.6）",
}

#: Capabilities the 8-tool orchestration has no method card for, but which the
#: TestCenter API supports.  These are NOT refusals: the AI must take the
#: toolkit route (search/describe/help/examples/dry_run/execute).
TOOLKIT_ROUTES: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "路由协议仿真（BGP/OSPF/IS-IS）",
        "TestCenter API 支持路由协议对象（catalog 中 BGP 135 个、OSPF 58 个、"
        "IS-IS 110 个配置类型），toolkit 可创建/配置/起协议；orchestrator 暂无方法卡",
        ("路由协议", "路由仿真", "路由收敛", "收敛测试", "路由震荡", "bgp", "ospf", "isis"),
        ("Bgp", "Ospfv2", "Isis", "DeviceStart"),
    ),
    (
        "L4-7 应用层测试",
        "TestCenter API 有 AppPerf*/EnhancedL47*/L4L7GenerateTrafficConfig 等对象，"
        "toolkit 可做；orchestrator 暂无方法卡",
        ("应用层", "l4-7", "l4l7", "http", "dns", "应用性能", "appperf"),
        ("AppPerf", "EnhancedL47", "L4L7GenerateTrafficConfig"),
    ),
    (
        "安全测试/攻击仿真",
        "先用 catalog 检索本机 license 是否包含安全模块对象，再用 toolkit dry-run 验证；"
        "orchestrator 暂无方法卡",
        ("安全测试", "防火墙", "攻击", "ddos"),
        ("Attack", "Security", "Firewall"),
    ),
    (
        "MPLS LSP ping",
        "API 有 LspPing* 对象（LspPingGlobalConfig/LspPingPingResults 等），"
        "toolkit 可做；注意 IP ICMP echo 没有对应 API",
        ("lsp ping", "lsp-ping", "mpls ping"),
        ("LspPing",),
    ),
)

TOOLKIT_STEPS: tuple[str, ...] = (
    "`stc_api_search(query)` 在 catalog 中定位对象"
    "（或先 `stc_orch_list_methods` 确认没有方法卡）",
    "`stc_api_describe(name)` 看父子关系与可写属性；"
    "`stc_api_help(name)` 查精确属性语义（离线可用）",
    "`stc_api_examples(query)` 找官方 Tcl 样例的调用序列；`stc_api_recipe(query)` 看现成配方",
    "用 `stc_api_create/config/get/apply/perform/subscribe/results` 拼调用，"
    "每次都先 `dry_run=true` 看生成的 Tcl 与 lint",
    "确认参数语义（方向、MAC 单播/广播、速率单位、时长、阈值）后，"
    "机箱窗口期跑 `toolkit/scripts/verify_api.py` 解锁 toolkit 闸门再真机执行",
    "用真实返回的计数/状态出结论；没有证据就标 INCONCLUSIVE，不猜",
)


@dataclass(frozen=True)
class Question:
    """One clarification question, with the reason and an example answer."""

    field: str
    question: str
    why: str
    example: str
    options: tuple[str, ...] = ()


def address_family_questions(scope: dict[str, Any], data: dict[str, Any]) -> list[Question]:
    """Ask for explicitly required data-plane address fields."""
    family = scope.get("address_family")
    if family == "l2" and (data.get("src_ip") or data.get("dst_ip") or data.get("ip_ttl")):
        raise IntentError("二层报文要求与显式 IP 地址或 TTL 冲突")
    if family not in {"ip", "ipv4", "ipv6"}:
        return []
    questions = []
    if family == "ip":
        questions.append(Question("address_family", "测试流量使用 IPv4 还是 IPv6？",
                                  "根据报文地址族选择测试方法", "ipv4", ("ipv4", "ipv6")))
    source, destination = (("2001:db8::1", "2001:db8:1::2") if family == "ipv6"
                           else ("192.0.2.1", "198.51.100.1"))
    return questions + [
        Question(field, f"数据流的 {family.upper()} {label}地址是什么？",
                 "配置数据流源和目的报文地址", example)
        for field, label, example in (
            ("src_ip", "源", source), ("dst_ip", "目的", destination))
        if field not in data or data[field] is None
    ]


def _as_ipv6(value: Any) -> IPv6Address | None:
    if not isinstance(value, str):
        return None
    try:
        return IPv6Address(value.strip())
    except ValueError:
        return None


def _ip_endpoints(text: str) -> dict[str, str]:
    fields = {}
    for match in _IP_ENDPOINT.finditer(text):
        side = match["side"].lower()
        field = "src_ip" if side.startswith(("源", "src", "source")) else "dst_ip"
        value = match["address"]
        address = _as_ipv6(value)
        if address is None and not _IPV4_RE.fullmatch(value):
            continue
        value = str(address) if address is not None else value
        if field in fields and fields[field] != value:
            raise IntentError(f"{field} 出现多个不同的 IP 地址")
        fields[field] = value
    return fields


FORWARDING_CARD_LOAD_ASSUMPTION = (
    "RFC2889 转发速率扫描的提供负载点由方法卡固定（10%..100%），"
    "需求中的速率不直接采用（需要自定义负载点时请显式说明）"
)
_ASSUMPTION_FIELDS = {
    "帧长采用方法卡默认": "frame_sizes",
    "单轮时长采用方法卡默认": "duration_sec",
    "速率采用方法卡默认": "rate_key",
}


def filter_assumptions(assumptions: list[str],
                       answers: dict[str, Any] | None) -> list[str]:
    """Drop card-default assumption lines for fields that answers override."""
    answered = set((answers or {}).keys())
    kept: list[str] = []
    for item in assumptions:
        for prefix, field_name in _ASSUMPTION_FIELDS.items():
            if item.startswith(prefix) and field_name in answered:
                break
        else:
            kept.append(item)
    return kept


@dataclass
class Draft:
    """A parsed requirement: recognised fields, open questions and assumptions."""

    requirement: str
    fields: dict[str, Any] = field(default_factory=dict)
    questions: tuple[Question, ...] = ()
    assumptions: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()
    toolkit_routes: tuple[dict[str, Any], ...] = ()

    @property
    def complete(self) -> bool:
        """True when every required field is present and nothing is unsupported."""
        return (not self.questions and not self.unsupported
                and not self.toolkit_routes)

    def to_intent(self, answers: dict[str, Any] | None = None, *,
                  require_link_speed: bool = True) -> TestIntent:
        """Merge explicit answers over the parsed fields and validate the intent."""
        if self.unsupported:
            raise IntentError(
                "当前 8 个 MCP 工具不支持：" + "、".join(self.unsupported)
                + "；请缩小范围，或等待 P2 原生能力（详见 VISION.md 能力边界）"
            )
        if self.toolkit_routes and "test_type" not in self.fields:
            labels = "；".join(item["label"] for item in self.toolkit_routes)
            raise IntentError(
                "该需求走通用 API 层（toolkit）：" + labels
                + "。这不是能力拒绝——API 支持，但 8 工具编排没有对应方法卡。"
                + "。通过编排入口查找匹配的厂商高层配方和样例。")
        data = dict(self.fields)
        scope = requirement_scope(self.requirement, answers)
        if scope.get("address_family") == "ipv6":
            raise IntentError("当前方法卡不能执行 IPv6 数据流，请选择匹配的厂商高层配方")
        if "topology" in scope:
            data["topology"] = scope["topology"]
        for key, value in (answers or {}).items():
            if key in {"requirements", "address_family", "latency_unit"}:
                continue
            if key not in ANSWER_KEYS:
                raise IntentError(f"未知答案字段: {key}；可用字段: {', '.join(ANSWER_KEYS)}")
            if (key == "link_speed_bps" and key in self.fields and value is not None
                    and value != self.fields[key]):
                raise IntentError("需求与补答的链路速率不一致，请核实实际端口速率")
            if key == "acceptance" and isinstance(value, dict):
                data[key] = {**data.get(key, {}), **value}
            elif key == "link_speed_bps" and value is None and key in data:
                continue
            else:
                data[key] = value
        method = resolve_method(self.fields.get("test_type"), scope, answers)
        if method:
            data["test_type"] = method
        if gap := repetition_gap(self.requirement, method, answers):
            raise IntentError(gap)
        if self.fields.get("acceptance", {}).get("throughput_min_pct") is not None:
            throughput_minimum(self, answers)
            if method not in {None, "rfc2544.throughput", "rfc2544.latency"}:
                raise IntentError("当前方法未覆盖吞吐线速百分比最低验收门槛")
        metric = (answers or {}).get("metric")
        if (metric is None and (answers or {}).get("requirements", {}).get("metrics")
                and scope["metrics"] == ["throughput"]
                and any(question.field == "metric" for question in self.questions)):
            metric = data["metric"] = "throughput"
        conflict = metric_conflict(scope, metric)
        if conflict:
            raise IntentError(conflict)
        if len(scope["metrics"]) == 1 and scope["metrics"][0] in {"mfr", "frmol"}:
            data["metric"] = scope["metrics"][0]
        elif set(scope["metrics"]) == {"throughput", "latency"} and method == "rfc2544.latency":
            data.pop("metric", None)
        if isinstance(data.get("dst_mac"), str):
            answer = data["dst_mac"].strip()
            if answer.lower() in {"broadcast", "ff:ff:ff:ff:ff:ff"} or "广播" in answer:
                data["dst_mac"] = "ff:ff:ff:ff:ff:ff"
        orientation = data.pop("port_orientation", None)
        latency_answers = data.get("acceptance") or {}
        unresolved_latency = False
        unit_answer = (answers or {}).get("latency_unit")
        if unit_answer is not None:
            unit_answer = unit_answer.strip().lower() if isinstance(unit_answer, str) else ""
            if unit_answer not in _TIME_UNITS or not any(
                    q.field == "latency_unit" for q in self.questions):
                raise IntentError("latency_unit 仅用于补充原需求中已给上限数字的时间单位")
        if method == "rfc2544.latency":
            if not isinstance(latency_answers, dict):
                raise IntentError('已给数字而仅缺单位时，传 {"latency_unit":"ms"} 等实际补答；'
                                  '完整时延上限使用 acceptance 对象并按微秒填写。')
            for field, number, unit in _latency_limits(self.requirement):
                if unit_answer and not unit and field:
                    _add_text_acceptance(data, field, number * _TIME_UNITS[unit_answer])
                    latency_answers = data["acceptance"]
                candidates = [field] if field else ["latency_avg_us_max", "latency_max_us_max"]
                given = [latency_answers[k] for k in candidates if k in latency_answers]
                if not given:
                    unresolved_latency = True
                    continue
                scales = [_TIME_UNITS[unit]] if unit else _TIME_UNITS.values()
                if not any(type(value) in (int, float)
                           and math.isclose(value, number * scale, rel_tol=1e-12)
                           for value in given for scale in scales):
                    raise IntentError("时延验收补答与原话中的数值、统计口径或单位不一致")
        orientation_answered = isinstance(orientation, str) and bool(orientation.strip())
        if orientation_answered and (
                "第二个" in orientation or "second" in orientation.lower()):
            rx_ports = list(data.get("rx_ports") or [])
            if rx_ports:
                data["tx_port"], data["rx_ports"] = rx_ports[0], [data["tx_port"], *rx_ports[1:]]
        metric = data.get("metric")
        if metric is not None:
            metric = _normalise_metric(metric)
            if metric not in _METRIC_TO_TEST_TYPE:
                raise IntentError(
                    f"metric 只能是 {list(_METRIC_TO_TEST_TYPE)} 之一，实际 {data['metric']!r}")
            data["metric"] = metric
            implied = _METRIC_TO_TEST_TYPE[metric]
            if "test_type" not in data:
                data["test_type"] = implied
            elif data["test_type"] != implied:
                raise IntentError(
                    f"metric={metric} 与 test_type={data['test_type']} 不一致；"
                    "请只保留一个指标口径")
            label = _METRIC_LABELS[metric]
            extra = f"指标口径：{label}"
            data["notes"] = f"{data.get('notes', '')}；{extra}".strip("；")
        remaining = [
            item for item in self.questions
            if (item.field not in data or item.field == "acceptance")
            and not (item.field == "latency_unit" and not unresolved_latency)
            and (item.field != "link_speed_bps" or require_link_speed
                 or method == "rfc2889.forwarding_rate")
            and not (item.field == "acceptance" and not unresolved_latency
                     and isinstance(data.get("acceptance"), dict)
                     and {"latency_max_us_max", "latency_avg_us_max"} & data["acceptance"].keys())
            and not (item.field == "test_type" and data.get("test_type"))
            and not (item.field == "port_orientation" and orientation_answered)
        ]
        existing = {item.field for item in remaining}
        remaining.extend(
            item for item in [
                *_measurement_questions(data, require_link_speed=require_link_speed),
                *address_family_questions(scope, data),
            ]
            if item.field not in existing)
        if remaining:
            if data.get("dst_mac") == "ff:ff:ff:ff:ff:ff" and "metric" in existing:
                remaining = [item for item in remaining if item.field == "metric"]
            questions = "；".join(item.question for item in remaining)
            raise IncompleteDraft(tuple(remaining), "需求仍不完整，请补充：" + questions)
        return intent_from_dict(data)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serialisable form used by ``ask`` and by the run directory."""
        return {
            "requirement": self.requirement,
            "fields": self.fields,
            "questions": [asdict(item) for item in self.questions],
            "assumptions": list(self.assumptions),
            "unsupported": list(self.unsupported),
            "toolkit_routes": [dict(item) for item in self.toolkit_routes],
            "requirements": requirement_scope(self.requirement),
            "complete": self.complete,
        }


class IncompleteDraft(IntentError):
    """The draft still has specific questions after merging the answers."""

    def __init__(self, questions: tuple[Question, ...], message: str) -> None:
        super().__init__(message)
        self.questions = questions


def throughput_minimum(draft: Draft, answers: dict[str, Any] | None) -> float | None:
    """Keep a stated product minimum even when structured route parameters are supplied."""
    minimum = draft.fields.get("acceptance", {}).get("throughput_min_pct")
    if minimum is None:
        return None
    values = answers or {}
    supplied = values.get("acceptance", {})
    if not isinstance(supplied, dict):
        raise IntentError("acceptance 必须是 JSON 对象")
    comparisons = [supplied[key] for key in ("throughput_min_pct", "throughput_rate_pct_min")
                   if key in supplied]
    if "min_throughput_pct" in values:
        comparisons.append(values["min_throughput_pct"])
    if any(type(value) not in {int, float} or value != minimum for value in comparisons):
        raise IntentError("需求与补答的吞吐线速百分比最低验收门槛不一致")
    return minimum


def repetition_gap(requirement: str, method: str | None,
                   answers: dict[str, Any] | None) -> str:
    """Describe natural-language repetition requirements that a method cannot preserve."""
    if _WORST_TRIALS.search(requirement):
        return "当前方法没有按最差独立试次验收的执行和判定合同"
    # Asking for one complete run leaves the method's internal trials unchanged.
    clauses = re.split(r"[，,。；;！!\n]", requirement)
    explicit_trials = r"重复|独立|每(?:个|一|档|轮)|只(?:许|能)?跑"
    trial_text = "，".join(clause if re.search(explicit_trials, clause)
                          else _SINGLE_WORKFLOW.sub("", clause) for clause in clauses)
    matches = list(_INDEPENDENT_TRIALS.finditer(trial_text))
    if not matches:
        return ""
    if method == "rfc2544.back_to_back":
        declared = [_BURST_REPETITIONS.fullmatch(match[0]) for match in matches]
        if all(declared):
            counts = {int(match[1] or match[2]) for match in declared if match is not None}
            if len(counts) == 1:
                count = next(iter(counts))
                if (answers or {}).get("burst_repetitions", count) == count:
                    return ""
    return "当前方法无法按需求执行指定次数的独立重复试验"


def _fixed_line_rate_fraction(text: str, match: re.Match) -> bool:
    return bool((match["after"] or match["before"])
                and _LINE_RATE_LOAD_PREFIX.search(text[:match.start()])
                and _LINE_RATE_LOAD_SUFFIX.match(text, match.end()))


def _fraction_pct(fraction: str) -> float:
    value = int(fraction) if fraction.isascii() else "一二三四五六七八九十".index(fraction) + 1
    return value * 10.0


def _add_text_acceptance(fields: dict, key: str, value: float) -> None:
    acceptance = fields.setdefault("acceptance", {})
    if key in acceptance and acceptance[key] != value:
        raise IntentError(f"同一需求中的产品验收阈值 {key} 互相冲突")
    acceptance[key] = value


def parse_requirement(text: str, catalog: dict[str, CatalogEntry]) -> Draft:
    """Parse a Chinese requirement into a :class:`Draft` without guessing."""
    if not isinstance(text, str) or not text.strip():
        raise IntentError("需求文本不能为空")
    raw = text.strip()
    lowered = raw.lower()
    if re.search(_METRIC_HINTS["latency"], lowered) and _LATENCY_PERCENTILE.search(lowered):
        raise IntentError("当前缺少逐包时延分布测量，不能计算或验收要求的时延百分位")
    fields: dict[str, Any] = {}
    assumptions: list[str] = []

    unsupported: tuple[str, ...] = ()
    routes: list[dict[str, Any]] = []
    for label, why, keywords, searches in TOOLKIT_ROUTES:
        if any(keyword in lowered for keyword in keywords):
            routes.append({"label": label, "why": why,
                           "searches": list(searches)})
    if (re.search(r"(?:ping|icmp|rtt|往返|逐跳|每跳)", lowered)
            and re.search(r"时延|延时", lowered)):
        unsupported = tuple(dict.fromkeys((
            *unsupported,
            "ICMP/ping 往返时延或逐跳时延（TestCenter API 没有 IP ICMP echo "
            "对象；替代：仪表单向转发时延、"
            "外部 ping 工具、或 MPLS LSP ping 走 toolkit）",
        )))
    elif re.search(r"(?:ip|三层|l3)[^。，,;；]{0,6}(?:时延|延时)"
                   r"|(?:时延|延时)[^。，,;；]{0,6}(?:ip|三层|l3)", lowered):
        assumptions.append(
            "「IP/三层转发时延」按确认的地址族构造数据流并读取仪表单向全窗统计。"
            "无产品上限时只报告实测；往返或逐跳时延需要其他测法。")

    zero_loss_speed = _zero_loss_speed_request(lowered)
    ambiguous_metric = not zero_loss_speed and any(
        phrase in lowered for phrase in _AMBIGUOUS_METRIC_KEYWORDS)
    explicit_metric = re.search(r"\b(frmol|mfr)\b", lowered)
    method = ("rfc2889.forwarding_rate" if explicit_metric
              else "rfc2544.throughput" if zero_loss_speed
              else None if ambiguous_metric else _detect_test_type(lowered))
    if set(requirement_scope(raw)["metrics"]) == {"throughput", "latency"}:
        method = "rfc2544.latency"
    if explicit_metric:
        fields["metric"] = explicit_metric.group(1)
    elif "最大提供负载" in raw and "转发" in raw:
        fields["metric"] = "frmol"
        method = "rfc2889.forwarding_rate"
    if fields.get("metric") or ambiguous_metric:
        step = _MFR_STEP_RE.search(raw)
        mol = _MOL_RE.search(raw)
        if step and fields.get("metric") != "frmol":
            fields["mfr_step_fps"] = int(step.group(1))
        if mol:
            fields["mol_fps"] = int(mol.group(1))
    if "双向" in raw or re.search(r"\bbidirectional\b", lowered):
        fields["direction"] = "bidirectional"
    entry = catalog.get(method) if method else None
    if method is not None and entry is not None:
        fields["test_type"] = method
        matched = ("零丢包条件下的最高速率"
                   if zero_loss_speed and method == "rfc2544.throughput"
                   else _matched_keyword(lowered, method))
        assumptions.append(
            f"方法选择：按关键词「{matched}」判定为 `{method}`；如意图不同请显式说明"
            "（RFC2544 吞吐是零丢包最大速率搜索，RFC2889 转发速率是给定负载下的测量）")

    chassis = _parse_chassis(raw)
    if chassis is not None:
        fields["chassis"] = chassis

    tx_port, rx_ports, port_note, ports_unlabelled = _parse_ports(raw)
    if tx_port is not None:
        fields["tx_port"] = tx_port
    if rx_ports:
        fields["rx_ports"] = rx_ports
    if port_note:
        assumptions.append(port_note)

    if rx_ports and any(word in lowered for word in ("抓包", "capture", "pcap")):
        fields["capture_ports"] = list(rx_ports)
        assumptions.append(
            "需求提到抓包，默认抓取所有 RX 端口；只抓部分端口时请显式给出 capture_ports")

    ipv6 = requirement_scope(raw).get("address_family") == "ipv6"
    traffic_text = _IP_ENDPOINT.sub("", raw) if ipv6 else raw
    mac_values = _parse_macs(traffic_text)
    if mac_values["src"] is not None:
        fields["src_mac"] = mac_values["src"]
        assumptions.append("按需求关键字识别源 MAC（src_mac）")
    if mac_values["dst"] is not None:
        fields["dst_mac"] = mac_values["dst"]
        assumptions.append("按需求关键字识别目的 MAC（dst_mac）")
    if mac_values["unknown"]:
        if "src_mac" not in fields:
            fields["src_mac"] = mac_values["unknown"][0]
        if "dst_mac" not in fields and len(mac_values["unknown"]) > 1:
            fields["dst_mac"] = mac_values["unknown"][1]
        assumptions.append(
            "未标注源/目的的关键字 MAC 按出现顺序解释；建议显式写“源 MAC”“目的 MAC”")

    broadcast = re.sub(r"广播域|\bbroadcast domain\b", "", lowered)
    if "dst_mac" not in fields and any(
            word in broadcast for word in ("广播", "泛洪", "broadcast")):
        fields["dst_mac"] = "ff:ff:ff:ff:ff:ff"
        assumptions.append(
            "需求提到广播/泛洪：目的 MAC 使用广播，本次测的是泛洪转发，不是单播 FDB 转发")

    vlan_match = _VLAN_RE.search(raw)
    if vlan_match:
        vlan_id = int(vlan_match.group(1))
        if 1 <= vlan_id <= 4094:
            fields["vlan_id"] = vlan_id
            assumptions.append(f"按需求配置 VLAN ID {vlan_id}")
        else:
            assumptions.append(f"需求中的 VLAN ID {vlan_id} 超出 1..4094，已忽略")

    ip_values = [value for value in _IPV4_RE.findall(raw)
                 if chassis is None or value != chassis]
    labeled_ips = _ip_endpoints(raw)
    if ipv6 or labeled_ips:
        fields.update(labeled_ips)
    elif ip_values:
        fields["src_ip"] = ip_values[0]
        if len(ip_values) > 1:
            fields["dst_ip"] = ip_values[1]
            assumptions.append("需求中的 IPv4 按出现顺序解释为 src_ip / dst_ip")
        else:
            fields.pop("src_ip")
            assumptions.append("需求只给出一个 IPv4 地址，无法确定源/目的，已忽略")

    ttl_match = _TTL_RE.search(raw)
    if ttl_match and "src_ip" in fields:
        ttl = int(ttl_match.group(1))
        if 1 <= ttl <= 255:
            fields["ip_ttl"] = ttl
            assumptions.append(f"按需求配置 IPv4 TTL {ttl}")

    frame_sizes = sorted({int(item) for item in _FRAME_UNIT_RE.findall(traffic_text)}
                         | {int(item) for item in _FRAME_RE.findall(traffic_text)})
    if frame_sizes:
        fields["frame_sizes"] = frame_sizes

    range_match = _FRAME_RANGE_RE.search(raw)
    if range_match is not None:
        low, high = int(range_match.group(1)), int(range_match.group(2))
        if 64 <= low < high <= 9216:
            base_sizes = (entry.execution.frame_sizes_bytes
                          if entry is not None and entry.execution is not None
                          else RFC_FRAME_SIZES)
            expanded = sorted({int(size) for size in base_sizes if low <= int(size) <= high})
            if expanded:
                fields["frame_sizes"] = expanded
                assumptions.append(
                    f"需求给出帧长区间 {low}..{high} B，按方法卡/RFC 档位展开为 "
                    f"{', '.join(str(size) for size in expanded)} B")
            else:
                assumptions.append(
                    f"需求帧长区间 {low}..{high} B 内没有可用的方法卡档位，保留原解析结果")

    duration = _parse_duration(raw)
    if duration is not None:
        fields["duration_sec"] = duration
    if method == "rfc2544.back_to_back":
        repetitions = _BURST_REPETITIONS.search(lowered)
        if repetitions:
            fields["burst_repetitions"] = int(repetitions[1] or repetitions[2])

    minimums = set()
    floor_matches = []
    if re.search(_METRIC_HINTS["throughput"], lowered):
        for match in _LINE_RATE_PERCENT_RE.finditer(raw):
            if (_LINE_RATE_UNSUPPORTED_OPERATOR.search(raw[:match.start()])
                    or re.match(r"\s*(?:以下|以内)", raw[match.end():])):
                raise IntentError(
                    "当前吞吐线速验收只支持含等号的最低门槛，无法解释给出的比较方向")
    for match in _LINE_RATE_MINIMUM.finditer(raw):
        fraction = match["after"] or match["before"]
        if _fixed_line_rate_fraction(raw, match):
            continue
        if (fraction and (_LINE_RATE_UNSUPPORTED_OPERATOR.search(raw[:match.start()])
                          or re.match(r"\s*(?:以下|以内)", raw[match.end():]))):
            raise IntentError("当前吞吐线速验收只支持含等号的最低门槛，无法解释给出的比较方向")
        floor_matches.append(match)
        if fraction is None:
            minimums.add(float(match["percent"] or match["line_percent"]))
        else:
            minimums.add(_fraction_pct(fraction))
    if len(minimums) > 1:
        raise IntentError("需求文本中的吞吐线速百分比最低验收门槛互相冲突")
    rate_text = raw
    labeled_speeds = list(_EXPLICIT_LINK_SPEED.finditer(raw))
    if labeled_speeds:
        scales = {"": 1, "k": 1e3, "m": 1e6, "g": 1e9, "t": 1e12}
        speeds = {float(match[1]) * scales[(match[2] or "").lower()]
                  for match in labeled_speeds}
        if len(speeds) != 1:
            raise IntentError("需求中列出不同链路速率，当前百分比验收需要统一的已确认速率")
        fields["link_speed_bps"] = speeds.pop()
    if minimums:
        minimum = next(iter(minimums))
        if not 0 <= minimum <= 100:
            raise IntentError("吞吐线速百分比最低验收门槛必须为 0..100")
        fields.setdefault("acceptance", {})["throughput_min_pct"] = minimum
        for match in reversed(floor_matches):
            rate_text = rate_text[:match.start()] + rate_text[match.end():]
    rate_text = _EXPLICIT_LINK_SPEED.sub("", rate_text)
    if method == FRAME_LOSS_CURVE:
        for setting in (*_CURVE_STEP.findall(raw), *_CURVE_END.findall(raw)):
            if float(setting) != 10:
                fields["rate_key"] = "rate_pct"
                fields["rate_min"] = fields["rate_max"] = float(setting)
                break
        rate_text = _CURVE_END.sub("", _CURVE_STEP.sub("", rate_text))
    rate = _parse_rate(rate_text)
    if rate is not None and fields.get("metric") not in {"mfr", "frmol"}:
        if method == "rfc2889.forwarding_rate":
            if not _FULL_MESH.search(lowered):
                assumptions.append(FORWARDING_CARD_LOAD_ASSUMPTION)
        elif method in {"rfc2544.back_to_back", "rfc2544.frame_loss_rate"}:
            fields["rate_key"] = rate[0]
            fields["rate_min"] = fields["rate_max"] = rate[1]
            assumptions.append("按需求显式速率执行单一负载点")
        elif method == FRAME_LOSS_CURVE:
            if (rate != ("rate_pct", 100.0) or re.search(
                    r"固定\s*(?:负载|速率|\d+\s*%)|定速|单点|\bfixed\s+(?:load|rate)\b",
                    lowered)):
                fields["rate_key"] = rate[0]
                fields["rate_min"] = fields["rate_max"] = rate[1]
        elif method == "rfc2544.throughput" and entry is not None and entry.execution is not None:
            card = entry.execution
            if rate[0] == card.rate_key and rate[1] > card.rate_min:
                fields["rate_key"], fields["rate_max"] = rate
                assumptions.append("吞吐为搜索型指标，显式速率按搜索上界 rate_max 解释")
            else:
                assumptions.append("吞吐为搜索型指标，需求中的速率不直接作为边界；范围采用方法卡默认")
        else:
            assumptions.append("检测到速率，但测试类型尚未确定；确定方法卡后再解析速率")

    loss_limits = list(_LOSS_MAX_RE.finditer(lowered))
    if loss_limits:
        for match in loss_limits:
            _add_text_acceptance(fields, "loss_pct_max", float(match[1]))
    elif method and _ZERO_LOSS_REQUIREMENT.search(lowered):
        fields.setdefault("acceptance", {})["loss_pct_max"] = 0.0

    pending_latency = []
    only_missing_unit = True
    if method == "rfc2544.latency":
        for field, number, unit in _latency_limits(lowered):
            if field and unit:
                _add_text_acceptance(fields, field, number * _TIME_UNITS[unit])
            else:
                label = {"latency_avg_us_max": "平均时延", "latency_max_us_max": "最大时延"}
                missing = [] if field else ["平均值还是最大值"]
                only_missing_unit = only_missing_unit and field is not None and unit is None
                if not unit:
                    missing.append("时间单位")
                pending_latency.append(f"{label.get(field, '时延')}上限 {number:g}{unit or ''}"
                                       f" 还需确认{'、'.join(missing)}")
    fields["notes"] = f"原始需求：{raw[:400]}"
    if entry is not None and entry.execution is not None:
        execution = entry.execution
        if "frame_sizes" not in fields:
            sizes = ", ".join(str(size) for size in execution.frame_sizes_bytes)
            assumptions.append(f"帧长采用方法卡默认：{sizes} B")
        if "duration_sec" not in fields:
            assumptions.append(f"单轮时长采用方法卡默认：{execution.trial_duration_sec:g} s")
        if method == FRAME_LOSS_CURVE and "rate_key" not in fields:
            assumptions.append("每个帧长从 100% 逐档降至 10%，连续两档零丢帧时结束")
        elif method != "rfc2889.forwarding_rate" and "rate_key" not in fields:
            assumptions.append(
                f"速率采用方法卡默认：{execution.rate_key} "
                f"{execution.rate_min:g}..{execution.rate_max:g}"
            )
        if entry.feasibility == "partial":
            assumptions.append("方法卡可行性为 partial，报告会标注能力缺口")

    questions = _build_questions(fields, method, catalog,
                                 metric_ambiguous=ambiguous_metric,
                                 ports_unlabelled=ports_unlabelled)
    if (method == "rfc2889.forwarding_rate" and fields.get("link_speed_bps") is None
            and re.search(r"percentage|线速(?:比例|百分比|占比)|占线速", lowered)
            and not any(question.field == "link_speed_bps" for question in questions)):
        questions.append(Question("link_speed_bps", "收发口已确认的链路速率是多少？",
                                  "按方向把正确转发的帧率换算成线速占比", "1000000000"))
    needs_latency_limit = re.search(
        r"(?:时延|延时|latency)\s*(?:不得超过|不超过|小于等于|<=|≤|上限)"
        r"|(?:时延|延时)[^。，；,;]{0,16}(?:合格|达标|才算通过)", lowered)
    latency_criteria = {"latency_avg_us_max", "latency_max_us_max"}
    if pending_latency:
        questions.append(Question(
            "latency_unit" if only_missing_unit else "acceptance",
            "；".join(pending_latency) + "？", "保留原数值与统计口径，按已确认的单位换算为微秒",
            "ms" if only_missing_unit else '{"latency_avg_us_max":100}'))
    elif (method == "rfc2544.latency" and needs_latency_limit
            and latency_criteria.isdisjoint(fields.get("acceptance", {}))):
        questions.append(Question(
            "acceptance", "时延上限是平均值还是最大值？上限是多少，单位是什么？",
            "两种统计口径不能替代", '{"latency_avg_us_max":100} 或 {"latency_max_us_max":100}'))

    return Draft(requirement=raw, fields=fields, questions=tuple(questions),
                 assumptions=tuple(assumptions), unsupported=unsupported,
                 toolkit_routes=tuple(routes))


def render_questions_md(draft: Draft) -> str:
    """Render the clarification questions as a Chinese markdown file."""
    lines = ["# 需求澄清", "", "## 原始需求", "", f"> {draft.requirement}", ""]
    if draft.fields.get("test_type"):
        lines += [f"将使用方法：`{draft.fields['test_type']}`（如不符请显式说明）", ""]
    if draft.toolkit_routes:
        lines += [
            "## 厂商能力查找", "",
            "下列检索词用于定位可用厂商样例和配方；目录命中仅供能力判断。", "",
        ]
        for item in draft.toolkit_routes:
            lines.append(f"- **{item['label']}**：{item['why']}")
            lines.append("  - 建议检索：" + "、".join(
                f"`{name}`" for name in item["searches"]))
        lines += ["", "通过编排入口进行一轮只读能力查找。", ""]
        lines.append("")
    if draft.unsupported:
        lines += [
            "## 能力边界（无法执行）", "",
            "当前 thin v0 的 8 个工具不具备以下能力，本次需求不能伪装成可执行：",
            "",
        ]
        lines += [f"- {label}" for label in draft.unsupported]
        lines += ["", "可执行范围见 `stc-orchestrator list-tests`。", ""]
    if draft.questions:
        lines += ["## 待确认问题", ""]
        for index, question in enumerate(draft.questions, start=1):
            lines.append(f"{index}. **{question.field}**：{question.question}")
            lines.append(f"   - 为什么需要：{question.why}")
            lines.append(f"   - 示例答案：`{question.example}`")
            if question.options:
                lines.append(f"   - 可选值：{', '.join(question.options)}")
        lines.append("")
    elif not draft.unsupported and not draft.toolkit_routes:
        lines += ["需求已足够完整，可以直接生成用例。", ""]
    if draft.assumptions:
        lines += ["## 当前假设（不阻塞执行）", ""]
        lines += [f"- {item}" for item in draft.assumptions]
        lines.append("")
    lines += [
        "## 下一步", "",
        "把答案写成 JSON 对象（字段名与上面一致），然后运行：", "",
        "```",
        "stc-orchestrator run --requirement <需求文件> --answers <answers.json> --fake",
        "```",
        "",
        "先用 `--fake` 做一次 DRY-RUN，确认用例与参数无误后再接真机。",
        "",
    ]
    return "\n".join(lines)


def render_toolkit_plan(draft: Draft,
                        answers: dict[str, Any] | None = None) -> str:
    """Render the toolkit-route execution plan (no RFC method card involved)."""
    lines = ["# toolkit 执行计划（无 8 工具方法卡）", "",
             "## 原始需求", "", f"> {draft.requirement}", ""]
    if draft.toolkit_routes:
        lines += ["## 能力与 API 依据", ""]
        for item in draft.toolkit_routes:
            lines += [f"### {item['label']}", "", item["why"], "",
                      "建议检索：" + "、".join(
                          f"`{name}`" for name in item["searches"]), ""]
    lines += ["## 执行步骤（toolkit 16 工具）", ""]
    lines += [f"{index}. {step}"
              for index, step in enumerate(TOOLKIT_STEPS, 1)]
    lines.append("")
    if answers:
        lines += ["## 已确认参数", "", "```json",
                  json.dumps(answers, ensure_ascii=False, indent=2), "```", ""]
    if draft.assumptions:
        lines += ["## 假设（未确认）", ""]
        lines += [f"- {item}" for item in draft.assumptions]
        lines.append("")
    lines += ["## 边界", "",
              "- 这条路线不产生 RFC 方法卡的 PASS/FAIL 判定，结论要按 API 实测证据判定。",
              "- 真机前先跑 `toolkit/scripts/verify_api.py` 解锁 toolkit 闸门；"
              "否则 native 操作返回 E_NOT_IMPLEMENTED。",
              "- 每次生成 Tcl 先用 `dry_run=true` 看 lint，再执行。", ""]
    return "\n".join(lines)


def _detect_test_type(lowered: str) -> str | None:
    measurement = _LOSS_CEILING_RE.sub("", lowered)
    section = _RFC2544_SECTION.search(lowered)
    if ((section and section[1] == "3") or _FLR_CURVE.search(measurement)
            or FRAME_LOSS_CURVE in measurement):
        return FRAME_LOSS_CURVE
    for method_id, keywords in _TEST_TYPE_KEYWORDS:
        if any(keyword in measurement for keyword in keywords):
            if (method_id == "rfc2544.frame_loss_rate" and _STRICT_RFC.search(lowered)
                    and re.search(r"rfc\s*2544", lowered)):
                return FRAME_LOSS_CURVE
            return method_id
    return None


def _zero_loss_speed_request(lowered: str) -> bool:
    if not _ZERO_LOSS_SPEED.search(lowered) or _FLR_MEASUREMENT.search(lowered):
        return False
    return _detect_test_type(lowered) in {None, "rfc2544.throughput", "rfc2544.latency"} and not (
        re.search(_METRIC_HINTS["mfr"], lowered) or re.search(_METRIC_HINTS["frmol"], lowered)
    )


def required_method(scope: dict[str, Any]) -> str | None:
    """Resolve the method covering a structured metric, where available."""
    metrics = set(scope["metrics"])
    if metrics == {"throughput", "latency"}:
        return "rfc2544.latency"
    if len(metrics) != 1:
        return None
    return {
        "throughput": "rfc2544.throughput", "latency": "rfc2544.latency",
        "frame_loss": "rfc2544.frame_loss_rate", "back_to_back": "rfc2544.back_to_back",
        "mfr": "rfc2889.forwarding_rate", "frmol": "rfc2889.forwarding_rate",
        "address_caching_capacity": "rfc2889.address_caching_capacity",
        "address_learning_rate": "rfc2889.address_learning_rate",
        "forwarding_rate_curve": "rfc2889.forwarding_rate",
    }.get(next(iter(metrics)))


def resolve_method(inferred: str | None, scope: dict[str, Any],
                   answers: dict[str, Any] | None) -> str | None:
    """Use explicit requirements before a tentative keyword match."""
    values = answers or {}
    explicit = values.get("test_type")
    method = required_method(scope)
    if set(scope["metrics"]) == {"throughput", "latency"} and explicit in {
            None, "rfc2544.throughput", "rfc2544.latency"}:
        return method
    if explicit:
        return explicit
    if inferred == FRAME_LOSS_CURVE and method == "rfc2544.frame_loss_rate":
        return inferred
    if values.get("requirements", {}).get("metrics") and method:
        return method
    return inferred or method


def metric_conflict(scope: dict[str, Any], metric: Any) -> str:
    """Check an explicit shorthand metric against the required metric set."""
    if metric is None:
        return ""
    selected = _normalise_metric(metric)
    if selected is None or (scope["metrics"] and selected not in scope["metrics"]):
        return f"metric={metric!r} 与需求指标不一致：{', '.join(scope['metrics'])}"
    return ""


def _matched_keyword(lowered: str, method_id: str) -> str:
    for candidate, keywords in _TEST_TYPE_KEYWORDS:
        if candidate != method_id:
            continue
        for keyword in keywords:
            if keyword in lowered:
                return keyword
    return method_id


def _parse_chassis(raw: str) -> str | None:
    """Only an explicitly labelled chassis counts; a bare IPv4 may be the DUT."""
    keyword = _CHASSIS_RE.search(raw)
    if keyword is not None:
        return keyword.group(1)
    return None


def _parse_ports(raw: str) -> tuple[str | None, list[str], str | None, bool]:
    """Parse ports; an unlabelled order is an assumption, not a fact."""
    locations = list(dict.fromkeys(_LOCATION_RE.findall(raw)))
    tx_match = _TX_RE.search(raw)
    rx_matches = list(dict.fromkeys(match.group(1) for match in _RX_RE.finditer(raw)))
    if tx_match is not None:
        tx_port = tx_match.group(1)
        if rx_matches:
            return tx_port, rx_matches, None, False
        others = [item for item in locations if item != tx_port]
        if others:
            return tx_port, others, None, False
        return tx_port, [], None, False
    if not locations:
        return None, [], None, False
    return (locations[0], locations[1:],
            "端口未标注发送/接收，按出现顺序解释（可回答 port_orientation 纠正）", True)


def _parse_duration(raw: str) -> float | None:
    minutes = _MINUTE_RE.search(raw)
    if minutes is not None:
        return float(minutes.group(1)) * 60.0
    seconds = _DURATION_RE.search(raw)
    if seconds is not None:
        return float(seconds.group(1))
    return None


#: Words that describe the link/device speed, not the offered load.
_LINK_SPEED_CONTEXT = ("交换机", "链路", "接口", "端口速率", "带宽", "设备")


def _rate_is_link_speed(raw: str, start: int) -> bool:
    before = raw[max(0, start - 14):start]
    return any(word in before for word in _LINK_SPEED_CONTEXT)


def _parse_rate(raw: str) -> tuple[str, float] | None:
    for regex, key, scale in (
        (_FPS_RE, "rate_fps", 1.0),
        (_GBPS_RE, "rate_l2_bps", 1e9),
        (_MBPS_RE, "rate_l2_bps", 1e6),
        (_PCT_RE, "rate_pct", 1.0),
    ):
        for match in regex.finditer(raw):
            if _rate_is_link_speed(raw, match.start()):
                continue
            before = re.split(r"[,，;；。]", raw[:match.start()])[-1]
            after = raw[match.end():match.end() + 8]
            if key == "rate_pct" and (
                    re.match(r"\s*(?:的)?(?:丢包|丢帧|loss)", after, re.I)
                    or re.search(r"(?:丢包(?:率)?|丢帧(?:率)?|loss(?: rate)?|阈值)"
                                 r"\s*(?:不得超过|小于等于|不超过|低于|小于|少于|<=|≤|<|=|:|：)?"
                                 r"\s*$", before, re.I)):
                continue
            return key, float(match.group(1)) * scale
    for match in _LINE_RATE_MINIMUM.finditer(raw):
        if _fixed_line_rate_fraction(raw, match):
            return "rate_pct", _fraction_pct(match["after"] or match["before"])
    if "线速" in raw:
        return "rate_pct", 100.0
    return None


def _normalise_metric(value: Any) -> str | None:
    """Accept a metric code or an unambiguous Chinese phrase."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text in {*_METRIC_TO_TEST_TYPE, "address_caching_capacity", "address_learning_rate",
                "forwarding_rate_curve", MAC_LEARNING_FUNCTION}:
        return text
    matches = [key for key, words in (
        ("throughput", ("throughput", "吞吐", "零丢包", "不丢包")),
        ("frmol", ("frmol", "满载时每秒能转发", "满载时的转发")),
        ("mfr", ("mfr", "各档负载中的最高", "多个负载点的峰值")),
    ) if any(word in text for word in words)]
    if "最大提供负载" in text and "转发" in text and "frmol" not in matches:
        matches.append("frmol")
    return matches[0] if len(matches) == 1 else None


def _build_questions(fields: dict[str, Any], method: str | None,
                     catalog: dict[str, CatalogEntry], *,
                     metric_ambiguous: bool = False,
                     ports_unlabelled: bool = False) -> list[Question]:
    questions: list[Question] = []
    if "test_type" not in fields:
        if metric_ambiguous:
            broadcast = fields.get("dst_mac") == "ff:ff:ff:ff:ff:ff"
            questions.append(Question(
                field="metric",
                question=("你想测广播不丢包时最快能发多少（吞吐），仪表满载时每秒能转发多少帧"
                          "（FRMOL），还是各档负载中的最高转发帧率（MFR）？"
                          "当前能自动测第一种，观察一个接收口。"
                          if broadcast
                          else "「最大转发速率」指哪一种指标？"),
                why=("吞吐量取零丢包的最高速率。FRMOL 在仪表提供最大负载时数每秒正确转发的帧，"
                     "允许出现丢帧。MFR 取多个负载点实际转发帧率的峰值。"
                     "见 RFC 2889 §5.1.4.2。"),
                example="" if broadcast else "throughput",
                options=tuple(_METRIC_TO_TEST_TYPE),
            ))
        elif "throughput_min_pct" in fields.get("acceptance", {}):
            minimum = fields["acceptance"]["throughput_min_pct"]
            questions.append(Question(
                field="test_type",
                question=f"{minimum:g}% 线速是零丢包吞吐的实际验收下限，还是发流时的设定负载？",
                why="仪表设定负载与实际测得的吞吐率是两个不同的数值",
                example="rfc2544.throughput",
            ))
        else:
            supported = sorted(
                method_id for method_id, entry in catalog.items()
                if entry.feasibility == "supported"
            )
            options = tuple(supported) or tuple(sorted(catalog))
            questions.append(Question(
                field="test_type",
                question="本次要测哪一类性能指标？",
                why="方法卡决定后续步骤、参数与通过判据",
                example="rfc2544.throughput",
                options=options,
            ))
    if "chassis" not in fields:
        questions.append(Question(
            field="chassis",
            question="测试仪表的机箱地址是什么？",
            why="stc_discover 需要机箱 IPv4 或主机名",
            example="",
        ))
    if "tx_port" not in fields:
        questions.append(Question(
            field="tx_port",
            question="发送端口是哪个？",
            why="stc_reserve/stc_apply 需要 slot/port/index 格式",
            example="1/1/1",
        ))
    if "rx_ports" not in fields:
        questions.append(Question(
            field="rx_ports",
            question="接收端口是哪个？",
            why="没有接收端口就无法统计 rx_frames，也就没有丢包证据",
            example="1/1/2",
        ))
    if (ports_unlabelled and fields.get("direction") != "bidirectional"
            and "tx_port" in fields and "rx_ports" in fields):
        questions.append(Question(
            field="port_orientation",
            question="两个端口哪个是发送口？",
            why="端口出现顺序不等于流量方向；方向错了会把 DUT 两侧测反",
            example="第一个端口是发送口",
            options=("第一个端口是发送口（按出现顺序）", "第二个端口是发送口"),
        ))
    questions.extend(_measurement_questions(fields))
    return questions


def _measurement_questions(fields: dict[str, Any], *,
                           require_link_speed: bool = True) -> list[Question]:
    """Additional inputs required by the chosen measurement and topology."""
    questions: list[Question] = []
    acceptance = fields.get("acceptance")
    if (require_link_speed and fields.get("test_type") in {
            "rfc2544.throughput", "rfc2544.latency"
    } and isinstance(acceptance, dict) and "throughput_min_pct" in acceptance
            and fields.get("link_speed_bps") is None):
        questions.append(Question(
            field="link_speed_bps",
            question="参与验收的端口链路速率是多少（bps）？",
            why="按实收帧数和仪表发送时长计算吞吐百分比，需要已确认的链路速率；双向须同速",
            example="1000000000",
        ))
    bidirectional = (fields.get("direction") == "bidirectional"
                     or fields.get("topology") == "two_port_bidirectional")
    unicast = bidirectional or fields.get("metric") in {"mfr", "frmol"}
    if fields.get("metric") == "mfr" and fields.get("mfr_step_fps") is None:
        questions.append(Question(
            field="mfr_step_fps",
            question="MFR 扫描每端口递增多少帧/秒？",
            why="从零丢包吞吐点逐步扫描到实测最大提供负载",
            example="10000",
        ))
    if unicast and not fields.get("src_mac"):
        questions.append(Question(
            field="src_mac", question="第一端口的单播 MAC 是什么？",
            why="用两个不同的源地址建立 DUT 学习并检查正确目的端口",
            example="02:00:00:00:00:01",
        ))
    if not fields.get("dst_mac") and unicast:
        questions.append(Question(
            field="dst_mac", question="第二端口的单播 MAC 是什么？",
            why="学习帧以此为源地址，测量帧以此为目的地址",
            example="02:00:00:00:00:02",
        ))
    elif not fields.get("dst_mac"):
        questions.append(Question(
            field="dst_mac",
            question="目的 MAC 用单播还是广播？",
            why="广播目的 MAC 测的是泛洪；要验证单播 FDB 转发，必须给出 DUT 侧的单播目的 MAC",
            example="00:10:94:00:00:02 或 broadcast",
            options=("提供单播目的 MAC", "使用广播（泛洪测试）"),
        ))
    if bidirectional and fields.get("src_ip"):
        for field, label in (("reverse_src_mac", "源"), ("reverse_dst_mac", "目的")):
            if not fields.get(field):
                questions.append(Question(
                    field=field, question=f"反向 IP 流的{label} MAC 是什么？",
                    why="反向流的二层地址需要按 DUT 两侧实际连接填写",
                    example="02:00:00:00:00:03",
                ))
    return questions


def _parse_macs(raw: str) -> dict[str, Any]:
    """Split MAC addresses by nearby 源/目的 keywords, keeping order as fallback."""
    src = None
    dst = None
    unknown: list[str] = []
    for match in _MAC_RE.finditer(raw):
        value = _normalize_mac(match.group(0))
        before = raw[max(0, match.start() - 12):match.start()].lower()
        if any(key in before for key in ("源", "src", "source")):
            src = src or value
        elif any(key in before for key in ("目的", "dst", "dest", "destination")):
            dst = dst or value
        else:
            unknown.append(value)
    return {"src": src, "dst": dst, "unknown": unknown}



def _normalize_mac(value: str) -> str:
    """Normalise colon/dash/dot MAC forms to lower-case colon form."""
    text = value.strip()
    if "." in text:
        groups = text.split(".")
        if len(groups) == 6:
            return ":".join(part.lower() for part in groups)
        return ":".join(f"{part[0:2]}:{part[2:4]}".lower() for part in groups)
    return text.lower().replace("-", ":")
