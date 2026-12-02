# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the async-blocking merge gate."""

# The ruff-layer tests intentionally exercise the script's internal helper.
# pylint: disable=protected-access

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/check_async_blocking.py"
FIXTURES = REPO_ROOT / "tests/fixtures/async_blocking"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the checker with ruff disabled and return the completed process."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--no-ruff", *args],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def test_direct_blocking_calls_fail() -> None:
    """Async direct open/Path/gzip calls are reported as new violations."""
    result = _run("--no-baseline", str(FIXTURES / "failing_sample.py"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "NEW " in result.stdout
    for call in ("open", "Path.read_text", "gzip.compress"):
        assert call in result.stdout, result.stdout


def test_to_thread_calls_pass() -> None:
    """Calls inside a sync function or a to_thread lambda are allowed."""
    result = _run("--no-baseline", str(FIXTURES / "passing_sample.py"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NEW " not in result.stdout


def test_path_open_fails() -> None:
    """Instance .open() is matched as a blocking open by method name."""
    result = _run("--no-baseline", str(FIXTURES / "path_open_sample.py"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Path.open" in result.stdout


def _load_gate_module() -> Any:
    """Load the gate script as a module for direct ruff-layer tests."""
    spec = importlib.util.spec_from_file_location("check_async_blocking_gate", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _fake_run(stdout: str):
    """Return a subprocess.run replacement with a fixed ruff JSON stdout."""

    def run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        """Pretend ruff returned one JSON document."""
        return subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout=stdout,
            stderr="",
        )

    return run


def test_ruff_json_item_is_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A valid ruff item is converted with its ruff:ASYNCxxx call key."""
    module = _load_gate_module()
    fixture = FIXTURES / "failing_sample.py"
    rel = "tests/fixtures/async_blocking/failing_sample.py"
    lines = fixture.read_text(encoding="utf-8").splitlines()
    item = {
        "filename": str(fixture),
        "code": "ASYNC230",
        "location": {"row": 12},
        "end_location": {"row": 12},
    }
    monkeypatch.setattr(module.subprocess, "run", _fake_run(json.dumps([item])))
    violations = module._ruff_violations(
        [rel],
        {rel: [(10, 16, "failing_example")]},
        {rel: lines},
    )
    assert len(violations) == 1
    assert violations[0].call == "ruff:ASYNC230"
    assert violations[0].file == rel


def test_ruff_json_malformed_item_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ruff item without filename/code/location is fatal, not dropped."""
    module = _load_gate_module()
    monkeypatch.setattr(
        module.subprocess,
        "run",
        _fake_run(json.dumps([{"code": "ASYNC230"}])),
    )
    with pytest.raises(module.GateError):
        module._ruff_violations(["x.py"], {}, {})


def test_ruff_json_non_list_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-list ruff JSON document is fatal, not treated as empty."""
    module = _load_gate_module()
    monkeypatch.setattr(
        module.subprocess,
        "run",
        _fake_run(json.dumps({"items": []})),
    )
    with pytest.raises(module.GateError):
        module._ruff_violations(["x.py"], {}, {})


def test_path_method_on_variable_fails() -> None:
    """Path methods on a variable are matched by method name."""
    result = _run("--no-baseline", str(FIXTURES / "variable_path_sample.py"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Path.read_text" in result.stdout
    assert "variable_path" in result.stdout


def test_chain_run_in_executor_passes() -> None:
    """A chained run_in_executor receiver keeps the offload allowance."""
    result = _run("--no-baseline", str(FIXTURES / "chain_offload_sample.py"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NEW " not in result.stdout


def test_baseline_allows_existing_and_blocks_new(tmp_path: Path) -> None:
    """The baseline allows its recorded count and blocks an extra call."""
    baseline = tmp_path / "baseline.json"
    baseline.write_text(
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "file": "tests/fixtures/async_blocking/baseline_sample.py",
                        "function": "existing_call",
                        "call": "open",
                        "count": 1,
                        "reason": "fixture existing call",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = _run(
        "--baseline",
        str(baseline),
        "--show-baseline",
        str(FIXTURES / "baseline_sample.py"),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    baseline_line = (
        "BASELINE tests/fixtures/async_blocking/baseline_sample.py "
        "existing_call open x1"
    )
    assert baseline_line in result.stdout
    new_lines = [line for line in result.stdout.splitlines() if line.startswith("NEW ")]
    assert any("new_call" in line for line in new_lines), result.stdout
    assert all("existing_call" not in line for line in new_lines), result.stdout


def test_invalid_path_fails() -> None:
    """A nonexistent scan path is a fatal input error, not a silent pass."""
    result = _run("--no-baseline", str(FIXTURES / "does_not_exist.py"))
    assert result.returncode == 2, result.stdout + result.stderr
    assert "invalid scan path" in result.stdout


def test_hot_path_parse_error_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A syntax error in a hot-path file is fatal instead of skipped."""
    module = _load_gate_module()
    broken = tmp_path / "broken.py"
    broken.write_text("async def broken(:\n", encoding="utf-8")
    monkeypatch.setattr(module, "HOT_PATHS", (module._rel(broken),))
    with pytest.raises(module.GateError):
        module._scan_ast([str(broken)])


def test_exemption_requires_reason() -> None:
    """A sync-io-exempt marker without reason= is an error."""
    result = _run("--no-baseline", str(FIXTURES / "noqa_sample.py"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "MISSING-REASON" in result.stdout
    new_lines = [line for line in result.stdout.splitlines() if line.startswith("NEW ")]
    assert all("exempted" not in line for line in new_lines), result.stdout
