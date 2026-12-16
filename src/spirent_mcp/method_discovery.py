"""Small catalog views. The caller selects a method and supplies structured settings."""
from __future__ import annotations

from .methodology_models import FIELDS, default_value, inventory, metadata, setting_specs

_RFC_TOOLS = {
    "RFC2544THROUGHPUT": "throughput",
    "RFC2544BACKTOBACK": "back_to_back",
    "RFC2544FRAMELOSS": "frame_loss",
    "RFC2544LATENCY": "latency",
    "RFC2889FORWARDINGRATE": "forwarding",
    "RFC2889MFR": "max_forwarding",
    "RFC2889ADDRCACHECAPACITY": "addr_caching",
    "RFC2889ADDRLEARNRATE": "addr_learning",
}
_RECIPES = {
    "RFC2889BROADCASTFORWARDING": "broadcast_forwarding",
    "RFC2889EFF": "errored_frames_filtering",
}
# Vocabulary of the catalog, not a parser for test requests.
_ALIASES = {
    "吞吐量": "throughput", "背靠背": "backtoback", "丢帧率": "frameloss",
    "丢包率": "frameloss", "广播转发": "broadcastforwarding",
    "接入速率": "rate", "会话建立速率": "rate", "邻居规模": "scale",
    "地址缓存容量": "addrcachecapacity", "地址学习速率": "addrlearnrate",
    "固定实例数": "fixedcount", "固定负载": "fixedload",
}


def _compact(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _routes(topic: str, matches: dict) -> list[dict]:
    local = topic.removeprefix("ospfv2").removeprefix("ospf")
    if local in {"fib", "fib容量", "fib最大容量", "fib容量搜索", "fib最大容量搜索", "#27"}:
        return [
            {"tool": "stc_api", "kind": "ospf_fib_search", "scope": "OSPFv2 FIB 容量搜索（离线）"},
            {"tool": "stc_protocol", "protocol": "ospf_fib", "scope": "固定前缀数验证（离线）"},
        ]
    if topic != local and local in {"收敛", "撤路", "撤路收敛"}:
        return [{"tool": "stc_protocol", "protocol": "ospf_convergence",
                 "scope": "撤路收敛（离线）"}]
    if topic in {"bgp", "ospf", "ospfv2", "dhcp", "dhcpv4"}:
        return [{"tool": "stc_protocol", "protocol": topic.split("v")[0], "scope": "基础仿真"}]
    if topic in {"普通广播", "vlan隔离", "固定流量"}:
        return [{"tool": "stc_traffic"}]
    routes = []
    if topic in {"http", "rfc3511", "3511", "#29"}:
        routes.append({"tool": "stc_protocol", "protocol": "http",
                       "scope": "HTTP 分阶段负载（离线），无 RFC 3511 自动寻峰"})
    if topic in {"#29", "rfc3918", "3918", "igmpv2", "rfc3918入组时延", "igmpv2入组离组"}:
        routes.append({"tool": "stc_api", "kind": "igmpv2_join_leave",
                       "scope": "IGMPv2 入离组时延"})
    for key in matches:
        if key in _RFC_TOOLS:
            routes.append({"tool": "stc_rfc" + key[3:7], "test_type": _RFC_TOOLS[key]})
        elif key in _RECIPES:
            routes.append({"tool": "stc_api", "kind": _RECIPES[key]})
    return routes


def search_packages(query: str) -> dict:
    """Match a key, a case, or an intersection of short catalog terms."""
    catalog = inventory()
    query = query.strip()
    topic = _compact(query)
    if query.upper() in catalog:
        matches = {query.upper(): catalog[query.upper()]}
    elif query.startswith("#") and query[1:].isdecimal():
        case = query[1:].zfill(2)
        topic = "#" + case
        matches = {k: v for k, v in catalog.items() if case in v.get("cases", ())}
    else:
        for term, alias in _ALIASES.items():
            query = query.replace(term, f" {alias} ")
        words = ["rate" if w == "速率" else w for w in map(_compact, query.split()) if w]
        if not words:
            raise ValueError("Specify a methodology key, topic, #NN or *")
        scores = {}
        for key, item in catalog.items():
            title = _compact(item["title"])
            names = (_compact(key), title)
            group = _compact(item["group"])
            # Subsequent sentences often explain why another protocol doesn't apply.
            subject = _compact(item["scope"].partition("。")[0])
            if item["group"] == "接入协议":
                names += ("速率" if key.endswith("RATE") else "容量规模",)
            if all(any(w in n for n in (*names, group, subject)) for w in words):
                scores[key] = (
                    not all(any(w in n for n in (*names, group)) for w in words),
                    not all(any(w in n for n in names) for w in words),
                    not title.startswith(words[0]),
                    key not in _RFC_TOOLS,
                    len(title),
                )
        matches = {k: catalog[k] for k in sorted(scores, key=scores.get)}
    return {"matches": matches, "routes": _routes(topic, matches)}


# Small editable summaries: include complete compact schemas and explicitly
# supplied values, but omit repetitive address pools and per-priority counters.
_KEY_FIELDS = frozenset("""
    IpVersion EnablePppoxServer ServerEnablePppox EnableEotDeleteInstances
    LearningType TestMode TrialNumber NumberOfTrial StabilityTrialCount
    InitialInstanceCount InitialSearchValue InitialLearningRate InitialLoad
    StartRateValue RateSearchRes FrameSizeValueList FrameSizesInternal FrameSizeStep
    LoadLevelUnits LoadStep TrafficLowerLimit TrafficUpperLimit TrafficResolution
    TrafficFrameLength TrafficTime TrafficRunTime FrameLossThreshold ThroughputThreshold
    ConfigurationTable FrameSizeLoadConfig RouteCountTable IterationConfigTableMap
    RoutesBinarySearchStepValue AddressInitValue AddressLowLimit AddressUpLimit
    AddressResolution NumberOfAddresses PppoxConnectRate FirstFlowSpecCount
    LastFlowSpecCount FlowSpecStepCount SettleTime RouteRxSettleTime
    SessionOutstanding TunnelCount SessionsPerTunnelCount GuiTunnelCount
    GuiSessionCountPerTunnel EnableShortFrame EnableLongFrame EnableCrcFrame
    Latency FlowCountList NumberOfFlowsPerPort DeltaLoadList McGrpCntList
    TestDataSize TputLossThreshold TputWaitTime RttTimeout
    McStartGrpCnt McEndGrpCnt McGrpCountStep ConvergenceTriggerEvent
    ChannelViewTime ChannelChangeCount TotalChannelBandwidth SetJoinLeaveRateValue
    ClientCount VlanDecrValue DscpNWStreamsTableMetaName EnableImixDist
    ServiceList SvcList CirSteps EnableCir EnableEir EnablePolicing EnableCbs EnableEbs
""".split())


def key_settings(key: str, overrides: dict | None = None) -> dict:
    """Read typed effective values, restricting overrides to this package's public fields."""
    specs = setting_specs(key)
    given = overrides or {}
    return {
        name: given[name] if name in given else default_value(spec)
        for name, spec in specs.items()
        if key in FIELDS or len(specs) <= 10 or name in given or name in _KEY_FIELDS
        or name.startswith(("Min", "Max", "Expected", "Search", "Benchmark", "BinarySearch",
                            "ThroughputSearch"))
        or name.endswith(("Duration", "Load", "LoadUnits", "LoadUnit", "Rate", "FrameSize",
                          "FrameSizeList", "TrafficDirection", "TrafficPattern", "LearningMode",
                          "Learning", "Trials", "SessionCount", "EnableTraffic", "SearchMode"))
    }


def fixed_settings(key: str) -> dict:
    """Show the load interval without making file or machine fields writable."""
    if key != "CS_WORKLOAD_CAPACITY":
        return {}
    duration = next(p for group in metadata(key)["property_groups"]
                    for p in group["test_properties"] if p["property"] == "IterationDuration")
    return {"IterationDuration": int(duration["property_value"])}
