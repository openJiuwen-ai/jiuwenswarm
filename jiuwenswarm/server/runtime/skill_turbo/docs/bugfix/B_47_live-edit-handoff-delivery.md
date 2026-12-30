# 已交接 Live 编辑的演示文稿发送后仍无法完成待办

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_47 |
| 日期 | 2026-12-30 |
| 关联规约 | [S_14](../specs/S_14_task-execution-contract.md)、[[S_07]]、[[S_11]]、[[S_13]] |

## 复现与根因

复用已成功的 prep 和 outline 后，generate 发现已有文稿，转标准编辑并停止 export。
原生工具保存新版本，发送成功。此时外层三次提交最后一个待办仍收到 TASK_INCOMPLETE，
随后取消待办。该契约有两条成功记录，不能套用空契约放行条件。原先段入口仅传递异常文本，
引擎无法确认替代流程是否保存、发送了交接目标。

## 修复与边界

沿用异常产物、批次 stopped_result、隔离契约和发送回执。仅已确认绑定的 PPT 制作交接可接管
剩余的 generate 与 export。保存时记录新修订的交付路径、交付哈希与保存标识。确认投递时
保留发送前捕获的版本标识，防止旧回执补记误放行。工作副本和交付副本可能不同。
保留历史 Turbo 成功记录与失败诊断。缺少结构化目标的旧技能保持原判定。

## 回归

test_execution_contract_requests.py 经 SDK 队列走失败批次、标准保存、真实发送 owner、
普通与 Flash 待办及 skill_complete。test_execution_contract.py 覆盖复用历史段、
错文档、旧版、未同步、错路径、文件变化、跨任务、先发后存、修复请求和普通降级。
技能侧 test_document_lifecycle.py 核对绑定、切换失败和公开批次的交接目标。
