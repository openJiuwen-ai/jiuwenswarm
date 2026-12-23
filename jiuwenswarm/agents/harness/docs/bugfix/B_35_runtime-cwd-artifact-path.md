# 产物路径重定位时工作目录解包失败

| 项 | 值 |
|---|---|
| 日期 | 2026-12-22 |
| 范围 | StreamEventRail 的 _rebase_path_from_agent_workspace |
| 关联 spec | [S_20](../specs/S_20_stream-event-emission-channel.md) |

## 现象和原因

提供运行时工作目录后，重定位 agent 工作区内的绝对路径会触发 ValueError。
_resolve_runtime_cwd_paths 返回 cwd、项目根目录、工作区和远程标记，调用方仍按三项解包。

## 修复与验证

重定位只读取第一项 cwd，保留原有内部目录排除规则及远端标记。
test_rebase_agent_artifact_uses_runtime_cwd 在修改前复现解包异常，校验普通产物路径改写到 cwd，.checkpoint 路径不改写。
