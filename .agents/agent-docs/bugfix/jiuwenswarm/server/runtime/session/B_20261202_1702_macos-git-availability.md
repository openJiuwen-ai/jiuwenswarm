---
id: B_20261202_1702_macos-git-availability
title: 修复 macOS 项目 Git 不可用时的分支名误报
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/session/project_git.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - tests/unit_tests/server/test_project_git_availability.py
designs: []
design_note: 修复现有项目 Git 接口的错误归类，沿用项目与会话管理文档定义的 Git 状态。
---

# 修复 macOS 项目 Git 不可用时的分支名误报

## 现象与根因

[Issue #7520](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7520) 报告 macOS 桌面端 Code 项目初始化 Git 时显示 `invalid branch name`。系统可解析到 `/usr/bin/git`，但 Git 无法运行。分支校验将非零退出映射为 `BRANCH_INVALID`，项目探测则将同一故障映射为 `NOT_GIT_REPOSITORY`。

## 修复决策

当仓库探测或分支校验遇到无法归类的非零退出时，通过同一 Git 执行入口运行有超时的 `git --version`。Git 无法运行时复用 `GIT_NOT_FOUND` 和 `git_missing`，保留子进程诊断和重试提示。保留仓库所有权检查的优先级和 Git 正常运行时的错误语义。

`shutil.which` 只能判断能否找到可执行文件。通过退出结果确认运行状态，可以覆盖 macOS 命令行工具缺失或路径异常的场景，避免用某条特定语言的 stderr 文本来判断 Git 是否可用。

## 回归证据

- `releases/0.2.10` 在 Windows 上定向验证了项目创建、Git 探测和初始化 RPC。模拟 `/usr/bin/git` 执行失败时返回 `GIT_NOT_FOUND`，创建和探测持久化为 `git_missing`。两个 Git 服务测试文件共 19 项通过，1 项平台相关测试跳过。
- 在同一 release 版本上，用真实 Git 验证了 Git 恢复可用后，空目录能自动建立 `.git` 并进入 `main` 分支。Web 双语资源用例 7 项通过。
- develop 版本通过源码比对移植，行为验证证据来自 release 版本。macOS 真机回归待验证。
