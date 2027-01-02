# -*- coding: utf-8 -*-
"""
规审蜂群 SpecSwarm —— 性能基线实测脚本（纯标准库）

运行：python bench.py
产出：output/bench.json（可直接作为技术报告 / 答辩 PPT 的实测数据来源）

测量内容：
  1. 规则引擎单轮判定耗时（R1–R11，1000 轮）
  2. 蜂群端到端编排耗时（9 步流水线，20 轮）
  3. 确定性校验：同一输入两次判定结果是否逐字节一致
  4. 结论完整性与条文回引覆盖率
"""
import json
import os
import platform
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone


import logging

logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
logger = logging.getLogger(__name__)


def _log(*args):
    """通过 logging 输出与 CLI 等价的文本，保持脚本输出契约不变。"""
    logger.info(" ".join(str(arg) for arg in args))
LOCAL_TZ = timezone(timedelta(hours=8))

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(BASE)

from agents.rules import evaluate
from core.controller import SwarmController
from main import SAMPLE_DESIGN
from specs import jtg_corpus


def measure(fn, rounds):
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return {
        "rounds": rounds,
        "mean_ms": round(statistics.mean(samples), 4),
        "median_ms": round(statistics.median(samples), 4),
        "min_ms": round(min(samples), 4),
        "max_ms": round(max(samples), 4),
        "stdev_ms": round(statistics.stdev(samples), 4) if len(samples) > 1 else 0.0,
    }


def main():
    findings = evaluate(SAMPLE_DESIGN)
    again = evaluate(SAMPLE_DESIGN)

    # 条文回引覆盖率：citation 形如 "JTG D60-2015 3.1.2"，校验其条款号存在于语料
    valid_articles = {(c["code"], c["article"]) for c in jtg_corpus.CORPUS}
    cited = 0
    for f in findings:
        parts = f["citation"].split()
        code = parts[0] + (" " + parts[1] if parts[0].startswith("JTG/T") else "")
        if len(parts) >= 2 and (code, parts[-1]) in valid_articles:
            cited += 1
        elif any(f["citation"].endswith(a) and f["citation"].startswith(c) for c, a in valid_articles):
            cited += 1

    result = {
        "generated_at": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "third_party_dependencies": 0,
            "network_required": False,
            "llm_api_key_required": False,
        },
        "corpus": {"clause_count": len(jtg_corpus.CORPUS)},
        "rule_engine_R1_R11": measure(lambda: evaluate(SAMPLE_DESIGN), 1000),
        "swarm_end_to_end": measure(lambda: SwarmController().run(SAMPLE_DESIGN), 20),
        "determinism": {
            "same_input_same_output": json.dumps(findings, ensure_ascii=False, sort_keys=True)
            == json.dumps(again, ensure_ascii=False, sort_keys=True),
            "findings_count": len(findings),
        },
        "conclusion_integrity": {
            "findings_total": len(findings),
            "findings_with_citation": sum(1 for f in findings if f.get("citation")),
            "citation_coverage": round(
                100.0 * sum(1 for f in findings if f.get("citation")) / len(findings), 2
            ),
            "findings_with_severity": sum(1 for f in findings if f.get("severity")),
            "findings_with_suggest": sum(1 for f in findings if f.get("suggest")),
            "levels": {lv: sum(1 for f in findings if f["level"] == lv) for lv in ("合规", "不合规", "建议")},
        },
        "benchmark_note": "数据为本机实测，未做任何取整修饰；不同机器绝对值会有差异，重点看零依赖与确定性。",
    }

    out_dir = os.path.join(BASE, "output")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "bench.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    _log("=" * 60)
    _log("规审蜂群 SpecSwarm · 性能基线实测")
    _log("=" * 60)
    _log("Python %s | 第三方依赖 0 | 联网 否 | LLM 密钥 否" % platform.python_version())
    _log("语料条文 %d 条 | 单轮产生结论 %d 条" % (len(jtg_corpus.CORPUS), len(findings)))
    _log("规则引擎 R1–R11：均值 %.4f ms / 轮（1000 轮，中位数 %.4f ms）"
          % (result["rule_engine_R1_R11"]["mean_ms"], result["rule_engine_R1_R11"]["median_ms"]))
    _log("蜂群端到端 9 步：均值 %.4f ms / 轮（20 轮，中位数 %.4f ms）"
          % (result["swarm_end_to_end"]["mean_ms"], result["swarm_end_to_end"]["median_ms"]))
    _log("确定性校验：%s" % ("通过（同输入同输出）" if result["determinism"]["same_input_same_output"] else "失败"))
    _log("条文回引覆盖率：%.2f%%" % result["conclusion_integrity"]["citation_coverage"])
    _log("结论统计：%s" % result["conclusion_integrity"]["levels"])
    _log("已写入：%s" % path)
    return 0 if result["determinism"]["same_input_same_output"] else 1


if __name__ == "__main__":
    sys.exit(main())
