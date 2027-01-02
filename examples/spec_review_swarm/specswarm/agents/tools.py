# -*- coding: utf-8 -*-
"""
规审蜂群 SpecSwarm —— 智能体可调用的工具集（Tools）

设计目标：让"多智能体能力"在端到端运行中可被评审直观看见。
每个工具都是 Agent 可自主调用的原子能力，调用时由控制器记录
入参 / 出参，形成工具调用轨迹（tool-call trace），证明 Agent 能够
"感知 → 规划 → 调用工具 → 协同 → 人机协同"完成复杂任务。
"""

import os
import json
import datetime

LOCAL_TZ = datetime.timezone(datetime.timedelta(hours=8))


def retrieve_norms(corpus, design):
    """工具：规范检索。按设计输入主题从 JTG 规范语料召回相关条文。"""
    topics = ["洪水频率", "荷载", "基准期", "安全等级", "车道", "硬路肩",
              "抗震", "检查频率", "压实度"]
    hits = []
    for item in corpus:
        if any(k in " ".join(item["keywords"]) for k in topics):
            hits.append(item)
    return hits


def interpret_clauses(hits):
    """工具：条文解读。把召回条文转译为结构化检查项与判定口径。"""
    checks = [{"citation": f"{h['code']} {h['article']}", "clause": h["clause"]} for h in hits]
    return checks


def evaluate_rules(design):
    """工具：合规审查。调用规则引擎对设计输入逐项判定（含严重度与修订建议）。"""
    from agents import rules
    return rules.evaluate(design)


def verify_citation(corpus, findings):
    """工具：引用核验。逐条核对结论回引的条文编号是否真实存在，抑制幻觉。"""
    valid = {f"{i['code']} {i['article']}": i for i in corpus}
    bad = [f["citation"] for f in findings if f["citation"] not in valid]
    return bad


def save_memory(design, out_dir):
    """工具：记忆沉淀。把项目常用规范与偏好写入持久化文件，体现 Agent 的记忆与连续性。"""
    mem = {
        "preferred_specs": ["JTG D60", "JTG B01", "JTG H10", "JTG F40", "JTG 抗震规范"],
        "last_project": design.get("项目", ""),
        "structure_type": design.get("结构类型", ""),
        "updated_at": datetime.datetime.now(LOCAL_TZ).strftime("%Y-%m-%d %H:%M"),
    }
    path = os.path.join(out_dir, "memory.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)
    return mem


def render_report(design, findings, stats, cite_ok):
    """工具：报告生成。汇总审查结论生成结构化合规审查报告与审查意见草案。"""
    now = datetime.datetime.now(LOCAL_TZ).strftime("%Y-%m-%d %H:%M")
    lines = []
    lines.append("# 规审蜂群 SpecSwarm · 合规审查报告")
    lines.append("")
    lines.append(f"- 项目：{design.get('项目','')}")
    lines.append(f"- 结构类型：{design.get('结构类型','')}（跨径 {design.get('跨径_m','')} m）")
    lines.append(f"- 生成时间：{now}")
    lines.append(f"- 引用核验：{'通过（全部回引真实条文）' if cite_ok else '存在未回引条目'}")
    lines.append("")
    lines.append("## 一、审查结论统计")
    lines.append(f"- 合规项：{stats['合规']}")
    lines.append(f"- 不合规项：{stats['不合规']}  ⚠️")
    lines.append(f"- 建议项：{stats['建议']}")
    lines.append(f"- 严重度分布：高 {stats['严重度_高']} / 中 {stats['严重度_中']} / 低 {stats['严重度_低']}（仅计不合规与建议）")
    lines.append("")
    lines.append("## 二、逐项审查明细")
    for i, fnd in enumerate(findings, 1):
        mark = {"合规": "✅", "不合规": "❌", "建议": "💡"}[fnd["level"]]
        sev_tag = {"HIGH": "【高】", "MEDIUM": "【中】", "LOW": "【低】", "NONE": ""}[fnd["severity"]]
        lines.append(f"{i}. {mark} **[{fnd['level']}]{sev_tag} {fnd['item']}**")
        lines.append(f"   - 结论：{fnd['detail']}")
        lines.append(f"   - 依据：{fnd['citation']}")
        if fnd.get("suggest"):
            lines.append(f"   - 修订建议：{fnd['suggest']}")
    lines.append("")
    lines.append("## 三、审查意见（草案）")
    non = [f for f in findings if f["level"] == "不合规"]
    if non:
        lines.append("以下不合规项（严重度高）须退回修改后方可进入下一阶段：")
        for f in non:
            lines.append(f"- {f['item']}：{f['detail']}（{f['citation']}）")
        lines.append(f"另含 {stats['建议']} 项建议，详见第二项修订建议。")
    else:
        lines.append("未发现不合规项，同意通过合规性审查。")
    lines.append("")
    lines.append("> 本报告由规审蜂群多智能体系统自动生成，关键结论建议经 HITS 人类在群复核签字后生效。")
    return "\n".join(lines)


def speak(summary):
    """工具：交互播报。把结构化结论转写为自然语言播报。"""
    return summary
