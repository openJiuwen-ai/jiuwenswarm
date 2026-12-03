#!/usr/bin/env python3
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""csv-summary 技能脚本：把 CSV 汇总成 Markdown 报告（仅标准库）。

用法：
    python3 summarize.py --input data.csv [--output report.md]

退出码：0 成功；2 参数 / 文件错误（错误信息写 stderr）。
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _setup_logging() -> None:
    """INFO 写 stdout，WARNING 及以上写 stderr，只输出消息本身（与命令行约定一致）。

    handler 只挂在本脚本的 logger 上（不向上传播）；重复调用不会重复添加。
    """
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter("%(message)s")
    out = logging.StreamHandler(sys.stdout)
    out.setFormatter(formatter)
    out.addFilter(lambda record: record.levelno < logging.WARNING)
    err = logging.StreamHandler(sys.stderr)
    err.setFormatter(formatter)
    err.setLevel(logging.WARNING)
    logger.addHandler(out)
    logger.addHandler(err)


def _as_number(value: str | None) -> float | None:
    """能解析成数字就返回 float，否则 None（空串不算 0）。"""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _format_number(value: float) -> str:
    """数值统一格式化：整数不带小数点，其余保留 4 位有效小数。"""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def summarize(input_path: Path) -> str:
    """读 CSV，产出 Markdown 报告字符串。"""
    with input_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns: list[str] = list(reader.fieldnames or [])
        rows: list[dict[str, Any]] = list(reader)

    lines: list[str] = ["# CSV 汇总报告", "", f"数据文件：`{input_path}`", ""]

    # ---- 概览 ----
    lines += ["## 概览", "", f"- 数据行数：{len(rows)}", f"- 列数：{len(columns)}"]
    if not rows:
        lines.append("- 无数据行（仅有表头或空文件）")
    lines.append("")

    # ---- 列信息 ----
    lines += ["## 列信息", "", "| 列名 | 非空数 | 去重值数 |", "|---|---|---|"]
    for column in columns:
        values = [row.get(column) for row in rows]
        non_empty = [v for v in values if v is not None and str(v).strip()]
        distinct = {str(v).strip() for v in non_empty}
        lines.append(f"| {column} | {len(non_empty)} | {len(distinct)} |")
    lines.append("")

    # ---- 数值列统计 ----
    numeric: list[tuple[str, list[float]]] = []
    for column in columns:
        numbers = [
            number
            for number in (_as_number(row.get(column)) for row in rows)
            if number is not None
        ]
        if numbers:
            numeric.append((column, numbers))

    lines += ["## 数值列统计", ""]
    if not numeric:
        lines.append("无数值列（所有列都含非数值内容）。")
    else:
        lines += ["| 列名 | 样本数 | min | max | avg |", "|---|---|---|---|---|"]
        for column, numbers in numeric:
            avg = sum(numbers) / len(numbers)
            lines.append(
                f"| {column} | {len(numbers)} | {_format_number(min(numbers))} | "
                f"{_format_number(max(numbers))} | {_format_number(avg)} |"
            )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    _setup_logging()
    parser = argparse.ArgumentParser(description="把 CSV 汇总成 Markdown 报告")
    parser.add_argument("--input", required=True, help="输入 CSV 路径")
    parser.add_argument("--output", default="", help="输出 Markdown 路径（缺省打印到 stdout）")
    args = parser.parse_args(argv)

    input_path = Path(args.input).expanduser()
    if not input_path.is_file():
        logger.error("错误：输入文件不存在：%s", input_path)
        return 2
    try:
        report = summarize(input_path)
    except UnicodeDecodeError as exc:
        logger.error("错误：文件不是 UTF-8 编码：%s", exc)
        return 2
    except csv.Error as exc:
        logger.error("错误：CSV 解析失败：%s", exc)
        return 2

    if args.output:
        output_path = Path(args.output).expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(report, encoding="utf-8")
        logger.info("报告已写入：%s", output_path)
    else:
        # 不传格式化参数：报告正文里的 ``%`` 不会被当成占位符。
        logger.info(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
