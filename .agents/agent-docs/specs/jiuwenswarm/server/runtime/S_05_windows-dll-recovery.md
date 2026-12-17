---
id: S_05_windows-dll-recovery
title: Windows DLL Guard 软删除规约
type: S
author: NickFuryXXX
author_email: huhuanran2@huawei.com
modules: [jiuwenswarm/server/runtime, jiuwenswarm/resources]
files: [jiuwenswarm/server/runtime/runtime_guard.py, jiuwenswarm/resources/config.yaml]
---

# Windows DLL Guard 软删除规约

1. 在 Windows x64 的个人版 DLL 模式中，`permissions.soft_delete.enabled: true` 启用受 Guard 管理的本地命令软删除。删除仍须通过命令及目标文件的权限判定。
2. 归档路径在每次受保护进程启动前读取。显式的 `archive_dir` 优先，留空使用该会话工作区的 `.trash`。启动时只更新子进程环境，避免不同会话共用归档设置。
3. 获准删除后先尝试回收站，回收站不可用时尝试同卷归档。两种恢复路径均失败时保留源文件。批量删除审批读取 `batch_delete_threshold`，默认 100，0 关闭该计数规则。
4. 初始模板为关闭。进入 DLL 模式的开关位于 `sandbox`，命令授权由 `permissions.enabled` 控制。

实现位于 `jiuwenswarm/server/runtime/runtime_guard.py`。用户配置见 `docs/zh/工具权限与安全防护.md` 第 4.3 节。
