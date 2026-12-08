# B_14 — ask_user 恢复后最终回复携带 `[Request failed with unexpected error]` 占位符（假成功终稿）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-08 |
| 严重程度 | 中高（错误占位符以正常回答身份进入正文、前端气泡与 history，用户看到「回答 + 英文报错」） |
| 范围 | `jiuwenswarm/server/utils/stream_utils.py`、`jiuwenswarm/server/runtime/agent_adapter/deep/stream_parse.py`、`jiuwenswarm/server/runtime/agent_adapter/interface.py`、`jiuwenswarm/common/chat_final.py`；跨仓 `agent-core react_agent.py` |
| 测试基线 | `tests/unit_tests/common/test_chat_final.py` 8 passed；`tests/unit_tests/server/test_stream_utils_retry_notification.py` 4 passed；`tests/unit_tests/agentserver/test_facade_synthetic_marker_strip.py` 5 passed；`tests/unit_tests/a2ui/test_foreign_stream_bookkeeping.py` 2 passed；`tests/unit_tests/agentserver/test_reasoning_only_empty_reply_fallback.py` 5 passed；agent-core `tests/unit_tests/agent/react_agent/` 197 passed |
| 关联 spec | `jiuwenswarm/agents/harness/docs/specs/S_07_llm-call-failure-recovery.md`（通知 schema 映射同步为 `chat.processing_status`） |

## 现象

ask_user 中断后恢复的一轮，最终回复在真实答案后面追加了一行
`[Request failed with unexpected error]`。该行以 `chat.final` 身份落库、上 wire、进前端
气泡；刷新页面后仍在（history 持久化）。三 worker（claude / codex / opencode）诊断报告见
`.agents/diagnosis/SUMMARY.md`。

## 根因（两段污染链 + 一个放大器）

1. **占位符入上下文（agent-core）**：模型流异常 / 用户取消收尾时，react_agent
   `_sanitize_cancelled_turn_messages` 把英文占位符作为 `AssistantMessage` 持久化进会话
   上下文，保证 assistant 轮收尾。占位符从此常驻上下文。
2. **模型复述**：后续轮 prompt 装配（`_railed_model_call`）把占位符喂给模型；模型把该串
   原样复述进回答正文（token 账本证实：输出 token 计入这 7 个 token 的占位符）。
3. **重试通知走正文通道（jiuwenswarm，放大器）**：`retry_notification` 在两个流转换入口
   都映射为 `chat.delta`——「⚠️ 模型调用异常…」一旦进 delta 即进累计正文、durable final
   缓冲、history 与后续 `chat.final` 融合，无法回收。

## 决策（根治两层 + 兜底一层）

### P0-1 agent-core：占位符永不进 prompt（react_agent.py）

- 写入点打元数据：`AssistantMessage(content=marker, metadata={SYNTHETIC_ABORT_MESSAGE_METADATA_KEY: True})`。
- 单一 prompt 汇聚点 `_railed_model_call` 过滤：`_filter_synthetic_abort_messages` 剔除
  带元数据（新会话）与整行精确匹配（旧会话存量）的合成消息；带 `tool_calls` 或仅转述
  marker 的真实消息不匹配。未命中返回原对象（热路径零开销）。

### P0-2 jiuwenswarm：出口边界剥离 + 假成功转真报错（interface.py / chat_final.py）

- `chat_final.strip_synthetic_markers`：整行精确剥离三个已知占位符，拼接后整段剥
  （marker 会被分词切碎在多个 delta chunk，逐 chunk 剥不安全）；超量换行收敛；未命中不改动。
- facade `process_message_stream` 双路径（chunk / dict）落地四处：chat.final 整帧剥、
  durable 段落拼接剥（`_persist_pending_final_text`）、空 final 合并剥、可见性判定按剥后文本。
- **整轮只剩 marker**（`marker_echo_seen` 且剥后无任何可见正文）→ 用
  `build_chat_error_event` 转 coded `chat.error`（中文文案「上一轮模型调用异常…」），
  不发假成功 final。纯工具轮的合法空 final（无 marker）不误转。
- 结算层兜底：`assistant_message` 组装前整段再剥一次。

### P0-3 jiuwenswarm：重试通知改走状态帧（stream_utils.py / stream_parse.py）

`retry_notification` → `{"event_type": "chat.processing_status", "is_processing": True,
"current_task": "llm_retry"}`（两处入口同改）。relay 看门狗计为业务帧重置 300s；前端静默
`setAgentStatus(streaming)`；正文 / durable / history / final 全部不再接触重试文案。

## 不做的

- 不 cherry-pick 上游 619ae94e2（标题"stop appending end marker"但 diff 实际**扩大**了
  追加面——`if kept:` 去掉了 UserMessage 门控）。
- 不在 relay / 前端侧改（服务端出口已保证干净，下游无需感知 marker 字符串）。

## 回归断言（先红后绿）

- `test_chat_final.py`：整行剥离 / 引用转述不剥 / 换行收敛 / 空输入 / 双语文案。
- `test_stream_utils_retry_notification.py`：两入口（utils / deep parse）、dict 与 string
  payload，断言 `chat.processing_status` 且无 `content` 键。
- `test_facade_synthetic_marker_strip.py`：final 整行剥、跨 chunk marker + 空 final 转任
  `chat.error`、跨 chunk marker + 真实 final 保留答案、tool_call 边界 marker-only 段不落库、
  合法空 final 不误转。
- agent-core `test_react_agent_cancel_context.py`：sanitize 打元数据、过滤器
  tagged/legacy/带工具/转述四态、真实 session 两轮链路断言恢复轮 prompt 不含占位符。
