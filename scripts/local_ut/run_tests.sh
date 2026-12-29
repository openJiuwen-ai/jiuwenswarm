#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Run the original swarm-ut.sh full scope in an isolated checkout.
set -euo pipefail
export PYTHONFAULTHANDLER=1
uv venv .venv
source .venv/bin/activate
export PYTHONPATH=.:${PYTHONPATH:-}
# Preserve the registries recorded by the lock instead of resolving mirror substitutions.
sync_args=(--locked --all-extras)
case "${UT_INSTALL_OFFLINE:-0}" in
    0) ;;
    1) sync_args+=(--offline) ;;
    *) echo 'UT_INSTALL_OFFLINE must be 0 or 1.' >&2; exit 2 ;;
esac
printf 'UT dependency installation offline=%s\n' "${UT_INSTALL_OFFLINE:-0}"
uv sync "${sync_args[@]}"
# The fixed Python image already supplies a supported SQLite implementation.
python -c 'import sqlite3; assert sqlite3.sqlite_version_info >= (3, 35, 0), sqlite3.sqlite_version'
S=$(python -c 'import site; print(site.getsitepackages()[0])')
export PYTHONPATH="$S:$UT_FRAMEWORK"
if [ -f tests/unit_tests/telemetry/conftest.py ]; then
cat >> tests/unit_tests/telemetry/conftest.py <<'PY'
from jiuwenclaw.telemetry.metrics import metrics_session_id
@pytest.fixture(autouse=True)
def _reset_metric_session():
    metrics_session_id.set("")
    yield
    metrics_session_id.set("")
PY
fi
printf '%s\n' yes 1 | jiuwenswarm-init || printf '%s\n' yes 1 | jiuwenclaw-init
uv pip freeze > "$UT_OUTPUT/dependencies.txt"
mkdir -p outputs
args=(--no-cov --max-worker-restart=0 --html=outputs/unit_test_report.html --junitxml=outputs/unit_test_result.xml --timeout=60)
dist=worksteal
if [ "$UT_TARGET" != dev-stable ]; then
    dist=loadfile
    args=(--durations=30 "${args[@]}")
    [ ! -f scripts/ut_schedule.py ] || args=(-p scripts.ut_schedule "${args[@]}")
fi
set +e
[ ! -r /sys/fs/cgroup/memory.events ] || { echo 'UT memory events before pytest'; cat /sys/fs/cgroup/memory.events; }
python -m pytest -p collection_record -n2 --dist="$dist" "${args[@]}" tests/unit_tests
status=$?
[ ! -r /sys/fs/cgroup/memory.events ] || { echo 'UT memory events after pytest'; cat /sys/fs/cgroup/memory.events; }
set -e
[ ! -f outputs/unit_test_result.xml ] || cp outputs/unit_test_result.xml "$UT_OUTPUT/junit.xml"
[ ! -f outputs/unit_test_report.html ] || gzip -c outputs/unit_test_report.html > "$UT_OUTPUT/report.html.gz"
exit "$status"
