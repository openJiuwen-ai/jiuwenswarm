---
id: F_20261207_1110_windows-dll-soft-delete
title: Windows DLL Guard 软删除接入
type: F
author: NickFuryXXX
author_email: huhuanran2@huawei.com
modules: [jiuwenswarm/server/runtime, jiuwenswarm/resources]
files: [jiuwenswarm/server/runtime/runtime_guard.py, jiuwenswarm/resources/config.yaml, tests/unit_tests/agentserver/test_dll_guard_runtime.py]
designs: []
design_note: 沿用已核实的 OfficeAce 配置与小艺 Work 的子进程归档传递方式。
---

# Windows DLL Guard 软删除接入

关联规约为 `S_05_windows-dll-recovery`。主模板显式声明 HostGuard、NetGuard 和软删除配置。Swarm 在 Guard 对子进程注入 DLL 之前按会话传入恢复开关和归档目录，避免在共享 Worker 内安装进程级软删除钩子。Windows DLL 自身执行回收站与同卷归档。

2026-12-07 在 Windows 本地验证。DLL Guard 与权限判定定向测试共 28 项通过。真实 DLL 记录显示 Git Bash 和 PowerShell 的普通文件删除进入回收站，Git Bash 的长路径文件进入会话归档，FileGuard 拒绝的文件仍存在。关闭软删除后，临时文件的对照操作记录为永久删除。批量阈值设为 2 时，运行时策略回放命中 `del_guard:batch_delete`。
