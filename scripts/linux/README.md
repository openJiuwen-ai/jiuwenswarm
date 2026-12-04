# Linux（麒麟 V10）deb 打包：构建机前置与 vendor 约定

`scripts/build-linux-deb.sh` 的配套说明。目标产物：麒麟 V10 arm64 可双击安装的
deb；安装目录 `/opt/jiuwenswarm`。

## 构建机要求

- **aarch64 本机构建**：PyInstaller 不能交叉编译，x86_64 机器打不出 arm64 冻结产物。
- **glibc ≤ 2.28**（麒麟 V10 基线）：高版本 glibc 构建机的冻结产物在目标机报
  `GLIBC_2.31 not found`。最稳妥在麒麟 V10 本机打；用容器时容器基线也要 ≤ 2.28。
- 系统包：`build-essential`、`rsync`、`dpkg-deb`（dpkg-dev）、`libgtk-3-dev`、
  `libwebkit2gtk-4.1-dev`、`libglib2.0-dev`（Electron 运行依赖）、`librsvg2-bin`、
  `curl`、`uv`。
- Python 3.13：系统自带 python3 版本过低，用 `install-python313.sh` 装到 /usr/local
  （或自备同基线 3.13，经 `PYTHON_DIR` 指入）。
- Node / npm：构建前端与 Electron 壳依赖用；版本随仓库 `package.json` 锁。
  新版 electron npm 包不带 postinstall，二进制由脚本兜底跑 `install.js` 从
  github.com 下载；下载不通的环境（麒麟构建机实测常见）设
  `ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/` 走国内镜像。

## vendor 运行时约定

目标机无外网，三套运行时全部进包。构建前放到项目根 `vendor/` 下（也可经环境变量
`NODE_DIR` / `PYTHON_DIR` / `PANDOC_DIR` 指向别处；Node 另支持构建机在线时由
`scripts/build-runtimes.sh` 自动从 nodejs.org 下载缓存到 `vendor/node`）：

### 1. `vendor/node-runtime-linux-arm64/`

```
vendor/node-runtime-linux-arm64/
├── bin/          # node（≥ v22.13）、npm、npx
└── lib/node_modules/   # @playwright/cli 由构建脚本安装（见下）
```

准备：解压 `node-v22.x-linux-arm64.tar.gz` 到该目录即可。`@playwright/cli`
（playwright 技能直接调）由 `build-linux-deb.sh` 在捆绑后 `npm install -g`
装入包内副本，构建机需能访问 npm registry；完全离线时可预装好后整目录作为
`NODE_DIR` 指入（脚本仍会尝试安装一次）。

### 2. `vendor/python-runtime-linux-arm64/`

```
vendor/python-runtime-linux-arm64/
├── bin/          # python3、pip3
├── lib/python3.13/          # stdlib + site-packages
└── lib/libpython3.13.so*    # --enable-shared 产物
```

准备：本机 `python3.13 -m venv` 后按
`requirements-python-runtime.txt` 离线安装（wheels 目录同基线提前 `pip download`）。
这是三套里最麻烦的一套：解释器、libpython、stdlib 必须同基线同版本，打包脚本会做
自包含重建（详见 build-linux-deb.sh 注释）。

### 3. `vendor/pandoc-linux-arm64/`

```
vendor/pandoc-linux-arm64/
└── pandoc        # pandoc 3.x aarch64 二进制
```

准备：pandoc 官方 release 的 `linux-arm64` tarball 解出二进制。

## 开关

沿用仓库其他打包脚本的环境变量风格（布尔接受 1/true/yes/on）：

| 变量 | 默认 | 含义 |
| --- | --- | --- |
| `VERSION` | build_config 解析值 | deb 版本号 |
| `ARCH` | `arm64` | 目标架构（脚本留口，文档只承诺 arm64） |
| `BUILD_DEB` | `1` | `0` = 冻结后端 + 运行时捆绑完即停，不做 staging 与 dpkg-deb |
| `BUNDLE_NODE` / `BUNDLE_PYTHON` / `BUNDLE_PANDOC` | `1` | 分套开关运行时捆绑 |
| `NODE_DIR` / `PYTHON_RUNTIME_DIR`(或 `PYTHON_DIR`) / `PANDOC_DIR` | vendor 约定路径 | 覆盖运行时来源 |
| `PYTHON_BIN` | `python3.13` | 路线 A（离线 wheels 现建 venv）用的构建机解释器 |
| `ELECTRON_DIR` | npm 解析 | 覆盖 Electron 运行时目录 |

## 验收

1. `dpkg-deb -I`：Package/Version/Depends 元数据（Package 必须纯小写
   ASCII：GUI 安装器严守 Debian 规范，中文名会静默失败）。社区单变体无历史包，
   control 不写 Replaces；如需替换旧包名只加 `Replaces`，**禁止 Conflicts/Breaks**
   （aptdaemon 双击安装链路实测：Conflicts 命中即依赖解析失败且无有用报错，
   Breaks 在 dpkg 阶段报「不允许反配置」#0200）。
2. `dpkg-deb -c`：布局与权限（目录 0755、可执行 0755、普通文件 0644、属主 root、
   无 `._*` AppleDouble 残留）。
3. 目标机**双击安装**（不要只用 `dpkg -i`：双击走 aptdaemon，依赖解析与 Conflicts
   处理链路不同，结论会不一样）：图标、开始菜单启动、登录进前端、卸载、重复安装升级。
