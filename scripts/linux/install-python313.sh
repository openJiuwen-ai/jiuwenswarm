#!/usr/bin/env bash
# 在麒麟 V10（或其他 glibc 2.28 基线的 aarch64 Linux）上源码编译安装 Python 3.13
# 到 /usr/local。系统自带的 python3 不动，构建链路走 /usr/local/bin/python3.13。
#
# 用法：
#   sudo bash scripts/linux/install-python313.sh
#   # 离线重建可复用本地源码包：
#   sudo PYTHON_SRC_TARBALL=/path/to/Python-3.13.13.tgz bash scripts/linux/install-python313.sh
#
# 验证：
#   /usr/local/bin/python3.13 --version

set -e

PY_VER="${PY_VER:-3.13.13}"
PY_PREFIX="${PY_PREFIX:-/usr/local}"
TARBALL="Python-${PY_VER}.tgz"

# 装编译依赖
echo "[1/4] Installing build dependencies..." >&2
apt-get update -y
apt-get install -y --no-install-recommends \
    build-essential \
    libssl-dev zlib1g-dev libffi-dev \
    libsqlite3-dev libreadline-dev \
    libbz2-dev liblzma-dev libncurses5-dev \
    tk-dev uuid-dev

# 准备源码：PYTHON_SRC_TARBALL 指向本地已缓存的 tarball 时直接复用（离线重建），
# 否则下载。mktemp 目录每次全新，不存在“上次下载残留”，不做恒真的存在性判断。
WORKDIR="$(mktemp -d)"
cd "$WORKDIR"
if [ -n "${PYTHON_SRC_TARBALL:-}" ]; then
    [ -f "$PYTHON_SRC_TARBALL" ] || {
        echo "ERROR: PYTHON_SRC_TARBALL not found: $PYTHON_SRC_TARBALL" >&2; exit 1; }
    echo "[2/4] Using local source tarball: $PYTHON_SRC_TARBALL" >&2
    cp "$PYTHON_SRC_TARBALL" "$TARBALL"
else
    echo "[2/4] Downloading Python $PY_VER source..." >&2
    curl -fLO "https://www.python.org/ftp/python/${PY_VER}/${TARBALL}"
fi

# 解包编译
echo "[3/4] Extracting and configuring..." >&2
tar xzf "$TARBALL"
cd "Python-${PY_VER}"

# --enable-optimizations 跑 PGO（profile-guided optimization），慢但快 ~10%。
# --with-lto 链接时优化。两者合计编译时间在鲲鹏/飞腾 aarch64 上约 5-10 分钟。
# --enable-shared + rpath：内置 Python 运行时自包含拷贝 libpython 时依赖 so 布局。
./configure \
    --prefix="$PY_PREFIX" \
    --enable-optimizations \
    --with-lto \
    --enable-shared \
    LDFLAGS="-Wl,-rpath=${PY_PREFIX}/lib"

echo "[4/4] Building and installing (this takes ~5-10 min on aarch64)..." >&2
make -j"$(nproc)"
make install

# 验证
hash -r
echo "=== Done ===" >&2
"$PY_PREFIX/bin/python3.13" --version
"$PY_PREFIX/bin/python3.13" -m pip --version
echo "" >&2
echo "Add to PATH if not already:" >&2
echo "  export PATH=$PY_PREFIX/bin:\$PATH"
