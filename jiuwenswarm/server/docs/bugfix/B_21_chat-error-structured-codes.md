# chat.error 缺失或过早兜底导致具体错误分类丢失

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-21 |
| 严重程度 | 中：错误事件分类及认证错误兼容 |
| 范围 | server handlers、stream_utils、agent_adapter、skill_turbo；gateway cron 投递出口 |
| 关联 spec | [S_03](../specs/S_03_runtime-agent-management.md#chaterror-结构化错误) |
| 测试基线 | PR 涉及的 13 个测试文件：572 passed / 1 failed（缺少 agent-core runtime_resource）；重试 rail 34 passed |
| 关联问题 | GitCode #8716 / PR !12954 |

## 现象与根因

不同执行出口会丢失上游结构化码，或者把无 error 键的整个 payload 字符串化。
显式写入 internal_error 又会短路词法分类，导致图片审核、请求过大等具体错误退化。
通用兜底无条件补码会覆盖裸 401 的下游认证分类。COMMAND_GOAL 的 unary 未处理及异常
出口只返回 error，而对应流式出口已有稳定 code。

## 决策

统一构造器负责提取异常链、结构化字段、兼容 guard 类型及词法分类；通用 internal_error
放在最后一层 default_code，并通过同源错误文本保留裸 401。业务已知拒绝原因仍在生产者
显式赋码。unary COMMAND_GOAL 补齐两个稳定码，保留 RPC 返回形状。
完整码表与消费边界维护在 S_03，harness 侧关联 [B_33](../../../agents/harness/docs/bugfix/B_33_chat-error-producer-codes.md)。

## 拒绝的方案

- 所有失败都显式 internal_error：会屏蔽更具体的分型，并破坏裸 401 兼容。
- 为 unary 复用完整 chat.error 帧：会改变现有 RPC payload 形状。
- 直接改写框架异常 code：会破坏框架数值状态码，harness 保留原异常契约。

## 验证

回归入口包括 `test_stream_utils_error_code.py`、`test_goal_runtime_adapter.py`、
`test_error_terminal_outbound_guard.py`、`test_interface_deep_stream_outbound.py`，
分别检查 legacy 映射、401、词法优先级、unary 错误与终态流。
Windows Python 3.13 项目 `.venv` 下，PR 涉及的 13 个测试文件执行结果为 572 passed / 1 failed；
失败用例 `test_parent_evicts_uncertain_child_without_waiting_for_idle_ttl` 由于本地 agent-core
缺少 `openjiuwen.core.foundation.runtime_resource`，在未改动的基线清理方法上也同样失败。
该基线对照仅替换原版 cleanup / eviction 方法，不等价于完整基线测试。
新增 unary 两个用例在旧 process_message 方法下精确失败、修复后通过；重试 rail 另有 34 passed。

## 已知遗留

RelayClaw 逐码消费映射未在本仓验证；定向回归不替代全仓 CI。
