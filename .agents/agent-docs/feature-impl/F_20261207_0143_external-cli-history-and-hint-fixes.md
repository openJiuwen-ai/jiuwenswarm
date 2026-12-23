---
id: F_20261207_0143_external-cli-history-and-hint-fixes
title: 三方 CLI 路径历史与落闸提示修复（#6753 六笔）
type: F
author: yuhaiquan
author_email: 384127717@qq.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/common/config_panel
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/common/config_panel/external_cli_read.py
  - jiuwenswarm/channels/web/frontend/src/components/ExternalCliAgentsSection.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/ExternalCliAgentsSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/tests/externalCliInstallState.test.mjs
  - tests/unit_tests/common/test_external_cli_disabled_modes.py
  - tests/unit_tests/common/test_external_cli_path_histories.py
designs: []
design_note: "#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。"
path_time: 01:43
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261207_0143_external-cli-history-and-hint-fixes.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: external-cli-history-and-hint-fixes
path_date: '2026-12-07'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261207_0143_external-cli-history-and-hint-fixes.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: ba41f1e2bddb7fb43d3583c130515ff761e65d8b
  migration_sha256: 288435b5be6b0326af20fab3bcb0d1af5303cafcb997488a9b9c8226404801e5
- migration_source: .agents/agent-docs/features/F_20261207_0143_external-cli-history-and-hint-fixes.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: ba41f1e2bddb7fb43d3583c130515ff761e65d8b
  migration_sha256: 288435b5be6b0326af20fab3bcb0d1af5303cafcb997488a9b9c8226404801e5
migration_source: .agents/agent-docs/features/F_20261207_0143_external-cli-history-and-hint-fixes.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: ba41f1e2bddb7fb43d3583c130515ff761e65d8b
migration_sha256: 288435b5be6b0326af20fab3bcb0d1af5303cafcb997488a9b9c8226404801e5
---

# 三方 CLI 路径历史与落闸提示修复（#6753 六笔）

## 关联依据

- 设计：无独立设计（`designs: []`，见 design_note）。
- spec：`.agents/agent-docs/specs/` 尚未建 external_cli 模块 spec。行为依据为既有
  现状契约：扁平投影（`external_cli_read.flatten_external_cli_agents_for_config_panel`）、
  保存管线 external_cli 分支（`config_set_handlers.apply_config_payload`）、
  前端设置组件（`ExternalCliAgentsSection` / `ExternalCliAgentsSettings`），
  以及 #6753 用户实测确认的预期行为（上次地址优先、内置意图保留、删除路径红字就地提醒）。

## 背景与问题

用户在每日构建实例（20261118→20261202→1204）上实测三方 agent（claude/codex）的
内置/本地 CLI 切换与关闭重开场景，逐个暴露以下缺陷（按发现顺序）：

1. **上次地址优先失效**：本地路径 a 在历史里但位置过期，关闭重开后恢复成位置更新的
   旧地址 b——历史合并/镜像的"已存在则跳过追加"让复用地址不刷新位置。
2. **内置 CLI 关闭再打开回退本地**：配置不存 use_builtin 标志（启用者从 cli_path 为空
   推导、禁用者硬编码 false），内置意图在禁用时丢失。
3. **检测到已删除路径的提示形态**：顶部绿色"已保存"弹窗不在发生地，用户要求改为
   卡片内下方红字就地提醒。
4. **红字一闪而过**：落闸提交触发的自动探测（禁用兜底以内置模式探测出 ok）把红字清掉。
5. **拆分部署下 prune 返回空导致历史被清**：网关读 infra 分区 config，
   prune early return `[]`，前端把真历史 patch 成空。
6. **claude 历史保存从未生效**：`external_cli_path_histories_from_switches` 的
   `if history: merged[...] = history` 缩进在 for 循环外，只有最后一个 agent（codex）
   的历史落盘，claude 的历史每次禁用/保存都丢。

## 修复内容（六笔）

1. **历史移尾**：后端合并、前端换路径镜像（persistUpdates）、前端禁用镜像
   （commitAgentChoice）三处统一从"已存在则跳过"改为"filter 去重 + 尾插"，
   `JSON.stringify` 对比无变化才写参数。不变式：历史列表末尾 = 最近一次使用。
2. **禁用内置意图持久化**：新增 config 节点
   `modes.team.jiuwen_team.external_cli_disabled_modes`（仅记内置禁用者）；
   保存管线 `external_cli_disabled_modes_from_switches` 记录/清除；flatten 对
   禁用者从该节点推导 use_builtin。前端零改动（重载草稿经 GET 拿到 use_builtin=true）。
3. **落闸红字提示**：手动检测确认持久化可执行文件被删后，不用顶部成功弹窗，改在
   卡片内下方红字"无法启用 <路径> 地址：可执行文件不存在，已自动关闭"
   （i18n 键 `unableEnableDeletedPath` / `unableEnableDeletedBuiltin`，中英文齐全）。
4. **detect clearError 语义**：`detect()` 增加 `options.clearError`——仅显式用户操作
   （手动检测、编辑保存、selectFile、保存后刷新、启用后刷新共 5 处）清除既有错误；
   自动探测默认不清。红字的清除交给用户显式操作。
5. **prune 结果防御**：`cleanupPersistedPathHistories` 校验 prune survivors 必须包含
   快照中所有未被要求删除的条目，否则跳过 patch（服务端快照不同源的保守策略）。
   已知限制：拆分部署下网关 prune 读 infra 分区 config，失效条目不会被自动清理
   （missing 条目残留无害，探测跳过）；根治需网关 config 同步机制，另行立项。
6. **合并循环缩进修复**：`external_cli_path_histories_from_switches` 的
   `if history: merged[...] = history` 移进 for 循环。既有 bug（早于本文档记录的
   移尾修复就存在）：只有最后一个 agent（codex）的历史落盘，claude 历史每次保存都丢，
   仅 claude 有历史时还会错挂到 codex 名下。

## 验证

- 后端：`test_external_cli_path_histories.py`（8 例，含 claude 两个回归变体）+
  `test_external_cli_disabled_modes.py`（7 例），15/15 全绿。
- 前端：`npm run test:external-cli-install-state` 44/44 全绿（测试 34 桩接第三参
  useBuiltin 复现"落闸后自动探测返回 ok 曾清红字"的回归场景）。
- 部署实例 E2E（1204）：切 a→禁用→历史移尾→刷新→启用恢复 ✓；内置禁用→重开恢复内置 ✓；
  删除可执行文件→点检测→落闸+卡片内红字 6s/12s/24s 稳定留存、无顶部弹窗 ✓；
  claude 切 `_bundled/a/claude.exe`→禁用→历史正确写入→启用恢复 a ✓（缩进修复后）。

## 遗留与说明

- 拆分部署下网关 prune 读 infra 分区 config 的分裂（`JIUWENSWARM_GATEWAY_CONFIG_DIR`）
  未根治，missing 历史条目在部署实例上不会被自动清理；前端防御保证不清有效地址。
- 落闸红字存于组件 state，刷新页面后消失（卡片"已关闭"状态兜底）——与"检测时就地
  提醒"的需求一致，跨刷新持久提醒如需要另行设计。
- `8256bbb98b-detection-sdk-gate.patch` 为更早会话遗留的未跟踪文件，与本批修复无关，
  提交时排除。
