#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Shared macOS/Linux shell helpers for the optional PTC native extension.

ptc_build_enabled() {
    local value="${JIUWENSWARM_PTC_ENABLED:-}"
    value="$(printf '%s' "$value" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' | tr '[:upper:]' '[:lower:]')"
    case "$value" in
        ''|1|true|yes|on|enabled) return 0 ;;
        *) return 1 ;;
    esac
}

build_ptc_native() {
    local project_root="$1"
    local python_path="$2"
    local native_root="$project_root/packages/ptc-v8-native"
    local cargo_manifest="$native_root/Cargo.toml"
    local native_dist="$project_root/dist/ptc-v8-native"

    if [ ! -f "$cargo_manifest" ]; then
        echo "ERROR: PTC native package manifest is missing: $cargo_manifest" >&2
        return 1
    fi

    mkdir -p "$native_dist"
    echo "[ptc] Building jiuwenswarm-ptc-v8 (Rust + rusty_v8)..."
    uv run --no-project --python "$python_path" \
        --with 'maturin>=1.7,<2.0' maturin build --release --locked \
        --manifest-path "$cargo_manifest" --out "$native_dist"

    local wheel
    wheel="$(ls -t "$native_dist"/*ptc*.whl 2>/dev/null | head -n 1)"
    if [ -z "$wheel" ] || [ ! -f "$wheel" ]; then
        echo "ERROR: PTC native wheel was not produced in $native_dist" >&2
        return 1
    fi

    echo "[ptc] Installing native wheel into the packaging environment: $(basename "$wheel")"
    uv pip install --python "$python_path" --force-reinstall "$wheel"
    "$python_path" -c "import jiuwenswarm_ptc_v8; print(jiuwenswarm_ptc_v8.__file__)"
}

write_ptc_bundle_marker() {
    local marker_path="$1"
    local enabled="$2"

    if [ "$enabled" = "true" ]; then
        printf 'true\n' > "$marker_path"
    else
        rm -f "$marker_path"
    fi
}
