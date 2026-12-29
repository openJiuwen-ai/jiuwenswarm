#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Runs inside the UT container: merge source into base, then execute selected paths
# with the product framework's own pytest arguments.
set -euo pipefail
: "${UT_SOURCE:?}" "${UT_BASE:?}" "${UT_SCOPE:?}"
export UT_OUTPUT=/evidence UT_FRAMEWORK=/framework UT_PATHS=/tmp/ut-paths.txt
git clone --quiet /input/source.bundle /workspace/repo
cd /workspace/repo
git checkout --quiet --detach "$UT_BASE"
if [ "$UT_SOURCE" != "$UT_BASE" ]; then
    git -c user.name='UT Loop' -c user.email=ut@localhost merge --quiet --no-ff --no-edit --no-gpg-sign "$UT_SOURCE"
fi
if [ "$UT_SCOPE" = affected ]; then
    python scripts/select_ut.py "$UT_BASE" > "$UT_PATHS"
else
    # Files declared as an ordered worker group must always run together.
    PYTHONPATH=scripts python - /input/paths.txt > "$UT_PATHS" <<'PY'
import json
from pathlib import Path
import sys

from ut_imports import include_worker_peers, normalize_ut_paths, worker_groups

selected = set(Path(sys.argv[1]).read_text(encoding='utf-8').split('\n')) - {''}
if 'tests/unit_tests' not in selected:
    rules = json.loads(Path('scripts/ut_selection.json').read_text(encoding='utf-8'))
    include_worker_peers(selected, worker_groups(rules))
    selected = set(normalize_ut_paths(selected))
sys.stdout.write('\n'.join(sorted(selected)))
PY
fi
cp "$UT_PATHS" "$UT_OUTPUT/paths.txt"
# Swap only the scope so timeout, scheduling and dependencies cannot drift from the gate.
[ "$(grep -cE '^python -m pytest .* tests/unit_tests$' /framework/run_tests.sh)" = 1 ] || {
    echo 'run_tests.sh changed; update container_targeted.sh to match it.' >&2; exit 2; }
sed -E '/^python -m pytest /s# tests/unit_tests$# "@$UT_PATHS"#' /framework/run_tests.sh > /tmp/run_tests.sh
exec bash /tmp/run_tests.sh
