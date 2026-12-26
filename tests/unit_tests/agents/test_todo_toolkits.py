# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Regression tests for TodoToolkit markdown persistence."""

from jiuwenswarm.agents.harness.common.tools.todo_toolkits import TaskStatus, TodoToolkit


def test_task_title_with_pipe_round_trips(tmp_path):
    toolkit = TodoToolkit(session_id="s1", todo_dir=tmp_path / "s1")

    toolkit.todo_create(["读取 A | B"])

    tasks = toolkit._load_tasks()
    assert [(task.idx, task.tasks, task.status) for task in tasks] == [
        (1, "读取 A | B", TaskStatus.WAITING),
    ]


def test_task_result_with_pipe_round_trips(tmp_path):
    toolkit = TodoToolkit(session_id="s1", todo_dir=tmp_path / "s1")
    toolkit.todo_create(["读取 A"])

    toolkit.todo_complete(1, "x | y")

    task = toolkit._load_tasks()[0]
    assert task.status == TaskStatus.COMPLETED
    assert task.result == "x | y"
    assert task.tasks == "读取 A"
