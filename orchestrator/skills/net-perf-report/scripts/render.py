#!/usr/bin/env python3
"""把 report.md 复制为带日期的交付文件，并打印交付路径。

只依赖标准库。默认读取当前目录的 report.md，输出到同目录的 report-YYYYMMDD.md；
同名文件已存在时拒绝覆盖，除非显式给 --force。正文不改，只在开头加一行日期注释。
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

DEFAULT_SOURCE = "report.md"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(
        prog="render.py",
        description="把测试报告复制为带日期的交付文件，并打印路径。",
    )
    parser.add_argument(
        "source",
        nargs="?",
        default=DEFAULT_SOURCE,
        help=f"报告源文件，默认 {DEFAULT_SOURCE}",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="交付文件输出目录，默认与源文件同目录",
    )
    parser.add_argument(
        "--name",
        default=None,
        help="交付文件名（不含扩展名），默认 report-YYYYMMDD",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="目标已存在时覆盖",
    )
    parser.add_argument(
        "--no-header",
        action="store_true",
        help="不在开头加日期注释",
    )
    return parser.parse_args(argv)


def build_target(source: Path, out_dir: str | None, name: str | None, today: dt.date) -> Path:
    """计算交付文件路径，不落盘。"""
    directory = Path(out_dir) if out_dir else source.parent
    stem = name or f"report-{today:%Y%m%d}"
    return (directory / f"{stem}.md").resolve()


def read_report(source: Path) -> str:
    """读取报告正文，去掉可能存在的 BOM。"""
    text = source.read_text(encoding="utf-8-sig")
    if not text.strip():
        raise ValueError(f"源文件为空：{source}")
    return text


def write_report(target: Path, body: str, header: str | None, force: bool) -> None:
    """写出交付文件；目标已存在且未授权覆盖时报错。"""
    if target.exists() and not force:
        raise FileExistsError(f"目标已存在：{target}（加 --force 覆盖）")
    target.parent.mkdir(parents=True, exist_ok=True)
    content = f"{header}\n\n{body}" if header else body
    target.write_text(content, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    """执行复制并打印交付路径。"""
    args = parse_args(argv)
    source = Path(args.source).resolve()
    if not source.is_file():
        print(f"render.py: 找不到源文件：{source}", file=sys.stderr)
        return 2

    now = dt.datetime.now().astimezone()
    target = build_target(source, args.out_dir, args.name, now.date())
    header = None
    if not args.no_header:
        header = (
            f"<!-- 交付副本：{source.name} -> {target.name}；"
            f"生成时间 {now:%Y-%m-%dT%H:%M:%S%z} -->"
        )

    try:
        body = read_report(source)
        write_report(target, body, header, args.force)
    except (OSError, ValueError) as exc:
        print(f"render.py: {exc}", file=sys.stderr)
        return 3

    lines = body.count("\n") + (0 if body.endswith("\n") else 1)
    print(target)
    print(f"已生成交付文件：{target}（{lines} 行）", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
