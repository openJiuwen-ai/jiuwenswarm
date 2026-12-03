---
title: "upstream 原稿：jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/catalog.md"
type: reference
author: henry hu
modules: []
files: []
---

署名信息处理说明：本记录已按现行要求移除作者邮箱，保留姓名及已知平台账户。原始版本和原始指纹仅用于来源追溯；恢复数据及其校验值对应清理后的内容，不再表示未处理原稿的逐字字节。

# 完整来源原稿

仅用于明确历史追溯，不作为现行规则、当前业务契约或新的实施/验收结论；外层署名仅表示归档人，原作者及原时间完整保留在原文。

- 来源版本：`0c5dcc524fa25db260f6507e5618a7011999a3b9`。
- 来源：`upstream`。
- 原路径：`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/catalog.md`。
- 原始 SHA256：`4c194978ff4f25f8d17a9710698d602a4c162e8e3874bae2ec0e4ce5fc17f7a8`。

<a id="source-original"></a>

``````markdown
# 能力目录 / Capability catalog

按用途或关键词检索，仅读取当前任务需要的 SKILL.md。链接相对本文件；资源路径相对各子技能自身目录。

## Skill 创建

| 能力 | 适用任务与检索词 |
| --- | --- |
| [skill-creator](capabilities/skill-creator/SKILL.md) | 创建与修改 Skill 的统一入口，先判场景再选专项 creator |
| [skill-creator-normal](capabilities/skill-creator-normal/SKILL.md) | 单体技能创建与编辑，由 skill-creator 选择 |
| [swarmskill-creator](capabilities/swarmskill-creator/SKILL.md) | 团队技能、SwarmFlow、多角色工作流，由 skill-creator 选择 |
| [skill-omni-creation](capabilities/skill-omni-creation/SKILL.md) | 链接、网页、视频转技能，由 skill-creator 选择 |
| [skill-gen-4-enterprise-doc](capabilities/skill-gen-4-enterprise-doc/SKILL.md) | 企业文档转换为可复用技能 |

## Agent 与扩展

| 能力 | 适用任务与检索词 |
| --- | --- |
| [agent-creator](capabilities/agent-creator/SKILL.md) | 创建、验证与注册 Agent 模板 |
| [agent-group-creator](capabilities/agent-group-creator/SKILL.md) | 创建与注册专家团包 |
| [plugin-creator](capabilities/plugin-creator/SKILL.md) | 插件能力扩展包开发 |
| [jiuwen-system-plugin-dev](capabilities/jiuwen-system-plugin-dev/SKILL.md) | 系统插件开发、修改、测试、打包及用户授权后的安装，复用已有事件与 Ops |
| [deepseek-harness-plugin-converter](capabilities/deepseek-harness-plugin-converter/SKILL.md) | 查找并理解 DeepSeek Harness 插件源码，转换为 JiuwenSwarm 系统插件 |

## 应用与环境

| 能力 | 适用任务与检索词 |
| --- | --- |
| [workswarm-app-builder](capabilities/workswarm-app-builder/SKILL.md) | 仅 code 模式，开发、验证和上架网页应用、小游戏与 AI 交互工具，支持单角色 NPC 和多角色独立发言的 Team NPC |
| [harmonyos-dev-suite](capabilities/harmonyos-dev-suite/SKILL.md) | HarmonyOS 鸿蒙应用开发 |
| [huawei-cloud-maas-setup](capabilities/huawei-cloud-maas-setup/SKILL.md) | 华为云 MaaS 开通、配置与接入 |
| [delayed-restart-app](capabilities/delayed-restart-app/SKILL.md) | 延迟重启 WorkSwarm 应用 |

## 文档与图像

| 能力 | 适用任务与检索词 |
| --- | --- |
| [docx-pro](capabilities/docx-pro/SKILL.md) | Word、DOCX 富格式文档与 Markdown 转换 |
| [xlsx](capabilities/xlsx/SKILL.md) | Excel、表格、公式、图表与数据处理 |
| [pdf-extraction](capabilities/pdf-extraction/SKILL.md) | PDF 文本、表格与元数据提取 |
| [local-doc-ocr](capabilities/local-doc-ocr/SKILL.md) | 扫描 PDF、图片、本地离线 OCR |
| [pptx-generator](capabilities/pptx-generator/SKILL.md) | PowerPoint、PPTX 演示文稿生成与编辑 |
| [ppt-creation](capabilities/ppt-creation/SKILL.md) | 演示文稿内容与版式创作 |
| [baoyu-image-gen](capabilities/baoyu-image-gen/SKILL.md) | AI 图像生成、参考图与批量生图 |
| [financial-document-parser](capabilities/financial-document-parser/SKILL.md) | 财务文档解析 |

## 项目与协作

| 能力 | 适用任务与检索词 |
| --- | --- |
| [project-maintainer](capabilities/project-maintainer/SKILL.md) | 项目知识、结构与维护资料 |
| [doc-update](capabilities/doc-update/SKILL.md) | 项目文档更新与同步 |
| [gitcode-api](capabilities/gitcode-api/SKILL.md) | GitCode 仓库、Issue、PR 接口操作 |
| [advanced-daily-report](capabilities/advanced-daily-report/SKILL.md) | 工作日报与工作记录整理 |

## 检索与知识

| 能力 | 适用任务与检索词 |
| --- | --- |
| [openJiuwen-DeepSearch](capabilities/openJiuwen-DeepSearch/SKILL.md) | 深度检索、信息调研 |
| [llm-wiki](capabilities/llm-wiki/SKILL.md) | 知识库与 Wiki |
| [cross-channel-history-retrieval](capabilities/cross-channel-history-retrieval/SKILL.md) | 跨渠道历史对话检索 |
| [dynamic-memory-cli](capabilities/dynamic-memory-cli/SKILL.md) | 动态记忆 CLI 操作 |

## 训练与算子

| 能力 | 适用任务与检索词 |
| --- | --- |
| [rsi-program-dataset-creator](capabilities/rsi-program-dataset-creator/SKILL.md) | 程序演进任务、数据集与评测编排 |
| [akg-agents](capabilities/akg-agents/SKILL.md) | AKG 算子生成与优化 |
| [ascend-moe-optimizer-auto-trace](capabilities/ascend-moe-optimizer-auto-trace/SKILL.md) | Ascend MoE 自动性能跟踪 |
| [ascend-moe-optimizer-trace-analyzer](capabilities/ascend-moe-optimizer-trace-analyzer/SKILL.md) | Ascend MoE 跟踪分析与可视化 |
| [deepep-to-cam-converter](capabilities/deepep-to-cam-converter/SKILL.md) | DeepEP 到 CAM 转换 |
| [skvm-general](capabilities/skvm-general/SKILL.md) | SKVM 通用开发 |
| [skvm-jit](capabilities/skvm-jit/SKILL.md) | SKVM JIT 开发与调试 |

## 科研与论文

| 能力 | 适用任务与检索词 |
| --- | --- |
| [te-ideation](capabilities/te-ideation/SKILL.md) | 科研流水线构思阶段：文献调研、研究问题与可验证假设 |
| [te-planning](capabilities/te-planning/SKILL.md) | 科研流水线规划阶段：实验方案、指标、基线与统计口径 |
| [te-experiment](capabilities/te-experiment/SKILL.md) | 科研流水线实验阶段：实验脚本运行、统计分析与图表产出 |
| [te-writing](capabilities/te-writing/SKILL.md) | 科研流水线写作阶段：按 ICLR 模板撰写英文论文并编译 PDF |
| [te-review](capabilities/te-review/SKILL.md) | 科研流水线审稿阶段：按 ICLR 审稿标准对抗性自审与修改建议 |

``````
