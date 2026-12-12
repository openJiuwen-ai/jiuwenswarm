---
id: F_20261202_1526_linux-arm64-electron-deb
title: Linux arm64 Electron 安装包与 UOS 20 验收
type: F
author: jackma547
author_email: hjh158642263@gmail.com
modules:
  - scripts
  - jiuwenswarm/channels/desktop/electron
  - tests/unit_tests
files:
  - scripts/build-linux-deb.sh
  - scripts/build-electron-linux.sh
  - scripts/electron-linux.Dockerfile
  - scripts/electron-linux.Dockerfile.dockerignore
  - scripts/linux/stage-desktop.sh
  - scripts/linux/desktop-shortcuts.sh
  - scripts/linux/workswarm-launcher.sh
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - tests/unit_tests/test_workswarm_linux_launcher.py
  - tests/unit_tests/test_workswarm_linux_install_scripts.py
  - docs/zh/desktop-electron-packaging.md
  - CODEREVIEWER
designs: []
design_note: 按已确认的 UOS 20 arm64 交付任务扩展既有 Electron 打包流程。
---

# Linux arm64 Electron 安装包与 UOS 20 验收

## 目标

为 UOS 20（Debian 10 基线，glibc 2.28，arm64）提供可双击安装、安装后直接使用的 Electron 桌面版 deb。macOS、Windows 与 Web 的行为保持不变。

## 构建

- 入口：`bash scripts/build-linux-deb.sh [--revision N] [--reuse-frontend] [--host HOST] [--dest DIR]`。默认在宿主机以 `ELECTRON=true` 重建前端和 Office 窗格，按 `jiuwenswarm/channels/desktop/electron/package.json` 锁定的版本下载 Electron arm64 ZIP，再以 `ELECTRON_VERSION` 构建参数执行 `scripts/electron-linux.Dockerfile`。镜像产物先导出到 `build/` 下的空临时目录，恰好一个非空 deb 才移入 `dist/`，否则报错退出，不会误取 `dist/` 中的旧包。可选用 scp 上传到目标机。
- Dockerfile 基于 `debian:buster` arm64（glibc 2.28），内置 uv Python 3.11 与 Node，执行 `scripts/build-electron-linux.sh`：`uv sync`，PyInstaller 冻结后端，组装 Electron、前端、MCP、Node 运行时与 TUI，最后用 `dpkg-deb` 打包。Electron ZIP 按 npm 发行校验表核对，版本与 `package.json` 不符时校验失败。
- Python 3.11 解释器单独成层；uv 与 npm 下载缓存使用 BuildKit 缓存挂载，源码变化后重建只重跑安装与打包，不再重新下载依赖。
- `DEB_REVISION` 可选，例如 `1` 生成 `0.2.9~beta5-1`，用于同上游版本的重打包升级。
- Dockerfile 专属 ignore 文件只额外放行前端 dist 与 `electron-v*-linux-arm64.zip`，仓库根 `.dockerignore` 不变。
- `Depends` 覆盖 Electron 直接链接的库与运行时加载的 `libnotify4`、`libsecret-1-0`、`libxtst6`、`libuuid1`，以及打开链接和文件所需的 `xdg-utils`；包名已在 Debian buster arm64 源中核对。
- Apple Silicon 宿主上原生构建，基础层命中缓存时约 15 分钟。

## 安装布局

- 应用位于 `/opt/<显示名>`，`/usr/bin/<可执行名>` 链接到启动器，菜单入口使用 hicolor 图标和实测的 `jiuwenswarm-electron` 窗口类。
- `chrome-sandbox` 以 root:root、4755 写入 deb 文件元数据（staging 时设置模式，`dpkg-deb --root-owner-group` 统一属主），dpkg 解包时会应用本机 `dpkg-statoverride`；postinst 不再修改其权限，升级不会撤销管理员的覆盖。
- 菜单与桌面名称为显示名（`WorkSwarm`），不附加后缀。
- 安装时按普通用户的 XDG 桌面目录（回退到 `Desktop`、`桌面`）以该用户身份创建快捷方式，写入包标记，并在用户目录 `~/.local/share/desktop-shortcuts/` 记录已创建。已有记录时升级不重建，用户删除的快捷方式不会重新出现；卸载删除带包标记的快捷方式和记录，因此先卸载再安装（包括 dpkg 的 config-files 状态）会重新创建。不动用户自己的同名文件。
- 安装时没有任何桌面目录则不写记录，桌面目录出现后的下次升级仍会创建一次。写入快捷方式失败（例如桌面目录只读）时删除残留文件且不写记录，下次升级重试。记录内容为本包实际创建的路径（用户同名文件时为空）；卸载检查该路径与全部候选目录（XDG、`Desktop`、`桌面`），用户在安装后改过桌面目录也能删掉本包的快捷方式；记录无论有无桌面目录都会清除。
- 菜单项源目录作为参数传给以用户身份运行的脚本段，安装期逻辑因此可以在单元测试中直接执行。

## 启动器（仅 Linux 包）

- VMware 来宾的 GLES3 初始化失败，启动器在该虚拟化类型下追加 `--disable-gpu`。
- Deepin/DDE 的 Wayland 会话有 `DISPLAY` 时，默认添加 `--ozone-platform=x11`，通过 XWayland 使用桌面缩放和系统中文输入法。显式 `--ozone-platform` 优先；其次取 `WORKSWARM_OZONE_PLATFORM`，其中 `auto` 交由 Electron 选择。
- X11/XWayland 取 `_NET_WORKAREA`（覆盖整个虚拟桌面）与 xrandr 主显示器（无 primary 时取第一个已连接显示器）的交集作为工作区，多屏时不会按拼接后的宽度计算；只有其一时直接使用，两者皆无时回退 xdpyinfo。桌面倍率依次取 GDK、Qt、Xft DPI、Deepin 设置，Deepin 桌面优先于 Xft DPI 读取自身设置。取桌面倍率、工作区宽/1100、高/760 三者的最小值，向下保留两位；低于 0.60 时省略参数，桌面倍率与结果都为 1 时也省略。桌面倍率高于 1 而被工作区压到 1.00 时显式传 `1.00`，否则 Electron 会自行按桌面倍率放大。原生 Wayland 有 `DISPLAY` 时仅在窗口放不下时缩小，无 `DISPLAY` 时跳过自动探测。显式倍率参数优先于 `WORKSWARM_SCALE_FACTOR`；后者可指定倍率或用 `0`、`off` 禁用自动缩放。
- 启动器的目标可执行名在打包时按构建配置替换。
- 模拟结果：1024×728 取 0.93，1366×728 取 0.95，系统倍率为 1 时，1366×768 与 1920×1080 不追加倍率参数，2560×1440 在系统倍率 2 时取 1.89。

## Electron 主进程

`main.cjs` 按平台选择窗口图标：win32 用 `logo.ico`，linux 用 `logo.png`，darwin 用 `logo.icns`。macOS、Windows 的查找路径与原实现一致；开发目录下的两级兜底统一经 `frontendDir()` 拼接，路径与原相对路径相同。

## 冻结后端修复

- POSIX shell 静默空操作（冻结入口未分发 Core 的 `_posix_command.py`）由 develop 已合入的 Core POSIX helper 分发修复覆盖，Linux 包沿用该实现，不另行修改入口。
- 管理适配器通过 `import_module()` 懒加载，冻结包缺少其中 4 个模块，导致管理请求失败；develop 新增的 `speech` 扩展依赖的模块也不在冻结包内，Gateway 启动即退出、桌面端停在“加载配置中”。本 PR 不改 spec：`speech_handlers` 已由 develop 的 `5efae5f9f`（fix(packaging): 补齐语音和全双工冻结依赖）声明，本分支已基于其后的 develop；管理适配器由 #14753（Issue #14752，B 文档 `B_20261202_1713_frozen-management-adapter-imports`）声明。**#14753 合入前，本 PR 单独构建的 deb 中 WebUI 分发与语音任务的管理请求返回 BAD_REQUEST**，验收包叠加了该修复。macOS、Windows 冻结包共用同一 spec，同样受影响。

## 检视意见处理（PR #14390）

jw-review（1 条建议、5 条 P3）与 dev-reviewer（3 条 Nice to Have）的处理：

- **Depends 未闭环（建议）**：已补齐，见“构建”。原先只在 F 文档遗留中声明，dpkg 在精简系统上会报告安装成功而启动时缺库。
- **`ls | head` 在 `pipefail` 下静默退出（P3）**：改为导出到空临时目录并检查恰好一个产物。这同时消除了按修改时间选包可能取到 `dist/` 旧包的问题。
- **源码 `COPY` 早于依赖安装（P3）**：依赖安装在构建脚本内部，与源码在同一步骤，单纯调换 `COPY` 顺序无效。改为解释器独立成层、下载缓存挂载。没有把 `uv sync` 拆到源码之前：项目以本地路径依赖 `packages/jiuwenswarm-tui`，拆分后该层仍随源码失效。
- **桌面目录不存在时不清理 stamp（P3）**：已修复，并补充回归测试。修复前的脚本在该场景下残留记录已复现。
- **安装期脚本无自动化覆盖（P3）**：新增 `tests/unit_tests/test_workswarm_linux_install_scripts.py`，覆盖 stage 产物、以用户身份运行的快捷方式逻辑（XDG/回退目录、记录、用户同名文件与符号链接、移动桌面目录后卸载、无桌面目录卸载）以及维护脚本外层对用户的筛选和单用户失败不中断。
- **Electron 版本三处硬编码（NT-001）**：改为以 `package.json` 为唯一来源。
- **`resolveIconPath` 兜底写法不一致（NT-003）**：已统一使用 `frontendDir()`。
- **桌面文件名双后缀（NT-002，不改）**：`com.workswarm.desktop.desktop` 是“应用 ID + `.desktop`”的反向域名形式，符合 Desktop Entry 规范对文件名的建议。改名后已安装机器升级时，旧名快捷方式不带新标记、不会被清理，桌面会出现两个快捷方式。
- 新增文件在 `CODEREVIEWER` 中登记给现有构建脚本与 `jiuwenswarm/channels/desktop/` 的负责人，PR 可自动分派检视。

### Codex 检视（2026-12-08，`codex review --base primary/develop`）

- **P1 依赖修复合入前不应交付**：成立，见“冻结后端修复”。`speech_handlers` 已随 develop `5efae5f9f` 合入；管理适配器由 #14753 交付，本 PR 不重复声明以免冲突，并在 PR 描述中标明依赖。#14753 合入后需用未叠加改动的提交重新构建验收。
- **P2 postinst 覆盖 `dpkg-statoverride`**：成立，已改为文件元数据，见“安装布局”。staging 模式与 postinst 内容由单元测试覆盖；容器中设置 statoverride 为 0755 后安装与重装均保持 0755（见“验证”）。
- **P2 迁移旧 `workswarm-uos` 的占锁说明**：成立，已写入用户安装说明。
- **P2 `_NET_WORKAREA` 覆盖整个虚拟桌面**：成立，已与主显示器取交集；新增两块 1024×900 并排显示器的用例（修复前不传倍率，修复后 0.93）。
- **P2 被压到 1.00 时未显式传参**：成立；原测试把“GDK_SCALE=2、工作区 1100×760”期望为不传参数，已改为 `1.00`。
- **P2 卸载找不到改名前的桌面目录**：成立，记录中保存实际路径；新增从 `~/工作台` 改为 `~/新桌面` 后卸载的用例。
- **P3 写入失败仍记为已安装**：成立，失败时不写记录并清理残留；新增只读桌面目录用例。
- 以上新增用例在修复前的脚本上均失败（启动器 3 项、快捷方式 4 项），修复后通过；启动器另在 `debian:buster` 的 dash + mawk 下复核了多屏、1.00 与 1 倍三种情形。

## 验证

- 包内 arm64 ELF 未发现高于 GLIBC_2.28、GLIBCXX_3.4.25、CXXABI_1.3.11 的符号依赖。
- Debian Buster arm64 容器：dpkg 安装、升级、卸载、purge 通过；多个用户及自定义 XDG 目录下的快捷方式创建、升级后不重建、卸载保留用户同名文件均符合预期。
- UOS 20 专业版（VMware，1024×768）：双击安装后 Electron 主界面显示中文，Web、Agent、Gateway 服务就绪，`/api/v1/auth/status` 返回 200；启动器选择 0.93，窗口完整落在工作区内；系统输入法可切换；Agent `bash` 工具可执行命令并在指定目录运行。
- UOS 20 专业版（VMware）上将 `0.2.9~beta5-3` 覆盖安装到旧版本后：菜单名称为 `WorkSwarm`；桌面快捷方式带 `X-Package-Shortcut` 标记，并已写入每个用户的 stamp 文件；Gateway 监听 19000，启动后没有新的 startup failure，Agent 日志中没有 `ModuleNotFoundError` 或 `BAD_REQUEST`；Agent `bash` 能执行命令、管道、非零退出码和 `python3`。
- UOS 20 真机（Deepin Wayland，2880×1920，桌面倍率 2）上，旧版因窗口放得下而省略倍率参数，Electron 使用原生 Wayland，实测页面 DPR 为 1。新启动器在同机工作区 2880×1839 的 `echo` 演练输出 `--ozone-platform=x11 --force-device-scale-factor=2.00`。安装 `0.2.9~beta5-4` 后从桌面无参数启动，人工确认显示大小与系统一致、系统中文输入法可用、配置加载完成；页面 DPR 未在该版本上复测。
- 定向单元测试：启动器、冻结子进程打包、桌面契约及受影响的打包回归测试通过。
- 检视修改后（2026-12-07，基于最新 develop，叠加独立 PR 的 spec hidden imports 修复）：
  - 单元测试：`test_workswarm_linux_install_scripts.py`、`test_workswarm_linux_launcher.py` 与引用 `main.cjs` 的桌面契约等测试共 112 项通过（macOS 宿主，项目完整环境）。修复前的快捷方式脚本在“无桌面目录卸载”场景残留记录，已复现。
  - 构建：Apple Silicon 宿主 `bash scripts/build-linux-deb.sh --revision 6` 产出 `workswarm_0.2.9~beta5-6_arm64.deb`，前端复用后用时 12 分 29 秒；`Depends` 含新增的 5 项。首次构建因 gitcode 拉取 agent-core 时连接中断失败，重试时已下载的 PyPI 包取自缓存挂载。
  - 干净 `debian:buster` arm64 容器安装验收 27 项全部通过：apt 安装并解析依赖；`/usr/bin/workswarm` 链接、`chrome-sandbox` root:root 4755、菜单项；`Desktop` 与中文 XDG 桌面用户的快捷方式及属主，无桌面目录用户不写记录；ELF 符号不超过 GLIBC 2.28 / GLIBCXX 3.4.25 / CXXABI 1.3.11；Electron 与后端 ldd 无缺失库；`--version` 正常；按 Electron 顺序启动后 AgentServer 监听 18092、Gateway 监听 19000 且持续运行，服务日志无 `ModuleNotFoundError` 或 `BAD_REQUEST`；卸载删除带标记的快捷方式与记录并保留用户同名文件，purge 清空 `/opt/WorkSwarm`。
  - 未覆盖：本轮未在 UOS 真机或虚拟机上复测图形界面；容器验收不含显示与输入法。
- Codex 检视修改后（2026-12-08）：
  - 构建：`0.2.9~beta5-7`，前端重建，用时 10 分 05 秒；叠加 #14753 与 `speech_handlers` 声明（后者此后已随 develop `5efae5f9f` 合入）。本 PR 的脚本与已推送提交逐字一致。
  - 干净 `debian:buster` arm64 容器验收 34 项全部通过：在上一轮 27 项基础上，新增包元数据中 `chrome-sandbox` 为 `-rwsr-xr-x root/root`、postinst 不涉及 `chrome-sandbox`、记录内容为实际创建的快捷方式路径，以及 `dpkg-statoverride --add root root 0755` 后 apt 安装与 `--reinstall` 均保持 0755。
  - 冻结后端 PYZ：`webui.adapter`、`video_task.server_adapter`、`management.adapter`、`jiuwenmate.web_adapter`、`speech_handlers` 均存在。
  - 未覆盖：未发起真实 WebUI 管理请求，适配器可用性以 PYZ 模块存在与服务日志无 `ModuleNotFoundError`/`BAD_REQUEST` 为证据；未在 UOS 真机复测图形界面。

## 遗留

- macOS、Windows 冻结包需确认新增的 hidden imports 构建正常。
- Agent `bash` 工具在 Debian 系发行版默认使用 dash，需在 core 或工具装配层单独处理。
- UOS 20 真机上旧包 `workswarm-uos` 卸载后，其用户级 `workswarm.service` 仍在运行并持有 `~/.jiuwenswarm/.gateway.lock`；新包 Gateway 因工作区已被占用而退出，桌面端停在“加载配置中”。本次手动执行 `systemctl --user stop workswarm.service` 后恢复；确认与停止步骤已写入 `docs/zh/desktop-electron-packaging.md` 的安装说明（中英文）。待处理：桌面端在 Gateway 因工作区占用退出时给出明确提示，安装时检测仍在运行的旧服务。