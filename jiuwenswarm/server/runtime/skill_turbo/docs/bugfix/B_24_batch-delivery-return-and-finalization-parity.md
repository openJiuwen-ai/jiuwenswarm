# 批次完成交付后仍将过程诊断交回模型，且规范化状态阻断摘要收尾

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-03 |
| 范围 | skill_turbo_tools.py、Harness flash_delivery_summary_rail.py、test_batch_finish_parity.py |
| 关联 spec | S_12_model-disclosure-and-delivery.md |
| 测试基线 | 修改前新增场景6失败、9通过；修复后定向97通过；扩展1119通过 |

## 现象与根因

OfficeAce约01:42乡村振兴PPT任务首次交付已返回task_complete=true、delivery_confirmed=true和业务ok，外层仍读取现场、修页并再次发送。完整任务约13分04秒；此前full约6分44秒。两次Turbo调用分别约5分45秒、5分53秒，额外耗时主要位于批次返回之后。本记录不将页面质量问题归为本修复范围。

批次原始回包约53804字节，full约967字节。批次将逐段历史、重复事实和长诊断直接送入模型上下文，缺少full同源的集中收尾展示。另有统一规范化将status=ok保存为biz_status=ok、将工具status置为success，而摘要确认和Flash完成门仍只检查status=ok。B_23移除字段大小限制继续有效，本修复不修改该决策。

## 修复决策与边界

- 复用既有display模型渲染通道。只有原始任务明确完成、业务ok、可信新增发送及无当前任务余段时，生成交付owner产物摘要、真实质量字段/错误数量，以及full现有的交付/后续待办提示。原始results/facts/provenance/ledger/恢复和错误字段完整保留。
- 摘要确认和Flash完成门同时支持规范化前status及规范化后biz_status，继续检查success、真实交付、当前调用关联和剩余工作。不将执行partial升级；delivery_status=partial仍如实可见。
- Flash的已有提示范围转换同时处理display，写回实际ToolMessage时保持简洁视图，避免重新序列化完整原始回包。没有其他待办时也不改变finish_request和steering条件；其他文本工作与待办可继续。
- 不改入口、声明、批次规划、段节点、台账、暂停/恢复、force、发送去重、配置或Relay消费者。未直接拿full回包覆盖批次对象，避免丢失原有控制字段。

## 回归证据与适用范围

Windows、仓库.venv，模型和传输为现有替身；真实SDK工具队列、PlanNode执行、结果规范化、事件rail、模型消息和待办文件使用实际实现。本次前备份为`.scratch/batch-finish-parity-before-20261203/`，其中保留已有未提交工作，候选按该备份比较。

负向对照`.scratch/batch-finish-parity-red.log`：6 failed、9 passed。两种质量的真实批次队列不能取得预期display/摘要，四种真实模型循环场景暴露原始长诊断或无法按原finish条件结束。修复首轮因新增json使用漏导入而失败，见`.scratch/batch-finish-parity-targeted.log`；补齐导入后四份直接相关文件 **97 passed in 16.10s**，见`.scratch/batch-finish-parity-targeted-v2.log`。未将该中间错误作为原问题的负向证据。

新增测试覆盖真实批次三段各执行一次、发送一次、长事实与verified保持、规范化后业务ok、实际ToolMessage简洁且保留partial、完整交付摘要仅发送一次、真实todo.json完成；真实模型调用记录验证无force请求或有其他工作时正常继续，只有原有条件全部满足才结束，不展开长诊断和中间续接提示。负向覆盖执行partial/failed、历史跳过、未确认发送、余段及审阅边界，并验证错误业务状态和错误外层调用ID不能通过摘要确认。

扩展回归命令：`.venv/Scripts/python.exe -u -m pytest tests/unit_tests/server/runtime/skill_turbo/ tests/unit_tests/agentserver/test_skill_turbo_tools.py tests/unit_tests/agentserver/test_skill_turbo_hitl_resume_react.py tests/unit_tests/agentserver/test_skill_turbo_hitl_tie_rewrite_repro.py tests/unit_tests/agentserver/test_skill_turbo_interrupt_recovery.py tests/unit_tests/agentserver/test_skill_turbo_resume_usage.py tests/unit_tests/agentserver/rails/test_tool_result_normalize_rail.py -o addopts="--asyncio-mode=auto" -o log_cli=false --tb=short --show-capture=no -q`。

`.scratch/batch-finish-parity-regression.log`为 **1119 passed in 117.84s**，无失败或跳过，包含上述定向范围与新增业务状态负向场景，不累加统计。覆盖整个SkillTurbo模块、旧工具入口、HITL/暂停/恢复、结果规范化，以及Flash原有混合审批、多交付和其他工作继续执行场景。既有Alembic导入logging error与pytest实际结果分开记录。

离线回放实际01:42日志事件599：按其原始业务状态、发送owner、回执及交付摘要进入修改后的包装与真实规范化/模型渲染函数，工具模型正文由 **53804字节变为920字节**；独立比较results、facts、facts_provenance、ledger、warnings、remaining_steps和resume_remaining，与原始回包一致，partial保持可见。日志`.scratch/batch-finish-parity-historical-replay.log`。这是返回处理回放，不代表重跑网页、PPT生成或真实模型；交付摘要仍沿原有流式及历史路径处理，不能把工具正文缩减量当作整个上下文缩减量。

未进行独立代码评审，未执行真实模型/OfficeAce产品端到端验收，不声称模型未来每次动作完全相同；本次证明返回和收尾机制及已有控制条件按方案运行。未重启服务、提交、推送或发布，未运行格式化和静态检查。


## 2026-12-04 上游增量整理

本记录前文为原工作区历史实施与测试证据。现将实际增量迁移到最新上游的独立工作树，原工作区保留；历史通过数不代表迁移候选已通过。

迁移时保留上游已有的 biz_status 判定，不重复引入旧实现；本次新增为完成结果的简洁 display、Flash 对 display 的保留及显式 success 检查。

本修复的迁移候选基于 upstream/dev-stable 425427edd，定向回归已通过。共同验证环境、负向对照与扩展回归结果统一记录在 [F_14 的上游增量整理节](../features/F_14_batch-initialization-cache.md#2026-12-04-上游增量整理)，避免复制不同步的候选证据。
