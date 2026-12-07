#!/usr/bin/env bash
# Build inside the arm64 Buster image in electron-linux.Dockerfile.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
if [[ $(uname -m) != aarch64 || $(getconf GNU_LIBC_VERSION) != 'glibc 2.28' ]]; then
    echo "Build this package on arm64 with glibc 2.28" >&2
    exit 1
fi

metadata=$(uv run --no-project --python 3.11 python scripts/build_config.py --sync --emit-shell)
eval "$metadata"
uv sync --locked --extra dev --python 3.11
python=$root/.venv/bin/python
frontend=jiuwenswarm/channels/web/frontend
desktop=jiuwenswarm/channels/desktop/electron
tui=jiuwenswarm/channels/tui/frontend
if [[ -z ${PREBUILT_FRONTEND:-} ]]; then
    (cd "$frontend" && npm ci --prefer-offline --no-audit --no-fund && ELECTRON=true npm run build)
    (cd packages/jiuwenswarm-office-addin && npm ci --prefer-offline --no-audit --no-fund && npm run build:desktop)
else
    mkdir -p "$frontend/dist"
    cp -a "$PREBUILT_FRONTEND/." "$frontend/dist/"
fi
for resource in index.html bubble.html office; do test -e "$frontend/dist/$resource"; done
.venv/bin/pyinstaller --noconfirm scripts/jiuwenswarm.spec

# Keep intermediate payloads on the Linux filesystem to preserve modes and links.
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
chmod 755 "$stage"
prefix="/opt/$BUILD_DISPLAY_NAME"
product="$stage$prefix"
resources="$product/resources"
app="$resources/app"
mkdir -p "$app" "$stage/DEBIAN" "$stage/usr/bin" "$stage/usr/share/applications"
(cd "$desktop" && npm ci --ignore-scripts --no-audit --no-fund)
if [[ -n ${ELECTRON_ZIP:-} ]]; then
    version=$(node -p "require('./$desktop/package.json').devDependencies.electron")
    digest=$(node -p "require('./$desktop/node_modules/electron/checksums.json')['electron-v$version-linux-arm64.zip']")
    printf '%s  %s\n' "$digest" "$ELECTRON_ZIP" | sha256sum --check -
    unzip -q "$ELECTRON_ZIP" -d "$product"
else
    (cd "$desktop" && node node_modules/electron/install.js)
    cp -a "$desktop/node_modules/electron/dist/." "$product/"
fi
mv "$product/electron" "$product/$BUILD_EXECUTABLE_NAME"
cp "$desktop"/*.cjs "$app/"
cp "$frontend/public/logo.svg" "$app/"
"$python" - "$BUILD_VERSION" "$app" "$frontend/public/logo.ico" <<'PY'
import json
import sys
from pathlib import Path
from PIL import Image

version, destination, icon = sys.argv[1:]
app = Path(destination)
(app / 'package.json').write_text(json.dumps({'name': 'jiuwenswarm-electron', 'version': version, 'main': 'main.cjs'}))
with Image.open(icon) as source:
    source.save(app / 'logo.png')
PY
cp -a "dist/$BUILD_DIST_DIR_NAME" "$resources/backend"
test -x "$resources/backend/$BUILD_EXECUTABLE_NAME"
ln -s ../backend/_internal/jiuwenswarm/channels/web/frontend/dist "$app/dist"
test -s "$app/dist/index.html"

# Reuse the project's verified offline bundle for the Electron MCP wrapper.
mcp=jiuwenswarm/resources/runtime/playwright-mcp
mcp_archive=$(node -p "require('./$mcp/manifest.json').archive")
mcp_hash=$(node -p "require('./$mcp/manifest.json').archive_sha256")
printf '%s  %s\n' "$mcp_hash" "$mcp/$mcp_archive" | sha256sum --check -
unzip -q "$mcp/$mcp_archive" -d "$app"
test -s "$app/node_modules/@playwright/mcp/cli.js"

# The TUI's Node entry shares the bundled runtime with desktop skills.
runtime="$resources/node-runtime"
mkdir -p "$runtime/bin" "$runtime/lib/node_modules"
cp -L "$(command -v node)" "$runtime/bin/node"
npm_dir=$(dirname "$(dirname "$(readlink -f "$(command -v npm)")")")
cp -a "$npm_dir" "$runtime/lib/node_modules/npm"
for cli in npm npx; do ln -s "../lib/node_modules/npm/bin/$cli-cli.js" "$runtime/bin/$cli"; done
(cd "$tui" && npm ci --no-audit --no-fund && npm run build && npm prune --omit=dev --ignore-scripts --no-audit --no-fund)
mkdir -p "$resources/tui"
cp -a "$tui/dist" "$tui/node_modules" "$tui/package.json" "$resources/tui/"
cat > "$resources/backend/jiuwenswarm-tui" <<'TUI'
#!/bin/sh
resources=$(dirname "$(dirname "$(readlink -f "$0")")")
exec "$resources/node-runtime/bin/node" "$resources/tui/dist/index.js" "$@"
TUI
chmod 755 "$resources/backend/jiuwenswarm-tui"
bash scripts/linux/stage-desktop.sh "$stage" "$BUILD_DISPLAY_NAME" "$BUILD_EXECUTABLE_NAME" \
    "$BUILD_BUNDLE_IDENTIFIER" "$BUILD_PACKAGE_NAME"
icon_size=$("$python" -c 'from PIL import Image; import sys; print(Image.open(sys.argv[1]).width)' "$app/logo.png")
install -Dm644 "$app/logo.png" "$stage/usr/share/icons/hicolor/${icon_size}x${icon_size}/apps/$BUILD_PACKAGE_NAME.png"

deb_version=$(printf '%s' "$BUILD_VERSION" | sed -E 's/\.(alpha|beta|rc)([0-9]+)$/~\1\2/')
if [[ -n ${DEB_REVISION:-} ]]; then
    deb_version+="-$DEB_REVISION"
fi
# Libraries Electron links directly, plus the ones it loads at run time
# (libnotify, libsecret, libXtst) and xdg-utils for opening links and files:
# dpkg can only refuse an incomplete system for what is declared here.
depends=(
    'libc6 (>= 2.28)' libstdc++6 libgtk-3-0 libnss3 libnspr4 libgbm1 libasound2 libxss1
    libx11-6 libx11-xcb1 libxcb1 libxcomposite1 libxdamage1 libxext6 libxfixes3 libxrandr2
    libxkbcommon0 libdrm2 libdbus-1-3 libcups2 libatk1.0-0 libatk-bridge2.0-0 libatspi2.0-0
    libpango-1.0-0 libcairo2 libglib2.0-0 libxtst6 libnotify4 libsecret-1-0 libuuid1 xdg-utils
)
depends_field=$(printf '%s, ' "${depends[@]}")
cat > "$stage/DEBIAN/control" <<CONTROL
Package: $BUILD_PACKAGE_NAME
Version: $deb_version
Architecture: arm64
Maintainer: JiuwenSwarm developers
Section: utils
Priority: optional
Installed-Size: $(du -sk --exclude=DEBIAN "$stage" | cut -f1)
Depends: ${depends_field%, }
Description: $BUILD_DISPLAY_NAME desktop application
 Electron desktop client with a bundled local agent and gateway.
CONTROL
# Buster's installer understands xz; the root ownership is part of the sandbox contract.
artifact="dist/${BUILD_PACKAGE_NAME}_${deb_version}_arm64.deb"
dpkg-deb --root-owner-group -Zxz -z3 --build "$stage" "$artifact"
dpkg-deb --info "$artifact"
