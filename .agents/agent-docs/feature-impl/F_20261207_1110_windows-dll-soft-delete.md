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
path_time: '11:10'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261207_1110_windows-dll-soft-delete.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: windows-dll-soft-delete
path_date: '2026-12-07'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261207_1110_windows-dll-soft-delete.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: f7f190e73da710657ee347c3f35aa46309b4b3e6
  migration_sha256: 6aa3b862c91e497680e483c0e450be23a904c0bf0154db7d7232421cef6dbca3
- migration_source: .agents/agent-docs/features/F_20261207_1110_windows-dll-soft-delete.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: f7f190e73da710657ee347c3f35aa46309b4b3e6
  migration_sha256: 6aa3b862c91e497680e483c0e450be23a904c0bf0154db7d7232421cef6dbca3
migration_source: .agents/agent-docs/features/F_20261207_1110_windows-dll-soft-delete.md
migration_revision: c00546704a147e0364155407a446d2f5a50cdf01
migration_blob: f7f190e73da710657ee347c3f35aa46309b4b3e6
migration_sha256: 6aa3b862c91e497680e483c0e450be23a904c0bf0154db7d7232421cef6dbca3
---

# Windows DLL Guard 软删除接入

关联规约为 `S_05_windows-dll-recovery`。主模板显式声明 HostGuard、NetGuard 和软删除配置。Swarm 在 Guard 对子进程注入 DLL 之前按会话传入恢复开关和归档目录，避免在共享 Worker 内安装进程级软删除钩子。Windows DLL 自身执行回收站与同卷归档。

2026-12-07 在 Windows 本地验证。DLL Guard 与权限判定定向测试共 28 项通过。真实 DLL 记录显示 Git Bash 和 PowerShell 的普通文件删除进入回收站，Git Bash 的长路径文件进入会话归档，FileGuard 拒绝的文件仍存在。关闭软删除后，临时文件的对照操作记录为永久删除。批量阈值设为 2 时，运行时策略回放命中 `del_guard:batch_delete`。
