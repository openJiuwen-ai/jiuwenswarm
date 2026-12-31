# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for internal-session filters (issue #8674).

Covers:
- session_metadata._is_internal_session_dir() — dir-name classification
- session_metadata._is_internal_session_metadata() — channel classification
  (exact channel match; user-created ``prewarm_``-prefixed sessions stay visible)
- Sweeper.scan_new_sessions() excludes internal dirs
- situation_report._scan_sessions() excludes internal dirs and the
  ``__prewarm__`` channel

Mutation-sensitivity note (review CR-1 on MR !12905): the internal dirs in
the scanner tests carry FULLY valid metadata.json + history.jsonl with
matching mode, so reverting the filter wiring (not just the helper) makes
these tests fail — the tests cannot be masked by ``_match_session_mode``
or missing-history short-circuits.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.session.session_metadata import (
    _is_internal_session_dir,
    _is_internal_session_metadata,
)

try:
    from jiuwenswarm.agents.harness.common.memory.dreaming.sweeper import Sweeper
    _DREAMING_AVAILABLE = True
except ImportError:
    _DREAMING_AVAILABLE = False


# ===========================================================================
# Test helpers
# ===========================================================================

def _rounds_entries(rounds: int = 4) -> list[dict]:
    """Build history entries with ``rounds`` user/assistant pairs."""
    entries = []
    for j in range(1, rounds + 1):
        entries.append({"role": "user", "content": f"q{j}"})
        entries.append({"role": "assistant", "content": f"a{j}", "event_type": "chat.final"})
    return entries


def _write_jsonl(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in entries)
    path.write_text(payload + "\n", encoding="utf-8")


def _make_session(
    sessions_root: Path,
    sid: str,
    *,
    mode: str,
    channel_id: str = "default",
    rounds: int = 4,
) -> Path:
    """Create a fully valid session dir (metadata.json + history.jsonl)."""
    session_dir = sessions_root / sid
    session_dir.mkdir(parents=True)
    _write_jsonl(session_dir / "history.jsonl", _rounds_entries(rounds))
    metadata = {
        "session_id": sid,
        "mode": mode,
        "channel_id": channel_id,
        "title": f"title-{sid}",
        "last_message_at": time.time(),
        "message_count": rounds * 2,
    }
    (session_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
    )
    return session_dir


# ===========================================================================
# _is_internal_session_dir
# ===========================================================================

class TestIsInternalSessionDir:
    @staticmethod
    @pytest.mark.parametrize(
        "name",
        [
            "heartbeat_4d2_074e6c",
            "heartbeat_check",
            "__prewarm___session",
            "__prewarm__whatever",
            "diagnosis_4d2_074e6c",
            ".prewarm",
        ],
    )
    def test_internal_names(name):
        assert _is_internal_session_dir(name) is True

    @staticmethod
    @pytest.mark.parametrize(
        "name",
        [
            "sess_normal",
            # 用户自建 prewarm_ 前缀会话不受影响（按 channel 而非前缀判定）；
            # prewarm_session 这个名字也不再由系统产生（保留 id 已固定为
            # __prewarm___session，由 __prewarm__ 前缀覆盖）
            "prewarm_notes",
            "prewarm_session",
            "",
        ],
    )
    def test_user_names(name):
        assert _is_internal_session_dir(name) is False


# ===========================================================================
# _is_internal_session_metadata
# ===========================================================================

class TestIsInternalSessionMetadata:
    @staticmethod
    def test_prewarm_channel_is_internal():
        assert _is_internal_session_metadata({"channel_id": "__prewarm__"}) is True

    @staticmethod
    @pytest.mark.parametrize(
        "metadata",
        [
            {"channel_id": "default"},
            {"channel_id": "officeclaw"},
            {"channel_id": None},
            {},
            {"mode": "agent"},  # no channel_id at all
        ],
    )
    def test_user_channels_are_not_internal(metadata):
        assert _is_internal_session_metadata(metadata) is False

    @staticmethod
    @pytest.mark.parametrize("metadata", [None, "not-a-dict", 123, ["__prewarm__"]])
    def test_non_dict_is_not_internal(metadata):
        assert _is_internal_session_metadata(metadata) is False


# ===========================================================================
# Sweeper.scan_new_sessions — internal dirs excluded
# ===========================================================================

@pytest.mark.skipif(not _DREAMING_AVAILABLE, reason="openjiuwen dreaming module is not available")
class TestSweeperExcludesInternalDirs:
    @staticmethod
    def test_internal_dirs_not_scanned(tmp_path):
        sessions_root = tmp_path / "sessions"
        # 3 valid user sessions (MIN_NEW_SESSIONS gate satisfied)
        valid_ids = {f"sess_00{i+1}" for i in range(3)}
        for sid in sorted(valid_ids):
            _make_session(sessions_root, sid, mode="code.normal")
        # internal dirs carry FULLY valid content (metadata + 4 rounds, matching
        # mode) — only the dir filter can exclude them, so reverting the wiring
        # in scan_new_sessions makes this test fail (CR-1 mutation discipline)
        internal_ids = {"diagnosis_x1", "__prewarm___session", ".prewarm"}
        for sid in internal_ids:
            _make_session(sessions_root, sid, mode="code.normal")
        # plain-name dir on the prewarm channel — only the metadata channel
        # check in _match_session_mode excludes it (review CR-13572-1/3);
        # legacy shape written by pre-8312fbf562 stage 3 ({channel}_session)
        ch_internal = _make_session(
            sessions_root, "sess_prewarm_ch", mode="code.normal", channel_id="__prewarm__"
        )

        sweeper = Sweeper(
            sessions_dir=str(sessions_root),
            output_dir=str(tmp_path / "memory"),
            mode="code",
        )
        sweeper.init()
        result = sweeper.scan_new_sessions()

        ids = {r["session_id"] for r in result}
        assert ids == valid_ids
        assert not (ids & internal_ids)
        assert ch_internal.name not in ids


# ===========================================================================
# situation_report._scan_sessions — internal dirs + prewarm channel excluded
# ===========================================================================

class TestScanSessionsExcludesInternal:
    @staticmethod
    @pytest.fixture
    def sessions_env(tmp_path, monkeypatch):
        """Point every ``get_agent_sessions_dir`` binding at a tmp root.

        The consumer modules bind the function at import time (``from ... import``),
        so each binding must be patched individually. Everything downstream
        (metadata reader with its cache, history path resolution, history
        existence) then runs its REAL logic against the tmp root.
        """
        sessions_root = tmp_path / "sessions"
        sessions_root.mkdir()

        import jiuwenswarm.agents.harness.common.recommendation.situation_report as situation_report
        import jiuwenswarm.server.runtime.session.session_history as session_history
        import jiuwenswarm.server.runtime.session.session_metadata as session_metadata

        for mod in (situation_report, session_history, session_metadata):
            monkeypatch.setattr(mod, "get_agent_sessions_dir", lambda: sessions_root)
        return sessions_root

    @staticmethod
    def test_internal_dirs_and_prewarm_channel_excluded(sessions_env):
        from jiuwenswarm.agents.harness.common.recommendation.situation_report import (
            _scan_sessions,
        )

        # user sessions that MUST stay visible
        visible_ids = {"filt_user1", "prewarm_notes"}
        _make_session(sessions_env, "filt_user1", mode="agent", channel_id="default")
        # user-created prewarm_ prefix session, plain channel → stays visible
        # (channel-based judgement, not name prefix)
        _make_session(sessions_env, "prewarm_notes", mode="agent", channel_id="default")

        # prewarm channel with a plain dir name → only the metadata filter can
        # exclude it; reverting that wiring makes this test fail (CR-1 discipline)
        _make_session(sessions_env, "filt_prewarm_ch", mode="agent", channel_id="__prewarm__")
        # internal dir names with valid content → only the dir filter excludes them.
        # (``__prewarm___session`` is NOT used here: it is not a valid session id
        # per is_valid_session_id, so the real metadata reader would raise
        # ValueError instead of letting the filter assertion fail cleanly;
        # its coverage lives in the helper tests and the sweeper test, which
        # never validate ids.)
        _make_session(sessions_env, "diagnosis_x2", mode="agent", channel_id="default")
        _make_session(sessions_env, "heartbeat_x", mode="agent", channel_id="default")

        summaries = _scan_sessions()

        ids = {s.session_id for s in summaries}
        assert ids == visible_ids
        assert not (ids & {"filt_prewarm_ch", "diagnosis_x2", "heartbeat_x"})

        # sanity: the surviving summary carries the real metadata fields
        first = next(s for s in summaries if s.session_id == "filt_user1")
        assert first.channel_id == "default"
        assert first.last_message_at > 0
