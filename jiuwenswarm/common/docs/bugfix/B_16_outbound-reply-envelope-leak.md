# 出站回复信封当正文上屏：仅含 [[reply_to_current]] [[end]] 的 final 未走空回复兜底

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-16 |
| 严重程度 | 中（助手气泡显示协议控制标记而非实际回复；仅特定模型在特定收尾态触发，低频） |
| 范围 | `jiuwenswarm/common/chat_final.py`、`jiuwenswarm/server/runtime/agent_adapter/deep/{pure_helpers,stream_parse}.py`、`jiuwenswarm/server/runtime/agent_adapter/interface.py`、`tests/unit_tests/agentserver/{test_reasoning_only_empty_reply_fallback,test_drain_final_content_to_deltas}.py` |
| 测试基线 | `pytest tests/unit_tests/agentserver/test_reasoning_only_empty_reply_fallback.py tests/unit_tests/agentserver/test_drain_final_content_to_deltas.py -o addopts="--asyncio-mode=auto"` → 48 passed |
| 关联 spec | S_13_request-context-and-tools.md（N4 修订） |

## 现象

同一会话多轮对话、切换模型后，openPangu-2.1-Pro 在“继续审查已审目录”这类收尾轮里，
助手气泡直接显示 `[[reply_to_current]] [[end]]`，而不是用户要的审查结果。

## 根因

链路分三段，但“仅含信封是否等同空可见回复”必须在每一道生产门保持一致：

1. harness 的系统提示里带 `# Final visible reply (mandatory)`——工具跑完后模型**必须**再
   发一条纯文本 final。
2. 与此同时每次模型调用都会注入一条 user 角色的 `<system-reminder>`（运行时状态注记），
   见 openjiuwen 的 `prompt_attachment_manager`。openpangu 在收尾轮把这条 system-reminder
   当成“用户消息”，判定为“没有真实请求、但有 mandatory final 指令”，于是只用它训练里
   学到的 OpenClaw 出站信封 `[[reply_to_current]] [[end]]` 做空回复。
3. 信封是**非空**字符串，初版只在 `common/chat_final.py` 的
   `fill_reasoning_only_empty_final_content` 内新增剥离判空，生产链仍把它当正文：
   - deep 适配器 `_should_fill_reasoning_only_empty_final` 用原始 `content.strip()` 判空，
     信封非空 → 不补白；随后 `_drain_final_content_to_deltas` 也把信封当未流式正文，
     重路由成 `chat.delta` 直接上屏并清空 final，facade 只看到已流出的“可见文本”。
   - 即使信封 final 直达 facade，两处调用点计算 `has_visible_streamed_text` 时又把 final
     自己的原始 content 算作可见文本，新增判空门通过后仍落到 `return content`，原样返回
     信封；合并已流式正文的前置判空同样拒绝仅信封 final，导致信封落入历史终稿。
4. 同源残留：模型把实质正文包在信封里（`[[reply_to_current]] 正文 [[end]]`）且正文
   未经 `chat.delta` 流式送达时，初版 drain 只用信封判空、重路由仍传原始 content，
   两端协议标记随 `chat.delta` 上屏并可能留在保留的 final 中。

## 决策

在 `common/chat_final.py` 以 `strip_outbound_reply_envelope` 为基础提供共享判定
`has_visible_chat_final_text`：只把**位于正文两端**的 `[[reply_to_current]]` /
`[[end]]` 剥掉再判空，正文中间出现同样标记（例如用户询问其含义）不误伤。仅含出站信封
的 final 与空串等价，全链路统一复用该判定；drain 同时复用同一剥离函数清理重路由输出：

- `fill_reasoning_only_empty_final_content` 有 reasoning 且无已流出可见文本时走既有
  `reasoning_only_empty_reply_fallback_text` 兜底（中英双语）；不满足补白条件时返回空串
  而不是原信封，有实质正文时仍原文返回不覆盖。
- deep 适配器 `_should_fill_reasoning_only_empty_final` 在 drain 前复用共享判定，使仅信封
  final 先被换成兜底文案，再走正常 drain。`_drain_final_content_to_deltas` 在 abort
  marker 清理后、去重与重路由前先用 `strip_outbound_reply_envelope` 规范化 content 并
  写回 parsed：仅含信封→空串（无 reasoning 或本段已有可见流时清空 final、不产出
  delta）；信封包裹实质正文→只把去壳后的纯正文发给 `chat.delta`，需保留 final 的
  `preserve_cron_final`（cron_* 回退）也只保留纯正文；已流式送达纯正文时去壳后识别重复、
  不再补发；正文中间提及标记不在端锚点，保持原文不误伤。
- facade 两路入口（`AgentResponseChunk` 与 raw dict）计算 `has_visible_streamed_text` 的
  自身分量、以及空正文合并已流式 `durable_pending_final_chunks` 的前置判空，全部改用共享
  判定。仅信封 final 不再自证“可见”，也不再阻断真实历史合并。

关键不变性保留：`fill` 对非空实质正文原文返回不覆盖；drain 只剥离正文两端的出站协议
外衣，不改写正文本身，也不删除正文中间的标记；本段已流出可见 `chat.delta` 不重复补白、
无 reasoning 不填兜底、绝不提升思维链。

## 拒绝的方案

1. **在 relay/web 前端过滤标记**：曾实现又回退。根因在 harness 层，前端是纯展示路径，
   屏蔽 UI 只把问题藏起来，且 relay 不属于本缺陷归属（用户明确要求不改 relay）。
2. **改动 openpangu 部署侧 prompt**：信封是模型权重/训练知识，部署侧不可控。
3. **在任意展示层删除所有 `[[...]]` 标记或清理正文中间标记**：会误删用户或回复中合法
   引用的标记，并把清洗扩散到非回复协议文本；本修复只在 final 出站转换处按端锚定剥离
   回复信封外衣，正文中间出现同样标记不误伤。

## 验证

- `test_fill_reasoning_only_empty_final_content_treats_outbound_envelope_as_empty`：覆盖
  `[[reply_to_current]] [[end]]` / 换行 / 空白大小写变体 → 兜底；不补白时返回空串而非
  信封；信封包正文 → 原文不覆盖；正文中间提到标记 → 不误伤。
- `test_deep_adapter_fills_envelope_only_final_before_draining_delta`：deep 门先补白，
  drain 输出兜底文案到 `chat.delta`；普通轮清空 final，`preserve_final_content`
  （cron_* 回退）保留兜底正文。另有边界用例确认正文包信封、无 reasoning、已有可见流均
  不误补白。
- `test_drain_discards_envelope_only_final_without_rerouting_delta`：仅信封 final 在
  `preserve_final_content` 两种取值下均不产出 delta、不残留 final。
- `test_drain_strips_boundary_envelope_before_rerouting_visible_body`：包裹实质正文的
  final（含换行/空白/大小写变体、多段正文）在普通轮与保留 final 两种取值下都只把去壳
  后的纯正文送给 delta，保留的 final 也不带信封；正文中间提及标记保持原文。先红 8 个
  CR-1 新用例，再转绿。
- `test_drain_dedups_unwrapped_final_against_plain_streamed_body`：已流式送达纯正文时，
  包裹同一正文的 final 去壳后识别为重复不补发；保留的 final 为纯正文。
- facade 两路入口各覆盖两条：只有 reasoning + 仅信封 final → 出站与历史均为兜底文案；
  已有真实可见 delta + 仅信封 final → 历史合并真实正文、wire final 清空防重复追加、
  不出现信封。仅信封阶段先红 12 个新用例；最终两文件合计 48 passed。
- 本修复不改 observable 兜底文案与有 reasoning/已有可见流等窄门。

## 已知遗留

- 端到端复现（openpangu 自发吐出信封）仍是概率性：取决于模型在收尾轮是否“无实质内容
  可说”。根因级确定性复现需直接回放“system-reminder + mandatory final”的消息形状，
  需要 openpangu/MaaS 直连凭据，见 `.repro/REPRO-DETERMINISTIC.md`。
- `strip_outbound_reply_envelope` 只剥离位于正文两端的信封；信封与正文交错的其他形态
  不在本次范围。
