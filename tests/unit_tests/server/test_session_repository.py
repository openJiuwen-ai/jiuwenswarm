# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.control.repositories.session_repository import (
    handle_session_request,
)
from jiuwenswarm.server.runtime.session.session_info import to_session_info


def _request(method: ReqMethod, params: dict | None = None, *, channel_id: str = "web") -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        channel_id=channel_id,
        req_method=method,
        params=params or {},
    )


@pytest.fixture(autouse=True)
def isolated_lifecycle(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import lifecycle

    sessions = tmp_path / "agent" / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: sessions)
    assert lifecycle.get_agent_root_dir() == sessions.parent
    assert lifecycle.resource_path("session", "sess-1").is_relative_to(tmp_path)


@pytest.mark.asyncio
async def test_session_list_isolates_invalid_numeric_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        {"session_id": "bad-count", "message_count": None, "pin_order": 2},
        {"session_id": "bad-order", "message_count": 7, "pin_order": "unknown"},
        {"session_id": "legacy", "message_count": "12", "pin_order": "3"},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_all_sessions_metadata",
        lambda limit, offset, channel_id: (sessions, len(sessions)),
    )

    response = await handle_session_request(_request(ReqMethod.SESSION_LIST))

    assert response.ok is True
    assert response.payload["total"] == 3
    items = response.payload["sessions"]
    assert [(item["session_id"], item["message_count"], item["pin_order"]) for item in items] == [
        ("bad-count", 0, 2),
        ("bad-order", 7, 0),
        ("legacy", 12, 3),
    ]
    assert sessions[0]["message_count"] is None
    assert sessions[1]["pin_order"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["web", "tui"])
@pytest.mark.parametrize(
    "bad_tags",
    [
        pytest.param("review", id="not-a-list"),
        pytest.param(["Review", None], id="non-string"),
        pytest.param(["Review", "\ud800"], id="invalid-unicode"),
        pytest.param(["Review", "Review"], id="duplicate"),
        pytest.param(["a" * 65], id="too-long"),
        pytest.param([str(i) for i in range(33)], id="too-many"),
    ],
)
async def test_session_list_returns_stored_tags(
    monkeypatch: pytest.MonkeyPatch, channel_id: str, bad_tags: object,
) -> None:
    sessions = [
        {"session_id": "sess-1", "tags": ["待处理", "Review"], "channel_metadata": {"git_branch": "main"}},
        {"session_id": "legacy"},
        {"session_id": "bad-tags", "tags": bad_tags},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_all_sessions_metadata",
        lambda limit, offset, channel_id: (sessions, len(sessions)),
    )
    response = await handle_session_request(
        _request(ReqMethod.SESSION_LIST, {"limit": 5}, channel_id=channel_id)
    )
    assert response.ok is True
    assert response.payload["total"] == 3
    items = response.payload["sessions"]
    assert items[0]["session_id"] == "sess-1"
    assert [item["tags"] for item in items] == [["待处理", "Review"], [], []]
    assert ("channel_metadata" in items[0]) == (channel_id == "tui")
    items[0]["tags"].clear()
    assert sessions[0]["tags"] == ["待处理", "Review"]
    assert "tags" not in sessions[1]
    assert sessions[2]["tags"] == bad_tags


@pytest.mark.asyncio
async def test_session_list_projects_expert_template_for_web(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        {
            "session_id": "expert",
            "session_equipment": {
                "agent_template_name": "demo-expert",
                "plugin_names": ["p1"],
                "mcp": ["m1"],
                "preset_mcp_applied": ["m1"],
            },
        },
        {"session_id": "no-expert", "session_equipment": {"agent_template_name": "", "plugin_names": ["p1"]}},
        {"session_id": "legacy"},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_all_sessions_metadata",
        lambda limit, offset, channel_id: (sessions, len(sessions)),
    )

    response = await handle_session_request(_request(ReqMethod.SESSION_LIST, channel_id="web"))

    assert response.ok is True
    assert response.payload["total"] == 3
    items = {item["session_id"]: item for item in response.payload["sessions"]}
    assert items["expert"]["session_equipment"] == {"agent_template_name": "demo-expert"}
    assert "session_equipment" not in items["no-expert"]
    assert "session_equipment" not in items["legacy"]
    # 列表只带展示字段，元数据快照原样保留
    assert sessions[0]["session_equipment"]["plugin_names"] == ["p1"]
    assert sessions[0]["session_equipment"]["mcp"] == ["m1"]

    tui_response = await handle_session_request(_request(ReqMethod.SESSION_LIST, channel_id="tui"))
    tui_items = {item["session_id"]: item for item in tui_response.payload["sessions"]}
    assert tui_items["expert"]["session_equipment"] == sessions[0]["session_equipment"]


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["web", "tui"])
async def test_session_list_keeps_extension_data_separate(
    monkeypatch: pytest.MonkeyPatch, channel_id: str,
) -> None:
    fields = {"tags": ["custom"], "session_id": "plugin", "review": {"steps": [1, None, False]}}
    sessions = [
        {"session_id": "one", "tags": ["Review"], "extension_data": fields, "channel_metadata": {"branch": "main"}},
        {"session_id": "legacy"},
        {"session_id": "two", "extension_data": {"stage": "done"}},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_all_sessions_metadata",
        lambda limit, offset, channel_id: (sessions, len(sessions)),
    )

    response = await handle_session_request(_request(ReqMethod.SESSION_LIST, channel_id=channel_id))

    assert response.ok
    one, legacy, two = response.payload["sessions"]
    assert one["session_id"] == "one" and one["tags"] == ["Review"]
    assert one["extension_data"] == fields
    assert ("channel_metadata" in one) == (channel_id == "tui")
    assert legacy["extension_data"] == {} and legacy["tags"] == []
    assert two["extension_data"] == {"stage": "done"} and two["tags"] == []
    one["extension_data"]["review"]["steps"].clear()
    assert fields["review"]["steps"] == [1, None, False]
    assert "extension_data" not in sessions[1]


@pytest.mark.parametrize("for_tui", [False, True])
def test_session_info_copies_labels_and_nested_extension_fields(for_tui: bool) -> None:
    metadata = {
        "tags": ["Review"],
        "extension_data": {"tags": ["custom"], "nested": {"items": [1, None, False, 1.5]}, "状态": "待处理"},
    }
    item = to_session_info(metadata, for_tui=for_tui)
    assert item["tags"] == ["Review"]
    assert item["extension_data"] == metadata["extension_data"]
    item["tags"].clear()
    item["extension_data"]["nested"]["items"].clear()
    assert metadata["tags"] == ["Review"]
    assert metadata["extension_data"]["nested"]["items"] == [1, None, False, 1.5]


@pytest.mark.asyncio
async def test_session_list_isolates_invalid_extension_data(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [
        {"session_id": "null", "extension_data": None},
        {"session_id": "array", "extension_data": ["wrong"]},
        {"session_id": "invalid-text", "extension_data": {"key": "\ud800"}},
        {"session_id": "invalid-key", "extension_data": {"items": [{"\ud800": 1}]}},
        {"session_id": "infinite", "extension_data": {"items": [float("inf")]}},
        {"session_id": "invalid-number", "tags": ["ok"], "extension_data": {"key": float("nan")}},
        {"session_id": "valid", "tags": "bad", "extension_data": {"nested": {"ok": True}}},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_all_sessions_metadata",
        lambda limit, offset, channel_id: (sessions, len(sessions)),
    )

    response = await handle_session_request(_request(ReqMethod.SESSION_LIST))

    assert response.ok
    items = response.payload["sessions"]
    assert len(items) == len(sessions)
    assert all(item["extension_data"] == {} for item in items[:-1])
    assert items[-1]["extension_data"] == {"nested": {"ok": True}}
    assert items[-2]["tags"] == ["ok"] and items[-1]["tags"] == []
    assert sessions[1]["extension_data"] == ["wrong"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params, expected",
    [
        ({"channel": "acp"}, "acp"),
        ({"channel": " ACP "}, "acp"),
        ({"channel": ""}, None),
        ({"channel": 1}, None),
        ({}, None),
    ],
)
async def test_session_list_forwards_channel_filter(monkeypatch, params, expected) -> None:
    seen: list[str | None] = []

    def scan(limit=20, offset=0, channel_id=None):
        seen.append(channel_id)
        return [], 0

    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_all_sessions_metadata",
        scan,
    )
    response = await handle_session_request(_request(ReqMethod.SESSION_LIST, params))
    assert response.ok is True
    assert seen == [expected]


@pytest.mark.asyncio
async def test_session_create_is_rejected_by_repository() -> None:
    response = await handle_session_request(_request(ReqMethod.SESSION_CREATE))
    assert response.ok is False
    assert response.payload["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
@pytest.mark.parametrize("params, writeback", [
    ({"session_id": "sess-1"}, True),
    ({"session_id": "sess-1", "enable_writeback": False}, False),
    ({"session_id": "sess-1", "enable_writeback": True}, True),
])
async def test_get_metadata_preserves_read_options_and_payload(monkeypatch, params, writeback):
    calls = []
    payload = {"session_id": "sess-1", "status": "processing", "message_count": 3}

    def read(session_id, *, cache_bust, enable_writeback):
        calls.append((session_id, cache_bust, enable_writeback))
        return payload

    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_session_metadata", read,
    )
    response = await handle_session_request(_request(ReqMethod.SESSION_GET_METADATA, params))
    # Front path always surfaces durable is_paused (False when metadata omits it).
    assert response.ok and response.payload == {**payload, "is_paused": False}
    assert calls == [("sess-1", True, writeback)]
    assert response.request_id == "req-1" and response.channel_id == "web"


@pytest.mark.asyncio
@pytest.mark.parametrize("result, code, message", [
    ({}, "NOT_FOUND", "session not found"),
    (OSError("disk unavailable"), "INTERNAL_ERROR", "disk unavailable"),
])
async def test_get_metadata_preserves_read_errors(monkeypatch, result, code, message):
    def read(*_args, **_kwargs):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_session_metadata", read,
    )
    response = await handle_session_request(
        _request(ReqMethod.SESSION_GET_METADATA, {"session_id": "sess-1"}),
    )
    assert not response.ok
    assert response.payload["code"] == code and response.payload["error"] == message


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id", [None, " ", 1])
async def test_get_metadata_rejects_invalid_session_without_reading(monkeypatch, session_id):
    def unexpected_read(*_args, **_kwargs):
        pytest.fail("Invalid session metadata query must not access the store")

    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_session_metadata", unexpected_read,
    )
    response = await handle_session_request(
        _request(ReqMethod.SESSION_GET_METADATA, {"session_id": session_id}),
    )
    assert not response.ok and response.payload["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_get_metadata_reports_non_boolean_writeback(monkeypatch, caplog):
    monkeypatch.setattr(
        "jiuwenswarm.server.control.repositories.session_repository.get_session_metadata",
        lambda *_args, **_kwargs: {"session_id": "sess-1"},
    )
    await handle_session_request(_request(
        ReqMethod.SESSION_GET_METADATA, {"session_id": "sess-1", "enable_writeback": "invalid"},
    ))
    assert "enable_writeback must be boolean" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata, expected", [(None, "default"), ({}, "default"), ({"accent_color": "blue"}, "blue")])
async def test_color_query_preserves_defaults_and_payload(monkeypatch, metadata, expected):
    calls = []

    def read(session_id, *, cache_bust):
        calls.append((session_id, cache_bust))
        return metadata

    monkeypatch.setattr("jiuwenswarm.server.control.repositories.session_repository.get_session_metadata", read)
    response = await handle_session_request(_request(ReqMethod.SESSION_COLOR_SET, {"session_id": "sess-1"}))
    assert response.ok and response.payload == {"session_id": "sess-1", "accent_color": expected}
    assert calls == [("sess-1", True)]


@pytest.mark.asyncio
async def test_color_query_preserves_storage_errors(monkeypatch):
    def read(*_args, **_kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr("jiuwenswarm.server.control.repositories.session_repository.get_session_metadata", read)
    response = await handle_session_request(_request(ReqMethod.SESSION_COLOR_SET, {"session_id": "sess-1"}))
    assert not response.ok
    assert response.payload == {"code": "INTERNAL_ERROR", "error": "disk unavailable"}


@pytest.mark.asyncio
async def test_preview_preserves_filtering_and_requested_count(monkeypatch):
    raw = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "partial", "event_type": "chat.delta"},
        {"role": "assistant", "content": "second", "event_type": "chat.final"},
        {"role": "user", "content": "third"},
    ]
    monkeypatch.setattr("jiuwenswarm.server.control.repositories.session_repository.load_history_records", lambda sid: raw)
    response = await handle_session_request(_request(ReqMethod.SESSION_PREVIEW, {"session_id": "sess-1", "count": 2}))
    assert response.ok and response.payload == {"session_id": "sess-1", "preview_messages": [
        {"role": "assistant", "content": "second", "event_type": "chat.final"},
        {"role": "user", "content": "third", "event_type": ""},
    ]}


@pytest.mark.asyncio
async def test_preview_storage_failure_preserves_empty_success(monkeypatch):
    def read(_sid):
        raise OSError("history unavailable")

    monkeypatch.setattr("jiuwenswarm.server.control.repositories.session_repository.load_history_records", read)
    response = await handle_session_request(_request(ReqMethod.SESSION_PREVIEW, {"session_id": "sess-1"}))
    assert response.ok and response.payload == {"session_id": "sess-1", "preview_messages": []}
