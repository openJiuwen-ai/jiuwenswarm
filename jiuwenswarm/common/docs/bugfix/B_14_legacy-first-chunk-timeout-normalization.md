# 老安装模型条目保留旧首包超时 300s，零首包被 relay 看门狗抢先取消

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-14 |
| 严重程度 | 中：只影响 config.yaml 里留有旧模板首包超时值的老安装；模型网关零首包超过 300s 时报 OA.05000030「智能体响应超时」，且不会自动重试 |
| 范围 | `jiuwenswarm/common/stream_timeout_defaults.py`、`jiuwenswarm/llm_sse_patch.py`（只加日志字段） |
| 测试基线 | `tests/unit_tests/common/test_stream_timeout_defaults.py` 等 4 个文件 91 passed / 2 skipped；`tests/unit_tests/common/` 726 passed，16 failed 与修复前完全相同（MCP/todo 存量失败，与本单无关） |
| 关联 spec | 无（不改 S_10 契约；补的是 B_08 helper 的覆盖面） |
| 前序 | [B_08](B_08_stream-idle-timeout-unified-defaults.md) |

## 现象

OfficeAce 1.11.0（swarm dev-stable `aecbfc467`），单 Agent flash 模式，上下文 225K/300K。
末次 `deepseek-v4.1-flash-1017` 请求 284.9s 没有收到任何分片：

```
13:46:54.518 [MODEL_HTTP] begin ... idle_timeout=120.0
13:51:39.421 [MODEL_HTTP] end ... status=error chunks=0 ttft_ms=- total_ms=284903.2 exc=CancelledError
```

relay 单专家看门狗在 13:51:39.38 判定 300s 没有业务帧（计时从 13:46:39.38 的最后一个业务帧开始），
随即发出 `chat.interrupt`。模型侧因此得到 `CancelledError`，这个错误不进 `LLMRetryRail`，
用户看到 OA.05000030。

作为对比：同一会话 12:55 的一次中途断流命中 idle 超时（120s），SDK 抛出 `LLM stream timeout`，
7s 后重试成功，用户无感。

## 根因

1. B_08 已把模板和 `apply_stream_timeout_defaults` 改成 first_chunk 180。但 helper 只在字段缺失或为
   `None` 时补值，显式数值原样保留。
2. 老安装的 `config.yaml` 在每个模型条目里显式写着旧模板值。0.2.7 发布线（`origin/0.2.7`、
   `0.2.7_1`，以及 develop）的模板正是 first_chunk 300 / idle 120；dev-stable 模板从没出现过 120
   （7 月起 300/60，11-04 idle→180，11-17 first_chunk→180）。现场所有模型调用都是
   `idle_timeout=120.0`，与 0.2.7 那一对值吻合。`migrate_config_from_template` 三路合并时保留
   用户已有值，所以升级后这两个旧值一直生效，B_08 的模板改动覆盖不到这些用户。
   进入运行时的路径：relay 组目录同步时读用户 config.yaml 快照（`readJiuwenSwarmConfigSnapshotSync`），
   与智能体配置合并后整份作为 `sync_agents_configs` 的 `agents[].config` 下发；swarm 租户路径
   `_resolve_instance_config_base` 只用 shipped 模板补缺，显式值原样保留，最后经
   `apply_stream_timeout_defaults` 装配模型。
3. 两个计时器的起点不同。SDK 首包计时（agent-core dev-stable 的
   `openjiuwen/core/foundation/llm/model.py`，用 `asyncio.timeout` 包住第一次 `__anext__`，覆盖建连和
   等响应头；现场超时日志的 `stage=idle_chunk` 对应这一版。develop 已改为 `wait_for` 加累计计时，
   以首个带输出 token 的分片结束首包阶段，起点相同）从请求发出时开始；relay 看门狗从
   最后一个业务帧开始。两者之间还有 before_model_call 的耗时，本单是 `OfficeAceUserProfileRail`
   同步取画像超时 15s。结果是首包 300s 与看门狗 300s 竞争时，看门狗一定先到。
4. 实际首包值是推断出来的：如果它是 180，SDK 应在 13:49:54 抛出可重试的 `LLM stream timeout`，
   而日志里没有。所以实际值 ≥285s，与 0.2.7 模板的 300 吻合（idle 120 同出这份模板）。用户的
   config.yaml 不在日志包里，relay api 日志只打印同步载荷的 env，不打印 config，所以这一点
   无法直接确认。

## 决策

- 在 `apply_stream_timeout_defaults` 中，把**恰好等于旧默认值 300**的 `stream_first_chunk_timeout`
  （int / float / 数字字符串）视为未定制，归一到 `DEFAULT_STREAM_FIRST_CHUNK_TIMEOUT_SECONDS`
  （180）。单 Agent、团队、路由、model_pool 四条装配路径都经过这个 helper，一处修改即全部生效。
- 其它显式值（如 90、240、600）原样保留。dev-stable 的模型配置界面不暴露这个字段，要得到 300 以外
  的值只能手改 config.yaml，所以把"等于 300"判定为旧模板值，误伤的可能性很小。
- 只在运行时归一，不回写 config.yaml。与 B_08 拒绝原地写回 `models.defaults` 的取舍保持一致。
- 每个模型名只记一条 INFO 日志 `[StreamTimeoutDefaults] legacy stream_first_chunk_timeout=...`，
  方便在现场日志里确认是否命中了归一。单 Agent 装配在调用前剥掉了 `model_name`，因此 helper 接受
  `model_name=` 关键字参数用于日志与去重，避免所有模型都记成 `model=-` 并只打一条。
- `[MODEL_HTTP] begin` 增加 `first_chunk_timeout=` 字段。零首包时只有这个超时在起作用，本单就是因为
  日志里只有 idle，才只能靠推断。新字段追加在行尾，原有的 `idle_timeout=` 子串不变。

## 拒绝的方案

- **只改模板 first_chunk 为 180**：B_08 已经这样做了，但老用户的条目不受模板影响，这次故障就是在
  B_08 之后的版本上出现的。
- **把 HTTP `timeout` 360 降到 240**：首包计时已经覆盖建连和等响应头，HTTP 超时不参与和看门狗的
  竞争，改它没有收益。
- **对所有显式值设统一上限（例如 >180 一律压到 180）**：会误伤为慢速本地模型（ollama 等）手动调大
  首包超时的独立部署用户。
- **一并归一 idle 120**：idle 120 比 180 更严格，只会更早进入可重试路径（12:55 那次就是这样），
  与看门狗不冲突。改它属于默认值调整，不在本单范围内。
- **只靠 relay 加大看门狗窗口**：这是另一侧的协议对齐问题（见遗留），swarm 侧仍应保证首包超时
  先于 300s 触发。

## 验证

- 先红后绿：先把 helper 还原为修复前的版本，新用例中 4 个失败，单 Agent 装配出
  `stream_first_chunk_timeout=300.0, stream_idle_timeout=120.0`，与现场组合一致；恢复修复后全部通过。
- 新增用例：300 / 300.0 / "300" 归一；90 / 240 / 299.5 / 600 / "600" 保留；非数值原样保留；
  `_build_model_from_entry` 端到端（first_chunk 300 → 180，idle 120 保留，源 dict 不被改写）；
  `[MODEL_HTTP] begin` 日志包含 `first_chunk_timeout=`。

## 已知遗留

- 非流式 `llm.invoke` 路径（子代理）没有首包和 idle 保护。同一会话 13:19:09 有一次子代理请求
  27 分钟没有返回，直到 task_tool 的 1800s 预算耗尽才结束。需要在 SDK 或 swarm 给 invoke 加总时长
  上限，另行处理。
- relay 看门狗从"最后业务帧"起算，与 SDK 从"请求发出"起算之间仍有前置开销差。彻底的做法是协议
  对齐：模型请求在飞时，swarm 发出带截止时间的状态帧，relay 参照现有的在飞工具豁免机制延期判定。
  这部分需要与 relay 共同设计。
- 模型网关 modelgw-0006 对长上下文请求零首包，需要网关侧排查。
