# JiuwenSwarm 桌面打包指南

本文档说明如何使用 uv + PyInstaller + pywebview 将 JiuwenSwarm 打包成桌面应用。当前支持 Windows `onedir` 分发目录和 macOS `.app + .dmg`。

## 前置要求

- **uv**：项目使用的 Python 包管理器
- **Node.js 22.11.0**：用于构建前端并随桌面版分发给浏览器运行时；普通应用使用不依赖系统 Node.js
- **目标机器网络**：缺少 WebView2 Runtime 时，安装程序需要访问微软下载服务；网络不可用不会阻断主体安装
- **Windows**：支持 `onedir` 分发目录，适合继续交给 Inno Setup 制作安装包
- **macOS**：支持生成 `.app` 与 `.dmg`

## 打包相关文件位置

打包配置与入口脚本统一放在 `scripts/` 目录，便于维护：

| 文件 | 说明 |
|------|------|
| `scripts/jiuwenswarm.spec` | PyInstaller 打包配置 |
| `scripts/jiuwenswarm_exe_entry.py` | exe 入口脚本（桌面模式 + 子命令分发） |
| `jiuwenswarm/channels/desktop/desktop_app.py` | pywebview 桌面窗口与本地服务编排 |
| `scripts/build-exe.ps1` | 一键打包脚本（PowerShell） |
| `scripts/build-exe.bat` | 一键打包脚本（批处理） |
| `scripts/build-macos.sh` | macOS `.app + .dmg` 构建脚本 |
| `scripts/build-electron-exe.sh` | macOS Electron `.app + .dmg` 构建脚本 |
| `scripts/build-ptc-v8.sh` | macOS/Linux shell 入口共用的 PTC native wheel 构建辅助脚本 |

## Windows 打包步骤

### 方式一：使用脚本（推荐）

在项目根目录执行：

```powershell
# PowerShell
.\scripts\build-exe.ps1
```

安装包不再嵌入完整的 WebView2 离线安装程序。目标机器缺少 WebView2 Runtime 时，安装程序会从微软官方下载 x64 Evergreen Standalone Installer、显示下载进度并校验微软 Authenticode 数字签名。网络失败或用户取消不会阻断 WorkSwarm 主体安装；Web 端仍可使用，桌面 App 需要用户稍后补装 WebView2 Runtime。

或双击运行 `scripts\build-exe.bat`。

脚本会自动完成：安装依赖 → 构建前端 → 执行 PyInstaller 打包。

### 方式二：手动执行

#### 1. 安装 uv 和依赖

```bash
# 若未安装 uv
# Windows (PowerShell): irm https://astral.sh/uv/install.ps1 | iex

# 进入项目目录
cd e:\Projects\jiuwenswarm_9980

# 安装项目依赖（含 PyInstaller 开发依赖）
uv sync --extra dev --upgrade-package openjiuwen
```

其中 `openjiuwen` 会按 `pyproject.toml` 中的配置，从 `agent-core` 的 `develop` 分支同步，不需要再把 `openjiuwen/` 源码目录放进联调仓。

#### 2. 构建前端

前端为 React 应用，需先构建为静态文件，打包进 exe：

```bash
cd jiuwenswarm/channels/web/frontend
npm install
npm run build
cd ../..
```

构建完成后，`jiuwenswarm/channels/web/frontend/dist` 下会有静态文件。

#### 3. 执行打包

```bash
uv run pyinstaller scripts/jiuwenswarm.spec
```

成功后，桌面版位于 `dist/jiuwenswarm/`，主程序为 `dist/jiuwenswarm/jiuwenswarm.exe`。

## 使用打包后的 Windows 桌面版

### 首次使用

1. **初始化工作区**（首次必须执行）：
   ```bash
   jiuwenswarm.exe init
   ```
   会在 `~/.jiuwenswarm` 创建配置和工作区。

2. **编辑配置**：
   - 打开 `%USERPROFILE%\.jiuwenswarm\.env`
   - 填写 `API_KEY`、`MODEL_PROVIDER` 等

3. **启动应用**：
   ```bash
   jiuwenswarm.exe
   ```

4. 应用会启动本地后端与静态前端，并由 pywebview 直接打开桌面窗口；默认不需要再手动打开浏览器。

## 给 Inno Setup 的产物约定

- `scripts/build-exe.ps1` 优先使用 Inno Setup 7（支持扩展长度路径，不受 `MAX_PATH` 限制），未检测到时回退 Inno Setup 6；两者都未安装时会下载并校验 Inno Setup 7.1.1 x64 后静默安装。该发现与安装逻辑位于 `scripts/build-inno-setup.psm1`，与 Electron 构建共用
- 仅回退到 Inno Setup 6 时，脚本会在签名与压缩之前扫描待打包目录：任一路径超过 `MAX_PATH`（260 字符）即直接报错并给出超限路径示例，提示安装 Inno Setup 7 或将仓库移到更短的构建目录；全部路径在限内时只输出警告并继续
- 安装源目录使用整个 `dist/jiuwenswarm/`
- 主程序入口使用 `dist/jiuwenswarm/jiuwenswarm.exe`
- 首次初始化可由安装完成页触发 `jiuwenswarm.exe init`
- 用户配置与运行数据位于 `%USERPROFILE%\.jiuwenswarm`，卸载时通常不建议默认删除
- 若后续增加应用图标，请同时给 `scripts/jiuwenswarm.spec` 和 Inno Setup 脚本引用同一份 `.ico`

### 子命令

| 命令 | 说明 |
|------|------|
| `jiuwenswarm.exe` | 启动桌面应用 |
| `jiuwenswarm.exe init` | 初始化工作区（首次使用） |

## macOS 打包步骤

在 macOS 机器上执行：

```bash
chmod +x scripts/build-macos.sh
./scripts/build-macos.sh
```

脚本会自动完成：安装依赖 → 构建前端 → 使用 PyInstaller 生成 `JiuwenSwarm.app` → 生成 `JiuwenSwarm-<version>.dmg`。

生成后的产物：

- `dist/JiuwenSwarm.app`
- `dist/JiuwenSwarm-<version>.dmg`

验证方式：

1. 双击 `dist/JiuwenSwarm.app`
2. 或挂载 `dist/JiuwenSwarm-<version>.dmg`
3. 将 `JiuwenSwarm.app` 拖到 `Applications`

注意事项：

- 当前 `.app` 未做 `codesign` / notarization，仅适合本机验证或内部测试
- 首次打开可能需要在 Finder 中右键选择“打开”绕过 Gatekeeper
- 如果后续要正式分发，建议补 `.icns`、签名和公证流程

### 构建支持 PTC 模式的 DMG

PTC 模式需要在 PyInstaller 前编译并安装 `packages/ptc-v8-native` 的 Rust/V8
扩展。两个 macOS 打包入口都读取 `JIUWENSWARM_PTC_ENABLED`；未设置时会保留
普通构建行为，设置为真值后才会生成并收集 `jiuwenswarm_ptc_v8` 原生模块。

```bash
# 构建 PTC 原生扩展并打包原生 PyInstaller DMG
export JIUWENSWARM_PTC_ENABLED=true
export JIUWENSWARM_PTC_STORE_ENABLED=true
NOSIGN=1 bash scripts/build-macos.sh

# 如果发布形态是 Electron DMG，使用对应入口
NOSIGN=1 bash scripts/build-electron-exe.sh
```

其中：

- `JIUWENSWARM_PTC_ENABLED` 是构建开关，触发 `maturin build --release --locked`、
  安装 native wheel，并让 `scripts/jiuwenswarm.spec` 在 Windows 和 macOS 上收集
  对应平台的原生扩展（Windows 为 `.pyd`，macOS 为 `.so`）。
- `JIUWENSWARM_PTC_STORE_ENABLED` 是运行时 `store` / `load` 能力开关，不能替代
  构建开关。需要验证持久化能力时，应在启动打包应用的同一 shell 会话中保留它。
- 打包成功后，`.app` 主程序或 Electron 后端旁会写入 `.ptc-enabled`。从 Finder
  双击启动时，冻结入口会据此自动补齐两个 PTC 环境变量；用户显式设置的非空环境变量
  优先级更高，因此可用 `JIUWENSWARM_PTC_ENABLED=false` 临时禁用 PTC。
- `--frontend-only` 只适用于 Electron 前端测试，不包含后端，因此不能作为 PTC
  DMG 验收包。

构建日志应出现 `PTC native packaging: true`、native wheel 构建/安装、
`PTC native frozen bundle verification passed`。该自检在冻结应用内部导入
`jiuwenswarm_ptc_v8` 并实例化 `NativeV8Session`，因此能同时发现“构建环境安装成功、
但 `.app` 没有带上原生模块”的问题。

### Apple Silicon macOS 实测记录

本次在 Apple Silicon macOS arm64 上使用以下命令完成了一次完整原生 DMG 构建：

```bash
JIUWENSWARM_PTC_ENABLED=true NOSIGN=1 bash scripts/build-macos.sh
```

实测结果：

- `maturin build --release --locked` 生成并安装
  `jiuwenswarm_ptc_v8-0.1.0-cp311-abi3-macosx_11_0_arm64.whl`；
- PyInstaller 生成 arm64 `WorkSwarm.app`，其他冻结包自检通过；随后新增的 PTC 自检确认
  native 模块位于 `Contents/Frameworks/jiuwenswarm_ptc_v8/jiuwenswarm_ptc_v8.abi3.so`；
- `WorkSwarm-0.2.10-macos.dmg` 创建成功；本机构建未签名，仅用于本地验证。

随后再次运行同一命令验证新增的自动检查时，native wheel、PyInstaller 和 `.app`
仍然生成成功，`hdiutil verify` 也通过；但既有的 JiuwenMemory Portal 冻结包自检因
loopback Portal 启动超时退出，因此整条脚本没有报告为成功。单独对该次生成的 `.app`
运行 `scripts/verify_ptc_bundle.py` 仍通过。该超时属于 JiuwenMemory Portal 环境问题，
不是 PTC native 模块或本次打包脚本改动引入的问题。

验证过程中发现的独立运行时问题：开启 PTC 的 macOS 验收测试中，20 个 V8/store
用例有 19 个通过；PTC-V-10 失败，因为 shell 进程注册表终止了父进程，却没有递归
终止同一进程树中的 grandchild。该问题发生在 shell 进程清理逻辑，不影响本次 native
wheel、PyInstaller 或 DMG 打包结果，已保留在测试记录中，未在本次打包脚本改动中
掩盖或绕过。

## 技术说明

- **Python 运行时**：PyInstaller 将 Python 解释器及依赖打包进桌面分发目录，目标机器无需安装 Python。
- **桌面窗口**：pywebview 负责加载本地 `http://127.0.0.1:5173` 页面。
- **Node.js**：前端在构建阶段用 Node 编译，运行时只使用静态文件。
- **工作区路径**：与 pip 安装一致，使用 `~/.jiuwenswarm` 作为配置与工作区根目录。
- **安装包制作**：后续使用 Inno Setup 时，请将整个 `dist/jiuwenswarm/` 目录作为安装源，而不是只取单个 exe。
- **macOS DMG**：当前脚本会在 DMG 中附带 `Applications` 快捷方式，方便拖拽安装。

## 常见问题

### 1. 打包失败：找不到 web/dist

先执行 `cd jiuwenswarm/channels/web/frontend && npm run build`，确保 `jiuwenswarm/channels/web/frontend/dist` 存在。

### 2. 运行 exe 报错 ModuleNotFoundError

在 `scripts/jiuwenswarm.spec` 的 `hiddenimports` 中补充缺失模块，然后重新打包。

### 3. exe 体积过大

当前已经使用 `onedir` 模式，便于桌面应用拉起子进程并方便 Inno Setup 安装。若仍需继续缩减体积，可在 `scripts/jiuwenswarm.spec` 的 `excludes` 中排除未用模块。

### 4. 杀毒软件误报

PyInstaller 生成的 exe 可能被误报，可尝试：
- 添加排除规则
- 使用代码签名（若有证书）
---

## 返回导航

- [返回文档首页](../README.md)
- [返回项目首页](../../README_CN.md)
