# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Web Gateway 出站转换：turn.complete 必须保留终态字段。"""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.gateway.channel_manager.web.web_ws_transport import WebWsTransport


def test_turn_complete_keeps_terminal_fields() -> None:
    payload = {
        "outcome": "closed_unconfirmed",
        "request_id": "req-1",
        "unfinished_todo_ids": ["t1"],
        "todo_verdicts": [
            {"todo_id": "t1", "verdict": "unconfirmed", "source": "model", "reason": "未完成"}
        ],
        "todo_summary": {
            "total": 1, "completed": 0, "in_progress": 1, "pending": 0, "cancelled": 0
        },
    }
    message = SimpleNamespace(payload=payload, session_id="s1", id="req-1", ok=True)

    outbound = WebWsTransport._build_event_payload(message, "turn.complete")

    assert outbound == {**payload, "session_id": "s1"}
    assert outbound["outcome"] == "closed_unconfirmed"
    assert outbound["unfinished_todo_ids"] == ["t1"]
