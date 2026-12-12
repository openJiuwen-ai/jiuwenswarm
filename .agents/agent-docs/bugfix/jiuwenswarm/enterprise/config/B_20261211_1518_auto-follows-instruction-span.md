---
id: B_20261211_1518_auto-follows-instruction-span
title: auto 跟随本轮指令段，材料不决定回复语言
type: B
author: whds5279
author_email: 2755136018@qq.com
designs: []
design_note: 无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。
modules:
  - jiuwenswarm/common/i18n
  - jiuwenswarm/enterprise/config
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/common/schema
files:
  - jiuwenswarm/common/i18n/translate.py
  - jiuwenswarm/common/i18n/__init__.py
  - jiuwenswarm/enterprise/config/preferred_language.py
  - jiuwenswarm/agents/harness/common/prompt/prompt_builder.py
  - jiuwenswarm/server/runtime/agent_adapter/user_turn.py
  - jiuwenswarm/common/schema/chat_send.py
  - tests/unit_tests/common/test_i18n_translate.py
  - tests/unit_tests/agents/harness/common/prompt/test_output_language_rules.py
  - tests/unit_tests/enterprise/test_preferred_language_memo.py
---

# auto 跟随本轮指令段，材料不决定回复语言

## 现象与影响

`preferred_response_language` 省略或为 `auto` 时，最终回复应跟本轮指令的语言。待分析、待翻译、被引用的材料不决定回复语言。

无锁首轮把整段 content 交给 `detect_query_language`。英文指令配上较长中文对象时，汉字占比把会话锁写成 `zh`，lead-in 和系统提示走中文。输出规则同时写明「为 auto 时跟随 content」，模型把整段 content 当成回复语锚。

## 关联设计与当前契约

无独立设计文档。本记录接替 `B_20261209_2119_response-language-auto-single-entry` 里「跟随本轮用户原文」和「auto 跟随 content」的现行语义。那份记录的信封与单入口仍然有效。`B_20261201_2100_turn-language-follows-query` 的 25% 规则仍然有效；「对整段 content 检测」只描述当时的调用方式。

现行契约：

- 无锁首轮的检测输入是指令段，不是整段 content。`detect_query_language` 的 25% 规则不改。变的是无锁调用方传入的字符串。穿插产品名等直接调用仍检测整段。
- 切分常量：`INSTRUCTION_SPAN_DOC = 40`，`INSTRUCTION_SPAN_RATIO = 5`，`INSTRUCTION_SPAN_LATIN_MIN = 4`，`INSTRUCTION_SPAN_CJK_MIN = 2`。空白和标点只做分隔。连续汉字（`U+4E00–U+9FFF`）或连续 ASCII 字母各成一段。
- 判定顺序：段数不是恰好 2，整段检测。恰好两段时记较长边 `L`、较短边 `S`。`L >= 40` 且 `L >= S * 5` 时短边是指令，否则前边是指令。选出的拉丁段字母数 `< 4`，或汉字段字数 `< 2`，放弃切分，整段检测。
- 四条实测的无锁路径：`analysis this text` 加长中文（16 / 116，短边）锁 `en`；`translate 国际化`（9 / 3，前边）锁 `en`；`please transfer this：国际化时代`（18 / 5，前边）锁 `en`；`帮我翻译 agent`（4 / 5，前边）锁 `zh`。信封仍是 `auto`。
- `auto` 的模型可见语义是本轮用户指令的语言。材料不决定回复语言。指令里明确要求某种语言时，由模型服从该要求。字符检测不解析「用英文」「in Chinese」。
- 模型窗口投影可省略默认 `auto` / 历史 `match`；输出规则把字段缺省按 `auto` 解释。
- 作答续跑（`deliver_control_input`）只恢复已存会话锁（`get_session_language`）；无锁时不因偏好 / 检测 / 显式 `zh`|`en` 新造锁。普通用户轮仍按 `resolved.session` 落锁，与续跑分轨。
- 已有会话锁不重检、不重建团队。显式 `zh` / `en` 仍只约束 `envelope`。界面语言不参与。有锁之后的新一轮，最终回复仍可以跟这一轮指令，因此可以和锁不同。

## 根因与修复决策

根因有两层：整段占比把指令和对象算在一起；提示词要求 `auto` 跟随整段 content。只改一层时，另一层仍会把回复或会话锁拉向对象语言。

修复决策：

1. `instruction_span_for_detection` 按上面的常量和顺序选出指令段。`resolve_turn_language_state` 只在无锁分支把该段交给 `detect_query_language`。切分不放进 `detect_query_language` 内部。
2. `_output_prompt` 的中英两段改为：字段缺省等同于 `auto`；`zh` / `en` 用该语种、不要跟随 content；`auto` 时最终回复使用本轮用户指令的语言；明确语言要求服从该要求；被分析、被翻译、被引用的材料不决定回复语言。思考不必与最终回复同语。不把 `match` 写成现行信封值。
3. `user_turn.py`、`resolve_turn_language_state` 和 `chat_send.py` 里把 `auto` 写成跟随整段 content 的说明，改为最终回复跟本轮指令。宿主信封结构不动、字段继续必带；模型窗口投影可省略默认 `auto` / 历史 `match`（`S_01_multimodal-tool-loading`），输出规则把字段缺省按 `auto` 解释。
4. 作答续跑只恢复已存会话锁；普通用户轮按 `resolved.session` 落锁，与续跑分轨。

## 回归证据与适用范围

本机 `jiuwenswarm/.venv`，2026-12-11 Windows：

```text
./.venv/Scripts/python.exe -m pytest \
  tests/unit_tests/common/test_i18n_translate.py \
  tests/unit_tests/agents/harness/common/prompt/test_output_language_rules.py \
  tests/unit_tests/enterprise/test_preferred_language_memo.py \
  tests/unit_tests/server/test_user_turn.py -q
```

136 passed，exit 0。覆盖：四条实测在无锁且省略字段时 `session` 与上表一致、`envelope` 为 `auto`；指令段函数单独覆盖短边、前边、三段整段、`OK` 与 `OK 好`；`detect_query_language` 直接调用整段的结果不变；输出规则不再包含「为 auto 时跟随 content」；显式 `zh` / `en` 与有锁不重检的既有用例仍过。

适用范围是无锁首轮的会话锁，以及模型可见的 `auto` 规则。不保证模型百分之百遵循提示词。节点上的新会话复测未做。

## 防错模式与资料同步

- 不要把切分放进 `detect_query_language`。直接调用方的输入仍是整段。
- 已有会话锁时不要重检，也不要为此重建团队。
- 不要把 `auto` 再写成跟随整段 content。材料不足 40 字且位于指令之前时，只调整量，不恢复整段跟随。
- 作答续跑只恢复已存会话锁；无锁不因偏好 / 检测 / 显式新造锁。普通用户轮仍按 `resolved.session` 落锁（含偏好 / 检测 / 显式），与续跑分轨。
- `prepare_session`（`bind_request=False`）不写诊断 `runtime.yaml`；仍可发布 rail / prompt 语言。聊天路径 `bind_request=True` 再写。不实现写盘 pending 合并。

## 遗留与后续

- 材料不足 40 个字、又放在指令前面：取前边，可能锁到材料语言。
- 指令本身不少于 40 个字母，并且不少于短术语的 5 倍：短术语会被当成指令，会话锁可能偏。最终回复仍受提示词约束。
- 中英在句中来回穿插：整段检测，避免把产品名从句子里切出去。
- 升级前已经被长材料锁成 `zh` 的旧会话保持原锁。复测用新会话。
- 全双工 `reply_language=match` 不并入本信封。
- 部署到命名空间 `whd` 后的四条新会话复测未做。
