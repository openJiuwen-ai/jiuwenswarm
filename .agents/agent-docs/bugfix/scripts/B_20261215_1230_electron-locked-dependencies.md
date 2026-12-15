---
id: B_20261215_1230_electron-locked-dependencies
title: 修复 Windows Electron 打包重复刷新 JiuwenMemory 导致的依赖校验失败
type: B
author: XinchenZzz
author_email: 279219073@qq.com
modules:
  - scripts
files:
  - scripts/build-electron-exe.ps1
  - scripts/build-electron-exe.sh
  - scripts/build-exe.bat
  - scripts/build-exe.ps1
  - scripts/build-macos.sh
  - scripts/build.ps1
  - scripts/build.sh
  - tests/unit_tests/test_build_config.py
designs: []
design_note: 恢复既有锁文件约束，沿用外层依赖准备和冻结产物校验流程。
---

# Windows Electron 打包重复刷新 JiuwenMemory

## 现象与影响

[问题 #8470](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8470) 中，日构建已安装依赖并校验 A4P 0.1.0 的 wheel。Electron 第一步再次解析时，uv 报告找不到预期的 wheel 哈希，构建在 PyInstaller 启动前停止。

## 根因与边界

七个打包入口都主动升级 JiuwenMemory，引入了额外的解析。Windows 故障批次的锁文件仍有 A4P 的 SHA-256，单独同步也曾复现。现有证据能定位到重复解析，无法证明文件内容变化或哈希缺失的底层原因。DMG 和 WHL 未确认出现同样故障。

## 修复决策

移除强制升级及要求七个入口执行该命令的测试。需要分支最新提交时，由外层确定提交并生成锁文件。独立打包前若调整项目版本，先执行 `python scripts/build_config.py --sync`，再执行 `uv lock` 并核对依赖变化。两个 Electron 入口继续使用 `uv sync --locked`，避免在打包时静默改写锁文件。

Windows 外层完成版本同步、依赖锁定、安装及 A4P 哈希校验后，可传 `-UsePreparedDependencies`。外层应按锁文件核对 Memory 的来源和提交，同一版本号可能对应不同提交。子脚本通过 `uv run --no-sync` 读取安装版本，包缺失时退出，保留后续冻结产物校验。

## 验证

macOS arm64 上检查 Bash 和 PowerShell 语法，构建配置和 PTC 测试共 33 项通过。另以模拟 uv 验证默认、复用及纯前端三条路径。完整 Windows 安装包、DMG 和 WHL 未实测。
