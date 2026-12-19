# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""会话轮产物快照：轮次结束消费 ``_session_turn_files``（publish 检查前累计）。

``_notify_session_turn_finished`` 取出并清空对应会话的 bucket：非定时任务轮
随通知落 ``artifact_count``；定时任务轮/无归属人轮取后即弃，不遗留内存。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.gateway.message_handler.message_handler import MessageHandler


def _file_item(token: str, name: str = "报告.docx") -> dict[str, Any]:
    return {"name": name, "download_token": token, "path": f"agent/{name}", "size": 10}


def _web_meta() -> dict[str, Any]:
    return {"routing": {"user_id": "u1", "group_id": "g1", "bot_id": "b1"}}


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """捕获 record_notification 入参；会话标题查询返回空详情。"""
    calls: list[dict[str, Any]] = []

    async def _fake_record(**kwargs: Any) -> None:
        calls.append(kwargs)

    class _StubHistoryStore:
        def get_session_detail_blocking(self, sid: str, user: str | None = None):
            return {}

    monkeypatch.setattr(
        "jiuwenswarm.gateway.notifications.store.record_notification",
        _fake_record,
    )
    monkeypatch.setattr(
        "jiuwenswarm.channels.web.history_store.api.get_default_store",
        lambda: _StubHistoryStore(),
    )
    return calls


async def test_turn_artifacts_reach_notification_and_bucket_cleared(
    recorded: list[dict[str, Any]],
) -> None:
    fake = SimpleNamespace(
        _session_turn_files={
            "sess-1": [
                _file_item("tok-1"),
                _file_item("tok-1"),  # 同 token 重复帧：归一化去重
                _file_item("tok-2", "数据.xlsx"),
            ]
        }
    )

    await MessageHandler._notify_session_turn_finished(
        fake, "sess-1", "req-1", "completed", _web_meta()
    )

    assert len(recorded) == 1
    artifacts = recorded[0]["artifacts"]
    assert [a["download_token"] for a in artifacts] == ["tok-1", "tok-2"]
    assert fake._session_turn_files == {}


async def test_cron_turn_discards_bucket_without_notification(
    recorded: list[dict[str, Any]],
) -> None:
    fake = SimpleNamespace(
        _session_turn_files={"sess-cron-exec": [_file_item("tok-9")]}
    )
    meta = {"cron": {"job_id": "job-1", "run_id": "run-1"}}

    await MessageHandler._notify_session_turn_finished(
        fake, "sess-cron-exec", "req-2", "completed", meta
    )

    # 定时任务轮不落 session_turn 通知；产物计数由调度器侧负责，bucket 取后即弃。
    assert recorded == []
    assert fake._session_turn_files == {}


async def test_missing_owner_discards_bucket_without_notification(
    recorded: list[dict[str, Any]],
) -> None:
    fake = SimpleNamespace(_session_turn_files={"sess-3": [_file_item("tok-3")]})

    await MessageHandler._notify_session_turn_finished(
        fake, "sess-3", "req-3", "completed", {}
    )

    assert recorded == []
    assert fake._session_turn_files == {}
