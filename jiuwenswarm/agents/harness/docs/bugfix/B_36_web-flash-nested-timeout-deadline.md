# web_flash 嵌套 fetch 超时对外层 deadline 不可见

| 项 | 值 |
|---|---|
| 日期 | 2026-12-24 |
| 范围 | flash/tools/web_flash_deadline_patch.py + interface_deep 装配 |
| 关联 spec | 无（外层 tool-call deadline 机制在 agent-core 与 ProgressiveToolRail，harness 域未单独建档） |
| 关联 issue | GitCode #8710 |

## 现象与根因

Flash 的 web_flash 允许两种等价超时写法（`normalize_web_action`：嵌套优先、扁平
shortcut 只补空缺）：`{"fetch": {"url": ..., "timeout_seconds": 600}}` 与
`{"url": ..., "timeout_seconds": 600}`。agent-core 的
`AbilityManager._timeout_seconds_from_args` 只读参数**顶层**的
`timeout_ms` / `timeoutMs` / `timeout_seconds` / `timeout_sec` / `timeout` 键，
嵌套声明对它不可见，`_resolve_call_timeout_for_args` 判定"参数未声明超时"，
外层 deadline 退回 `DEFAULT_TOOL_CALL_TIMEOUT`（300s）。工具自身按 clamp 到 3600
的 600s 等待 HTTP，外层却在 300s 用 `anyio.fail_after` 掐断，超时日志还写
"the arguments declared no timeout"，误导模型用相同参数重试。扁平写法外层
= `min(N, 3600) + 30s` 不受影响，故仅嵌套写法触发、难以排查。
web_flash 是 eager 直调工具，deadline 在 agent-core `_execute_single_tool_call`
内计算，jiuwenswarm rail 不在该路径上；ProgressiveToolRail 代理路径经同一解析器，
同样不可见。

## 修复决策

不改 agent-core（openjiuwen 为 dev-stable 分支引用依赖，发版不受本仓控制）；
不在 rail 侧投影（覆盖不了 eager 直调主路径）。按仓内上游补丁惯例
（`common/mcp_call_timeout_patch` 同型），新增 `web_flash_deadline_patch` 包装
`AbilityManager._timeout_seconds_from_args`：仅 tool_name 归一匹配 web_flash 且嵌套
`fetch` 对象含合法超时（正、有限、bool 除外；ms > seconds > bare 顺序与 core 键表
一致，测试钉死等式）时，把该值投影到浅拷贝顶层并剔除顶层 timeout 键（防顶层
`timeout_ms` 遮蔽嵌套声明）；其余一律原样返回。deadline 与
`_describe_timeout_layer` 超时日志共用该解析器，一处包装两处生效；传给工具的
真实参数不变。装配点 `JiuWenSwarmDeepAdapter.__init__`（幂等）；签名防御：
属性缺失 / 旧签名 `(tool_args)` / keyword-only `tool_name` 三种运行时拒装降级，
最坏情况 = 现状 300s。

## 回归证据

`tests/unit_tests/agentserver/test_web_flash_deadline_patch.py`：真实
`_execute_single_tool_call` + 真实 cancel scope 的端到端用例证明声明值驱动外层取消；
baseline pin 用例文档化"未打补丁时嵌套声明解析为 None"。实测：unpatched 嵌套 600s →
外层 300s 掐断；patched → 630s（= `min(600, 3600) + 30s`），与扁平写法一致；
连同 `tests/unit_tests/common/test_mcp_call_timeout_patch.py` 共 69/69 通过
（两个进程级补丁共存）。relay-claw 侧看门狗识别嵌套写法已另行合入 relay-claw
dev-stable `4b362a6df3`（跨仓，不在本仓范围）。

## 防错模式与资料同步

- 模式：上游解析器只读顶层 + 工具自身有嵌套等价写法时，进程内包装解析器比在
  调用侧散投影覆盖面完整（直调 + rail 代理 + 超时文案三处同时修正）。新增同类
  嵌套超时工具时复用 `project_web_flash_nested_timeout` 的门控模式。
- 检视发现的资料同步缺口随本记录一并落地：agent_adapter/AGENTS.md 本地铁律 1 的
  无条件补丁清单纳入 `apply_web_flash_deadline_patch`；装配点 wiring 回归钉
  （`test_adapter_init_applies_the_deadline_patch`）防止 `__init__` 编排调整时
  装配行被静默删除、行为回退 300s。

## 遗留与后续

- ProgressiveToolRail 代理路径（invoke_tool → deferred）只有解析器级覆盖，无
  rail 级集成测试；rail 代码未改、flash 主路径为直调，风险低。
- openjiuwen 若原生支持嵌套超时键，baseline pin 用例会先红，届时可撤除本补丁。
