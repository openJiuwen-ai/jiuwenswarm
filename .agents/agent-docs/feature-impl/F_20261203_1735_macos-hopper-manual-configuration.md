---
id: F_20261203_1735_macos-hopper-manual-configuration
title: macOS Hopper 改为手动下载与配置
type: F
author: xiaotian077
author_email: zhongxiaotian@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/resources/rea
files:
  - jiuwenswarm/common/rea_capability.py
  - jiuwenswarm/common/rea_setup.py
  - jiuwenswarm/resources/rea/component-manifest.json
  - tests/unit_tests/common/test_rea_setup.py
  - docs/zh/rea-setup-session-constraints.md
designs: []
design_note: 这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。
path_time: '17:35'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261203_1735_macos-hopper-manual-configuration.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: macos-hopper-manual-configuration
path_date: '2026-12-03'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261203_1735_macos-hopper-manual-configuration.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 49418da7ef2daddbbe996d74b7b6d5169af229d9
  migration_sha256: 5d96a472196d25c836929d6753f4606cd19cdb2e94f2bce1a8289296926ab82c
- migration_source: .agents/agent-docs/features/F_20261203_1735_macos-hopper-manual-configuration.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 49418da7ef2daddbbe996d74b7b6d5169af229d9
  migration_sha256: 5d96a472196d25c836929d6753f4606cd19cdb2e94f2bce1a8289296926ab82c
migration_source: .agents/agent-docs/features/F_20261203_1735_macos-hopper-manual-configuration.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 49418da7ef2daddbbe996d74b7b6d5169af229d9
migration_sha256: 5d96a472196d25c836929d6753f4606cd19cdb2e94f2bce1a8289296926ab82c
---

# macOS Hopper 改为手动下载与配置

## 关联依据

- 设计：无独立设计。
- spec：[S_01_rea-macos-hopper-configuration](../specs/jiuwenswarm/common/S_01_rea-macos-hopper-configuration.md)。
- 实际实施范围：调整 Hopper 平台安装计划、增强自动安装门禁和用户配置指引；未修改 Hopper Provider 本身。

## 决策归属与关系

此前 macOS 允许通过 REA 官方安装器自动下载 Hopper Demo。实际网络测试显示 Hopper 官方源可能长时间停留在低带宽下载，
且 macOS 分支未提供实时字节进度，造成安装任务长时间无法结束。本次为新的局部决策：macOS 改为用户主动安装并配置启动器；
Linux 自动安装和 Windows 现有状态保持不变。

## 实际实现与开发决策

1. 在组件清单中把 Hopper 的 `auto_platforms` 限制为 Linux，macOS 计划状态变为 `needs_action`。
2. 增强能力自动安装阶段只跳过 macOS Hopper，Windows 和 Linux 原流程不受影响。
3. macOS 能力卡只有在启动器已配置且 REA 验证可用时才显示可用；安装存在但未配置时仍显示“需配置”。
4. 更新 Hopper 辅助配置文案：提供官方下载页、安装步骤、Demo/商业授权说明和启动器路径。
5. 保留既有 `HOPPER_LAUNCHER_PATH` 配置能力，保存后仍由 REA Provider 做可用性验证。

## 与设计的偏差

无。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 | 实际结果 | 未覆盖项 |
| --- | --- | --- | --- | --- |
| 2026-12-03 / develop 定向后端测试 | macOS arm64，PR 分支 | `uv run pytest tests/unit_tests/common/test_rea_setup.py -k 'hopper or enhanced_plan' -q` | 15 passed | 未重新构建 DMG |
| 2026-12-03 / release 定向后端测试 | macOS arm64，PR 分支 | 同上 | 15 passed | 未重新构建 DMG |
| 2026-12-03 / 前端状态逻辑 | PR 分支 | `node --test tests/reaSetupProgress.test.mjs` | 31 passed | 未在打包 App 上人工验收 |

## 验证结论

- macOS Hopper 不进入增强能力自动安装。
- macOS Hopper 未配置启动器时，能力卡保持“需配置”，即使本机已检测到 Hopper。
- Windows Hopper 仍走原有 `unsupported` 路径，Linux 仍保留自动安装。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与处置 |
| --- | --- | --- |
| 尚未重新打包 App | 本次仅提交 PR | 合并后按发布流程构建 DMG 并人工验证配置弹窗 |
