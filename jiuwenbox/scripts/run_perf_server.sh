#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
# 性能测试服务: 管理 API 走 Unix socket, socket 文件落在调用时的当前目录。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
HOST_DIR="$(pwd)"
CONTAINER_DIR="/run/jiuwenbox"
SOCK_NAME="jiuwenbox.sock"

export JIUWENBOX_LISTEN="unix://${CONTAINER_DIR}/${SOCK_NAME}"
export JIUWENBOX_UDS_HOST_DIR="${HOST_DIR}"
export JIUWENBOX_UDS_CONTAINER_DIR="${CONTAINER_DIR}"
export JIUWENBOX_UDS_MODE="${JIUWENBOX_UDS_MODE:-0600}"

echo "perf server socket: unix://${HOST_DIR}/${SOCK_NAME}"

exec "${SCRIPT_DIR}/run_docker.sh" \
  -e JIUWENBOX_WORKERS=16 \
  -e JIUWENBOX_WARM_POOL=128 \
  -e JIUWENBOX_WARM_POOL_WORKERS=32 \
  -e JIUWENBOX_PERF_LOG=/tmp/perf_verb_100.log \
  "$@"
