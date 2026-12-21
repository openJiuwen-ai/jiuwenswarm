#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Full UT in one container; PR verification and merge in a second container.
set -euo pipefail
root=$(git rev-parse --show-toplevel)
framework=$(cd "$(dirname "$0")" && pwd)
image=$(sed -n 's/.*"image": "\([^"]*\)".*/\1/p' "$framework/policy.json")
exchange="$root/outputs/local-ut-e2e/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$exchange"
echo "Simulation artifacts: $exchange"
# All commits and pushes below belong only to this disposable simulation.
git clone --quiet --shared --no-checkout "$root" "$exchange/developer"
git -C "$exchange/developer" checkout --quiet -b develop upstream/develop 2>/dev/null || git -C "$exchange/developer" checkout --quiet -b develop "$(git rev-parse upstream/develop)"
base=$(git -C "$exchange/developer" rev-parse HEAD)
git init --quiet --bare "$exchange/upstream.git"
git -C "$exchange/upstream.git" symbolic-ref HEAD refs/heads/develop
git -C "$exchange/developer" push --quiet "$exchange/upstream.git" HEAD:refs/heads/develop
git -C "$exchange/upstream.git" config receive.denyNonFastForwards true
git init --quiet --bare "$exchange/fork.git"
git -C "$exchange/fork.git" symbolic-ref HEAD refs/heads/feature/local-ut
git -C "$exchange/developer" checkout --quiet -b feature/local-ut
mkdir -p "$exchange/developer/scripts/local_ut"
for file in "$framework/"*; do
    [ ! -f "$file" ] || cp "$file" "$exchange/developer/scripts/local_ut/"
done
if [ -f "$root/tests/unit_tests/scripts/test_local_ut_proof.py" ]; then
    cp "$root/tests/unit_tests/scripts/test_local_ut_proof.py" "$exchange/developer/tests/unit_tests/scripts/"
fi
git -C "$exchange/developer" add scripts/local_ut tests/unit_tests/scripts
git -C "$exchange/developer" -c core.hooksPath=/dev/null -c "user.name=$(git config user.name)" -c "user.email=$(git config user.email)" commit --quiet --no-gpg-sign -m 'test(ut): stage local evidence framework in simulation'
source_sha=$(git -C "$exchange/developer" rev-parse HEAD)
git -C "$exchange/developer" bundle create "$exchange/source.bundle" HEAD refs/heads/develop
printf '%s\n' "$source_sha" > "$exchange/source-sha"
printf '%s\n' "$base" > "$exchange/base-sha"
set +e
docker run --rm --name "swarm-ut-local-$$" --platform linux/amd64 \
    --mount "type=bind,source=$framework,target=/framework,readonly" \
    --mount "type=bind,source=$exchange,target=/exchange" \
    --mount type=volume,source=swarm-ut-uv-cache,target=/root/.cache/uv \
    "$image" bash -c 'uv venv .venv && source .venv/bin/activate && export PYTHONPATH=.:${PYTHONPATH:-} && python /framework/proof.py run --policy /framework/policy.json --image "$1" --bundle /exchange/source.bundle --source "$2" --base "$3" --fork /exchange/fork.git --output /exchange/proof && git clone --quiet /exchange/source.bundle /exchange/publisher && python /framework/proof.py publish --policy /framework/policy.json --repo /exchange/publisher --source "$2" --base "$3" --fork /exchange/fork.git --evidence /exchange/proof && git -c core.hooksPath=/dev/null -C /exchange/publisher push /exchange/fork.git "$2:refs/heads/feature/local-ut"' _ "$image" "$source_sha" "$base"
local_status=$?
set -e
set --
if [ "$local_status" -ne 0 ]; then
    # Inject a PR bypassing the failed local gate only inside the disposable simulation.
    git -C "$exchange/developer" -c core.hooksPath=/dev/null push --quiet "$exchange/fork.git" "$source_sha:refs/heads/feature/local-ut"
    set -- --expect-rejection
fi
docker run --rm --name "swarm-ut-ci-$$" --platform linux/amd64 \
    --mount "type=bind,source=$framework,target=/framework,readonly" \
    --mount "type=bind,source=$exchange,target=/exchange" \
    "$image" bash -c 'uv venv .venv && source .venv/bin/activate && export PYTHONPATH=.:/framework && python /framework/ci_simulate.py --exchange /exchange --policy /framework/policy.json "$@"' _ "$@"
echo "End-to-end result: $exchange/e2e-result.json"
exit "$local_status"
