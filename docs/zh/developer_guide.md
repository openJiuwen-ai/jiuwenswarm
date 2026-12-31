# 开发者指南

本文档面向 JiuwenSwarm 项目的开发者，介绍如何从源码搭建开发环境并运行测试。

## 环境要求

| 依赖项 | 版本要求 | 说明 |
|--------|----------|------|
| 操作系统 | Windows 10/11, macOS 10.15+, Linux | 支持主流操作系统 |
| Python | ≥3.11 | 推荐 Python 3.11 |
| Git | 最新版本 | 用于克隆源码 |
| Node.js | ≥18.x | 用于前端界面 |
| Bun | 最新版本 | 用于编译 TUI 前端包 |

## 1. 克隆项目

```bash
git clone <repository-url> jiuwenswarm
cd jiuwenswarm
```

## 2. 使用 `uv` 搭建开发环境

### 安装 `uv` 方式安装

如果尚未安装 `uv`，请先安装：

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

### 创建虚拟环境

使用 `uv` 新建虚拟环境（支持 3.11–3.14 任一版本）：

```bash
uv venv --python=3.11
```

### 激活环境

```bash
# macOS / Linux
source .venv/bin/activate

# Windows
.venv\Scripts\activate
```

### 执行 uv 同步操作

在项目根目录 `jiuwenswarm/` 执行：

```bash
uv sync
```

该命令会根据 `pyproject.toml` 和 `uv.lock` 安装所有依赖，包括开发依赖（如 `pytest`、`pytest-cov`、`pytest-asyncio` 等）。

## 3. 安装 Bun（编译 TUI 前端包）

TUI 前端包需要使用 [Bun](https://bun.sh/) 进行编译。安装方式：

```bash
# macOS、Linux 和 WSL
curl -fsSL https://bun.sh/install | bash

# Windows（通过 PowerShell）
powershell -c "irm bun.sh/install.ps1 | iex"

# 也可通过 npm 安装
npm install -g bun
```

安装完成后，验证：

```bash
bun --version
```

## 4. 开发

完成环境搭建后，即可开始源码及测试用例的开发。

### 项目结构概览

```
jiuwenswarm/
├── jiuwenswarm/           # 项目源码
├── tests/
│   ├── unit_tests/       # 单元测试
│   ├── system_tests/     # 系统测试
│   └── ...
├── docs/                 # 文档
├── pyproject.toml        # 项目配置与依赖声明
├── uv.lock               # 依赖锁定文件
└── pytest.ini            # pytest 配置
```

### 添加依赖

- **运行时依赖**：`uv add <package>`
- **开发依赖**（测试、lint 等工具）：`uv add --dev <package>`

例如：

```bash
uv add --dev pytest-cov pytest-asyncio
```

### 自验证开发流程

修改代码后，需要根据修改的内容类型进行对应的构建和验证：

#### 一键调试模式（推荐）

`debug` 模式把「重新构建 + 重装依赖 + 后台启动」串成一条命令，适合改完代码后完整验证一遍：

```bash
uv run jiuwenswarm-start debug
```

它会依次执行：

1. 在 `jiuwenswarm/channels/web/frontend` 下执行 `npm install`
2. 在同一目录执行 `npm run build`，重新生成 `frontend/dist`
3. 在仓库根目录执行 `uv sync`
4. 后台启动全部服务，终端输出重定向到 `logs/swarm-<时间戳>.log`

只改了 Python 代码时，前端构建（1、2 两步）是纯浪费——加 `--skip-build` 跳过，复用已有的 `frontend/dist`：

```bash
uv run jiuwenswarm-start debug --skip-build
```

如果 `frontend/dist` 不存在或为空，该参数会直接报错并提示你先完整跑一次，避免起来一个前端 404 的服务。

启动后终端会回显服务实际绑定的端口，服务在后台继续运行。跟踪日志：

```bash
tail -f logs/swarm-<时间戳>.log
```

停止后台服务（连同它拉起的 AgentServer / Gateway / Web 子进程一起退出）：

```bash
uv run jiuwenswarm-stop
```

说明：

- `debug` 需要在源码仓库中运行（要构建前端、执行 `uv sync`），安装包环境请直接用 `jiuwenswarm-start all`
- `debug` 不能与 `--name` 组合，它只服务默认实例；多实例调试请用 `jiuwenswarm-start --name <name>`
- 已有 debug 服务在运行时会拒绝重复启动，先执行 `uv run jiuwenswarm-stop`
- 日志文件不会自动清理，需要时手动删除 `logs/swarm-*.log`

运行时异常日志保留文件名、行号、函数名、异常链/组和脱敏后的异常消息与备注，省略源码行和局部变量。
日志脱敏直接读取内存中的异常栈，不通过 `linecache` 查找源码，避免慢速文件系统阻塞业务线程。
栈帧、异常数量和嵌套深度均有上限；单段异常文本、拼接结果及脱敏后的异常诊断统一采用 64 KiB UTF-8 字节预算，超出部分带有省略标记。
异常备注无法读取时会省略备注；格式化或脱敏失败时使用固定安全摘要，并清除原始日志参数和异常帧，源头失败计数保留在 `_source_masking_failures`。
长调用栈最多扫描 4096 帧，保留扫描范围内最内层 64 帧；达到扫描上限时会明确标记更内层位置不可用。

#### 后端代码修改

修改后端 Python 代码后，执行以下命令重新初始化并启动服务：

```bash
uv run jiuwenswarm-init
uv run jiuwenswarm-start
```

#### 前端代码修改

修改前端代码后，需要重新构建前端资源：

```bash
npm run build
```

#### 在系统对话框中选择一个文件

前端可以调用 `src/features/workspace/projectDirectoryPicker.ts` 里的 `selectProjectFile`。例如，选择表格时传入
`{ initialPath: 'D:\\data', extensions: ['.xlsx', '.csv'] }`。目录已存在时直接打开该目录。传入文件路径时打开文件所在目录。
桌面端使用本机对话框，浏览器通过 `path.select_file` 在运行网关的机器上打开对话框。
浏览器端需要支持 `extensions` 的 Gateway。旧版本可能打开上级目录并忽略筛选条件，前端仍会校验所选文件的后缀。

后缀只对本次选择生效。省略 `extensions` 或传入 `null`、`[]` 时沿用原有选择方式。三方 Agent 的程序选择仍在
Windows 上默认显示可执行文件并可切换到全部文件，在其他平台上不限制后缀。
如果桌面宿主不支持指定的过滤条件，调用方会收到 `unsupported`，此时可提示用户升级或手动填写路径。

#### TUI 修改

修改 TUI（终端用户界面）相关代码后，运行开发模式进行调试：

```bash
npm run dev
```

## 5. 验证测试用例

> **重要**：务必使用 `uv run pytest` 而非直接运行 `pytest`，以确保使用 `uv` 管理的虚拟环境中的依赖。

### 运行全部单元测试

```bash
uv run pytest tests/unit_tests/
```

### 运行全部系统测试

```bash
uv run pytest tests/system_tests/
```

### 运行指定测试文件

```bash
uv run pytest tests/unit_tests/agentserver/test_team_config_loader.py
```

### 常见问题排查

**问题：`ModuleNotFoundError: No module named 'xxx'`**

原因：直接运行了系统的 `pytest`，未使用 `uv` 环境。解决方案：

```bash
# 错误写法 - 使用了系统 Python
pytest tests/

# 正确写法 - 通过 uv 运行
uv run pytest tests/
```

**问题：`error: unrecognized arguments: --cov=...`**

原因：`pytest.ini` 中配置了 `--cov` 参数，但当前环境未安装 `pytest-cov`。解决方案：

```bash
uv add --dev pytest-cov pytest-asyncio
```

**问题：测试间状态泄漏导致莫名失败**

如果某个测试单独运行通过但在全量运行时失败，通常是因为某个测试文件在模块级别修改了 `sys.modules` 或全局状态，影响了后续测试的收集或执行。排查时可使用二分法定位：

```bash
# 单独运行通过
uv run pytest tests/unit_tests/xxx/test_foo.py

```

**问题：如何安装 Node.js**

前端开发需要 Node.js 环境。推荐通过 [nvm](https://github.com/nvm-sh/nvm)（Node Version Manager）安装：

```bash
# 安装 nvm（macOS / Linux）
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash

# 重新加载 shell 配置
source ~/.bashrc

# 安装并使用 Node.js 18
nvm install 18
nvm use 18
```

Windows 用户可使用 [nvm-windows](https://github.com/coreybutler/nvm-windows) 或直接从 [Node.js 官网](https://nodejs.org/) 下载安装。

安装完成后，验证版本：

```bash
node --version
# 预期输出：v18.x.x 或更高
```

## 6. 编译包

项目支持两种分发形式：**Python wheel 包**（`.whl`）和**桌面可执行文件**（`.exe` / `.app`）。

### 6.1 wheel 包构建

项目包含两个独立的 wheel 包：

| 包名 | 说明 | 配置文件 |
|------|------|----------|
| `workswarm` | 后端服务主包（含 Web 前端构建产物） | `pyproject.toml` |

#### 6.1.1 一键构建全部（推荐）

在项目根目录执行：

```bash
# macOS / Linux
bash scripts/build.sh
```

该脚本会依次执行：
1. 编译 Web 前端（`jiuwenswarm/channels/web/frontend` 目录下执行 `npm run build`）
2. 构建主包 `workswarm.whl`

产物输出到以下目录：
- `./dist/workswarm-<version>-py3-none-any.whl`（主包）

普通主包构建无需 Rust/V8。需要在主包内启用 PTC 时，提供已验证的
`JIUWENSWARM_PTC_V8_MANIFEST` 并显式设置 `JIUWENSWARM_PTC_ENABLED=true`。
Shell 构建还需要 Rust 和 Cargo。内置清单的主包默认启用 PTC，启动时可用
`JIUWENSWARM_PTC_ENABLED=0` 禁用。清单生成与发布见 [PTC 分发指南](ptc-wheel-distribution.md)。

**在 Apple Silicon Mac 上生成四平台 PTC 全包**

使用与主 WHL 匹配的源码。准备 Python 3.11、Xcode 命令行工具、Rust stable（rustup）、
maturin 1.17.0、Zig 0.14.1（zig 命令可用），以及 Windows x64 CPython 3.11
发行包中含 python3.lib 的 libs 目录。首次构建需要联网获取 V8、MSVC 和 Windows SDK，
请确保有权使用这些工具。无需 Docker。

```bash
rustup target add aarch64-unknown-linux-gnu x86_64-unknown-linux-gnu x86_64-pc-windows-msvc
python3.11 scripts/build_ptc_bundle.py dist/workswarm-*-py3-none-any.whl --python-lib /path/to/windows/libs
```

脚本复用已构建的主包，交叉编译 macOS ARM64、Windows x64、Linux ARM64 和 x64
（glibc 2.28+）的 V8 扩展。成功后替换 `dist/whl-bundle.zip`，可用 `--output`
另指定路径。解压后按 README 安装匹配的一个副包。各平台运行验证须在目标环境完成。

**在 Windows x64 上生成三平台 PTC 包**

使用与主包匹配的源码，在 Visual Studio 的 x64 开发者 PowerShell 中运行。
准备 MSVC C++ 生成工具、Windows SDK、64 位 CPython 3.11、Rust stable
（x86_64-pc-windows-msvc）、maturin 1.17.0 和 Zig 0.14.1，确保命令在 PATH 中可用。
首次运行需要联网下载构建依赖。

```powershell
rustup target add aarch64-unknown-linux-gnu x86_64-unknown-linux-gnu
python scripts/build_ptc_bundle.py dist/workswarm-0.2.12-py3-none-any.whl
```

将示例中的主包路径替换为实际路径。生成的 `dist/whl-bundle.zip` 包含主包、
Windows x64 和 Linux x64、ARM64（glibc 2.28+）三份 V8 副包。
若已有同一份原生源码构建的 macOS ARM64 副包，追加 `--macos-wheel 文件路径`
即可一起归集。脚本校验版本、文件名和平台标签，源码一致性需自行确认。
Windows 主机无需传 `--python-lib`。请在各目标系统分别验证运行结果。

#### 6.1.2 单独构建 jiuwenbox 包

`jiuwenbox` 是独立的沙箱系统包（配置文件 `jiuwenbox/pyproject.toml`），可通过 `scripts/build_python_packages.py` 跳过主包和 TUI sidecar，仅构建 jiuwenbox wheel：

```bash
python scripts/build_python_packages.py --skip-root --skip-sidecar --clean
```

该命令会：

1. 清理 `jiuwenbox/` 下的 `dist/`、`build/`、`jiuwenbox.egg-info`（因 `--clean` 触发）
2. 在 `jiuwenbox/` 目录下执行 `uv build --wheel`，产物输出到 `jiuwenbox/dist/`

产物：`./jiuwenbox/dist/jiuwenbox-<version>-py3-none-any.whl`

> 说明：`build_python_packages.py` 默认会构建主包、TUI sidecar 和 jiuwenbox 三者。仅当需要单独出 jiuwenbox 包时，才用 `--skip-root --skip-sidecar` 跳过另外两者。若三者全部跳过（同时传 `--skip-root --skip-sidecar --skip-jiuwenbox`），脚本会报错退出。

> 注意：`jiuwenbox` 要求 Python `>=3.11`。若构建机器的系统 Python 低于该版本，请显式指定 3.11 解释器（例如 `python3.11 scripts/build_python_packages.py --skip-root --skip-sidecar --clean`），否则构建会因依赖解析失败而报错。

### 6.2 桌面版 EXE / DMG 打包

桌面版通过 [PyInstaller](https://pyinstaller.org/) 将 Python 应用打包为独立可执行文件。

#### 6.2.1 前置条件

- 已安装 `uv`、`Node.js`
- 通过 `uv sync --extra dev` 安装开发依赖（包含 PyInstaller）

#### 6.2.2 Windows 平台打包（EXE）

Windows Electron 正式签名时，`scripts/build-electron-exe.ps1` 会验证转写 wheel 中已有的厂商签名，为未签名的原生库签名并加时间戳，然后更新 wheel 的 `RECORD`、大小和 SHA-256。开启 PTC 后，脚本会在组装后的后端中实际执行 JavaScript，失败时停止打包。

**使用批处理脚本（推荐）：**

```cmd
scripts\build-exe.bat
```

**使用 PowerShell 脚本：**

```powershell
.\scripts\build-exe.ps1
```

产物目录：`dist\jiuwenswarm\jiuwenswarm.exe`

#### 6.2.3 macOS 平台打包（DMG）

```bash
bash scripts/build-macos.sh
```

使用 Developer ID 签名时，两个 macOS 入口都会为随包转写 wheel 内的原生库签名，并更新包内校验信息。设置 `NOTARIZE=1` 后，App 和 DMG 各自通过 Apple 公证（`Accepted`）后才会装订票据。

该脚本会依次执行：
1. 安装 Python 依赖（`uv sync --extra dev`）
2. 编译 Web 前端（`npm run build`）
3. PyInstaller 打包生成 `JiuwenSwarm.app`
4. 使用 `hdiutil` 创建 DMG 安装镜像

产物：`dist/JiuwenSwarm-<version>.dmg`
---

## 返回导航

- [返回文档首页](../README.md)
- [返回项目首页](../../README_CN.md)
