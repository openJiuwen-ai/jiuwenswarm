# PR3 CodeCheck 与段修复请求结果写入

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | bugfix / B_19 |
| 日期 | 2026-12-01 |
| 关联 | PR #11453、[[S_14]] |

## 现象与根因

CodeCheck 未解决问题导出共 19 条，涉及 execution_contract.py、batch.py、
skill_turbo_tools.py、segment_execution.py 与 StreamEventRail：

| 规则 | 数量 | 修复口径 |
|---|---:|---|
| G.TYP.08 | 1 | 使用 isinstance 验证布尔值，仍拒绝整数和字符串 |
| G.FMT.03 | 1 | 嵌套函数前补充空行 |
| G.FMT.02 | 4 | 拆开超长表达式 |
| G.CTL.03 | 6 | 按字段、身份和调用场景分组校验，保留短路边界 |
| G.CLS.11 | 1 | 使用段门面已有的显式结果状态 |
| G.EXP.04 | 2 | 将复杂推导式改为普通循环或已有列表的追加 |
| G.FNM.02 | 4 | 交付文件校验函数显式接收当前策略，消除对循环变量的闭包捕获 |

其中段门面的 repair_request 分支仍写入 turbo._segment_result，但 run_segment_stream
已接收 env、executor、state，不存在 turbo 变量。真实节点返回已声明阶段的 repair_stage 时，
会在结果收口抛出 NameError，无法将修复请求交给外层。

## 修复边界

使用现有 state.result 保存 repair_request，不增加结果接口或新的状态 owner。
其余修改仅整理校验与表达式，保持阶段权限、批次默认选择、HITL 恢复和任务完成规则。
非法模型契约仍由 prepare_contract 返回 execution_contract_parse_failed，异常原因保留
execution_contract_invalid；不改动既有错误归一语义。

## 验证证据

- 新增真实段执行回归，修复前在 repair_request 分支复现 NameError；修复后检查阶段、模式与 issues 原样返回。
- 新增 18 个非法契约场景及两个合法布尔值场景，检查拒绝发生在业务执行及契约写入之前。
- SkillTurbo 模块、Flash 发现、工具面与 HITL 回归：1169 项通过。
- 文件发送、普通/Flash 待办、技能生命周期与事件流消费方回归：338 项通过。
- PPT 原生注册门禁、标准准备接续、四阶段批次交付和 review 断点回归：7 项通过。
- 测试使用仓库现有 Python 3.13 环境与 uv.lock 对应的 agent-core 源码，开启 UTF-8 模式；
  模型、网络发送等外部边界使用既有测试替身。
- 远端 CodeCheck 结果以推送后流水线为准，未将本地行为测试等同于远端扫描通过。
