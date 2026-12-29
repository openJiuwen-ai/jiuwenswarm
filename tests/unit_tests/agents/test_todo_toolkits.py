# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for TodoToolkit pipe escaping in todo.md."""

from pathlib import Path

from jiuwenswarm.agents.harness.common.tools.todo_toolkits import TodoToolkit


def _toolkit(tmp_path: Path) -> TodoToolkit:
    return TodoToolkit(session_id="s1", todo_dir=tmp_path / "todo" / "s1")


def test_task_title_with_pipe_survives_round_trip(tmp_path: Path):
    toolkit = _toolkit(tmp_path)
    toolkit.todo_create(["读取 A | B"])
    tasks = toolkit._load_tasks()
    assert len(tasks) == 1
    assert tasks[0].idx == 1
    assert tasks[0].tasks == "读取 A | B"
    assert tasks[0].status.value == "waiting"


def test_task_result_with_pipe_survives_round_trip(tmp_path: Path):
    toolkit = _toolkit(tmp_path)
    toolkit.todo_create(["读取 C"])
    toolkit.todo_complete(1, "x | y")
    task = toolkit._load_tasks()[0]
    assert task.result == "x | y"
    assert task.status.value == "completed"


def test_multiple_tasks_with_pipes_keep_order(tmp_path: Path):
    toolkit = _toolkit(tmp_path)
    toolkit.todo_create(["a | b", "plain", "c | d | e"])
    tasks = toolkit._load_tasks()
    assert [t.tasks for t in tasks] == ["a | b", "plain", "c | d | e"]
    assert [t.idx for t in tasks] == [1, 2, 3]


def test_literal_escaped_pipe_round_trips_as_pipe(tmp_path: Path):
    # A title already containing the escape sequence still round-trips
    # through escape -> unescape without doubling the backslash semantics.
    toolkit = _toolkit(tmp_path)
    toolkit.todo_create([r"back \\slash | pipe"])
    tasks = toolkit._load_tasks()
    assert tasks[0].tasks == r"back \\slash | pipe"
