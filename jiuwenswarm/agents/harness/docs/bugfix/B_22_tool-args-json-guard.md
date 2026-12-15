# 工具参数垃圾键 / 非法 JSON 分发前无校验，畸形重试螺旋拖死 PPT 任务

## 元信息

| 项 | 值 |
| --- | --- |
| 日期 | 2026-12-12 |
| 严重程度 | 高（PPT/officeclaw 场景任务失败；通用面——任何嵌套参数工具暴露同一缺口） |
| 范围 | `agents/harness/common/rails/tool_args_guard_rail.py`（新增）、`rails/progressive_tool_rail.py`（指纹口径）、`server/runtime/agent_adapter/interface_deep.py` 与 `interface_flash.py`（装配）、`resources/config.yaml`（模板登记） |
| 测试基线 | `tests/unit_tests/agents/harness/common/rails/` + flash 装配测试 349 passed（守卫 14 项），2026-12-14 |
| 关联 spec | S_10（输入侧守卫）、S_08（失败指纹口径） |
| 现场依据 | BUG20261204430899 复测日志 `officeace-logs-2026-12-11T02-40-05-235Z`（flash/kimi-k3，83 次工具调用） |

## 问题描述

2026-12-11 复测中（flash / kimi-k3，25 页 PPT 生成任务）：模型连续 15 次产出带垃圾键的 `apply_ops` 参数（合法 JSON 语法，但 `target` 的键是拼接的 JSON 片段 `'el": "e_9"}, '`、值是 `'}, {'`），服务端以 `PPTX_REPEATED_INVALID_OP_FIELDS` 逐笔拒绝；模型每次仅更换 requestId 重试同一形态，运行时无任何拦截；叠加 `skill_acceleration_exec` 在技能 `enable_turbo=false` 下被无视"不要重试"指令空转 17 次。任务 19.5 分钟后以 `error_class:"tool"` 终止，PPT 未交付。同时任务状态事件把实际已完成的"阶段2 大纲生成"上报为 `status:"skipped"`（该发射器位于 EXTENSION_DIRS 外部扩展包，另行定位，不在本修复内）。

## 根因

1. **分发路径无参数校验**：`tool_call.arguments` 从模型流到工具执行全程原样透传（agent-core 纯拼接累加 + jiuwenswarm `stream_parse.py` 透传），`fix_json_arguments` 三层修复链已存在但只在事件投影（stream_event_rail `_ensure_json_arguments`）与 ACP 投影被调用，**工具分发改写路径没接**——畸形参数直达下游。
2. **快停指纹被重试标记击败**：`ProgressiveToolRail._failure_loop_key` 的"同参数"指纹包含 `requestId`/`clientRef` 等易变键（不可解析时直接用原始串），模型换 id 重试即换指纹，9 次同形态复错零拦截。
4. **根因在模型输出（不在本仓）**：畸形参数在 agent-core `OpenAIModelClient` 输出边界即已存在（分片纯拼接 + flash 链路逐层排除已证，见单据《证据_畸形apply_ops参数定位》），是 kimi-k3 函数调用生成缺陷；本修复是运行时韧性面，不改变该结论。

## 决策

新增 `ToolArgsGuardRail`（priority=88：配额 95 / 权限 90 之后、事件流 80 之前，`mark_skipped` 否决）。**守卫只读不写工具参数**——权限判定与执行看到同一份参数：

1. **参数无法解析为 JSON**（截断、缺值等）→ 直接否决（`TOOL_ARGS_INVALID_JSON`）并要求模型重新生成完整参数；**不做任何自动修复**——修复会把截断内容补全后写入，且让权限判定与执行看到不同参数。
2. **语法合法的参数**（含 object / 数组 / 字符串 / null）→ 放行；不做键形状判定（`{"labels": {"{{title}}": ...}}` 这类动态键是合法的）。按形态指纹（解析成功走规范化 JSON，掩掉 `requestId`/`clientRef`/`call_goal` 的字符串与数值取值后 SHA256）登记待观察调用。
3. **下游失败信号驱动快停**：`after_tool_call` 用 `_unwrap_tool_failure`（与失败快停同一判定）观察结果——失败累计、同形态成功即清除；同形态失败累计达 `threshold` 后，后续同形态调用在分发前否决（`TOOL_ARGS_REPEATED_FAILURE`）。
4. **拒绝文案稳定**（不含次数）：失败快停按错误全文判等，递增文案会重置其计数；次数只进日志。
5. 入口先看 `was_skipped(ctx)`：上游 rail 已否决的调用保留原结果，不覆盖拒绝原因；本守卫/上游的合成否决结果不计入下游失败。
6. 会话标识取 SDK Session 的 `get_session_id()`（旧形态回退属性），计数与待观察表按会话隔离；resume 重放同一 `tool_call.id` 不重复登记。
7. 配置 `execution_guard.tool_args_guard`：`enabled` 默认 true（接受字符串布尔）、`threshold` 默认 1（语义：同形态失败累计达到该次数后，后续同形态调用直接否决）；守卫内部异常一律 fail-open 放行。

检视补强（PR !12264）：flash 白名单对等挂载（`_FLASH_RAIL_KEEP`，事故为 flash 链路）；`execution_guard.tool_args_guard` 登记 `resources/config.yaml` 模板（未登记时 deep-merge 会丢弃用户 override）；否决结果为 `ToolOutput(success=False)`（plain dict 会被框架按成功上报）。

配套：`_failure_loop_key` 指纹剔除易变键（dict 删键、不可解析串掩值）——重试仅换 requestId 时仍计同参失败。

## 拒绝的方案

- **在 agent-core `ToolCall._normalize_inbound`（c1d21e32a）加字符串校验修复**：影响所有构造路径（含 interrupt/resume 非字符串载体豁免语义），跨仓联动成本高；jiuwenswarm rail 层先落，上游挂点留作后续。
- **保留自动修复（`fix_json_arguments`）**：json_repair 会把截断/缺值内容"补全"后写入（实测写入空串/残缺正文并返回成功），且权限判定先于守卫执行，修复后参数与审批所见不一致；改为不可解析即否决、要求模型重新生成。
- **按键形状判定合法 JSON 的损坏**：动态键（`{{title}}` 等）会被误拒；改为下游失败信号计数、成功清除。
- **把 turbo 关闭拒绝改判为硬失败**：会让 agent_ras `hard_failure_total`（20）把 17 次配置性拒绝算进熔断额度，反而提前终止任务——12-11 现场它们未被计失败恰好保住了任务。
- **全局不注册 `skill_acceleration_exec`**：注册面与技能启停时序耦合（技能可后装），本轮不做。

## 验证

`tests/unit_tests/agents/harness/common/rails/test_tool_args_guard_rail.py`（14 项）：合法放行 / 非 object 合法 JSON 放行 / `{a: 1}` 修复改写并双写 `inputs.tool_args` / 现场指纹串首笔放行 + 第二笔（仅换 requestId）拒绝且否决结果为 `ToolOutput(success=False)` / resume 同 call id 重放不重复计数 / 其它形态不误拒 / 非 str 载体不触碰 / 配置关闭 no-op / 形态指纹掩易变键（含数值型 requestId）/ 失败指纹剔除 requestId / `json null` 不误判 / flash keep 断言。回归：`tests/unit_tests/agents/harness/common/rails/` 全量 + `test_flash_adapter_rails.py` 共 **349 passed**（vendor venv Python 3.13，`JIUWENSWARM_DATA_DIR` 隔离）。

## 12-12 复测与 flash 白名单补修

2026-12-11 16:01 复测会话（`officeclaw_ce2fa9be…`，本地 dev 环境，vendor 已在 `edc735c8f0`）结果：主请求 **status ok / chat_errors 0 / tool_fail 7 of 87 / task_fail 0**，pptx 已产出；无垃圾键、无 `PPTX_REPEATED_INVALID_OP_FIELDS`、turbo 仅拒 1 次。但服务日志显示 `profile=flash dropped rails` 含 `_tool_args_guard_rail`——**flash 白名单未放行，守卫在默认聊天路径未生效**，本轮干净属于模型行为而非修复拦截。

补修：`_FLASH_RAIL_KEEP` 加入 `_tool_args_guard_rail`（interface_flash.py），白名单契约测试同步断言。重新部署后守卫在 flash 生效。

## 线上复测（2026-12-14，officeclaw / flash / kimi-k3）

守卫在 flash 装配并触发：服务日志 15 条 `[tool_args_guard] rejected unrepairable args tool=apply_ops count=2..13`（17:49-17:55），服务端调用被挡在分发前；该轮无「可修复改写」（模型产出的是不可修复的垃圾键形态）。复测同时暴露并修复两处：

- **否决结果被框架按成功上报**：plain dict 注入 `inputs.tool_result` 后，会话流 `tool_result` 为 `ok=True`（`success` 丢失），模型当成成功继续重试同一形态 13 次。改为 `ToolOutput(success=False)` + `ToolMessage`（与 `skill_complete` 拒绝同款），模型侧可见失败与「停止重试相同构造」指令。
- **指纹边缘**：数值型 `requestId`（非字符串）击穿掩值正则 → 正则同时覆盖裸值；`json.loads("null")` 与解析失败共用 `None` → 引入哨兵区分，字面量 `null` 按合法 JSON 放行。

最终产物：25 页 PPTX（47,996 字节）落盘；内容完整度以人工打开确认为准。

## 已知遗留

- task.complete `status:"skipped"` 发射器在 EXTENSION_DIRS 外部扩展包（officeace host bridge），需拿扩展源码或运行时打点定位后修口径。
- 模型侧根因（kimi-k3 函数调用把 JSON 片段拼进键槽）反馈模型/网关团队，原始 SSE 抓包（`llm_io_trace`）可闭合最后 5% 归因。
- 权限卡堆叠（一轮 3 张）与死卡"总是允许"被静默丢弃：S_16/S_18 语义变更，需单独评审。
- turbo 关闭后的重复调用文案次数递增提示（同源事故中的 17 次空转）：属 skill_turbo 域的独立 UX 项，按模块归档约定拆出为后续独立提交，不混入本 bugfix。
