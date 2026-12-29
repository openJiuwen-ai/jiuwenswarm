#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Run from the protected target checkout; metadata must come from the CI PR event.
set -euo pipefail
: "${PR_SOURCE_URL:?PR source fork clone URL is required}"
: "${PR_SOURCE_BRANCH:?PR source branch is required}"
: "${PR_SOURCE_SHA:?PR source commit SHA is required}"
: "${PR_TARGET_BRANCH:?PR target branch is required}"
: "${UT_APPROVED_FRAMEWORK:?Protected framework directory is required}"
: "${UT_APPROVED_POLICY:?Protected policy file is required}"
case "$PR_TARGET_BRANCH" in develop|dev-stable) ;; *) echo 'Unsupported target' >&2; exit 1 ;; esac
git check-ref-format "refs/heads/$PR_SOURCE_BRANCH"
git -c core.hooksPath=/dev/null fetch --no-tags origin "+refs/heads/$PR_TARGET_BRANCH:refs/ut-ci/target"
git -c core.hooksPath=/dev/null fetch --no-tags "$PR_SOURCE_URL" "+refs/heads/$PR_SOURCE_BRANCH:refs/ut-ci/source"
base=$(git rev-parse refs/ut-ci/target)
source_sha=$(git rev-parse refs/ut-ci/source)
[ "$source_sha" = "$PR_SOURCE_SHA" ] || { echo 'PR source changed; restart the pipeline.' >&2; exit 1; }
source .venv/bin/activate
export PYTHONPATH=.:${PYTHONPATH:-}
python "$UT_APPROVED_FRAMEWORK/proof.py" verify --repo "$PWD" \
    --source "$source_sha" --base "$base" --target "$PR_TARGET_BRANCH" \
    --fork "$PR_SOURCE_URL" --policy "$UT_APPROVED_POLICY"
# Merge remains the hosting platform's responsibility after this required check.
