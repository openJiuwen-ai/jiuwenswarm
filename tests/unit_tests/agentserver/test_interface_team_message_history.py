# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""team.message 历史落盘所有权回归测试。
"""

from __future__ import annotations

from typing import Any

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module


def _make_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-team-message-history",
        channel_id="desktop",
        session_id="session-team-message-history",
        params={"query": "你好", "mode": "agent"},
        is_stream=True,
    )


@pytest.mark.asyncio
async def test_generic_stream_does_not_persist_team_message(monkeypatch):
    """team.message 不进通用历史落盘（所有权在 team_helpers）。"""
    records: list[dict[str, Any]] = []

    class FakeAdapter:
        @staticmethod
        async def process_message_stream_impl(*_args, **_kwargs):
            yield {
                "event_type": "team.message",
                "event": {
                    "type": "team.message.p2p",
                    "from_member": "reviewer-1",
                    "to_member": "reviewer-2",
                    "content": "x" * 600,
                },
            }
            yield {"event_type": "chat.final", "content": "完成"}

    monkeypatch.setattr(
        interface_module.JiuWenSwarm, "_ensure_adapter", lambda *_a, **_k: FakeAdapter()
    )
    monkeypatch.setattr(interface_module, "get_config", lambda: {"memory": {"mode": "disabled"}})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(
        interface_module, "append_history_record", lambda **record: records.append(record)
    )
    monkeypatch.setattr(
        interface_module, "_schedule_symphony_session_feedback", lambda *_args: None
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.expert.expert_service.history_expert_identity_extra",
        lambda _session_id: {},
    )

    chunks = [
        chunk
        async for chunk in interface_module.JiuWenSwarm().process_message_stream(
            _make_request()
        )
    ]

    assert chunks
    assert [
               record for record in records if record.get("event_type") == "team.message"
           ] == []
    # 通用路径对其他事件仍在工作（防测试夹具把落盘整体关掉）
    assert [
        record for record in records if record.get("event_type") == "chat.final"
    ]
