---
id: B_20261217_1159_permission-switch-silent-failure
title: Web 权限档位切换静默失败无反馈、提交失败后乐观档位残留
type: B
author: GYHHelloworld
author_email: guoyihu1@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
designs: []
design_note: 无独立 D；会话权限档（permission_selection）契约沿用 12-14 会话权限档隔离提交的既有设计，本修复不改契约只补失败反馈与显示回滚。
---

# Web 权限档位切换静默失败无反馈、提交失败后乐观档位残留修复记录

## 现象与影响

用户在 Web 聊天输入栏点击权限档位（默认权限 / 智能审批 / 完全访问）时存在两条静默失败路径：

1. `savePermissionSilent` 的前置 guard（路由会话与当前视图 `sessionIdRef` 不一致、HTTP 通道 / 企业版下 `canControlPermission=false`）命中时直接 `return`，不发请求、不提示、UI 无任何变化。用户点档位"没有任何效果"且不可观测（2026-11-21 安全管理开关未生效问题的同类根因）。
2. `commitPermissionDraft` 提交失败（`session.permission.get/set` 出错、read_only、revision 冲突）时仅 toast 报错，**乐观 draft 不回滚**：trigger 优先显示 draft，导致 UI 显示一个从未生效的档位，与运行时实际判定脱节。

影响：档位显示与权限引擎实际判定不一致属于安全敞口——用户以为处于默认权限，实际运行在完全访问（高危命令不审批）。e2e 安全用例批次（2026-12-16/17）中该问题与全局配置 `permissions.enabled=false` 残留叠加，造成 A4P 卡片不弹、审批条不弹、命令静默放行的一组失败。

## 根因

- 会话权限档为安全重构（12-14 会话权限档隔离）引入的前端链路：`savePermissionSilent`（App.tsx）在四个分支静默 `return`，失败不可观测。
- `commitPermissionDraft` 的乐观 draft 生命周期只在成功路径清理，失败路径残留 → `composerPermissionProfile` 持续显示 draft 值。

## 修复决策

- `savePermissionSilent`：guard 命中改为显式 toast（新增 i18n key `chat.sessionModeSwitch.staleSession` / `unsupportedTransport`，zh+en 同步）；非法 profile 输入保留静默（防御性校验，正常交互不可达）。
- `commitPermissionDraft` 区分确定失败与结果未知（对齐既有「确定失败回滚、结果未知保留」约定，参见 `commitSessionMode` 的 `UNCERTAIN_CODES` 与 `isUncertainTransportCode`）：
  - 确定失败（写入前读取失败 / read_only / busy / revision 冲突 / 补偿读取确认服务端未应用）：回滚对应会话的乐观 draft，UI 回落到已持久化的 `permission_selection`，toast 沿用 `failed`。
  - 结果未知（`session.permission.set` 已发出但补偿读取失败，或应答不可解析）：保留 draft，toast 改用 `chat.sessionModeSwitch.uncertain`，避免回落到更严格的旧档位掩盖服务端实际已生效的档位。

不改动后端 `session.permission.*` 契约与判定引擎；档位持久化的 `enabled/mode` 双键语义规范化（单一事实源）另行方案，不在本修复范围。

## 验证与遗留

- `session.permission.set/get` 全链路无契约变更；前端仅新增失败反馈与 draft 回滚，成功路径行为不变。
- 前端单测 `inputAreaPermissionMerge.test.mjs` 中权限 draft 用例已更新并扩展：confirmed / lost acknowledgment 清理 draft，busy / conflict 确定失败回滚 draft，unknown outcome / unreadable selection 保留 draft 并提示 uncertain（6 例全过）。
- 遗留：guard 命中的具体场景（`sessionIdRef` 不同步的时序窗口）需在下一次 e2e 运行中借 toast 观测确认；全局配置 `permissions.enabled` 残留的写盘事务化（写后回读校验）与预热池 evict 为独立问题另行处理。
