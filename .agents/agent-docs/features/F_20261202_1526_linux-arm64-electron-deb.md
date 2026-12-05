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
designs: []
design_note: 按已确认的 UOS 20 arm64 交付任务扩展既有 Electron 打包流程。
---

# Linux arm64 Electron 安装包与 UOS 20 验收

## 目标

为 UOS 20（Debian 10 基线，glibc 2.28，arm64）提供可双击安装、安装后直接使用的 Electron 桌面版 deb。macOS、Windows 与 Web 的行为保持不变。

## 构建

- 入口：`bash scripts/build-linux-deb.sh [--revision N] [--reuse-frontend] [--host HOST] [--dest DIR]`。默认在宿主机以 `ELECTRON=true` 重建前端和 Office 窗格，下载与 Dockerfile 一致版本的 Electron arm64 ZIP，再执行 `scripts/electron-linux.Dockerfile`，产物输出到 `dist/`。可选用 scp 上传到目标机。
- Dockerfile 基于 `debian:buster` arm64（glibc 2.28），内置 uv Python 3.11 与 Node，执行 `scripts/build-electron-linux.sh`：`uv sync`，PyInstaller 冻结后端，组装 Electron、前端、MCP、Node 运行时与 TUI，最后用 `dpkg-deb` 打包。Electron ZIP 按 npm 发行校验表核对。
- `DEB_REVISION` 可选，例如 `1` 生成 `0.2.9~beta5-1`，用于同上游版本的重打包升级。
- Dockerfile 专属 ignore 文件只额外放行前端 dist 与 Electron ZIP，仓库根 `.dockerignore` 不变。
- Apple Silicon 宿主上原生构建，基础层命中缓存时约 15 分钟。

## 安装布局

- 应用位于 `/opt/<显示名>`，`/usr/bin/<可执行名>` 链接到启动器，菜单入口使用 hicolor 图标和实测的 `jiuwenswarm-electron` 窗口类。
- postinst 将 `chrome-sandbox` 设为 root:root、4755。
- 菜单与桌面名称为显示名（`WorkSwarm`），不附加后缀。
- 安装时按普通用户的 XDG 桌面目录（回退到 `Desktop`、`桌面`）以该用户身份创建快捷方式，写入包标记，并在用户目录 `~/.local/share/desktop-shortcuts/` 记录已创建。已有记录时升级不重建，用户删除的快捷方式不会重新出现；卸载删除带包标记的快捷方式和记录，因此先卸载再安装（包括 dpkg 的 config-files 状态）会重新创建。不动用户自己的同名文件。

## 启动器（仅 Linux 包）

- VMware 来宾的 GLES3 初始化失败，启动器在该虚拟化类型下追加 `--disable-gpu`。
- Deepin/DDE 的 Wayland 会话有 `DISPLAY` 时，默认添加 `--ozone-platform=x11`，通过 XWayland 使用桌面缩放和系统中文输入法。显式 `--ozone-platform` 优先；其次取 `WORKSWARM_OZONE_PLATFORM`，其中 `auto` 交由 Electron 选择。
- X11/XWayland 按 `_NET_WORKAREA`、xrandr、xdpyinfo 的顺序取工作区像素。桌面倍率依次取 GDK、Qt、Xft DPI、Deepin 设置，Deepin 桌面优先于 Xft DPI 读取自身设置。取桌面倍率、工作区宽/1100、高/760 三者的最小值，向下保留两位；倍率为 1 或低于 0.60 时省略参数。原生 Wayland 有 `DISPLAY` 时仅在窗口放不下时缩小，无 `DISPLAY` 时跳过自动探测。显式倍率参数优先于 `WORKSWARM_SCALE_FACTOR`；后者可指定倍率或用 `0`、`off` 禁用自动缩放。
- 启动器的目标可执行名在打包时按构建配置替换。
- 模拟结果：1024×728 取 0.93，1366×728 取 0.95，系统倍率为 1 时，1366×768 与 1920×1080 不追加倍率参数，2560×1440 在系统倍率 2 时取 1.89。

## Electron 主进程

`main.cjs` 按平台选择窗口图标：win32 用 `logo.ico`，linux 用 `logo.png`，darwin 用 `logo.icns`。macOS、Windows 的查找路径与原实现一致。

## 冻结后端修复

- POSIX shell 静默空操作（冻结入口未分发 Core 的 `_posix_command.py`）由 develop 已合入的 Core POSIX helper 分发修复覆盖，Linux 包沿用该实现，不另行修改入口。
- 管理适配器通过 `import_module()` 懒加载，冻结包缺少其中 4 个模块，导致管理请求失败；develop 新增的 `speech` 扩展依赖的模块也不在冻结包内，Gateway 启动即退出、桌面端停在“加载配置中”。该修复由独立的 PR 交付（spec hidden imports、回归测试与 B 文档 `B_20261202_1713_frozen-management-adapter-imports`），本包依赖其合入后才能正常启动 Gateway。macOS、Windows 冻结包共用同一 spec，同样受影响。

## 验证

- 包内 arm64 ELF 未发现高于 GLIBC_2.28、GLIBCXX_3.4.25、CXXABI_1.3.11 的符号依赖。
- Debian Buster arm64 容器：dpkg 安装、升级、卸载、purge 通过；多个用户及自定义 XDG 目录下的快捷方式创建、升级后不重建、卸载保留用户同名文件均符合预期。
- UOS 20 专业版（VMware，1024×768）：双击安装后 Electron 主界面显示中文，Web、Agent、Gateway 服务就绪，`/api/v1/auth/status` 返回 200；启动器选择 0.93，窗口完整落在工作区内；系统输入法可切换；Agent `bash` 工具可执行命令并在指定目录运行。
- UOS 20 专业版（VMware）上将 `0.2.9~beta5-3` 覆盖安装到旧版本后：菜单名称为 `WorkSwarm`；桌面快捷方式带 `X-Package-Shortcut` 标记，并已写入每个用户的 stamp 文件；Gateway 监听 19000，启动后没有新的 startup failure，Agent 日志中没有 `ModuleNotFoundError` 或 `BAD_REQUEST`；Agent `bash` 能执行命令、管道、非零退出码和 `python3`。
- UOS 20 真机（Deepin Wayland，2880×1920，桌面倍率 2）上，旧版因窗口放得下而省略倍率参数，Electron 使用原生 Wayland，实测页面 DPR 为 1。新启动器在同机工作区 2880×1839 的 `echo` 演练输出 `--ozone-platform=x11 --force-device-scale-factor=2.00`。安装 `0.2.9~beta5-4` 后从桌面无参数启动，人工确认显示大小与系统一致、系统中文输入法可用、配置加载完成；页面 DPR 未在该版本上复测。
- 定向单元测试：启动器、冻结子进程打包、桌面契约及受影响的打包回归测试通过。

## 遗留

- macOS、Windows 冻结包需确认新增的 hidden imports 构建正常。
- Agent `bash` 工具在 Debian 系发行版默认使用 dash，需在 core 或工具装配层单独处理。
- deb 的 Depends 未包含 `libxtst6`、`libnotify4`、`xdg-utils`、`libsecret-1-0` 等 Electron 常见依赖，UOS 桌面通常预装，未在精简系统上验证。
- UOS 20 真机上旧包 `workswarm-uos` 卸载后，其用户级 `workswarm.service` 仍在运行并持有 `~/.jiuwenswarm/.gateway.lock`；新包 Gateway 因工作区已被占用而退出，桌面端停在“加载配置中”。本次手动执行 `systemctl --user stop workswarm.service` 后恢复。待处理：桌面端在 Gateway 因工作区占用退出时给出明确提示，安装时检测仍在运行的旧服务。
- 依赖下载未做 BuildKit 缓存，每次构建都会重新执行 `uv sync` 与 `npm ci`。
