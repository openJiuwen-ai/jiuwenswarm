#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Select the Docker server's native architecture, not a user-mode emulator.
ut_runner_check_resources() {
    local memory
    memory=$(docker info --format '{{.MemTotal}}')
    if [ "$memory" -lt 7516192768 ]; then
        echo "Full UT requires at least 7 GiB usable Docker RAM; detected $memory bytes. Configure Docker Desktop with 8 GiB or more." >&2
        return 1
    fi
}
ut_runner_platform() {
    case "$(docker version --format '{{.Server.Arch}}')" in
        amd64|x86_64) printf '%s\n' linux/amd64 ;;
        arm64|aarch64) printf '%s\n' linux/arm64 ;;
        *) echo 'Unsupported Docker server architecture.' >&2; return 1 ;;
    esac
}
ut_runner_image() {
    python "$1/proof.py" image --policy "$1/policy.json" --platform "$2"
}
