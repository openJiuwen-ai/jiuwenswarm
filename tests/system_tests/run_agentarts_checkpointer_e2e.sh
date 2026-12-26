#!/bin/bash
# AgentArts checkpointer 端到端集成测试 runner。
#
# 前置：
#   1. openjiuwen 源码树（含 extensions/checkpointer/agentarts）在 PYTHONPATH；
#   2. 凭据文件（默认 ~/.config/agentarts-e2e-key.json，JSON: {space_id, api_key}），
#      可用 agentarts CLI（AK/SK 环境变量）建 Space 获得：建 Space 流程会同时
#      创建绑定该 Space 的数据面 API Key（明文只在创建响应中出现一次）。
#
# 用法：bash tests/system_tests/run_agentarts_checkpointer_e2e.sh [agent-core-path]
set -e
VENV=${VENV:-/home/jinyuan/Projects/jiuwenswarm/.venv/bin/python}
WT="$(cd "$(dirname "$0")/../.." && pwd)"
CORE=${1:-/home/jinyuan/Projects/agent-core-sessionlog}
export PYTHONPATH="$CORE:$WT"
export AGENTARTS_E2E_STATE_FILE=${AGENTARTS_E2E_STATE_FILE:-/tmp/agentarts-e2e-state.json}
rm -f "$AGENTARTS_E2E_STATE_FILE"
cd "$WT"
# -o addopts=""：pytest.ini 的 --cov 在 system test 下会把时间烧在 coverage AST
# 解析上（大文件），端到端测试禁用 coverage。
run() { $VENV -m pytest tests/system_tests/test_agentarts_checkpointer_e2e.py -k "$1" -o addopts="" -p no:cacheprovider --no-header -q --tb=short -s; }
echo "=== phase 1: write (process A) ==="
run TestWritePhase
echo "=== phase 2: read (process B, cross-process recovery + append + remote verify) ==="
run TestReadPhase
echo "=== phase 3: memory extraction + semantic recall (real cloud, ~2min) ==="
run TestMemoryExtractionAndRecall
