# -*- coding: utf-8 -*-
"""
规审蜂群 SpecSwarm —— 端到端运行入口（真实可跑）

运行：python main.py
产出：output/审查报告.md、output/transcript.txt（蜂群全过程日志）、output/findings.json、
      output/hits_ticket.json（HITS 人工复核工单）

说明：样例设计输入内置公路审查典型易错点（设计基准期、抗震设防类别），
用于演示审查 Agent 对规范冲突的真实检出能力。
"""

import os
import sys
import json


import logging

logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
logger = logging.getLogger(__name__)


def _log(*args):
    """通过 logging 输出与 CLI 等价的文本，保持脚本输出契约不变。"""
    logger.info(" ".join(str(arg) for arg in args))
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from core.controller import SwarmController

# 样例设计输入（来自某高速公路跨河大桥初步设计）
SAMPLE_DESIGN = {
    "项目": "某高速公路 K12+500 跨河大桥",
    "结构类型": "大桥",
    "跨径_m": 120,
    "设计洪水频率": "1/100",          # 合规（大桥应 1/100）
    "汽车荷载等级": "公路-Ⅰ级",         # 合规
    "设计基准期_年": 50,               # 典型易错点：设计基准期应为 100 年 → 不合规
    "安全等级": "一级",                 # 合规
    "抗震设防类别": "C类",              # 典型易错点：一级安全重要桥梁抗震类别偏低 → 建议级
    "净空": {"车道数": 4, "单车道宽_m": 3.75, "硬路肩_m": 2.5},  # 合规
    "设计速度_kmh": 100,               # 合规
    "路面": {"类型": "沥青混凝土", "压实度_目标": 0.96},  # 合规
    "养护": {"经常检查频率": "每月1次"},  # 合规
}


def main():
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
    os.makedirs(out_dir, exist_ok=True)

    ctrl = SwarmController()
    res = ctrl.run(SAMPLE_DESIGN)

    # 写审查报告
    report_path = os.path.join(out_dir, "审查报告.md")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(res["report_md"])

    # 写蜂群全过程日志
    transcript_path = os.path.join(out_dir, "transcript.txt")
    with open(transcript_path, "w", encoding="utf-8") as f:
        f.write("规审蜂群 SpecSwarm · 蜂群全过程运行日志（WorkSwarm 编排）\n")
        f.write("=" * 60 + "\n")
        for line in res["log"]:
            f.write(line + "\n")

    # 写结构化结论
    findings_path = os.path.join(out_dir, "findings.json")
    with open(findings_path, "w", encoding="utf-8") as f:
        json.dump({
            "stats": res["stats"],
            "cite_ok": res["cite_ok"],
            "findings": res["findings"],
            "summary": res["summary"],
        }, f, ensure_ascii=False, indent=2)

    # 写 HITS 人工复核工单（高严重度结论进入人工签字闭环）；无工单时清理陈旧文件，避免自检假 PASS
    ticket_path = None
    ticket_file = os.path.join(out_dir, "hits_ticket.json")
    if res["hits_ticket"]:
        ticket_path = ticket_file
        with open(ticket_path, "w", encoding="utf-8") as f:
            json.dump(res["hits_ticket"], f, ensure_ascii=False, indent=2)
    elif os.path.exists(ticket_file):
        os.remove(ticket_file)

    # 控制台摘要（交互 Agent 播报）
    _log("=" * 60)
    _log("规审蜂群 SpecSwarm · 运行完成")
    _log("=" * 60)
    _log(f"交互 Agent 播报：{res['summary']}")
    _log(f"引用核验：{'通过' if res['cite_ok'] else '未通过'}")
    _log(f"合规 {res['stats']['合规']} / 不合规 {res['stats']['不合规']} / 建议 {res['stats']['建议']}")
    _log(f"严重度分布：高 {res['stats']['严重度_高']} / 中 {res['stats']['严重度_中']} / 低 {res['stats']['严重度_低']}")
    _log("-" * 60)
    for fnd in res["findings"]:
        if fnd["level"] == "不合规":
            _log(f"  ❌ {fnd['item']}：{fnd['detail']}（{fnd['citation']}）")
            if fnd.get("suggest"):
                _log(f"       ↳ 修订建议：{fnd['suggest']}")
    _log("-" * 60)
    _log(f"产物：{report_path}")
    _log(f"       {transcript_path}")
    _log(f"       {findings_path}")
    if ticket_path:
        _log(f"       {ticket_path}")


if __name__ == "__main__":
    main()
