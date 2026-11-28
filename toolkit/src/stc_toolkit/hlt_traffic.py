"""Vendor traffic operations using the existing HLT port session."""
from __future__ import annotations

import re
from ipaddress import IPv6Address
from typing import TYPE_CHECKING, Any

from .hlt_errors import _error
from .tclparse import split_tcl_list

if TYPE_CHECKING:
    from .hltapi import HltSession

_IPV6_FIELDS = {"ipv6_src_addr", "ipv6_dst_addr", "ipv6_src_mode", "ipv6_dst_mode"}
_MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", re.I)


def line_speed_bps(value: str) -> float:
    """Decode the negotiated PHY LineSpeedStatus reported by TestCenter."""
    match = re.fullmatch(r"(?:SPEED_)?([0-9]+(?:\.[0-9]+)?)\s*([KMGT])(?:BPS|BIT/S|B/S)?",
                         value.strip().upper())
    if not match:
        raise ValueError(f"无法解释端口实际线速 {value!r}")
    return float(match[1]) * 1000 ** ("KMGT".index(match[2]) + 1)


def traffic_profile(attrs: dict[str, Any]) -> str:
    """Identify a vendor option family exercised by the verification script."""
    return "/".join((
        str(attrs.get("l2_encap", "ethernet_ii")), str(attrs.get("l3_protocol", "none")),
        str(attrs.get("l4_protocol", "none")), "pps" if "rate_pps" in attrs else "pct",
        "dscp" if "ip_dscp" in attrs else "no-dscp",
        "pcp" if "vlan_user_priority" in attrs else "no-pcp",
    ))

def traffic_config(self: HltSession, tx: str, rx: str, attrs: dict[str, Any]) -> dict[str, Any]:
    """Create a fixed-length vendor data stream on an explicitly reserved TX port."""
    command = "traffic_config"
    self._port(rx)
    if (not (self.recipe.endswith("traffic") or self.benchmark_configuring)
            or rx == tx or "traffic" in self.active
            or tx in self.generators):
        raise _error("E_HLT_ARGS", "流量配方需要不同的 TX/RX 端口且配置阶段不能启流")
    if len(attrs.keys() & {"rate_pps", "rate_percent"}) != 1:
        raise _error("E_HLT_ARGS", "流量配方必须显式指定一个速率")
    ipv6 = attrs.get("l3_protocol") == "ipv6"
    if self.ipv6_frame_size is not None:
        raise _error("E_HLT_ARGS", "IPv6 配方只覆盖一条单向流")
    if ipv6:
        if ((self.recipe != "traffic" and not self.benchmark_configuring) or self.streams
                or attrs.get("l2_encap", "ethernet_ii") != "ethernet_ii"
                or attrs.keys() & {"ip_src_addr", "ip_dst_addr", "ip_dscp", "vlan_id",
                                   "vlan_user_priority", "l4_protocol", "tcp_src_port",
                                   "tcp_dst_port", "udp_src_port", "udp_dst_port"}
                or not _IPV6_FIELDS <= attrs.keys()
                or attrs["ipv6_src_mode"] != "fixed" or attrs["ipv6_dst_mode"] != "fixed"
                or type(attrs.get("frame_size")) is not int):
            raise _error("E_HLT_ARGS", "IPv6 只支持基础 Ethernet II 单向流和固定 IPv6 地址")
        for field in ("ipv6_src_addr", "ipv6_dst_addr"):
            address = _ipv6_address(attrs[field])
            if (address is None or address.is_multicast or address.is_unspecified
                    or address.is_loopback or address.ipv4_mapped is not None):
                raise _error("E_HLT_ARGS", f"{field} 需要无接口区号的单播 IPv6 地址")
        for field in ("mac_src", "mac_dst"):
            mac = attrs.get(field)
            if not isinstance(mac, str) or not _MAC.fullmatch(mac) or int(mac[:2], 16) & 1:
                raise _error("E_HLT_ARGS", f"{field} 需要显式单播 MAC")
    elif attrs.keys() & _IPV6_FIELDS:
        raise _error("E_HLT_ARGS", "固定 IPv6 地址参数必须用于 IPv6 流")
    profile = traffic_profile(attrs)
    if self.verify and not self.benchmark_configuring and not any(
            profile in item["profiles"] for item in self.profiles
            if _matching_profile(self, item, tx)):
        raise _error("E_UNVERIFIED", f"缺少 {profile} 现场验证；运行 verify_hlt.py")
    result = self._call(command, {
        **self._fields(command, attrs), "port_handle": self._port(tx),
        "mode": "create", "transmit_mode": "continuous", "length_mode": "fixed",
        "disable_signature": 0,
    }, {"stream": "stream_id"})
    if len(split_tcl_list(result.get("stream", ""))) != 1:
        raise _error("E_HLT_EVIDENCE", "traffic_config 未返回 stream_id",
                     raw=result["raw"], state_changed="unknown")
    generator = self._get(self._port(tx), "children-Generator")
    generators = split_tcl_list(generator)
    if len(generators) != 1:
        raise _error("E_HLT_EVIDENCE", f"{tx} 对应生成器数量无法确认",
                     raw=generator, state_changed="unknown")
    if result["stream"] in self.streams:
        raise _error("E_HLT_EVIDENCE", "两个方向返回相同 stream_id",
                     raw=result["raw"], state_changed="unknown")
    if ipv6:
        result["ipv6_readback"] = observe_ipv6_stream(self, result["stream"], attrs)
        self.ipv6_frame_size = attrs["frame_size"]
    if self.recipe.endswith("_traffic") and "rate_percent" in attrs:
        configured_rate = self._get(result["stream"], "PercentageLoad")
        try:
            rate_matches = abs(float(configured_rate) - attrs["rate_percent"]) < 0.001
        except ValueError:
            rate_matches = False
        if not rate_matches:
            raise _error("E_HLT_EVIDENCE", "组合流 PercentageLoad 与请求值不符",
                         raw=str([result["raw"], configured_rate]))
    self.generators[tx] = generators[0]
    self.streams[result["stream"]] = (tx, rx)
    if "rate_percent" in attrs:
        self.percent_streams.add(result["stream"])
    self.configured_profiles.append(profile)
    return result


def _ipv6_address(value: Any) -> IPv6Address | None:
    if not isinstance(value, str) or "%" in value:
        return None
    try:
        return IPv6Address(value)
    except ValueError:
        return None


def observe_ipv6_stream(self: HltSession, stream: str, attrs: dict[str, Any]) -> dict[str, Any]:
    """Prove that HLT created the requested IPv6 header and fixed frame length."""
    children = split_tcl_list(self._get(stream, "children-IPv6"))
    if len(children) != 1:
        raise _error("E_HLT_EVIDENCE", "流未回读唯一的 IPv6 报头", raw=str(children),
                     state_changed="unknown")
    source = self._get(children[0], "sourceAddr")
    destination = self._get(children[0], "destAddr")
    length = self._get(stream, "FixedFrameLength")
    mode = self._get(stream, "FrameLengthMode")
    readback = {"src_ip": source, "dst_ip": destination,
                "frame_size_bytes": length, "frame_length_mode": mode}
    if (_ipv6_address(source) != _ipv6_address(attrs["ipv6_src_addr"])
            or _ipv6_address(destination) != _ipv6_address(attrs["ipv6_dst_addr"])
            or length != str(attrs["frame_size"]) or mode.upper() != "FIXED"):
        raise _error("E_HLT_EVIDENCE", "IPv6 报头或固定帧长实际配置不符", raw=str(readback),
                     state_changed="unknown")
    return {**readback, "frame_size_bytes": int(length)}

def traffic_rate(self: HltSession, tx: str, stream: str, rate_percent: float) -> dict[str, Any]:
    """Modify the scoped stopped stream without rebuilding the protocol session."""
    port = self._port(tx)
    if (not self.recipe.endswith("_traffic") or "traffic" in self.active
            or self.streams.get(stream, (None,))[0] != tx
            or not isinstance(rate_percent, (int, float)) or isinstance(rate_percent, bool)
            or not 0.000001 <= rate_percent <= 100):
        raise _error("E_HLT_ARGS", "修改负载需要已停止的组合配方百分比流")
    if self.verify and not any(
            _matching_profile(self, item, tx) and item.get("rate_modify_verified") is True
            and set(self.configured_profiles) <= set(item["profiles"])
            for item in self.profiles):
        raise _error("E_UNVERIFIED", "缺少此配方原地修改负载的现场证据")
    result = self._call("traffic_config", {"mode": "modify", "port_handle": port,
                                           "stream_id": stream, "rate_percent": rate_percent})
    load = self._get(stream, "PercentageLoad")
    try:
        valid = abs(float(load) - rate_percent) < 0.001
    except ValueError:
        valid = False
    if not valid:
        raise _error("E_HLT_EVIDENCE", "已配置流的 PercentageLoad 未确认达到请求值",
                     raw=str([result["raw"], load]))
    return {**result, "rate_percent": float(load)}

def _matching_profile(self: HltSession, item: dict[str, Any], tx: str | None = None) -> bool:
    return (sorted(self.ports) == item["ports"]
            and (not self.recipe.endswith("_traffic")
                 or (self.protocol_port == item.get("protocol_port")
                     and (tx is None or tx == item.get("tx_port"))
                     and item.get("counter_profile") == "stream+signature-port")))

def traffic_control(self: HltSession, action: str, duration: int | None = None) -> dict[str, Any]:
    """Start/stop only the generators configured by this recipe."""
    if not self.generators or action not in {"run", "stop"}:
        raise _error("E_HLT_ARGS", "缺少流量配置或未知流量控制动作")
    timing = {}
    if action == "run":
        if type(duration) is not int or not 1 <= duration <= 3600:
            raise _error("E_HLT_ARGS", "启流需要 1..3600 整数秒作为仪表停止上限")
        if self.verify and not any(
                _matching_profile(self, item, next(iter(self.generators)))
                and len(self.streams) == item["streams"]
                and item.get("timed_run", {}).get("stopped", {}).get("state") == "STOPPED"
                and set(self.configured_profiles) <= set(item["profiles"])
                for item in self.profiles):
            raise _error("E_UNVERIFIED",
                         "此端口、方向与流量配置缺少定时停止验证，请运行 verify_hlt.py")
        timing["duration"] = duration
        self._call("traffic_control", {"action": "clear_stats",
                                      "port_handle": list(self.ports.values())})
        self.active.add("traffic")
    return self._call("traffic_control", {
        "action": action, "port_handle": [self.ports[port] for port in self.generators],
        **timing,
    })

def traffic_state(self: HltSession) -> dict[str, Any]:
    """Observe Generator.State independently of the HLTAPI command status."""
    states = {port: self._get(handle, "State").upper()
              for port, handle in self.generators.items()}
    if states and all(state == "STOPPED" for state in states.values()):
        self.active.discard("traffic")
    values = set(states.values())
    return {"states": states, "state": next(iter(values)) if len(values) == 1 else "MIXED"}

def traffic_stats(self: HltSession, tx: str, rx: str, stream: str) -> dict[str, Any]:
    """Read stream counters in the vendor stream results keyed list."""
    tx_handle = self._port(tx)
    rx_handle = self._port(rx)
    if self.streams.get(stream) != (tx, rx) or "traffic" in self.active:
        raise _error("E_HLT_ARGS", "需要已观测停止且与两端口配对一致的 stream")
    prefix = f"{tx_handle}.stream.{stream}"
    result = self._call("traffic_stats", {"mode": "streams", "port_handle": tx_handle},
                        {"tx_frames": f"{prefix}.tx.total_pkts",
                         "rx_frames": f"{prefix}.rx.total_pkts",
                         "rx_duplicate_frames": f"{prefix}.rx.duplicate_pkts"})
    try:
        tx_frames, rx_frames, duplicates = (
            int(result[field]) for field in ("tx_frames", "rx_frames", "rx_duplicate_frames"))
    except (KeyError, ValueError) as exc:
        raise _error("E_HLT_EVIDENCE", "stream 结果缺少有效的发送、接收或重复帧计数",
                     raw=result["raw"]) from exc
    unique_rx = rx_frames - duplicates
    if tx_frames <= 0 or not 0 <= duplicates <= rx_frames or unique_rx > tx_frames:
        raise _error("E_HLT_EVIDENCE", "stream 发送帧为零，或收发与重复帧计数矛盾",
                     raw=result["raw"])
    # In this private two-port session exactly one stream is destined to
    # each RX. Corroborate the stream result against the expected port.
    if self.recipe.endswith("_traffic"):
        port_result = _signature_counts(self, tx, rx)
    else:
        port_result = self._call(
            "traffic_stats", {"mode": "aggregate", "port_handle": list(self.ports.values())},
            {"expected_rx": f"{rx_handle}.aggregate.rx.total_pkts",
             "source_tx": f"{tx_handle}.aggregate.tx.total_pkts",
             "source_rx": f"{tx_handle}.aggregate.rx.total_pkts"},
        )
    opposite_tx = next((source for source, target in self.streams.values()
                        if target == tx), None)
    try:
        valid = ((self.recipe.endswith("_traffic")
                  or tx_frames == int(port_result["source_tx"]))
                 and rx_frames == int(port_result["expected_rx"])
                 and (opposite_tx is not None or int(port_result["source_rx"]) == 0))
    except (KeyError, ValueError):
        valid = False
    if not valid:
        raise _error("E_HLT_EVIDENCE", "逐流计数与预期收发端口计数不一致",
                     raw=str([result["raw"], port_result["raw"]]))
    measurement = {**result, "tx_port": tx, "rx_port": rx, "port_result": port_result,
                   "stream": stream,
                   "tx_frames": tx_frames, "rx_frames": rx_frames,
                   "rx_duplicate_frames": duplicates, "rx_unique_frames": unique_rx,
                   "loss_pct": 100.0 * (tx_frames - unique_rx) / tx_frames}
    # GeneratorPortResults.TxDuration is the 5.18 generator-on time in seconds.
    gen_results = split_tcl_list(self._get(self.generators[tx], "children-GeneratorPortResults"))
    measurement["tx_duration_sec"] = (
        self._get(gen_results[0], "TxDuration") if len(gen_results) == 1 else None)
    if stream in self.percent_streams:
        phys = split_tcl_list(self._get(tx_handle, "ActivePhy-targets"))
        speed = self._get(phys[0], "LineSpeedStatus") if len(phys) == 1 else ""
        measurement["tx_line_speed_status"] = speed
        try:
            measurement["tx_line_bps"] = line_speed_bps(speed)
        except ValueError:
            measurement["tx_line_bps"] = None
    if self.ipv6_frame_size is not None and not rx_frames:
        measurement["rx_frame_length_status"] = "NOT_OBSERVED_NO_RX"
    elif self.ipv6_frame_size is not None:
        analyzer_result = _analyzer_result(self, rx)
        observed = {field: self._get(analyzer_result, field)
                    for field in ("MinFrameLength", "MaxFrameLength")}
        measurement["rx_frame_length"] = observed
        if set(observed.values()) != {str(self.ipv6_frame_size)}:
            measurement["measurement_gap"] = "预期接收端口未证实 IPv6 实际帧长"
    return measurement


def _analyzer_result(self: HltSession, port: str) -> str:
    analyzer = split_tcl_list(self._get(self._port(port), "children-Analyzer"))
    children = (split_tcl_list(self._get(analyzer[0], "children-AnalyzerPortResults"))
                if len(analyzer) == 1 else [])
    if len(children) != 1:
        raise _error("E_HLT_EVIDENCE", f"{port} 缺少唯一 AnalyzerPortResults", raw=str(children))
    return children[0]

def _signature_counts(self: HltSession, tx: str, rx: str) -> dict[str, Any]:
    """Read only data signatures on both analyzers while protocol packets are present."""
    counts = {}
    for port in (tx, rx):
        counts[port] = self._get(_analyzer_result(self, port), "SigFrameCount")
    return {"source_rx": counts[tx], "expected_rx": counts[rx],
            "raw": counts, "source": "AnalyzerPortResults.SigFrameCount"}

