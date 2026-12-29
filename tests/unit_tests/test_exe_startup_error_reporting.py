# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Frozen entrypoint startup-error propagation tests."""

from __future__ import annotations

import ast
import importlib.util
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENTRY_PATH = ROOT / "scripts" / "jiuwenswarm_exe_entry.py"


@pytest.mark.parametrize("path", [ENTRY_PATH, ROOT / "jiuwenswarm/common/startup_diagnostics.py"])
def test_only_script_entry_calls_process_exit(path: Path) -> None:
    module = ast.parse(path.read_text(encoding="utf-8"))
    expected = ast.parse('if __name__ == "__main__":\n    sys.exit(main())').body[0]
    assert ast.dump(module.body[-1]) == ast.dump(expected)
    names = [node.id for node in ast.walk(module) if isinstance(node, ast.Name)]
    assert "SystemExit" not in names
    exit_refs = [node for node in ast.walk(module) if isinstance(node, ast.Attribute) and ast.unparse(node) == "sys.exit"]
    assert len(exit_refs) == 1


@pytest.fixture
def exe_entry():
    spec = importlib.util.spec_from_file_location("test_jiuwenswarm_exe_entry", ENTRY_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_child_error_uses_correct_custom_data_directory(
    exe_entry, tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "custom-data"
    diagnostics_dir = tmp_path / "session"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("JIUWENSWARM_STARTUP_DIAGNOSTICS_DIR", str(diagnostics_dir))
    exe_entry._ENTRY_ARGV = ("jiuwenswarm.exe", "--desktop-run-agent")

    try:
        raise ImportError("DLL load failed while importing cygrpc")
    except ImportError as exc:
        exe_entry._write_child_error(exc)

    assert (data_dir / "logs" / "channel" / "desktop" / exe_entry.ERROR_LOG_NAME).is_file()
    assert len(list(diagnostics_dir.glob("failure-*.json"))) == 1


@pytest.fixture
def recorded_startup_errors(tmp_path: Path, monkeypatch) -> list[BaseException]:
    recorded: list[BaseException] = []

    def record(exc: BaseException, *, argv: tuple[str, ...]) -> None:
        recorded.append(exc)

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setitem(
        sys.modules, "jiuwenswarm.common.startup_diagnostics", SimpleNamespace(write_startup_failure=record),
    )
    return recorded


@pytest.mark.parametrize(
    "error, expected_code, should_record",
    [(SystemExit(7), 7, True), (SystemExit(0), 0, False),
     (KeyboardInterrupt(), 0, False), (RuntimeError("boom"), 1, True)],
)
def test_child_process_exit_and_error_reporting(
    monkeypatch, recorded_startup_errors, error: BaseException, expected_code: int, should_record: bool,
) -> None:
    def app_main() -> None:
        raise error

    monkeypatch.setitem(sys.modules, "jiuwenswarm.app", SimpleNamespace(main=app_main))
    monkeypatch.setattr(sys, "argv", ["workswarm", "--desktop-run-app"])
    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(ENTRY_PATH), run_name="__main__")

    assert raised.value.code == expected_code
    assert recorded_startup_errors == ([error] if should_record else [])


def test_nonzero_child_return_code_is_recorded(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(
        sys.modules, "jiuwenswarm.channels.desktop.office_addins", SimpleNamespace(remove_all=lambda _: False),
    )
    monkeypatch.setitem(
        sys.modules, "jiuwenswarm.common.utils", SimpleNamespace(get_user_workspace_dir=lambda: tmp_path),
    )
    monkeypatch.setattr(sys, "argv", ["workswarm", "--desktop-remove-office-addins"])
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_STARTUP_DIAGNOSTICS_DIR", str(tmp_path))

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(ENTRY_PATH), run_name="__main__")

    assert raised.value.code == 1
    [diagnostic] = tmp_path.glob("failure-*.json")
    record = json.loads(diagnostic.read_text(encoding="utf-8"))
    assert (record["error_type"], record["message"]) == ("SystemExit", "1")
