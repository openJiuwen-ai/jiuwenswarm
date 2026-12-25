# 模型流中途对端断连不重试直接终态中止（transient 分类补「流中断」词条）

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_27 / mid-stream-disconnect-retry |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/llm_retry_notify_rail.py`（`_MID_STREAM_DISCONNECT_MARKERS` / `_looks_like_transient_invoke` / `_contains_non_retryable_marker`）；上游 `openjiuwen/harness/rails/llm_retry_rail.py`（agent-core 仓同义修复，类型标记 `remoteprotocolerror` + 双文案标记） |
| 归档日期 | 2026-12-17 |
| 外部材料 | 问题单 BUG20261216440789（OfficeAce PC 鸿蒙 1.13.0B010，错误码 OA.05000010）；日志包 `officeace-logs-2026-12-16T08-13-35-597Z`（请求 `a15e40d0` 15:44-15:46 第 7 轮、`66002b44` 15:54-16:06 第 37 轮，37 次 LLM、上下文 ~210k/300k） |
| 测试基线 | 本地 Python 3.11 + pytest；`test_llm_retry_notify_rail_mid_stream_disconnect.py` 9 passed，`tests/unit_tests/agents/harness/common/rails/` 全目录 346 passed；mock MaaS 网关驱动 A/B（有修复→rail 发起重试并恢复，无修复→任务以事故原文终态中止） |

## 现象与影响

2026-12-16 两次 PPT 生成任务（`请生成一份《订单中台架构评审》PPT...`，模型 deepseek-v4.1-flash-1017）在长思考流进行到 41-44 秒时，MaaS 网关/模型实例把 chunked 响应中途掐断，httpx 客户端抛
`RemoteProtocolError: peer closed connection without sending complete message body (incomplete chunked read)`；
agent-core 包装为 `openAI API async stream error: RemoteProtocolError: ...` 后，整轮任务**不做任何重试**直接以
`[error-terminal-stop]` 终态中止，前端映射 OA.05000010「模型响应流意外中断」。第二轮已跑到第 37 轮迭代、
耗时 11 分 36 秒，全部进度作废。`NotifyingLLMRetryRail` 在 ON_MODEL_EXCEPTION 耗时 0.2ms——分类直接返回 False。

## 根因

`NotifyingLLMRetryRail._looks_like_transient_invoke` 原实现是**纯委托**：父类
`LLMRetryRail._is_transient_invoke_exception` 存在即直接返回其结果。父类的 type/message 标记表（0.1.16）
均不含该断连文案（类型 `remoteprotocolerror`、文案 `peer closed connection` / `incomplete chunked read`），
于是分类 False → 不发 `request_retry` → 任务终态。库侧标记表缺词条时 host 侧没有任何兜底。

文案来源链：h11 `_readers.py` 的 `IdentityBodyReader.read_eof` / `ChunkedBodyReader.read_eof` 抛
`h11.RemoteProtocolError`（文案前缀 `peer closed connection without sending complete message body`，
chunked 形态括号内补 `incomplete chunked read`），httpcore `map_exceptions` 透传为 `httpx.RemoteProtocolError`，
openai SDK（2.x）不转换直接上抛，agent-core `OpenAIModelClient.stream` 包装进 FrameworkError 根 message。

## 修复口径

1. **双 marker、or 语义**：`_MID_STREAM_DISCONNECT_MARKERS = ("peer closed connection", "incomplete chunked read")`。
   `peer closed connection` 是 identity 与 chunked 两种 body 编码形态共有的前缀；`incomplete chunked read`
   仅覆盖 chunked 形态括号文案。任一命中即判定（or），措辞取自 httpx/h11 固定措辞，足够特异，不撞确定性错误。
2. **追加式判定而非纯委托**：父类 checker 判 True 即 True；判 False 时继续走 host 侧标记兜底——库版本未更新
   （site-packages 副本 / 生产镜像）时 host 兜底仍生效。
3. **确定性错误优先级保持**：新增 `_contains_non_retryable_marker` 沿异常 `__cause__`/`__context__` 链逐元素
   调用父类 `_is_non_retryable_exception`，任一元素命中（429/鉴权/上下文超限等）即判 False——镜像父类
   「non-retryable 先于 transient」的既有优先级，避免"429 + 断连文案"被误判为可重试。
4. **cause 链逐元素匹配（检视 NT-12778-001 采纳）**：兜底不只查根异常 message，而是沿 cause 链逐元素匹配
   host 标记。当前观测的包装层把断连文案放在根 message；若未来包装措辞漂移进 cause，兜底不静默失效。
5. **上游同义修复**（agent-core 仓 `openjiuwen/harness/rails/llm_retry_rail.py`）：父类 type 标记收
   `remoteprotocolerror`（完整名，不收裸 `protocolerror`——h11 `LocalProtocolError` 是本地构造的畸形请求，
   确定性错误不能进重试），message 标记收双文案。库侧更新后 host 兜底成为第二道防线。

## 边界

- 断连消耗 `transient_invoke` 既有预算（与 connection/reset/timeout 共享 `max_retries`），不单独扩预算；
  重试仍走用户可见提示（`⚠️ 模型调用异常 [连接/超时]...`）与指数退避。
- h11 `LocalProtocolError`（裸 `protocolerror`）不入标记：本地协议错误是确定性 bug，重试无意义。
- cause 链上任一元素为确定性错误（429/鉴权/上下文超限）时整体判 False，链上瞬时文案不翻案。
- `asyncio.CancelledError` 不经此路径（取消不是模型故障）。

## 验证

- `tests/unit_tests/agents/harness/common/rails/test_llm_retry_notify_rail_mid_stream_disconnect.py`
  9 条用例：分类参数化（裸 httpx 异常 / agent-core 包装 / 文案漂移半句命中）、cause 链兜底命中
  （根 message 干净、cause 带断连文案）、cause 链上确定性错误保持优先（429 在 cause → False）、
  断连产生 `request_retry` 回归、预算耗尽发 `llm_retry_exhausted` 终态帧、确定性错误（400 / 429+断连文案）
  不误重试、`TeamMemberNotifyingLLMRetryRail` 继承。
- mock MaaS 网关端到端（`--fail-first 1`：首个流式调用发 1 个 SSE 块后不带终止块断开）：
  有修复 → rail 发起重试、任务恢复；无修复（无 rail）→ 任务以事故原文
  `openAI API async stream error: RemoteProtocolError: peer closed connection ...` 终态中止。
  本地 officeace 完整链路同验（断连 → 5.5s 退避 → 重试成功 → 无 OA 报错）。
- 上游 agent-core：`tests/unit_tests/harness/test_llm_retry_rail.py` 30+ passed（含 4 条回归）。
