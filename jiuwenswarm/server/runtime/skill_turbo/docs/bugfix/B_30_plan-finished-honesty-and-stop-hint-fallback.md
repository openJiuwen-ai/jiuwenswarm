# plan.finished(failed) 被工具层丢弃导致引擎可见失败虚报成功 + NEUTRAL 提示堵死回退

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_30 / plan-finished-honesty-and-stop-hint-fallback |
| 关联模块 | `jiuwenswarm/server/runtime/skill_turbo/skill_turbo_tools.py`（skill_acceleration_exec 主循环 + `_SKILL_TURBO_STOP_HINT_NEUTRAL` + `_wrap_skill_turbo_result`） |
| 归档日期 | 2026-12-13 |
| 关联 spec | S_07（不变量 16 修订、新增不变量 19） |
| 外部材料 | 云端评测场景 S07-L（2026-11-30 构建）：`S07-L.json` off 362318/362334/362337；同源现象另见于 26.11.4 移动端问题单（`finish_request` schema 拒收首次调用） |
| 发现渠道 | PPT 交付物问题单专家团交叉定位（2026-12-13）；同事分析结论（chenfeng 缺陷 1/2/3 框架，触发点经日志复核修正） |

## 复现场景

评测场景 S07-L：4 份年报 PDF 经 parse-docs 解析**成功**产出 2285KB 的 doc_raw.md；技能侧 Stage3 校验整读该文件撞 read_file 256KB 上限，技能节点把失败降级为 `status="warning"` 的节点事件（`文档解析未完成：doc_raw.md 为空或不存在`）后**正常返回**——不发 chat.error、不抛异常。executor 视计划正常结束，工具主循环走到默认成功分支：

```python
completed = await finish_call({"success": True, "status": "ok", "result": "任务已完成", ...}, full_policy)
return _wrap_skill_turbo_result(completed, artifact_holder=...)
```

产物摘要无 p10 骨架 → 追加 NEUTRAL 提示，最终返回 `{'success': True, 'result': '任务已完成\n\n[SYSTEM] …不要再次调用 skill_acceleration_exec 或 skill_tool。也不要调用 send_file_to_user…'}`——**流水线在 3/13 阶段已终止却自称"任务已完成"**，且提示同时禁止 skill_acceleration_exec 重试与 skill_tool 回退，模型无任何补救通道，0 产物，rubric 期望 1 命中 0。

## 根因

两层叠加，均属引擎侧（jiuwenswarm）契约缺口：

1. **引擎可见失败信号在工具层被无条件丢弃**：`_SKILL_TURBO_SKIP_EVENT_TYPES` 含 `plan.finished`，主循环与段循环都在 SKIP 判定后 `continue`。executor 的失败收口分两型：(a) 节点 chat.error → `plan_failed=True`，以及 generic Exception / TimeoutError 分支，均以 `plan.finished(status="failed", error=…)` + complete 结束；(b) E5/E6 规划代码校验/加载失败只发 `chat.error` + complete、**无 plan.finished**（[[S_01]] E1-E13 退出路径表）。两型均**不向上抛**（FallbackContractError 路径例外，它 raise → `SkillTurboNotHandled` → 本就 success=false）。工具层拿不到引擎可见失败信号，只能默认成功。
2. **NEUTRAL 提示自相矛盾**：success 且交付未确认时追加的提示同时禁止"再次调用 skill_acceleration_exec / skill_tool"，与 S_07 不变量 16"留给 LLM 自主降级"的设计意图冲突——模型被告知任务已完成，又被剥夺全部补救手段。

## 修复口径

1. **主循环消费失败终态**：在 SKIP 丢弃前读取 `plan.finished(status=="failed")` 与 `error`；E5/E6 无 plan.finished 时以 `chat.error` 作为等价失败信号（chat.error 照常转发前端，plan.finished 仍不转发）。收口顺序固定为：**blocked `standard_handoff` → P10 明确交付失败 → 已确认交付守卫 → 通用失败收口 → 成功分支**——blocked 交接必须原样带回 `standard_handoff`/`display`（[[B_25]]）；P10 失败文案比通用错误具体，优先；已确认交付（P10 骨架或 `send_file_status=sent`）时失败信号不得反向宣称"未交付"（否则触发 skill_tool 回退重复投递）；确认未交付时失败结果同样走 `finish_call` 核对剩余工作并携带 `next_action`。error 携带失败原因 + "可按失败阶段重试，或回退 skill_tool"，产物摘要由 `_wrap_skill_turbo_result` 失败分支照常附带。契约步不被标 completed（失败结果无 `status=ok` 的 accelerator 条目）。
2. **NEUTRAL 提示放开回退**：保留"如实告知未交付、不要宣称已发送、不要重跑同一加速流水线"，移除对 skill_tool 回退与用户显式重试的禁止；中英两份同步修改。
3. **不做的事**（避免反模式）：
   - 不把"无 p10 骨架"一律翻成 success=false——NEUTRAL 分支同样覆盖合法无交付确认的非 PPT 流程，全局翻转超出本单证据面；
   - 不改 `finish_call` 的无条件 ok 记账——契约进度语义归 [[S_14]]，本单只保证失败不进该路径。

## 技能侧协同项（不在本仓，转 pptx-craft-turbo 技能仓）

触发点本身在技能侧：`turbo_codes/ppt/document_parse.py` 经 `PptCommon.read_file`（`ppt_common.py:492`）把"256KB 超限拒读"与"文件缺失"同分支处理（`{label} 为空或不存在: {path}`），且节点以 `status="warning"` 正常返回、不发失败信号。技能侧需：①区分超限与缺失（分段读/先验大小）；②终局性失败以引擎可见信号上报（chat.error 或 FallbackContractError）。修复前，本仓修复保证"失败被如实报告 + 回退通道开放"，但 Stage3 警告型终止在引擎侧仍不可见（遗留见下）。

## 遗留

- **段/批次路径同构点**：`skill_turbo_tools.py` 段循环（`run_accelerator_stream` / `run_batch_stream` 消费处）同样丢弃 plan.finished(failed)；其结果契约走 `segment_result()`（[[S_11]]/[[S_13]]，近期 B_23/B_24 刚做过 parity），未纳入本单。
- **finish_request schema 拒收**（同事缺陷 3）：外层模型幻觉携带 `finish_request` 时被 pydantic 6ms 拒回，浪费一轮工具调用。接受并忽略会掩盖参数漂移，暂保持 fail-closed；如需优化应在工具卡 schema 显式登记该参数并标记废弃。
- **技能侧 Stage3 校验**：见上文协同项，转技能侧仓处理。

## 验证

- 复现原故障的用例（先红后绿）：`tests/unit_tests/server/runtime/skill_turbo/test_plan_finished_honesty.py`——`test_plan_finished_failed_forces_tool_failure`（修复前：success=True；修复后：success=False + error 携带原因）、`test_chat_error_early_exit_forces_tool_failure`（E5/E6 只发 chat.error 时同样 success=False）、`test_neutral_stop_hint_permits_skill_tool_fallback`（中英两侧都不得含全禁文案，且保留回退指引）。
- 收口优先级用例：`test_blocked_handoff_preserved_over_failure_signal`（blocked 交接优先，保留 `standard_handoff`/`display`）、`test_confirmed_delivery_wins_over_failure_signal`（`send_file_status=sent` 时不翻转失败）、`test_p10_skeleton_delivery_wins_over_failure_signal`（P10 骨架分支守卫）、`test_chat_error_with_sent_delivery_wins_over_failure`（chat.error 早退 + 已发送组合守卫）、`test_failure_closure_goes_through_finish_call`（失败结果仍走 `finish_call` 核对剩余工作）。
- 回归：`tests/unit_tests/server/runtime/skill_turbo/test_entry_gates_and_honesty.py` 收尾诚实性用例、`tests/unit_tests/agentserver/test_skill_turbo_tools.py` 历史工具面用例全部通过。
