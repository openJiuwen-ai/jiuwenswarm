#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Exercise the actual Docker runner and CI gate on a small executable fixture.
set -euo pipefail
product=$(git rev-parse --show-toplevel)
framework=$(cd "$(dirname "$0")" && pwd)
source "$framework/runner.sh"
exchange="$product/outputs/local-ut-protocol/$(date -u +%Y%m%dT%H%M%SZ)-$$"
repo="$exchange/developer"
mkdir -p "$repo"
name=$(git config user.name)
email=$(git config user.email)
git init --quiet -b develop "$repo"
git -C "$repo" config user.name "$name"
git -C "$repo" config user.email "$email"
git init --quiet --bare "$exchange/upstream.git"
git -C "$exchange/upstream.git" symbolic-ref HEAD refs/heads/develop
git init --quiet --bare "$exchange/fork.git"
git -C "$exchange/fork.git" symbolic-ref HEAD refs/heads/feature/local-ut
cat > "$repo/pyproject.toml" <<'TOML'
[build-system]
requires = ["setuptools>=70.1.0", "wheel>=0.46.3"]
build-backend = "setuptools.build_meta"
[project]
name = "local-ut-protocol-fixture"
version = "0.0.1"
requires-python = ">=3.11,<3.15"
dependencies = [
    "pytest>=8.3.5", "pytest-html>=4.1.1", "pytest-cov>=7.0.0",
    "pytest-timeout>=2.3", "pytest-asyncio>=1.0.0", "pytest-xdist>=3.6",
]
[project.scripts]
jiuwenswarm-init = "fixture_app:init"
[tool.setuptools]
py-modules = ["fixture_app"]
TOML
cat > "$repo/fixture_app.py" <<'PY'
def init() -> int:
    return 0
PY
printf '%s\n' .venv/ outputs/ __pycache__/ .pytest_cache/ > "$repo/.gitignore"
cd "$repo"
uv venv --python "$product/.venv/bin/python" .venv
source .venv/bin/activate
export PYTHONPATH=.:${PYTHONPATH:-}
uv lock
git add pyproject.toml uv.lock fixture_app.py .gitignore
git -c core.hooksPath=/dev/null commit --quiet --no-gpg-sign -m 'test: initialize protocol fixture'
git remote add upstream "$exchange/upstream.git"
git remote add origin "$exchange/fork.git"
git -c core.hooksPath=/dev/null push --quiet upstream HEAD:refs/heads/develop
git checkout --quiet -b feature/local-ut
cat >> fixture_app.py <<'PY'

def increment(value: int) -> int:
    return value + 1
PY
assets=.agents/skills/local-ut/assets
mkdir -p tests/unit_tests scripts/local_ut "$assets"
cp "$product/$assets/Dockerfile" "$assets/"
cat > tests/unit_tests/test_fixture.py <<'PY'
from fixture_app import increment

def test_increment_persists_expected_result(tmp_path):
    result = tmp_path / "result.txt"
    result.write_text(str(increment(41)))
    assert result.read_text() == "42"
PY
for file in "$framework/"*; do
    [ ! -f "$file" ] || cp "$file" scripts/local_ut/
done
git add fixture_app.py tests/unit_tests scripts/local_ut "$assets"
git -c core.hooksPath=/dev/null commit --quiet --no-gpg-sign -m 'test: add executable protocol fixture'
echo "Executable fixture only; not the swarm full-suite acceptance: $exchange"
bash scripts/local_ut/local.sh publish develop
platform=$(ut_runner_platform)
image=$(ut_runner_image "$assets/Dockerfile" "$platform")
docker run --rm --name "swarm-ut-protocol-ci-$$" --platform "$platform" \
    --mount "type=bind,source=$framework,target=/framework,readonly" \
    --mount "type=bind,source=$exchange,target=$exchange" \
    "$image" bash -c 'uv venv .venv && source .venv/bin/activate && export PYTHONPATH=.:/framework && python /framework/ci_simulate.py --exchange "$1" --policy "$1/developer/scripts/local_ut/policy.json"' _ "$exchange"
echo "Protocol result: $exchange/e2e-result.json"
