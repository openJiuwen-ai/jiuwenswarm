---
id: B_20261216_2043_autofix-pr-canonical-code-modes
title: TUI /autofix-pr 模式守卫在 canonical 模式下误拒绝
type: B
author: xiaozou-second
author_email: 299442423+xiaozou-second@users.noreply.github.com
modules:
  - tui
files:
  - jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/autofix-pr.ts
  - jiuwenswarm/channels/tui/frontend/tests/autofix-pr-command.test.mjs
  - jiuwenswarm/channels/tui/frontend/package.json
designs: []
design_note: 修正命令守卫到 canonical 模式命名，不改变 /autofix-pr 的业务流程与模式语义，无独立设计。
---

# TUI /autofix-pr 模式守卫修复记录

## 现象与影响

`/autofix-pr` 在 TUI 中使用旧判据 `ctx.mode.startsWith("code.")` 判断当前是否为 Code 模式，而 client mode 已迁移到 canonical 命名（`agent.code.normal` / `agent.code.plan` / `team.code.normal` / `team.code.plan`），旧前缀永不成立。结果是所有 canonical Code 模式下 `/autofix-pr` 都被误判为非 Code 模式并拒绝，Work 模式则按预期拒绝。

## 关联设计与当前契约

无独立设计。当前契约是 TUI 模式取值使用 canonical 名称（见前端 `mode.ts` 与 mode 别名表），`/autofix-pr` 仅在 Code 族模式（`agent.code.*`、`team.code.*`）放行，Work 族拒绝。

## 根因与修复决策

模式枚举从旧的 `code.*` / `work.*` 迁移到 canonical 后，命令内联前缀判断没有同步。同仓 `event-handlers.ts` 已有注释确认旧判据在 canonical 下永不成立。修复为 `!ctx.mode.startsWith("agent.code.") && !ctx.mode.startsWith("team.code.")` 即拒绝，精确覆盖 canonical code 域 4 个模式；不引入模式别名兼容层。

未改动 `--stop` 分支（原有设计允许任意模式取消 watch），也未改动发送消息与提示内容。

## 回归证据与适用范围

- 新增 `jiuwenswarm/channels/tui/frontend/tests/autofix-pr-command.test.mjs`，覆盖 4 个 canonical code 模式（放行，断言 `sendMessage` 次数与 mode 透传）与 4 个 Work 模式（拒绝，断言错误项内容）；并接入 `package.json` 的 `test` 脚本。
- 红绿证据：将守卫还原为旧判断并重新构建后，新测试在 `agent.code.normal` 失败；修复后通过。
- 全量 `npm test` 中 `memory-view-permissions` 为 root 环境既有失败（base 同样失败），与本修复无关。
- 未验证范围：真实交互式 TUI 会话未手工验证；改变 canonical 模式枚举或新增 code 族模式时需更新并重跑该回归。

## 防错模式与资料同步

模式前缀判断必须使用 canonical 前缀并同时覆盖 `agent.*` 与 `team.*` 两族；迁移模式命名时应全仓排查旧前缀残留。本次未新增 spec 变更。

## 遗留与后续

无。
