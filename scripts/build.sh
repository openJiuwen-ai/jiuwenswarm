#!/usr/bin/env bash
# JiuwenSwarm 打包脚本
# 1. 编译前端 (jiuwenswarm/channels/web/frontend)
# 2. 构建 wheel 包（包含前端 dist）

set -e
PROJECT_ROOT="$(cd "$(dirname "$(dirname "$0")")" && pwd)"

echo "[build] 项目根目录: $PROJECT_ROOT"

source "$PROJECT_ROOT/scripts/build-ptc-v8.sh"
if { { [[ -n "${JIUWENSWARM_PTC_ENABLED:-}" ]] && ptc_build_enabled; } || [[ -n "${JIUWENSWARM_PTC_V8_MANIFEST:-}" ]]; } &&
    [[ ! -f "${JIUWENSWARM_PTC_V8_MANIFEST:-}" ]]; then
    echo "PTC-enabled wheel builds require JIUWENSWARM_PTC_V8_MANIFEST. Set JIUWENSWARM_PTC_ENABLED=0 for a regular wheel (see scripts/ptc_v8_release.py)." >&2
    exit 1
fi

# Vite's production chunk rendering can exceed Node's default old-space limit
# on CI agents. Keep an existing NODE_OPTIONS configuration and append the
# build-specific limit so callers can override it with JIUWENSWARM_NODE_HEAP_MB.
NODE_HEAP_MB="${JIUWENSWARM_NODE_HEAP_MB:-4096}"
export NODE_OPTIONS="${NODE_OPTIONS:-} --max-old-space-size=${NODE_HEAP_MB}"


# 版本 PR 只修改根 pyproject.toml；构建入口自动同步 TUI 与 Python 运行时元数据。
uv run --no-project --python 3.11 python "$PROJECT_ROOT/scripts/build_config.py" --sync
uv sync --all-extras \
  --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
  --extra-index-url https://repo.huaweicloud.com/repository/pypi/simple

# 1. 编译前端
WEB_DIR="$PROJECT_ROOT/jiuwenswarm/channels/web/frontend"
if [[ ! -d "$WEB_DIR" ]]; then
    echo "[build] 错误: 前端目录不存在: $WEB_DIR" >&2
    exit 1
fi

echo "[build] 正在编译前端..."
cd "$WEB_DIR"
if [[ ! -d node_modules ]]; then
    echo "[build] 安装 npm 依赖..."
    npm install
fi
# Rollup exceeds the 2 GiB default heap on the CI worker. Explicit Node options take precedence.
NODE_OPTIONS="--max-old-space-size=4096${NODE_OPTIONS:+ $NODE_OPTIONS}" npm run build
# Office task pane, served by the desktop at /office/ (inside the frontend dist built above).
cd "$PROJECT_ROOT/packages/jiuwenswarm-office-addin"
npm ci --no-audit --no-fund
npm run build:desktop
cd "$PROJECT_ROOT"

DIST_DIR="$WEB_DIR/dist"
if [[ ! -d "$DIST_DIR" ]]; then
    echo "[build] 错误: 前端编译输出不存在: $DIST_DIR" >&2
    exit 1
fi
echo "[build] 前端编译完成: $DIST_DIR"

source "$PROJECT_ROOT/scripts/build-ptc-v8.sh"
if [[ -n "${JIUWENSWARM_PTC_ENABLED:-}" ]] && ptc_build_enabled; then
    PTC_PYTHON_PATH="$(python -c 'import sys; print(sys.executable)')"
    build_ptc_native "$PROJECT_ROOT" "$PTC_PYTHON_PATH"
fi

# 临时移走 node_modules，避免被打包进 wheel
NODE_MODULES="$WEB_DIR/node_modules"
NODE_MODULES_BAK="$WEB_DIR/node_modules.bak"
NODE_MODULES_MOVED=false
if [[ -d "$NODE_MODULES" ]]; then
    echo "[build] 临时移走 node_modules 以减小 wheel 体积..."
    mv "$NODE_MODULES" "$NODE_MODULES_BAK"
    NODE_MODULES_MOVED=true
fi

cleanup() {
    # 恢复 node_modules
    if [[ "$NODE_MODULES_MOVED" == "true" && -d "$NODE_MODULES_BAK" ]]; then
        mv "$NODE_MODULES_BAK" "$NODE_MODULES"
        echo "[build] 已恢复 node_modules"
    fi
}
trap cleanup EXIT

# 2. 构建 wheel
echo "[build] 正在构建 wheel 包..."
python -m pip install -q --upgrade build 'wheel>=0.46.3' 'setuptools>=70.1.0' 'packaging>=23.0'
python -m build --wheel --no-isolation

# 确保 dist 目录存在
DIST_OUTPUT="$PROJECT_ROOT/dist"
if [[ ! -d "$DIST_OUTPUT" ]]; then
    mkdir -p "$DIST_OUTPUT"
    echo "[build] 创建 dist 目录: $DIST_OUTPUT"
fi
echo "[build] 完成! wheel 包位于: $DIST_OUTPUT"
ls -la dist/*.whl 2>/dev/null || true

# 3. 构建 TUI wheel
if ! command -v bun &>/dev/null; then
    echo "[build] 跳过 TUI 构建: 未找到 bun 命令" >&2
    echo "完成bun安装: curl -fsSL https://bun.sh/install | bash  # 针对 macOS、Linux 和 WSL" >&2
else
    echo "[build] 正在构建TUI的 wheel包..."
    cd "$PROJECT_ROOT"
    python scripts/build_python_packages.py --target all --clean --install-js-deps
    echo "[build] TUI的 wheel 包构建完成"
fi
