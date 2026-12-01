# 归一化后交付总结与 Flash 收尾的业务状态判断

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | bugfix / B_16 |
| 日期 | 2026-12-01 |
| 关联 | [[S_12]]；PR #11316 |

## 现象与根因

ToolResultNormalizeRail(priority=82) 在交付总结 rail(priority=79) 前执行，默认将段/批次
结果的 status=ok 保留为 biz_status=ok，并把顶层 status 归一为 success。总结匹配和 Flash
can_finish 仍直接要求 status=ok，导致真实成功交付被拒绝。deep 在取出 pending 后匹配失败，
总结被清空；Flash 同时跳过总结、交付历史和自动收尾。

## 修复口径

仅修改 pending_summary_matches_result 与 FlashDeliverySummaryRail.after_tool_call：
优先读取 biz_status，缺省时回退 status，业务状态仍须为 ok。保留 success、交付凭证、
调用归属和剩余工作检查，不将工具级 success 等同于业务完成。工具内部归一化前的排队判断不变。

## 验证

新增 deep 的真实 SDK 回调优先级测试，并扩展 Flash 总结、历史和收尾测试。覆盖 segment/batch、
归一化开启/关闭、ok/partial，以及 Flash 有无剩余工作。修复前 6 failed、18 passed；
失败均为归一化后的成功交付未发送总结。修复后相关 24 个组合均通过。

模型集成、Flash 总结、PPT 总结、段工具边界及工具结果归一化五组回归共 263 passed（37.43s）。
使用现有 Python 3.13.14 venv 与锁定 agent-core 228bd7da2 源码；模型与外部发送使用替身，
未进行真实模型或产品 UI 验收。日志位于本机临时目录
pr11316-fixes-0c18d2bdfbd341b6b35229b1c4581ce4/delivery-normalize-{red,green}.log。
