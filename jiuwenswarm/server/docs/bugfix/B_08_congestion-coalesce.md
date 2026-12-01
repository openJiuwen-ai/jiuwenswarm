# 出站拥堵时 Deep 外层增量常开合并，改为拥堵驱动并保留无探针出口的常开合并

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-01 |
| 严重程度 | 中（#6650 心跳误杀治理的帧率侧缓解；不改心跳参数本身） |
| 范围 | `jiuwenswarm/server/handlers/_default.py`、`jiuwenswarm/server/handlers/stream_delta_coalesce.py`、`jiuwenswarm/server/transports/sink.py` |
| 测试基线 | 目标用例 34 passed；`tests/transport` + `tests/unit_tests/server` 更大范围 2020 passed / 31 skipped / 4 环境类存量失败（改动前同样复现） |
| 关联 spec | `S_02_request-pipeline-dispatch.md`（sink 增加可选 `is_congested` 能力说明） |
| 关联 issue | #6650；同通道前序档案 `B_01_fast-pong.md` |

## 现象

复杂任务 / Deep 外层流在正常健康链路上也被按 100ms 强制合并，流式平滑度受损；
而在真正拥堵时，业务帧与 pong 同队，帧数越多 pong 排队越久。基线把这两个相反
诉求都压在“常开合并”一个策略上。

## 根因

`StreamDeltaCoalescer` 对所有 Deep 非 team 流无条件启用 100ms 合并，唯一的缓解
是 `WSSink._wait_for_delta_room` 在写缓冲 >32KiB 时暂停增量帧。两者没有联动：
正常链路无谓合并，拥堵链路又要等到 32KiB 才让路。

## 决策

- `WSSink.is_congested()`：基于 `transport.get_write_buffer_size()` 的迟滞判定，
  ≥8KiB 进入合并、≤2KiB 退出；探测不到写缓冲（无 transport、云上适配或探测
  异常）按拥堵处理，保留基线的常开合并。
- `StreamDeltaCoalescer` 新增可选 `is_congested` 探针：未拥堵时把已攒增量先冲出、
  当前帧直发；拥堵时保持原 100ms 分桶合并；恢复时先冲出再恢复直发。
- 只接 `_default.py` 两条 Deep 非 team 流出口；team 流保持 `enabled=False`；
  SSE/HTTP 没有该能力，`getattr` 探测为 None，保持原常开合并。
- 8KiB 取 32KiB 暂停阈值的 1/4，让合并在 `ws.send` 真正被 drain 阻塞之前介入；
  2KiB 作为回差，避免在阈值附近反复切换。
- 探测失败按拥堵：与 SSE/HTTP 的保守口径一致，避免无写缓冲适配层同时失去合并
  和背压两道保护（检视意见 P2）。

## 拒绝的方案

1. **探测失败按不拥堵**：云上适配 / 无 `transport` 的 WS 会退化为“一 token 一帧
   且无背压”，相对基线是功能退化，且线上完全静默；不采用。
2. **只按 32KiB 暂停阈值开始合并**：介入太晚，帧已经进入发送队列；8KiB 提前介入
   才能在 drain 阻塞前减少帧数。
3. **给 SSE/HTTP 也加拥堵探针**：它们没有同一条 TCP 上的心跳，不需要这层门控；
   保持原行为，避免把 handler 契约扩大到所有 sink。
4. **把 `is_congested` 加成 `ResponseSink` 必需方法**：会迫使 SSE/HTTP 实现无语义
   的方法；改为可选能力，在模块 docstring 和 S_02 spec 中声明。

## 验证

- 目标用例 34 passed：未拥堵直发、拥堵合并、恢复冲出、边界帧不合并、8KiB/2KiB
  迟滞、探测失败按拥堵、`_default.py` 探针接线与 team 短路。
- 真实 websockets + 客户端暂停读（默认 socket 缓冲，50,000×256B reasoning chunk，
  12.8MB）：写缓冲峰值 15,989B；8KiB 探针在第 5,859 个 chunk 触发；帧数
  50,000→5,864（约 8.5x）；收发内容 12,800,000B 完全一致。
- 真实栈 10 分钟合成任务（glm-5.3，45 次 LLM 调用，893K input / 28K output
  tokens，2,125 帧）：Gateway 0 次 pong timeout / heartbeat_unresponsive /
  backpressure；合并门控 0 次触发（harness 读取及时，写缓冲未过 8KiB）。

## 已知遗留

- 1800s 完全静默工具仍会超过 8×80+60 的拆线窗口；需要“有在飞请求且最近有帧时
  放宽”或 busy 上报，另行评估。
- 8KiB/2KiB 是初始阈值，需按真实流量采样微调；若正常网络频繁进入合并，调高
  `_WS_COALESCE_HIGH_WATER_BYTES`。
