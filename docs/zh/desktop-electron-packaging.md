# 桌面端打包：Electron 替换 Python（pywebview）方案

## 本地文件与下载

- 本地文件拖拽通过 preload 解析磁盘路径，再接入聊天附件、连接器包导入共用的文件消费链；目录和没有磁盘路径的虚拟文件仍不支持。
- 切换聊天会话后丢弃旧会话尚未返回的拖拽结果；即使随后切回原会话，旧结果也不会进入当前附件草稿。
- 桌面下载接口弹出保存对话框，允许选择位置和文件名；取消后不发起下载。先写入目标目录内的独立临时文件，成功后替换目标，失败时清理临时文件并保留已有文件。
- 启动时仅清理数据目录 `.updates` 中超过 24 小时未更新的 `*.exe.part`、`*.dmg.part`、`*.tar.gz.part`。保留近期文件、完整安装包、目录和更新辅助脚本。
- 回归检查：仓库根目录运行 `node --test tests/electron/file_transfer.test.cjs`；前端目录运行 `npm run test:desktop-file-drop`。

> 交接文档：目标是**用 Electron 打包替换 Python 打包**作为桌面端发布形态，二者运行时逻辑已对齐。
> 新会话阅读本文即可获得完整上下文，不需要翻聊天记录。

## 1. 总体架构

三个部分，Electron 打包只替换"壳"，后端与前端完全复用：

```
┌─────────────────────────────────────────────────────┐
│ Electron 壳（main.cjs / preload.cjs / launch.cjs）    │
│  - BrowserWindow：受信渲染器，加载 Web 前端            │
│  - WebContentsView：内置浏览器 sideview（Agent 用）    │
│  - 进程管理：spawn/关闭 web/agent/gateway 三个后端服务  │
├─────────────────────────────────────────────────────┤
│ Python 后端（PyInstaller 冻结，与 Python 打包同产物）  │
│  workswarm.exe --desktop-run-web / -agent / -gateway │
├─────────────────────────────────────────────────────┤
│ Web 前端（vite 构建，ELECTRON=true 时 base='./'）      │
│  新增 DesktopBrowserPane 组件 + window.jiuwenDesktop  │
└─────────────────────────────────────────────────────┘
```

- 代码位置：Electron 壳在 `jiuwenswarm/channels/desktop/electron/`
- 受信渲染器加载 `http://127.0.0.1:<frontend端口>`（web 服务静态托管 + API/WS 代理）
- FrontendOnly 构建例外：不打包后端，直接 `file://` 加载本地 dist，API 指向 `127.0.0.1:19000`

## 2. 端口模型（与 Python 桌面完全一致）

来源 `jiuwenswarm/instance_manager/config.py` 的 `BASE_PORTS`：

| 服务 | 基础端口 |
|---|---|
| agentServer | 18092 |
| gatewayApi（web/前端代理目标） | 19000 |
| gatewayInternal | 19001 |
| frontend（web 静态服务） | 5173 |

一个实例占用全部四个端口，实例 index 偏移 = index × 1000。
Electron 启动时 `findAvailablePorts()` 按组扫描（最多 20 组），整组可用才用。

## 3. Electron 打包（Windows）

入口：`scripts/build-electron-exe.ps1`（macOS 对应 `build-electron-exe.sh`）。
快捷方式：`jiuwenswarm/channels/desktop/electron/package.json` 的 `electron:build*` 脚本。

Windows EXE 和 macOS DMG 的内置后端使用 `pyproject.toml` 和 `uv.lock` 锁定的 `openjiuwen` Git 提交。
本次验证的提交与 PyPI 发行件都标为 `0.1.22`。使用 PyPI 的 `openjiuwen==0.1.22` 时，默认创建的两个浏览器成员会注册相同的工具 ID。[已验证的 SDK 提交](https://gitcode.com/openJiuwen/agent-core/commit/388467b6cfdb6e358ecae7240b78cb87220b58b2)

改用 PyPI 出包时，选择包含成员工具隔离修复的确切发行版本，用该发行件验证两个成员的工具 ID 各自独立，再更新依赖声明和锁文件并重建后端。
Windows 使用 `-ReuseBackend` 时，确认复用的后端也由已验证的 SDK 构建。[上游修复与回归用例](https://github.com/openJiuwen-ai/agent-core/pull/3487)

三种构建模式：
- 正式：`.\scripts\build-electron-exe.ps1`
- 测试：`-Test`（写入 `.test` 标记 → 打包版开放 F12 DevTools）
- 前端测试：`-Test -FrontendOnly`（写入 `.frontend-only` 标记，不打包后端）

流程：

1. `uv sync --locked --extra dev --extra cua --python-platform x86_64-pc-windows-msvc`（FrontendOnly 跳过）
2. 前端 `vite build`（`ELECTRON=true` → `base: './'`；`$env:ELECTRON` 用 try/finally 恢复避免污染 shell）
3. electron 目录 `npm install`（Electron runtime 来自 `node_modules/electron/dist`）
4. `build_config.py --sync --emit-json` 读取 **dist 目录名 / exe 名 / 版本号**（当前 `workswarm` / `workswarm.exe` / pyproject 版本，单一来源，不写死；`--sync` 对齐 build-exe.ps1，否则 pyproject 改版本后 spec 漂移守卫会硬失败）→ PyInstaller 打后端 → 冻结 exe 自检 A2UI bundle（同 build-exe.ps1）
5. 组装 `dist/JiuwenSwarm-Electron/`：
   ```
   JiuwenSwarm.exe            ← electron.exe 改名 + rcedit 换图标
   resources/
     app/                     ← Electron 壳代码
       main.cjs  preload.cjs  target_mcp_wrapper.cjs
       package.json           ← version 来自 build_config
       logo.ico  logo.svg
       dist/                   ← 前端产物（FrontendOnly 模式才被加载）
       node_modules/           ← 内置 @playwright/mcp 运行时（见 §5）
     backend/                  ← PyInstaller COLLECT 产物（workswarm.exe + _internal）
   ```
6. Inno Setup `scripts/installer-electron.iss`：版本与后端 exe 名经 `/DMyAppVersion=` / `/DBackendExecutableName=` 传入（`#ifndef` 兜底）；`PrivilegesRequired=lowest` per-user 安装、`AppMutex` 四互斥体（运行中拒绝安装/卸载，同 installer.iss）、卸载执行 `--desktop-reset-external-cli-config` 并清理 `{app}\resources`（FrontendOnly 无后端，跳过该步）。编译器优先 Inno Setup 7（支持扩展长度路径，不受 `MAX_PATH` 限制），未安装时回退 Inno Setup 6；两者都缺失时复用 `scripts/build-inno-setup.psm1` 中带 SHA-256 校验的流程安装 7.1.1。仅回退到 6 时，脚本在压缩前扫描 `dist/<应用名>-Electron`：路径超过 `MAX_PATH`（260 字符）直接报错并提示安装 7 或改用更短的构建目录；`-SkipInstaller` 目录包不触发该检查。

版本号硬编码位置已全部消除：ps1/iss/组装 package.json 均来自 `build_config.py`（即 pyproject.toml）。

### Windows 升级时保全用户安装的 CLI 和 SDK

两套 Windows 安装器在清理安装目录或调用旧管理员版卸载器前，使用内嵌的 `preserve-windows-cli.ps1` 保全旧 `runtime/node-runtime` 和 `resources/backend/runtime/node-runtime`。整个 Node 前缀连同依赖、入口和未知文件进行离线复制与 SHA256 校验；源文件变化、运行中的 CLI、链接目录或复制失败会停止后续清理。恢复副本位于用户数据目录的 `runtime/npm/preserved`，运行副本位于 `runtime/npm/installed`，二者均不随应用卸载删除，也不会自动清除。完整复制会增加磁盘占用，空间不足会报错并保留原文件。

安装后初始化独立的 `runtime/npm/global` 前缀，冻结进程中的 npm/npx 使用该前缀及固定的 Node。该前缀在保全副本之前查找命令，避免安装新版后仍运行旧版；浏览器工具继续优先使用随应用交付的 Node，现有外部自定义 npm prefix 保持不变。源内容变化会创建新的运行副本，并在已有迁移路径前加入新入口；旧运行副本保留作为独立安装及自更新包的后备。用户 PATH 的其他项目及顺序保持不变，缺失的旧 `cli_path` 和 Codex manifest 的 `codex_bin` 在使用时映射到运行副本。固定 Node 不随应用升级自动替换，需单独维护；安装器不会联网重装包或执行包脚本。

“使用内置 CLI”安装的 SDK 属于另一条链路：安装器同时保全两种旧布局的 `runtime/external-cli/<name>/site-packages`，完整复制包、dist-info、原生 CLI 和安装元数据。恢复副本位于用户数据目录的 `runtime/external-cli-preserved`，工作目录固定为 `runtime/external-cli/<name>/site-packages`；已有用户目录安装保持不变。冻结应用只有在平台、版本清单和必需文件均匹配时才加载 SDK；不兼容或不完整的包保留供恢复，设置页仍需更新安装。SDK 通过 Python 路径加载，无需加入 PATH。迁移的 npm 本地 `.bin` 入口使用自身前缀的 Node，避免误用新版应用的 Node ABI。

MCP 的独立 `command`、路径参数和 `cwd` 也在使用时解析已迁移的绝对路径，原配置保持不变；已有外部文件路径继续生效，任意 shell 脚本或混合命令字符串不会自动改写。早期管理员版卸载会重置三方 agent 配置，升级时额外使用当前 Windows 用户的 DPAPI 临时加密保全；新后端仅在文件校验及重置内容匹配时恢复 `external_cli_agents` / `external_transport`，成功后消费快照。并发修改或异常内容会报错并保留加密快照。普通卸载仍按原行为重置配置。

Windows SDK migration: both old layouts' complete optional SDK trees are copied offline into the stable user-data `runtime/external-cli/<name>/site-packages` location, with independent recovery snapshots in `runtime/external-cli-preserved`. Existing user-data installations are retained. Only runtimes matching the new platform, package pins and required files are exposed to Python imports; incompatible or incomplete runtimes require an explicit update. SDKs need no PATH entries. Migrated npm local `.bin` shims retain their own Node interpreter. MCP commands, standalone path arguments and working directories resolve missing preserved paths without editing stored configuration; arbitrary shell strings are not rewritten. For legacy administrator upgrades only, a temporary user-bound DPAPI snapshot protects settings reset by the old uninstaller. The new backend restores only the two external-agent configuration fields after verifying the snapshot hash and exact reset operation; concurrent changes stop recovery and retain the encrypted snapshot. Normal uninstall behavior is unchanged.

Windows upgrade preservation: both installers copy and hash complete old Node prefixes before cleanup or legacy-admin uninstall. Recovery copies (`runtime/npm/preserved`) are separate from working copies (`runtime/npm/installed`); neither is removed with the application. Busy CLIs, source changes, links or copy failures stop cleanup. Changed sources get separate working generations; earlier working copies remain command fallbacks. Copies consume additional disk space and are retained for manual recovery. Frozen npm/npx installs use the independent `runtime/npm/global` prefix and its pinned Node, maintained separately from application upgrades. Managed global commands precede preserved copies; application browser tools retain bundled Node priority. Existing external custom prefixes and unrelated PATH entries are preserved. Missing configured CLI paths, including native Codex manifest `codex_bin`, resolve to the preserved working copy. No network reinstall or package lifecycle scripts run during migration.

## 4. Electron 运行时（main.cjs）

### 启动流程（顺序有意为之，有源码断言测试保护）

```
app.whenReady
  → createMainWindow：
     loading 页（data URL，不阻塞后续）＋ 立即 spawn web 服务
     ——冻结后端的多秒级 Python 启动与渲染进程/CDP 初始化重叠（首屏关键路径优化）
  → startBrowserTargetResolver：target resolver HTTP 服务（127.0.0.1 随机端口）
     ——GET /<sessionId> 惰性创建该会话 sideview（先 load about:blank#jiuwen-session=<sid>
     使 CDP target 立即注册，不等外网）→ getOrCreateDevToolsTargetId() →
     waitForCdpTarget() 轮询 /json/list 确认 → 后台加载必应（失败不影响启动）
  → startBackendServices：
       web 的 waitForHttp 就绪即 early navigation（前端自行重连后端）
       → prepareRuntimeWorkspace（一次性进程 --desktop-prepare-runtime-workspace，
         之后 agent/gateway 靠 JIUWENSWARM_RUNTIME_WORKSPACE_READY=1 跳过）
       → agent + gateway 并行（waitForTcp）→ watchBackendPair 成对退出监护
```

### CDP 端口

- dev：`launch.cjs` 先保留一个回环端口经 `JIUWENSWARM_ELECTRON_CDP_PORT` 传入（直接 `electron .` 会 throw，必须走 launch.cjs）
- packaged：`--remote-debugging-port=0` 让 Chromium 自选临时端口并自行绑定，选定端口从用户数据目录的 `DevToolsActivePort` 文件读回（启动时先删除陈旧文件）；文件 5s 未出现则禁用浏览器 sideview。相比旧的"同步 spawn 自身 exe 预留端口"方案（冷启动被杀软扫描拖到数秒且串行阻塞首屏），Chromium 自绑定既无竞态窗口也不占启动关键路径
- 开关：`--remote-debugging-address=127.0.0.1 --remote-debugging-port=<0 或 ephemeral>`

### 前端静态资源缓存（app_web.py）

打包后前端由冻结 web 进程提供，静态响应头直接影响二次启动：Vite 哈希资产
（`assets/<name>-<hash>.<ext>`，内容变更即换名）返回
`Cache-Control: public, max-age=31536000, immutable`，Chromium 磁盘缓存直接
复用、免条件请求往返；index.html 与 SPA fallback 返回 `no-cache` 回源验证，
保证升级后拿到新的哈希引用。测试见
`tests/unit_tests/channels/web/test_web_static_cache_headers.py`。

### 子进程环境契约（对齐 Python 桌面 `desktop_app._build_child_env`）

```
JIUWENSWARM_DESKTOP=1  JIUWENSWARM_ELECTRON=1
WEB_PORT=<gatewayApi>  GATEWAY_PORT=<gatewayInternal>
AGENT_SERVER_PORT=AGENT_PORT=<agentServer>  FRONTEND_PORT=<frontend>
OFFICE_TLS_PORT=<officeTls>（Office 加载项任务窗格的 HTTPS 监听端口）
JIUWENSWARM_RUNTIME_WORKSPACE_READY=1
删除 AGENT_SERVER_URL（防 .env 里的陈旧 URL 绕过重映射端口）
```

Python 侧配合（均已实现并有测试）：
- `gateway/dotenv_early.py`（gateway 子进程）与 `jiuwenswarm/dotenv_early.py`（AgentServer 等母仓进程）：`JIUWENSWARM_ELECTRON=1` 时额外保留 `DESKTOP_BROWSER_PRESERVED_ENV_KEYS`（BROWSER_DRIVER / PLAYWRIGHT_MCP_* 等），dotenv 不覆盖 Electron 注入的精确 target 绑定。两份加载器独立演进；缺实例 `.env` 时仍只由母仓那份创建
- `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`：检测到 `PLAYWRIGHT_MCP_TARGET_ID` 时走 Electron 分支，不还原 headless 参数、不改写 JSON argv

### 服务管理

- Windows 关闭：`taskkill /pid <pid> /t /f`（强杀进程树）——与 Python 桌面的 `_psutil_terminate`（`TerminateProcess`）行为**对齐**，不是缺陷
- POSIX：`detached` 进程组，SIGTERM → 5s → SIGKILL
- 单实例锁：`app.requestSingleInstanceLock()`，二次启动聚焦已有窗口
- 打包版默认在 `~/.jiuwenswarm/logs/channel/desktop/` 下保存各服务的 `electron-<name>.log`。Electron 主进程将控制台输出写入 `electron-main.log`，其中包含启动失败详情。
- 启动失败行为（对齐 Python 桌面）：`showStartupFailure` 在**窗口内渲染失败页**（错误详情可选中复制 + 日志路径 + 退出按钮 + 首启杀软提示），残余服务树立即清理但**应用不自动退出**，由用户自行退出；仅当窗口不可用/失败页加载失败时回退原生错误框 + 退出
- 成对退出：agent/gateway 任一退出立即终止另一个（防止端口/单例锁泄漏），与 Python 桌面同逻辑
- 应用内更新（Windows 打包版）：spawn `workswarm.exe --desktop-install-update`（detached，不持 AppMutex），由后端 helper 等主进程退出 + 端口释放后再启安装器——与 Python 桌面 `_launch_windows_install_helper` 同契约；dev / FrontendOnly / helper 拉起失败时回退 `shell.openPath` 直开安装器

### Linux（麒麟）平台分支

壳的 Linux 支持全部落在 `process.platform === 'linux'` 分支内，mac/win 路径零改动；下列每条均为受限 Linux 桌面环境（麒麟 V10 arm64）实机验证结论，改动时不要凭通用 Linux 经验推翻：

- Chromium 开关：`--disable-gpu` + `disableHardwareAcceleration()`（Mali GPU 渲染不稳）、`--disable-dev-shm-usage`（受限 /dev/shm 大页面崩溃）、`--no-zygote`（仅与 `--no-sandbox` 成对追加）且 `TMPDIR` 落用户数据目录（/tmp 命名空间问题致子进程起不来）。**`--disable-gpu` 之后禁止再配 `--disable-software-rasterizer`**：两个同加则 Chromium 无渲染后端，窗口缩放不自适应、分隔条拖不动。`--no-sandbox` 只能由启动器走命令行传入（Chromium 沙箱初始化早于 `appendSwitch`，JS 里加太晚；打包删除 chrome-sandbox 后 SUID sandbox 起不来），壳内不得 `appendSwitch('no-sandbox')`。该开关是麒麟 V10 实机验证后的显式降级项：渲染进程（含内置浏览器加载的外部页面）失去 Chromium 沙箱隔离；目标环境若可启用 SUID sandbox（chrome-sandbox 属主 root:root、权限 4755），打包侧应优先保留沙箱、不传 `--no-sandbox`。`--no-zygote` 由壳内仅在命令行显式传入 `--no-sandbox` 时追加（Chromium 要求两者成对使用），保留沙箱的部署不会带上它；组内其余开关仍是降级配置下的实机结论，保留沙箱须连同开关组一并回归验证
- 图标：`resolveIconPath` 在 linux 取 `logo.png`（缺失退回 `logo.svg`），X11 托盘不认 ico/icns
- 托盘与关窗：托盘可用时叉号收托盘（不走 win32 的 ask/记住选择）；托盘可用性按 `XDG_CURRENT_DESKTOP` 白名单（UKUI/KDE/XFCE 等 SNI/AppIndicator 宿主）判定——Linux 上 `new Tray()` 在宿主缺失时不抛错，try/catch 测不出；白名单外或图标缺失不拦截，窗口默认关闭并经 `window-all-closed` 退出，保住退出入口；`before-quit` 置 `quitRequested` 放行真退出，拦截与放行成对——收托盘若吞掉安装器 kill / 注销 SIGTERM，会主进程残留、文件占用
- 托盘唤回防闪屏：X11 remap 首帧画窗口背景色（与渲染进程出帧无关），故零透明 `show()` → 等渲染器双 RAF 出帧 → 恢复不透明，250ms 超时兜底；「已可见且未最小化只 focus」守卫托盘双击 200ms 内两次唤起。无合成器的 ukui 仍会闪，已知限制（备选 setBounds 移屏外不 unmap）
- 孤儿进程收割：POSIX 进程组信号之外，linux 追加 `/proc` 进程树递归 + 命令行特征清扫，作用域两级——单服务清理只匹配该服务自身的标记（`child.serviceFlag`，单服务终止不连坐兄弟服务），整机停机会话级清理才按全部特征（`--desktop-run-*`、`--extension-recovery-sidecar`）整族清扫；特征路要求 `/proc` environ 含本启动的 `recoverySessionId` 认主，避免误杀 Python 桌面 / dev 模式等同特征实例。背景：冻结主进程把服务 fork 给子进程后自己退出，兄弟分叉 setsid 脱离进程组，只按组杀会留孤儿（孤儿持内存登录态，下次启动跳过登录页）
- 单实例：锁失败在 linux 硬退出 `process.exit(0)`——`app.quit()` 异步，第二实例仍会整套启动窗口/托盘/后端并占端口组；硬退出不走 `before-quit`，避免第二实例停机逻辑碰到主实例后端
- Linux 托盘只有 `click` 事件（无 double-click），单击左键唤回、右键弹菜单
- 就绪信令不走 stdout 解析：与 mac/win 同为端口探测（`waitForTcp` / `waitForHttp`），无逐 chunk 正则的历史包袱

### Linux（麒麟）deb 打包

Linux deb 打包脚本（`build-linux-deb.sh` 及配套构建机前置材料）按社区检视结论拆分至独立打包仓维护，不在本仓。目标产物为麒麟 V10 arm64 可**双击安装**的 deb；aarch64 本机构建、glibc ≤ 2.28。本仓保留 deb 链路消费的共享基建与壳侧契约，改动时注意外部消费方：

- 共享基建：`scripts/jiuwenswarm.spec`、`scripts/build_config.py`、`scripts/build-runtimes.sh`（`resolve_node_platform` 的 Linux 分支由 deb 链路依赖，勿删）、与 macOS 链路同组的冻结自检 verifier（`scripts/verify_*.py`）。
- 壳与冻结入口契约：`main.cjs` 的 Linux 分支行为（见上节）；冻结入口的 Linux Node 绑定与 Windows 同约定（`<exe 目录>/runtime/node-runtime/bin`，deb 侧运行时落位 `backend/runtime/node-runtime` 与之对齐），以及冻结重入分发（守护 / `-c` / 脚本 / `-m` 四形态）。
- 上述契约仍由 `tests/unit_tests/test_desktop_electron_contract.py` 钉住；打包脚本侧的不变量（deb 元数据红线、`resources/{app,backend}` 布局、维护脚本幂等等真机实测结论）已随脚本迁至独立打包仓的契约测试。

## 5. 内置浏览器（Electron 核心增量）

### 双视图模型

| | 受信渲染器（主窗口） | sideview（WebContentsView） |
|---|---|---|
| 加载 | Web 前端 | 外网页面（默认必应中国） |
| session | 默认 | `persist:jiuwenswarm-browser-<sessionId>`（**每会话独立 partition**，登录态/历史/cookie 按会话隔离；上限 8 个，回收最久未用。回收时记录最后页面 URL，重开会话自动还原；URL 持久化到 `userData/browser-session-urls.json`——防抖 2s 落盘 + before-quit 冲刷 + 启动读回，**App 重启后同样还原页面**） |
| 安全 | sandbox + contextIsolation + preload | sandbox + contextIsolation + 无 preload + 权限全拒 |

sideview 弹窗（window.open/target=_blank）一律 deny 并导航回自身；渲染器崩溃自动 reload（上限 5 次，did-navigate 清零）。

### Agent 控制链路（安全边界）

```
Electron main.cjs
  └─ spawnService 注入 env：
       BROWSER_DRIVER=remote  BROWSER_SHARED_CONTROL=1
       PLAYWRIGHT_MCP_CDP_ENDPOINT=http://127.0.0.1:<cdp端口>
       PLAYWRIGHT_MCP_TARGET_RESOLVER=http://127.0.0.1:<resolver端口>
       PLAYWRIGHT_MCP_ENV_JSON=<env 白名单，openjiuwen 只转发这里的键>
       PLAYWRIGHT_MCP_COMMAND / PLAYWRIGHT_MCP_ARGS
Python 后端（interface_deep electron 分支透传；
       code_subagents.build_swarm_browser_agent 经 electron_sideview 按
       会话 GET /<sessionId> 解析 TargetID 并注入该成员 MCP env）
  └─ openjiuwen BrowserAgent 按 config.json 消费：
        command = PLAYWRIGHT_MCP_COMMAND
        args    = PLAYWRIGHT_MCP_ARGS（JSON 数组）
        env     = PLAYWRIGHT_MCP_ENV_JSON（白名单合并）+ 注入的 PLAYWRIGHT_MCP_TARGET_ID
target_mcp_wrapper.cjs（子进程）
  └─ chromium.connectOverCDP(endpoint)
  └─ findTargetPage(targetId)：只找精确 TargetID（本会话 sideview），绝不按列表序/URL 选择
  └─ guardedContext：Proxy 封装，禁 newPage/newContext/close、吞 page 事件
  └─ 屏蔽工具：browser_close / browser_install / browser_run_code(_unsafe) / browser_tabs
```

**打包版不依赖用户机器的 Node.js**：
- `PLAYWRIGHT_MCP_COMMAND = process.execPath`（JiuwenSwarm.exe 自身），args 只含 wrapper 路径
- `ELECTRON_RUN_AS_NODE=1` 经 `PLAYWRIGHT_MCP_ENV_JSON` 白名单转发（这是唯一通道，openjiuwen 不透传父进程 env）
- `@playwright/mcp@0.0.78` 由构建脚本装进 `resources/app/node_modules`，wrapper 的 `require.resolve` 同级命中；版本 pin 在 main.cjs 的 `PLAYWRIGHT_MCP_PACKAGE`，ps1 从该行正则解析（不双写）
- dev 模式仍走 `npx -y --package @playwright/mcp@0.0.78 node <wrapper>`

### CDP 风险声明（已接受）

CDP 端点仅回环但**无认证**，本机任意进程理论上可连接并控制暴露的 WebContents（含受信渲染器）。Playwright 需要HTTP endpoint，无法根治；exact-target wrapper 只是 agent 路径的执行边界。已记录在 electron README。

### 前端集成

- preload 暴露 `window.jiuwenDesktop`（browser.* / desktop.* IPC，全部 `trustedSender` 校验），同时保留 `window.pywebview.api` 兼容层
- `DesktopBrowserPane`（`src/components/DesktopBrowserPane/`）：工具栏 + 地址栏 + 视口；`ResizeObserver` + `zoom-changed` 重算 bounds，主进程按 `zoomFactor` 换算 CSS px → DIP 后 setBounds
- **模态遮挡规避**：原生 WebContentsView 永远盖在页面 DOM 之上（z-index 无效）；pane 监听到 `role="dialog"[aria-modal="true"]` 弹窗挂载时临时隐藏视图，关闭后恢复显示（`browser:set-visible` 的 focus=false 不抢主窗口焦点）
- **tab 显示条件**（重要）：`isElectron && !headless && (useBrowserAgentActivity(sessionId) || useDesktopBrowserTabFlags(sessionId).requested) && !closed`
  - 单 agent 模式：subagentStore 中出现 `subagent_type === 'browser_agent'` 的子代理（spawn 即算，含历史恢复）
  - team 模式：Electron 实际创建过当前会话的成员面板；外部 Chrome 工具事件不生成内置空白面板
  - 或本会话点开过 .html/.md 聊天文件（`openFileInDesktopBrowser`，按会话持久化于 localStorage）；页签右上 close.svg 显式关闭后隐藏（`closeDesktopBrowserTab`）
  - 信号实现在 `src/features/browserAgentActivity.ts` 与 `src/features/desktopBrowserFile.ts`；web 端短路，走原逻辑
- **每会话隔离**：browser.* IPC 携带会话或成员 panelId，主进程维护独立 WebContentsView；使用共享 `persist:jiuwenswarm-browser` partition 保留登录态，页面导航和显示独立
- **忙闲状态**：成员页签和当前工具栏都消费对应面板的状态事件；后台成员结束也会停止自己的忙碌指示，不切换用户选中的页面。初始 getState 不回写页签列表，避免晚到响应覆盖新快照。现有 10 秒端点心跳检查失效租约，仅 busy 变化时广播面板快照；仍存活的连接继续显示 busy，不能仅凭聊天结束强行清零。
- English: Member tabs and the current toolbar consume state events for their own panels. A background member becoming idle updates its tab without changing the selection. Initial getState replies do not rewrite the tab list. The existing 10-second endpoint heartbeat reconciles dead MCP leases and broadcasts panels only when busy changes. Live connections remain busy; chat completion alone does not force them idle.
- **关闭与新任务**：关闭只隐藏页签和原生视图，不关闭页面或 MCP。新的 MCP 任务绑定使面板从 idle 变为 busy 时，`useDesktopBrowserAutoOpen` 清除当前会话的 `closed`，并展开、选中 Browser 页签（单 Agent 和团队模式均适用）。同一 busy 状态的重复通知、导航和历史恢复不会反复弹出；后台会话不抢当前会话的面板
- **初始化与异常**：按会话读取一次 busy 基线；IPC 返回前仅暂存不同的忙闲状态，再与基线对照，其他会话的事件不会使本会话基线失效。晚到响应不能覆盖用户刚执行的关闭；期间已完成的新任务不展开。活动基线读取失败时，首次观察仅作基线，后续新任务仍可触发展开；面板自身列表读取失败则告警并回退到默认会话页面，不永久留白，也不覆盖较新事件选中的成员页面
- **无头模式**：不展示页签、也不自动展开。无头启动且仍在运行的任务切回前台后可以显示；已经结束的隐藏任务不会事后弹出
- **页面复用**：面板挂载先读取已有页面，优先显示活跃成员；不先创建空白主页面。用户已选定页面后，普通通知不抢选中页；恢复显示不触发浏览器/MCP 重启、刷新或清理 Cookie
- English: Closing a pane hides it without closing its page or MCP connection. A new headed task reopens the current conversation's Browser tab and expands its panel. Repeated busy notifications do not undo a manual close; background conversations do not steal the active panel. Headless tasks remain hidden. Reopening selects an existing active page and preserves page state and login data without restarting the browser or MCP
- English: Each session establishes its own activity baseline before classifying buffered busy transitions. Late replies cannot undo a manual close or reveal a task that already finished. A failed activity read uses the first observation as its baseline; a failed pane-list read logs a warning and falls back to the session page unless a newer event already selected a member page
- 回归：前端 `npm run test:browser-reopen`；真实 Electron/MCP 测试 `tests/electron/browser_integration.cjs` 使用独立临时 profile 和本地测试网页，不访问用户登录资料
- tab 状态持久化：`singleAgentPanelState.ts` 与 `teamPanelStateNormalize.ts` 的合法 tab 集合均已含 `'browser'`
- Electron 下前端跳过 IAM 鉴权探测（`AppWithAuth` 直接 `noIam`）
- 地址栏导航非法 URL → 主进程 reject → 前端 catch 后恢复地址栏

## 6. Python 打包现状（被替换方，仍可用）

入口：`scripts/build-exe.ps1`（macOS 为 build-macos.sh），spec 为 `scripts/jiuwenswarm.spec`。

```
build_config.py --sync（同步 _build_config.py 防漂移）
 → uv sync --extra dev
 → 前端 vite build
 → PyInstaller：双 exe（workswarm + openjiuwen-team-mcp）+ COLLECT
    （collect openjiuwen 全子模块、symphony、resources、前端 dist、
      pytest/mypy/ruff/chromadb 等；console=False、uac_admin=False）
 → 冻结 exe 自检 A2UI bundle
 → 捆绑 Node 运行时到 dist/<name>/runtime/node-runtime（供 browser 工具 npx）
 → Inno Setup scripts/installer.iss（per-user {localappdata}\Programs，
   /D 传版本，含旧管理员安装迁移逻辑）
```

运行时入口 `scripts/jiuwenswarm_exe_entry.py`：无参数 → 单实例锁 + `desktop_app.main()`（pywebview 窗口）；或分发 `--desktop-run-web/agent/gateway`、`--desktop-install-external-cli` 等子命令。
`desktop_app.py`：pywebview(EdgeChromium) 窗口、start_services 三服务、成对退出监护、workspace 一次准备、`_psutil_terminate`/`os.killpg` 关闭。

### 与 Electron 的对齐表

| 维度 | Python 桌面 | Electron | 状态 |
|---|---|---|---|
| 窗口 | pywebview(EdgeChromium) | BrowserWindow + preload | 替换 |
| 三服务启动 | desktop_app.start_services | main.cjs spawnService（同 flags） | 对齐 |
| workspace 准备一次 | launcher 内 | `--desktop-prepare-runtime-workspace` 一次性进程 | 对齐 |
| 端口组 | BASE_PORTS + instance×1000 | findAvailablePorts 同规则 | 对齐 |
| 成对退出 | watcher | watchBackendPair | 对齐 |
| 关闭策略 | psutil TerminateProcess / killpg | taskkill /t /f / kill(-pid) | 对齐（均强杀） |
| 子进程 env 契约 | `_build_child_env` | spawnService env | 对齐 |
| 单实例锁 | exe entry | requestSingleInstanceLock | 对齐 |
| 应用内更新（Win） | update-helper 等父进程退出+端口释放 | workswarm.exe --desktop-install-update helper | 对齐 |
| Node 运行时 | dist/runtime/node-runtime（npx） | resources/app/node_modules（内置 MCP，不再需要 npx） | 改进 |
| 浏览器 Agent | managed Chrome / 用户浏览器 | Electron sideview + CDP 精确 target | 替换 |
| 安装器 | installer.iss per-user + AppMutex + 卸载清理 | installer-electron.iss 同款（AppId 不同，可共存） | 对齐 |
| 版本来源 | build_config | build_config（/D 传入） | 对齐 |

## 7. 启动性能与排障（实测档案）

### 实测基线（2026-09，Win11 + Defender，暖机 = 文件已进 OS 缓存）

| 场景 | 前端页面加载完 | 后端全就绪（agent+gateway TCP） |
|---|---|---|
| 打包版·冷启动（装后首启，AV 扫描新文件） | ~2.7s | ~14s |
| 打包版·暖启动 | **~1.0s** | ~7.3s |
| dev `npm run dev` | ~8s（vite 按需 transform 占 ~5.5s，打包版无此项） | ~9.5s |

### 时间花在哪（关键认知，防止误判优化方向）

- **PyInstaller bootloader + 解释器仅 ~26ms**——PyInstaller 本身不是瓶颈
- 冻结 web 服务启动 ~750ms ≈ 模块导入 + main()。**历史包袱已清除**：`gateway/__init__.py` 曾在包初始化时急切导入整个 gateway 运行时（1674 个模块 / ~1.4s），而 web 静态服务只需要 `gateway.routing.agent_http_bridge` 里一个纯 stdlib 的函数，却被迫付全款。已改为 **PEP 562 惰性导出**（`from jiuwenswarm.gateway import ChannelManager` 等用法完全兼容），效果：app_web 导入 1476ms→45ms、冻结 web 启动 1693ms→750ms。**不变量（有测试保护）：不要往 `gateway/__init__.py` 加回急切导入**；该修复惠及 Electron/Python 桌面/Web 部署全部形态
- 静态资源本身不构成瓶颈：index.html 首字节 4ms、3.65MB 主 bundle 传输 17ms（回环）。优化"加载 dist"没有意义，见 §4 缓存策略（管的是二次启动的往返次数）
- agent/gateway 各自完整导入运行时（暖机各 ~2-3s，冷启 ×2-3）——这部分不可消除，它们真需要全部模块
- 冷暖差 ≈ 杀软扫描新文件的代价；根治手段是代码签名（未做，发布流程事项）
- Electron 侧探测轮询 100ms（`waitForTcp`/`waitForHttp`，对齐 Python 桌面的 0.1s sleep）

### 构建实操（踩坑记录）

- **直连 PyPI 会卡死构建**：claude/codex extras 含 134MB `openai-codex-cli-bin` + 77MB `claude-agent-sdk`，直连下载实测 45 分钟未完成。国内环境用环境变量 `UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple/` + `npm_config_registry=https://registry.npmmirror.com`（子进程整树继承），同样的下载 <1 分钟
- 构建全程 ~10 分钟（PyInstaller ~7 分钟是大头）；建议用 detached 后台进程跑 + 轮询日志，避免被交互式工具超时杀掉
- 静默安装（`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-`）完成后 Inno `[Run]` postinstall **会自动启动应用**（与 Python 安装器一致）。自动化测量时注意：你的第二个实例会被单实例锁 0.2s 拒绝（干净退出属正常）
- 安装路径 `%LOCALAPPDATA%\Programs\JiuwenSwarm`，卸载跑 `unins000.exe`

### 排障手册

| 要看什么 | 位置 |
|---|---|
| **主进程日志**（启动失败的完整原因/退出码/堆栈） | `~/.jiuwenswarm/logs/channel/desktop/electron-main.log` |
| 各后端服务日志 | `~/.jiuwenswarm/logs/channel/desktop/electron-{web,agent,gateway,workspace-prepare}.log` |
| Python 子进程未捕获异常 | `~/.jiuwenswarm/logs/workswarm_exe_error.log` |
| 启动计时 | spawn exe + 逐行时间戳 stdout；关键日志行：`web ready, navigating early`（首屏起点）、`services ready`（后端就绪） |

### 测试套件已知问题（Windows 本机）

- `tests/unit_tests/channels/web/test_web_file_download.py`、`tests/unit_tests/test_app_web_raw_file.py`：collection error（`os.getuid`，Windows 不兼容，**既有问题**）
- `tests/unit_tests/gateway/test_app_web_handlers.py` 的 optional-dependency 用例：**会真实 spawn `uv pip install openjiuwen[claude]` 并持有 venv 锁**，把后续所有 `uv run` 挂死（测试缺陷；恢复 = kill 该 uv 进程）。跑 gateway 测试建议 `--ignore` 该文件
- 既有失败（已用 stash 对比证实与 Electron/惰性导入改动无关）：`test_harmonyos_dev`（缺 devecocli）、`test_upload_storage` 一例、`test_trajectory_frontend_artifacts`

## 8. 开发与验证

```powershell
# Electron 开发（vite HMR + uv 起 Python 服务）
cd jiuwenswarm/channels/desktop/electron
npm install
npm run dev            # = node launch.cjs --vite-dev
npm run dev:build      # 先 build:web 再起

npm run check          # 四个 cjs 的 node --check

# 前端
cd jiuwenswarm/channels/web/frontend
npx tsc --noEmit
npm run test:team-panel-state

# Python 侧契约测试
uv run pytest tests/unit/test_electron_browser_target.py -q      # argv/env 透传 + 启动顺序源码断言
uv run pytest tests/unit_tests/test_desktop_port_resolve.py -q   # dotenv 保留键
uv run pytest tests/unit/deep_agent/test_browser_subagent_integration.py -q  # interface_deep electron 分支
```

注意：`npm run smoke` 及 main.cjs 内的 smoke 断言代码已整体删除（原类名断言 `electron-browser-open` 与前端实际 `electron-desktop` 不匹配，从未跑通过）。启动顺序不变量由 `test_electron_waits_for_navigated_cdp_target_before_starting_services` 的源码断言保护。

## 9. 已知遗留（按优先级）

1. **macOS 构建与更新**：沿用 `build-electron-exe.sh` 入口。本地构建使用 `NOSIGN=1 bash scripts/build-electron-exe.sh`，正式签名、公证使用 `NOTARIZE=1 bash scripts/build-electron-exe.sh`。构建前解析 Node ≥22.12.0 并统一工具链；`NODE_DIR` 可指定运行时，否则自动下载。正式产物沿用 `build_config.py` 定义的 `<显示名>-<版本>-macos.dmg`，测试模式使用 `electron-test` / `electron-frontend-test` 专用名称。当前 macOS 仅提供 ARM64 Electron DMG，不支持 Intel（x86_64）Mac 包，也不提供 Universal 包；构建和验收使用 Apple Silicon Mac 的原生 arm64 环境。保留后端原有选包策略，不阻止 pywebview 客户端选择首版 Electron。Electron 安装 helper 校验新包架构、签名和 Gatekeeper，暂存后退出 Electron、等待后端及端口释放、替换并重启；替换或启动命令失败回滚旧包。挂载卷内启动或测试包不支持自动更新，应先安装至可写目录。日志位于 `<数据目录>/logs/channel/desktop/electron-update.log`。公共打包不包含信息收集协议及日活接入。
   旧 pywebview 的 macOS helper 整体替换 App，不依赖新 App 的 UI 框架。需分别用实际支持的旧客户端验收 pywebview → Electron，以及 Electron → Electron；签名、公证、ARM64、BrowserAgent 和完整升级仍需产物验收。
2. **CDP 无认证**：已声明为已接受风险（§5）。
3. **Windows 强杀关闭**：与 Python 桌面一致；gateway 单例锁需依赖 PID 存活检查自愈。
4. **发布验证**：内置 MCP 运行时（exe 以 ELECTRON_RUN_AS_NODE 跑 wrapper）尚未在真实打包版上跑过端到端浏览器 Agent 任务，发布前务必实测；README（electron 目录）末尾有完整手工验证矩阵。同样需实测：应用内更新走 `--desktop-install-update` helper（§4）。已实测通过的新机制：`DevToolsActivePort` 端口回读（真实打包版多轮）、启动性能基线（§7）、启动失败页与主进程日志落盘（真实打包版验证）。
5. **Gateway 单例预检未移植**：Python 桌面 `start_services` 先 `_preflight_gateway_singleton()`（等 15s 旧 gateway 释放锁）；Electron 无此预检，依赖 gateway 自身单例锁 + 成对退出兜底（Electron 自带 requestSingleInstanceLock，双开场景已大幅收窄）。
6. **启动失败诊断体系部分对齐**：失败已改为**窗口内失败页**（详情/日志路径/退出按钮，应用不自动退出，见 §4）+ 主进程 console 落盘 `electron-main.log`；但 startup diagnostics 目录 / doctor 流程 / loading 状态轮询页仍未移植（子进程拿不到 `STARTUP_DIAGNOSTICS_DIR` env），失败原因的可诊断深度仍弱于 Python 桌面，属已知的可接受取舍。
7. **安装后首次启动的瞬时子进程崩溃**：实测新装包首启曾出现后端子进程无输出原生崩溃（零 traceback、零 WER，符合杀软扫描新文件 + 冷缓存竞争特征；同 binary 二启正常）。失败页会呈现原因，用户重启即恢复。发布前把"全新机器首启"列入验证矩阵。

## 10. 关键文件索引

| 文件 | 职责 |
|---|---|
| `jiuwenswarm/channels/desktop/electron/main.cjs` | Electron 主进程：窗口、服务、CDP、IPC |
| `jiuwenswarm/channels/desktop/electron/launch.cjs` | dev 启动器：保留 CDP 端口、优雅关闭转发 |
| `jiuwenswarm/channels/desktop/electron/preload.cjs` | contextBridge：jiuwenDesktop + pywebview 兼容层 |
| `jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs` | 精确 TargetID 的 Playwright MCP 适配器 |
| `jiuwenswarm/channels/desktop/electron/README.md` | 英文版设计说明 + 验证矩阵 + 风险声明 |
| `scripts/build-electron-exe.ps1` / `scripts/build-electron-exe.sh` | Electron 打包（Win/macOS） |
| 独立打包仓（原 `scripts/build-linux-deb.sh` / `scripts/linux/`，已拆出） | Electron 打包（Linux 麒麟 deb），消费本仓冻结基建 |
| `scripts/installer-electron.iss` | Electron Inno 安装器 |
| `scripts/build-exe.ps1` / `jiuwenswarm.spec` / `installer.iss` | Python 打包（被替换方） |
| `scripts/build_config.py` | 版本/产物名单一来源（`--emit-json` / `--emit-shell`） |
| `scripts/jiuwenswarm_exe_entry.py` | 冻结 exe 分发入口（Win/macOS/Linux 打包共用；node-runtime 前置 PATH） |
| `jiuwenswarm/channels/desktop/desktop_app.py` | Python 桌面运行时（pywebview，对齐参照物） |
| `gateway/__init__.py` | PEP 562 惰性导出（启动性能关键不变量，见 §7；勿加回急切导入，有测试保护） |
| `tests/unit_tests/gateway/test_gateway_lazy_exports.py` | gateway 惰性导出 + app_web 轻导入不变量 |
| `tests/unit_tests/channels/web/test_web_static_cache_headers.py` | 静态资源 Cache-Control 头行为 |
| `gateway/dotenv_early.py` | gateway 子进程的 env 保留键（Electron browser 键集）；只加载已有 `.env` |
| `jiuwenswarm/dotenv_early.py` | 母仓进程的 env 保留键；缺实例 `.env` 时仍由它创建 |
| `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py` | `_sync_browser_runtime_environment` electron 分支 |
| `src/components/DesktopBrowserPane/` | 前端浏览器面板 |
| `src/features/browserAgentActivity.ts` | "浏览器 Agent 已调用"信号 hook |
| `src/features/singleAgentPanelState.ts` / `teamPanelStateNormalize.ts` | tab 状态（含 'browser'） |
| `src/utils/env.ts` | apiBase/wsBase（Electron FrontendOnly 走 jiuwenDesktop） |
| `src/types/electron.ts` | jiuwenDesktop 类型 |


## 扩展包命令入口

冻结后端增加 `extension` 分发，位置在桌面单实例锁之前，复用 `jiuwenswarm.channels.cli.extension`。
EXE 与 DMG 都通过现有后端程序执行，路径由 `JIUWENSWARM_EXECUTABLE` 提供；不新增系统级命令启动器。
PyInstaller spec 显式收集 CLI 模块与本机管理通道。命令结果及退出码沿用源码、Wheel 入口。
运行中的后端自动提供本机连接信息；具体用法见[命令行指令](命令行指令.md#扩展包管理extension)。
