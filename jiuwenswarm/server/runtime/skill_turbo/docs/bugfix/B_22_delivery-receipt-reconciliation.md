# 已发送文件的回执未被任务完成判定接收

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | bugfix / B_22 |
| 日期 | 2026-12-02 |
| 范围 | execution_contract.py、send_file_to_user.py、stream_event_rail.py 及相关行为测试 |
| 关联 | S_14_task-execution-contract.md；Harness S_21_pause-checkpoints-and-context-repair.md；B_20_delivery-and-finalization-error-boundaries.md |

## 现象与根因

文件传输成功且批次阶段全部成功，外层仍收到 task_complete=false、next_action=delivery，根待办不能完成。

本地行为测试确认三处断点：

1. 内层 StreamEventRail 在每次工具调用前，从 Turbo 隔离会话恢复原请求；原请求实际保存在外层主会话，内层因此绑定空的执行视图。发送工具得到的快照 source 为空、turn 为 None，未写入任务回执。
2. 即使另一个工具视图已将回执写入 execution_receipts，完成判定只看进入工具时的内存 receipts，未重读已提交账本。
3. 发送后记账异常只留下路径去重标记；下一次被判重复时直接返回，无法补记。旧路径还不能证明当前文件版本已经发送。

B_20 对已发送后的异常隔离仍有效，本记录补齐归属传递、账本读取和去重补记，不改写其历史验证结果。

## 修复决策

- 内层工具仅在父会话与当前会话的 card/session 身份一致时，从已绑定父会话恢复原请求，并向下一层继续传递该 owner。不同身份不借用。
- 发送前捕获需求、任务、文件指纹和执行视图；传输确认后只提交成功文件对应的快照，不在等待结束后重新推断归属或文件版本。
- 复用原会话去重表，值由路径标记改为已确认的发送快照。相同会话、需求、任务及文件版本命中去重时，使用原快照补记账，不重复发送；版本或归属改变时正常发送。
- task_progress 读取已提交 execution_receipts 后，继续按工作区、扩展名、task_id 和真实文件指纹校验。Turbo 阶段成功、修复请求等完成条件不放宽。
- 普通推送、OBS、分布式发送共享记账错误边界。记账失败保留实际成功和去重快照，工具提示可同版本重试补记。

持久账本结构、公开工具参数和既有 todo/skill_complete 判定入口不变；不根据模型的成功声明或发送提示补造证据。

## 回归证据与适用范围

候选基于 HEAD 903e1976a 的既有未提交工作区；本轮前文件备份位于 `.scratch/delivery-evidence-before/`，其他工作保留。
Windows、仓库 .venv、临时文件与 checkpointer；模型和传输为替身。SDK 工具队列、PlanNode、发送 owner、账本、完成门和 todo 文件写入使用真实实现。

有效负向对照：`.scratch/delivery-evidence-context-red.log` 中两个新增回归失败，分别证明独立工具视图写入后仍不能完成，以及真实三段批次发送成功后仍要求 delivery。
仅补账本读取后，`.scratch/delivery-evidence-targeted-v2.log` 为 59 passed、1 failed；批次回归仍失败。诊断日志 `.scratch/delivery-evidence-batch-debug.log` 确认发送快照无原请求归属，不能将独立视图修复误认为整个链路修复。

完整修复后，四个直接相关测试文件 **60 passed in 38.54s**，见 `.scratch/delivery-evidence-targeted-v3.log`。
其中真实 SDK 队列回归独立检查三段只执行一次、文件只发送一次、task_complete=true、next_action 为空、根 todo.json 状态为 completed。
其他回归覆盖记账失败重试补记且不重发、独立工具和新会话对象恢复、同路径改版重发、错误会话/不同根任务不互认、发送失败不能完成，以及 OBS/分布式部分成功范围。

相关模块及消费方扩展回归 **1136 passed in 180.24s**，见 `.scratch/delivery-evidence-regression.log`，无失败或跳过，包含上述 60 项，不累加为独立用例总数。
范围为 skill_turbo 单元测试全目录、三份 test_send_file_*、test_skill_turbo_tools、test_skill_complete_veto、四份 test_stream_event_rail_*、三份 SkillTurbo HITL/interrupt 回归，以及 test_tool_result_normalize_rail。

收尾核对新增记账中断回归，`.scratch/delivery-evidence-cancel-red.log` 为 1 failed、1 passed：asyncio.CancelledError 已透传，AbortError 被普通推送外层 Exception 分支改写为提交失败。补齐该分支的 AbortError 透传，保留已确认快照；两种中断后都可同版本补记且不重发。最终五份受影响发送/契约测试 **67 passed in 17.00s**，见 `.scratch/delivery-evidence-final-verification.log`，覆盖修改后的中断分支与 SDK 批次闭环。扩展回归所验证的其他代码未再修改；67 项与前述范围重叠，不累加统计。

统一命令为 `.venv/Scripts/python.exe -u -m pytest <上述测试路径> -o addopts="--asyncio-mode=auto" -o log_cli=false --tb=short --show-capture=no -q`，输出重定向至上述 .scratch 日志。依赖为本机 .venv 安装的 openJiuwen（direct_url.json 记录 Git commit 2e2b6c7b64111e9b9c1ea8a264569a5c55aa8c74），未修改依赖。

## 资料同步与限制

S_14 保存当前回执契约，Harness S_21 登记内层父会话恢复接缝。未增加新的调度、重试循环、配置或持久存储。
未做真实模型或 OfficeAce 产品端到端验收；未重启服务、提交或推送。进程内去重快照不是跨重启传输日志，不据此补写历史会话的缺失证据。
本地测试的服务启动导入阶段存在 Alembic logging error 输出，测试实际结论以 pytest 汇总为准。


## 2026-12-04 上游增量整理

本记录前文为原工作区历史实施与测试证据。现将实际增量迁移到最新上游的独立工作树，原工作区保留；历史通过数不代表迁移候选已通过。

本修复的迁移候选基于 upstream/dev-stable 425427edd，定向回归已通过。共同验证环境、负向对照与扩展回归结果统一记录在 [F_14 的上游增量整理节](../features/F_14_batch-initialization-cache.md#2026-12-04-上游增量整理)，避免复制不同步的候选证据。
