#!/usr/bin/env bash
# Build the Linux arm64 Electron .deb from a macOS or Linux host with Docker.
#
# Steps:
#   1. Build the web frontend (ELECTRON=true) and Office task pane on the host.
#   2. Download the Electron arm64 runtime zip into build/linux-downloads/.
#   3. Run scripts/electron-linux.Dockerfile (Debian buster arm64, glibc 2.28),
#      which runs PyInstaller and dpkg-deb and copies the .deb into dist/.
#   4. Optionally upload the .deb to a target machine with scp.
#
# Usage:
#   bash scripts/build-linux-deb.sh [--revision N] [--reuse-frontend]
#                                   [--host SSH_HOST] [--dest DIR]
set -euo pipefail

usage() {
    sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
}

revision=""
reuse_frontend=0
host=""
dest="/tmp"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --revision) revision=${2:?--revision needs a value}; shift 2 ;;
        --reuse-frontend) reuse_frontend=1; shift ;;
        --host) host=${2:?--host needs a value}; shift 2 ;;
        --dest) dest=${2:?--dest needs a value}; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

cd "$(dirname "$0")/.."
root=$PWD
frontend=jiuwenswarm/channels/web/frontend
desktop=jiuwenswarm/channels/desktop/electron
office=packages/jiuwenswarm-office-addin
dockerfile=scripts/electron-linux.Dockerfile
downloads=build/linux-downloads

log() { printf '\n==> %s\n' "$*"; }
need() { command -v "$1" >/dev/null 2>&1 || { echo "Missing command: $1" >&2; exit 1; }; }
sha256() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
    else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

need docker
need node
need npm
need curl
docker info >/dev/null 2>&1 || { echo "Docker daemon is not running" >&2; exit 1; }

case "$(uname -m)" in
    arm64|aarch64) ;;
    *) echo "Warning: non-arm64 host, Docker will emulate arm64 with QEMU and the build is much slower." >&2 ;;
esac
docker_mem=$(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0)
if [[ $docker_mem -gt 0 && $docker_mem -lt 4000000000 ]]; then
    echo "Warning: Docker has $((docker_mem / 1024 / 1024)) MiB memory; 6 GiB or more is recommended." >&2
fi

start=$(date +%s)

# 1. Frontend: the Dockerfile copies this prebuilt dist into the image. A plain
#    web build uses a different asset base, so rebuild unless asked to reuse.
if [[ $reuse_frontend -eq 0 ]]; then
    log "Building web frontend (ELECTRON=true) and Office task pane"
    (cd "$frontend" && npm ci --prefer-offline --no-audit --no-fund && ELECTRON=true npm run build)
    (cd "$office" && npm ci --prefer-offline --no-audit --no-fund && npm run build:desktop)
else
    log "Reusing existing frontend build ($frontend/dist); it must be an ELECTRON=true build"
fi
for resource in index.html bubble.html office; do
    test -e "$frontend/dist/$resource" || { echo "Frontend build is missing $resource" >&2; exit 1; }
done

# 2. Electron runtime: the desktop package.json pins the version; its checksum
#    is verified inside the build against electron's checksums.json.
electron_version=$(node -p "require('./$desktop/package.json').devDependencies.electron")
[[ $electron_version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
    { echo "Expected an exact Electron version in $desktop/package.json, got: $electron_version" >&2; exit 1; }
zip_name="electron-v$electron_version-linux-arm64.zip"
mkdir -p "$downloads"
if [[ ! -s $downloads/$zip_name ]]; then
    mirror=${ELECTRON_MIRROR:-https://github.com/electron/electron/releases/download/}
    log "Downloading $zip_name"
    curl -fL --retry 3 -o "$downloads/$zip_name.part" "${mirror%/}/v$electron_version/$zip_name"
    mv "$downloads/$zip_name.part" "$downloads/$zip_name"
else
    log "Reusing $downloads/$zip_name"
fi

# 3. Backend + package inside Debian buster arm64.
log "Building .deb in Docker (linux/arm64, Debian buster)"
build_args=(--build-arg "ELECTRON_VERSION=$electron_version")
[[ -n $revision ]] && build_args+=(--build-arg "DEB_REVISION=$revision")
# Export into an empty directory so the result is exactly this build's package,
# never an older .deb left in dist/.
mkdir -p build dist
output=$(mktemp -d "$root/build/linux-deb.XXXXXX")
trap 'rm -rf -- "$output"' EXIT
docker build --platform linux/arm64 "${build_args[@]}" \
    -f "$dockerfile" --output "type=local,dest=$output" .

shopt -s nullglob
produced=("$output"/*_arm64.deb)
shopt -u nullglob
if [[ ${#produced[@]} -ne 1 || ! -s ${produced[0]} ]]; then
    echo "Expected one non-empty *_arm64.deb from the Docker build, found ${#produced[@]}" >&2
    exit 1
fi
deb="dist/$(basename "${produced[0]}")"
mv -f "${produced[0]}" "$deb"
elapsed=$(( $(date +%s) - start ))
digest=$(sha256 "$deb")
log "Built $root/$deb"
printf '    size:    %s bytes\n    sha256:  %s\n    elapsed: %dm%02ds\n' \
    "$(wc -c < "$deb" | tr -d ' ')" "$digest" $((elapsed / 60)) $((elapsed % 60))

# 4. Optional upload.
if [[ -n $host ]]; then
    need scp
    remote="${dest%/}/$(basename "$deb")"
    log "Uploading to $host:$remote"
    scp "$deb" "$host:$remote"
    cat <<EOF

On $host, install with either:
  - double-click $remote in the file manager, or
  - sudo apt install '$remote'
Check the copy first with: sha256sum '$remote'   (expect $digest)
An in-place upgrade needs about twice the installed size free under /opt;
if space is short, run 'sudo dpkg -r workswarm' first.
EOF
fi
