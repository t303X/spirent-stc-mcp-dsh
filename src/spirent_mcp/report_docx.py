"""Generate course-template TestCenter .docx test cases with dynamic topology diagrams."""
from __future__ import annotations

import io
import json
import math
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

from .live_results import rfc2544_analysis
from .methodology_models import FIELDS, inventory, resource_only, setting_specs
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
    legend = "实线箭头：业务/测试流向    虚线：监听/静默隔离观测    DUT 内部折线：配置中的收发关系"
    if len(arcs) > 6:
        legend += f"（示意图，共 {len(raw_pairs)} 个方向）"
    draw.text((box_x0 + 14, height - 38), legend, fill=(71, 85, 105), font=font_small)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


_ERROR_TYPE_LABELS = {"0": "CRC", "1": "Undersize", "2": "Oversize"}

_VERDICT_BADGE = {
    "PASS": ((220, 252, 231), (21, 128, 61)),
    "FAIL": ((254, 226, 226), (185, 28, 28)),
    "OBSERVED": ((219, 234, 254), (29, 78, 216)),
    "NOT_EVALUATED": ((241, 245, 249), (71, 85, 105)),
}


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _fmt_metric_num(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(num):
        return "-"
    if num.is_integer():
        return f"{int(num):,}"
    if abs(num) >= 100:
        return f"{num:,.2f}"
    return f"{num:.3g}"


def _draw_result_chart_bars(
    draw: ImageDraw.ImageDraw,
    *,
    plot_box: tuple[int, int, int, int],
    labels: list[str],
    series: list[tuple[str, list[float | None], tuple[int, int, int]]],
    unit: str,
    y_max_override: float | None = None,
    threshold_val: float | None = None,
    threshold_label: str | None = None,
    font_small: ImageFont.ImageFont,
    font_bold: ImageFont.ImageFont,
) -> None:
    x0, y0, x1, y1 = plot_box
    all_vals = [
        max(0.0, v)
        for _, vals, _ in series
        for raw in vals
        if (v := _finite_float(raw)) is not None
    ]
    t_num = _finite_float(threshold_val)
    if t_num is not None and t_num >= 0:
        all_vals.append(t_num)
    raw_max = max(all_vals) if all_vals else 1.0
    y_ov = _finite_float(y_max_override) or 0.0
    y_max = max(y_ov, raw_max * 1.18, 1.0)

    draw.rectangle([x0, y0, x1, y1], fill=(248, 250, 252), outline=(203, 213, 225), width=1)
    for step in range(5):
        frac = step / 4.0
        gy = int(y1 - frac * (y1 - y0))
        draw.line([(x0, gy), (x1, gy)], fill=(226, 232, 240), width=1)
        tick_val = y_max * frac
        tick_txt = _fmt_metric_num(int(round(tick_val)) if tick_val >= 10 else round(tick_val, 2))
        tw = draw.textlength(tick_txt, font=font_small)
        draw.text((x0 - tw - 8, gy - 8), tick_txt, fill=(100, 116, 139), font=font_small)

    n_groups = max(len(labels), 1)
    n_series = max(len(series), 1)
    group_w = (x1 - x0 - 24) / n_groups
    bar_w = max(12, min(48, int((group_w * 0.68) / n_series)))
    gap = 4 if n_series > 1 else 0

    for g_idx, label in enumerate(labels):
        gx_center = int(x0 + 12 + group_w * (g_idx + 0.5))
        total_w = n_series * bar_w + (n_series - 1) * gap
        start_x = gx_center - total_w // 2
        for s_idx, (_, vals, color) in enumerate(series):
            raw_val = vals[g_idx] if g_idx < len(vals) else None
            bx0 = start_x + s_idx * (bar_w + gap)
            if raw_val is None:
                draw.text(
                    (bx0 + bar_w / 2, y1 - 14 - 14 * s_idx), "缺测", anchor="mm",
                    fill=(100, 116, 139), font=font_small,
                )
                continue
            bx1 = bx0 + bar_w
            bh = int((max(0.0, raw_val) / y_max) * (y1 - y0 - 8))
            by0 = max(y0 + 4, y1 - bh)
            draw.rectangle([bx0, by0, bx1, y1], fill=color)
            val_txt = _fmt_metric_num(raw_val)
            vw = draw.textlength(val_txt, font=font_small)
            draw.text(
                (bx0 + (bar_w - vw) / 2, max(y0 + 2, by0 - 16)),
                val_txt, fill=(15, 23, 42), font=font_small,
            )
        lbl = _fit_text(draw, label, font_small, max(int(group_w) - 6, 40))
        lw = draw.textlength(lbl, font=font_small)
        draw.text((gx_center - lw / 2, y1 + 8), lbl, fill=(51, 65, 85), font=font_small)

    if t_num is not None and 0 <= t_num <= y_max:
        ty = int(y1 - (t_num / y_max) * (y1 - y0 - 8))
        _draw_dashed_line(draw, x0, ty, x1, ty, (220, 38, 38), width=2, dash=8, gap=5)
        t_txt = threshold_label or f"门槛 {_fmt_metric_num(t_num)} {unit}".strip()
        draw.text((x0 + 8, max(y0 + 2, ty - 16)), t_txt, fill=(185, 28, 28), font=font_small)

    # Legend at top right of plot area: measure with font_bold to match rendering font.
    lx = x1 - 10
    for name, _, color in reversed(series):
        nw = draw.textlength(name, font=font_bold)
        lx -= nw + 28
        draw.rectangle([lx, y0 - 22, lx + 12, y0 - 10], fill=color)
        draw.text((lx + 16, y0 - 24), name, fill=(30, 41, 59), font=font_bold)


def _stream_chart_labels(stream_rows: list[dict[str, Any]]) -> list[str]:
    paths = [
        f"{r.get('tx_port', '?')}->{','.join(r.get('rx_ports') or []) or '无收口'}"
        for r in stream_rows
    ]
    has_dup_paths = len(paths) != len(set(paths))
    labels: list[str] = []
    for idx, (r, path) in enumerate(zip(stream_rows, paths, strict=True), 1):
        name = str(r.get("name") or "").strip()
        is_auto = bool(re.fullmatch(r"StreamBlock(?: \d+(?:-\d+)?)?", name, re.IGNORECASE))
        if name and not is_auto:
            labels.append(name)
        elif has_dup_paths:
            labels.append(name or f"{path} #{idx}")
        else:
            labels.append(path)
    return labels


def _safe_metric_vals(rows: list[dict[str, Any]], key: str) -> list[float | None]:
    return [_finite_float(r.get(key)) for r in rows]


def render_results_png(case_record: dict[str, Any]) -> bytes | None:
    """Render measured live test rows & verdict into an embeddable PNG chart screenshot."""
    rows = list(case_record.get("rows") or [])
    if not rows:
        return None

    method = str(case_record.get("method") or "")
    test_type = str(case_record.get("test_type") or "")
    kind = str(case_record.get("kind") or "")
    verdict = str(case_record.get("verdict") or "OBSERVED")
    case_name = str(case_record.get("case_name") or "TestCenter 实测结果")
    threshold = case_record.get("threshold")
    # A group limit is not a threshold line on individual stream bars.
    max_loss_pct = (None if case_record.get("loss_scope") == "aggregate"
                    else _finite_float(case_record.get("max_loss_pct")))
    max_latency_us = _finite_float(case_record.get("max_latency_us"))
    expect = case_record.get("expect") or {}

    protocol_rows = [r for r in rows if r.get("row_type") == "protocol"]
    stream_rows = [r for r in rows if r.get("row_type") == "stream"]
    port_rows = [r for r in rows if r.get("row_type") == "port"]

    is_traffic_streams = bool(
        stream_rows and not (method == "protocol" and protocol_rows) and kind not in {
            "errored_frames_filtering", "igmpv2_join_leave", "broadcast_forwarding",
        }
    )
    target_streams = stream_rows[:8] if is_traffic_streams else []
    has_loss = max_loss_pct is not None or any(
        _finite_float(r.get("frame_loss_pct")) is not None for r in target_streams
    )
    has_avg_lat = any(_finite_float(r.get("avg_latency_us")) is not None for r in target_streams)
    has_max_lat = max_latency_us is not None or any(
        _finite_float(r.get("max_latency_us")) is not None for r in target_streams
    )
    has_lat = has_avg_lat or has_max_lat

    width = 960
    height = 740 if (is_traffic_streams and (has_loss or has_lat)) else 500
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font_title = _load_font(19)
    font_bold = _load_font(14)
    font_small = _load_font(12)

    draw.rounded_rectangle(
        [18, 14, width - 18, height - 14], radius=10,
        fill=(255, 255, 255), outline=(203, 213, 225), width=2,
    )
    draw.rounded_rectangle(
        [20, 16, width - 20, 58], radius=8,
        corners=(True, True, False, False), fill=(30, 41, 59),
    )
    title_txt = _fit_text(draw, f"实测结果图表  |  {case_name}", font_title, width - 220)
    draw.text((34, 24), title_txt, fill=(255, 255, 255), font=font_title)

    badge_bg, badge_fg = _VERDICT_BADGE.get(verdict, ((241, 245, 249), (51, 65, 85)))
    draw.rounded_rectangle([width - 170, 22, width - 32, 52], radius=6, fill=badge_bg)
    vw = draw.textlength(verdict, font=font_bold)
    draw.text((width - 101 - vw / 2, 28), verdict, fill=badge_fg, font=font_bold)

    footer_text = f"共 {len(rows)} 条实测记录"
    if method == "protocol" and protocol_rows:
        y_cur = 78
        draw.text((36, y_cur), "协议会话状态与报文计数：", fill=(15, 23, 42), font=font_bold)
        y_cur += 26
        for prow in protocol_rows[:6]:
            proto = str(prow.get("protocol", "")).upper()
            port = str(prow.get("port", ""))
            if proto == "BGP":
                st = str(prow.get("router_state") or "UNKNOWN")
                ok = st.upper() == "ESTABLISHED"
                detail = (
                    f"AS {prow.get('local_as', '')}->{prow.get('remote_as', '')} | "
                    f"Open {prow.get('tx_open', 0)}/{prow.get('rx_open', 0)} | "
                    f"KA {prow.get('tx_keepalive', 0)}/{prow.get('rx_keepalive', 0)}"
                )
            elif proto == "OSPF":
                st = str(prow.get("adjacency_status") or prow.get("router_state") or "UNKNOWN")
                ok = st.upper() == "FULL"
                detail = (
                    f"State {prow.get('router_state', '')} | "
                    f"Hello TX/RX {prow.get('tx_hello', 0)}/{prow.get('rx_hello', 0)}"
                )
            else:
                bound = int(prow.get("currently_bound", 0) or 0)
                target = int(prow.get("num_sessions", 0) or 0)
                st = f"{bound}/{target} BOUND"
                ok = target > 0 and bound == target
                detail = (
                    f"Attempted {prow.get('total_attempted', 0)} | "
                    f"Failed {prow.get('total_failed', 0)}"
                )
            c_bg = (220, 252, 231) if ok else (254, 226, 226)
            c_fg = (21, 128, 61) if ok else (185, 28, 28)
            draw.rounded_rectangle(
                [36, y_cur, width - 36, y_cur + 36], radius=6,
                fill=(248, 250, 252), outline=(203, 213, 225),
            )
            draw.text((50, y_cur + 9), f"{port}  {proto}", fill=(15, 23, 42), font=font_bold)
            draw.rounded_rectangle([180, y_cur + 6, 330, y_cur + 30], radius=4, fill=c_bg)
            draw.text(
                (190, y_cur + 10), _fit_text(draw, st, font_small, 130),
                fill=c_fg, font=font_bold,
            )
            draw.text(
                (346, y_cur + 10), _fit_text(draw, detail, font_small, width - 400),
                fill=(51, 65, 85), font=font_small,
            )
            y_cur += 44
        if stream_rows and y_cur < 260:
            labels = _stream_chart_labels(stream_rows[:6])
            tx_vals = _safe_metric_vals(stream_rows[:6], "tx_frames")
            rx_vals = _safe_metric_vals(stream_rows[:6], "rx_frames")
            _draw_result_chart_bars(
                draw, plot_box=(110, y_cur + 28, width - 42, height - 66),
                labels=labels,
                series=[
                    ("TX 发送帧", tx_vals, (37, 99, 235)),
                    ("RX 接收帧", rx_vals, (22, 163, 74)),
                ],
                unit="frames", font_small=font_small, font_bold=font_bold,
            )
        footer_text = f"协议会话 {len(protocol_rows)} 条 | 伴随流 {len(stream_rows)} 条"

    elif method == "traffic" or stream_rows or port_rows:
        if stream_rows:
            target_rows = target_streams
            labels = _stream_chart_labels(target_rows)
            tx_vals = _safe_metric_vals(target_rows, "tx_frames")
            rx_vals = _safe_metric_vals(target_rows, "rx_frames")
            top_y1 = 336 if (has_loss or has_lat) else height - 76
            draw.text((38, 72), "固定流收发帧数对比（TX vs RX）", fill=(15, 23, 42), font=font_bold)
            _draw_result_chart_bars(
                draw, plot_box=(110, 106, width - 42, top_y1),
                labels=labels,
                series=[
                    ("TX 发送帧", tx_vals, (37, 99, 235)),
                    ("RX 接收帧", rx_vals, (22, 163, 74)),
                ],
                unit="frames", font_small=font_small, font_bold=font_bold,
            )
            if has_loss or has_lat:
                bot_y0 = 408
                bot_y1 = height - 76
                loss_vals = _safe_metric_vals(target_rows, "frame_loss_pct")
                lat_series: list[tuple[str, list[float | None], tuple[int, int, int]]] = []
                if has_avg_lat:
                    lat_series.append((
                        "平均时延 (µs)",
                        _safe_metric_vals(target_rows, "avg_latency_us"),
                        (124, 58, 237),
                    ))
                if has_max_lat:
                    lat_series.append((
                        "最大时延 (µs)",
                        _safe_metric_vals(target_rows, "max_latency_us"),
                        (234, 88, 12),
                    ))
                limit_label = (
                    f"最大时延上限 {max_latency_us} µs" if max_latency_us is not None else None
                )
                if has_loss and has_lat:
                    draw.text((38, 374), "逐流丢包率对比（%）", fill=(15, 23, 42), font=font_bold)
                    _draw_result_chart_bars(
                        draw, plot_box=(92, bot_y0, 456, bot_y1),
                        labels=labels,
                        series=[("丢包率 (%)", loss_vals, (220, 38, 38))],
                        unit="%", threshold_val=max_loss_pct,
                        font_small=font_small, font_bold=font_bold,
                    )
                    draw.text(
                        (494, 374), "逐流转发时延对比（µs）",
                        fill=(15, 23, 42), font=font_bold,
                    )
                    _draw_result_chart_bars(
                        draw, plot_box=(544, bot_y0, width - 38, bot_y1),
                        labels=labels, series=lat_series,
                        threshold_val=max_latency_us, threshold_label=limit_label,
                        unit="µs", font_small=font_small, font_bold=font_bold,
                    )
                elif has_loss:
                    draw.text((38, 374), "逐流丢包率对比（%）", fill=(15, 23, 42), font=font_bold)
                    _draw_result_chart_bars(
                        draw, plot_box=(110, bot_y0, width - 42, bot_y1),
                        labels=labels,
                        series=[("丢包率 (%)", loss_vals, (220, 38, 38))],
                        unit="%", threshold_val=max_loss_pct,
                        font_small=font_small, font_bold=font_bold,
                    )
                else:
                    draw.text(
                        (38, 374), "逐流转发时延对比（µs）",
                        fill=(15, 23, 42), font=font_bold,
                    )
                    _draw_result_chart_bars(
                        draw, plot_box=(110, bot_y0, width - 42, bot_y1),
                        labels=labels, series=lat_series,
                        threshold_val=max_latency_us, threshold_label=limit_label,
                        unit="µs", font_small=font_small, font_bold=font_bold,
                    )
        else:
            target_rows = port_rows[:8]
            labels = [str(r.get("port", "?")) for r in target_rows]
            tx_vals = _safe_metric_vals(target_rows, "tx_total_frames")
            rx_vals = _safe_metric_vals(target_rows, "rx_sig_frames")
            draw.text(
                (38, 72), "端口收发统计（TX 总帧 vs RX 签名帧）",
                fill=(15, 23, 42), font=font_bold,
            )
            _draw_result_chart_bars(
                draw, plot_box=(110, 108, width - 42, height - 76),
                labels=labels,
                series=[
                    ("TX 发送帧", tx_vals, (37, 99, 235)),
                    ("RX 接收帧", rx_vals, (22, 163, 74)),
                ],
                unit="frames", font_small=font_small, font_bold=font_bold,
            )
        signatures = {r.get("port"): _finite_float(r.get("rx_sig_frames")) for r in port_rows}
        silent_notes = []
        for port, role in expect.items():
            if role == "silent":
                count = signatures.get(port)
                text = _fmt_metric_num(count) if count is not None and count >= 0 else "缺测"
                silent_notes.append(f"静默口 {port} RX签名={text}")
        stream_notes: list[str] = []
        if stream_rows:
            for lbl, r in zip(labels[:4], target_rows[:4], strict=True):
                segs = []
                if _finite_float(r.get("frame_loss_pct")) is not None:
                    segs.append(f"丢包{_fmt_metric_num(r.get('frame_loss_pct'))}%")
                if _finite_float(r.get("avg_latency_us")) is not None:
                    segs.append(f"均延{_fmt_metric_num(r.get('avg_latency_us'))}µs")
                if segs:
                    stream_notes.append(f"{lbl} {'/'.join(segs)}")
        footer_text = " | ".join(silent_notes + stream_notes) or footer_text

    elif kind == "errored_frames_filtering":
        labels = [
            f"{_ERROR_TYPE_LABELS.get(str(r.get('error_type', '')), r.get('error_type', '?'))}"
            f" ({r.get('frame_size', '?')}B)"
            for r in rows[:8]
        ]
        tx_vals = _safe_metric_vals(rows[:8], "tx_frames")
        rx_vals = _safe_metric_vals(rows[:8], "rx_frames")
        draw.text(
            (38, 72), "错帧过滤实测（发送错帧 vs 接收漏过帧，理想 RX=0）",
            fill=(15, 23, 42), font=font_bold,
        )
        _draw_result_chart_bars(
            draw, plot_box=(110, 108, width - 42, height - 76),
            labels=labels,
            series=[("TX 错帧数", tx_vals, (234, 88, 12)), ("RX 漏过帧", rx_vals, (220, 38, 38))],
            unit="frames", font_small=font_small, font_bold=font_bold,
        )

    elif kind == "igmpv2_join_leave":
        labels = [
            f"{r.get('group_count', '?')}组@{_fmt_metric_num(r.get('load_pct'))}%"
            for r in rows[:8]
        ]
        join_vals = _safe_metric_vals(rows[:8], "max_join_latency_us")
        leave_vals = _safe_metric_vals(rows[:8], "max_leave_latency_us")
        draw.text((38, 72), "IGMPv2 入组 / 离组最大时延 (µs)", fill=(15, 23, 42), font=font_bold)
        _draw_result_chart_bars(
            draw, plot_box=(110, 108, width - 42, height - 76),
            labels=labels,
            series=[
                ("入组时延 (µs)", join_vals, (37, 99, 235)),
                ("离组时延 (µs)", leave_vals, (124, 58, 237)),
            ],
            unit="µs", font_small=font_small, font_bold=font_bold,
        )
        failed = _safe_metric_vals(rows, "failed_joins")
        total = "缺测" if None in failed else _fmt_metric_num(
            sum(v for v in failed if v is not None)
        )
        footer_text = f"入组失败次数 {total}"

    else:
        metric_spec = {
            "throughput": ("throughput_pct", "原厂吞吐档位（以太网线速 %）", "%", None),
            "latency": ("max_latency_us", "最大转发时延 (µs)", "µs", None),
            "frame_loss": ("frame_loss_pct", "丢包率 (%)", "%", 100.0),
            "back_to_back": ("burst_frames", "无丢包突发帧数", "frames", None),
            "forwarding": ("forwarding_fps", "转发速率 (fps)", "fps", None),
            "max_forwarding": ("forwarding_fps", "转发速率 (fps)", "fps", None),
            "addr_caching": ("address_count", "MAC 地址缓存容量 (条)", "条", None),
            "addr_learning": ("learning_fps", "MAC 学习速率 (fps)", "fps", None),
        }.get(test_type)
        if kind == "broadcast_forwarding":
            metric_spec = ("forwarding_fps", "广播转发速率 (fps)", "fps", None)
        if metric_spec is not None:
            key, title_label, unit, y_ov = metric_spec
            sub_rows = rows[:10]
            labels = []
            for idx, r in enumerate(sub_rows):
                fs = r.get("frame_size")
                load = r.get("load_pct", r.get("offered_pct"))
                if (
                    fs is not None
                    and load is not None
                    and test_type in {"latency", "frame_loss", "max_forwarding"}
                ):
                    labels.append(f"{fs}B@{_fmt_metric_num(load)}%")
                elif fs is not None:
                    labels.append(f"{fs}B")
                else:
                    labels.append(f"#{idx + 1}")
            vals = _safe_metric_vals(sub_rows, key)
            t_val = (
                float(threshold["value"])
                if threshold and threshold.get("metric") == key
                else None
            )
            series = [(title_label, vals, (29, 78, 216))]
            analysis = case_record.get("rate_analysis") or {}
            derived = analysis.get("derived", [])[:len(sub_rows)]
            if (test_type == "throughput" and t_val is None and derived
                    and all(r.get("tx_l1_bps") is not None for r in sub_rows)
                    and all("effective_l1_bps_from_fps" in d for d in derived)):
                scale = 1000 if max(r["tx_l1_bps"] for r in sub_rows) < 1_000_000 else 1_000_000
                unit = "kbps" if scale == 1000 else "Mbps"
                title_label = f"本次运行的以太网 L1 速率（{unit}）"
                series = [
                    ("发送实测", [round(r["tx_l1_bps"] / scale, 3) for r in sub_rows],
                     (29, 78, 216)),
                    ("按转发帧率折算", [round(d["effective_l1_bps_from_fps"] / scale, 3)
                                       for d in derived], (13, 148, 136)),
                ]
            draw.text((38, 72), title_label, fill=(15, 23, 42), font=font_bold)
            _draw_result_chart_bars(
                draw, plot_box=(110, 108, width - 42, height - 76),
                labels=labels,
                series=series,
                unit=unit, y_max_override=y_ov, threshold_val=t_val,
                font_small=font_small, font_bold=font_bold,
            )
            losses = [
                v for r in sub_rows
                if (v := _finite_float(r.get("frame_loss_pct"))) is not None
            ]
            lats = [
                v for r in sub_rows
                if (v := _finite_float(r.get("avg_latency_us"))) is not None
            ]
            parts = [f"本次展示 {len(sub_rows)}/{len(rows)} 行"]
            if analysis:
                parts.append(f"每档 {analysis['duration_sec']} 秒")
                if "short_duration" in analysis["warnings"]:
                    parts.append("短测，未验证持续吞吐")
                if "buffer_suspected" in analysis["warnings"]:
                    parts.append("可能存在排队缓冲")
            elif test_type == "latency":
                parts.append("仅显示时延，不推算转发帧率")
            if losses:
                loss_rng = f"{_fmt_metric_num(min(losses))}%~{_fmt_metric_num(max(losses))}%"
                parts.append(f"丢包率范围 {loss_rng}")
            if lats:
                parts.append(f"各档平均时延最高 {_fmt_metric_num(max(lats))} µs")
            footer_text = " | ".join(parts) or footer_text
        else:
            y_cur = 82
            draw.text((36, y_cur), "实测对象/原生结果明细：", fill=(15, 23, 42), font=font_bold)
            y_cur += 28
            for r in rows[:8]:
                txt = ", ".join(f"{k}={v}" for k, v in r.items() if v is not None)
                draw.rounded_rectangle(
                    [36, y_cur, width - 36, y_cur + 34], radius=6,
                    fill=(248, 250, 252), outline=(203, 213, 225),
                )
                draw.text(
                    (48, y_cur + 9), _fit_text(draw, txt, font_small, width - 96),
                    fill=(30, 41, 59), font=font_small,
                )
                y_cur += 42

    if point := case_record.get("missing_point"):
        load = f" @ {_fmt_metric_num(point['load_pct'])}%" if "load_pct" in point else ""
        footer_text = f"缺测 {point['frame_size']} B{load}，第 {point['trial']} 次 | {footer_text}"
    draw.rectangle(
        [32, height - 48, width - 32, height - 20],
        fill=(248, 250, 252), outline=(226, 232, 240),
    )
    draw.text(
        (44, height - 41), _fit_text(draw, footer_text, font_small, width - 88),
        fill=(71, 85, 105), font=font_small,
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _infer_case_title(method: str, params: dict[str, Any]) -> tuple[str, str, str]:
    if method == "methodology":
        key = params["methodology"]
        if key not in FIELDS:
            name = inventory().get(key, {}).get("title") or key
            if resource_only(key):
                return name, f"核对原厂 {key} 零端口模板、资源依赖及离线序列。", "中"
            return name, f"核对原厂 {key} 的端口分组和离线测试序列。", "中"
        title, objective = {
            "DHCPRATE": ("DHCP 会话建立速率", "在指定会话总数下，测定可稳定建立会话的速率。"),
            "DHCPSCALE": ("DHCP 会话容量", "在指定请求速率下，测定可稳定建立的会话数量。"),
            "RTRSCALEBGP": ("BGP IPv4 会话与路由规模", "验证每端口的 BGP 会话数与路由数。"),
        }[key]
        return title, objective, "高"
    if method == "http":
        return "有状态 HTTP 负载配置", "用客户端与服务器配置各阶段目标，待实测连接和事务。", "高"
    if method == "fib":
        if params.get("kind") == "ospf_fib_search":
            return ("OSPFv2 FIB 容量搜索",
                    "搜索可逐前缀零丢包转发的最大路由规模，并核对实际入表数。", "高")
        return "OSPFv2 前缀转发验证", "在指定路由规模下验证通告及逐前缀可达性。", "高"
    if method == "convergence":
        return "OSPFv2 撤路收敛测试", "使用厂商序列在发流中撤路、采样、测量并恢复通告。", "高"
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
    name_tag = f"[{s['name']}] " if s.get("name") else ""
    mac_dst = s.get("mac_dst") or ("ARP解析" if "gateway" in s else "-")
    parts = [
        f"流{idx}{name_tag}（{s['tx_port']} -> {rx}）：帧长 {s['frame_size']} 字节，速率 {rate}",
        f"MAC {s['mac_src']} -> {mac_dst}",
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
    if "gateway" in s:
        parts.append(f"下一跳网关 {s['gateway']}")
    if "ip_dscp" in s:
        parts.append(f"DSCP {s['ip_dscp']}")
    if "l4_protocol" in s:
        l4_key = s["l4_protocol"]
        l4 = l4_key.upper()
        parts.append(f"{l4} {s[f'{l4_key}_src_port']} -> {s[f'{l4_key}_dst_port']}")
    return "，".join(parts)


def _format_host_summary(h: dict[str, Any]) -> str:
    extra = []
    if "vlan_id" in h:
        extra.append(f"VLAN {h['vlan_id']}(PCP {h.get('vlan_user_priority', 0)})")
    if h.get("enable_ping_response"):
        extra.append("响应 Ping")
    suffix = f"，{'，'.join(extra)}" if extra else ""
    return (
        f"端口 {h['port']} 配置三层 Host（IPv4 {h['ip_addr']}/{h.get('prefix_length', 24)}，"
        f"网关 {h['gateway']}，MAC {h['mac_addr']}{suffix}）"
    )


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
    if method == "methodology" and resource_only(params["methodology"]):
        return ["本地 TestCenter 5.18 已安装原厂包。禁止启动序列或检查外部资源。"]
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
    for host in params.get("hosts") or []:
        if host.get("vlan_id") is not None and int(host["vlan_id"]) not in vlan_ids:
            vlan_ids.append(int(host["vlan_id"]))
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
    elif method == "traffic":
        has_l3_arp = bool(params.get("hosts")) or any(
            "gateway" in s for s in (params.get("streams") or [])
        )
        if has_l3_arp:
            lines.append(
                f"{len(lines) + 1}、DUT 已配置对应三层网关接口及可达路由，"
                f"支持 ARP 解析与跨网段转发{vlan_suffix}。",
            )
        elif vlan_suffix:
            lines.append(f"{len(lines) + 1}、DUT 对接端口已完成 VLAN 透传/隔离配置{vlan_suffix}。")
    if method in {"protocol", "fib", "convergence"}:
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
        detail.append(f"每档 {params['duration_sec']} 秒")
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


def _package_steps(key: str, settings: dict[str, Any]) -> list[str]:
    if resource_only(key):
        steps = [f"1、用 1/1 初始化离线会话，加载 {key} 零端口模板，外部资源列表留空。"]
    else:
        steps = [f"1、按拓扑中的端口分组加载原厂 {key} 离线方案。"]
    if not settings:
        return steps + ["2、测试参数沿用原厂默认值。"]
    try:
        specs = setting_specs(key)
    except (OSError, ValueError):
        specs = {}
    # Only show explicit, editable values. Never dump package metadata or credentials.
    overrides = []
    for name, value in settings.items():
        if name not in specs:
            overrides.append(f"{name}（值已隐藏）")
            continue
        text = json.dumps(value, ensure_ascii=False) if isinstance(value, list) else str(value)
        unit = specs[name].get("units")
        if len(text) > 160:
            text = text[:150] + "…（完整值见原厂用例）"
        overrides.append(f"{name}={text}" + (f" {unit}" if unit else ""))
    steps.append(f"2、指定 {'、'.join(overrides)}。其余测试参数沿用原厂默认值。")
    return steps


def _methodology_steps(params: dict[str, Any]) -> list[str]:
    key, s = params["methodology"], params["settings"]
    if key not in FIELDS:
        return _package_steps(key, s)
    first, second = params["ports"]

    def axis(label: str, name: str, step: str) -> str:
        low, high = s[f"Min{name}"], s[f"Max{name}"]
        mode = s.get(f"{name}SearchMode", "Binary Search")
        if mode in {"Fixed Minimum", "Fixed Maximum"} or low == high:
            return f"{label}固定为 {high if mode == 'Fixed Maximum' else low}"
        return f"{label}按 {low}–{high} 二分搜索，步长 {s[step]}"

    if key == "RTRSCALEBGP":
        roles = f"{first} 为西侧，{second} 为东侧"
        plan = [
            axis("每端口会话数", "Sessions", "BinarySearchStepValue"),
            axis("每端口路由数", "Routes", "RoutesBinarySearchStepValue"),
        ]
        sides = [("West", "西侧"), ("East", "东侧")]
    else:
        server = {True: "仿真服务器", False: "流量主机"}.get(
            s.get("EnableDhcpServerEmulation"), "服务器或流量主机"
        )
        roles = f"{first} 为 DHCP 客户端，{second} 为{server}"
        step = "BenchmarkStabilityIteratorStepValue"
        if key == "DHCPRATE":
            plan = [f"固定 {s['DhcpSessionCount']} 个会话",
                    axis("请求速率（会话/秒）", "RequestRate", step)]
        else:
            plan = [f"请求速率固定为 {s['DhcpPortRequestRate']} 会话/秒",
                    axis("会话数", "DeviceCount", step)]
        sides = [("", "")]
    units = {"PERCENT_LINE_RATE": "%", "Percent (%)": "%", "FRAMES_PER_SECOND": "帧/秒"}
    loads = []
    for side, label in sides:
        if s.get(side + "EnableTraffic"):
            unit = s[side + "TrafficLoadUnit"]
            loads.append(f"{label}{s[side + 'TrafficLoad']} {units.get(unit, unit)}")
    traffic = (f"业务流负载为{'、'.join(loads)}，时长 {s['TrafficDuration']} 秒"
               if loads else "未启用业务流")
    return [f"1、加载原厂 {key} 离线配置，{roles}。", f"2、{'，'.join(plan)}。", f"3、{traffic}。"]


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
            extra = []
            for src, dst in (("src", "dst"), ("dst", "src")):
                if src == "dst" and params.get("direction") != "bidirectional":
                    break
                hop = st.get(f"{src}_gateway")
                target = hop["mac"] if hop else st[f"{dst}_mac"]
                gw = f"（下一跳 {hop['ip']}）" if hop else ""
                extra.append(f"MAC {st[f'{src}_mac']} → {target}{gw}")
            if "vlan_id" in st:
                extra.append(f"VLAN {st['vlan_id']} (PCP {st.get('vlan_pcp', 0)})")
            if "ether_type" in st:
                extra.append(f"EtherType 0x{st['ether_type']}")
            if "src_ip" in st:
                arrow = "↔" if params.get("direction") == "bidirectional" else "→"
                extra.append(f"IPv4 {st['src_ip']} {arrow} {st['dst_ip']}")
            steps.append(f"3、自定义流使用{'，'.join(extra)}。")
            for host in params.get("hosts", []):
                steps.append(f"{len(steps) + 1}、{_format_host_summary(host)}。")
            if params.get("hosts"):
                steps.append(f"{len(steps) + 1}、真机启动搜索前核对两端 ARP 和下一跳 MAC。")
    elif method == "methodology":
        steps = _methodology_steps(params)
    elif method == "http":
        units = {"cps": "连接/秒", "concurrent": "并发连接", "tps": "事务/秒"}
        for profile in params["profiles"]:
            client, server = profile["client"], profile["server"]
            phases = "、".join(
                f"{p['target']} {units[profile['metric']]}（爬坡 {p['ramp_sec']} 秒，"
                f"持续 {p['steady_sec']} 秒）" for p in profile["phases"]
            )
            steps.append(
                f"{len(steps) + 1}、HTTP/1.1 {client['ip_addr']} → {server['ip_addr']}"
                f":{profile['server_port']}，响应体 {profile['response_bytes']} B，"
                f"连接上限 {profile['max_open_connections']}，目标为 {phases}。"
            )
    elif method in {"convergence", "fib"}:
        for sess in params["sessions"]:
            steps.append(f"{len(steps) + 1}、{_format_session_summary(sess)}。")
        scope = (f"从 {params['prefix_start']}/{params['prefix_length']} 开始通告 "
                 f"{params['route_count']} 个 Summary LSA 前缀，帧长 {params['frame_size']} B")
        if method == "fib":
            detail = f"总速率 {params['rate_pps']} pps，度量值 {params['metric']}，依次覆盖各前缀"
            if params.get("kind") == "ospf_fib_search":
                scope = (f"从 {params['prefix_start']}/{params['prefix_length']} 起，"
                         f"按 {params['min_routes']}–{params['route_count']} 条二分搜索，"
                         "精度 1 条。同步调整通告数量和目的地址数量，"
                         f"帧长 {params['frame_size']} B")
                detail += (f"。每档等待 OSPF 邻接就绪，再等 {params['settle_s']} 秒，"
                           f"配置发流 {params['duration_s']} 秒并保留逐流统计")
        else:
            detail = (f"负载 {params['load_pct']}%，"
                      f"收敛等待上限 {params['max_convergence_sec']} 秒，"
                      "按厂商序列发流、撤路、采样、测量及重新通告")
        steps.append(f"{len(steps) + 1}、{scope}，{detail}。")
    elif method in {"traffic", "protocol"}:
        sessions = params.get("sessions") or ([params] if "protocol" in params else [])
        for sess in sessions:
            steps.append(f"{len(steps) + 1}、{_format_session_summary(sess)}。")
        for host in params.get("hosts") or []:
            steps.append(f"{len(steps) + 1}、{_format_host_summary(host)}。")
        for idx, stream in enumerate(params.get("streams", []), 1):
            steps.append(f"{len(steps) + 1}、配置{_format_stream_summary(idx, stream)}。")
        has_arp = bool(params.get("hosts")) or any(
            "gateway" in s for s in (params.get("streams") or [])
        )
        if has_arp and params.get("arp_resolve") is not False:
            steps.append(
                f"{len(steps) + 1}、真机发流前对已配三层 Host 与网关流"
                "执行 ARP 解析（sth::arp_control）。",
            )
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

    generic = method == "methodology" and params["methodology"] not in FIELDS
    scope_str = ", ".join(sanity.get("verified_scope", [])) or (
        "未记录核对范围" if generic else "已校验"
    )
    steps.append(
        f"{len(steps) + 1}、导出原厂配置并完成 XML 回读校验（verified_scope: {scope_str}）。",
    )
    if mode == "live":
        steps.append(
            f"{len(steps) + 1}、启动测试/发流并轮询直至完成或停流，"
            "采集实测统计 rows 判定结果后停流并释放端口。",
        )
    elif generic and resource_only(params["methodology"]):
        steps.append(f"{len(steps) + 1}、保留离线配置，未接入外部服务，未部署或删除实例。")
    else:
        steps.append(
            f"{len(steps) + 1}、当前为离线模式（未连接物理仪表发流），"
            "配置归档为 XML 后供真机加载或按实测流程执行。",
        )
    return steps


def _build_expected(method: str, params: dict[str, Any]) -> str:
    if method == "methodology":
        key, s = params["methodology"], params["settings"]
        if key == "NFVI_ANALYTICS":
            return "零端口，保留本地指标服务默认值，启用 NFVI 结果配置，未采集数据。"
        if resource_only(key):
            return "零端口、无主机绑定，实例删除开关关闭。负载与容量待专项环境实测。"
        if key == "DHCPRATE":
            expected = f"搜索收敛速率 ≥ {s['ExpectedSessionRate']} 会话/秒。"
            if (tol := s.get("ConfiguredBindRateToleranceForResults")) is not None:
                expected += f"每轮实测绑定速率最多可比尝试速率低 {tol:g}%。"
            return expected
        if key == "DHCPSCALE":
            return f"稳定建立的 DHCP 会话数 ≥ {s['ExpectedSessionCount']}。"
        if key != "RTRSCALEBGP":
            return "端口分组与计划一致，配置包含原厂测试序列。性能及达标情况待真机验证。"
        expected = (f"每端口 BGP 会话数 ≥ {s['ExpectedSessionsPerPort']}，"
                    f"路由数 ≥ {s['ExpectedRoutesPerPort']}。")
        return expected + "需另行核实 DUT 的 FIB 实际入表和转发。"
    if method == "http":
        return ("各组使用独立端点。负载目标不代表成功量或最大并发。"
                "需分别实测成功连接速率、同时连接数或事务速率，不能据此判定 RFC 3511 达标。")
    if method == "fib":
        if params.get("kind") == "ospf_fib_search":
            return (f"每档独立流数须等于前缀数，每流发送大于零，{params['ports'][1]} "
                    "逐流收发相等且无重复。需核实 DUT 的 FIB 入表数并排除聚合或默认路由。"
                    f"若上限全部通过，仅说明至少能转发 {params['route_count']} 条前缀。")
        return ("需核对实际学习、硬件安装和逐前缀转发结果。"
                "单档通告数不能证明设备的最大 FIB 容量。")
    if method == "convergence":
        paths = ("有备用出口，需确认主备选路与实际切换。" if len(params["ports"]) == 3
                 else "双口没有备用出口，不验证主备切换。")
        return paths + "需核对邻接和撤路事件，收敛时间以厂商实测报告为准。"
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
        label = ("总体丢包率（总丢帧数 / 总应收帧数）" if params.get("loss_scope") == "aggregate"
                 else "逐流、逐应收口丢包率")
        lines.append(f"{label} ≤ {params['max_loss_pct']}%。")
    if params.get("max_latency_us") is not None:
        lines.append(f"每条应收流的最大时延 ≤ {params['max_latency_us']} µs。")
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


def _rate_note(row: dict[str, Any]) -> str:
    aggregate = row["tx_rate_source"] == "rfc2544_aggregate"
    pps = row.get("tx_target_pps") is not None
    unit = "pps" if pps else "bps"
    target = row.get("tx_target_pps" if pps else "tx_target_bps")
    observed = row.get("tx_pps" if pps else "tx_l1_bps")
    label = "各发送口合计" if aggregate else "逐流采样"
    if not pps:
        label += " L1"
    note = f"{label}，目标 {_fmt_metric_num(target)} {unit}"
    if not aggregate:
        note += f"，有效样本 {row['tx_rate_samples']} 个"
    if observed is not None:
        note += f"，实发{'均值' if not aggregate else ''} {_fmt_metric_num(observed)} {unit}"
    if row.get("tx_rate_samples", 0) >= 2:
        low, high = _fmt_metric_num(row["tx_rate_min"]), _fmt_metric_num(row["tx_rate_max"])
        note += f"，范围 {low}–{high} {unit}"
    if row.get("tx_rate_error_pct") is not None:
        return note + f"，发送偏差 {row['tx_rate_error_pct']:+.6g}%"
    if row.get("tx_estimate_pps") is not None:
        note += f"，按配置时长估算 {_fmt_metric_num(row['tx_estimate_pps'])} pps"
    if row.get("tx_rate_status") == "insufficient_samples":
        hint = {"no_stream_snapshot": "没有流速率快照",
                "no_counter_timestamp": "未取得有效硬件时间戳",
                "too_few_fresh_updates": "硬件时间戳更新次数不足",
                "missing_rate_values": "硬件速率值不全"}.get(row.get("tx_rate_reason"))
        if hint:
            note += f"，{hint}"
        note += "，首个硬件时间戳后至少还需两个有效样本"
    reason = {"missing_line_speed": "缺少协商速率", "insufficient_samples": "样本不足"}
    return note + f"，{reason.get(row.get('tx_rate_status'), '原厂数据不全')}，未计算偏差"


def _summarize_rows(rows: list[dict[str, Any]], limit: int = 8) -> str:
    if not rows:
        return "无实测行"
    formatted: list[str] = []
    # Port totals can occupy the entire preview in a multi-port test.
    preview = sorted(rows, key=lambda row: "tx_rate_source" not in row)[:limit]
    for row in preview:
        details = []
        for key, value in row.items():
            if value is None or (row.get("tx_rate_source") and key.startswith("tx_")
                                 and key not in ("tx_port", "tx_frames")):
                continue
            label = "MbpsLineRate" if key == "throughput_mbps" else key
            details.append(f"{label}={value}")
        if row.get("tx_rate_source"):
            details.append(_rate_note(row))
            if row["tx_rate_source"] == "rfc2544_aggregate" and row.get("tx_pps") is not None:
                details.append(f"实发 {_fmt_metric_num(row['tx_pps'])} 帧/秒")
        formatted.append(f"[{', '.join(details)}]")
    suffix = f" ...（共 {len(rows)} 条）" if len(rows) > limit else ""
    return "；".join(formatted) + suffix


def _throughput_notes(analysis: dict) -> list[str]:
    lines = [
        f"每档 {analysis['duration_sec']} 秒，共 {analysis['trials']} 轮。"
        "发送负载按以太网各发送口合计，MbpsLineRate 为原厂负载字段。"
        "下列转发速率按 ForwardingRate 折算，不能直接推断串口带宽。"
    ]
    if "short_duration" in analysis["warnings"]:
        lines.append("每档不足 60 秒，结果仅供短测参考，尚未验证持续吞吐。")
    for data in analysis["derived"][:8]:
        if "frame_fps" not in data:
            continue
        text = (f"{data['frame_size']} B，转发 {data['frame_fps']:g} 帧/秒，"
                f"折算以太网 L1 {data['effective_l1_bps_from_fps']:,.2f} bps")
        if "ip_datagram_bps_estimate" in data:
            text += f"，无标签 IPv4 数据报估算 {data['ip_datagram_bps_estimate']:,.2f} bps"
        if data.get("buffer_suspected"):
            text += "。零丢包但转发明显慢于发送，时延跨度较大，可能存在排队缓冲"
        lines.append(text + "。")
    return lines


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
        if (result.get("params") or {}).get("max_latency_us") is not None:
            lines.append("固定流判定门槛保存在运行参数与回执中，原厂 XML 不包含这些门槛。")
        else:
            lines.append(
                "注：threshold / max_loss_pct 保存在运行参数与回执中，不包含于原厂 XML 内。"
            )
    if mode == "offline":
        lines.append("发流状态：离线仅导出并核对配置，traffic_sent=false（尚未连接真机测量）。")
        if result.get("method") == "methodology" and result["params"]["methodology"] not in FIELDS:
            checked = sanity.get("verified_settings") or []
            pending = sanity.get("unverified_settings")
            if pending is None:
                pending = [k for k in result["params"]["settings"] if k not in checked]
            if checked:
                lines.append(f"XML 已核对 {'、'.join(checked)}。")
            if pending:
                lines.append(f"XML 尚未核对 {'、'.join(pending)}。")
            if "verified_default_count" in sanity:
                lines.append(f"原厂默认参数已核对 {sanity['verified_default_count']} 项，"
                             f"未能核对 {sanity['unverified_default_count']} 项。")
            if missing := sanity.get("unverified_defaults"):
                lines.append(f"未核实的原厂默认值包括 {'、'.join(missing)}。")
            if differences := sanity.get("different_defaults"):
                lines.append(f"与原厂默认值有差异，使用前需复核 {'、'.join(differences)}。")
            lines.append("未执行原厂测试序列，无实测结果，未判定是否达标。")
        elif result.get("method") == "methodology":
            lines.append("未执行原厂测试序列，未测得会话建立速率或容量，未判定是否达标。")
        if (result.get("params") or {}).get("kind") == "ospf_fib_search":
            lines.append("序列未启动，未测得 FIB 容量。")
    else:
        rows = result.get("rows") or []
        if partial := result.get("partial"):
            lines.append(f"测试未完成，阶段 {result['failure_stage']}，原因 {result['reason']}。"
                         f"已记录 {partial['observed_loads']} 档，仅供排查。")
            if result.get("partial_results"):
                lines.append(f"逐档诊断文件 {result['partial_results']}")
        if analysis := result.get("rate_analysis"):
            lines.extend(_throughput_notes(analysis))
        elif (result.get("params") or {}).get("test_type") == "latency":
            lines.append("时延测试仅列发送侧负载，原厂未提供有效转发帧率。")
        lines.append(f"实测数据条数：{len(rows)} 行；明细：{_summarize_rows(rows)}")
        if result.get("csv"):
            lines.append(f"CSV 实测明细：{result['csv']}")
        if result.get("raw_db"):
            lines.append(f"TestCenter 原始库：{result['raw_db']}")
        if isinstance(sanity.get("arp"), dict):
            arp = sanity["arp"]
            lines.append(
                f"发流前 ARP 解析：arp_resolved={_fmt_bool(arp.get('arp_resolved'))}，"
                f"attempted={arp.get('attempted', 0)}，successful={arp.get('successful', 0)}，"
                f"failed={arp.get('failed', 0)}",
            )
        if result.get("verdict_details"):
            lines.append(f"判定明细：{result['verdict_details']}")
        lines.append(
            f"停流/释放状态：stopped_observed={_fmt_bool(sanity.get('stopped_observed'))}，"
            f"ports_released={_fmt_bool(sanity.get('ports_released'))}",
        )
    if result.get("error"):
        lines.append(f"错误信息：{result['error']}")
    return "\n".join(lines)


def _set_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "CBD5E1")
        borders.append(el)
    tbl_pr.append(borders)


def _build_result_table_data(rec: dict[str, Any]) -> tuple[list[str], list[list[str]]] | None:
    rows = list(rec.get("rows") or [])
    if not rows:
        return None
    method = str(rec.get("method") or "")
    test_type = str(rec.get("test_type") or "")
    kind = str(rec.get("kind") or "")
    protocol_rows = [r for r in rows if r.get("row_type") == "protocol"]
    stream_rows = [r for r in rows if r.get("row_type") == "stream"]
    port_rows = [r for r in rows if r.get("row_type") == "port"]

    if method == "protocol" and protocol_rows:
        headers = ["端口", "协议", "状态", "关键计数"]
        body = []
        for r in protocol_rows[:10]:
            proto = str(r.get("protocol", "")).upper()
            if proto == "BGP":
                st = str(r.get("router_state") or "-")
                cnt = f"Open {r.get('tx_open', 0)}/{r.get('rx_open', 0)}"
            elif proto == "OSPF":
                st = f"{r.get('router_state', '-')}/{r.get('adjacency_status', '-')}"
                cnt = f"Hello {r.get('tx_hello', 0)}/{r.get('rx_hello', 0)}"
            else:
                st = f"{r.get('currently_bound', 0)}/{r.get('num_sessions', 0)}"
                cnt = f"Failed {r.get('total_failed', 0)}"
            body.append([str(r.get("port", "")), proto, st, cnt])
        return headers, body

    if method == "traffic" or stream_rows or port_rows:
        if stream_rows:
            show_max_lat = rec.get("max_latency_us") is not None or any(
                _finite_float(r.get("max_latency_us")) is not None for r in stream_rows[:10]
            )
            headers = ["流名称", "路径", "TX 帧", "RX 帧", "丢包%", "均延(µs)"]
            if show_max_lat:
                headers.append("最大延(µs)")
            body = []
            for r in stream_rows[:10]:
                row_vals = [
                    str(r.get("name") or r.get("stream_id") or "-"),
                    f"{r.get('tx_port', '?')}->{','.join(r.get('rx_ports') or []) or '[]'}",
                    _fmt_metric_num(r.get("tx_frames")),
                    _fmt_metric_num(r.get("rx_frames")),
                    _fmt_metric_num(r.get("frame_loss_pct")),
                    _fmt_metric_num(r.get("avg_latency_us")),
                ]
                if show_max_lat:
                    maximum = _finite_float(r.get("max_latency_us"))
                    if rec.get("max_latency_us") is not None and r.get("rx_ports"):
                        row_vals.append(str(maximum) if maximum is not None else "缺测")
                    else:
                        row_vals.append(_fmt_metric_num(maximum))
                body.append(row_vals)
            return headers, body
        headers = ["端口", "TX 总帧", "RX 签名帧", "RX 总帧"]
        body = [
            [
                str(r.get("port", "")),
                _fmt_metric_num(r.get("tx_total_frames")),
                _fmt_metric_num(r.get("rx_sig_frames")),
                _fmt_metric_num(r.get("rx_total_frames")),
            ]
            for r in port_rows[:10]
        ]
        return headers, body

    if kind == "errored_frames_filtering":
        headers = ["错帧类型", "帧长", "负载%", "TX 错帧", "RX 帧", "厂商判定"]
        body = [
            [
                _ERROR_TYPE_LABELS.get(str(r.get("error_type", "")), str(r.get("error_type", "-"))),
                _fmt_metric_num(r.get("frame_size")),
                _fmt_metric_num(r.get("load_pct")),
                _fmt_metric_num(r.get("tx_frames")),
                _fmt_metric_num(r.get("rx_frames")),
                str(r.get("vendor_passed", "-")),
            ]
            for r in rows[:10]
        ]
        return headers, body

    if kind == "igmpv2_join_leave":
        headers = ["组数", "帧长", "入组最大(µs)", "离组最大(µs)", "丢包%", "失败入组"]
        body = [
            [
                _fmt_metric_num(r.get("group_count")),
                _fmt_metric_num(r.get("frame_size")),
                _fmt_metric_num(r.get("max_join_latency_us")),
                _fmt_metric_num(r.get("max_leave_latency_us")),
                _fmt_metric_num(r.get("frame_loss_pct")),
                _fmt_metric_num(r.get("failed_joins")),
            ]
            for r in rows[:10]
        ]
        return headers, body

    if method == "rfc2544" and test_type == "throughput" and rec.get("rate_analysis"):
        headers = ["帧长 B", "档位 %", "发送 fps", "转发 fps", "折算 L1 kbps", "丢包 %"]
        body = []
        for row, values in zip(rows[:12], rec["rate_analysis"]["derived"][:12], strict=True):
            wire = values.get("effective_l1_bps_from_fps")
            body.append([_fmt_metric_num(value) for value in (
                row.get("frame_size"), row.get("throughput_pct"), row.get("tx_pps"),
                row.get("throughput_fps"), wire / 1000 if wire is not None else None,
                row.get("frame_loss_pct"),
            )])
        return headers, body

    if method in {"rfc2544", "rfc2889"} or kind == "broadcast_forwarding":
        primary_map = {
            "throughput": ("throughput_pct", "吞吐%"),
            "latency": ("max_latency_us", "最大时延(µs)"),
            "frame_loss": ("frame_loss_pct", "丢包%"),
            "back_to_back": ("burst_frames", "突发帧数"),
            "forwarding": ("forwarding_fps", "转发(fps)"),
            "max_forwarding": ("forwarding_fps", "转发(fps)"),
            "addr_caching": ("address_count", "容量(条)"),
            "addr_learning": ("learning_fps", "学习(fps)"),
        }
        pkey, plabel = (
            ("forwarding_fps", "转发(fps)")
            if kind == "broadcast_forwarding"
            else primary_map.get(test_type, ("forwarding_fps", "关键指标"))
        )
        headers = ["帧长", "负载%", plabel, "TX/RX 帧", "丢包%", "均延(µs)"]
        body = []
        for r in rows[:12]:
            load_val = r.get("load_pct", r.get("offered_pct", r.get("offered_load")))
            tx = r.get("tx_frames")
            rx = r.get("rx_frames")
            txrx = (
                f"{_fmt_metric_num(tx)}/{_fmt_metric_num(rx)}"
                if tx is not None or rx is not None
                else "-"
            )
            body.append([
                _fmt_metric_num(r.get("frame_size")),
                _fmt_metric_num(load_val),
                _fmt_metric_num(r.get(pkey)),
                txrx,
                _fmt_metric_num(r.get("frame_loss_pct")),
                _fmt_metric_num(r.get("avg_latency_us")),
            ])
        return headers, body

    cols = list(dict.fromkeys(k for r in rows[:10] for k in r))[:5]
    return cols, [[str(r.get(c, "")) for c in cols] for r in rows[:10]]


def _append_nested_result_table(cell, headers: list[str], body: list[list[str]]) -> None:
    tbl = cell.add_table(rows=len(body) + 1, cols=len(headers))
    _set_table_borders(tbl)
    for col_idx, h_txt in enumerate(headers):
        c = tbl.rows[0].cells[col_idx]
        _set_cell_shading(c, "E2E8F0")
        _write_cell_lines(c, h_txt, bold=True)
    for r_idx, row_vals in enumerate(body, 1):
        for col_idx, val in enumerate(row_vals):
            _write_cell_lines(tbl.rows[r_idx].cells[col_idx], val)
    cell.add_paragraph("")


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
    if (method == "rfc2544" and result.get("state") == "completed"
            and "rate_analysis" not in result):
        result = {**result, "rate_analysis": rfc2544_analysis(params, result.get("rows") or [])}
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
        "missing_point": (result.get("verdict_details") or {}).get("missing_point"),
        "method": method,
        "methodology": params.get("methodology"),
        "test_type": params.get("test_type"),
        "kind": params.get("kind"),
        "threshold": params.get("threshold"),
        "max_loss_pct": params.get("max_loss_pct"),
        "max_latency_us": params.get("max_latency_us"),
        "loss_scope": params.get("loss_scope"),
        "expect": params.get("expect"),
        "rows": list(result.get("rows") or []),
        "rate_analysis": result.get("rate_analysis"),
    }


def write_cases_docx(
    output_path: Path,
    case_records: list[dict[str, Any]],
    title: str | None = None,
    *,
    include_charts: bool = True,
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
                key = rec.get("methodology")
                if key and resource_only(key):
                    dependency = ("需另配指标服务和采集代理。" if key == "NFVI_ANALYTICS"
                                  else "需另配 CloudStress 主机和代理。")
                    _write_cell_lines(value_cell, "无测试端口，外部资源未绑定。" + dependency)
                    continue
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
                paths = rec["traffic_paths"]
                ports = [p["port"] for p in rec["wiring"].get("ports", [])]
                if len(paths) > 12 and set(paths) == {
                    f"{a} -> {b}" for a in ports for b in ports if a != b
                }:
                    paths_desc = f"{len(ports)} 口全网格，每口对其余各口，共 {len(paths)} 个方向"
                elif not paths and rec.get("method") == "methodology":
                    paths_desc = "见原厂序列，未单独核对流向"
                else:
                    paths_desc = "、".join(paths) or "无定向流路径"
                errored = rec.get("kind") == "errored_frames_filtering"
                label = "错帧观察方向" if errored else "预期流向"
                summary_p = value_cell.add_paragraph()
                summary_p.paragraph_format.space_before = Pt(2)
                summary_p.paragraph_format.space_after = Pt(2)
                r = summary_p.add_run(f"端口角色：{port_desc}\n{label}：{paths_desc}")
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
                if row_idx == 9 and include_charts and rec.get("rows"):
                    table_data = _build_result_table_data(rec)
                    if table_data is not None:
                        headers, body_rows = table_data
                        _append_nested_result_table(value_cell, headers, body_rows)
                    chart_bytes = render_results_png(rec)
                    if chart_bytes:
                        pic_p = value_cell.add_paragraph()
                        pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        pic_p.paragraph_format.space_before = Pt(4)
                        pic_p.paragraph_format.space_after = Pt(2)
                        pic_p.add_run().add_picture(io.BytesIO(chart_bytes), width=Cm(11.0))
                        cap_p = value_cell.add_paragraph()
                        cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        cap_r = cap_p.add_run("实测结果图表（自动生成，含实测数值与判定门槛）")
                        cap_r.font.size = Pt(9.0)
                        cap_r.font.name = "微软雅黑"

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
