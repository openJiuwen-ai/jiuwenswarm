#!/bin/bash
# Build the desktop product from a release manifest.
set -euo pipefail
umask 077

if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
    echo "Usage: $0 <extension repository directory> <new delivery directory> [release manifest]" >&2
    exit 2
fi
product_scripts="$(cd "$(dirname "$0")" && pwd)"
extensions="$(cd "$1" && pwd)"
delivery="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
# desktop-release.json is the branded product; desktop-release-plain.json is the plain WorkSwarm desktop.
release="${3:-$product_scripts/desktop-release.json}"
if [ -e "$delivery" ] || [ -L "$delivery" ]; then
    echo "The delivery directory already exists: $delivery" >&2
    exit 1
fi
cd "$product_scripts/../.."

scratch="$(mktemp -d "${TMPDIR:-/tmp}/mindagent-build.XXXXXXXX")"
trap 'rm -rf "$scratch"' EXIT
export JIUWENSWARM_DATA_DIR="$scratch/verification-data"
mkdir "$JIUWENSWARM_DATA_DIR"
uv sync --locked --extra dev
product_values="$(uv run --no-sync python -m scripts.mindagent.prepare_release \
    "$extensions" "$scratch/brand" --release "$release" --emit-shell)"
eval "$product_values"

(
    umask 022
    WORKSWARM_MACOS_APP_NAME="$app_name" \
    WORKSWARM_MACOS_BUNDLE_IDENTIFIER="$installation_id" \
    WORKSWARM_MACOS_APP_ICON="$macos_icon" \
    WORKSWARM_DESKTOP_LAUNCH_DIR="$launch_dir" \
    WORKSWARM_ELECTRON_BUILD_DIR="$scratch/build" \
    SIGN_IDENTITY="${SIGN_IDENTITY:--}" bash scripts/build-electron-exe.sh --test
)

image_prefix="$app_name-electron-test-"
images=("$scratch/build/$image_prefix"*.dmg)
test "${#images[@]}" -eq 1 && test -f "${images[0]}"
image_name="${images[0]##*/}"
mkdir "$delivery"
mv "${images[0]}" "$delivery/$app_name-${image_name#"$image_prefix"}"
if [ -n "${archives[0]:-}" ]; then
    cp "${archives[@]}" "$delivery/"
fi
(cd "$delivery" && shopt -s nullglob && shasum -a 256 ./*.dmg ./*.zip > SHA256SUMS)
echo "$app_name delivery: $delivery"
