---
id: F_20261208_1655_revert-session-purge
title: 永久删除聊天时清理撤销快照
type: F
modules: [jiuwenswarm/runtime, jiuwenswarm/server/runtime]
files: [jiuwenswarm/runtime/session_provisioner.py, jiuwenswarm/server/runtime/tool_revert_runtime.py, jiuwenswarm/server/runtime/session/session_archive.py, jiuwenswarm/server/runtime/offline_session_cleanup.py, tests/unit_tests/server/test_archive_lifecycle.py, tests/unit_tests/test_tool_revert_session_rounds.py]
designs: [D-20261129-1937-tool-undo]
author: Song Haoran

path_time: '16:55'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261208_1655_revert-session-purge.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: revert-session-purge
path_date: '2026-12-08'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261208_1655_revert-session-purge.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 9a90fffe6125b7dc1ff6f96e7f63f462a1dd646b
  migration_sha256: 4e9af75c56b15736c00b7f62bc10de298aad9d60dc8215234156f7d301d23e21
- migration_source: .agents/agent-docs/features/F_20261208_1655_revert-session-purge.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 9a90fffe6125b7dc1ff6f96e7f63f462a1dd646b
  migration_sha256: 4e9af75c56b15736c00b7f62bc10de298aad9d60dc8215234156f7d301d23e21
migration_source: .agents/agent-docs/features/F_20261208_1655_revert-session-purge.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 9a90fffe6125b7dc1ff6f96e7f63f462a1dd646b
migration_sha256: 4e9af75c56b15736c00b7f62bc10de298aad9d60dc8215234156f7d301d23e21
---

# 永久删除聊天时清理撤销快照

归档保留、永久删除与失败重试的边界见 [agent-core 工具撤销设计](https://gitcode.com/openJiuwen/agent-core/blob/d9b35d900264495db0c601b8b82a5255ada13c99/.agents/agent-docs/designs/active/D-20261129-1937-tool-undo/design.md#L503)。

WorkSwarm 把稳定的聊天 ID 交给 Core 作为撤销存储的所有者。这样即使 Worker 刚重启，用户也能直接删除已归档的聊天及其备份。

永久删除使用已有生命周期日志。受理后停止接受新的撤销，销毁运行时前等待已确认的撤销结束。会话目录删除后记录 `runtime_deleted`，进入 `cleanup_revert` 清理工作区与外部文件的备份、撤销单和记录，然后清理邮件箱。成功后才发布完成状态。失败沿用会话删除的退避、重试和达到上限后的失败状态。归档和取消归档都保留快照。有撤销记录的普通会话通过离线网关删除时也使用这一日志。

真实本地 WorkSwarm 通过网页 WebSocket 接口接收请求，脚本模型调用真实 Bash。两个会话的订单文件都从 `initial` 改为 `edited`。A 归档后备份仍在，重启后直接删除 A，数据库中其撤销键为零，备份目录消失，订单仍是 `edited`。B 用重启前的确认单恢复了 `initial`。在线删除 B 后，C 可以在 B 的原工作区记录改动。停止 AgentServer 后从离线入口删除 C，生命周期显示完成，项目文件保留。

故障回归在文件已清理、SQLite 清理失败处模拟一次磁盘错误。在线与离线删除均保留未完成状态，新服务从 `runtime_deleted` 重试并完成清理。功能尚未上线，按工作区共享的旧布局不读取也不迁移。Core 的一轮结束不再等首次扫描，回归测试改为显式等扫描写完再检查备份目录。
