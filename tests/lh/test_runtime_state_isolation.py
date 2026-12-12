"""Writable native stages keep framework logs out of the task repository.

These regressions drive the real Process CLI bootstrap in a fresh interpreter.
The synthetic runner stands in for the native runtime after workspace
activation; openjiuwen logging itself is the real pinned implementation.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


def _manifest(root: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            entries[str(path.relative_to(root))] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return entries


def _environment(tmp_path: Path, **overrides: str) -> dict[str, str]:
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path / "home"),
        "JIUWENSWARM_DATA_DIR": str(state),
        "PYTHONPATH": (
            f"{ROOT}{os.pathsep}{existing_pythonpath}"
            if existing_pythonpath else str(ROOT)
        ),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(tmp_path / "pycache"),
    }
    environment.update(overrides)
    return environment


def _request(tmp_path: Path) -> Path:
    view = tmp_path / "view"
    view.mkdir()
    request = tmp_path / "run.json"
    request.write_text(json.dumps({
        "schema_version": "0.1",
        "type": "run",
        "request_id": "runtime-state-request",
        "input": "hello",
        "workspace": {
            "cwd": os.path.realpath(view),
            "project_dir": os.path.realpath(view),
        },
    }), encoding="utf-8")
    return request


def _driver(tmp_path: Path, *, write_task_files: bool) -> Path:
    driver = tmp_path / "driver.py"
    driver.write_text(
        "import os, sys, types\n"
        "from pathlib import Path\n"
        "from jiuwenswarm.channels.process_cli.protocol import OneShotRunResult\n"
        "\n"
        "async def run_with_signals(run_input, writer, *, control=None):\n"
        "    view = Path(os.path.realpath(os.environ['EXPECT_VIEW']))\n"
        "    assert Path.cwd() == view, (Path.cwd(), view)\n"
        + (
            "    (view / 'logs').mkdir(exist_ok=True)\n"
            "    (view / 'logs' / 'task.log').write_text('task\\n', encoding='utf-8')\n"
            "    import sqlite3\n"
            "    db = sqlite3.connect(str(view / 'memory.db'))\n"
            "    db.execute('CREATE TABLE IF NOT EXISTS task (value TEXT)')\n"
            "    db.execute(\"INSERT INTO task VALUES ('task')\")\n"
            "    db.commit()\n"
            "    db.close()\n"
            if write_task_files else ""
        )
        + "    from openjiuwen.core.common.logging import logger\n"
        "    logger.info('writable-stage-framework-log')\n"
        "    writer.session_id = 'session-1'\n"
        "    return OneShotRunResult(\n"
        "        sequence=0, request_id=run_input.request_id or writer.request_id,\n"
        "        session_id='session-1', status='completed', exit_code=0, output='done',\n"
        "    )\n"
        "\n"
        "module = types.ModuleType('jiuwenswarm.channels.process_cli.machine')\n"
        "module.run_with_signals = run_with_signals\n"
        "sys.modules[module.__name__] = module\n"
        "from jiuwenswarm.channels.process_cli.main import main\n"
        "sys.argv = ['jiuwenswarm-process', '--run-json', sys.argv[1]]\n"
        "main()\n",
        encoding="utf-8",
    )
    return driver


def _nested_driver(tmp_path: Path) -> Path:
    driver = tmp_path / "nested-driver.py"
    driver.write_text(
        "import json, os, subprocess, sys, types\n"
        "from pathlib import Path\n"
        "from jiuwenswarm.channels.process_cli.protocol import OneShotRunResult\n"
        "\n"
        "async def run_with_signals(run_input, writer, *, control=None):\n"
        "    view = Path(os.path.realpath(os.environ['EXPECT_VIEW']))\n"
        "    assert Path.cwd() == view, (Path.cwd(), view)\n"
        "    assert 'JIUWENSWARM_STAGE_LOG_DIR' not in os.environ\n"
        "    assert 'JIUWENSWARM_DATA_DIR' in os.environ\n"
        "    nested_root = Path(os.environ['EXPECT_NESTED_ROOT'])\n"
        "    nested_state = os.environ['EXPECT_NESTED_STATE']\n"
        "    nested_driver = os.environ['EXPECT_NESTED_DRIVER']\n"
        "    for mode in ('same', 'different', 'absent'):\n"
        "        child_view = nested_root / mode\n"
        "        request = child_view / 'run.json'\n"
        "        request.write_text(json.dumps({\n"
        "            'schema_version': '0.1', 'type': 'run', 'input': 'hello',\n"
        "            'workspace': {\n"
        "                'cwd': str(child_view), 'project_dir': str(child_view),\n"
        "            },\n"
        "        }), encoding='utf-8')\n"
        "        child_env = os.environ.copy()\n"
        "        assert 'JIUWENSWARM_STAGE_LOG_DIR' not in child_env\n"
        "        if mode == 'different':\n"
        "            child_env['JIUWENSWARM_DATA_DIR'] = nested_state\n"
        "        elif mode == 'absent':\n"
        "            child_env.pop('JIUWENSWARM_DATA_DIR', None)\n"
        "        child_env['EXPECT_VIEW'] = str(child_view)\n"
        "        completed = subprocess.run(\n"
        "            [sys.executable, nested_driver, str(request)],\n"
        "            env=child_env, capture_output=True, text=True, timeout=60,\n"
        "        )\n"
        "        assert completed.returncode == 0, completed.stderr\n"
        "        records = [json.loads(line) for line in completed.stdout.splitlines()]\n"
        "        assert records[-1]['status'] == 'completed', records\n"
        "        assert (child_view / 'logs' / 'run' / 'jiuwen.log').is_file()\n"
        "    from openjiuwen.core.common.logging import logger\n"
        "    logger.info('parent-stage-log')\n"
        "    writer.session_id = 'session-1'\n"
        "    return OneShotRunResult(\n"
        "        sequence=0, request_id=run_input.request_id or writer.request_id,\n"
        "        session_id='session-1', status='completed', exit_code=0, output='done',\n"
        "    )\n"
        "\n"
        "module = types.ModuleType('jiuwenswarm.channels.process_cli.machine')\n"
        "module.run_with_signals = run_with_signals\n"
        "sys.modules[module.__name__] = module\n"
        "from jiuwenswarm.channels.process_cli.main import main\n"
        "sys.argv = ['jiuwenswarm-process', '--run-json', sys.argv[1]]\n"
        "main()\n",
        encoding="utf-8",
    )
    return driver


def _run(driver: Path, request: Path, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(driver), str(request)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_writable_stage_logging_uses_state_and_preserves_task_files(tmp_path):
    request = _request(tmp_path)
    view = tmp_path / "view"
    driver = _driver(tmp_path, write_task_files=True)

    # Genuine project files, including reserved runtime-looking names, must be
    # preserved unless the task itself changes them.
    (view / "logs").mkdir()
    (view / "logs" / "existing.log").write_text("keep\n", encoding="utf-8")
    (view / "data").mkdir()
    (view / "data" / "existing.db").write_text("keep-db\n", encoding="utf-8")
    (view / "src").mkdir()
    (view / "src" / "app.py").write_text("print('keep')\n", encoding="utf-8")
    before = _manifest(view)

    state = tmp_path / "state"
    completed = _run(
        driver,
        request,
        _environment(
            tmp_path,
            EXPECT_VIEW=str(view),
            JIUWENSWARM_STAGE_LOG_DIR=str(state / "openjiuwen-logs"),
        ),
    )

    assert completed.returncode == 0, completed.stderr
    records = [json.loads(line) for line in completed.stdout.splitlines()]
    assert len(records) == 1
    assert records[0]["type"] == "result"
    assert records[0]["status"] == "completed"
    assert "writable-stage-framework-log" not in completed.stdout

    after = _manifest(view)
    changed = {
        name for name, digest in after.items()
        if before.get(name) != digest
    }
    assert changed == {"logs/task.log", "memory.db"}
    for name in ("logs/existing.log", "data/existing.db", "src/app.py"):
        assert after[name] == before[name]

    assert not (view / "logs" / "logs").exists()
    assert not (view / "openjiuwen-logs").exists()
    log_file = state / "openjiuwen-logs" / "run" / "jiuwen.log"
    assert log_file.is_file()
    assert "writable-stage-framework-log" in log_file.read_text(encoding="utf-8")
    assert str(state) in str(log_file)


def test_writable_stage_noop_preserves_view(tmp_path):
    request = _request(tmp_path)
    view = tmp_path / "view"
    driver = _driver(tmp_path, write_task_files=False)
    (view / "logs").mkdir()
    (view / "logs" / "existing.log").write_text("keep\n", encoding="utf-8")
    (view / "memory.db").write_text("keep-db\n", encoding="utf-8")
    (view / "src").mkdir()
    (view / "src" / "app.py").write_text("print('keep')\n", encoding="utf-8")
    before = _manifest(view)
    state = tmp_path / "state"

    completed = _run(
        driver,
        request,
        _environment(
            tmp_path,
            EXPECT_VIEW=str(view),
            JIUWENSWARM_STAGE_LOG_DIR=str(state / "openjiuwen-logs"),
        ),
    )

    assert completed.returncode == 0, completed.stderr
    assert _manifest(view) == before
    assert not (view / "logs" / "logs").exists()
    assert (state / "openjiuwen-logs" / "run" / "jiuwen.log").is_file()


def test_ordinary_cli_without_marker_keeps_relative_logging(tmp_path):
    request = _request(tmp_path)
    view = tmp_path / "view"
    driver = _driver(tmp_path, write_task_files=False)

    completed = _run(
        driver,
        request,
        _environment(tmp_path, EXPECT_VIEW=str(view), JIUWENSWARM_PROCESS_DEBUG="1"),
    )

    assert completed.returncode == 0, completed.stderr
    records = [json.loads(line) for line in completed.stdout.splitlines()]
    assert records[-1]["status"] == "completed"
    # The hook is strictly opt-in: without the long-horizon marker, openjiuwen
    # keeps its pre-existing working-directory-relative logging behavior.
    assert (view / "logs" / "run" / "jiuwen.log").is_file()
    assert not (tmp_path / "state" / "openjiuwen-logs").exists()


def test_stage_marker_is_consumed_before_nested_ordinary_cli(tmp_path):
    request = _request(tmp_path)
    parent_view = tmp_path / "view"
    nested_root = tmp_path / "nested"
    nested_root.mkdir()
    children = {}
    for mode in ("same", "different", "absent"):
        child = nested_root / mode
        (child / "logs").mkdir(parents=True)
        (child / "logs" / "existing.log").write_text("keep\n", encoding="utf-8")
        (child / "src").mkdir()
        (child / "src" / "app.py").write_text("print('keep')\n", encoding="utf-8")
        children[mode] = child
    before = {mode: _manifest(child) for mode, child in children.items()}
    state = tmp_path / "state"
    nested_state = tmp_path / "nested-state"
    nested_state.mkdir()

    completed = _run(
        _nested_driver(tmp_path),
        request,
        _environment(
            tmp_path,
            EXPECT_VIEW=str(parent_view),
            EXPECT_NESTED_ROOT=str(nested_root),
            EXPECT_NESTED_STATE=str(nested_state),
            EXPECT_NESTED_DRIVER=str(_driver(tmp_path, write_task_files=False)),
            JIUWENSWARM_STAGE_LOG_DIR=str(state / "openjiuwen-logs"),
        ),
    )

    assert completed.returncode == 0, completed.stderr
    assert [json.loads(line) for line in completed.stdout.splitlines()][-1][
        "status"
    ] == "completed"

    # Each descendant, whether it keeps, replaces, or removes DATA_DIR, starts
    # ordinary CLI bootstrap because the parent consumed the marker first.
    for mode, child in children.items():
        after = _manifest(child)
        for name in ("logs/existing.log", "src/app.py"):
            assert after[name] == before[mode][name]
        assert (child / "logs" / "run" / "jiuwen.log").is_file()
    assert not (nested_state / "openjiuwen-logs").exists()

    # The parent's own framework log still went to its stage directory and did
    # not receive the nested ordinary-process message.
    parent_log = state / "openjiuwen-logs" / "run" / "jiuwen.log"
    assert parent_log.is_file()
    text = parent_log.read_text(encoding="utf-8")
    assert "parent-stage-log" in text
    assert "writable-stage-framework-log" not in text


def test_stage_logging_hook_is_inert_without_marker(tmp_path):
    script = (
        "import sys\n"
        "from jiuwenswarm.channels.process_cli import machine_entry\n"
        "assert 'openjiuwen' not in sys.modules\n"
        "machine_entry._configure_stage_logging()\n"
        "assert 'openjiuwen' not in sys.modules\n"
        "print('INERT')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=_environment(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "INERT"


def test_stage_logging_rejects_unexpected_and_symlinked_destinations(tmp_path, monkeypatch):
    from jiuwenswarm.channels.process_cli.machine_entry import (
        MachineInputError,
        _configure_stage_logging,
    )

    state = tmp_path / "state"
    state.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    keep = target / "keep.txt"
    keep.write_text("keep\n", encoding="utf-8")
    mode = keep.stat().st_mode

    # A stale marker whose parent is not this process's data directory is
    # discarded; ordinary bootstrap must not touch the foreign directory.
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(state))
    monkeypatch.setenv("JIUWENSWARM_STAGE_LOG_DIR", str(target / "openjiuwen-logs"))
    _configure_stage_logging()
    assert "JIUWENSWARM_STAGE_LOG_DIR" not in os.environ
    assert os.environ["JIUWENSWARM_DATA_DIR"] == str(state)
    assert not (target / "openjiuwen-logs").exists()
    assert keep.read_text(encoding="utf-8") == "keep\n"
    assert keep.stat().st_mode == mode

    # A stale marker with no data directory is equally ordinary.
    monkeypatch.delenv("JIUWENSWARM_DATA_DIR", raising=False)
    monkeypatch.setenv("JIUWENSWARM_STAGE_LOG_DIR", str(target / "openjiuwen-logs"))
    _configure_stage_logging()
    assert "JIUWENSWARM_STAGE_LOG_DIR" not in os.environ
    assert not (target / "openjiuwen-logs").exists()

    # A symlinked expected child is refused without following it.
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(state))
    (state / "openjiuwen-logs").symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("JIUWENSWARM_STAGE_LOG_DIR", str(state / "openjiuwen-logs"))
    with pytest.raises(MachineInputError):
        _configure_stage_logging()
    assert keep.read_text(encoding="utf-8") == "keep\n"
    assert keep.stat().st_mode == mode
    assert sorted(path.name for path in target.iterdir()) == ["keep.txt"]

    # The genuine stage leaf may not be a regular file either.
    (state / "openjiuwen-logs").unlink()
    (state / "openjiuwen-logs").write_text("not a directory\n", encoding="utf-8")
    monkeypatch.setenv("JIUWENSWARM_STAGE_LOG_DIR", str(state / "openjiuwen-logs"))
    with pytest.raises(MachineInputError):
        _configure_stage_logging()
    assert (state / "openjiuwen-logs").read_text(encoding="utf-8") == "not a directory\n"
