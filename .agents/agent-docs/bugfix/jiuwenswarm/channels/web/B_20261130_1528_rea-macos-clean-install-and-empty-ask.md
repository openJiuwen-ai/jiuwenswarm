---
id: B_20261130_1528_rea-macos-clean-install-and-empty-ask
title: macOS REA 干净安装失败与 ask_user 空选择挂起
type: B
author: xiaotian077
author_email: zhongxiaotian@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/InteractionSlot
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup
  - jiuwenswarm/common
  - jiuwenswarm/gateway/channel_manager/web
  - jiuwenswarm/resources/rea
files:
  - jiuwenswarm/channels/web/frontend/src/components/InteractionSlot/InteractionPrompt.tsx
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/ReaSetupPage.tsx
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetup.css
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupProgress.ts
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/types.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/tests/interactionPromptAnswers.test.mjs
  - jiuwenswarm/common/rea_capability.py
  - jiuwenswarm/common/rea_mcp_probe.py
  - jiuwenswarm/common/rea_setup.py
  - jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py
  - jiuwenswarm/resources/rea/capability-cards.json
  - jiuwenswarm/resources/rea/component-manifest.json
  - tests/reaSetupProgress.test.mjs
  - tests/unit_tests/common/test_rea_setup.py
designs: []
design_note: 修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。
---

# macOS REA 干净安装失败与 ask_user 空选择挂起

## 现象与影响

`#7335`：macOS 从“一键安装”继续安装增强能力时，Hopper、网络与固件、脚本与格式失败。
修复过程中曾短暂关闭 Hopper 的 macOS 自动安装，基础安装阶段还提前下载 Frida binding；
PCAP 首选镜像返回 404。页面同时把本地扫描发现误投影为“可用”。

`#7325`：REA 基础环境完成后弹出 `ask_user`，用户不选答案直接点击“下一步/确定”，
会话既不结束也不继续。根因是空选择最终触发“默认选第一项”兜底，前后端等待语义不一致。

修复目标是让 macOS 从干净状态可按能力真实边界安装，同时保持 Windows 现有安装流程和
固定版本 `rea-agents@6.8.0` 不变。

## 关联设计与当前契约

沿用既有“只有 Workswarm 实际 MCP 可调用才是可用”的状态契约。状态仍只使用现有语义：

- 可自动安装但尚未完成：未安装；
- 需要用户安装商业软件、登录、License 或配置外部程序：需配置；
- 平台清单明确不支持：当前不适用；
- 只有安装完成且通过实际验证：可用。

## 根因与修复决策

Hopper 曾按“macOS 手工配置”处理，但 2026-11-30 16:25 用户确认该产品策略应改为自动安装，
旧手工行为被替代。当前 macOS 和 Linux 均允许自动安装：macOS 自动读取 Hopper 官方发布
元数据，下载并校验 DMG，验证代码签名和发布者签名，复制到用户 `Applications`，再自动写入
`HOPPER_LAUNCHER_PATH`。安装器不会自动拉起 GUI；首次 Demo/商业 License 选择由用户在
Hopper 中完成。完成选择后卡片显示“可用”，并通过“查看说明”展示自动配置结果、首次启动
步骤和重新检测提示。Hopper 大卡片只保留卡级“查看说明”，不展示小组件详情；说明弹窗内
提供“打开 Hopper”按钮，复用桌面 App Bundle 启动能力，用户无需自己查找应用位置。
Windows 仍按既有平台清单显示“当前不适用”。

所有用户主动触发的“检测”都携带 `probe_hopper=true`，包括基础环境、增强能力、
取消安装后的检测和错误重试；自动首屏扫描不启动 Hopper GUI。检测时若发现 macOS
本地已有官方 Hopper、但 `mcp.rea.env` 尚未写入启动器，会先自动持久化
`HOPPER_LAUNCHER_PATH`，再在临时 REA MCP 中执行
`open_binary("/usr/bin/true", provider_id="hopper")` 并关闭会话。只有实际探测成功才把
说明切换为“Demo 或商业许可证已完成 / Hopper 已就绪”，避免把“扫描到软件”误当成
“Provider 已连通”。

CI 复核进一步收敛了三个边界：macOS 打开组件单测同时模拟 `sys.platform`，保证 Linux
流水线不会误走本地启动分支；增强能力统计恢复“部分可用”独立计数，使各状态桶之和等于
总数；基础环境检测返回的新诊断与缓存增强快照合并，不再丢失本次 Hopper 就绪结果。
通用 `ask_user` 的最终答案投影也统一为“未作答即跳过”，页签等绕过主按钮的路径不会再
默认选择第一项。

打开动作不接受前端任意路径，只能提交组件 ID；后端要求清单显式声明
`open_supported=true`，并只使用当前 `mcp.rea.env` 中已验证的 `HOPPER_LAUNCHER_PATH`。
macOS 从启动器反推出 `.app` 后通过 `open` 启动，Linux 只启动同一受管/配置启动器；Windows
没有该入口。

macOS Frida binding 属于增强能力，不再在基础安装阶段提前处理。基础安装只下载固定版本
REA，并继续对 macOS npm 子进程设置 `npm_config_ignore_scripts=true`；正式 Frida 增强
组件仍按现有 managed 安装、binding 校验和实际设备探测路径执行。

macOS PCAP 使用镜像中相同的 147,277,050 字节 DMG 和既有 SHA-256。2026-12-03 在
无代理环境按每个源连续下载 10 秒复测：清华约 6.83 MiB/s、南京大学约 4.27 MiB/s、
阿里云约 0.77 MiB/s，Wireshark 官方源读超时。因此 macOS 顺序调整为清华、南京大学、
阿里云，再回退 Wireshark 官方 `2.na`/`1.na`。SHA-256 仍为
`10bd54ccd...623dacbf38`。Windows MSI 下载源、安装器和 source ranking 完全未改。

macOS GitHub 资源在相同条件下复测：直连连接超时，`gh-proxy.com` 对 Kuna 约
28.7 KiB/s、对大多数文件读超时，`ghfast.top` 为 0.22–1.38 MiB/s。进一步对同一
Ghidra 543.3 MiB 文件做至少 10 秒连续读取，`gh-proxy.org` 为 0.68–3.11 MiB/s，
而 `gh-proxy.com` 为 0.11–0.25 MiB/s、`ghfast.top` 返回 403。macOS 因此在 Ghidra
和 JADX 的 GitHub 原始地址上派生 `gh-proxy.org` 并排在首位，随后回退
`ghfast.top`、`gh-proxy.com`；其他下载源顺序不变，Windows 不派生、不注入也不重排
新代理。`gh-proxy.org` 完整下载后的大小和 SHA-256
`ddac49f903da9d5bac833e5cc79395098b9c33cfd3279be5f31bd00387d2d4db` 与清单一致；
所有代理结果仍必须通过清单中的大小和 SHA-256 校验。

macOS Temurin JDK 镜像实际只提供 `21.0.13.1+2`，旧清单的 `21.0.13+9` 在清华镜像
返回 404。macOS x64/arm64 更新为镜像实际文件并固定大小和 SHA-256，清华实测约
3.66 MiB/s；Windows JDK 版本、URL、路径和哈希完全未改。

REA 6.8.0 要求 macOS 12 或更高版本；低版本在写入 MCP 配置前明确失败。`discovered`、
`partial`、`cached` 等本地库存状态一律不能单独把组件提升为可用。只有
`inventory=configured` 且实际可用时才显示“可用”；需配置组件在用户完成配置后仍可转为
“可用”。前端同步移除未使用的 `detected`、`downloaded` 状态、文案和样式，但保留其他模块
自己的 `downloaded` 文案。

后续按用户提供的 Windows 设计原则复核时发现，曾把 `install_supported=false` 全局映射成
“需配置”，导致缺少 Java 前置的 managed Ghidra/JADX/Apktool 也显示“需配置”。这违反
“自动安装模式不可用只能是未安装”。修复后 `install_supported` 不再决定视觉状态：
只有固定的 `manual/manual_license/system` 模式可以产生“需配置”，managed 依赖缺失、
Ghidra provider 未配置等都回到“未安装”。macOS Ghidra 本身是可自动安装组件，Java
可用而 Ghidra 不可用时应显示未安装；Ghidra 能力卡里的同名组件行用于表达安装产物，
不删除该产品分组。

Android 卡片继续按成员聚合：Java 是前置依赖，不参与完成度；JADX/Apktool 缺失但 ADB
实际可用时应显示“部分可用”。能力卡上的“需配置”只可能来自固定人工成员；普通自动成员
不会再把整张卡提升为“需配置”。“未安装”与“当前不适用”恢复使用同一状态图标，避免把
“尚未安装”误画成另一种平台不支持语义。

`ask_user` 的无答案“下一步/确定”改为显式提交
`custom_input=[ASK_USER_SKIPPED]`、`disposition=skipped`，不再回落到第一个选项。
末页提交使用同步覆盖态，避免 React 异步 state 尚未生效而继续读取空答案。

拒绝的方案：

- 不升级 REA 7.x；本次固定版本 `6.8.0` 没有问题。
- 不保留 macOS Hopper 的手工安装主路径；自动下载和启动器配置由 Workswarm 完成，
  仅把无法自动化的 Demo/License 选择留给用户。
- 不把“发现到软件”直接映射为“可用”，也不新增非现有状态。
- 不修改 Windows MSI、Job Object、路径发现、objdump/rizin 或 Frida managed 安装流程。

## 回归证据与适用范围

候选为 `upstream/develop@4df7f865f` 加本次工作区改动，环境为 macOS arm64、Python 3.12.13。

```text
tests/unit_tests/common/test_rea_setup.py
  134 passed

tests/unit_tests/agentserver/test_ask_user_disposition.py
  26 passed

tests/unit_tests/gateway/test_rea_setup_handlers.py
  15 passed

npm run test:rea-setup-progress
  28 passed

npm run test:interaction-slot
  4 passed

npm run build
  passed

git diff --check
  passed
```

覆盖包括 macOS/Linux Hopper 自动安装、macOS 签名 Bundle 落地且不自动打开 GUI、
已配置启动器的 Hopper 验证、说明弹窗启动按钮与路径授权、本机发现但未写入 env 的
Hopper 启动回退及手动检测自动持久化、基础/增强两处检测入口的真实 Provider 探测、
Windows Hopper
仍不适用、Windows PCAP 仍使用原 MSI、macOS PCAP 镜像与哈希、macOS 12 门槛、Frida
不在基础阶段安装、managed 依赖缺失显示未安装、Android 前置排除后显示部分可用、本地库存
不产生可用状态，以及空选择提交 skipped。

真实页面验收使用 `http://localhost:8173/`。分别点击基础环境和增强能力“检测”后，
Hopper 说明均由首次启动指引切换为“Demo 或商业许可证已完成 / Hopper 已就绪，可以开始
分析”；弹窗不显示“组件情况”，只保留两条指引或两条完成结果以及“打开 Hopper”“知道了”
按钮。

## 防错模式与资料同步

平台支持、自动安装支持和首次启动人工步骤是三个独立事实，不能互相推导。可自动安装的
GUI 软件仍可把 Demo/License 选择留给用户，但页面必须通过“查看说明”明确该步骤。
本记录作为本次逻辑的唯一开发记忆，未修改长期 spec。

## 遗留与后续

- 需在干净实例中从“一键安装”实际跑通 macOS 基础与增强能力。
- macOS Cutter、objdump 等仍按既有“需配置”路径处理，不在本次扩大自动安装范围。
- `#7325`、`#7335` 是否关闭应以真机验收和 Issue 状态为准，本记录不直接宣称关闭。
