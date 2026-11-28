"""Render a Chinese Markdown report strictly from the collected evidence."""
from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .executor import CURVE_TX_DURATION_REL_TOL, FrameSeries, RunResult, check_stats
from .planner import (
    CURVE_DRAIN_SEC,
    CURVE_RECOMMENDED_DURATION_SEC,
    CURVE_RESTABILIZE_SEC,
    TestPlan,
)
from .verdict import BURST_OUTCOME_LABELS, ETHERNET_WIRE_OVERHEAD_BYTES, Verdict

REPORT_FILENAME = "report.md"
EVIDENCE_FILENAME = "evidence.json"
TOPOLOGY_FILENAME = "topology.mmd"
VERDICT_FILENAME = "verdict.json"


def product_status_text(status: str) -> str:
    return {"PASS": "达到约定门槛", "FAIL": "未达到约定门槛",
            "NOT_EVALUATED": "未作产品判定"}.get(status, "证据不足，无法判定")


def write_report(result: RunResult, verdict: Verdict, out_dir: str | Path) -> dict[str, Path]:
    """Write report.md, evidence.json, topology.mmd and verdict.json."""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    paths = {
        "report": target / REPORT_FILENAME,
        "evidence": target / EVIDENCE_FILENAME,
        "topology": target / TOPOLOGY_FILENAME,
        "verdict": target / VERDICT_FILENAME,
    }
    paths["report"].write_text(render_report(result, verdict), encoding="utf-8")
    paths["evidence"].write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    paths["topology"].write_text(render_topology(result), encoding="utf-8")
    paths["verdict"].write_text(
        json.dumps(verdict.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return paths


def render_topology(result: RunResult) -> str:
    """Mermaid topology using only ports returned by ``stc_discover``."""
    plan = result.plan
    chassis = plan.intent.chassis
    best = {item.frame_size: item.best_rate for item in result.series}
    rate_key = "fps（合计）" if plan.intent.metric in {"mfr", "frmol"} else plan.rate_key
    rate_prefix = "配置 " if plan.entry.method_id == "rfc2544.throughput" else ""
    labels = []
    for port in plan.ports:
        if port == plan.intent.tx_port:
            rate = best.get(plan.frame_sizes[0])
            unit = "帧" if plan.search_variable == "burst" else rate_key
            suffix = f"<br/>{rate_prefix}{rate:g} {unit}" if rate is not None else ""
            labels.append(f'    TX["{port}{suffix}"]')
        else:
            labels.append(f'    RX_{port.replace("/", "_")}["{port}"]')
    lines = [
        "flowchart LR",
        f'  subgraph CH["机箱 {chassis} (Spirent TestCenter)"]',
        *labels,
        "  end",
        '  subgraph DUT["被测设备 DUT"]',
        '    IN["入口"]',
        '    OUT["出口"]',
        "  end",
    ]
    rx_ids = [f'RX_{port.replace("/", "_")}' for port in plan.intent.rx_ports]
    arrow = "<-->" if plan.bidirectional else "-->"
    lines.append(f'  TX {arrow} IN')
    lines.append(f'  IN {arrow} OUT')
    for rx_id in rx_ids:
        lines.append(f'  OUT {arrow} {rx_id}')
    return "\n".join(lines) + "\n"


def render_report(result: RunResult, verdict: Verdict) -> str:
    """Build the 7-section report body."""
    plan = result.plan
    entry = plan.entry
    lines: list[str] = []
    lines.append(f"# 测试报告：{entry.title}")
    lines.append("")
    product_status = product_status_text(verdict.acceptance_status)
    lines.append(f"- 产品验收：**{product_status}**")
    lines.append(f"- 本次测试状态：**{verdict.status}**")
    lines.append(
        f"- 三态：execution=`{verdict.execution_status}`，"
        f"measurement=`{verdict.measurement_status}`，"
        f"acceptance=`{verdict.acceptance_status}`")
    lines.append(f"- 方法卡：`{entry.method_id}`（feasibility=`{entry.feasibility}`）")
    rfc = entry.rfc
    section = "5.6" if plan.intent.metric == "mfr" else rfc.get("section", "?")
    source = f"https://www.rfc-editor.org/rfc/rfc{rfc.get('number')}.html#section-{section}"
    lines.append(f"- 方法参考：[RFC {rfc.get('number', '?')} §{section}]({source})")
    if rfc.get("coverage"):
        lines.append(f"- 方法覆盖范围：{rfc['coverage']}")
    if rfc.get("update_url"):
        lines.append(f"- 更新依据：[RFC 9004]({rfc['update_url']})")
    lines.append(f"- 机箱：`{plan.intent.chassis}`；后端：`{result.mode}`")
    lines.append(f"- 开始：{result.started_at}；结束：{result.finished_at}")
    lines.append("")

    lines.append("## 1. 概述")
    lines.append("")
    lines.append(verdict.summary)
    lines.append("")
    lines.append("## 2. 拓扑")
    lines.append("")
    lines.append("```mermaid")
    lines.append(render_topology(result).rstrip())
    lines.append("```")
    lines.append("")

    lines.append("## 3. 环境")
    lines.append("")
    server = result.env.get("server", {})
    lines.append(_table(
        ["项目", "值"],
        [
            ["MCP server", f"{server.get('name', '?')} {server.get('version', '')}".strip()],
            ["Python", str(server.get("python", "?"))],
            ["设备回报的后端", str(result.env.get("backend") or "未取得")],
            ["tclsh 存在", str(result.env.get("tclsh", {}).get("exists"))],
            ["tcl_lib_dir 存在", str(result.env.get("tcl_lib_dir", {}).get("exists"))],
            ["native_ready", str(result.env.get("native_ready"))],
            ["机箱", plan.intent.chassis],
            ["端口", ", ".join(plan.ports)],
        ],
    ))
    lines.append("")

    lines.append("## 4. 方法与参数")
    lines.append("")
    forwarding_metric = plan.intent.metric in {"mfr", "frmol"}
    if forwarding_metric:
        lines.append(f"- 指标：{plan.intent.metric.upper()}，硬件发送时长计算实际 fps。")
        if plan.intent.metric == "mfr":
            lines.append(f"- 先搜索零丢包吞吐，再以每端口 {plan.intent.mfr_step_fps} fps "
                         "步进至实测 MOL。")
        lines.append("- 计数：匹配源流和目的口的签名帧，扣除仪表识别的重复帧。"
                     "另列错误出口的签名帧。RFC 的目的 MAC 复核需用抓包证据，"
                     "未接入的端口无法观察泛洪。")
    elif plan.frame_loss_curve:
        points = ", ".join(f"{point:g}%" for point in plan.load_points or ())
        lines.append(f"- 配置提供负载依次为 [{points}]，连续两档零丢帧时结束。")
        lines.append(f"- 每轮发流 {plan.duration_sec:g}s，排空等待 {CURVE_DRAIN_SEC:g}s，"
                     f"轮间恢复等待至少 {CURVE_RESTABILIZE_SEC:g}s。")
        if plan.warmup_sec:
            lines.append(f"- 每档先发送 {plan.warmup_sec:g}s 学习帧，随后等待 "
                         f"{CURVE_DRAIN_SEC:g}s 再发试验流量。")
        lines.append(f"- 逐方向核对实际发送时长，采用与验证脚本一致的约 "
                     f"±{CURVE_TX_DURATION_REL_TOL:.0%} 容差，实际平台待校准。")
        if plan.duration_sec < CURVE_RECOMMENDED_DURATION_SEC:
            lines.append(f"- 本次试验采用缩短时长，低于 RFC2544 §24 建议的 "
                         f"{CURVE_RECOMMENDED_DURATION_SEC:g}s，按工程测量记录。")
        lines.append("- 本方法覆盖 RFC2544 §26.3 降载与终止过程。"
                     "仪表配置、计数口径及 RFC 完整条件待现场核对。")
    elif plan.search_kind == "sweep":
        points = ", ".join(f"{point:g}%" for point in plan.load_points or ())
        lines.append(f"- 搜索算法：`sweep`，负载点 [{points}]，每个点一次"
                     f"（RFC2889 §5.1.4.2）")
        lines.append(
            f"- 速率口径：每点以 `{plan.rate_key}` 配置目标负载；"
            "有硬件计时证据时分列实测 Oload 和 FR。")
    elif plan.search_variable == "burst":
        lines.append(f"- 搜索算法：`{plan.search_kind}`，变量 `burst`（突发帧数），"
                     f"范围 [{plan.burst_min}, {plan.burst_max}]，"
                     f"最多 {plan.max_rounds} 轮")
        lines.append(f"- 速率：固定 `{plan.rate_key}`={plan.rate_min:g}")
        lines.append(f"- 每个帧长独立搜索 {plan.burst_repetitions} 次。")
    elif plan.search_kind == "none":
        lines.append(f"- 固定负载单点：`{plan.rate_key}`={plan.rate_max:g}。")
    else:
        lines.append(f"- 搜索算法：`{plan.search_kind}`，变量 `{plan.rate_key}`，"
                     f"范围 [{plan.rate_min:g}, {plan.rate_max:g}]，"
                     f"分辨率 {plan.tolerance_pct:g}%，最多 {plan.max_rounds} 轮")
    if plan.bidirectional:
        lines.append("- 双向使用同轮等配置负载，每端口分别计数。"
                     "丢包判据取较差方向，合计 fps 是该轮各方向 fps 之和。")
    if plan.search_variable == "burst":
        lines.append(f"- 每轮发送一个突发。发流回执后配置观察窗 {plan.duration_sec:g}s，"
                     "下表的计划等待含排空余量。搜索分辨率 1 帧。"
                     f"丢包阈值：{plan.loss_threshold_pct:g}%")
    elif forwarding_metric or plan.frame_loss_curve:
        if not plan.frame_loss_curve:
            lines.append(f"- 单轮时长：{plan.duration_sec:g}s。")
        lines.append("- 丢帧率记录在各负载点，产品验收采用需求明确的阈值。")
    else:
        lines.append(f"- 单轮时长：{plan.duration_sec:g}s；"
                     f"丢包阈值：{plan.loss_threshold_pct:g}%")
    lines.append(f"- 帧长：{', '.join(f'{size}B' for size in plan.frame_sizes)}")
    if entry.procedure_steps:
        lines.append("")
        lines.append(_table(
            ["步骤", "阶段", "动作"],
            [[str(step.get("id", "")), str(step.get("phase", "")),
              str(step.get("action", ""))] for step in entry.procedure_steps],
        ))
    if entry.pass_criteria:
        lines.append("")
        lines.append("通过判据：")
        for criterion in entry.pass_criteria:
            lines.append(f"- `{criterion.get('expression', '')}`"
                         f"（{criterion.get('note', '')}）")
    lines.append("")

    lines.append("## 5. 结果表")
    lines.append("")
    throughput = plan.entry.method_id == "rfc2544.throughput"
    for series in result.series:
        if series.burst_summary is not None:
            lines.extend(_render_burst_repetitions(series))
            continue
        if series.forwarding is not None:
            lines.extend(_render_forwarding(series))
        elif plan.search_kind == "sweep":
            lines.extend(_render_sweep(series))
        else:
            lines.extend(_render_series(
                series, plan.rate_key, plan.search_variable, fixed_load=plan.search_kind == "none",
                throughput=throughput))
        if series.forwarding is None:
            trials = (series.trials[:series.curve["valid_points"]]
                      if series.curve is not None else series.trials)
            points = [(f"轮 {index}", trial.stats) for index, trial in enumerate(trials, 1)]
            if series.final_check:
                points.append(("最终复测", series.final_check.get("stats", {})))
            lines.extend(_render_directions(
                points, include_duration=plan.frame_loss_curve or throughput))
        if plan.intent.test_type == "rfc2889.forwarding_rate":
            lines.extend(_forwarding_units(series, plan))
    if not result.series:
        lines.append("（没有采集到任何 trial）")
    lines.append("")
    snapshots = _per_port_snapshots(result)
    if snapshots:
        for frame_size, rate, elapsed, per_port in snapshots:
            if plan.search_variable == "burst":
                rate_label = f"突发 {rate:g} 帧"
            elif plan.search_kind == "sweep":
                rate_label = f"提供负载 {rate:g}%"
            else:
                rate_label = f"速率 {rate:g} {plan.rate_key}"
            lines.append(f"### 逐端口计数（帧长 {frame_size}B，{rate_label}）")
            lines.append("")
            lines.append(_table(
                ["端口", "发送帧", "接收帧"],
                [[row.get("port", "?"), _format_port_count(row.get("tx_frames")),
                  _format_port_count(row.get("rx_frames"))] for row in per_port],
            ))
            lines.append("")
            if elapsed > 0 and plan.search_variable != "burst":
                fps = "，".join(
                    f"{row.get('port', '?')} {row['rx_frames'] / elapsed:.1f}"
                    for row in per_port if _valid_port_count(row.get("rx_frames"))
                )
                if fps:
                    lines.append("端口接收速率（fps 估算，"
                                 f"帧长 {frame_size}B，时长 {elapsed:g}s）：{fps}")
                    lines.append("")
        lines.append(
            "> 端口级计数（发送侧 GeneratorPortResults / 接收侧 AnalyzerPortResults），"
            "不是流级丢包；通过/失败判定以 §5 的流级结果为准。接收速率按端口级 "
            "rx_frames/elapsed 计算；native elapsed 为宿主计时，含停流观测延迟。")
        lines.append("")
    latency_rows = _latency_rows(result)
    latency_summary = [[
        f"{series.frame_size}B", f"{row['tx_port']} → {row['rx_port']}",
        f"{row['valid']}/{row['planned']}",
        *(_us((row["window_mean_us"] or {}).get(key))
          for key in ("mean", "min", "max", "population_stddev")),
    ] for series in result.series for row in series.latency_summary]
    if latency_summary:
        lines.extend(["### 仪表全窗时延按方向汇总", "", _table(
            ["帧长", "方向", "有效/计划轮", "均值 (µs)", "最小 (µs)", "最大 (µs)",
             "总体标准差 (µs)"], latency_summary),
            "", "每轮采用该方向的仪表全窗均值，各轮等权。产品上限仍按逐轮逐方向读数核对。", ""])
    if latency_rows:
        lines.append("### 零丢包吞吐工作点的仪表时延采样")
        lines.append("")
        lines.append(_table(
            ["帧长", "样本", "速率", "平均时延(us)", "最小(us)", "最大(us)", "丢包率"],
            [[f"{row['frame_size']}B", str(row["sample"]),
              f"{row['rate']:g} {plan.rate_key}",
              _us(row.get("avg_us")), _us(row.get("min_us")), _us(row.get("max_us")),
              _pct(row.get("loss_pct"))] for row in latency_rows],
        ))
        lines.append("")
        lines.append("> 每轮以方向匹配的有效接收帧计算仪表全窗时延。"
                     "方向合成按接收帧数加权，单位为微秒。")
        lines.append("")

    lines.append("## 6. 判定结论")
    lines.append("")
    if forwarding_metric:
        best_header = plan.intent.metric.upper() + "（fps）"
    elif plan.search_kind == "sweep":
        best_header = "最高零丢包负载"
    elif plan.search_variable == "burst":
        best_header = "已观测零丢帧工作点"
    elif plan.search_kind == "none":
        best_header = "测量负载"
    elif throughput and result.mode == "native":
        best_header = "实测吞吐（最低方向）"
    else:
        best_header = "最佳速率"
    best_rows = []
    final_checks = {series.frame_size: series.final_check for series in result.series}
    for item in verdict.per_frame:
        if item.best_rate is None:
            best_value = "—"
        elif forwarding_metric:
            best_value = f"{item.best_rate:g} fps"
        elif plan.search_kind == "sweep":
            best_value = f"{item.best_rate:g}% 负载"
        elif plan.search_variable == "burst":
            best_value = f"{item.best_rate:g} 帧"
        else:
            best_value = f"{item.best_rate:g} {item.rate_key}"
        check = final_checks.get(item.frame_size)
        if not plan.final_check:
            check_label = "关闭"
        elif check is None:
            check_label = "未做"
        elif throughput and check.get("passed"):
            check_label = "丢包判据满足"
        else:
            check_label = "通过" if check.get("passed") else "未通过"
        best_rows.append([
            f"{item.frame_size}B", item.status, best_value, check_label, item.reason])
    if plan.frame_loss_curve or plan.burst_repetitions > 1:
        lines.append(_table(["帧长", "状态", "依据"],
                            [[row[0], row[1], row[4]] for row in best_rows]))
    else:
        lines.append(_table(
            ["帧长", "状态", best_header, "最终复测", "依据"], best_rows))
    if verdict.manual_steps:
        lines.append("")
        lines.append("人工步骤：")
        for step in verdict.manual_steps:
            lines.append(f"1. {step}")
    if verdict.notes:
        lines.append("")
        lines.append("备注：")
        for note in verdict.notes:
            lines.append(f"- {note}")
    lines.append("")

    lines.append("## 7. 附录")
    lines.append("")
    lines.append(f"- 证据文件：`{EVIDENCE_FILENAME}`、`{VERDICT_FILENAME}`、"
                 f"`{TOPOLOGY_FILENAME}`")
    lines.append(f"- 方法卡来源：{entry.source_path.name}；"
                 f"confidence={entry.provenance.get('confidence', '?')}；"
                 f"errata={entry.provenance.get('errata_applied', [])}")
    if entry.required_mcp_calls:
        lines.append("")
        lines.append(_table(
            ["序", "工具", "用途"],
            [[str(call.get("order", "")), str(call.get("tool", "")),
              str(call.get("purpose", ""))] for call in entry.required_mcp_calls],
        ))
    captures = _capture_files(result)
    if captures:
        lines.append("")
        lines.append("抓包文件：")
        for path, count in captures:
            lines.append(f"- `{path}`（pkt_count={count}）")
    if result.errors:
        lines.append("")
        lines.append("错误/未确认项：")
        lines.append("")
        lines.append("```json")
        lines.append(json.dumps(result.errors, ensure_ascii=False, indent=2))
        lines.append("```")
    return "\n".join(lines) + "\n"


def _capture_files(result: RunResult) -> list[tuple[str, int]]:
    """Collect capture files recorded by stc_stop, de-duplicated by path."""
    seen: dict[str, int] = {}
    for series in (run for frame in result.series for run in (frame.burst_runs or [frame])):
        stops = [trial.stop for trial in series.trials]
        if series.forwarding:
            stops.extend(point["trial"]["stop"] for point in series.forwarding["points"])
        if series.final_check:
            stops.append(series.final_check.get("stop"))
        for stop in stops:
            capture = (stop or {}).get("capture") or {}
            for path in capture.get("files", []):
                seen.setdefault(str(path), int(capture.get("pkt_count", 0)))
    return list(seen.items())


def _valid_port_count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _format_port_count(value: Any) -> str:
    return str(value) if _valid_port_count(value) else "—"


def _per_port_snapshots(
        result: RunResult) -> list[tuple[int, float, float, list[dict]]]:
    """Return (frame_size, rate, elapsed_sec, rows) per frame size's best trial."""
    snapshots: list[tuple[int, float, float, list[dict]]] = []
    for series in result.series:
        chosen: tuple[int, float, float, list[dict]] | None = None
        trials = (series.trials[:series.curve["valid_points"]]
                  if series.curve is not None else series.trials)
        candidates = [trial for trial in trials if trial.rate == series.best_rate]
        for trial in reversed(candidates or trials):
            stats = trial.stats or {}
            rows = stats.get("per_port") if isinstance(stats, dict) else None
            if rows:
                chosen = (series.frame_size, trial.rate,
                          stats.get("elapsed_sec") or 0.0, rows)
                break
        if chosen is not None:
            snapshots.append(chosen)
    return snapshots

def _latency_rows(result: RunResult) -> list[dict[str, Any]]:
    """Flatten instrument latency samples for the report table."""
    rows: list[dict[str, Any]] = []
    for series in result.series:
        for sample in series.latency_samples:
            rows.append({"frame_size": series.frame_size, **sample})
    return rows


def _us(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{float(value):g}"


def _pct(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{float(value):g}%"


def _render_burst_repetitions(series: FrameSeries) -> list[str]:
    summary = series.burst_summary
    lines = [f"### 帧长 {series.frame_size}B，独立突发搜索", "",
             f"计划 {summary['planned']} 次，完成 {summary['completed']} 次，"
             f"有效收敛 {summary['valid']} 次。", ""]
    rows = [
        [str(index), BURST_OUTCOME_LABELS[run.burst_outcome], _us(run.best_rate),
         str(len(run.trials)), "未执行" if run.final_check is None else (
             "通过" if run.final_check.get("passed") else "未通过")]
        for index, run in enumerate(series.burst_runs, start=1)
    ]
    lines.extend([_table(["独立搜索", "结果", "已观测工作点 (帧)", "试验轮", "复测"], rows), ""])
    if summary["statistics"]:
        stats = summary["statistics"]
        lines.extend([
            f"已收敛样本统计（帧）：均值 {stats['mean']:g}，最小 {stats['min']:g}，"
            f"最大 {stats['max']:g}，总体标准差 {stats['population_stddev']:g}。",
            "",
        ])
    lines.extend(["每次搜索和复测的原始回执见证据文件的 `burst_runs`。", ""])
    return lines


def _render_series(series: FrameSeries, rate_key: str,
                   search_variable: str = "rate", *, fixed_load: bool = False,
                   throughput: bool = False) -> list[str]:
    lines = [f"### 帧长 {series.frame_size}B"]
    lines.append("")
    has_latency = any(trial.stats.get("latency_avg_us") is not None
                      for trial in series.trials)
    has_jitter = any(trial.stats.get("jitter_avg_us") is not None
                     for trial in series.trials)
    rows = []
    for index, trial in enumerate(series.trials, start=1):
        stats = trial.stats
        row = [
            str(index),
            f"{trial.rate:g}",
            str(stats.get("tx_frames", 0)),
            str(stats.get("rx_frames", 0)),
            str(stats.get("loss_frames", 0)),
            f"{trial.loss_pct:g}",
        ]
        if has_latency:
            latency = stats.get("latency_avg_us")
            row.append(f"{latency:g}" if isinstance(latency, (int, float)) else "—")
        if has_jitter:
            jitter = stats.get("jitter_avg_us")
            row.append(f"{jitter:g}" if isinstance(jitter, (int, float)) else "—")
        if search_variable == "burst":
            row.append(f"{trial.wait_sec:g}" if trial.wait_sec is not None else "—")
        row += ["达到判据" if trial.passed else "未达到", str(trial.stop.get("stopped", "?"))]
        rows.append(row)
    rate_label = "配置速率" if throughput else "速率"
    headers = ["轮次", "突发帧数" if search_variable == "burst"
               else f"{rate_label} ({rate_key})", "tx_frames", "rx_frames", "loss_frames",
               "loss_pct"]
    if has_latency:
        headers.append("平均时延 (us)")
    if has_jitter:
        headers.append("平均抖动 (us)")
    if search_variable == "burst":
        headers.append("计划等待 (s)")
    headers += ["trial 判定", "stop"]
    lines.append(_table(headers, rows))
    lines.append("")
    if search_variable == "burst":
        if series.best_rate is not None:
            measurement = ("收敛突发" if series.burst_outcome == "converged"
                           else "已观测到的零丢帧工作点")
            lines.append(f"{measurement}：**{series.best_rate:g} 帧**")
        if series.burst_outcome:
            lines.append(BURST_OUTCOME_LABELS[series.burst_outcome])
    elif not fixed_load:
        best = (f"{series.best_rate:g} {rate_key}"
                if series.best_rate is not None else "未找到")
        label = "搜索选定的配置速率" if throughput else "该帧长最佳速率"
        lines.append(f"{label}：**{best}**")
    if series.note:
        lines.append(f"注意：{series.note}")
    lines.append("")
    return lines


def _render_sweep(series: FrameSeries) -> list[str]:
    """Render one frame size of an explicit offered-load sweep."""
    lines = [f"### 帧长 {series.frame_size}B（负载扫描）"]
    lines.append("")
    rows = []
    for index, trial in enumerate(series.trials, start=1):
        valid = series.curve is None or index <= series.curve["valid_points"]
        trial_status = ("零丢帧" if trial.passed else "有丢帧") if series.curve is not None else (
            "达到判据" if trial.passed else "未达到")
        stats = trial.stats
        elapsed = stats.get("elapsed_sec") or 0.0
        tx_frames = stats.get("tx_frames", "—")
        rx_frames = stats.get("rx_frames", "—")
        directions = (stats.get("per_flow") or []) if valid else []
        hardware = bool(directions) and all(
            isinstance(row.get("tx_fps"), (int, float))
            and isinstance(row.get("rx_fps"), (int, float)) for row in directions)
        if hardware:
            tx_fps = sum(row["tx_fps"] for row in directions)
            rx_fps = sum(row["rx_fps"] for row in directions)
            source = "模拟" if stats.get("source") == "fake" else "仪表"
        else:
            tx_fps = sum(row["tx_frames"] for row in directions) / elapsed if (
                elapsed > 0 and directions) else None
            rx_fps = sum(row["rx_frames"] for row in directions) / elapsed if (
                elapsed > 0 and directions) else None
            source = "分向计数 / 主机时长"
        rows.append([
            str(index),
            f"{trial.rate:g}",
            str(tx_frames),
            str(rx_frames),
            _fps(tx_fps),
            _fps(rx_fps),
            source if valid else "—",
            str(stats.get("loss_frames", "—")),
            f"{trial.loss_pct:g}" if valid else "—",
            trial_status if valid else "证据不足或试验中断",
            str(trial.stop.get("stopped", "?")),
        ])
    lines.append(_table(
        ["轮次", "配置负载 (%)", "tx_frames", "rx_frames", "tx_fps", "rx_fps",
         "速率依据", "loss_frames", "loss_pct", "trial 判定", "stop"],
        rows,
    ))
    lines.append("")
    if series.curve is None:
        best = (f"{series.best_rate:g}%" if series.best_rate is not None else "未找到")
        lines.append(f"该帧长最高零丢包负载：**{best}**")
    if series.note:
        lines.append(f"注意：{series.note}")
    lines.append("")
    return lines


def _forwarding_units(series: FrameSeries, plan: TestPlan) -> list[str]:
    """Report correct-destination rates per link, using complete stopped trials only."""
    if series.forwarding is None:
        trials = (trial.to_dict() for trial in series.trials)
    else:
        trials = (point["trial"] for point in series.forwarding["points"])
    rows = []
    speed = plan.intent.link_speed_bps
    for index, trial in enumerate(trials, 1):
        if trial.get("stats_source") != "post_stop" or trial.get("stop", {}).get(
                "stopped") != "confirmed":
            continue
        directions, _, _ = check_stats(trial.get("stats", {}), plan, series.frame_size)
        for direction in directions or []:
            duration = direction.get("tx_duration_sec")
            if (type(duration) not in (float, int) or not math.isfinite(duration) or duration <= 0
                    or abs(duration - plan.duration_sec) >
                    plan.duration_sec * CURVE_TX_DURATION_REL_TOL + 1e-12):
                continue
            fps = direction["rx_frames"] / duration
            bits_per_frame = (series.frame_size + ETHERNET_WIRE_OVERHEAD_BYTES) * 8
            pct = 100 * fps * bits_per_frame / speed if speed else None
            share = f"{pct:.8g}" if pct is not None else "缺链路速率"
            if speed and direction["tx_frames"] * bits_per_frame / duration > speed * (1 + 1e-9):
                share = "计数与链路速率不符"
            rows.append([str(index), f"{direction['tx_port']} → {direction['rx_port']}",
                         f"{fps:.8g}", f"{fps * series.frame_size * 8 / 1e6:.8g}", share])
    lines = ["### 各方向转发速率", ""]
    if rows:
        lines += [_table(["轮次", "方向", "接收 fps", "L2 Mbps", "线速占比 (%)"], rows)]
    else:
        lines += ["缺少停流后可核对的逐流计数或仪表发送时长，无法换算。"]
    lines += ["", "同一方向的正确接收帧数除以仪表发送时长得到 fps。L2 Mbps 包含 FCS；"
              "线速占比另计每帧 20 字节开销。"
              "[以太网帧率口径](https://www.rfc-editor.org/rfc/rfc2544.html#appendix-B)", ""]
    return lines


def _render_forwarding(series: FrameSeries) -> list[str]:
    data = series.forwarding
    lines = [f"### 帧长 {series.frame_size}B（{data['metric'].upper()}）", ""]
    if data["mol"]:
        lines.extend([f"最大负载试验实测 Oload {_fps(data['mol']['offered_fps'])} fps。", ""])
    if "start_fps" in data:
        lines.extend([
            f"每端口扫描范围 {data['start_fps']}–{data['symmetric_cap_fps']} fps，"
            f"步长 {data['step_fps']} fps。", "",
        ])
    rows = []
    points = []
    for index, point in enumerate(data["points"]):
        load = point["intended_load"]
        title = f"{index + 1}" + ("（选定）" if index == data["selected"] else "")
        rows.append([title, f"{load['value_per_port']:g} {load['unit']}",
                     _fps(point["offered_fps"]), _fps(point["forwarding_fps"]),
                     _pct(point["loss_pct"])])
        points.append((title, {"per_flow": point["directions"]}))
    if rows:
        lines.extend([_table(["轮次", "每端口配置负载", "合计 Oload fps",
                              "合计 FR fps", "最差方向丢包率"], rows), ""])
        lines.extend(_render_directions(points))
    return lines + [series.note, ""]


def _render_directions(points: list[tuple[str, dict]], *,
                       include_duration: bool = False) -> list[str]:
    rows = [
        [label, f"{row['tx_port']} → {row['rx_port']}", str(row["tx_frames"]),
         str(row["rx_frames"]), str(row["loss_frames"]),
         _fps(row.get("tx_fps")), _fps(row.get("rx_fps")),
         _us(row.get("latency_avg_us")), str(row.get("duplicate_frames", "—")),
         str(row.get("wrong_port_sig_frames", "—")),
         *([_fps(row.get("tx_duration_sec"))] if include_duration else [])]
        for label, stats in points for row in (stats.get("per_flow") or [])
        if row.get("tx_port") and row.get("rx_port")
    ]
    if not rows:
        return []
    return [_table(["轮次", "方向", "TX", "RX", "丢帧", "Oload fps", "FR fps",
                    "平均时延 (µs)", "重复帧", "错口签名帧",
                    *(["仪表发送时长 (s)"] if include_duration else [])], rows), ""]


def _fps(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        cells = [str(cell).replace("|", "\\|") for cell in row]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
