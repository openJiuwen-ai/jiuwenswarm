# F_09 敏感内容延迟提交闸门

## 元信息

| 项 | 值 |
|---|---|
| 类型 | feature |
| 编号 / slug | F_09 / content-moderation-commit-gate |
| 关联模块 | `jiuwenswarm/agents/harness/common/moderation_detection.py`、`common/rails/content_moderation_commit_rail.py`、`server/runtime/session/moderation_state.py`、`common/session_ops_service.py` |
| 日期 | 2026-12-24 |
| 关联 spec | S_32_content-moderation-commit-gate.md |

## 背景

网关按整段 prompt 做内容审核：历史里一旦留下敏感内容，后续换话题、重试都会被拒，会话不可用。旧方案只替换前端文案，不清理上下文。

## 方案

新增 `ContentModerationCommitRail`（priority 95），把每轮 ReAct 迭代当作 pending 事务：

- 下一轮模型调用成功 → 上一轮提交；
- 下一轮被敏感拦截 → 摘掉 pending 轮并结束任务；
- 被摘内容指纹落 sidecar，冷启动重建历史时跳过。

## 拒绝的方案

- **探针预检**：每轮多一次请求，且与真实网关判定不一致。
- **分级隔离 / 二分搜索**：每次重试都是完整上下文请求，成本高且不保证命中。
- **换模型 fallback**：跨服务商换模型无法无损；同一网关策略相同。
- **原样重试**：同一 payload 大概率仍被拒。

## 限制

- 依赖同一模型、稳定网关；策略漂移时无 pending 可摘，只能结束并提示回退/新建会话。
- 整轮摘除会连带丢掉该轮 user message，用户需重新提问。
- 生成物文件读回仍可能再次触发，按同一机制处理。

## 检视收口（2026-12-25）

- user 历史展示文案与模型侧 prompt 不一致（`@file` 展开 / `display_query` / plan reminder / supplement）：sidecar 以 request_id 桥接，历史重建按 `excluded_request_ids` 跳过。
- 历史重建：reasoning 改为整段指纹比对、list content 与 rail 共用归一函数、状态读取异常降级为空状态。
- 装配：team 补进 swarm 声明式成员装配（`swarm.content_moderation`）；删除 legacy `build_member_rails` 中不会被挂载的死接线；成员 sidecar 以 member scope 隔离。
- flash：moderation 短路时释放 hold 并复用拒答收尾取消进行中待办。
- 冷启动 `_last_round_start` 以最后一个 assistant 下标为 pending 起点。

## 检视收口第二轮（2026-12-25）

- **压缩后边界**：`get_context_window` 压缩会改写上下文；rail 保存 pending 消息引用，提交/摘除时按 openjiuwen `context_message_id` 在压缩后列表重定位，首条 pending 被压缩吞噬则安全边界为 0。
- **流式被拦输出**：输出侧拦截记录 `excluded_final_request_ids`，UI history 保留，重建模型上下文跳过该 request 的 `chat.final`（含同轮 reasoning）。
- **输出信号优先**：`finish_reason=content_filter/sensitive` 或异常文本的 output 标记优先于固定话术/输入标记；输出侧异常提交 pending、保留输入。
- **异常链**：审核异常状态码沿 `__cause__/__context__/response` 提取，链上任一状态非 `{400,403,422}` 一律排除（修 SDK FrameworkError 包装 429/502 误判）。
- **同文跨轮**：内容指纹按 request_id 分桶，user / assistant final / tool_call 分别用 request_id / final request_id / tool_call_id 精确排除，不再用全局哈希误删其他轮相同文本。
- **二次摘要**：`dropped_since_ts` 改为最近一次丢弃时间，摘要记录同时按 user/assistant 身份检查。
- **fork 零边界**：`fork_session` 以 `has_state()`（含 `initialized`）决定是否复制 sidecar。
