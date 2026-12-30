---
id: B_20261230_1158_swarm-skill-expert-publish-check
title: SwarmSkill 缺少专家依赖发布检查
type: B
author: wangcan103
author_email: wangcan103@huawei.com
modules:
  - skill-management
  - web-ui
files:
  - jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py
  - jiuwenswarm/server/runtime/marketplace/asset_package_builder.py
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/channels/web/frontend/src/features/assetPublishErrors.ts
  - jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx
  - tests/unit_tests/server/marketplace/test_asset_publish_adapters.py
  - tests/unit_tests/server/marketplace/test_asset_package_builder.py
  - tests/unit_tests/server/marketplace/test_asset_publish_api.py
  - tests/unit_tests/agentserver/test_skill_manager_team_skills_hub.py
designs: []
design_note: 用户已在会话中确认只限制 SwarmSkill Python 脚本中的直接专家引用，本次小范围实现没有独立 D 文档。
---

# SwarmSkill 缺少专家依赖发布检查

## 现象、根因与修复范围

本次为独立发布限制，不改变专家执行与分发协议。当前契约见 [S_06](../../../../../specs/jiuwenswarm/server/runtime/skill/S_06_swarm-skill-publish-check.md)。

本地专家未随技能分发，其他使用者可能无法运行依赖该专家的脚本。第一期在发布快照中检查 Python AST 的字典键、下标和关键字参数；命中 `agent_template` 就拒绝发布。

拒绝扫描全部文本，因为文档示例、注释和提示词中的提及不是实际字段用法。没有引入专家打包、自动安装或动态数据流分析。普通 Skill 保持原有规则。

本地打包与发布共用构建器，因此增加内部 `for_publish` 参数，本地打包显式关闭新增限制，其他校验保持原状。统一发布及旧入口默认检查。新增错误通过 Web locale 和 AgentServer catalog 双语展示。

## 验证

- 修改前：新增定向回归中 12 项失败、2 项通过，确认旧实现允许直接专家引用。
- 修改后：发布校验、打包、API、旧入口和 i18n 两个模块合计 279 项通过、2 项失败；两项失败以 HEAD 原始校验与构建模块复测均同样失败，分别涉及 Windows 上的 POSIX 路径和脚本权限位。
- 前端错误映射 22 项通过，locale 校验 9 项通过，发布面板全套 45 项通过；新增用例验证英文/中文提示和提交按钮禁用。
- 测试使用临时技能目录和模拟远端发布器；拒绝发布时确认远端未被调用，源技能未改动。本次没有实际上传到 Hub。

## 遗留与边界

动态构造字段名不追踪；既有发布草稿不补做扫描，Hub 服务端及旧客户端不受本地规则覆盖。未修改 agent-core、本地运行或用户已有的其他工作区改动。

## develop 同步说明

本记录承接调试工作区尚未入 Git 的 F_20261230_1158_swarm-skill-expert-publish-check 原稿，原文件仍保留在调试目录。目标仓库当前规则要求新增 F 唯一归属一个 D；本次按既有发布入口缺少专家依赖检查的故障记录 B 交付，不补造历史设计。目标目录已有 S_05，因此发布契约顺延为 S_06。上述验证结果为原调试环境记录，develop 基线结果另行补充。

目标基线为 `bfb1bfd2ca`。沿用新版入口的 UTF-8 BOM 解析能力，直接使用已解析的
frontmatter 判断技能类型，避免重复读取时漏掉带 BOM 的 SwarmSkill；新增 BOM 回归。

- Windows / Python 3.11.7：四个发布与技能模块，加全部 `test_i18n_*.py`，295 项通过、
  2 项失败。使用基线原始构建和校验模块重验，两项同样失败，分别为
  `test_mcp_rejects_partial_placeholders_and_machine_paths[server2]` 和
  `test_preserves_executable_scripts_without_other_permission_bits`。
- `test:asset-publish-ui`：52 项通过；`test:publish-safety`：22 项通过；
  `test:i18n-locales`：10 项通过。新增行为覆盖拒绝提交、中英文提示、远端未被调用、
  源技能未改动，以及本地打包不受发布限制。
- 本次仅向个人 fork 的 develop 交付；未创建 PR，未执行 Docker 全量 UT 或生成门禁证明。
