# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Atomic write behaviour of the user todo store."""

import os

import pytest

from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
    TodoItem,
    _write_todos_file,
)


def _todos():
    return [TodoItem(id="t1", title="Ship the fix")]


def test_write_todos_file_leaves_no_temp_files(tmp_path):
    path = tmp_path / "todos.md"
    _write_todos_file(str(path), _todos())
    assert [item.name for item in tmp_path.iterdir()] == ["todos.md"]
    assert "Ship the fix" in path.read_text(encoding="utf-8")


def test_write_todos_file_replaces_previous_content(tmp_path):
    path = tmp_path / "todos.md"
    _write_todos_file(str(path), _todos())
    _write_todos_file(str(path), [TodoItem(id="t2", title="Second")])
    content = path.read_text(encoding="utf-8")
    assert "Second" in content
    assert "Ship the fix" not in content


def test_write_todos_file_keeps_old_content_when_replace_fails(tmp_path, monkeypatch):
    """Opening the target with "w" truncated it before the write could fail."""
    path = tmp_path / "todos.md"
    _write_todos_file(str(path), _todos())
    previous = path.read_text(encoding="utf-8")

    def fail_replace(source, target):
        raise PermissionError(13, "file is locked")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(PermissionError):
        _write_todos_file(str(path), [TodoItem(id="t2", title="Second")])
    assert path.read_text(encoding="utf-8") == previous
    assert [item.name for item in tmp_path.iterdir()] == ["todos.md"]


def test_write_todos_file_accepts_a_bare_filename(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_todos_file("todos.md", _todos())
    assert (tmp_path / "todos.md").is_file()
