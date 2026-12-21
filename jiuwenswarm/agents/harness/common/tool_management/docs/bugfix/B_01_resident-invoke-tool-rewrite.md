# invoke_tool 包装常驻工具时被拒绝，发送文件未真正执行

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-21 |
| 严重程度 | 高：用户要求交付文件时，模型经 invoke_tool 包装 send_file_to_user 后本轮直接结束且文件未发出 |
| 范围 | `progressive_tool_rail.py`、`invoke_tool_tool.py`；消费方交付守卫与展示见 `jiuwenswarm/agents/harness/docs/bugfix/B_33_invoke-tool-delivery-receipt.md` |
| 关联 spec | [[S_02]]、[[S_03]]、[[S_04]] |
| 测试基线 | `test_progressive_protected_eager_tools.py`、`test_progressive_recall_tool_visibility.py` 及相关 progressive / skill-gate / delivery / code-mode 回归共 179 项通过（2026-12-21，本地 `.venv`，`-o addopts="--asyncio-mode=auto"`） |

## 现象与影响

生产会话中模型同时看到 `invoke_tool` 与常驻 `send_file_to_user`，却用前者包装后者。`ProgressiveToolRail` 返回 `success: False` 且文案为“常驻可见工具，可直接调用，无需通过 invoke_tool”，内层发送从未执行。后端随后继续下一轮模型调用并以纯文本收尾，前端按 `chat.final` 结束处理。用户侧表现为任务结束但文件未送达。

## 关联契约

本次修订 [[S_03]] N5、[[S_04]] N8/N9 与 [[S_02]] 行为摘要：`tools_search` 对常驻工具仍提示直接调用；`invoke_tool` 对已注册常驻非元工具改为真实执行。

## 根因与修复决策

原契约把 schema 可见工具排除在 `invoke_tool` 之外，意图是逼模型直接调用。实际模型会混用两个同时可见的工具。只拒绝而不执行，会把一次本可完成的发送变成失败回执。

修复：已注册、未禁用、非技能门控的 eager / floor / pinned 工具，经 `invoke_tool` 包装时改写为真实工具并走既有实例解析与调用。`tools_search` / `invoke_tool` 自身仍拒绝，避免递归。未给 `tool_name` 加静态 enum，因为 deferred 集合随注册变化；改为更新工具描述，说明误填常驻非元工具时会直接执行。

未采用“只对 send_file_to_user 开口”：其它常驻工具被同样包装时也会无故失败。code 模式的确认门与 plan 闸门改为先解包 `invoke_tool`，避免常驻控制类工具改写执行后绕过审批。

## 回归证据与适用范围

- `test_invoke_tool_executes_resident_floor_tool`、`test_invoke_tool_floor_execute_is_case_insensitive`、`test_invoke_tool_executes_wrapped_send_file_to_user`：包装后真实执行，结果带规范工具名。
- `test_invoke_tool_rejects_meta_tool_targets`：包装 `tools_search` 仍失败。
- `test_invoke_tool_unregistered_floor_name_falls_to_unregistered`、禁用与技能门控原用例仍拒绝。
- `test_invoke_tool_executes_registered_recall`：pinned 工具包装后执行。
- `test_before_tool_call_blocks_invoke_wrapped_switch_mode_exit_in_plan_mode`、`test_invoke_wrapped_switch_mode_exit_is_rejected_in_plan`：包装后的模式退出仍被拦截。

未在生产集群复跑。未验证真实 SendFileToolkit 推送通道，单测用模拟工具实例证明改写后会调用内层工具。

## 防错模式与资料同步

模型同时看见代理入口和常驻工具时，代理入口必须能完成常驻工具的真实调用。已同步 tool_management AGENTS、S_02/S_03/S_04 与设计叙事中 pinned / floor 的 invoke 口径。

## 遗留与后续

生产环境当时未挂载交付守卫，本修复解决的是发送调用被拒绝。守卫回执解包见 `jiuwenswarm/agents/harness/docs/bugfix/B_33_invoke-tool-delivery-receipt.md`。
