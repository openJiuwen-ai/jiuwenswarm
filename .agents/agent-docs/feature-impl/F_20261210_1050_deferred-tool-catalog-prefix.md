---
id: F_20261210_1050_deferred_tool_catalog_prefix
title: 默认渐进式工具目录前置与短描述
type: F
author: yanzhijun
author_email: yanzhijun5@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/agents/harness/common/prompt/deferred_tool_catalog.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agents/harness/test_deferred_tool_catalog_prefix.py
  - tests/unit_tests/agentserver/test_tool_discovery_language.py
designs: []
design_note: 用户明确指定仅调整默认延迟工具的首份逐项目录，未独立建 D。
path_time: '10:50'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261210_1050_deferred_tool_catalog_prefix.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: deferred-tool-catalog-prefix
path_date: '2026-12-10'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261210_1050_deferred_tool_catalog_prefix.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: bb9d2d5874b44d8ddfb63db33de0873475b876dc
  migration_sha256: 5613530450811aa4a72f9c1f2fb2dfc7a893c772e3eab7df9f5fb7f4d9286b46
- migration_source: .agents/agent-docs/features/F_20261210_1050_deferred_tool_catalog_prefix.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: bb9d2d5874b44d8ddfb63db33de0873475b876dc
  migration_sha256: 5613530450811aa4a72f9c1f2fb2dfc7a893c772e3eab7df9f5fb7f4d9286b46
migration_source: .agents/agent-docs/features/F_20261210_1050_deferred_tool_catalog_prefix.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: bb9d2d5874b44d8ddfb63db33de0873475b876dc
migration_sha256: 5613530450811aa4a72f9c1f2fb2dfc7a893c772e3eab7df9f5fb7f4d9286b46
---

# 默认渐进式工具目录前置与短描述

## 实施决策

续接 [渐进式工具发现规约](../specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md)。内置 Work/Code 激活 Core 自带目录时同时挂载模型窗口投影，按原目录版本和 section 内容哈希定位首份目录。投影拆分首份目录并移动到用户问题之前。Skills、工具增量、授权和工具定义仍由现有实现提供。投影复制消息和批次元数据，持久历史仍由 Core 管理。

首份目录的英语常用工具使用专门的短描述，保留 PowerShell、一次性及周期提醒、文件类型和工具选择边界。其他条目取简短用途并限制较长说明。所有条目保持独立，排序沿用原目录。目录正文若已被截断或被扩展修改，保留 Core 的输出。

模型窗口内将默认附件前言缩为一句，参考 DSH 用直接描述正文类别的方式。按延迟工具、Skills、运行时、项目资料四类选择中英文前言，记忆归入项目资料，待办归入运行时。跨类别混合或无法识别类别的正文使用通用短前言，增量附件保留冲突时以最新内容为准。保留正文、提醒标签、移除通知及持久历史。

## 验证

- 本地安装的 agent-core 为 `e307ff151`。三个相关测试文件定向执行 86 项通过，覆盖真实 Work/Code Adapter 装配、模型窗口顺序、Skill 独立、原始增量、英语与中文、百炼角色投影和压缩代际批次。工具目标描述语言用例单独在未修改的 HEAD 复现了两条基线失败，未将其计入本次通过范围。
- 对 30 并发报告中 `math__add-0055` 的 24 项原文用新渲染函数和公开 DeepSeek-V4.1-Flash-1017 tokenizer 离线复核，全部名称和顺序一致，目录正文 518 → 456 Token。
- 目录前置进入正式百炼测试，Work 和 Code 各 50 个独立会话，完整报告见本地 `output/bailian-50-20261210-110449/formal/report.html`。
- 本次前言调整以 agent-core `6ecff9853` 验证。对上述 100 条真实请求离线重算，两个模式每条节省 877 字符和 151 个参考输入 Token。本次调整后的缓存命中率尚未在线复测。

## 0.2.10 评测模式

主仓 release 的 d3c4affe7 已恢复评测模式的渐进式工具装配。默认延迟工具目录与前置逻辑共用普通模式的配置入口，仍受评测工具允许名单约束。Work 和 Code 的回归覆盖核对评测模式下的 tool_search、tool_call、目录顺序和允许名单。
