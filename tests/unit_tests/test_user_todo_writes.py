# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Atomic write behaviour of the user todo store."""

import os

import pytest

from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
    TodoItem,
    _parse_todos_file,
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


# Byte for byte what the serializer at 96e734d91 wrote for two items, one of them
# holding backslashes and a literal "\---" description line.
_BASE_FORMAT_FILE = (
    '# User Todos\n\n---\nid: a1\ntitle: Back\\slash C:\\new\\temp\nstatus: pending\npriority: medium\n'
    'due_at: \nremind_at: \ncreate_at: 2026-01-01T00:00:00+00:00\nupdate_at: 2026-01-01T00:00:00+00:00\n'
    'created_by: alice\n---\nline1\n\\---\nline3 \\n literal\n---\nid: b2\ntitle: Plain\nstatus: completed\n'
    'priority: high\ndue_at: 2026-02-01\nremind_at: \ncreate_at: 2026-01-01T00:00:00+00:00\n'
    'update_at: 2026-01-02T00:00:00+00:00\ncreated_by: \n---\n'
)


def _round_trip(tmp_path, item):
    path = tmp_path / "todos.md"
    _write_todos_file(str(path), [item, TodoItem(id="t2", title="Call Alice")])
    return _parse_todos_file(str(path))


def test_base_format_file_reads_back_identically(tmp_path):
    path = tmp_path / "todos.md"
    path.write_text(_BASE_FORMAT_FILE, encoding="utf-8")
    first, second = _parse_todos_file(str(path))
    assert first.title == "Back\\slash C:\\new\\temp"
    assert first.description == "line1\n\\---\nline3 \\n literal"
    assert first.created_by == "alice"
    assert (second.id, second.title, second.status.value, second.priority.value) == (
        "b2", "Plain", "completed", "high",
    )
    assert second.due_at == "2026-02-01"
    assert second.description == ""


def test_base_format_items_are_rewritten_byte_for_byte(tmp_path):
    path = tmp_path / "todos.md"
    path.write_text(_BASE_FORMAT_FILE, encoding="utf-8")
    _write_todos_file(str(path), _parse_todos_file(str(path)))
    assert path.read_text(encoding="utf-8") == _BASE_FORMAT_FILE


def test_description_with_separator_lines_survives_later_writes(tmp_path):
    description = "Agenda\n---\nItem 1: budget review\n---  \nBring the Q4 numbers"
    first, second = _round_trip(tmp_path, TodoItem(id="t1", title="Weekly sync", description=description))
    assert first.description == description
    assert (second.id, second.title) == ("t2", "Call Alice")


def test_multi_line_title_round_trips(tmp_path):
    first, second = _round_trip(tmp_path, TodoItem(id="t1", title="Weekly sync\nroom 3\r\nstatus: done"))
    assert first.title == "Weekly sync\nroom 3\r\nstatus: done"
    assert first.status.value == "pending"
    assert second.title == "Call Alice"


def test_escaped_item_keeps_backslashes_and_escaped_looking_lines(tmp_path):
    title = "C:\\new\\temp\nsecond"
    description = "---\n\\---\n\\\\---\n\\not a separator\n----\nend \\n"
    first, _ = _round_trip(tmp_path, TodoItem(id="t1", title=title, created_by="bob\\", description=description))
    assert first.title == title
    assert first.created_by == "bob\\"
    assert first.description == description


def test_plain_items_are_written_without_escape_marker(tmp_path):
    path = tmp_path / "todos.md"
    _write_todos_file(str(path), [TodoItem(id="t1", title="Plain \\ title", description="a\n----\n\\---")])
    content = path.read_text(encoding="utf-8")
    assert "escaped:" not in content
    assert "title: Plain \\ title\n" in content


@pytest.mark.parametrize("description", ["a\r---\rb", "a\r\n---\r\nb"])
def test_carriage_return_separator_lines_do_not_swallow_later_items(tmp_path, description):
    """The reader uses universal newlines, so a lone "\\r" also ends a line."""
    first, second = _round_trip(tmp_path, TodoItem(id="t1", title="Sync", description=description))
    assert first.description == "a\n---\nb"
    assert (second.id, second.title) == ("t2", "Call Alice")
