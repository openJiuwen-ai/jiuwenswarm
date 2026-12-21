# -*- coding: utf-8 -*-
"""
规审蜂群 SpecSwarm —— 蜂群 Agent 注册表

与参赛 PPT / 技术方案文档保持口径一致：七类核心 Agent + 交互 Agent（语音/文本播报）。
HITS（Human-in-the-Swarm 人类在群）作为协同机制挂载，非独立编号 Agent。
"""

AGENTS = [
    {"key": "retrieval",  "name": "检索 Agent",   "role": "按设计输入主题从规范语料库召回相关条文（向量检索增强版升级路径）"},
    {"key": "interpret",  "name": "解读 Agent",   "role": "把召回条文翻译为可执行的检查项与判定口径"},
    {"key": "review",     "name": "审查 Agent",   "role": "依据规则引擎对设计输入逐项做合规/不合规/建议判定"},
    {"key": "citecheck",  "name": "引用核验 Agent", "role": "逐条核对结论是否回引真实条文编号，抑制幻觉"},
    {"key": "memory",     "name": "记忆 Agent",   "role": "沉淀项目常用规范、单位偏好与历史审查结论"},
    {"key": "report",     "name": "报告 Agent",   "role": "汇总审查结论生成结构化合规审查报告与审查意见"},
    {"key": "interaction","name": "交互 Agent",   "role": "自然语言问答与结论播报，对接 Web/IM 频道"},
]

# 人类在群协同（HITS）：不单独编号，作为机制挂载
HITS = {"key": "hits", "name": "HITS 人类在群", "role": "工程师/总工一键入群，对 AI 拿不准的结论远程复核签字"}

CORE_AGENT_COUNT = len(AGENTS)  # 7 类核心 Agent（含交互）
