# B_19 — ToolCall.arguments 的 str 契约：rail 写回一律序列化，检查点解码不再失败

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_19 / toolcall-arguments-str-contract |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/skill_credential_injection_rail.py`、`.../common/rails/symphony/orchestration_rail.py`；同源写回点核查 `.../common/rails/stream_event_rail.py`、`.../common/rails/multimodal_image_rail.py`、`.../flash/skill_selection/loading.py` |
| 修复日期 | 2026-12-10 |
| 关联 spec | [[S_21]]（暂停检查点：`ToolCall.arguments` 落盘字段与 call_goal 剥离双写）；skill 域 S_05（凭据注入 rail 三分支） |
| 关联测试 | `tests/unit_tests/agentserver/test_skill_credential_injection_rail.py`（新增无激活技能保持字符串、注入后 `ToolCall` 校验、遗留 dict 双字段归一、不可序列化 dict 不抛异常）、`test_skill_active_state.py`、`test_system_prompt_restructure.py` |

## 复现场景

升级后某会话恢复时 `checkpoint.recover → codec.decode_message` 抛 pydantic `ValidationError`（`tool_calls.arguments` 期望 `str`、实际 `dict`），会话永久不可恢复（#8076）。最小触发：无激活技能时执行一条普通 `bash: dir`——凭据注入 rail 只是「读一眼 command」就把它改写成了 dict。

## 根因

1. `_coerce_tool_args_dict()` 在只读判定时就把解析结果赋回 `inputs.tool_args`（`_inject_credentials` 同），rail 侧只想着本地使用方便。
2. `ability_manager._railed_execute_single_tool_call()` 在 BEFORE 钩子返回后把 `ctx.inputs.tool_args` 无条件回写 `tool_call.arguments`——`ToolCall.arguments: str` 才是检查点落盘字段，dict 因此进入 assistant 消息的 tool_calls。
3. 同一 PR 的 Symphony 编排 rail 是另一处同源缺陷：`_tool_args()` 只认 dict，生产链路的 JSON 字符串参数解析不出 `query`，注入候选技能后又把 dict 写回。

## 修复口径

1. **只读解析**：`_coerce_tool_args_dict()` 不再写回，解析结果只在本地用于 command 判定与 env 改写。
2. **写回唯一出口**：新增 `_store_tool_args()`，`json.dumps(..., ensure_ascii=False)` 后**双写** `inputs.tool_args` 与 `tool_call.arguments`（与 `SymphonyOrchestrationRail` 的 `serialized` 口径一致），不再依赖 ability_manager 执行期回写。
3. **入口归一**：`before_tool_call` 入口对历史 dict 形态先归一为字符串（对全部工具生效，早于 `SHELL_PERMISSION_TOOLS` 过滤）。
4. **防御分支自身不抛**：序列化失败（dict 含 set / 自定义对象）只 warning 并保持原形态，交给工具自身报错，绝不从 `before_tool_call` 逃出中断工具调用。
5. **Symphony 隐藏行为修复**：`_tool_args()` 依次尝试 `inputs.tool_args` 与 `tool_call.arguments` 的 JSON 字符串，保留 `query` 等原始参数；候选技能仍按字符串写回。

## 同源写回点清单（改参数写回前逐个核对）

| 位置 | 现状 |
|---|---|
| `skill_credential_injection_rail.py` `_store_tool_args` | 本 PR：序列化双写 str |
| `symphony/orchestration_rail.py` `_inject_shortlisted_candidates` | 本 PR：序列化双写 str |
| `stream_event_rail.py` call_goal 剥离 | `extract_call_goal` 保型：str 入 str 出，不新造 dict |
| `stream_event_rail.py` 路径空白修复 / 工作区路径重定基 | 保持入参类型；重定基分支仅对 dict 入参生效（legacy） |
| `stream_event_rail.py` 历史重放参数修复 | 仅对 str 做 JSON 修复归一 |
| `multimodal_image_rail.py` 分发文案补图 | 仅 dict 入参触发（legacy）；str 入参早退，不碰参数 |
| `flash/skill_selection/loading.py` 候选转原生调用 | 写回 JSON 字符串 |

## 修改检查单

- 新增或修改任何 rail 的 `ctx.inputs.tool_args` 写入 → 必须序列化为 JSON 字符串；`ToolCall.arguments` 是检查点权威字段，两者类型必须一致。
- 入口归一 / 便捷序列化要带异常降级：rail 的防御分支不得自己中断工具调用。
- 改 arguments 写回逻辑时，按上表逐条核对同源写回点，确认没有新的 dict 写回。
- 兼容性：升级前已落盘的毒化 agent-step 不会自动修复（新建会话）；旧会话里 `arguments` 仍可能按 dict 解码失败。

## 与其它 spec 的关系

- [[S_21]] N7 的 call_goal 剥离「无条件双写」在本契约下同样成立：`tc.arguments` 与 `ctx.inputs.tool_args` 双写，且 `extract_call_goal` 保持入参类型——新增 rail 若要改写 arguments，参照本清单与 S_21 的检查单。
- skill 域 S_05 记录凭据注入 rail 的三分支与优先级；本契约只约束写回形态，不改变注入语义。
