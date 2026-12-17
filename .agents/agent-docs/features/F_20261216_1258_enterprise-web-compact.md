---
id: F_20261216_1258_enterprise-web-compact
title: 企业版 Web 斜杠命令目录与 /compact（批次一）
type: F
author: hanxinyang
author_email: xyhan226@163.com
modules: [enterprise, web-ui]
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/semantics.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/tests/enterpriseUiVisibility.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/slashCommandSemantics.test.mjs
designs: []
design_note: 无独立 D：按需求实施。
---

# 企业版 Web 斜杠命令目录与 /compact（批次一）

## 改动内容

- `webHttpClient.ts`：`ROUTES` 增加 `commands.list`（GET `/commands`）与 `command.compact`（POST `/sessions/{session_id}/commands/compact`）两条映射。
- `semantics.ts`：新增 `isSlashCommandArgsAllowed` 与 `SlashCommandExecutionOptions`，`shouldExecuteRegisteredSlashCommand` 按命令的 `allowed_args` 判定——企业版未勾选的命令或参数不执行，按普通文本发送；`supportsWebSlashCommands(mode, enterprise)` 让企业版 team 与普通会话共用命令目录，个人版 team 保持关闭。
- `InputArea.tsx`：命令目录与技能目录拆分加载、失败互不拖累；切换 Agent 时重置并重新拉取命令目录；`slashExecutionOptions` 将当前命令的 `allowed_args` 传给执行判定。
- 测试：`slashCommandSemantics.test.mjs`、`enterpriseUiVisibility.test.mjs` 覆盖 `allowed_args` 过滤、企业版 team 已勾选命令可执行与个人版 team 全部关闭。
