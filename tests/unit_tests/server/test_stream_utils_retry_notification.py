# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""retry_notification maps to chat.processing_status, never chat.delta.

Content deltas accumulate into the durable final and history, so retry notices
must ride the non-content business frame at both parse entries.
"""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import (
    _parse_stream_chunk,
)
from jiuwenswarm.server.utils.stream_utils import parse_stream_chunk

_RETRY_PAYLOAD = {
    "output": {
        "output": "⚠️ 模型调用异常 [gateway]，将在 1.0 秒后进行第 1/3 次重试...",
        "result_type": "text",
    }
}


def _assert_processing_status(parsed) -> None:
    assert parsed is not None
    assert parsed["event_type"] == "chat.processing_status"
    assert parsed["is_processing"] is True
    assert parsed["current_task"] == "llm_retry"
    # 关键负断言：绝不能进正文通道
    assert parsed["event_type"] != "chat.delta"
    assert "content" not in parsed


def test_utils_retry_notification_dict_payload() -> None:
    chunk = SimpleNamespace(type="retry_notification", payload=_RETRY_PAYLOAD)
    _assert_processing_status(parse_stream_chunk(chunk))


def test_utils_retry_notification_plain_string_payload() -> None:
    chunk = SimpleNamespace(type="retry_notification", payload="⚠️ 模型调用异常")
    _assert_processing_status(parse_stream_chunk(chunk))


def test_deep_retry_notification_dict_payload() -> None:
    chunk = SimpleNamespace(type="retry_notification", payload=_RETRY_PAYLOAD)
    _assert_processing_status(_parse_stream_chunk(chunk))


def test_deep_retry_notification_plain_string_payload() -> None:
    chunk = SimpleNamespace(type="retry_notification", payload="⚠️ 模型调用异常")
    _assert_processing_status(_parse_stream_chunk(chunk))
