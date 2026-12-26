---
id: B_20261210_2146_team-quota-notice-ui-language
title: Team 配额 notice 跟随 UI 语言，不跟会话锁
type: B
author: whds5279
author_email: 2755136018@qq.com
designs: []
design_note: 无独立 D。沿用 preferred_language 偏好轨道与 chat.send ui_language；配额类 chat.notice 按操作者界面语拼句，不进入 resolve_turn_language_state。
modules:
  - jiuwenswarm/enterprise/config
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/enterprise/team
files:
  - jiuwenswarm/enterprise/config/preferred_language.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/enterprise/team/handlers.py
  - jiuwenswarm/server/handlers/team.py
  - tests/unit_tests/enterprise/test_preferred_language_memo.py
---

# Team 配额 notice 跟随 UI 语言，不跟会话锁

## 现象与影响

企业版用户面 Team 模式成员超限、请求过大团队、建队配额失败等 `chat.notice` 文案不再跟随界面语言：界面为中文时，英文 query / 会话锁为 en 会打出英文「Team is full…」等句。用户面 Web 原样展示 `content`，不做前端 `t()`。

## 关联设计与当前契约

无独立 D。语言分轨沿用 `B_20261201_2100_turn-language-follows-query` 与 `B_20261209_2119_response-language-auto-single-entry`：

- 回合 / 会话锁：`resolve_turn_language_state`（界面语言不参与）。
- 配置偏好：`configured_preferred_language`（不被回合 memo 覆盖）。
- 本修复：配额 notice 走 `resolve_team_notice_language`：`params.ui_language` 优先，否则配置偏好。

## 根因与修复决策

根因：入口 `bind_preferred_language_memo(language=resolved.language)` 把 memo 盖成 query/会话锁后，notice 仍调 `resolve_preferred_language()`，读到回合语。

修复：新增 `resolve_team_notice_language`；`team_helpers` 超员 notice、请求过大团队拒绝、聊天路径建队预留，以及企业版 `team.create` / 会话绑定配额失败，一律显式传入该语种。不把 `ui_language` 灌回回合决议。

流式 `process_message_stream` 在 yield 前 reset 了预取的偏好 ContextVar，必须把预取语言经 `bind_preferred_language_memo(..., preference_language=)` 注入，无 `ui_language` 时才回落到设置偏好。

超员 deferred 回调：不要在 `runtime_ready` 闭包里固化 UI 语。同一 Team backend 挂过 guard 后 `_GUARD_ATTR` 短路不再换回调；后续 `chat.send` 切界面语时，须在触发超员当下用 `_TEAM_STREAM_REQUEST` 再跑 `resolve_team_notice_language`。

长期（下期）：`chat.notice` 改 `detail_key` + 前端 i18n，历史可随 UI 重译；本记录不做。

## 回归证据与适用范围

```text
./.venv/Scripts/python.exe -m pytest \
  tests/unit_tests/enterprise/test_preferred_language_memo.py \
  -k 'team_notice_language or memo_binding_keeps_configured' \
  tests/unit_tests/agentserver/test_team_helpers.py \
  -k 'quota_notice_language_follows_current_stream_request' -q
```

适用范围：企业版用户面 Web 的 `chat.send` 带合法 `ui_language` 时跟界面语；流式路径无 `ui_language` 时经 `preference_language` 回落配置偏好。同 Team runtime 不重建、仅切换 `ui_language` 后再超员，notice 跟当轮请求。`team.create` / `team.session.bind` 只有请求自带合法 `ui_language` 才跟界面语；当前用户面 Web 不发这两次 RPC。个人版回落配置偏好链。未做部署节点端到端切语种实操。

## 防错模式与资料同步

- 用户面原样展示的配额 / 操作反馈 notice：用 `resolve_team_notice_language`，禁止再读重绑后的 `resolve_preferred_language()`。
- 超员回调语言：触发当下从当前 stream request 解析，禁止 `runtime_ready` 闭包钉死。
- 会话正文、lead-in、团队 rails：继续只走 `resolve_turn_language_state`。

## 遗留与后续

- `detail_key` 前端渲染与历史重译下期。
- 其它非配额 `chat.notice` 未纳入本批。
- 若超员回调不在 `_TEAM_STREAM_REQUEST` 作用域（跨 task ContextVar 丢失），再考虑把当轮 `ui_language` 落到 session metadata。
