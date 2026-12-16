# 模型空响应外层出站降级为结尾语提示气泡

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_15 / empty-response-degrade-to-notice |
| 日期 | 2026-12-10 |
| 严重程度 | 中（长程多轮任务收尾模型吐空时，端上误报「模型服务繁忙或暂不可用」错误卡片） |
| 范围 | `jiuwenswarm/server/utils/stream_utils.py`、`jiuwenswarm/server/runtime/agent_adapter/interface.py`、`tests/unit_tests/server/test_stream_utils_error_code.py`、`tests/unit_tests/agentserver/test_reasoning_only_empty_reply_fallback.py`、`tests/unit_tests/agentserver/test_interface_deep_stream_outbound.py` |
| 测试基线 | 2026-12-10：定向 3 文件 54 项通过；扩大回归（`tests/unit_tests/server` 除 `skill_turbo` 外全量 + 2 个 agentserver 文件）590 项通过、1 项跳过；联动 `agent-core` `tests/unit_tests/agent/react_agent` 205 项通过 |
| 关联问题单 | `BUG20261208434153` |
| 关联 bugfix | `B_13_chat-error-request-too-large-code.md`、`B_13_error-terminal-outbound-guard.md` |

## 现象

鸿蒙端（`OfficeAce v1.0.17`）在长程多轮工具任务（`glm-5.3`，21 轮 ReAct、25 次工具执行）收尾阶段，模型接口 `code=0` 正常返回但仅输出少量思考（无正文、无工具调用）。`ReActAgent` 同轮重试 1 次仍为空后报错 `模型未返回有效内容（空响应），请重试或检查上下文。`。

外层门面在报错前已通过 reasoning-only 补白发出「本轮未生成可见回复…」，但紧接着下发的 `chat.error` 没有结构化 `code`，云侧 `chat-service` 将其改写为通用文案，导致端上渲染出误导性的「模型服务繁忙或暂不可用」红色错误卡片；而用户重发一句话后 11 秒即正常恢复。

## 根因

1. `stream_utils.py` 的 `_PLACEHOLDER_FINISH_REASONS` 仅含 `"" / "null" / "none"`，未将正常结束标识 `"stop"` 视作占位符（潜在漏洞：一旦上游带 `finish_reason="stop"` 会误提为 `code="stop"` 并挡住词法兜底）；且 `build_chat_error_event()` 缺失对空响应文案（`"模型未返回有效内容（空响应）"`）的词法识别，导致 `chat.error` 缺少 `code="model_empty_response"`。
2. 外层门面 `interface.py` 对主对话流收到的 `model_empty_response` `chat.error` 原样下发并写入历史，既覆盖了此前已补发的结尾语气泡，也在下游丢码改写时导致前端弹出「服务繁忙」错误卡片。
3. 联动侧（`agent-core`）：`react_agent.py` 空响应结果未赋结构化 `code`、`_write_invoke_result_to_stream` 未透传 `code`，且响应日志与同轮重试日志缺少 `finish_reason`。

## 决策

1. **`stream_utils.py` 补结构化标签（照搬 B_13 请求体超限模式）**：
   - 将 `"stop"` 加入 `_PLACEHOLDER_FINISH_REASONS`，避免正常结束原因污染 `code` 或阻断兜底链。
   - 新增 `_model_empty_response_error_code()`（精确匹配 `"模型未返回有效内容（空响应）"`，不泛化匹配 `"empty_response"`），接入 `build_chat_error_event()` 的 `if not code:` 兜底链，产出 `code="model_empty_response"`。
   - 保持显式 `code` / `error_code` / 有意义 `finish_reason`（如 `sensitive`、`content_filter`、`max_iterations`）优先于词法兜底，绝不覆盖审核拦截。
2. **`interface.py` 外层出站降级（不动 `interface_deep.py` 与 `chat_final.py`）**：
   - 仅在用户直接对话的主流命中 `event_type == "chat.error"` 且 `code == "model_empty_response"` 时降级；子流（`frame_is_foreign=True`）、定时任务（`request.params["cron"]` 或 `_is_scheduler_trigger(request.metadata)`）以及审核拦截（`sensitive` / `content_filter`）维持原样报错。
   - 每次降级均记录 `logger.warning("[empty-response-degraded] request_id=%s session_id=%s finish_reason=%s already_filled=%s")`，且 `interface_deep.py` 的错误指标与守卫原样保留，不丢运维可观测性。
   - 通过分段标记 `filled_reasoning_only_final`（主流 `chat.tool_call` 时复位为 `False`，避免前段补白导致后续工具轮空响应被误吞）覆盖两种帧顺序并防双气泡：
     - 若本段已补发过结尾语：吞掉 `chat.error`、不写历史；若原帧带 `is_complete=True`，发纯终结帧 `{"is_complete": True}`（不写历史、不覆写已显示气泡）保留结束信号。
     - 若本段未补发过：复用 `chat_final.reasoning_only_empty_reply_fallback_text(lang)` 显式下发结尾语 `chat.delta` + 空 `content` 的 `chat.final`（按普通 `chat.final` 写入历史，避免 RelayClaw 重复拼接，并保留原帧 `is_complete`）。
   - 抽取共享 helper，在 `chunk` 路与 `dict` 路同时接入，覆盖 deep / flash / code 全部模式。

## 拒绝的方案

- **在 `interface_deep.py` 中拦截并跳过 `emitted_chat_error` 置位**：不置位会触发流尾补报 `chat.error`（`19458-19470` 行）以及流尾合成多余 `chat.final`，还会丢失 deep 层错误指标。
- **转为“空 `chat.final`”依赖旧 reasoning-only 补白**：deep 层的 `_apply_reasoning_only_empty_reply_fallback` 受 `had_visible_text_ever` 门控，长程任务前序轮次吐过字时不会触发，导致彻底哑火。
- **增加重试次数 / 静默切模型 / 裁剪正常上下文**：模型本身已按 `EMPTY_RESPONSE_MAX_RETRIES=1` 重试过，继续堆重试或强行改动上下文/模型收益不明确且放大时延与成本。
- **修改 `chat_final.py` 公共补白文案**：会影响所有正常 reasoning-only 补白路径与既有单测；本单直接复用现有中英文结尾语。

## 验证

```powershell
# 定向回归
.venv\Scripts\python.exe -m pytest --no-cov tests/unit_tests/server/test_stream_utils_error_code.py tests/unit_tests/agentserver/test_reasoning_only_empty_reply_fallback.py tests/unit_tests/agentserver/test_error_terminal_outbound_guard.py -q
# 扩大回归（server 顶层/handlers/hooks/agent_adapter + agentserver 关联用例）
.venv\Scripts\python.exe -m pytest --no-cov tests/unit_tests/server --ignore=tests/unit_tests/server/runtime/skill_turbo tests/unit_tests/agentserver/test_reasoning_only_empty_reply_fallback.py tests/unit_tests/agentserver/test_error_terminal_outbound_guard.py -q
```

结果：定向 `54 passed`；扩大回归 `590 passed, 1 skipped`（Windows，Python 3.11.15）。

联动 `agent-core` 验证：

```powershell
.venv\Scripts\python.exe -m pytest tests/unit_tests/agent/react_agent -q
```

结果：`205 passed`（Windows，Python 3.11.15）。
