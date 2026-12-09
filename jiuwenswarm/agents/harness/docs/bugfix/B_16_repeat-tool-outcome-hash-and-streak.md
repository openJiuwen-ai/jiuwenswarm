# 工具结果无进展哈希丢失嵌套正文

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 日期 | 2026-12-03 |
| 关联 | [[S_08]] N11；agent-core 同构修复 `openjiuwen/harness/agent_ras/detectors/repeat_tool.py` |

## 现象

长期编辑类会话（PPT 表格/甘特图多轮"写入 → 回读校验"）在正常推进时被判定为
"连续 N 次无进展"，由全局断路器强制结束本轮。回读内容的全文哈希各不相同，但检测器
看到的 `result_hash` 恒定不变。

## 根因

两处机制叠加：

1. **outcome 哈希只取四个顶层键**。`_normalize_result` 只读 `content / output / error / status`；
   而 `invoke_tool` 代理返回 `{success, tool_name, result, status}`，原生 MCP 返回
   `{result: ...}`，正文都在 `result` / `data` 里。三处业务键为空，内容各异的结果全部
   归一为 `{content:"", output:"", error:"", status:"success"}`，哈希恒定。
2. **无进展计数跨步累计**（agent-core 检测器）。遇到其它工具/参数执行 `continue`，
   穿插的写操作不打断回读计数；叠加 HITL ask/resume 保留的历史，累计值可达阈值。

## 修复口径

- **本仓已实现**：`_normalize_result` 在业务视图（content / output / error）为空时追加完整
  载荷的 `stable_result_hash` 参与哈希（[[S_08]] N11）；`None` 与 `"none"` 占位按空处理，
  序列化失败 fail-open。已有业务文本的工具口径不变，只修正原本哈希恒定的场景。
- **配对 PR（agent-core）已实现**：`RecoveryExecutor.apply` 的 terminate 分支补 warning
  日志（检测器、工具、计数、文案），终止原因不再只经 stream 下发。纯观测，不改变判定。

## 后续项（本版本未发）

- **未实现**：agent-core `_get_no_progress_streak` 的跨步累计仍保留原有"跳过其它调用"语义。
  哈希修复后，现场"编辑 → 回读"已不再累计；但"反复回读同一页、内容不变，同时穿插修改
  其它页"仍可能跨步累计到阈值。计划下个版本按"其它调用需在自身调用线上有进展才打断"
  收敛，需另行评估对 ping-pong 与告警口径的影响。

## 验证

- 单测：`test_circuit_breaker_rail.py::test_outcome_hash_distinguishes_nested_payload` /
  `test_global_breaker_uses_nested_payload_progress`（嵌套正文变化不累计、相同正文按阈值拦截）。
- agent-core `TestOutcomeProgressMatrix` 覆盖：
  - 结果形态：四键正文 / 代理信封 / 原生 MCP `{result}` / 嵌套 `data` / 纯文本 / None。
  - 进展语义：内容变化 12 轮不熔断；内容相同第 10 轮熔断；阈值 9/10 边界。
  - 计数语义：permission-ask 伪记录与无进展旁路调用不打断；同轮并行调用折叠；
    窗口淘汰后 streak 归零。
  - HITL：恢复后内容变化不熔断、内容相同仍熔断；新用户轮次清空携带的 streak。
  - 兜底能力：ping-pong 交替空转仍 CRITICAL。
  - 大载荷（200KB）变化/相同分别放行与拦截；键序不影响哈希。
- 反向验证：把 `_normalize_result` 退回旧版后，"内容变化"用例触发
  `global_circuit_breaker` count=10，证明用例能捕获原缺陷。
- 回放：真实 31 次 `invoke_tool` 序列（含 HITL 恢复）最大 no_progress = 2，不再熔断；
  10 次连续相同回读仍在第 10 次熔断。

