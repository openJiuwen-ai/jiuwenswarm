#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Run the original swarm-ut.sh full scope in an isolated checkout.
set -euo pipefail
H=https://repo.huaweicloud.com/repository/pypi/simple
T=https://pypi.tuna.tsinghua.edu.cn/simple
uv venv .venv
source .venv/bin/activate
export PYTHONPATH=.:${PYTHONPATH:-}
uv pip install --upgrade pip -i "$T"
# Preserve the registries recorded by the lock instead of resolving mirror substitutions.
uv sync --locked --all-extras
uv pip install pysqlite3-binary==0.5.4.post2 --force-reinstall -i "$H"
uv pip install pytest pytest-html pytest-cov pytest-timeout pytest-asyncio pytest-xdist -i "$H"
uv pip install fastmcp==2.14.5 rich==14.3.3 -i "$T" || :
uv pip install httpx2 -i "$T" || uv pip install httpx2 -i "$H" || :
S=$(python -c 'import site; print(site.getsitepackages()[0])')
export PYTHONPATH="$S:$UT_FRAMEWORK"
cat > "$S/sitecustomize.py" <<'PY'
import sys
import pysqlite3
sys.modules['sqlite3'] = pysqlite3
PY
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
python -m pytest -p collection_record -n2 --dist="$dist" "${args[@]}" tests/unit_tests
status=$?
set -e
[ ! -f outputs/unit_test_result.xml ] || cp outputs/unit_test_result.xml "$UT_OUTPUT/junit.xml"
[ ! -f outputs/unit_test_report.html ] || gzip -c outputs/unit_test_report.html > "$UT_OUTPUT/report.html.gz"
exit "$status"
