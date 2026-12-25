# 用户拒绝写入后主 Agent 仍改目录重试

| 项 | 值 |
|---|---|
| 日期 | 2026-12-24 |
| 范围 | Agent、Code、Flash 共用的 SkillAuthorizationPermissionRail |
| 关联 spec | [S_16](../specs/S_16_permission-interception-and-authorization-memory.md) |

## 现象和原因

用户拒绝向盘符根目录写入后，拒绝结果只拦截了原调用。模型随后选用工作目录重新创建文件。

## 修复与验证

公共权限层通过 RejectedWriteGuard 在会话中保存被拒绝写入的路径指纹和文件名与内容的组合指纹。
执行前拦截匹配的写入，保留其他独立操作，并在拒绝反馈中说明不允许自行换目录、改名或换工具重试。
用 `test_rejected_write_guard.py` 在 Agent 和 Code 的两种 Skill Turbo 配置及 Flash 下验证审批恢复、多文件、拒绝范围、会话隔离和新输入恢复。
用 `test_rejected_windows_write_blocks_workspace_copy` 覆盖 Windows 路径大小写和工作目录副本。

直接调用 Rail 的测试不能发现 SDK 在工具执行前提前处理拒绝的问题。新版 agent-core 将宿主审批的拒绝交回权限 Rail。
`test_native_write_approval_replay` 通过 AbilityManager 触发审批，由 ToolInterruptHandler 恢复，
验证批准后仅执行一次、拒绝后同名同内容的副本被拦截、其他独立文件仍能执行。

审批答复可以携带纯文本理由。写入拒绝登记依据 SDK 返回的 `user_rejected`，避免遗漏无前缀的用户拒绝或误记带拒绝前缀的系统取消。
回归覆盖纯文本、与来源相反的提示前缀、未知选项、ACP 取消和宿主错误。
