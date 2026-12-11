# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web projection must keep todo.updated session_id for frontend routing."""

from types import SimpleNamespace

from jiuwenswarm.server.utils.stream_utils import parse_stream_chunk


def test_parse_stream_chunk_preserves_todo_updated_session_id():
    parsed = parse_stream_chunk(
        SimpleNamespace(
            type="todo.updated",
            payload={
                "todos": [{"id": "t1", "content": "task", "status": "pending"}],
                "session_id": "sess-1",
            },
        )
    )

    assert parsed == {
        "event_type": "todo.updated",
        "todos": [{"id": "t1", "content": "task", "status": "pending"}],
        "session_id": "sess-1",
    }


def test_parse_stream_chunk_omits_blank_todo_updated_session_id():
    parsed = parse_stream_chunk(
        SimpleNamespace(
            type="todo.updated",
            payload={"todos": [], "session_id": "  "},
        )
    )

    assert parsed == {"event_type": "todo.updated", "todos": []}
