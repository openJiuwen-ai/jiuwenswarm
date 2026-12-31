# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A history commit passes the write fence once per session lock hold.

Creating the history file used to take the lock and repeat the guard under a
lock the committer already held behind that guard. The repeats are gone; the
one check that remains must still refuse an isolated Session.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.session import lifecycle as lc
from jiuwenswarm.server.runtime.session import session_history as history


@pytest.fixture
def guards(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Arguments of every write-guard check."""
    calls: list[tuple] = []
    original = lc.write_guard

    def counting(*args, **kwargs) -> None:
        calls.append(args)
        original(*args, **kwargs)

    monkeypatch.setattr(lc, "write_guard", counting)
    return calls


@pytest.fixture
def sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(history, "use_legacy_history_json", lambda: False)
    monkeypatch.setattr(history, "get_agent_sessions_dir", lambda: tmp_path)
    yield tmp_path


def _commit(session_id: str, content: str) -> tuple[dict, bool]:
    prepared = history.prepare_history_record(
        session_id=session_id, request_id="r1", channel_id="web",
        role="user", content=content, timestamp=1.0,
    )
    return history.commit_history_record(
        prepared, append_key=f"web:{session_id}", fingerprint=content, update_metadata=False,
    )


def test_history_commit_passes_the_write_fence_once(sessions: Path, guards: list[tuple]) -> None:
    record, duplicate = _commit("single-guard", "hello")
    assert (record["content"], duplicate) == ("hello", False)
    assert guards == [("single-guard",)]
    stored = json.loads((sessions / "single-guard" / "history.jsonl").read_text(encoding="utf-8"))
    assert stored["_session_append"] == {"key": "web:single-guard", "fingerprint": "hello"}


def test_history_commit_still_refuses_an_isolated_session(
    sessions: Path, guards: list[tuple]
) -> None:
    lc.atomic_json(lc.resource_path("session", "isolated"), {"write_blocked": True})
    with pytest.raises(lc.LifecycleError) as isolated:
        _commit("isolated", "hello")
    assert isolated.value.code == "OPERATION_IN_PROGRESS"
    # Nothing is created behind the fence.
    assert not (sessions / "isolated").exists()
    assert guards == [("isolated",)]


def test_bootstrap_guards_unless_the_caller_holds_the_lock(
    sessions: Path, guards: list[tuple]
) -> None:
    standalone = history._ensure_jsonl_bootstrap("standalone")
    assert standalone == sessions / "standalone" / "history.jsonl"
    assert standalone.parent.is_dir()
    assert guards == [("standalone",), ("standalone",)]

    held = history._ensure_jsonl_bootstrap("held", fenced=False)
    assert held == sessions / "held" / "history.jsonl"
    assert held.parent.is_dir()
    assert guards == [("standalone",), ("standalone",)]
