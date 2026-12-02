"""Generate course-template TestCenter .docx test cases with dynamic topology diagrams."""
from __future__ import annotations

import io
import os
import re
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image, ImageDraw, ImageFont

from .verdict import build_wiring_summary

TEMPLATE_PATH = Path(__file__).with_name("templates") / "testcase_template.docx"

_FONT_CANDIDATES = (
    Path(r"C:\Windows\Fonts\msyh.ttc"),
    Path(r"C:\Windows\Fonts\msyhbd.ttc"),
    Path(r"C:\Windows\Fonts\simhei.ttf"),
    Path(r"C:\Windows\Fonts\simsun.ttc"),
)

_COMPLEXITY_BY_METHOD = {
    "traffic": "低",
    "rfc2544": "中",
    "rfc2889": "中",
    "protocol": "中",
    "native": "中",
}

_ROW_LABELS = (
    "用例ID：",
    "用例名称：",
    "测试目的：",
    "测试复杂度：",
    "测试拓扑：",
    "测试平台：",
    "前置条件：",
    "测试步骤：",
    "预期结果：",
    "实际结果与判定：",
)

_BENCH_TYPE_NAMES = {
    "throughput": "RFC 2544 吞吐量基准测试",
    "latency": "RFC 2544 转发时延测试",
    "frame_loss": "RFC 2544 丢包率测试",
    "back_to_back": "RFC 2544 背靠背突发测试",
    "forwarding": "RFC 2889 转发速率基准测试",
    "max_forwarding": "RFC 2889 最大转发速率测试",
    "addr_caching": "RFC 2889 MAC 地址缓存容量测试",
    "addr_learning": "RFC 2889 MAC 地址学习速率测试",
}

_RECIPE_NAMES = {
    "broadcast_forwarding": "RFC 2889 广播帧转发速率基准测试",
    "errored_frames_filtering": "RFC 2889 错帧过滤基准测试",
    "igmpv2_join_leave": "RFC 3918 IGMPv2 入组/离组时延测试",
}


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _fit_text(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_px: int,
) -> str:
    if draw.textlength(text, font=font) <= max_px:
        return text
    trimmed = text
    while len(trimmed) > 1 and draw.textlength(trimmed + "…", font=font) > max_px:
        trimmed = trimmed[:-1]
    return trimmed + "…"


_WINDOWS_RESERVED_STEMS = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_DOCX_FILENAME_RE = re.compile(r"^[^/\\:*?\"<>|\x00-\x1f\x7f]+\.docx$", re.IGNORECASE)


def sanitize_docx_filename(filename: str) -> str:
    """Validate that ``filename`` is a safe single ``.docx`` basename without path traversal."""
    if not isinstance(filename, str) or not _DOCX_FILENAME_RE.fullmatch(filename):
        raise ValueError("filename must be a valid single filename ending in .docx")
    if filename in {".", ".."} or any(ord(ch) < 32 or ord(ch) == 127 for ch in filename):
        raise ValueError("filename contains invalid path or control characters")
    stem = Path(filename).stem.rstrip(". ").upper()
    if not stem or stem in _WINDOWS_RESERVED_STEMS:
        raise ValueError(f"filename {filename!r} uses a reserved Windows device name")
    return filename


def _fmt_bool(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value)


def _role_palette(roles: list[str]) -> tuple[str, tuple[int, int, int], tuple[int, int, int]]:
    joined = " ".join(roles)
    has_tx = "TX" in joined
    has_rx = "RX" in joined
    if "Protocol:" in joined or "IGMPv2 Host" in joined:
        if has_tx and has_rx:
            return "PROTO+TX/RX", (237, 233, 254), (109, 40, 217)
        if has_tx:
            return "PROTO+TX", (237, 233, 254), (109, 40, 217)
        if has_rx:
            return "PROTO+RX", (237, 233, 254), (109, 40, 217)
        return "PROTO", (237, 233, 254), (109, 40, 217)
    if "Monitor" in joined or "Silent" in joined:
        return "OBS", (254, 243, 199), (180, 83, 9)
    if "TX/RX" in joined or (has_tx and has_rx):
        return "TX/RX", (219, 234, 254), (29, 78, 216)
    if has_tx:
        return "TX", (220, 252, 231), (21, 128, 61)
    if has_rx:
        return "RX", (224, 242, 254), (3, 105, 161)
    return "ACTIVE", (241, 245, 249), (51, 65, 85)


def _format_speed(bps: int | float | None) -> str:
    if not bps:
        return "物理速率未配置"
    val = float(bps)
    if val >= 1_000_000_000:
        return f"{val / 1_000_000_000:g} Gbps"
    if val >= 1_000_000:
        return f"{val / 1_000_000:g} Mbps"
    return f"{int(val)} bps"


def _draw_arrow_head(
    draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int,
    color: tuple[int, int, int], size: int = 9,
) -> None:
    dx, dy = x1 - x0, y1 - y0
    length = max((dx * dx + dy * dy) ** 0.5, 1.0)
    ux, uy = dx / length, dy / length
    px, py = -uy, ux
    tip = (x1, y1)
    left = (x1 - ux * size + px * (size * 0.55), y1 - uy * size + py * (size * 0.55))
    right = (x1 - ux * size - px * (size * 0.55), y1 - uy * size - py * (size * 0.55))
    draw.polygon([tip, left, right], fill=color)


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int,
    color: tuple[int, int, int], width: int = 2, dash: int = 8, gap: int = 6,
) -> None:
    dx, dy = x1 - x0, y1 - y0
    length = max((dx * dx + dy * dy) ** 0.5, 1.0)
    ux, uy = dx / length, dy / length
    pos = 0.0
    while pos < length:
        end = min(pos + dash, length)
        draw.line(
            [(x0 + ux * pos, y0 + uy * pos), (x0 + ux * end, y0 + uy * end)],
            fill=color, width=width,
        )
        pos += dash + gap


def render_topology_png(
    wiring: dict[str, Any],
    traffic_paths: list[str] | None = None,
    subtitle: str | None = None,
) -> bytes:
    """Render a clean TestCenter-to-DUT wiring and traffic direction PNG diagram."""
    port_rows = list(wiring.get("ports") or [])
    n_ports = max(len(port_rows), 1)
    width = max(920, 140 + n_ports * 175)
    height = 520
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    font_title = _load_font(20)
    font_sub = _load_font(15)
    font_bold = _load_font(16)
    font_small = _load_font(13)

    chassis = wiring.get("chassis") or "Spirent"
    box_x0, box_x1 = 44, width - 44
    stc_y0, stc_y1 = 24, 192
    dut_y0, dut_y1 = 304, 458

    draw.rounded_rectangle(
        [box_x0, stc_y0, box_x1, stc_y1], radius=12,
        fill=(248, 250, 252), outline=(51, 65, 85), width=2,
    )
    draw.rounded_rectangle(
        [box_x0 + 2, stc_y0 + 2, box_x1 - 2, stc_y0 + 38],
        radius=10, corners=(True, True, False, False), fill=(30, 41, 59),
    )
    draw.text(
        (box_x0 + 18, stc_y0 + 7),
        f"Spirent TestCenter 5.18  |  机箱 {chassis}",
        fill=(255, 255, 255), font=font_title,
    )

    draw.rounded_rectangle(
        [box_x0, dut_y0, box_x1, dut_y1], radius=12,
        fill=(249, 250, 251), outline=(71, 85, 105), width=2,
    )
    draw.rounded_rectangle(
        [box_x0 + 2, dut_y1 - 36, box_x1 - 2, dut_y1 - 2],
        radius=10, corners=(False, False, True, True), fill=(51, 65, 85),
    )
    dut_label = _fit_text(
        draw, subtitle or "被测设备 DUT（按物理端口角色对应接入）", font_sub, box_x1 - box_x0 - 36,
    )
    draw.text((box_x0 + 18, dut_y1 - 29), dut_label, fill=(255, 255, 255), font=font_sub)

    span = (box_x1 - box_x0) - 80
    step = span / max(n_ports, 1)
    centers: dict[str, int] = {}

    for idx, prow in enumerate(port_rows):
        port_name = prow["port"]
        roles = list(prow.get("roles") or ["Active"])
        short_role = " + ".join(re.split(r"[（(]", role, maxsplit=1)[0].strip() for role in roles)
        badge, bg_col, fg_col = _role_palette(roles)
        cx = int(box_x0 + 40 + step * (idx + 0.5))
        centers[port_name] = cx
        cw = min(156, max(116, int(step * 0.84)))
        half = cw // 2
        text_w = cw - 20

        draw.rounded_rectangle(
            [cx - half, stc_y0 + 50, cx + half, stc_y1 - 12], radius=8,
            fill=bg_col, outline=fg_col, width=2,
        )
        draw.text(
            (cx - half + 10, stc_y0 + 58),
            _fit_text(draw, f"{port_name} [{badge}]", font_bold, text_w),
            fill=fg_col, font=font_bold,
        )
        draw.text(
            (cx - half + 10, stc_y0 + 84),
            _fit_text(draw, short_role, font_small, text_w),
            fill=(30, 41, 59), font=font_small,
        )
        speed_txt = _format_speed(prow.get("port_speed_bps"))
        if prow.get("media"):
            speed_txt = f"{speed_txt} · {prow['media']}"
        draw.text(
            (cx - half + 10, stc_y0 + 108),
            _fit_text(draw, speed_txt, font_small, text_w),
            fill=(100, 116, 139), font=font_small,
        )

        draw.rounded_rectangle(
            [cx - half, dut_y0 + 14, cx + half, dut_y0 + 76], radius=8,
            fill=(255, 255, 255), outline=(100, 116, 139), width=2,
        )
        draw.text(
            (cx - half + 10, dut_y0 + 22), f"DUT 接口 {idx + 1}",
            fill=(15, 23, 42), font=font_bold,
        )
        draw.text(
            (cx - half + 10, dut_y0 + 48), f"对接 {port_name}",
            fill=(71, 85, 105), font=font_small,
        )

        role_text = " ".join(roles)
        has_tx = "TX" in role_text
        has_rx = "RX" in role_text
        if badge == "OBS" and not (has_tx or has_rx):
            _draw_dashed_line(draw, cx, stc_y1 - 12, cx, dut_y0 + 14, fg_col, width=3)
            draw.text(
                (cx + 8, (stc_y1 + dut_y0) // 2 - 14),
                "监听/隔离", fill=fg_col, font=font_small,
            )
        else:
            draw.line([(cx, stc_y1 - 12), (cx, dut_y0 + 14)], fill=fg_col, width=3)
            if has_tx:
                _draw_arrow_head(draw, cx, stc_y1 - 12, cx, dut_y0 + 14, fg_col, size=9)
            if has_rx:
                _draw_arrow_head(draw, cx, dut_y0 + 14, cx, stc_y1 - 12, fg_col, size=9)

    seen_pairs: set[tuple[str, str]] = set()
    arcs: list[tuple[str, str, bool]] = []
    raw_pairs: set[tuple[str, str]] = set()
    for path in traffic_paths or []:
        if " -> " in path:
            s, d = [part.strip() for part in path.split(" -> ", 1)]
            if s in centers and d in centers:
                raw_pairs.add((s, d))
    for s, d in sorted(raw_pairs):
        if (s, d) in seen_pairs or (d, s) in seen_pairs:
            continue
        bidir = (d, s) in raw_pairs
        seen_pairs.add((s, d))
        arcs.append((s, d, bidir))

    arc_base_y = dut_y0 + 90
    for idx, (src, dst, bidir) in enumerate(arcs[:6]):
        sx, dx = centers[src], centers[dst]
        y = min(arc_base_y + (idx % 3) * 14, dut_y1 - 44)
        col = (29, 78, 216) if bidir else (21, 128, 61)
        draw.line([(sx, dut_y0 + 76), (sx, y), (dx, y), (dx, dut_y0 + 76)], fill=col, width=2)
        if not bidir:
            mx = (sx + dx) // 2
            _draw_arrow_head(draw, sx, y, mx + (10 if dx > sx else -10), y, col, size=8)
        else:
            _draw_arrow_head(draw, dx, y, sx, y, col, size=8)
            _draw_arrow_head(draw, sx, y, dx, y, col, size=8)

    draw.rectangle(
        [box_x0, height - 46, box_x1, height - 14],
        fill=(248, 250, 252), outline=(226, 232, 240),
    )
    legend = "实线箭头：业务/测试流向    虚线：监听/静默隔离观测    DUT 内部折线：配置预期转发路径"
    if len(arcs) > 6:
        legend += f"（全网格共 {len(raw_pairs)} 条路径）"
    draw.text((box_x0 + 14, height - 38), legend, fill=(71, 85, 105), font=font_small)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _infer_case_title(method: str, params: dict[str, Any]) -> tuple[str, str, str]:
    if method in {"rfc2544", "rfc2889"}:
        tt = params.get("test_type", "")
        label = "RFC 2544" if method == "rfc2544" else "RFC 2889"
        name = _BENCH_TYPE_NAMES.get(tt, f"{label} 测试")
        short = name.replace(label, "").strip()
        obj = f"依据 {label} 规范验证被测设备的{short}能力。"
        return name, obj, _COMPLEXITY_BY_METHOD[method]

    if method == "native":
        kind = params.get("kind", "objects")
        if kind in _RECIPE_NAMES:
            name = _RECIPE_NAMES[kind]
            return name, f"通过 Spirent 原生向导执行{name}并核验端口配置。", "中"
        return (
            "TestCenter 原生对象定制测试",
            "按原生对象创建/属性配置/Setup 命令构建并校验离线与执行配置。",
            "高",
        )

    if method == "protocol":
        sessions = params.get("sessions") or ([params] if "protocol" in params else [])
        protos = "+".join(sorted({s["protocol"].upper() for s in sessions})) or "协议"
        suffix = "与业务流联合验证" if params.get("streams") else "建链仿真"
        complexity = "高" if len(sessions) > 1 and params.get("streams") else "中"
        return (
            f"{protos} 协议{suffix}测试",
            f"仿真 {protos} 协议会话状态，并按配置验证协议建链与（如含流）业务转发情况。",
            complexity,
        )

    expect = params.get("expect") or {}
    if any(v == "silent" for v in expect.values()):
        return (
            "固定流量转发与端口隔离验证",
            "发送固定速率测试流，核验应收口正常转发且静默观察口无泄露报文。",
            "低",
        )
    return (
        "固定速率业务流转发测试",
        "发送自定义固定速率测试流，检查预期接收口收包及链路隔离/丢包情况。",
        "低",
    )


def _format_stream_summary(idx: int, s: dict[str, Any]) -> str:
    rx = ",".join(s.get("rx_ports", [])) or "无(预期全丢)"
    if "rate_pps" in s:
        rate = f"{s['rate_pps']} pps"
    elif "rate_bps" in s:
        rate = f"{s['rate_bps']} bps"
    else:
        rate = f"{s.get('rate_percent')}% 线速"
    parts = [
        f"流{idx}（{s['tx_port']} -> {rx}）：帧长 {s['frame_size']} 字节，速率 {rate}",
        f"MAC {s['mac_src']} -> {s['mac_dst']}",
    ]
    if "vlan_id" in s:
        parts.append(f"VLAN {s['vlan_id']}(PCP {s.get('vlan_user_priority', 0)})")
    if "ether_type" in s:
        parts.append(f"EtherType 0x{s['ether_type']}")
    if s.get("l3_protocol") == "ipv4":
        dst = s["ip_dst_addr"]
        if "ip_dst_prefix_length" in s:
            dst = f"{dst}/{s['ip_dst_prefix_length']}"
        parts.append(f"IPv4 {s['ip_src_addr']} -> {dst}")
    elif s.get("l3_protocol") == "ipv6":
        parts.append(f"IPv6 {s['ipv6_src_addr']} -> {s['ipv6_dst_addr']}")
    if "ip_dscp" in s:
        parts.append(f"DSCP {s['ip_dscp']}")
    if "l4_protocol" in s:
        l4_key = s["l4_protocol"]
        l4 = l4_key.upper()
        parts.append(f"{l4} {s[f'{l4_key}_src_port']} -> {s[f'{l4_key}_dst_port']}")
    return "，".join(parts)


def _format_session_summary(s: dict[str, Any]) -> str:
    proto = s["protocol"]
    if proto == "bgp":
        return (
            f"端口 {s['port']} 配置 BGP（AS {s['local_as']} -> 对端 AS {s['remote_as']}，"
            f"本端 IP {s['local_ip_addr']}/{s['netmask']}，对端 {s['remote_ip_addr']}，"
            f"Router ID {s['local_router_id']}）"
        )
    if proto == "ospf":
        return (
            f"端口 {s['port']} 配置 OSPFv2（Area {s['area_id']}，{s['network_type']}，"
            f"接口 {s['intf_ip_addr']}/{s['intf_prefix_length']}，"
            f"网关 {s['gateway_ip_addr']}，Router ID {s['router_id']}）"
        )
    return (
        f"端口 {s['port']} 配置 DHCPv4 客户端组（{s['num_sessions']} 个会话，"
        f"起始 MAC {s['mac_addr']}，请求/释放速率 {s['request_rate']}/{s['release_rate']} 每秒）"
    )


_PROTOCOL_NEEDS = {
    "bgp": "BGP 对等体参数",
    "ospf": "OSPFv2 邻接参数",
    "dhcp": "DHCPv4 Server 或中继可达",
}
_PROTOCOL_CHECKS = {
    "bgp": "BGP 达 ESTABLISHED",
    "ospf": "OSPFv2 邻接达 FULL",
    "dhcp": "DHCPv4 全数绑定（currently_bound == num_sessions）",
}


def _protocol_labels(params: dict[str, Any], mapping: dict[str, str]) -> list[str]:
    sessions = params.get("sessions") or ([params] if "protocol" in params else [])
    seen: list[str] = []
    for session in sessions:
        proto = session.get("protocol", "")
        label = mapping.get(proto)
        if label and label not in seen:
            seen.append(label)
    return seen


def _build_preconditions(
    method: str, params: dict[str, Any], lab_profile: dict[str, Any],
) -> list[str]:
    mode = lab_profile.get("mode", "offline")
    speeds = lab_profile.get("port_speed_bps") or {}
    ports_txt = ", ".join(params.get("ports", []))
    missing_speed = not speeds or any(speeds.get(p) is None for p in params.get("ports", []))
    mode_desc = (
        "offline 离线配置导出模式（未接真机发流）"
        if mode == "offline"
        else "live 真机模式，且待测端口管理状态与链路 UP"
    )
    lines = [
        f"1、仪表与被测设备（DUT）按第 5 行测试拓扑接线对应连接（端口：{ports_txt}）。",
        f"2、台架 {lab_profile.get('chassis', 'N/A')} 处于 {mode_desc}。",
    ]
    if missing_speed:
        lines.append("3、当前台架物理端口速率未配置，百分比速率暂无法折算为精确 bps。")
    vlan_ids: list[int] = []
    if isinstance(params.get("stream"), dict) and params["stream"].get("vlan_id") is not None:
        vlan_ids.append(int(params["stream"]["vlan_id"]))
    for stream in params.get("streams") or []:
        if stream.get("vlan_id") is not None and int(stream["vlan_id"]) not in vlan_ids:
            vlan_ids.append(int(stream["vlan_id"]))
    vlan_suffix = (
        f"（对接端口须作为 Trunk/Tagged 放行 VLAN {', '.join(map(str, vlan_ids))}）"
        if vlan_ids else ""
    )

    if method == "rfc2544":
        learning = params.get("learning")
        if learning == "l2":
            lines.append(f"{len(lines) + 1}、DUT 已启用二层转发与 MAC 地址学习能力{vlan_suffix}。")
        elif learning == "l3":
            lines.append(
                f"{len(lines) + 1}、DUT 已启用三层路由转发与 ARP/IP 学习能力{vlan_suffix}。",
            )
        elif vlan_suffix:
            lines.append(f"{len(lines) + 1}、DUT 对接端口已完成 VLAN 配置{vlan_suffix}。")
    elif method in {"traffic", "protocol"} and vlan_suffix and method == "traffic":
        lines.append(f"{len(lines) + 1}、DUT 对接端口已完成 VLAN 透传/隔离配置{vlan_suffix}。")
    if method == "protocol":
        needs = _protocol_labels(params, _PROTOCOL_NEEDS)
        note = "、".join(needs) if needs else "对应协议对端参数"
        lines.append(f"{len(lines) + 1}、DUT 对应互联接口已配置同网段地址及 {note}{vlan_suffix}。")
    elif params.get("kind") == "igmpv2_join_leave":
        lines.append(
            f"{len(lines) + 1}、DUT 已开启 IGMPv2 组播路由或 Snooping，"
            "且源口与主机口按对应子网或广播域连通。",
        )
    return lines


def _build_bench_details(params: dict[str, Any]) -> str:
    fs = "/".join(str(x) for x in params.get("frame_sizes", []))
    detail = [f"测试类型 {params.get('test_type')}", f"帧长 [{fs}] 字节"]
    if "direction" in params:
        detail.append("双向对发" if params["direction"] == "bidirectional" else "单向发送")
    if "topology" in params:
        detail.append(f"拓扑 {params['topology']}")
    if "learning" in params:
        detail.append(f"学习模式 {params['learning']}")
    if "trials" in params:
        detail.append(f"试次 {params['trials']} 次")
    if "duration_sec" in params:
        detail.append(f"每轮 {params['duration_sec']} 秒")
    if "search" in params:
        s = params["search"]
        detail.append(
            f"搜索范围 {s['min_pct']}%–{s['max_pct']}%"
            f"（起始 {s['start_pct']}%，分辨率 {s['resolution_pct']}%）",
        )
    if "loads_pct" in params:
        detail.append(f"固定负载 {params['loads_pct']}%")
    if "rate_pct" in params:
        detail.append(f"突发负载 {params['rate_pct']}%")
    if "monitor_port" in params:
        detail.append(f"监听口 {params['monitor_port']}")
    if "address_count" in params:
        ac = params["address_count"]
        detail.append(
            f"地址范围 {ac['min_count']}–{ac['max_count']}"
            f"（初始 {ac['initial_count']}，学习速率 {ac['learning_rate_fps']} fps）",
        )
    if "learning_rate" in params:
        lr = params["learning_rate"]
        detail.append(
            f"目标地址 {lr['mac_count']} 个/口，"
            f"学习速率 {lr['min_fps']}–{lr['max_fps']} fps（初始 {lr['initial_fps']} fps）",
        )
    return "；".join(detail)


def _build_steps(
    method: str, params: dict[str, Any], sanity: dict[str, Any], mode: str,
) -> list[str]:
    ports_str = "、".join(params.get("ports", []))
    conn_desc = "offline 离线会话" if mode == "offline" else "live 预约并下发 stc::apply"
    steps = [f"1、占用测试仪表逻辑端口 {ports_str}（{conn_desc}）。"]

    if method in {"rfc2544", "rfc2889"}:
        steps.append(f"2、下发基准配置：{_build_bench_details(params)}。")
        if "stream" in params:
            st = params["stream"]
            extra = [f"MAC {st['src_mac']} -> {st['dst_mac']}"]
            if "vlan_id" in st:
                extra.append(f"VLAN {st['vlan_id']} (PCP {st.get('vlan_pcp', 0)})")
            if "ether_type" in st:
                extra.append(f"EtherType 0x{st['ether_type']}")
            if "src_ip" in st:
                extra.append(f"IPv4 {st['src_ip']} -> {st['dst_ip']}（双向模式对端自动互换）")
            steps.append(f"3、绑定自定义流头部：{'；'.join(extra)}。")
    elif method in {"traffic", "protocol"}:
        sessions = params.get("sessions") or ([params] if "protocol" in params else [])
        for sess in sessions:
            steps.append(f"{len(steps) + 1}、{_format_session_summary(sess)}。")
        for idx, stream in enumerate(params.get("streams", []), 1):
            steps.append(f"{len(steps) + 1}、配置{_format_stream_summary(idx, stream)}。")
        if "duration_sec" in params:
            steps.append(f"{len(steps) + 1}、设置观测时长 {params['duration_sec']} 秒。")
    elif method == "native":
        kind = params.get("kind", "objects")
        if kind == "broadcast_forwarding":
            rx_ports = ",".join(params["ports"][1:])
            step_count = len(params.get("steps") or []) or (4 * len(params["ports"]) + 1)
            steps.append(
                f"2、按 broadcast_forwarding 配方展开 {step_count} 步：{params['ports'][0]} "
                f"为广播发送口（ff:ff:ff:ff:ff:ff），{rx_ports} 为接收口；帧长 "
                f"{params['frame_sizes']} 字节，每轮 {params['duration_sec']} 秒，二分搜索 "
                f"{params['min_pct']}%–{params['max_pct']}%（初始 {params['initial_pct']}%）。",
            )
        elif kind == "errored_frames_filtering":
            err_types = [
                t
                for k, t in (
                    ("enable_crc", "CRC"),
                    ("enable_undersize", "Undersize"),
                    ("enable_oversize", "Oversize"),
                )
                if params.get(k, True)
            ]
            steps.append(
                f"2、按 errored_frames_filtering 配方展开（拓扑 {params['traffic_pattern']}）："
                f"错帧类型 {', '.join(err_types)}，负载 {params['loads_pct']}%，"
                f"每轮 {params['duration_sec']} 秒，试次 {params['trials']} 次。",
            )
        elif kind == "igmpv2_join_leave":
            hosts = ",".join(params["ports"][1:])
            steps.append(
                f"2、按 igmpv2_join_leave 配方展开：{params['ports'][0]} 作为组播源，"
                f"{hosts} 作为 IGMPv2 主机；帧长 {params['frame_sizes']}、"
                f"组数 {params['group_counts']}、负载 {params['loads_pct']}%，"
                f"组播基址 {params.get('group_ip_base', '225.0.0.1')}。",
            )
        else:
            raw_steps = params.get("steps", [])
            obj_types = [
                step.get("object_type") or step.get("command") or step.get("op", "step")
                for step in raw_steps
            ]
            preview = " -> ".join(obj_types[:6])
            if len(obj_types) > 6:
                preview += " -> ..."
            steps.append(
                f"2、按已确认的原生计划执行 {len(raw_steps)} 步对象创建/配置/Setup 命令"
                f"（{preview}）。",
            )

    scope_str = ", ".join(sanity.get("verified_scope", [])) or "已校验"
    steps.append(
        f"{len(steps) + 1}、导出原厂配置并完成 XML 回读校验（verified_scope: {scope_str}）。",
    )
    if mode == "live":
        steps.append(
            f"{len(steps) + 1}、启动测试/发流并轮询直至完成或停流，"
            "采集实测统计 rows 判定结果后停流并释放端口。",
        )
    else:
        steps.append(
            f"{len(steps) + 1}、当前为离线模式（未连接物理仪表发流），"
            "配置归档为 XML 后供真机加载或按实测流程执行。",
        )
    return steps


def _build_expected(method: str, params: dict[str, Any]) -> str:
    lines: list[str] = []
    if threshold := params.get("threshold"):
        op = "≥" if threshold["comparison"] == "at_least" else "≤"
        lines.append(f"通过门槛：{threshold['metric']} 必须 {op} {threshold['value']}。")
    if expect := params.get("expect"):
        items = [
            f"{p}: {'应正常收包 (receive)' if r == 'receive' else '必须静默无泄露 (silent)'}"
            for p, r in expect.items()
        ]
        lines.append("逐口收包预期：" + "；".join(items) + "。")
    if params.get("max_loss_pct") is not None:
        lines.append(f"最大允许丢包率：frame_loss_pct ≤ {params['max_loss_pct']}%。")
    if method == "protocol" and params.get("require_protocol_up") is not False:
        proto_checks = _protocol_labels(params, _PROTOCOL_CHECKS)
        check_txt = "；".join(proto_checks) or "协议会话达 UP/FULL/Bound"
        lines.append(f"协议建链预期：{check_txt}（require_protocol_up=true）。")
    if not lines:
        lines.append(
            "未配置量化通过门槛：若在真机运行，仅如实输出实测统计（verdict=OBSERVED），"
            "不作 PASS/FAIL 判定。",
        )
    return "\n".join(lines)


def _summarize_rows(rows: list[dict[str, Any]], limit: int = 8) -> str:
    if not rows:
        return "无实测行"
    formatted: list[str] = []
    for row in rows[:limit]:
        kv = ", ".join(f"{k}={v}" for k, v in row.items() if v is not None)
        formatted.append(f"[{kv}]")
    suffix = f" ...（共 {len(rows)} 条）" if len(rows) > limit else ""
    return "；".join(formatted) + suffix


def _build_actual(result: dict[str, Any]) -> str:
    mode = result.get("mode", "offline")
    state = result.get("state", "unknown")
    verdict = result.get("verdict", "NOT_EVALUATED")
    sanity = result.get("sanity") or {}
    xml_path = result.get("xml") or "未生成"
    lines = [
        f"运行 ID：{result.get('run_id', '')} | 模式：{mode} | 状态：{state} | 判定：{verdict}",
        f"配置文件（XML）：{xml_path}",
        (
            f"XML 回读核对：xml_fields_verified={_fmt_bool(sanity.get('xml_fields_verified'))}，"
            f"verified_scope={sanity.get('verified_scope', [])}"
        ),
    ]
    if sanity.get("absent_layers"):
        lines.append(f"已确认不存在的层：{sanity['absent_layers']}")
    if sanity.get("unverified_args"):
        lines.append(f"仅验证命令完成（未逐字段核对 XML）的参数：{sanity['unverified_args']}")
    if sanity.get("thresholds_in_xml") is False:
        lines.append("注：threshold / max_loss_pct 保存在运行参数与回执中，不包含于原厂 XML 内。")
    if mode == "offline":
        lines.append("发流状态：离线仅导出并核对配置，traffic_sent=false（尚未连接真机测量）。")
    else:
        rows = result.get("rows") or []
        lines.append(f"实测数据条数：{len(rows)} 行；明细：{_summarize_rows(rows)}")
        if result.get("verdict_details"):
            lines.append(f"判定明细：{result['verdict_details']}")
        lines.append(
            f"停流/释放状态：stopped_observed={_fmt_bool(sanity.get('stopped_observed'))}，"
            f"ports_released={_fmt_bool(sanity.get('ports_released'))}",
        )
    if result.get("error"):
        lines.append(f"错误信息：{result['error']}")
    return "\n".join(lines)


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _write_cell_lines(
    cell, text: str, bold: bool = False, color: RGBColor | None = None,
) -> None:
    lines = text.splitlines() or [""]
    for idx, line in enumerate(lines):
        para = cell.paragraphs[0] if idx == 0 else cell.add_paragraph()
        para.paragraph_format.space_before = Pt(2)
        para.paragraph_format.space_after = Pt(2)
        run = para.add_run(line)
        run.bold = bold
        run.font.size = Pt(10.5)
        run.font.name = "微软雅黑"
        r_pr = run._r.get_or_add_rPr()
        r_fonts = r_pr.find(qn("w:rFonts"))
        if r_fonts is None:
            r_fonts = OxmlElement("w:rFonts")
            r_pr.append(r_fonts)
        r_fonts.set(qn("w:eastAsia"), "微软雅黑")
        if color is not None:
            run.font.color.rgb = color


def build_case_record(
    result: dict[str, Any],
    lab_profile: dict[str, Any] | None = None,
    override: dict[str, Any] | None = None,
    lab: str | None = None,
) -> dict[str, Any]:
    """Assemble factual Word table fields and topology data from one run receipt."""
    method = result["method"]
    params = result.get("params") or {}
    mode = result.get("mode", "offline")
    lab_name = lab or result.get("lab") or "offline-demo"
    profile = lab_profile or {"chassis": "N/A", "ports": params.get("ports", []), "mode": mode}
    wiring = (
        (result.get("sanity") or {}).get("wiring")
        or build_wiring_summary(profile, method, params)
    )
    default_name, default_obj, default_comp = _infer_case_title(method, params)
    over = override or {}
    run_id = result.get("run_id", "")
    short_id = run_id[-6:].upper() if run_id else "CASE"
    platform = (
        f"Spirent TestCenter 5.18（台架：{lab_name}，"
        f"机箱：{profile.get('chassis', 'N/A')}，模式：{mode}）"
    )
    return {
        "case_id": over.get("case_id") or f"STC-{method.upper()}-{short_id}",
        "case_name": over.get("case_name") or default_name,
        "objective": over.get("objective") or default_obj,
        "complexity": over.get("complexity") or default_comp,
        "wiring": wiring,
        "traffic_paths": (result.get("sanity") or {}).get("traffic_paths") or [],
        "platform": platform,
        "preconditions": "\n".join(_build_preconditions(method, params, profile)),
        "steps": "\n".join(_build_steps(method, params, result.get("sanity") or {}, mode)),
        "expected": _build_expected(method, params),
        "actual": _build_actual(result),
        "verdict": result.get("verdict", "NOT_EVALUATED"),
    }


def write_cases_docx(
    output_path: Path,
    case_records: list[dict[str, Any]],
    title: str | None = None,
) -> Path:
    """Render 1..N TestCenter cases into a Word .docx matching the course case-table template."""
    if not case_records:
        raise ValueError("case_records must not be empty")
    doc = Document(str(TEMPLATE_PATH))
    body = doc.element.body
    tbl_proto = deepcopy(doc.tables[0]._tbl)
    sect_pr = body.find(qn("w:sectPr"))
    for child in list(body):
        if child is not sect_pr:
            body.remove(child)

    default_title = (
        case_records[0]["case_name"] if len(case_records) == 1 else "TestCenter 测试用例与执行报告"
    )
    h1 = doc.add_paragraph(style=doc.styles["Heading 1"])
    h1_run = h1.add_run(title or default_title)
    h1_run.font.name = "微软雅黑"

    for index, rec in enumerate(case_records, 1):
        h4 = doc.add_paragraph(style=doc.styles["Heading 4"])
        h4_run = h4.add_run(f"测试用例 {index}：{rec['case_name']}")
        h4_run.font.name = "微软雅黑"

        tbl_el = deepcopy(tbl_proto)
        tbl_el.append(deepcopy(tbl_el.findall(qn("w:tr"))[-1]))
        if sect_pr is not None:
            sect_pr.addprevious(tbl_el)
        else:
            body.append(tbl_el)

        table = doc.tables[-1]
        values = [
            rec["case_id"],
            rec["case_name"],
            rec["objective"],
            rec["complexity"],
            None,
            rec["platform"],
            rec["preconditions"],
            rec["steps"],
            rec["expected"],
            rec["actual"],
        ]
        for row_idx, label in enumerate(_ROW_LABELS):
            row = table.rows[row_idx]
            label_cell, value_cell = row.cells[0], row.cells[1]
            for cell in (label_cell, value_cell):
                for p in list(cell._tc.findall(qn("w:p"))):
                    cell._tc.remove(p)
                cell._tc.append(OxmlElement("w:p"))
            _set_cell_shading(label_cell, "F1F5F9")
            _write_cell_lines(label_cell, label, bold=True)

            if row_idx == 4:
                png_bytes = render_topology_png(
                    rec["wiring"],
                    rec["traffic_paths"],
                    subtitle=f"被测设备 DUT（{rec['case_name']}）",
                )
                pic_p = value_cell.paragraphs[0]
                pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                pic_p.paragraph_format.space_before = Pt(4)
                pic_p.paragraph_format.space_after = Pt(2)
                pic_p.add_run().add_picture(io.BytesIO(png_bytes), width=Cm(11.0))

                port_desc = "；".join(
                    f"{p['port']}: {'/'.join(p['roles'])}"
                    for p in rec["wiring"].get("ports", [])
                )
                paths_desc = (
                    "、".join(rec["traffic_paths"]) if rec["traffic_paths"] else "无定向流路径"
                )
                summary_p = value_cell.add_paragraph()
                summary_p.paragraph_format.space_before = Pt(2)
                summary_p.paragraph_format.space_after = Pt(2)
                r = summary_p.add_run(f"端口角色：{port_desc}\n预期流向：{paths_desc}")
                r.font.size = Pt(9.5)
                r.font.name = "微软雅黑"
            else:
                verdict_color = None
                if row_idx == 9:
                    if rec["verdict"] == "PASS":
                        verdict_color = RGBColor(21, 128, 61)
                    elif rec["verdict"] == "FAIL":
                        verdict_color = RGBColor(185, 28, 28)
                _write_cell_lines(value_cell, values[row_idx] or "", color=verdict_color)

        doc.add_paragraph("")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=output_path.parent, prefix=f".{output_path.stem}-", suffix=".tmp.docx", delete=False,
    ) as tmp:
        staged = Path(tmp.name)
    try:
        doc.save(str(staged))
        os.replace(staged, output_path)
    finally:
        staged.unlink(missing_ok=True)
    return output_path
