---
id: S_01_rea-macos-hopper-configuration
title: macOS Hopper 手动配置规约
type: S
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
---

# macOS Hopper 手动配置规约

## 1. 范围

本规约定义 macOS 上 Hopper 的安装计划、自动安装边界、能力状态及启动器配置。
Hopper 自身许可证管理、REA Provider 探测细节、Linux 自动安装和 Windows 状态不在本规约范围内。

## 2. 数据归属

- 平台、安装方式和自动安装平台由 `component-manifest.json` 维护。
- 启动器事实保存在 REA MCP 注册项的 `HOPPER_LAUNCHER_PATH` 环境变量中。
- `inventory` 是扫描派生状态，不替代 REA MCP 配置事实。

## 3. 不变量

1. `macos-x64` 和 `macos-arm64` 不得把 Hopper 标记为 `auto_install=true`。
2. 增强能力一键安装不得启动 macOS Hopper 下载器。
3. 未配置 `HOPPER_LAUNCHER_PATH` 时，即使检测到 Hopper App，能力卡也必须显示 `needs_action`。
4. 只有启动器已配置且 REA Provider 验证可用时，macOS Hopper 才显示可用。
5. 配置必须指向存在且可执行的启动器文件，不能接受 `.app` 目录。
6. 配置说明必须提供官方下载入口、安装步骤和启动器选择说明。
7. Linux 自动安装和 Windows 现有逻辑保持不变。

## 4. 接口契约

### 4.1 增强能力计划

- 入口：`enhanced_component_plan()`。
- macOS 结果：`state == "needs_action"` 且 `auto_install == false`。
- Linux 结果：继续使用 `rea_setup` 自动安装。

### 4.2 能力卡

- 入口：`build_capability_cards()`。
- macOS 未配置：Hopper 卡和成员状态均为 `needs_action`。
- macOS 已配置且可用：Hopper 卡和成员状态均为 `available`。
- Windows：保持原有结果。

### 4.3 组件配置

- 入口：`configure_component("hopper", {"launcher_path": "..."})`。
- 成功副作用：写入 `HOPPER_LAUNCHER_PATH` 并重新检测。
- 失败条件：空路径、相对路径、不存在文件、目录或不可执行文件均不写入。

## 5. 关联验证

- `test_hopper_is_manual_on_macos_and_automatic_on_linux`
- `test_macos_hopper_is_skipped_by_enhanced_auto_install_without_changing_windows`
- `test_hopper_status_preserves_unsupported_and_missing_install`
- `test_enhanced_plan_is_os_aware_and_lists_manual_and_unsupported`
