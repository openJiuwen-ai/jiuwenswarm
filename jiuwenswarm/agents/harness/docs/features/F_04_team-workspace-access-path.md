# 团队交付提示使用原生绝对路径

| 项 | 值 |
| --- | --- |
| 类型 | feature |
| 编号 / slug | F_04 / team-workspace-access-path |
| 日期 | 2026-12-01 |
| 关联模块 | `TeamWorkspaceReportPathRail` |

团队交付 rail 调用 Agent Core 的共享工作区路径 API。本地工具收到短绝对路径，同一条路径可用于文件工具、Shell 和成员交接。旧版 Agent Core 和沙箱模式继续使用共享目录的物理绝对路径。

面向用户的交付文件仍放在会话项目目录，使用 `send_file_to_user` 发送。成员装配测试覆盖模型可见提示、原生短路径和项目交付规则。
