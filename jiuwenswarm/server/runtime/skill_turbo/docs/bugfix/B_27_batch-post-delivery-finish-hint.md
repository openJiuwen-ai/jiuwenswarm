# 批次 PPT 完成交付后的提示收尾

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_27 |
| 日期 | 2026-12-04 |
| 关联规约 | S_12_model-disclosure-and-delivery.md |
| 比较基线 | PR #11746，4339b10f724f316f23bd0e0a3bcabf46f6e50f4f |

## 现象与范围

12月4日10:19 full与10:20自动批次任务，到首次发送相差约9秒，整轮相差约80秒。
批次首次发送后主控继续读取、检查PPT，写脚本替换占位符和页码，并通过invoke_tool重新发送。
full也读取了产物，但披露问题后结束。该差异发生在外层收尾，不是批次独有的正式质量检查节点。

本轮仅落实用户确认的提示方案：只调整已完成批次的结果展示和收尾提示，参考full的任务结束表达，
仍由模型自行结束。不实施此前讨论的程序强制收尾方案，不扩大为生成质量或保存策略修复。
现有B_24的精简回包、证据关联和历史记录规则继续有效；本记录只细化完成batch的提示。

## 实现

在skill_turbo_tools.py增加中英文batch完成提示，仅在_wrap_segment_result已确认task_complete、
业务ok、真实新增交付，并且没有后续待办时选择。自动批次和显式accelerators共用该分支。
提示要求从已有记录收尾，不重新读取PPT/大纲、检查、编写补修脚本或直接/间接重新发送；
partial、密度告警和失败页不得描述为全部通过。当前关联待办仍按原规则标记。

系统总结排队、发送、调用关联、原始facts/results/provenance/ledger/错误及恢复字段均不变。
有其他待办时继续沿用原提示；失败、历史交付、审阅/修复接续及未完成分支不使用新提示。
full、单段、Flash rail、finish_request与request_force_finish均不改动。
不拦截模型工具调用，未新增工具、参数、配置或第二套完成判定。

## 行为验证与边界

test_batch_finish_parity.py从实际公开工具和SDK队列进入，覆盖auto_batch=true、显式accelerators，
核对规范化后的模型ToolMessage、一次系统总结、一次真实发送边界、待办收口及原始诊断保留。
实际Flash模型消息测试覆盖中英文、finish_request true/false及其他待办：最终提示不被通用继续提示覆盖，
原先的模型调用次数、强制收尾条件和其他任务接续保持不变。另验证普通单段保留既有提示。

原虚拟环境agent-core缺少auto_harness模块，首次测试收集失败，不作为产品失败证据。
按uv.lock固定agent-core f8fa8655525b4e034badf23ee69b8f93c8608116源码，仅以PYTHONPATH绑定隔离依赖，
不安装/改写虚拟环境或锁文件。修复前同一测试8 failed、20 passed，失败均为最终提示缺少新收尾要求。
定向回归111 passed（19.45秒），包含PPT总结、Flash和公开工具原有测试。
扩展回归1226 passed（76.51秒），覆盖整个skill_turbo模块、公开工具与结果规范化，含full交接回归，
无失败或跳过。本地运行分支同步本次代码和测试后，使用其既有依赖定向回归111 passed（20.93秒）。
日志位于本地运行仓.scratch/batch-finish-hint-{red-locked,targeted,regression,local}.log。
未运行格式化、静态检查或远端CodeCheck；CI结果以推送后的流水线为准。

模型回复为可控替身，因此这些测试证明参数、最终可见提示、事件和既有停止行为，
不能证明真实模型一定停止或承诺减少固定秒数。未运行真实OfficeAce生成任务；未重启服务。
