# 批次错误详情向外层模型透传

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_28 |
| 日期 | 2026-12-08 |
| 关联规约 | S_13_batch-execution-and-resume.md；S_12_model-disclosure-and-delivery.md |

## 现象与根因

OfficeAce 的 PPT 自动批次已完成 prep、outline、generate，在 export 失败。
原始批次记录保留 stopped_result.error，但顶层只有 success=false/status=failed，
通用工具归一化没有批次专属的嵌套错误解析，模型仅收到 tool failed without details。
后续 prep 重试被 completed_artifacts_invalid_repair_or_force 阻塞时，同样丢失错误详情。

原始记录中的 next_action 仍指向 export，但失败展示只剩通用错误文本，
主助手无法从该模型消息核对已完成阶段与实际待继续工作。

## 修复范围

- batch.py 在停止段返回时，将非空 error 同步到批次顶层，完整 stopped_result 保留。
- skill_turbo_tools._wrap_segment_result 在未完成提前返回之前，为携带错误的失败批次
  生成简短 JSON display，包含原始业务状态、错误、停止阶段、逐段状态、交付确认与接续字段。
- 已有 display 优先，不覆盖 execution_scope_violation 等专属接续说明。
  无错误详情时沿用既有通用错误展示，不从任意 facts、诊断或历史结果中猜测原因。
- 原始 facts、artifacts、results、skipped、ledger 与恢复字段不变，输入结果仍通过深拷贝保护。

本修复沿用 B_24 的 display 通道，B_27 的成功交付收尾仍有效；仅新增失败批次的展示。
不修改通用归一化、模型提示、文件读取预算、PPT 节点、重复执行校验、force、
台账、发送、暂停恢复或服务配置；不改变模型执行权限或强制决定下一次调用。

## 验证

修复前定向负向对照：8 failed、1 passed，失败分别暴露顶层 error 缺失、
SDK 工具队列实际 ToolMessage 的通用错误，以及 blocked 返回的接续字段不可见。
记录：本地 .scratch/batch-error-detail-red.log。

新增测试通过真实 PlanNode、公开 skill_acceleration_exec、SDK 工具队列和
ToolResultNormalizeRail 核对自动/显式批次的模型消息；模型调用使用可控替身。
已有临时产物删除用例覆盖真实 completed_artifacts_invalid_repair_or_force 阻塞，
另验证失败 display 不展开长事实、保留原始数据与既有专属 display。

修复后两份直接相关测试文件：109 passed（25.68 秒），记录在
.scratch/batch-error-detail-targeted.log。
随后将 FlashDeliverySummaryRail 加入失败批次的真实队列验证，并运行相关消费者回归：
批次收尾、公开工具边界、full 标准交接、Flash 交付、原始需求契约及工具结果归一化，
257 passed（24.79 秒），无失败或跳过，记录在 .scratch/batch-error-detail-regression.log。
这些测试组有重叠，不合计为独立用例数。

环境为 Windows、仓库现有 .venv；测试日志通过临时进程环境变量独立写入临时目录，
不修改服务配置或安装依赖。命令使用 pytest -o addopts="--asyncio-mode=auto"
-o log_cli=false --tb=short --show-capture=no -q。
未运行格式化、静态检查或真实 OfficeAce PPT 任务，未重启服务，未提交代码。
