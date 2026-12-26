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
WT="$(cd "$(dirname "$0")/../.." && pwd)"
# VENV：可用环境变量覆盖；默认依次探测 worktree/主仓的 .venv，找不到退回 PATH。
VENV=${VENV:-}
if [ -z "$VENV" ]; then
  for cand in "$WT/.venv/bin/python" "$WT/../jiuwenswarm/.venv/bin/python"; do
    if [ -x "$cand" ]; then VENV="$cand"; break; fi
  done
fi
VENV=${VENV:-python3}
# CORE：agent-core 源码树（含 extensions/checkpointer/agentarts）。
# 优先级：位置参数 > AGENTARTS_E2E_CORE > WT 相邻的 agent-core* 目录。
CORE=${1:-${AGENTARTS_E2E_CORE:-}}
if [ -z "$CORE" ]; then
  for cand in "$WT/../agent-core-sessionlog" "$WT/../agent-core"; do
    if [ -d "$cand/openjiuwen/extensions/checkpointer/agentarts" ]; then CORE="$cand"; break; fi
  done
fi
if [ -z "$CORE" ]; then
  echo "ERROR: agent-core path not found; pass it as arg or set AGENTARTS_E2E_CORE" >&2
  exit 1
fi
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
