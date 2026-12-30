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
ut_runner_digest() {
    python -c 'import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$1"
}
# The tag names the Dockerfile content, so an unchanged file is never rebuilt.
ut_runner_tag() {
    local digest
    digest=$(ut_runner_digest "$1") || return 1
    printf 'swarm-ut-runner:%s\n' "${digest:0:16}"
}
# Print the local runner image, building it on first use. Build output goes to stderr.
ut_runner_image() {
    local digest tag
    digest=$(ut_runner_digest "$1") || return 1
    tag=$(ut_runner_tag "$1") || return 1
    if ! docker image inspect "$tag" >/dev/null 2>&1; then
        echo "Building $tag once from $1" >&2
        docker build --platform "$2" --build-arg "UT_DOCKERFILE_SHA256=$digest" -t "$tag" - < "$1" >&2 || return 1
    fi
    printf '%s\n' "$tag"
}
