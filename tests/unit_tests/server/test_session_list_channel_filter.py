# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``session.list`` can list only the sessions of one channel (the web's ACP view).

The filter runs before pagination, so ``total`` and ``offset`` count only that
channel's sessions; without it every channel is listed as before.
"""

from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.session import session_metadata
from jiuwenswarm.common import paths


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    from jiuwenswarm.common import utils

    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: root)
    session_metadata._METADATA_CACHE.clear()
    yield root
    session_metadata.flush_pending_writes()
    session_metadata._METADATA_CACHE.clear()


def _create(session_id: str, channel_id: str, last_message_at: float) -> None:
    session_metadata.init_session_metadata(
        session_id=session_id, channel_id=channel_id, user_id="", mode="agent.work.normal",
    )
    session_metadata.patch_session_metadata(session_id, {"last_message_at": last_message_at})


def test_channel_filter_keeps_only_that_channel_and_pages_within_it(sessions) -> None:
    _create("web-1", "web", 10)
    _create("acp-1", "acp", 20)
    _create("web-2", "web", 30)
    _create("acp-2", "acp", 40)
    _create("acp-3", "acp", 50)

    listed, total = session_metadata.get_all_sessions_metadata(limit=2, offset=0, channel_id="acp")
    assert [s["session_id"] for s in listed] == ["acp-3", "acp-2"] and total == 3

    listed, total = session_metadata.get_all_sessions_metadata(limit=2, offset=2, channel_id="acp")
    assert [s["session_id"] for s in listed] == ["acp-1"] and total == 3


def test_without_a_channel_filter_every_channel_is_listed(sessions) -> None:
    _create("web-1", "web", 10)
    _create("acp-1", "acp", 20)

    listed, total = session_metadata.get_all_sessions_metadata(limit=20, offset=0)
    assert [s["session_id"] for s in listed] == ["acp-1", "web-1"] and total == 2


def test_a_channel_with_no_sessions_lists_nothing(sessions) -> None:
    _create("web-1", "web", 10)

    listed, total = session_metadata.get_all_sessions_metadata(limit=20, offset=0, channel_id="acp")
    assert listed == [] and total == 0
