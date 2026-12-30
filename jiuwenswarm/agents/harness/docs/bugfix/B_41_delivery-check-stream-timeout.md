# 产物交付判定被 20 秒总超时误判失败，未发送的文件既不补发也不提示

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_41 / delivery-check-stream-timeout |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/artifact_delivery.py`（`call_delivery_check_model`） |
| 归档日期 | 2026-12-29 |
| 测试基线 | `test_deep_artifact_delivery_guard.py` + `test_flash_artifact_delivery_guard.py` + `test_turn_finalizer_stub_matrix.py` + `test_flash_stream_event_rail.py` 208 passed |

## 现象与影响

Flash 会话里模型生成了 CSV，没有调用 `send_file_to_user`，却在答复中写「文件已发送给你」。
答复放出前的交付判定调用在整 20 秒后失败（`closing check model call failed`），界面既没有
文件，也没有「文件尚未发送」的提示。

## 根因

判定调用走非流式的 `llm.invoke`，外面套 `asyncio.wait_for(…, timeout=20)`。思考型模型在
非流式调用返回前没有任何产出，调用方无法区分「仍在思考」和「已经卡死」，只能按总时长判定。
GLM-5.2 不在低思考参数的厂商名单里，按默认思考强度经常超过 20 秒，于是被判为失败。

当时版本的判定失败分支只提示「已尝试发送」或「此前已判定应交付」的文件；这次两个条件
都不满足，所以没有任何提示。该分支此后已改为失败时把全部候选记为未交付（见 [[S_30]]）。

## 修复

`call_delivery_check_model` 改走 `llm.stream`：首包与空闲超时由模型配置决定
（`stream_first_chunk_timeout` / `stream_idle_timeout`），与对话循环同一套策略，不再套总超时。
分片内容按顺序拼接后交给原有的解析逻辑；`max_tokens`、低思考参数、`request_purpose`
均不变。流式调用出错或超时仍返回 `None`，由守卫按未交付处理。

流式不改变判定需要的总时长，只是不再把仍在输出的调用误判为失败。

流式只有首包与空闲两段超时，流持续吐分片时整次调用没有上界；而判定是在正文已准备好
之后串行执行的，卡住时表现为正文迟迟不放出。因此整次调用另套宽松的总上限
`DELIVERY_CHECK_TOTAL_BUDGET_SECONDS`（120 秒，常量，暂未接入配置）：超时同样返回 `None`，
按未交付处理并放出正文。取 120 秒是为了让交付判定与待办收口核对各卡满一次（240 秒）
仍低于回合看门狗默认的 600 秒。

## 不在本次范围

- 判定失败后不提醒模型补发、只出未交付清单，这是既有设计，未改动。
- `turn_finalizer_rail.call_closing_check_model`（待办收口核对）委托给同一个调用入口，
  随本修复一并改为流式，未单独调整。
- 没有做实机验证；修复前后的对照只有日志时间线（判定失败与 20 秒上限完全吻合）。

## 关联

- [[S_30]]：交付判定改为流式及超时口径。
