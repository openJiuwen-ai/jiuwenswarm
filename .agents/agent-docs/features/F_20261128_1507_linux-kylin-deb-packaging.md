---
id: F_20261128_1507_linux-kylin-deb-packaging
title: Linux（麒麟 V10 arm64）Electron 壳分支与 deb 打包链路
type: F
author: joker320
author_email: 1289657568@qq.com
modules:
- jiuwenswarm/channels/desktop/electron
- scripts
- scripts/linux
- docs/zh
files:
- jiuwenswarm/channels/desktop/electron/main.cjs
- jiuwenswarm/channels/web/frontend/public/logo.png
- scripts/build-linux-deb.sh
- scripts/build-runtimes.sh
- scripts/jiuwenswarm.spec
- scripts/jiuwenswarm_exe_entry.py
- scripts/verify_gateway_extensions_bundle.py
- scripts/linux/README.md
- scripts/linux/install-python313.sh
- scripts/linux/requirements-python-runtime.txt
- docs/zh/desktop-electron-packaging.md
- tests/unit_tests/test_desktop_electron_contract.py
- .gitignore
designs: []
design_note: 依据仓外内部打包迁移评估落地；该评估含受限环境与客户定制信息，不入库、不在本文引用其名称或章节号，故本特性无独立仓内 D 编号。
---

# Linux（麒麟 V10 arm64）Electron 壳分支与 deb 打包链路实施归档

## 关联依据

- 日期：2026-11-28（Asia/Singapore）。
- 目标：让上游 Electron 壳获得 Linux 平台分支，并新增一条麒麟 V10 arm64 可双击安装的
  deb 打包链路，与既有 Windows/macOS 链路并列。
- 契约：桌面运行时行为落在 `docs/zh/desktop-electron-packaging.md` 的「Linux（麒麟）平台分支」
  与「Linux（麒麟）deb 打包」两节；打包脚本单一来源约束由
  `tests/unit_tests/test_desktop_electron_contract.py` 钉住。
- 平台红线：mac/win 路径零改动，所有 Linux 行为收敛在 `process.platform === 'linux'`
  分支与独立的 `build-linux-deb.sh` / `scripts/linux/` 内。

## 实际实现与开发决策

分两块落地，每块可独立 cherry-pick：

**A 块（壳的 Linux 分支，`main.cjs`）**——把受限 Linux 桌面（麒麟 V10 arm64）实机验证过的
行为在**上游壳内**重新实现，不引入任何自研壳：

- Chromium 开关：`--disable-gpu` + `disableHardwareAcceleration()`、`--disable-dev-shm-usage`、
  `--no-zygote`，并把 `TMPDIR` 落进用户数据目录。两条禁令写进注释与契约测试：
  `--no-sandbox` 只能由启动器命令行传（沙箱初始化早于 `appendSwitch`）；`--disable-gpu`
  之后禁止再配 `--disable-software-rasterizer`（否则无渲染后端）。
- `resolveIconPath` 在 linux 取 `logo.png`（退回 `logo.svg`），X11 托盘不认 ico/icns；
  新增 `public/logo.png`（由 `logo.svg` 渲染，非客户 logo）。
- 托盘与关窗：叉号固定收托盘；托盘唤回防闪屏（零透明 show → 双 RAF 出帧 → 恢复不透明，
  250ms 兜底，「已可见且未最小化只 focus」守卫）；`before-quit` 置 `quitRequested` 放行真退出。
- 孤儿进程收割 `sweepLinuxServiceOrphans`：POSIX 进程组信号之外，按 `/proc` 进程树 +
  命令行特征（`--desktop-run-*`、`--extension-recovery-sidecar`）整族清扫；特征路要求
  `/proc/<pid>/environ` 含本次启动的 `recoverySessionId` 认主，避免误杀同特征的 Python
  桌面 / dev 实例。`terminateService` 改为在 `terminateServiceTree` 之后兜底调用清扫。
- 单实例锁失败在 linux 硬退出 `process.exit(0)`（`app.quit()` 异步，第二实例会整套启动并占端口组）。
- Linux 托盘只有 `click`（无 double-click），单击唤回。

**B 块（deb 打包链路，`build-linux-deb.sh` + `scripts/linux/` + 共享模块扩展）**：

- `build-runtimes.sh` 增 `resolve_node_platform`（Darwin→darwin / Linux→linux），
  `resolve_node_arch` 补 `arm64|aarch64→arm64`、`x86_64→x64`，下载 URL 用平台名拼接。
  Node 解析/绑定仍是单一来源，deb 脚本 source 它、禁止复制实现（契约测试钉住）。
- `jiuwenswarm_exe_entry.py` 增 linux 分支，与 Windows 同约定在
  `<exe 目录>/runtime/node-runtime/bin` 找内置 Node 并前置 PATH。
- `scripts/linux/`：`requirements-python-runtime.txt`（内置 Python 运行时依赖，只留通用包）、
  `install-python313.sh`（构建机源码编译 3.13 到 /usr/local，`--enable-shared` 配合 libpython 捆绑）、
  `README.md`（构建机前置、vendor 三运行时约定、开关、验收）。

**C 块（麒麟 V10 SP1 aarch64 真机验证修复轮，2026-12-05 续写）**——真机全流程跑通
`build-linux-deb.sh`（exit 0，产出 `jiuwenswarm_<version>_arm64.deb`）过程中修复的确定性问题，
每项均有实机复现与验证：

- **打包链路阻断项**：删除对不存在的 `scripts/write_build_info.py` 的调用（build metadata 由
  spec 内 `write_build_metadata` 自产）；`npm ci` 后补 electron `install.js` 兜底（新版 electron
  npm 包不带 postinstall，与 macOS 链路同款）；Linux verifier 清单剔除
  `verify_computer_use_bundle.py`（CUA 原生驱动无 Linux 实现，冻结态 `cua_config` 对 linux
  返回 `unsupported_platform`，必失败）；捆绑 Node 装 `@playwright/cli` 时前置 `node-runtime/bin`
  到 PATH（否则 npm 全局 prefix 跟随构建机 Node）；`dpkg-deb -c | head` 补 `|| true`（SIGPIPE 在
  pipefail 下把成功构建标成失败）；Key paths grep 修复 `\$INSTALL_DIR` 转义与 DEBIAN/ 分支；
  vendor 目录命名 aarch64→arm64（对齐 `dpkg --print-architecture` 与 `build-runtimes.sh`
  归一化）；README 补 `ELECTRON_MIRROR` 说明；`.gitignore` 忽略 Linux vendor 运行时。
- **主二进制重命名**：Electron `app.isPackaged` 以二进制 basename ≠ "electron" 判定打包态；
  保持原名则壳跳过 loopback CDP 端口分配、启动即抛 "must be started through launch.cjs"。
  staged 二进制重命名为 `$BUILD_DISPLAY_NAME`（WorkSwarm），launch.sh / chmod / Key paths 同步。
- **rea_setup 冻结缺失**：该 Gateway 扩展按路径加载并在 `bind_web_channel` 内懒导入
  `jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers`；`jiuwenswarm.gateway` 是 PEP 420
  命名空间包，PyInstaller 不可见 → spec 增 hiddenimport，verifier 清单同步（缺模块构建期即失败）。
- **Wayland 图标别名**：合成器按 app_id（= package.json name）匹配 `<app_id>.desktop` 取图标；
  安装 `NoDisplay=true` 别名入口，`ELECTRON_APP_NAME` 单一来源派生，不写 StartupWMClass。
- **显示缩放**：麒麟把缩放做在 X11 层（会话 Xft.dpi），原生 Wayland ozone 只认合成器输出缩放
  （麒麟配 1）→ 整界面 1 倍渲染过小。launch.sh 强制 `--ozone-platform=x11`（纯 X11 会话无副作用）。
- **bash 工具冻结态假成功**（本轮最深的一处）：core 的 POSIX 进程组守护以
  `[sys.executable, -I, -S, _posix_command.py, ...]` 重入冻结体，而冻结态 sys.executable 是后端
  二进制、辅助脚本不落盘 → 每条 shell 命令变成"后端自启 + 静默 exit 0"（空输出、无副作用）。
  同根因还覆盖 exec_cli `[exe, -u, -c, code]`、code_graph 预载、personal_context
  `[exe, helper.py]` 三类重入。修复：exe 入口剥除无操作解释器开关（`-u/-I/-S` 等）、新增 `-c`
  模拟分支（先于 .py 扫描判定）、未识别形态 stderr 留痕（退出码保持 0 兼容）；spec 将
  `_posix_command.py` 与 personal_context 两个 helper 按包内相对路径落盘（runpy 分支要求文件
  真实存在，`with_name` 相邻引用可命中）。

**C 块与上游 !11561 的撞车裁决**（合并 `upstream/develop` 488 提交时）：上游 `383600e82`
用早期分发 `_dispatch_core_posix_command()`（严格校验 `-I -S` 与 `_MEIPASS` 路径，失败写启动
诊断）修了同一个守护假成功问题。裁决为两套并存、职责互补：

- 守护形态由上游早期分发处理（更严格、有错误留痕）；本分支的剥开关/`-c` 模拟/兜底留痕
  覆盖其余重入形态（exec_cli、code_graph、personal_context）。
- spec 去重：`_posix_command.py` 只保留上游 POSIX-guarded 收集（带构建期校验）；本分支保留
  personal_context 两个跨平台 helper 的收集，并补同款构建期校验（防上游包结构调整后静默退化）。
- `_run_inline_code` 的 SystemExit 改为原样上抛（不再显式捕获）：与真实 `python -c` 退出语义
  一致（int 保值、None 为 0、str 打印后为 1），同时满足上游入口契约（exe_entry 不得引用
  SystemExit 名，`test_exe_startup_error_reporting` 钉住 import 期安全）。
- `JW_START_NEW_SESSION=0` 从无条件改为**仅麒麟生效**（launch.sh 检测 `/etc/kylin-release`
  或 os-release 含 kylin）：合并后守护在冻结态已可用，关闭理由变为"每条 shell 命令多一次
  后端 bootloader 冷启动，麒麟 ARM 上开销不可接受"；非麒麟 Linux 保留守护的进程组整树杀语义。
  契约测试钉住条件式形态，禁止退回无条件 export。

## 与设计评估的偏差（关键）

1. **deb 布局改用 `electron/resources/{app,backend}`**：上游壳打包态按
   `process.resourcesPath/{app,backend}` 查找（`main.cjs` 第 225 行 `backendDir`），Linux 上
   `resourcesPath` 即 `electron/resources`。故壳与后端放进 Electron 的 `resources/` 子树，
   **不是**原评估设想的 `/opt/jiuwenswarm/{electron,app,backend}` 扁平布局。运行时仍捆在
   `backend/runtime/{node,python,pandoc}`，与冻结入口约定对齐。
2. **postinst 不再 seed 用户 config.yaml**：上游壳打包态会调
   `--desktop-prepare-runtime-workspace`，运行时首启自行按 resources 里的模板 seed 配置且
   不覆盖既有配置。原评估的 postinst 写 config 是为定制配置服务，社区版删除该步，避免升级
   覆盖用户手改配置。
3. **社区单变体 → control 不写 Replaces/Conflicts/Breaks**：原评估的双变体（stable/preview）
   与 `Replaces` 替换关系不进社区；单变体无历史包需替换。`Conflicts`/`Breaks` 仍**禁止**
   （aptdaemon 双击安装链路真机实测：Conflicts 命中即依赖解析失败且无有用报错，Breaks 触发
   dpkg #0200「不允许反配置」）。
4. **数据目录默认 `~/.jiuwenswarm`**：launch.sh 的 `JIUWENSWARM_DATA_DIR` 默认走社区目录，
   非定制目录。
5. **删除的定制项**：卸载前的 GUI 确认对话框、随包分发的密钥环境文件、定制登录页、
   旧定制包迁移清理脚本均不进社区链路（功能性描述，不复现其文件名）；麒麟安全标记
   `kysec_set` 由强制降级为 `command -v` 守卫的可选步（非麒麟构建机无此命令即跳过）。
6. **就绪信令无需改动**：核对确认上游壳的就绪判定是端口探测（`waitForTcp`/`waitForHttp`），
   非 stdout 分块正则，`launch.cjs` 只分配 CDP 端口。原评估列的「就绪信令」项因此为空改动。

## 已知遗留（本次未做）

1. **合并后未真机复验**：原「未冒烟」遗留已由 C 块真机验证关闭（2026-12-05，麒麟 V10 SP1
   aarch64 构建 exit 0 + 双击安装验收）。但合并 `upstream/develop`（488 提交，含
   `pyproject.toml`/`uv.lock` 更新）与其后两个修复提交之后，**尚未在麒麟真机重新构建复验**；
   构建机须先 `uv sync` 再跑全链路。
2. **麒麟关闭守护的进程树杀语义**：`JW_START_NEW_SESSION=0`（仅麒麟）后走标准 subprocess，
   取消/超时只杀直接子进程，`/bin/sh -c` 的孙进程树可能残留孤儿。上游早期分发已让守护在
   冻结态可用，若麒麟实测冷启动开销可接受，可移除该开关换回整树杀。
3. **麒麟检测标记待真机复核**：launch.sh 用 `/etc/kylin-release` 存在或 os-release 含 kylin
   判定；需在目标机确认标记实际在位（`uname -r` 的 `.ky10.` 可作第三标记加固）。
4. **`-u` 无缓冲语义未完全兑现**：Linux 下 stdout 被 PIPE 捕获时为块缓冲，`-c` 代码流式输出
   按块到达，超时被 kill 时尾部输出会丢（正常退出无损）。可在剥开关时记录 `-u` 并
   `reconfigure(line_buffering=True)`。
5. **TUI 原生二进制与 office-addin 未捆绑**：macOS 链路会用 bun 构建 `jiuwenswarm-tui` 并
   打进 .app；deb 链路本次未做（与原麒麟链路一致）。若社区需要 TUI 通道或 Office 加载项，
   需另补 linux 构建步。
6. **Python 运行时自包含的脆弱点**：路线 A 依赖构建机 `/usr/local/lib/python3.13` 与
   `libpython3.13.so.1.0` 在位；缺失时脚本仅 WARN，产物在目标机可能静默退回系统 Python。
   路线 B（预建 venv 直拷）为兜底。vendor 准备见 `scripts/linux/README.md`。

## 验证

- `node --check jiuwenswarm/channels/desktop/electron/main.cjs`：通过。
- `bash -n scripts/build-linux-deb.sh`：语法通过；脚本已 `chmod +x`（含 `install-python313.sh`）。
- `tests/unit_tests/test_desktop_electron_contract.py`：初版 47 passed；C 块后 **48 passed**，
  含新增 `test_electron_linux_branch_carries_verified_shell_behaviors`、
  `test_linux_deb_packaging_invariants`（ozone/图标别名/麒麟条件式守护开关钉桩）、
  `test_linux_frozen_entry_binds_bundled_node_runtime`、
  `test_frozen_entry_emulates_python_reinvocation`（重入形态覆盖与分发顺序钉桩），
  并把 `build-linux-deb.sh` 纳入「运行时绑定单一来源」共享模块测试。
- 合并上游后：`test_desktop_electron_contract.py` + 上游
  `test_frozen_core_posix_command.py` + `test_exe_startup_error_reporting.py`
  共 **66 passed**；`node --check main.cjs`、`py_compile` 冻结入口与 spec 均通过。
- **真机验证**（2026-12-05，麒麟 V10 SP1 aarch64）：`build-linux-deb.sh` 全链路 exit 0，
  产出 `jiuwenswarm_0.2.9.beta5_arm64.deb`；`dpkg-deb -I/-c` 核对元数据、root/root 属主与
  关键路径；目标机双击安装、图标/菜单启动、登录进前端验收通过；C 块各修复项均实机复现后修复。
- `jiuwenswarm_exe_entry.py` AST 解析通过（linux 分支不破坏冻结入口）。
- 红线自检：对全部新增/改动文件跑客户定制串 `grep -riE`（覆盖客户品牌名、客户专属安装/数据
  目录、业务包族、定制登录态与安全护栏项、旧包清理与定制卸载 GUI 等敏感 token），**零命中**。
  本文档亦不复现这些 token，避免自身成为命中源。
- postinst 的 `[ -z "$uid" ] || [ "$uid" = "0" ] && return 0` 在 `set -e` 下的 AND-OR 行为
  已用 sh/dash/bash 实测：合法 uid 继续、空/0 提前 return、整脚本 exit=0，不触发中途退出。
- **未做**（见遗留 1）：合并 `upstream/develop` 与两个修复提交之后的麒麟真机重新构建复验。
