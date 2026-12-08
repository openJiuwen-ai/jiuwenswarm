#!/bin/bash
# WorkSwarm Electron Linux（麒麟 V10）deb Build Script
# Usage:
#   Local/full:   bash scripts/build-linux-deb.sh
#   Test build:   bash scripts/build-linux-deb.sh --test
#   Frozen only:  BUILD_DEB=0 bash scripts/build-linux-deb.sh
#
# Build flow:
# 1. Install Python dependencies (uv sync --locked --extra dev)
# 2. Build frontend (vite) + resolve Electron runtime (npm ci / ELECTRON_DIR)
# 3. PyInstaller backend (upstream scripts/jiuwenswarm.spec) + bundle verifiers
# 4. Bundle runtimes (Node / Python / Pandoc) next to the frozen backend
# 5. Assemble staging tree + dpkg-deb
#
# 构建机前置与 vendor 约定见 scripts/linux/README.md。两条红线：
# - 冻结/运行时基建全部复用上游（spec、build_config、build-runtimes.sh），不另起炉灶；
# - deb 元数据与路径只用 ASCII：GUI 安装器严守 Debian 规范，Package 带中文会静默失败。
#
# 环境变量开关（布尔接受 1/true/yes/on，其余为关）：
#   VERSION / ARCH / BUILD_DEB / BUNDLE_NODE / BUNDLE_PYTHON / BUNDLE_PANDOC
#   NODE_DIR / PYTHON_RUNTIME_DIR / PANDOC_DIR / ELECTRON_DIR / PYTHON_BIN

set -euo pipefail

TEST=false
for arg in "$@"; do
    case "$arg" in
        --test) TEST=true ;;
        *) echo "ERROR: unknown argument: $arg" >&2; exit 1 ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
FRONTEND_DIR="$PROJECT_ROOT/jiuwenswarm/channels/web/frontend"
DESKTOP_DIR="$PROJECT_ROOT/jiuwenswarm/channels/desktop/electron"
DIST_DIR="$PROJECT_ROOT/dist"

TRUTHY_RE='^(1|true|yes|on)$'
is_on() { printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]' | grep -Eq "$TRUTHY_RE"; }

# 单变体：社区版不做 stable/preview 双变体。Package 名必须纯小写 ASCII——
# 麒麟 GUI 安装器（gdebi/软件商店）严守 Debian Policy，中文 Package 名静默失败；
# dpkg CLI 容忍中文但 GUI 不容忍，勿再尝试（fork 实测过）。
PACKAGE_NAME="jiuwenswarm"
INSTALL_DIR="/opt/$PACKAGE_NAME"
ARCH="${ARCH:-arm64}"

BUILD_VALUES="$(uv run --no-project --python 3.11 python "$PROJECT_ROOT/scripts/build_config.py" --sync --emit-shell)"
BUILD_DIST_DIR_NAME="$(printf '%s\n' "$BUILD_VALUES" | sed -n 's/^BUILD_DIST_DIR_NAME=//p')"
BUILD_EXECUTABLE_NAME="$(printf '%s\n' "$BUILD_VALUES" | sed -n 's/^BUILD_EXECUTABLE_NAME=//p')"
BUILD_VERSION="$(printf '%s\n' "$BUILD_VALUES" | sed -n 's/^BUILD_VERSION=//p')"
BUILD_DISPLAY_NAME="$(printf '%s\n' "$BUILD_VALUES" | sed -n 's/^BUILD_DISPLAY_NAME=//p')"
if [ -z "$BUILD_VERSION" ] || [ -z "$BUILD_EXECUTABLE_NAME" ] || [ -z "$BUILD_DISPLAY_NAME" ]; then
    echo "ERROR: failed to resolve build config from build_config.py"
    exit 1
fi
VERSION="${VERSION:-$BUILD_VERSION}"

DO_BUILD_DEB=1; is_on "${BUILD_DEB:-1}" || DO_BUILD_DEB=0
DO_BUNDLE_PYTHON=1; is_on "${BUNDLE_PYTHON:-1}" || DO_BUNDLE_PYTHON=0
DO_BUNDLE_PANDOC=1; is_on "${BUNDLE_PANDOC:-1}" || DO_BUNDLE_PANDOC=0

# Node 运行时解析/绑定单一来源在 scripts/build-runtimes.sh（多打包链路共用）；
# 本脚本禁止复制 resolve_node_* 实现，契约测试钉住。
NODE_MINIMUM_VERSION=22.13.0
NODE_DEFAULT_VERSION=v22.13.0
source "$PROJECT_ROOT/scripts/build-runtimes.sh"
# BUNDLE_NODE 的默认值只在 build-runtimes.sh 维护（契约测试钉住），此处仅消费。
DO_BUNDLE_NODE=1; is_on "$BUNDLE_NODE" || DO_BUNDLE_NODE=0

cd "$PROJECT_ROOT"

echo "=== WorkSwarm Electron Build (Linux deb) ==="
echo "Project root: $PROJECT_ROOT"
echo "Package: $PACKAGE_NAME  Version: $VERSION  Arch: $ARCH"
echo "Test: $TEST  BuildDeb: $DO_BUILD_DEB  Bundle node/python/pandoc: $DO_BUNDLE_NODE/$DO_BUNDLE_PYTHON/$DO_BUNDLE_PANDOC"
echo ""

# ── 1. Install Python dependencies ───────────────────────────────────────────
echo "[1/5] Installing locked Python dependencies (uv sync --locked --extra dev)..."
uv sync --locked --extra dev

# ── 2. Frontend + Electron runtime ───────────────────────────────────────────
echo ""
echo "[2/5] Building frontend and resolving Electron runtime..."
cd "$FRONTEND_DIR"
if [ ! -d "node_modules" ]; then
    npm ci --prefer-offline --no-audit --no-fund
fi
ELECTRON=true npm run build
WEB_DIST="$FRONTEND_DIR/dist"
if [ ! -f "$WEB_DIST/index.html" ]; then
    echo "ERROR: frontend build produced no dist/index.html" >&2
    exit 1
fi
cd "$DESKTOP_DIR"
if [ -z "${ELECTRON_DIR:-}" ] && [ ! -x "node_modules/electron/dist/electron" ]; then
    echo "[desktop] Electron runtime missing, running npm ci..."
    npm ci --prefer-offline --no-audit --no-fund
    # 新版 electron npm 包不再带 postinstall，npm ci 后 dist 仍缺失：
    # 显式跑 install.js 兜底下载二进制。
    if [ ! -x "node_modules/electron/dist/electron" ]; then
        node node_modules/electron/install.js
    fi
fi
cd "$PROJECT_ROOT"
ELECTRON_DIST="${ELECTRON_DIR:-}"
if [ -z "$ELECTRON_DIST" ]; then
    for candidate in "$DESKTOP_DIR/node_modules/electron/dist" "$PROJECT_ROOT/node_modules/electron/dist"; do
        if [ -x "$candidate/electron" ]; then
            ELECTRON_DIST="$candidate"
            break
        fi
    done
fi
if [ -z "$ELECTRON_DIST" ] || [ ! -x "$ELECTRON_DIST/electron" ]; then
    echo "ERROR: Electron linux runtime not found (need dist/electron)." >&2
    echo "Set ELECTRON_DIR to an extracted electron linux dist to override." >&2
    exit 1
fi
echo "Electron: $ELECTRON_DIST"

# ── 3. PyInstaller backend ────────────────────────────────────────────────────
echo ""
echo "[3/5] Running PyInstaller (backend, upstream spec)..."
BACKEND_DIST="$DIST_DIR/$BUILD_DIST_DIR_NAME"
rm -rf "$BACKEND_DIST"
uv run pyinstaller scripts/jiuwenswarm.spec --noconfirm
if [ ! -x "$BACKEND_DIST/$BUILD_EXECUTABLE_NAME" ]; then
    echo "ERROR: PyInstaller output not found: $BACKEND_DIST/$BUILD_EXECUTABLE_NAME"
    exit 1
fi

# 冻结自检；verifier 缺失时跳过（上游新增 verifier 不阻断 Linux 链路）。
uv run --no-sync python "$PROJECT_ROOT/scripts/verify_memory_bundle.py" \
    --executable "$BACKEND_DIST/$BUILD_EXECUTABLE_NAME"
# verify_computer_use_bundle.py 不进 Linux 清单：CUA 原生驱动无 Linux 实现，
# 冻结态 cua_config 对 linux 直接返回 unsupported_platform，该 verifier 在
# Linux 必失败。
for verifier in verify_a2ui_bundle.py verify_rsi_bundle.py verify_gateway_extensions_bundle.py \
    verify_gitcode_cli_bundle.py; do
    if [ -f "$PROJECT_ROOT/scripts/$verifier" ]; then
        "$BACKEND_DIST/$BUILD_EXECUTABLE_NAME" "$PROJECT_ROOT/scripts/$verifier"
    else
        echo "  (skip missing verifier: $verifier)"
    fi
done
if [ -f "$PROJECT_ROOT/scripts/verify_gateway_adapter_bundle.py" ]; then
    uv run --no-sync python "$PROJECT_ROOT/scripts/verify_gateway_adapter_bundle.py" \
        --executable "$BACKEND_DIST/$BUILD_EXECUTABLE_NAME"
fi
if [ -f "$PROJECT_ROOT/scripts/verify_playwright_mcp_bundle.py" ] && [ "$DO_BUNDLE_NODE" = "1" ]; then
    # Node 先绑再验：该 verifier 需要 bundled node 在位（见 step 4 顺序）。
    VERIFY_PLAYWRIGHT_MCP=1
else
    VERIFY_PLAYWRIGHT_MCP=0
fi

# ── 4. Bundle runtimes next to the frozen backend ────────────────────────────
# 布局对齐冻结入口契约（scripts/jiuwenswarm_exe_entry.py）：Linux 平台在
# <exe 目录>/runtime/node-runtime 查找内置 Node；Python/Pandoc 同层并列，
# 由 launch.sh 统一前置 PATH。
RUNTIME_DIR="$BACKEND_DIST/runtime"
echo ""
echo "[4/5] Bundling runtimes into $RUNTIME_DIR ..."

if [ "$DO_BUNDLE_NODE" = "1" ]; then
    NODE_VENDOR_DIR="$PROJECT_ROOT/vendor/node-runtime-linux-$ARCH"
    if [ -n "${NODE_DIR:-}" ]; then
        NODE_SRC="$NODE_DIR"
    elif node_runs "$NODE_VENDOR_DIR"; then
        NODE_SRC="$NODE_VENDOR_DIR"
    else
        NODE_SRC="$(resolve_node_dir)"
    fi
    echo "  Node source: $NODE_SRC"
    copy_node_runtime "$NODE_SRC" "$RUNTIME_DIR/node-runtime"
    # playwright-cli skill 直接调内置 npx 下的 @playwright/cli；目标机无外网，构建期装好。
    echo "  Installing @playwright/cli into bundled Node..."
    # npm 全局 prefix 跟随 process.execPath，而 bin/npm 的 shebang 是 env node：
    # 不前置捆绑 bin 会解析到构建机 Node（如 nvm），把包装进构建机而非包内副本。
    PATH="$RUNTIME_DIR/node-runtime/bin:$PATH" \
        "$RUNTIME_DIR/node-runtime/bin/npm" install -g @playwright/cli --no-audit --no-fund
    if [ ! -d "$RUNTIME_DIR/node-runtime/lib/node_modules/@playwright/cli" ]; then
        echo "ERROR: bundled Node has no @playwright/cli after install" >&2
        exit 1
    fi
    if [ "$VERIFY_PLAYWRIGHT_MCP" = "1" ]; then
        JIUWENSWARM_EXPECTED_NODE="$RUNTIME_DIR/node-runtime/bin/node" \
            "$BACKEND_DIST/$BUILD_EXECUTABLE_NAME" "$PROJECT_ROOT/scripts/verify_playwright_mcp_bundle.py"
    fi
fi

if [ "$DO_BUNDLE_PYTHON" = "1" ]; then
    PY_TARGET="$RUNTIME_DIR/python-runtime"
    WHEELS_DIR="$PROJECT_ROOT/vendor/python-runtime-linux-$ARCH-wheels"
    PREBUILT_DIR="${PYTHON_RUNTIME_DIR:-${PYTHON_DIR:-$PROJECT_ROOT/vendor/python-runtime-linux-$ARCH}}"
    rm -rf "$PY_TARGET"
    if [ -d "$WHEELS_DIR" ] && [ -n "$(ls -A "$WHEELS_DIR")" ]; then
        # 路线 A：离线 wheels 现建 venv，再自包含化。
        PY_BIN="${PYTHON_BIN:-python3.13}"
        command -v "$PY_BIN" >/dev/null 2>&1 || PY_BIN="python3"
        "$PY_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 13) else 1)' || {
            echo "ERROR: route A needs Python >= 3.13 on PATH (got: $PY_BIN)" >&2; exit 1; }
        echo "  Python route A: venv + offline wheels ($PY_BIN)"
        "$PY_BIN" -m venv "$PY_TARGET"
        "$PY_TARGET/bin/python3" -m pip install --no-index --no-cache-dir \
            --find-links "$WHEELS_DIR" -r "$SCRIPT_DIR/linux/requirements-python-runtime.txt" | tail -5
        # 自包含化：venv 的 bin/python3.13 是指向构建机解释器的软链，普通 cp 会顺链
        # 写回源文件（源=目标）返 1，set -e 下静默中止后续拷贝——必须 --remove-destination。
        # 解释器二进制、libpython、stdlib 路径全部由 PY_BIN 的 sysconfig 统一解析：
        # 不再二次探测 PATH（NT-11864-003），也不硬编码 /usr/local 前缀（行评
        # 207533832）——标准前缀构建机上解析结果与旧硬编码逐字节相同，非标前缀
        # （如发行版包管理器的 /usr/lib）不再静默降级。
        PY_BASE="$(command -v "$PY_BIN")"
        PY_LIBDIR="$("$PY_BIN" -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR") or "")')"
        PY_LIBSO="$("$PY_BIN" -c 'import sysconfig; print(sysconfig.get_config_var("INSTSONAME") or "")')"
        PY_STDLIB="$("$PY_BIN" -c 'import sysconfig; print(sysconfig.get_paths()["stdlib"] or "")')"
        cp -f --remove-destination "$PY_BASE" "$PY_TARGET/bin/python3.13"
        ln -sf python3.13 "$PY_TARGET/bin/python3"
        mkdir -p "$PY_TARGET/lib"
        if [ -n "$PY_LIBSO" ] && [ -f "$PY_LIBDIR/$PY_LIBSO" ]; then
            cp -f "$PY_LIBDIR/$PY_LIBSO" "$PY_TARGET/lib/"
        else
            echo "  WARNING: libpython ($PY_LIBDIR/${PY_LIBSO:-libpython3.13.so.1.0}) missing; bundled python needs LD_LIBRARY_PATH at runtime"
        fi
        if [ -d "$PY_STDLIB" ]; then
            cp -a "$PY_STDLIB/." "$PY_TARGET/lib/python3.13/"
        else
            echo "  WARNING: stdlib ($PY_STDLIB) missing; stdlib falls back to venv copy"
        fi
        rm -rf "$PY_TARGET/lib/python3.13/test" "$PY_TARGET/lib/python3.13/ensurepip"
        # 删 pyvenv.cfg：否则 CPython 按 home= 把 stdlib 解析回构建机路径；删掉后靠
        # lib/python3.13/os.py landmark 自定位 prefix。缺失的表现是静默退回系统 Python。
        rm -f "$PY_TARGET/pyvenv.cfg"
    elif [ -x "$PREBUILT_DIR/bin/python3" ]; then
        # 路线 B：预建 venv 直接拷。
        echo "  Python route B: prebuilt venv ($PREBUILT_DIR)"
        mkdir -p "$PY_TARGET"
        rsync -a --exclude='__pycache__' --exclude='*.pyc' "$PREBUILT_DIR/" "$PY_TARGET/"
    else
        echo "ERROR: no Python runtime source: neither $WHEELS_DIR (wheels) nor $PREBUILT_DIR (prebuilt venv)." >&2
        echo "       See scripts/linux/README.md for vendor preparation." >&2
        exit 1
    fi
    if [ ! -x "$PY_TARGET/bin/python3" ]; then
        echo "ERROR: bundled Python runtime has no runnable bin/python3" >&2
        exit 1
    fi
    # 麒麟 kysec 对 rsync/cp 出的新 inode 标 unknown 会 EACCES；非麒麟机无此命令即跳过。
    if command -v kysec_set >/dev/null 2>&1; then
        kysec_set -n exectl -v verified "$PY_TARGET/bin/python3" "$PY_TARGET/bin/python3.13" 2>/dev/null || true
    fi
    "$PY_TARGET/bin/python3" --version
fi

if [ "$DO_BUNDLE_PANDOC" = "1" ]; then
    PANDOC_SRC="${PANDOC_DIR:-$PROJECT_ROOT/vendor/pandoc-linux-$ARCH}"
    if [ ! -x "$PANDOC_SRC/pandoc" ]; then
        echo "ERROR: pandoc source missing: $PANDOC_SRC/pandoc" >&2
        exit 1
    fi
    rm -rf "$RUNTIME_DIR/pandoc"
    mkdir -p "$RUNTIME_DIR/pandoc"
    rsync -a "$PANDOC_SRC/" "$RUNTIME_DIR/pandoc/"
    if [ ! -x "$RUNTIME_DIR/pandoc/pandoc" ]; then
        echo "ERROR: bundled pandoc not runnable" >&2
        exit 1
    fi
fi

# ── 5. Staging + deb ──────────────────────────────────────────────────────────
echo ""
echo "[5/5] Assembling staging tree and deb..."
if [ "$DO_BUILD_DEB" = "0" ]; then
    echo "BUILD_DEB=0: frozen backend + runtimes ready at $BACKEND_DIST; skipping deb."
    exit 0
fi
for tool in dpkg-deb rsync; do
    command -v "$tool" >/dev/null 2>&1 || { echo "ERROR: required tool missing: $tool" >&2; exit 1; }
done

# 固定目录每次全删重建：复用目录会把上轮残留混进 deb。
STAGE="$DIST_DIR/linux-deb-staging"
rm -rf "$STAGE"
DEB_ROOT="$STAGE/$PACKAGE_NAME"
OPT_DIR="$DEB_ROOT$INSTALL_DIR"
RES_DIR="$OPT_DIR/electron/resources"
mkdir -p "$RES_DIR/app" "$RES_DIR/backend" \
    "$DEB_ROOT/usr/share/applications" "$DEB_ROOT/usr/share/pixmaps" \
    "$DEB_ROOT/usr/bin" "$DEB_ROOT/DEBIAN"

# 5.1 Electron runtime：删 chrome-sandbox（目标机 SUID sandbox 起不来，--no-sandbox
# 由 launch.sh 走命令行传入）。
echo "  Copying Electron runtime..."
cp -a "$ELECTRON_DIST/." "$OPT_DIR/electron/"
rm -f "$OPT_DIR/electron/chrome-sandbox"
# 主二进制重命名为产品名：main.cjs 以 app.isPackaged（二进制 basename ≠ electron）
# 判定打包态——为 false 时不自配 loopback CDP 端口、electron-main.log 不落盘，
# 启动即抛 "Electron must be started through launch.cjs"。
mv "$OPT_DIR/electron/electron" "$OPT_DIR/electron/$BUILD_DISPLAY_NAME"
chmod 0755 "$OPT_DIR/electron/$BUILD_DISPLAY_NAME"

# 5.2 Shell（上游壳全量 cjs + 图标 + 前端 dist + MCP 运行时）
echo "  Copying Electron shell and frontend dist..."
cp "$DESKTOP_DIR"/*.cjs "$RES_DIR/app/"
cp "$FRONTEND_DIR/public/logo.png" "$RES_DIR/app/logo.png"
if [ -f "$FRONTEND_DIR/public/logo.svg" ]; then
    cp "$FRONTEND_DIR/public/logo.svg" "$RES_DIR/app/logo.svg"
fi
cp -R "$WEB_DIST" "$RES_DIR/app/dist"

MCP_PACKAGE_SPEC="$(sed -n "s/^const PLAYWRIGHT_MCP_PACKAGE = '\([^']*\)';/\1/p" "$DESKTOP_DIR/main.cjs")"
MCP_PACKAGE_NAME="${MCP_PACKAGE_SPEC%@*}"
MCP_PACKAGE_VERSION="${MCP_PACKAGE_SPEC##*@}"
if [ -z "$MCP_PACKAGE_SPEC" ] || [ "$MCP_PACKAGE_NAME" = "$MCP_PACKAGE_SPEC" ] || [ -z "$MCP_PACKAGE_VERSION" ]; then
    echo "ERROR: failed to parse PLAYWRIGHT_MCP_PACKAGE from main.cjs"
    exit 1
fi
# Electron 应用名：决定 userData 目录（~/.config/<应用名>）与 Wayland app_id。
ELECTRON_APP_NAME="jiuwenswarm-electron"
cat > "$RES_DIR/app/package.json" << PKGJSON
{
    "name": "$ELECTRON_APP_NAME",
    "version": "$VERSION",
    "main": "main.cjs",
    "dependencies": {
        "$MCP_PACKAGE_NAME": "$MCP_PACKAGE_VERSION"
    }
}
PKGJSON
echo "  Installing bundled MCP runtime ($MCP_PACKAGE_SPEC)..."
pushd "$RES_DIR/app" >/dev/null
npm install --omit=dev --no-audit --no-fund
popd >/dev/null
if [ ! -d "$RES_DIR/app/node_modules/@playwright/mcp" ]; then
    echo "ERROR: bundled @playwright/mcp runtime is missing" >&2
    exit 1
fi
if [ "$TEST" = true ]; then
    echo "test" > "$RES_DIR/app/.test"
fi

REQUIRED_FILES=(main.cjs preload.cjs cdp_port.cjs update_shutdown.cjs browser_panels.cjs
    browser_downloads.cjs browser_download_bubble.cjs share_image_export.cjs
    display_media_picker.cjs media_device_permissions.cjs application_presentation.cjs
    application_transition.cjs presentation_preload.cjs app_market_windows.cjs
    app_market_resources.cjs target_mcp_wrapper.cjs logo.png
    dist/bubble.html dist/index.html package.json
    node_modules/@playwright/mcp/package.json node_modules/@playwright/mcp/cli.js)
for required in "${REQUIRED_FILES[@]}"; do
    if [ ! -f "$RES_DIR/app/$required" ]; then
        echo "ERROR: required Electron resource missing: $required" >&2
        exit 1
    fi
done

# 5.3 Frozen backend + runtimes（step 4 的产物整体入位）
echo "  Copying frozen backend..."
cp -a "$BACKEND_DIST/." "$RES_DIR/backend/"

# 裁剪：Electron 形态 --server-only 不开窗，skill 子进程只 import 库本身。
# 清单与后端启动路径绑定，上游改启动逻辑时需同步回看。
INTERNAL_DIR="$RES_DIR/backend/_internal"
rm -rf "$INTERNAL_DIR/PyQt6" "$INTERNAL_DIR/share/icons" "$INTERNAL_DIR/system-libs" "$INTERNAL_DIR/gi_typelibs"
rm -rf "$INTERNAL_DIR/mypy" "$INTERNAL_DIR/ruff" "$INTERNAL_DIR/pytest" "$INTERNAL_DIR/pytest_asyncio" "$INTERNAL_DIR/_pytest"
rm -f "$INTERNAL_DIR/libgbm.so.1" "$INTERNAL_DIR/libmali.so.0"
PY_RT="$RES_DIR/backend/runtime/python-runtime"
if [ -d "$PY_RT/lib" ]; then
    rm -rf "$PY_RT/lib"/python3.*/config-*
    rm -rf "$PY_RT/lib"/python3.*/{idlelib,tkinter,turtledemo}
    find "$PY_RT" -type d -name __pycache__ -prune -exec rm -rf {} +
    find "$PY_RT/lib"/python3.*/site-packages -maxdepth 2 -type d \( -name tests -o -name test \) -prune -exec rm -rf {} + 2>/dev/null || true
fi

# 5.4 launch.sh：DIR 自解析（安装路径变化不破坏脚本）；--no-sandbox 等开关只能走
# 命令行（Chromium 沙箱初始化早于 appendSwitch）。
cat > "$OPT_DIR/launch.sh" << LAUNCHSH
#!/bin/sh
# WorkSwarm launcher（deb 安装态）。自解析安装目录，不写死路径。
DIR="\$(cd "\$(dirname "\$0")" && pwd)"
chmod +x "\$DIR/electron/$BUILD_DISPLAY_NAME" "\$DIR/electron/resources/backend/$BUILD_EXECUTABLE_NAME" 2>/dev/null || true
# 内置运行时前置 PATH：Node（技能/MCP）、Python（markitdown 等工具子进程）、Pandoc。
export PATH="\$DIR/electron/resources/backend/runtime/node-runtime/bin:\$DIR/electron/resources/backend/runtime/python-runtime/bin:\$DIR/electron/resources/backend/runtime/pandoc:\$PATH"
# 自包含 Python 的 libpython 靠 LD_LIBRARY_PATH 命中包内 so（构建机 rpath 在目标机不存在）。
export LD_LIBRARY_PATH="\$DIR/electron/resources/backend/runtime/python-runtime/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
: "\${DISPLAY:=:0}"; export DISPLAY
# core 的 POSIX 进程组守护（wrap_posix_command）以 sys.executable 重入冻结体跑
# _posix_command.py 再 exec 真实命令；冻结入口早期分发该形态（上游
# _dispatch_core_posix_command）。守护保持默认开启，不要设置
# JW_START_NEW_SESSION=0 关闭它：关闭后取消/超时只杀直接子进程，/bin/sh -c
# 的孙进程树会残留孤儿。重入开销已在麒麟 V10 SP1 aarch64 装机冻结体实测
# （2026-12-07，beta8）：守护形态端到端 0.16~0.2s/次（页缓存热），onedir
# 无解压、入口早期分发不引导整个 app，相对会话墙钟可忽略。
# 麒麟 V10 的显示缩放做在 X11 层（会话 Xft.dpi，Qt/GTK 均被会话固定走 X11）；
# Electron 在 Wayland 会话默认选原生 Wayland，只认合成器输出缩放（麒麟配的是
# 1），整界面会按 1 倍渲染在高分屏上、过小。强制走 XWayland，与系统其余应用
# 同一缩放链路；纯 X11 会话下该参数无副作用。
exec "\$DIR/electron/$BUILD_DISPLAY_NAME" --class=$PACKAGE_NAME --no-sandbox --no-zygote --disable-gpu --disable-dev-shm-usage --ozone-platform=x11 "\$DIR/electron/resources/app" "\$@"
LAUNCHSH
chmod 0755 "$OPT_DIR/launch.sh"

cat > "$DEB_ROOT/usr/bin/$PACKAGE_NAME" << WRAPPER
#!/bin/sh
exec "$INSTALL_DIR/launch.sh" "\$@"
WRAPPER
chmod 0755 "$DEB_ROOT/usr/bin/$PACKAGE_NAME"

# 5.5 desktop 入口与图标。kylin-installer 找图标不读 control 的 Icon:，按 Package 名
# 拼 <Package>.png，故 pixmaps/hicolor/UKUI 主题都铺同名 png。
cat > "$DEB_ROOT/usr/share/applications/$PACKAGE_NAME.desktop" << DESKTOPFILE
[Desktop Entry]
Type=Application
Name=$BUILD_DISPLAY_NAME
Comment=Multi-agent collaboration workspace
Exec=/usr/bin/$PACKAGE_NAME
Icon=/usr/share/pixmaps/$PACKAGE_NAME.png
Terminal=false
Categories=Office;Development;
StartupWMClass=$PACKAGE_NAME
DESKTOPFILE
chmod 0644 "$DEB_ROOT/usr/share/applications/$PACKAGE_NAME.desktop"

# Wayland 图标别名入口：Wayland 合成器/任务栏不读 WM_CLASS，而是拿 app_id 按
# 文件名匹配 <app_id>.desktop 取窗口与任务栏图标；Electron 的 app_id 即应用名
# （package.json 的 name），与主入口文件名不同，缺这份别名时窗口/任务栏图标
# 回退成系统默认（齿轮）。NoDisplay=true 保证不进菜单，只供图标匹配；不写
# StartupWMClass，避免 X11 下与主入口争抢同一窗口。
cat > "$DEB_ROOT/usr/share/applications/$ELECTRON_APP_NAME.desktop" << DESKTOPALIAS
[Desktop Entry]
Type=Application
Name=$BUILD_DISPLAY_NAME
Comment=Multi-agent collaboration workspace
Exec=/usr/bin/$PACKAGE_NAME
Icon=/usr/share/pixmaps/$PACKAGE_NAME.png
Terminal=false
NoDisplay=true
DESKTOPALIAS
chmod 0644 "$DEB_ROOT/usr/share/applications/$ELECTRON_APP_NAME.desktop"

ICON_SRC="$FRONTEND_DIR/public/logo.png"
if [ ! -f "$ICON_SRC" ]; then
    echo "ERROR: required icon missing: $ICON_SRC" >&2
    exit 1
fi
ICON_SIZES="16x16 24x24 32x32 48x48 64x64 128x128 256x256"
UKUI_THEMES="bloom ukui-icon-theme-default ukui-icon-theme-classical ukui-icon-theme-fashion dark-sense"
for size in $ICON_SIZES; do
    mkdir -p "$DEB_ROOT/usr/share/icons/hicolor/$size/apps"
    install -m 0644 "$ICON_SRC" "$DEB_ROOT/usr/share/icons/hicolor/$size/apps/$PACKAGE_NAME.png"
done
for theme in $UKUI_THEMES; do
    for size in $ICON_SIZES; do
        mkdir -p "$DEB_ROOT/usr/share/icons/$theme/$size/apps"
        install -m 0644 "$ICON_SRC" "$DEB_ROOT/usr/share/icons/$theme/$size/apps/$PACKAGE_NAME.png"
    done
done
# bloom 主题另有一套 icons/bloom/apps/<size>/ 布局，缺一份即显示默认图标。
for size in 16 24 32 48 64 128 256; do
    mkdir -p "$DEB_ROOT/usr/share/icons/bloom/icons/bloom/apps/$size"
    install -m 0644 "$ICON_SRC" "$DEB_ROOT/usr/share/icons/bloom/icons/bloom/apps/$size/$PACKAGE_NAME.png"
done
install -m 0644 "$ICON_SRC" "$DEB_ROOT/usr/share/pixmaps/$PACKAGE_NAME.png"
install -m 0644 "$ICON_SRC" "$DEB_ROOT/usr/share/pixmaps/$PACKAGE_NAME"
if [ -f "$FRONTEND_DIR/public/logo.svg" ]; then
    install -m 0644 "$FRONTEND_DIR/public/logo.svg" "$DEB_ROOT/usr/share/pixmaps/$PACKAGE_NAME.svg"
fi

# 5.6 维护脚本：全部可重复执行（安装器可能因依赖重跑 postinst，卸载可能先 remove 再 purge）。
cat > "$DEB_ROOT/DEBIAN/preinst" << PREINST
#!/bin/sh
# 安装/升级前停掉在跑的旧进程，避免文件占用与端口残留。无 pkill 即跳过（幂等）。
set -e
OPT_PATH="$INSTALL_DIR"
if command -v pkill >/dev/null 2>&1; then
    pkill -f "\$OPT_PATH/" 2>/dev/null || true
    i=0
    while [ \$i -lt 8 ] && pgrep -f "\$OPT_PATH/" >/dev/null 2>&1; do
        sleep 1; i=\$((i+1))
    done
    pkill -9 -f "\$OPT_PATH/" 2>/dev/null || true
fi
exit 0
PREINST

cat > "$DEB_ROOT/DEBIAN/postinst" << POSTINST
#!/bin/sh
# 桌面/图标缓存刷新 + 会话用户桌面快捷方式。全部带 command -v 守卫、失败仅 WARN（幂等）。
set -e
refresh_caches() {
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
    for theme in hicolor $UKUI_THEMES; do
        if [ -f "/usr/share/icons/\$theme/index.theme" ] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
            gtk-update-icon-cache -q -t -f "/usr/share/icons/\$theme" || true
        fi
    done
    touch /usr/share/pixmaps/.icon-theme.cache 2>/dev/null || true
    command -v update-mime-database >/dev/null 2>&1 && update-mime-database /usr/share/mime || true
}
place_desktop_shortcut() {
    # 解析图形会话用户：SUDO_UID → SUDO_USER → ukui 会话进程属主 → 放弃。
    uid=""
    if [ -n "\${SUDO_UID:-}" ]; then uid="\$SUDO_UID"
    elif [ -n "\${SUDO_USER:-}" ]; then uid="\$(getent passwd "\$SUDO_USER" 2>/dev/null | cut -d: -f3 || true)"
    else
        pid="\$(pgrep -x ukui-session 2>/dev/null | head -1 || true)"
        [ -z "\$pid" ] && pid="\$(pgrep -f ukui-kwin 2>/dev/null | head -1 || true)"
        [ -n "\$pid" ] && uid="\$(stat -c %u "/proc/\$pid" 2>/dev/null || true)"
    fi
    [ -z "\$uid" ] || [ "\$uid" = "0" ] && return 0
    user="\$(getent passwd "\$uid" 2>/dev/null | cut -d: -f1 || true)"
    home="\$(getent passwd "\$uid" 2>/dev/null | cut -d: -f6 || true)"
    [ -z "\$user" ] || [ -z "\$home" ] || [ ! -d "\$home" ] && return 0
    command -v runuser >/dev/null 2>&1 || return 0
    desktop="\$(runuser -u "\$user" -- env HOME="\$home" xdg-user-dir DESKTOP 2>/dev/null || true)"
    case "\$desktop" in
        ""|"\$home") desktop="\$home/Desktop"; [ -d "\$home/桌面" ] && desktop="\$home/桌面" ;;
    esac
    [ -d "\$desktop" ] || return 0
    # 写入全程降权到目标用户（行评 207533774）：桌面目录用户可写，root 直写存在
    # 预置软链被跟随、root 写穿到系统文件的攻击面；降权写入后文件属主天然为
    # 目标用户，无需再修正属主。先 rm 再 cp：不跟随用户预置软链；目标/源路径
    # 经 sh -c 位置参数传入，HOME 含空格或特殊字符同样安全。
    runuser -u "\$user" -- /bin/sh -c 'rm -f "\$1" && cp "\$2" "\$1" && chmod 0755 "\$1"' sh "\$desktop/$PACKAGE_NAME.desktop" /usr/share/applications/$PACKAGE_NAME.desktop || return 0
    if command -v gio >/dev/null 2>&1; then
        runuser -u "\$user" -- env HOME="\$home" gio set "\$desktop/$PACKAGE_NAME.desktop" metadata::trusted true 2>/dev/null || true
    fi
    return 0
}
refresh_caches
place_desktop_shortcut || true
exit 0
POSTINST

cat > "$DEB_ROOT/DEBIAN/prerm" << PRERM
#!/bin/sh
# 仅 remove/purge 停进程；upgrade/deconfigure 放行（升级由新版 preinst 兜底，幂等）。
set -e
case "\${1:-}" in
    remove|purge) ;;
    *) exit 0 ;;
esac
OPT_PATH="$INSTALL_DIR"
if command -v pkill >/dev/null 2>&1; then
    pkill -f "\$OPT_PATH/" 2>/dev/null || true
    i=0
    while [ \$i -lt 8 ] && pgrep -f "\$OPT_PATH/" >/dev/null 2>&1; do
        sleep 1; i=\$((i+1))
    done
    pkill -9 -f "\$OPT_PATH/" 2>/dev/null || true
fi
exit 0
PRERM

cat > "$DEB_ROOT/DEBIAN/postrm" << POSTRM
#!/bin/sh
# 仅 remove/purge 清理；upgrade 时 old postrm 在新文件解包后跑，rm -rf 安装目录会自毁升级。
set -e
case "\${1:-}" in
    remove|purge) ;;
    *) exit 0 ;;
esac
[ -d "$INSTALL_DIR" ] && rm -rf "$INSTALL_DIR"
# 系统 .desktop 仍在说明是升级/并存包拥有该文件，不动用户桌面副本。
if [ ! -f /usr/share/applications/$PACKAGE_NAME.desktop ]; then
    # getent 枚举全部真实 HOME（覆盖自定义 HOME 与 root 图形会话），缺 getent 时退回
    # /home/*；目录不存在的条目（如未挂载的网络 HOME）由循环内 [ -d ] 跳过。
    { command -v getent >/dev/null 2>&1 && getent passwd | cut -d: -f6; ls -d /home/* 2>/dev/null; } | sort -u | while IFS= read -r home; do
        [ -d "\$home" ] || continue
        for desktop in "\$home/Desktop" "\$home/桌面"; do
            # 末尾 || true：set -e 下最后一轮 [ -f ] 失败会让 for 整体返回非零。
            { [ -f "\$desktop/$PACKAGE_NAME.desktop" ] && rm -f "\$desktop/$PACKAGE_NAME.desktop"; } || true
        done
    done
fi
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
for theme in hicolor $UKUI_THEMES; do
    if [ -f "/usr/share/icons/\$theme/index.theme" ] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t -f "/usr/share/icons/\$theme" || true
    else
        rm -f "/usr/share/icons/\$theme/icon-theme.cache" "/usr/share/icons/\$theme/.icon-theme.cache."* 2>/dev/null || true
    fi
done
# 用户数据（~/.jiuwenswarm）保留，purge 也不删。
exit 0
POSTRM
chmod 0755 "$DEB_ROOT/DEBIAN/preinst" "$DEB_ROOT/DEBIAN/postinst" "$DEB_ROOT/DEBIAN/prerm" "$DEB_ROOT/DEBIAN/postrm"

# control：只写 Replaces 不写 Conflicts/Breaks——双击安装走 aptdaemon，aptd 反扫已装包
# Conflicts 命中即依赖解析失败（进度卡 0-1% 无有用报错）；Breaks 在 dpkg 阶段报
# 「不允许反配置」#0200。均真机双击实测，aptd 直连的合成测试复现不了。
# 社区单变体无历史包需替换，故此处不写 Replaces；如未来需要替换旧包名，只加 Replaces。
cat > "$DEB_ROOT/DEBIAN/control" << CONTROL
Package: $PACKAGE_NAME
Version: $VERSION
Section: x11
Priority: optional
Architecture: $ARCH
Maintainer: openJiuwen <contact@openjiuwen.com>
Depends: libgtk-3-0, libnss3, libxss1, libasound2, libgbm1, libnotify4, libxtst6, libatk-bridge2.0-0, libatk1.0-0, libcups2, libdrm2, libxkbcommon0, libxcomposite1, libxdamage1, libxfixes3, libxrandr2, libx11-xcb1, libdbus-1-3, libglib2.0-0
Homepage: https://openjiuwen.com
Description: $BUILD_DISPLAY_NAME desktop (Electron + bundled runtimes)
 Multi-agent collaboration workspace with bundled Electron shell,
 Node/Python/Pandoc runtimes; offline-capable after install.
CONTROL
chmod 0644 "$DEB_ROOT/DEBIAN/control"

# 5.7 权限/属主/垃圾清理：deb 对权限属主敏感；跨机拷贝的源码树可能带 ._* 垃圾
# 文件，入包前必须清零。
find "$DEB_ROOT" -type d -exec chmod 0755 {} +
chmod 0755 "$RES_DIR/backend/$BUILD_EXECUTABLE_NAME" "$OPT_DIR/electron/$BUILD_DISPLAY_NAME" \
    "$OPT_DIR/launch.sh" "$DEB_ROOT/usr/bin/$PACKAGE_NAME"
find "$RES_DIR/backend/runtime" -type f \
    \( -name electron -o -name 'python3*' -o -name node -o -name npx -o -name npm -o -name pandoc \) \
    -exec chmod 0755 {} + 2>/dev/null || true
find "$DEB_ROOT" -name '._*' -type f -delete
REMAINING_JUNK_FILES="$(find "$DEB_ROOT" -name '._*' -type f | wc -l | tr -d ' ')"
if [ "$REMAINING_JUNK_FILES" != "0" ]; then
    echo "ERROR: ._* junk files remain in staging" >&2
    exit 1
fi
if command -v kysec_set >/dev/null 2>&1; then
    find "$RES_DIR/backend" -type f \( -name '*.so*' -o -perm -u+x \) -print0 2>/dev/null \
        | xargs -0 -r -n 200 kysec_set -n exectl -v verified 2>/dev/null || true
fi

# 5.8 打包
DEB_PATH="$DIST_DIR/${PACKAGE_NAME}_${VERSION}_${ARCH}.deb"
rm -f "$DEB_PATH"
dpkg-deb --build --root-owner-group "$DEB_ROOT" "$DEB_PATH"

echo ""
echo "=== Build complete ==="
ls -lh "$DEB_PATH"
dpkg-deb -I "$DEB_PATH"
# || true：head 提前关管道会让 dpkg-deb 的 tar 收 SIGPIPE 退出非零，
# pipefail 下把已成功的构建标成失败（deb 在此之前已完整生成）。
dpkg-deb -c "$DEB_PATH" | head -12 || true
echo "Key paths:"
dpkg-deb -c "$DEB_PATH" | grep -E "$INSTALL_DIR/(launch.sh|electron/$BUILD_DISPLAY_NAME|electron/resources/(app/main.cjs|backend/$BUILD_EXECUTABLE_NAME))$|usr/bin/$PACKAGE_NAME$|usr/share/applications/($PACKAGE_NAME|$ELECTRON_APP_NAME).desktop|pixmaps/$PACKAGE_NAME.png" || true
echo "Acceptance: 目标机双击安装验证（不要只用 dpkg -i，aptdaemon 链路结论不同）。"
