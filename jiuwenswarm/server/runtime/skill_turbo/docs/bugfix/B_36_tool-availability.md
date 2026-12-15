# 工具卡片可见时误判工具可调用

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_36 |
| 日期 | 2026-12-15 |
| 关联规约 | [执行管线](../specs/S_01_execution-pipeline.md) |

## 现象与原因

在请求注册表和父会话中都能找到 `read_slide` 卡片，但 Runner 中没有对应实例时，
`has_tool` 只检查卡片，返回真，随后 `get_tool_function` 却返回 `None`。

## 修复与验证

`has_tool` 复用 `get_tool_function` 的判断。探测不缓存动态工具，调用时仍校验请求归属。
`test_environment_lazy_mcp.py` 覆盖实例缺失、实例缺少可调用方法、可用实例成功调用、
动态工具不进入快照清单和请求更替后失效。
