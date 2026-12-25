#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Atomic local generation and optional publication. Never creates a product commit or PR.
set -euo pipefail
root=$(git rev-parse --show-toplevel)
framework=$(cd "$(dirname "$0")" && pwd)
mode=${1:-run}
[ $# -eq 0 ] || shift
target=${1:-develop}
[ $# -eq 0 ] || shift
[ $# -eq 0 ] || { echo 'usage: local.sh [run|publish] [develop|dev-stable]' >&2; exit 2; }
case "$mode:$target" in run:develop|run:dev-stable|publish:develop|publish:dev-stable) ;; *) exit 2 ;; esac
[ -z "$(git status --porcelain)" ] || { echo 'Commit or stash working-tree changes before issuing evidence.' >&2; exit 1; }
git fetch --no-tags upstream "refs/heads/$target:refs/remotes/upstream/$target"
source_sha=$(git rev-parse HEAD)
base_sha=$(git rev-parse "refs/remotes/upstream/$target")
fork=$(git remote get-url origin)
source_branch=$(git symbolic-ref --quiet --short HEAD) || { echo 'A source branch is required.' >&2; exit 1; }
if [ "$mode" = publish ]; then
    case "$source_branch" in main|master|develop|dev-stable|ut-evidence) echo 'Publication requires a feature branch.' >&2; exit 1 ;; esac
    [ "$(git remote get-url --push origin)" = "$fork" ] || { echo 'Origin fetch and push URLs must identify the same fork URL.' >&2; exit 1; }
fi
policy="$framework/policy.json"
source "$root/.venv/bin/activate"
export PYTHONPATH=.:${PYTHONPATH:-}
source "$framework/runner.sh"
ut_runner_check_resources
platform=$(ut_runner_platform)
image=$(ut_runner_image "$framework" "$platform")
[ -n "$image" ] || { echo 'Missing approved runner image.' >&2; exit 1; }
output="$root/outputs/local-ut/$source_sha/$base_sha"
mkdir -p "$output"
exchange=$(mktemp -d)
trap 'rm -rf "$exchange"' EXIT
git bundle create "$exchange/source.bundle" HEAD "refs/remotes/upstream/$target"
run_id=$(date -u +%Y%m%dT%H%M%SZ)-$$
echo "UT logs: $output/$run_id/execution.log (compressed after completion)"
docker run --rm --platform "$platform" \
    --env "UT_INSTALL_OFFLINE=${UT_INSTALL_OFFLINE:-0}" \
    --mount "type=bind,source=$framework,target=/framework,readonly" \
    --mount "type=bind,source=$exchange,target=/input,readonly" \
    --mount "type=bind,source=$output,target=/evidence" \
    --mount type=volume,source=swarm-ut-uv-cache,target=/root/.cache/uv \
    "$image" bash -c 'uv venv /workspace/.venv && source /workspace/.venv/bin/activate && export PYTHONPATH=.:${PYTHONPATH:-} && python /framework/proof.py "$@"' _ \
    run --bundle /input/source.bundle --source "$source_sha" --base "$base_sha" --target "$target" \
    --fork "$fork" --policy /framework/policy.json --image "$image" --output "/evidence/$run_id"
echo "Evidence: $output/$run_id"
if [ "$mode" = publish ]; then
    # Keep Git credential access on the host; never mount credentials into the test container.
    source "$root/.venv/bin/activate"
    export PYTHONPATH=.:${PYTHONPATH:-}
    python "$framework/proof.py" publish --repo "$root" --source "$source_sha" --base "$base_sha" \
        --target "$target" --fork "$fork" --policy "$policy" --evidence "$output/$run_id"
    # Publish the tested SHA only after evidence is visible, avoiding PR-trigger races.
    git -c core.hooksPath=/dev/null push origin "$source_sha:refs/heads/$source_branch"
fi
