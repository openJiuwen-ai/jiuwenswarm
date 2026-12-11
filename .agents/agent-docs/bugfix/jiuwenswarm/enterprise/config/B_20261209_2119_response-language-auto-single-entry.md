---
id: B_20261209_2119_response-language-auto-single-entry
title: 回复语言单入口，信封 auto，思考语言放开
type: B
author: whds5279
author_email: 2755136018@qq.com
designs: []
design_note: 无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。
modules:
  - jiuwenswarm/enterprise/config
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/common/schema
files:
  - jiuwenswarm/enterprise/config/preferred_language.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/user_turn.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/agents/harness/common/prompt/prompt_builder.py
  - jiuwenswarm/common/schema/chat_send.py
  - tests/unit_tests/enterprise/test_preferred_language_memo.py
  - tests/unit_tests/common/test_i18n_language_defaults.py
  - tests/unit_tests/agents/harness/common/prompt/test_output_language_rules.py
  - tests/unit_tests/server/test_user_turn.py
  - tests/unit_tests/agentserver/test_request_language_context.py
---

# 回复语言单入口，信封 auto，思考语言放开

## 现象与影响

显式 `zh` / `en` 若不能进入模型信封，模型仍按本轮 `content` 的语种回复。旧输出规则还要求可见思考与最终回复同语。决议曾分散在字符串包装 `resolve_turn_language()`、会话锁和默认信封值上。

## 关联设计与当前契约

本记录替代 `B_20261128_1501_thinking-language-match-content` 的「思考与回复同语」，并更新 `B_20261201_2100_turn-language-follows-query` 的入口约定。两份旧记录保留。

契约：

- 唯一决议函数是 `resolve_turn_language_state`。`language` 给 lead-in，`session` 给会话锁，`envelope` 给模型。
- 模型信封值为 `auto`、`zh`、`en`。省略与显式 `auto` 都传 `auto`，最终回复跟随本轮用户原文。`zh` / `en` 约束最终回复使用该语言，不因为 `content` 的语种而改写。
- 思考与推理不要求与最终回复同语。引用、代码、路径、标识符和工具名保持原文。
- 会话中途显式改语言时，`session` 保持首轮锁，不重建团队。界面语言不参与决议。

`auto` 与旧信封值在最终回复上是同一条规则。全双工 `reply_language=match` 是另一套设置，不在本契约内。

「跟随本轮用户原文」以及文中「auto 跟随 content」不再是现行语义。现行语义见 `B_20261211_1518_auto-follows-instruction-span`。

## 根因与修复决策

根因：输出语言规则把「未指定则跟随 content」写得盖过显式信封，思考同语又写进同一小节；兼容包装 `resolve_turn_language()` 不传会话锁。

修复决策：

1. 查询检测、偏好、会话锁都作为 `resolve_turn_language_state` 的输入。`get_session_language` 只读。删除不带会话锁的字符串包装。
2. 用户回合信封使用决议结果的 `envelope`，缺省 `auto`。系统 / cron 仍用配置偏好。无法识别的入参视为未指定。
3. `_output_prompt` 写明 `zh` / `en` 约束最终回复，`auto` 跟随本轮用户用语，思考不要求同语。
4. 模型信封始终带上 `preferred_response_language`。

## 回归证据与适用范围

本机 `jiuwenswarm/.venv`：

```text
./.venv/Scripts/python.exe -m pytest \
  tests/unit_tests/enterprise/test_preferred_language_memo.py \
  tests/unit_tests/common/test_i18n_language_defaults.py \
  tests/unit_tests/agents/harness/common/prompt/test_output_language_rules.py \
  tests/unit_tests/server/test_user_turn.py \
  tests/unit_tests/agentserver/test_request_language_context.py -q
```

2026-12-09 本机 Windows，`JIUWENSWARM_DATA_LAYOUT=legacy`：上述命令去掉 `test_i18n_language_defaults.py` 后 83 passed。该文件在收集阶段失败，原因是本机 `agent_gateway` 无法导入 `_cron_solo_harness_end_pending`，与本次决议改动无关，该文件未执行。未设置 `JIUWENSWARM_DATA_LAYOUT=legacy` 时，conftest 因 Windows 符号链接权限在导入阶段失败。适用范围是提示词与信封，不保证模型百分之百遵循。

## 防错模式与资料同步

- 新的语言入口调用 `resolve_turn_language_state`，并传入 `session_language`。
- 不要把回合检测结果写回 `request.params`。
- 模型可见文案不要要求思考与回复同语。
- 旧 B 不删除。

## 遗留与后续

- 会话中途显式改语言后的团队重建未做。
- 全双工 `reply_language=match` 保持原设置，不并入本信封。
