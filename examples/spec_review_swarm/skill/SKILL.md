---
name: spec-review-swarm
version: 1.0.0
author: guzhangMVP
description: |
  WHAT: 多智能体公路设计规范合规审查蜂群，把设计输入逐项判定为合规/不合规/建议，每条结论回引真实规范条文并给出严重度与修订建议。
  WHEN: 需要对公路桥涵/路基路面的初步设计参数做规范符合性预审、生成可签字的审查意见草案时使用。
  Do NOT use for 正式施工图审查签章、以未收录规范为准的裁定、或非工程建设领域的合规判断。
kind: swarm-skill
roles:
  - id: retrieval
    kind: ai_agent
    purpose: 按设计输入主题从 JTG 规范语料召回相关条文
    skills: []
    tools: [retrieve_norms]
  - id: interpret
    kind: ai_agent
    purpose: 把召回条文转译为可执行的检查项与判定口径
    skills: []
    tools: [interpret_clauses]
  - id: reviewer
    kind: ai_agent
    purpose: 依 R1–R11 规则引擎对设计输入逐项做合规判定并分级
    skills: []
    tools: [evaluate_rules]
  - id: citecheck
    kind: ai_agent
    purpose: 逐条核对结论回引真实条文编号，抑制幻觉
    skills: []
    tools: [verify_citation]
  - id: memory
    kind: ai_agent
    purpose: 沉淀项目常用规范与历史审查偏好并持久化
    skills: []
    tools: [save_memory]
  - id: reporter
    kind: ai_agent
    purpose: 汇总结论生成结构化审查报告与审查意见草案
    skills: []
    tools: [render_report]
  - id: interaction
    kind: ai_agent
    purpose: 把结构化结论转写为自然语言播报并答疑
    skills: []
    tools: [speak]
  - id: hits_reviewer
    kind: human_agent
    purpose: 对高严重度结论做人工复核并签字，闭合责任链
    skills: []
    tools: []
---

# 规审蜂群 SpecSwarm

把公路设计院"翻规范、写意见、担责任"的合规审查流程，沉淀为一条**可追溯、可核验、可签字**的多智能体流水线。8 个角色（7 类 AI Agent + 1 个人类复核门）按预定义 SOP 接力，由 Planner 拆成 9 个有序子任务，经共享消息总线交换结构化消息，全程工具调用留痕。

## Workflow

详见 [workflow.md](workflow.md)（含 Mermaid 流程图与逐步协议）。摘要：

0. **预检** — 读取 [dependencies.yaml](dependencies.yaml) 验证依赖；无必需外部技能与工具，可直接运行。
1. **需求解析** — Planner 把设计输入分解为 9 步并指派角色。
2. **检索** — `retrieval` 从 11 条 JTG 结构化语料召回相关条文。
3. **解读** — `interpret` 把条文转译为可执行检查项。
4. **审查** — `reviewer` 用 R1–R11 确定性规则逐项判定，输出 level/item/detail/citation/severity/suggest 六字段（与 `roles/reviewer.md`、`workflow.md` 及 `rules_r1_r11.md` 的六字段契约一致）。
5. **引用核验** — `citecheck` 逐条比对结论编号是否真实存在，反向注入假编号会被拦截。
6. **记忆 / 报告 / 播报** — `memory` 持久化偏好，`reporter` 生成报告，`interaction` 播报结论。
7. **HITS 人工复核门** — `hits_reviewer` 对 HIGH 严重度结论签字，生成 `hits_ticket.json`，AI 出初稿、人担责任。

## Roles

| id | Purpose | When dispatched | Input | Key dependencies | Role file |
|---|---|---|---|---|---|
| retrieval | 召回相关规范条文 | 第 2 步 | 设计输入 + CORPUS | retrieve_norms | [roles/retrieval.md](roles/retrieval.md) |
| interpret | 条文转检查项 | 第 3 步 | 召回条文 | interpret_clauses | [roles/interpret.md](roles/interpret.md) |
| reviewer | R1–R11 合规判定 | 第 4 步 | 设计输入 | evaluate_rules | [roles/reviewer.md](roles/reviewer.md) |
| citecheck | 核验引用编号 | 第 5 步 | 结论列表 | verify_citation | [roles/citecheck.md](roles/citecheck.md) |
| memory | 沉淀审查偏好 | 第 6 步 | 设计输入 | save_memory | [roles/memory.md](roles/memory.md) |
| reporter | 生成审查报告 | 第 7 步 | 结论 + 统计 | render_report | [roles/reporter.md](roles/reporter.md) |
| interaction | 自然语言播报 | 第 8 步 | 统计摘要 | speak | [roles/interaction.md](roles/interaction.md) |
| hits_reviewer | 高严重度人工复核签字 | 第 9 步（条件触发） | HIGH 结论 | — | [roles/hits_reviewer.md](roles/hits_reviewer.md) |

> 分派每个队友前，读取对应角色文件并提取 `## Inline Persona for Teammate` 段落，直接注入分派提示词。

## Files

| File | What it contains | When to read |
|---|---|---|
| [workflow.md](workflow.md) | Mermaid 流程图、步骤协议、验收标准与报告格式 | 首次分派前完整执行手册 |
| [bind.md](bind.md) | 资源限制、行为约束、失败处理与降级规则 | 遇到限制或失败时 |
| [roles/*.md](roles/) | 8 个角色的身份、成功标准、边界、输出格式与 Inline Persona | 分派每个队友前 |
| [dependencies.yaml](dependencies.yaml) | 外部技能与工具依赖 | 启动时验证 |
| [references/jtg_corpus.md](references/jtg_corpus.md) | 11 条 JTG 结构化语料索引 | 检索阶段 |
| [references/rules_r1_r11.md](references/rules_r1_r11.md) | R1–R11 规则口径与严重度 | 审查阶段 |
| [scripts/](scripts/) | 一键复现与自检入口说明 | 现场复现时 |

## 实证基线

来自 `specswarm/output/` 真实产物：44/44 严格断言通过、12/12 自检 PASS、条文回引 11/11（100%）、R1–R11 引擎均值 0.0046 ms/轮、端到端 9 步均值 0.7614 ms/轮。零联网、零密钥、第三方代码 0%。

## 合规声明

语料为公开发布的 JTG 系列标准节选、样例参数为教学用虚构数据，工程应用以现行正式出版物为准。作品为独立可运行工程，遵循 WorkSwarm/JiuwenSwarm 蜂群范式并做能力映射，本 Skill 包即其标准化封装；不嵌入任何模型，不含凭证与真实用户数据。许可证 Apache-2.0。
