# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for team evolution monitor helpers."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.common.invocation_context import (
    TRACE_CONTEXT_METADATA_KEY,
    TRACE_HEADER_EXPORTER_METADATA_KEY,
    trace_context_from_dict,
)
from jiuwenswarm.common.invocation_context.model_trace import (
    export_trace_headers_for_name,
)
from jiuwenswarm.common.schema.agent import AgentRequest
from openjiuwen.agent_teams.schema.team import TeamRole

from jiuwenswarm.server.runtime.agent_adapter import evolution_helpers
from jiuwenswarm.server.runtime.agent_adapter import team_helpers
from jiuwenswarm.server.runtime.agent_adapter import team_stall_watchdog
from jiuwenswarm.server.runtime.agent_adapter.round_terminal_arbiter import (
    RoundTerminalArbiter,
)

build_team_request_metadata = team_helpers.build_team_request_metadata


def _broadcast_recorder(events: list[dict], manager=None):
    async def _record(_channel_id, session_id: str, event: dict) -> None:
        events.append(event)
        if (
                manager is not None
                and event.get("event_type") in team_helpers._TEAM_BUILDING_EVENT_TYPES
        ):
            manager.mark_seen_team_events(session_id)

    return _record


async def _noop_broadcast(*_args, **_kwargs) -> None:
    return None


def test_team_event_queue_is_bounded() -> None:
    queue = team_helpers._new_team_event_queue()

    assert queue.maxsize == team_helpers.TEAM_EVENT_QUEUE_MAXSIZE
    assert queue.maxsize > 0


def test_build_team_request_metadata_preserves_request_fields_and_trace() -> None:
    request = AgentRequest(
        session_id="sess-team-metadata",
        request_id="req-team-metadata",
        channel_id="xiaoyi",
        metadata={"xiaoyi_task_id": "root&21&abc&0"},
        params={"mode": "team", "supports_user_interaction": False},
    )

    metadata = build_team_request_metadata(request)

    assert metadata == {
        "xiaoyi_task_id": "root&21&abc&0",
        "mode": "team",
        "supports_user_interaction": False,
        TRACE_HEADER_EXPORTER_METADATA_KEY: "xiaoyi",
        TRACE_CONTEXT_METADATA_KEY: {
            "version": 1,
            "trace_id": "root&21&abc&0",
            "conversation_id": "root",
            "interaction_id": "21",
        },
    }


def test_build_team_request_metadata_names_desktop_exporter_for_desktop_trace() -> None:
    """桌面团队会话：元数据须带 trace + desktop 导出器名，团队边界才能注入 trace 头。

    回归守卫（2026-09-20 实测事故）：导出器名缺位时
    team_manager._apply_trace_context 的 export_trace_headers_for_name 查空名
    注册表项返回 {}，成员模型配置零注入，16 次团队模型调用 15 次丢
    x-hag-trace-id，FINISH consumedPoints 仅 0.01。
    """
    request = AgentRequest(
        session_id="sess-team-desktop",
        request_id="req-team-desktop",
        channel_id="desktop",
        metadata={"interaction_id": "8b9f57fc-1cdb-4625-97bf-9c0bf85e531c"},
        params={"mode": "team"},
    )

    metadata = build_team_request_metadata(request)

    assert metadata[TRACE_HEADER_EXPORTER_METADATA_KEY] == "desktop"
    assert metadata[TRACE_CONTEXT_METADATA_KEY] == {
        "version": 1,
        "trace_id": "sess-team-desktop&8b9f57fc",
        "conversation_id": "sess-team-desktop",
        "interaction_id": "8b9f57fc-1cdb-4625-97bf-9c0bf85e531c",
    }
    # 链路终点校验：团队边界按该导出器名能导出完整三件套头（与计费上报同 trace）
    headers = export_trace_headers_for_name(
        trace_context_from_dict(metadata[TRACE_CONTEXT_METADATA_KEY]),
        metadata[TRACE_HEADER_EXPORTER_METADATA_KEY],
    )
    assert headers == {
        "x-hag-trace-id": "sess-team-desktop&8b9f57fc",
        "x-session-id": "sess-team-desktop",
        "x-interaction-id": "8b9f57fc-1cdb-4625-97bf-9c0bf85e531c",
    }


def test_persist_team_history_event_keeps_human_spawn_details(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers,
        "append_history_record",
        lambda **kwargs: persisted.append(kwargs),
    )

    team_helpers._persist_team_history_event(
        "web",
        "sess_werewolf",
        {
            "event_type": "team.member",
            "event": {
                "type": "team.member.spawned",
                "team_id": "werewolf",
                "member_id": "villager-human",
                "name": "人类玩家",
                "mode": "human",
                "status": "idle",
            },
        },
    )

    assert len(persisted) == 1
    assert persisted[0]["event_type"] == "team.member"
    assert persisted[0]["mode"] == "team"
    assert persisted[0]["extra"] == {
        "session_id": "sess_werewolf",
        "event": {
            "type": "team.member.spawned",
            "team_id": "werewolf",
            "member_id": "villager-human",
            "name": "人类玩家",
            "mode": "human",
            "status": "idle",
        },
    }


def test_persist_team_compression_state_leader_persists_boundary(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """leader 成功压缩帧落盘 boundary + summary 两条记录（mode=team）。"""
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers,
        "append_compact_history_records",
        lambda **kwargs: recorded.append(kwargs),
    )

    team_helpers._persist_team_compression_state(
        "web",
        "sess-team-compact",
        1,
        {
            "status": "completed",
            "compact_summary": "压缩摘要正文",
            "before": {"tokens": 45230},
            "after": {"tokens": 8140},
            "saved": {"percent": 82.0},
            "duration_ms": 3200,
        },
    )

    assert len(recorded) == 1
    call = recorded[0]
    assert call["session_id"] == "sess-team-compact"
    assert call["request_id"] == "1"
    assert call["mode"] == "team"
    assert call["trigger"] == "auto"
    assert call["summary"] == "压缩摘要正文"
    assert call["stats"]["status"] == "completed"
    assert call["stats"]["before"] == {"tokens": 45230}
    assert "member_name" not in call["stats"]


def test_persist_team_compression_state_member_carries_attribution(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成员压缩帧把 member_name 归因写进 compact_metadata（stats）。"""
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers,
        "append_compact_history_records",
        lambda **kwargs: recorded.append(kwargs),
    )

    team_helpers._persist_team_compression_state(
        "web",
        "sess-team-compact",
        2,
        {"status": "completed", "compact_summary": "成员压缩摘要"},
        member_name="teammate-a",
    )

    assert len(recorded) == 1
    assert recorded[0]["stats"]["member_name"] == "teammate-a"


def test_persist_team_compression_state_uses_user_turn_request_id(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """团队 boundary 用当前用户轮 request_id 归轮，round_id 仅留排障。"""
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers,
        "append_compact_history_records",
        lambda **kwargs: recorded.append(kwargs),
    )

    team_helpers._persist_team_compression_state(
        "web",
        "sess-team-compact",
        2,
        {"status": "completed", "compact_summary": "成员压缩摘要"},
        request_id="user-turn-rid",
        member_name="teammate-a",
    )

    assert len(recorded) == 1
    assert recorded[0]["request_id"] == "user-turn-rid"
    assert recorded[0]["stats"]["round_id"] == 2
    assert recorded[0]["stats"]["request_id_source"] == "session_current"
    assert recorded[0]["stats"]["member_name"] == "teammate-a"


def test_persist_team_compression_state_stringifies_round_id_fallback(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """request_id 缺失时 round_id 转字符串落盘，不把 int 混进 history 键。"""
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers,
        "append_compact_history_records",
        lambda **kwargs: recorded.append(kwargs),
    )

    team_helpers._persist_team_compression_state(
        "web",
        "sess-team-compact",
        7,
        {"status": "completed", "compact_summary": "成员压缩摘要"},
        request_id=None,
        request_id_source="round_id_fallback",
    )

    assert len(recorded) == 1
    assert recorded[0]["request_id"] == "7"
    assert recorded[0]["stats"]["round_id"] == 7
    assert recorded[0]["stats"]["request_id_source"] == "round_id_fallback"


def test_log_team_compression_event_summary_chars_uses_compact_summary(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """summary_chars 必须量压缩摘要正文，不能量核心侧状态描述行。"""
    compact_summary = "成员压缩摘要"
    status_summary = "Compressed 10 -> 2 messages, ~45000 -> ~8000 tokens"
    captured: dict[str, Any] = {}

    def _capture(level: int, msg: str, *args: Any) -> None:
        captured["level"] = level
        captured["args"] = args

    monkeypatch.setattr(team_helpers.logger, "log", _capture)
    team_helpers._log_team_compression_event(
        "sess-log",
        2,
        None,
        {
            "status": "completed",
            "summary": status_summary,
            "compact_summary": compact_summary,
        },
    )

    # 格式参数第 13 位（下标 12）是 summary_chars。
    assert captured["args"][12] == len(compact_summary)


def test_resolve_compression_request_id_prefers_session_current(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """长寿命流内优先取 TeamManager 当前用户轮 id，不用流启动缓存。"""

    class _Manager:
        @staticmethod
        def current_request_id(session_id: str) -> str:
            assert session_id == "sess-1"
            return "turn-current"

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel: _Manager())

    assert team_helpers._resolve_compression_request_id(
        "web", "sess-1", fallback="turn-stream-start"
    ) == ("turn-current", "session_current")


def test_resolve_compression_request_id_marks_stream_start_fallback(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取不到会话当前 id 时显式降级到流启动 id，并标注来源。"""

    class _Manager:
        @staticmethod
        def current_request_id(session_id: str) -> None:
            return None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel: _Manager())

    assert team_helpers._resolve_compression_request_id(
        "web", "sess-1", fallback="turn-stream-start"
    ) == ("turn-stream-start", "stream_start_fallback")
    assert team_helpers._resolve_compression_request_id(
        "web", "sess-1", fallback=None
    ) == (None, "round_id_fallback")


def test_should_persist_generic_compaction_skips_team_modes() -> None:
    """团队压缩只由 team_helpers 落盘，通用链路不得再写无归因副本。"""
    from jiuwenswarm.server.runtime.agent_adapter import interface

    for mode in ("team", "code.team", "team.plan", "design.team"):
        assert interface._should_persist_generic_compaction({"mode": mode}) is False
    # team flag 不决定 interface_deep 的团队路由；mode 明确为非团队时仍须由
    # 通用链路落盘，否则两条链路都不写 boundary。
    assert interface._should_persist_generic_compaction(
        {"mode": "agent", "team": True}
    ) is True
    assert interface._should_persist_generic_compaction({"mode": "agent"}) is True
    assert interface._should_persist_generic_compaction({"mode": "code.normal"}) is True


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "skipped", "compact_summary": "有摘要但跳过"},
        {"status": "failed", "compact_summary": "失败摘要", "error": "boom"},
        {"status": "completed", "compact_summary": ""},
        {"status": "completed", "compact_summary": "有摘要", "error": "boom"},
        {"status": "noop"},
    ],
)
def test_persist_team_compression_state_skips_unsuccessful(
        monkeypatch: pytest.MonkeyPatch,
        payload: dict[str, Any],
) -> None:
    """skipped/failed/error/无摘要帧一律不落盘（对齐单 agent 口径）。"""
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers,
        "append_compact_history_records",
        lambda **kwargs: recorded.append(kwargs),
    )

    team_helpers._persist_team_compression_state(
        "web", "sess-team-compact", 3, payload,
    )

    assert recorded == []


class _InactiveTeamRuntimeManagerMixin:
    """Provide the session-scoped runtime state API for inactive test managers."""

    def __init__(self) -> None:
        self._seen_team_events: dict[str, bool] = {}
        self._workflow_completed: dict[str, bool] = {}
        self._stream_round_terminal: dict[str, bool] = {}
        self._degraded_sessions: dict[str, str] = {}
        self._user_turn_epochs: dict[str, int] = {}

    def bump_user_turn_epoch(self, session_id: str) -> int:
        epoch = self._user_turn_epochs.get(session_id, 0) + 1
        self._user_turn_epochs[session_id] = epoch
        return epoch

    def user_turn_epoch(self, session_id: str) -> int:
        return self._user_turn_epochs.get(session_id, 0)

    def mark_session_degraded(self, session_id: str, detail: str = "") -> None:
        self._degraded_sessions[session_id] = detail

    def has_session_degraded(self, session_id: str) -> bool:
        return session_id in self._degraded_sessions

    def session_degraded_detail(self, session_id: str) -> str | None:
        return self._degraded_sessions.get(session_id)

    def clear_session_degraded(self, session_id: str) -> None:
        self._degraded_sessions.pop(session_id, None)

    def mark_stream_round_terminal(self, session_id: str) -> None:
        self._stream_round_terminal[session_id] = True

    def clear_stream_round_terminal(self, session_id: str) -> None:
        self._stream_round_terminal.pop(session_id, None)

    def is_stream_round_terminal(self, session_id: str) -> bool:
        return self._stream_round_terminal.get(session_id, False)

    def mark_seen_team_events(self, session_id: str) -> None:
        self._seen_team_events[session_id] = True

    def has_seen_team_events(self, session_id: str) -> bool:
        return self._seen_team_events.get(session_id, False)

    def reset_seen_team_events(self, session_id: str) -> None:
        self._seen_team_events.pop(session_id, None)

    def mark_workflow_completed(self, session_id: str) -> None:
        self._workflow_completed[session_id] = True

    def is_workflow_completed(self, session_id: str) -> bool:
        return self._workflow_completed.get(session_id, False)

    def reset_workflow_completed(self, session_id: str) -> None:
        self._workflow_completed.pop(session_id, None)

    @staticmethod
    def is_runtime_active(session_id: str) -> bool:
        _ = session_id
        return False

    @staticmethod
    def is_runtime_pending(session_id: str) -> bool:
        _ = session_id
        return False

    @staticmethod
    def is_pause_in_progress(session_id: str) -> bool:
        _ = session_id
        return False

    @staticmethod
    async def wait_pause_finished(session_id: str, timeout_sec: float = 120.0) -> bool:
        _ = session_id, timeout_sec
        return True

    @staticmethod
    def has_waiters(session_id: str) -> bool:
        return False

    @staticmethod
    def get_waiters(session_id: str) -> list[tuple[str, asyncio.Queue]]:
        return []

    @staticmethod
    def add_waiter(session_id: str, request_id: str, queue: asyncio.Queue) -> None:
        pass

    @staticmethod
    def remove_waiter(session_id: str, request_id: str) -> None:
        pass

    @staticmethod
    def broadcast_event(session_id: str, event: dict) -> None:
        pass

    @staticmethod
    def is_session_initialized(session_id: str) -> bool:
        return False

    @staticmethod
    def clear_session_initialized(session_id: str) -> None:
        pass

    @staticmethod
    def setdefault_cron_completion(session_id: str, default: dict) -> dict:
        return default

    @staticmethod
    def pop_cron_completion(session_id: str) -> dict | None:
        return None

    @staticmethod
    def get_cron_completion(session_id: str) -> dict | None:
        return None

    @staticmethod
    def get_team_evolution_watcher(session_id: str) -> asyncio.Task | None:
        return None

    @staticmethod
    def get_team_skill_rail(session_id: str):
        return None

    @staticmethod
    def get_monitor(session_id: str):
        return None

    @staticmethod
    def register_monitor(session_id: str, handler) -> None:
        pass

    @staticmethod
    def get_workflow_handler(session_id: str):
        return None

    @staticmethod
    def pop_workflow_handler(session_id: str):
        return None

    @staticmethod
    def register_workflow_handler(session_id: str, handler) -> None:
        pass

    @staticmethod
    def has_stream_task(session_id: str) -> bool:
        return False

    @staticmethod
    def commit_runtime_ready(session_id: str, team_name: str) -> None:
        pass

    @staticmethod
    async def attach_distributed_hooks_for_runner_runtime(session_id: str, *args, **kwargs) -> None:
        pass

    @staticmethod
    def register_team_evolution_watcher(session_id: str, task) -> None:
        pass

    @staticmethod
    def pop_team_evolution_watcher(session_id: str):
        return None

    @staticmethod
    def pop_stream_task(session_id: str) -> asyncio.Task | None:
        return None


class _FakeTransport:
    pushes: list[dict] = []

    def __init__(self):
        self.pushes = self.__class__.pushes

    async def send_push(self, payload: dict) -> None:
        self.pushes.append(payload)


class _FakeRail:
    def __init__(self, batches: list[list[object]], *, pending_first: bool = True):
        self._batches = list(batches)
        self._pending_first = pending_first
        self._drain_calls = 0
        self.drain_waits: list[bool] = []
        self.signal_trigger = True
        self.review_trigger = False

    async def drain_pending_approval_events(self, wait: bool = False, timeout: float | None = None):
        self._drain_calls += 1
        self.drain_waits.append(wait)
        if self._batches:
            return self._batches.pop(0)
        return []


class _FakeProgressOnlyRail(_FakeRail):
    def __init__(self):
        super().__init__(
            [
                [
                    SimpleNamespace(
                        type="llm_reasoning",
                        payload={
                            "request_id": "team_skill_evolve_timeout",
                            "content": "[Team Skill Evolution] progress",
                        },
                    )
                ],
            ],
            pending_first=False,
        )
        self.cleanup_calls = 0

    async def cleanup_background_tasks(self) -> None:
        self.cleanup_calls += 1


class _TeamHelpersTestApi:
    @staticmethod
    async def watch_team_evolution_and_push(
            channel_id: str | None,
            session_id: str,
            rail: object,
    ) -> None:
        watcher = getattr(team_helpers, "_watch_team_evolution_and_push")
        await watcher(channel_id, session_id, rail)

    @staticmethod
    def ensure_team_evolution_watcher(
            channel_id: str | None,
            session_id: str,
            *,
            source: str = "unknown",
    ) -> None:
        ensure_watcher = getattr(team_helpers, "ensure_team_evolution_watcher")
        ensure_watcher(channel_id, session_id, source=source)

    @staticmethod
    async def handle_team_slash_command(
            channel_id: str | None,
            session_id: str,
            query: str,
            **kwargs,
    ) -> dict[str, object] | None:
        handler = getattr(team_helpers, "_handle_team_slash_command")
        return await handler(channel_id, session_id, query, **kwargs)

    @staticmethod
    async def consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            **kwargs,
    ) -> None:
        consumer = getattr(team_helpers, "_consume_stream_with_query")
        kwargs.setdefault("round_id", 1)
        await consumer(channel_id, session_id, spec, query, **kwargs)

    @staticmethod
    async def consume_monitor_events(
            channel_id: str | None,
            session_id: str,
            monitor_handler: object,
    ) -> None:
        consumer = getattr(team_helpers, "_consume_monitor_events")
        await consumer(channel_id, session_id, monitor_handler)

    @staticmethod
    def extract_query_directives(query: str) -> tuple[str, bool, bool]:
        fn = getattr(team_helpers, "_extract_query_directives")
        return fn(query)

    @staticmethod
    async def consume_workflow_events(
            channel_id: str | None,
            session_id: str,
            workflow_handler: object,
    ) -> None:
        consumer = getattr(team_helpers, "_consume_workflow_events")
        await consumer(channel_id, session_id, workflow_handler)

    @staticmethod
    def seed_cron_team_waiter(
            waiter_key: tuple[str, str],
            request_id: str,
    ) -> None:
        """Seed a cron waiter on the shared _CronFakeManager.

        waiter_key is (channel_id, session_id); the waiter is registered by
        session_id (matching production TeamManager.get_waiters).
        """
        _channel_id, session_id = waiter_key
        _CronFakeManager._waiters[session_id] = [(request_id, asyncio.Queue())]
        _CronFakeManager._completion.clear()

    @staticmethod
    def try_finish_cron_team_stream(
            channel_id: str | None,
            session_id: str,
            event: dict[str, object],
    ) -> None:
        fn = getattr(team_helpers, "_try_finish_cron_team_stream")
        fn(channel_id, session_id, event)

    @staticmethod
    def clear_cron_team_waiter(waiter_key: tuple[str, str]) -> None:
        _channel_id, session_id = waiter_key
        _CronFakeManager._waiters.pop(session_id, None)
        _CronFakeManager._completion.pop(session_id, None)


class _CronFakeManager(_InactiveTeamRuntimeManagerMixin):
    """Fake TeamManager with waiter + completion state for cron team stream tests."""

    _waiters: dict[str, list[tuple[str, asyncio.Queue]]] = {}
    _completion: dict[str, dict] = {}
    _stream_tasks: dict[str, asyncio.Task] = {}

    @classmethod
    def reset(cls) -> None:
        cls._waiters.clear()
        cls._completion.clear()
        cls._stream_tasks.clear()

    @classmethod
    def get_waiters(cls, session_id: str) -> list[tuple[str, asyncio.Queue]]:
        return cls._waiters.get(session_id, [])

    @classmethod
    def setdefault_cron_completion(cls, session_id: str, default: dict) -> dict:
        return cls._completion.setdefault(session_id, default)

    @classmethod
    def pop_cron_completion(cls, session_id: str) -> dict | None:
        return cls._completion.pop(session_id, None)

    @classmethod
    def get_cron_completion(cls, session_id: str) -> dict | None:
        return cls._completion.get(session_id)

    @classmethod
    def pop_stream_task(cls, session_id: str) -> asyncio.Task | None:
        return cls._stream_tasks.pop(session_id, None)


def _write_team_skill(tmp_path, name: str, *, records: list[dict] | None = None) -> str:
    skills_dir = tmp_path / "team-workspace" / "skills"
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True)
    skill_dir.joinpath("SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        "kind: swarm-skill\n"
        "---\n"
        f"# {name}\n",
        encoding="utf-8",
    )
    skill_dir.joinpath("evolutions.json").write_text(
        json.dumps(
            {
                "skill_id": name,
                "version": "1.0.0",
                "updated_at": "2026-06-11T00:00:00Z",
                "entries": records or [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return str(skills_dir)


def _write_regular_skill(tmp_path, name: str, *, records: list[dict] | None = None) -> str:
    skills_dir = tmp_path / "team-workspace" / "skills"
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True)
    skill_dir.joinpath("SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    skill_dir.joinpath("evolutions.json").write_text(
        json.dumps(
            {
                "skill_id": name,
                "version": "1.0.0",
                "updated_at": "2026-06-11T00:00:00Z",
                "entries": records or [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return str(skills_dir)


def _evolution_record(content: str, *, score: float = 1.0) -> dict:
    return {
        "id": "ev_test",
        "source": "user_correction",
        "timestamp": "2026-06-11T00:00:00Z",
        "context": "test",
        "change": {
            "section": "Instructions",
            "action": "append",
            "content": content,
            "target": "body",
        },
        "applied": False,
        "score": score,
        "usage_stats": {
            "times_presented": 0,
            "times_used": 0,
            "times_positive": 0,
            "times_negative": 0,
        },
        "summary": content,
    }


@pytest.mark.anyio
async def test_team_evolution_monitor_pushes_status_with_real_request_id(monkeypatch):
    _FakeTransport.pushes = []
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_req1", "questions": [{"header": "x"}]},
    )
    reasoning_event = SimpleNamespace(
        type="llm_reasoning",
        payload={"content": "[Team Skill Evolution] started"},
    )
    rail = _FakeRail([[reasoning_event, approval_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda evt: {"event_type": "chat.reasoning", "content": evt.payload.get("content", "")},
    )

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-1", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    event_types = [push["payload"]["event_type"] for push in _FakeTransport.pushes]
    assert event_types == [
        "chat.evolution_status",
        "chat.ask_user_question",
        "chat.evolution_status",
    ]
    assert _FakeTransport.pushes[0]["request_id"] == "team_skill_evolve_req1"
    assert _FakeTransport.pushes[0]["payload"]["request_id"] == "team_skill_evolve_req1"
    assert _FakeTransport.pushes[2]["payload"]["status"] == "end"
    assert _FakeTransport.pushes[2]["payload"]["stage"] == "approval_required"
    assert rail.drain_waits
    assert set(rail.drain_waits) == {False}


@pytest.mark.anyio
async def test_team_evolution_monitor_waits_for_real_request_id(monkeypatch):
    _FakeTransport.pushes = []
    reasoning_event = SimpleNamespace(
        type="llm_reasoning",
        payload={"content": "[Team Skill Evolution] started"},
    )
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_real", "questions": [{"header": "x"}]},
    )
    rail = _FakeRail([[reasoning_event], [approval_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda evt: {"event_type": "chat.reasoning", "content": evt.payload.get("content", "")},
    )

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-1", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert [push["request_id"] for push in status_pushes] == [
        "team_skill_evolve_real",
        "team_skill_evolve_real",
    ]


@pytest.mark.anyio
async def test_team_evolution_monitor_starts_cycle_for_started_progress_without_request_id(
        monkeypatch,
):
    _FakeTransport.pushes = []
    progress_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {"event_kind": "progress", "stage": "started"},
            "content": "[Team Skill Evolution] started",
        },
    )
    outcome_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {"event_kind": "outcome", "status": "failed"},
            "content": "failed before approval",
        },
    )
    rail = _FakeRail([[progress_event], [outcome_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-progress", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert status_pushes == []


@pytest.mark.anyio
async def test_team_evolution_monitor_maps_sdk_progress_stages(monkeypatch):
    _FakeTransport.pushes = []
    detecting_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "detecting_signals",
                "request_id": "team_skill_evolve_stages",
            },
            "request_id": "team_skill_evolve_stages",
            "content": "[Team Skill Evolution] detecting",
        },
    )
    generating_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "generating_updates",
                "request_id": "team_skill_evolve_stages",
            },
            "request_id": "team_skill_evolve_stages",
            "content": "[Team Skill Evolution] generating",
        },
    )
    outcome_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {"event_kind": "outcome", "status": "completed"},
            "request_id": "team_skill_evolve_stages",
            "content": "done",
        },
    )
    rail = _FakeRail([[detecting_event], [generating_event], [outcome_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-stages", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == [
        "start",
        "end",
    ]
    assert [push["payload"]["stage"] for push in status_pushes] == [
        "generating",
        "completed",
    ]
    assert {push["request_id"] for push in status_pushes} == {"team_skill_evolve_stages"}


@pytest.mark.anyio
async def test_team_evolution_monitor_uses_meta_request_id_and_ends_on_cancelled(monkeypatch):
    _FakeTransport.pushes = []
    detecting_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "detecting_signals",
                "request_id": "team_skill_evolve_meta",
            },
            "content": "[Team Skill Evolution] detecting",
        },
    )
    generating_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "generating_updates",
                "request_id": "team_skill_evolve_meta",
            },
            "content": "[Team Skill Evolution] generating",
        },
    )
    cancelled_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "cancelled",
                "request_id": "team_skill_evolve_meta",
            },
            "content": "no actionable evolution signals detected",
        },
    )
    rail = _FakeRail(
        [[detecting_event], [generating_event], [cancelled_event]],
        pending_first=False,
    )

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-meta", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == [
        "start",
        "end",
    ]
    assert [push["payload"]["stage"] for push in status_pushes] == [
        "generating",
        "hidden",
    ]
    assert {push["request_id"] for push in status_pushes} == {"team_skill_evolve_meta"}


@pytest.mark.anyio
async def test_team_evolution_monitor_filters_progress_by_request_id(monkeypatch):
    _FakeTransport.pushes = []
    request_a_detecting = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "detecting_signals",
                "request_id": "team_skill_evolve_a",
            },
            "content": "[Team Skill Evolution] detecting A",
        },
    )
    request_b_generating = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "generating_updates",
                "request_id": "team_skill_evolve_b",
            },
            "content": "[Team Skill Evolution] generating B",
        },
    )
    request_a_generating = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "generating_updates",
                "request_id": "team_skill_evolve_a",
            },
            "content": "[Team Skill Evolution] generating A",
        },
    )
    request_a_completed = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {
                "event_kind": "progress",
                "stage": "completed",
                "request_id": "team_skill_evolve_a",
            },
            "content": "done A",
        },
    )
    rail = _FakeRail(
        [[request_a_detecting], [request_a_generating, request_b_generating], [request_a_completed]],
        pending_first=False,
    )

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-filter", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [(push["request_id"], push["payload"]["status"], push["payload"]["stage"]) for push in status_pushes] == [
        ("team_skill_evolve_a", "start", "generating"),
        ("team_skill_evolve_a", "end", "completed"),
    ]
    assert all("generating B" not in push["payload"].get("message", "") for push in status_pushes)


@pytest.mark.anyio
async def test_team_evolution_monitor_uses_delivery_context_metadata(monkeypatch):
    _FakeTransport.pushes = []
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_meta", "questions": [{"header": "x"}]},
    )
    rail = _FakeRail([[approval_event]], pending_first=False)
    recorded_calls: list[dict] = []

    def _fake_build_server_push_message(**kwargs):
        recorded_calls.append(dict(kwargs))
        message = dict(kwargs)
        message["channel_id"] = kwargs["fallback_channel_id"]
        message["metadata"] = {"route": "from-delivery-context"}
        return message

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(
        team_helpers,
        "build_server_push_message",
        _fake_build_server_push_message,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-meta", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert recorded_calls
    assert all(call["session_id"] == "sess-meta" for call in recorded_calls)
    assert all(call["fallback_channel_id"] == "web" for call in recorded_calls)
    assert _FakeTransport.pushes
    assert all(push["metadata"] == {"route": "from-delivery-context"} for push in _FakeTransport.pushes)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "expected_stage"),
    [
        ("completed", "completed"),
        ("failed", "hidden"),
        ("timed_out", "hidden"),
    ],
)
async def test_team_evolution_monitor_reads_terminal_outcome_from_host_events(
        monkeypatch,
        status: str,
        expected_stage: str,
):
    _FakeTransport.pushes = []
    outcome_event = SimpleNamespace(
        type="chat.evolution_status",
        payload={
            "_evolution_meta": {"event_kind": "outcome", "status": status},
            "request_id": "team_skill_evolve_outcome",
            "content": status,
        },
    )
    rail = _FakeRail([[outcome_event]], pending_first=True)

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-outcome", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert {push["request_id"] for push in status_pushes} == {"team_skill_evolve_outcome"}
    assert status_pushes[-1]["payload"]["stage"] == expected_stage
    assert status_pushes[-1]["payload"]["message"] == status


@pytest.mark.anyio
async def test_team_evolution_monitor_maps_noop_progress_to_no_evolution_generated(
        monkeypatch,
):
    _FakeTransport.pushes = []
    progress_event = SimpleNamespace(
        type="llm_reasoning",
        payload={
            "_evolution_meta": {"event_kind": "progress", "stage": "completed"},
            "content": "No evolution signals detected",
        },
    )
    rail = _FakeRail([[progress_event]], pending_first=False)

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-noop", rail)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert status_pushes[-1]["payload"]["stage"] == "no_evolution_no_signal"


@pytest.mark.anyio
async def test_team_evolution_monitor_uses_approval_request_id_without_provisional_start(monkeypatch):
    _FakeTransport.pushes = []
    approval_event = SimpleNamespace(
        type="chat.ask_user_question",
        payload={"request_id": "team_skill_evolve_real", "questions": [{"header": "x"}]},
    )

    class _PendingThenApprovalRail:
        def __init__(self):
            self._drain_calls = 0
            self.signal_trigger = True
            self.review_trigger = False

        async def drain_pending_approval_events(self, wait: bool = False, timeout: float | None = None):
            assert wait is False
            self._drain_calls += 1
            if self._drain_calls == 1:
                return [approval_event]
            return []

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", lambda evt: None)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push(
            "web",
            "sess-rebind",
            _PendingThenApprovalRail(),
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    status_starts = []
    approval_pushes = []
    for push in _FakeTransport.pushes:
        event_type = push["payload"]["event_type"]
        if event_type == "chat.ask_user_question":
            approval_pushes.append(push)
        if (
                event_type == "chat.evolution_status"
                and push["payload"]["status"] == "start"
        ):
            status_starts.append(push)
    assert len(status_starts) == 1
    assert status_starts[0]["request_id"] == "team_skill_evolve_real"
    assert approval_pushes[0]["request_id"] == "team_skill_evolve_real"
    assert approval_pushes[0]["payload"]["request_id"] == "team_skill_evolve_real"


@pytest.mark.anyio
async def test_team_evolution_monitor_keeps_idle_listener_after_timeout(monkeypatch):
    _FakeTransport.pushes = []
    rail = _FakeRail([], pending_first=True)

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_IDLE_SLEEP_SEC", 0.001)
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_EVENT_TIMEOUT_SEC", 0.01)

    task = asyncio.create_task(
        _TeamHelpersTestApi.watch_team_evolution_and_push(
            "web",
            "sess-idle",
            rail,
        )
    )
    await asyncio.sleep(0.03)

    assert task.done() is False
    assert _FakeTransport.pushes == []
    assert rail.drain_waits
    assert set(rail.drain_waits) == {False}

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.anyio
async def test_team_evolution_monitor_times_out_after_idle_progress(monkeypatch):
    _FakeTransport.pushes = []
    rail = _FakeProgressOnlyRail()

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_IDLE_SLEEP_SEC", 0.001)
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_EVENT_TIMEOUT_SEC", 0.01)

    await _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-timeout", rail)

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert status_pushes[0]["request_id"] == "team_skill_evolve_timeout"
    assert status_pushes[-1]["payload"]["stage"] == "hidden"
    assert "timed out" in status_pushes[-1]["payload"]["message"]
    assert rail.cleanup_calls == 1


@pytest.mark.anyio
async def test_team_evolution_monitor_uses_sdk_timeout_before_legacy_fallback(monkeypatch):
    class _SdkTimeoutProgressRail(_FakeProgressOnlyRail):
        @property
        def evolution_total_timeout_secs(self) -> float:
            return 0.01

    _FakeTransport.pushes = []
    rail = _SdkTimeoutProgressRail()

    monkeypatch.setattr(
        "jiuwenswarm.server.gateway_push.WebSocketGatewayPushTransport",
        _FakeTransport,
    )
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_IDLE_SLEEP_SEC", 0.001)
    monkeypatch.setattr(team_helpers, "TEAM_EVOLUTION_EVENT_TIMEOUT_SEC", 100.0)
    monkeypatch.setattr(evolution_helpers, "TEAM_EVOLUTION_EVENT_TIMEOUT_GRACE_SEC", 0.001)

    await asyncio.wait_for(
        _TeamHelpersTestApi.watch_team_evolution_and_push("web", "sess-sdk-timeout", rail),
        timeout=0.2,
    )

    status_pushes = [
        push for push in _FakeTransport.pushes
        if push["payload"]["event_type"] == "chat.evolution_status"
    ]
    assert [push["payload"]["status"] for push in status_pushes] == ["start", "end"]
    assert status_pushes[-1]["payload"]["stage"] == "hidden"
    assert rail.cleanup_calls == 1


@pytest.mark.anyio
async def test_ensure_team_evolution_watcher_starts_without_reasoning_gate(monkeypatch):
    registered: dict[str, asyncio.Task] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_team_evolution_watcher(session_id: str):
            return None

        @staticmethod
        def get_team_skill_rail(session_id: str):
            return SimpleNamespace(signal_trigger=True, review_trigger=False)

        @staticmethod
        def register_team_evolution_watcher(
                session_id: str,
                task: asyncio.Task,
        ) -> None:
            registered[session_id] = task

        @staticmethod
        def pop_team_evolution_watcher(session_id: str):
            return registered.pop(session_id, None)

    async def _fake_watch(channel_id, session_id, rail):
        await asyncio.sleep(3600)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_watch_team_evolution_and_push", _fake_watch)

    _TeamHelpersTestApi.ensure_team_evolution_watcher("web", "sess-2")

    watcher = registered["sess-2"]
    assert isinstance(watcher, asyncio.Task)
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher


@pytest.mark.anyio
async def test_ensure_team_evolution_watcher_defers_when_rail_missing(monkeypatch):
    deferred: list[str] = []

    class _FakeManager:
        @staticmethod
        def get_team_evolution_watcher(session_id: str):
            return None

        @staticmethod
        def get_team_skill_rail(session_id: str):
            return None

        @staticmethod
        def mark_team_evolution_watcher_deferred(session_id: str) -> None:
            deferred.append(session_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    _TeamHelpersTestApi.ensure_team_evolution_watcher("web", "sess-missing", source="runtime_ready")

    assert deferred == ["sess-missing"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("review_trigger", "should_start"),
    [(False, False), (True, True)],
)
async def test_ensure_team_evolution_watcher_respects_review_trigger(
        monkeypatch,
        review_trigger: bool,
        should_start: bool,
):
    registered: dict[str, asyncio.Task] = {}

    class _Rail:
        pass

    _Rail.signal_trigger = False
    _Rail.review_trigger = review_trigger

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_team_evolution_watcher(session_id: str):
            return None

        @staticmethod
        def get_team_skill_rail(session_id: str):
            return _Rail()

        @staticmethod
        def register_team_evolution_watcher(
                session_id: str,
                task: asyncio.Task,
        ) -> None:
            registered[session_id] = task

        @staticmethod
        def pop_team_evolution_watcher(session_id: str):
            return registered.pop(session_id, None)

    async def _fake_watch(channel_id, session_id, rail):
        await asyncio.sleep(3600)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_watch_team_evolution_and_push", _fake_watch)

    _TeamHelpersTestApi.ensure_team_evolution_watcher("web", "sess-1")

    if not should_start:
        assert registered == {}
        return

    watcher = registered["sess-1"]
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher


@pytest.mark.anyio
async def test_consume_stream_with_query_launches_watcher_after_runtime_ready(monkeypatch):
    calls: list[str] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            calls.append(f"commit:{session_id}:{team_name}")

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(**kwargs) -> None:
            calls.append(
                f"hooks:{kwargs['session_id']}:{kwargs['team_name']}:{kwargs['channel_id']}"
            )

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            calls.append(f"clear:{session_id}")

        @staticmethod
        def clear_active_runtime(session_id: str) -> None:
            calls.append(f"clear_active:{session_id}")

        @staticmethod
        def pop_stream_task(session_id: str):
            calls.append(f"pop:{session_id}")
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            calls.append(f"register_workflow_handler:{session_id}")

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(kind="ready")

    monkeypatch.setattr(
        team_helpers.Runner,
        "run_agent_team_streaming",
        _fake_stream,
    )
    monkeypatch.setattr(
        team_helpers,
        "parse_stream_chunk",
        lambda chunk: {
            "event_type": "team.runtime_ready",
            "team_name": "ready-team",
            "activation_kind": "resume",
        },
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "sync_team_identity_metadata",
        lambda **kwargs: calls.append(f"sync:{kwargs['session_id']}:{kwargs['ready_team_name']}"),
    )

    async def _fake_monitor(
            channel_id: str | None,
            session_id: str,
            team_name: str,
            hide_dm: bool = False,
            enable_swarmflow: bool = False,
    ) -> None:
        calls.append(f"monitor:{session_id}:{team_name}")

    monkeypatch.setattr(team_helpers, "ensure_monitor_handlers_for_active_runtime", _fake_monitor)
    monkeypatch.setattr(
        team_helpers,
        "ensure_team_evolution_watcher",
        lambda channel_id, session_id, *, source="unknown": calls.append(
            f"watcher:{session_id}:{source}"
        ),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-runtime",
        SimpleNamespace(team_name="spec-team"),
        "hello",
    )

    assert calls[:5] == [
        "sync:sess-runtime:ready-team",
        "commit:sess-runtime:ready-team",
        "hooks:sess-runtime:ready-team:web",
        "monitor:sess-runtime:ready-team",
        "watcher:sess-runtime:runtime_ready",
    ]
    assert calls[-3:] == [
        "clear:sess-runtime",
        "clear_active:sess-runtime",
        "pop:sess-runtime",
    ]


def test_sync_team_identity_metadata_persists_ready_team_for_any_activation(monkeypatch):
    updates: list[dict[str, object]] = []

    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: updates.append(kwargs))

    team_helpers.sync_team_identity_metadata(
        channel_id="web",
        session_id="sess-runtime",
        mode="team",
        ready_team_name="ready-team",
        activation_kind="resume",
    )

    assert updates == [
        {
            "session_id": "sess-runtime",
            "channel_id": "web",
            "mode": "team",
            "team_name": "ready-team",
        }
    ]


def test_sync_team_identity_metadata_keeps_existing_conflicting_team(monkeypatch):
    updates: list[dict[str, object]] = []

    monkeypatch.setattr(
        team_helpers,
        "get_session_metadata",
        lambda session_id: {"team_name": "existing-team"},
    )
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: updates.append(kwargs))

    team_helpers.sync_team_identity_metadata(
        channel_id="web",
        session_id="sess-runtime",
        mode="team",
        ready_team_name="ready-team",
        activation_kind="resume",
    )

    assert updates == []


@pytest.mark.anyio
async def test_consume_monitor_events_only_broadcasts_monitor_events(monkeypatch):
    broadcasted: list[dict[str, object]] = []
    event = {"event_type": "team.task", "event": {"type": "team.task.completed", "task_id": "task-1"}}

    class _FakeMonitorEventHandler:
        def __init__(self, events: list[dict[str, object]]):
            self._events = list(events)

        async def events(self):
            for item in self._events:
                yield item

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))

    monitor_handler = _FakeMonitorEventHandler([event])
    await _TeamHelpersTestApi.consume_monitor_events("web", "sess-monitor", monitor_handler)

    assert broadcasted == [event]


@pytest.mark.anyio
async def test_handle_team_slash_command_returns_team_evolve_list_summary(tmp_path):
    skills_dir = _write_team_skill(
        tmp_path,
        "demo-skill",
        records=[_evolution_record("Improve retry flow\nSecond line", score=0.88)],
    )

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-list",
        "/evolve_list demo-skill",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "answer"
    assert 'Skill "demo-skill"' in result["output"]
    assert "Improve retry flow" in result["output"]


@pytest.mark.anyio
async def test_handle_team_slash_command_allows_evolve_rollback(monkeypatch, tmp_path):
    skills_dir = _write_team_skill(tmp_path, "demo-skill")

    async def _fake_handler(query: str, context: object) -> dict[str, object]:
        assert query == "/evolve_rollback demo-skill latest"
        assert getattr(context, "mode") == "team"
        assert getattr(context, "skills_dir") == skills_dir
        return {"output": "team rollback handled", "result_type": "answer"}

    monkeypatch.setattr(team_helpers, "handle_evolution_slash_command", _fake_handler)

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-rollback",
        "/evolve_rollback demo-skill latest",
        skills_dir=skills_dir,
    )

    assert result == {"output": "team rollback handled", "result_type": "answer"}


@pytest.mark.anyio
async def test_process_team_message_stream_handles_team_evolve_list(monkeypatch, tmp_path):
    _write_team_skill(
        tmp_path,
        "demo-skill",
        records=[_evolution_record("First summary line")],
    )
    captured_spec: list[object] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            spec = SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )
            captured_spec.append(spec)
            return spec

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = SimpleNamespace(
        session_id="sess-team-stream",
        request_id="req-team-stream",
        channel_id="web",
        metadata=None,
    )
    inputs = {"query": "/evolve_list demo-skill"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    assert len(chunks) == 3
    assert chunks[0].payload is not None
    assert chunks[0].payload["event_type"] == "chat.final"
    assert 'Skill "demo-skill"' in chunks[0].payload["content"]
    assert chunks[1].payload == {
        "event_type": "chat.processing_status",
        "session_id": "sess-team-stream",
        "is_processing": False,
        "is_complete": True,
    }
    assert chunks[1].is_complete is False
    assert chunks[2].is_complete is True
    assert captured_spec


@pytest.mark.anyio
async def test_process_team_message_stream_emits_deferred_marker_for_followup(monkeypatch):
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str, dict[str, Any] | None]] = []

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-followup"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: str, *, request_metadata=None):
            cls.interact_calls.append((session_id, query, request_metadata))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = AgentRequest(
        session_id="sess-team-followup",
        request_id="req-team-followup",
        channel_id="web",
        metadata={"xiaoyi_task_id": "root&19&abc&0"},
        params={"mode": "team"},
    )
    inputs = {"query": "$human-reporter claim task"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    assert _FakeManager.interact_calls == [
        (
            "sess-team-followup",
            "$human-reporter claim task",
            {
                "xiaoyi_task_id": "root&19&abc&0",
                "mode": "team",
                "supports_user_interaction": True,
                TRACE_HEADER_EXPORTER_METADATA_KEY: "xiaoyi",
                TRACE_CONTEXT_METADATA_KEY: {
                    "version": 1,
                    "trace_id": "root&19&abc&0",
                    "conversation_id": "root",
                    "interaction_id": "19",
                },
            },
        ),
    ]
    # follow-up short stream emits chat.processing_status_deferred
    # to tell the Gateway not to auto-emit is_processing=False, preventing
    # "finished -> wait -> running again" flashing. See
    # team_helpers.process_team_message_stream.
    # 2026-10-08 起不再自发 is_complete 终帧（外层 facade/interface.py 消费循环
    # 结尾对每条流统一补唯一终止帧）——双终止帧会让桌面端 deferred 守卫一次性
    # 消费后被第二帧穿透误判回合完成（HITL 续跑计费提前收口事故）。
    assert len(chunks) == 1
    assert chunks[0].payload == {
        "event_type": "chat.processing_status_deferred",
        "session_id": "sess-team-followup",
    }
    assert chunks[0].is_complete is False


@pytest.mark.anyio
async def test_interact_rejected_while_pause_in_progress(monkeypatch):
    """pause 执行期间 interact 必须在投递 Runner 前拒绝。

    pause 窗口内旧 stream/waiter 注定被拆除，此时受理的 follow-up 按单 waiter
    契约只回 deferred，pause 收尾后事件流所有权归零、永久失联。拒绝发生在
    Runner.interact_agent_team 之前——消息未投递，上层才能安全重分类。
    """
    from unittest.mock import AsyncMock

    from jiuwenswarm.agents.harness.team import team_manager as tm_mod
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    tm = TeamManager()
    tm._pause_in_progress.add("sess-pause-race")
    runner_interact = AsyncMock(return_value=True)
    monkeypatch.setattr(tm_mod.Runner, "interact_agent_team", runner_interact)

    ok, reason = await tm.interact("sess-pause-race", "补充信息")

    assert ok is False and reason == "pause_in_progress"
    runner_interact.assert_not_called()


def test_pause_in_progress_is_followup_boundary_reason():
    """pause_in_progress 登记为 follow-up 投递边界原因，
    使既有重分类管线（重试窗→first_request_ready→首请求恢复）接管。"""
    assert team_helpers._is_followup_delivery_boundary_reason("pause_in_progress")
    assert "pause_in_progress" in team_helpers._INTERACT_REASON_ERROR_MAP


@pytest.mark.anyio
async def test_process_team_message_stream_waits_for_pause_before_classification(monkeypatch):
    """pause 执行中到达的追问先等 pause 收尾再分类——

    等待期间零产出、零投递；pause 完成（旧 stream/waiter/initialized 已清）后
    重读标记按首请求处理。这钉住受理-接管所有权不变量：不再出现「旧资源尚在
    误判 follow-up → deferred 受理 → pause 拆旧资源 → 永久失联」。
    """
    pause_gate = asyncio.Event()
    state = {"pause_done": False}
    preparation_calls: list[dict] = []

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        def __init__(self) -> None:
            super().__init__()
            self.interact_calls: list = []

        def is_pause_in_progress(self, session_id: str) -> bool:
            return not state["pause_done"]

        async def wait_pause_finished(self, session_id: str, timeout_sec: float = 120.0) -> bool:
            await pause_gate.wait()
            return True

        def has_stream_task(self, session_id: str) -> bool:
            return not state["pause_done"]

        async def interact(self, session_id: str, query, *, request_metadata=None):
            self.interact_calls.append((session_id, query))
            return True, None

    manager = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    async def _fake_preparation(**kwargs):
        preparation_calls.append(kwargs)
        return team_helpers._FirstTeamRequestPreparation(
            recovered_runtime=False,
            query=kwargs["query"],
            hide_dm=False,
            debug=False,
            error_chunks=[
                team_helpers.AgentResponseChunk(
                    request_id=kwargs["request_id"],
                    channel_id=kwargs["channel_id"],
                    payload={"event_type": "chat.error", "error": "test-stop"},
                    is_complete=True,
                )
            ],
        )

    monkeypatch.setattr(team_helpers, "_prepare_first_team_request", _fake_preparation)

    request = AgentRequest(
        session_id="sess-pause-race",
        request_id="req-pause-race",
        channel_id="web",
        metadata={},
        params={"mode": "team"},
    )

    chunks = []

    async def _drive():
        async for chunk in team_helpers.process_team_message_stream(
                request, {"query": "补充信息"}, object(),
        ):
            chunks.append(chunk)

    driver = asyncio.create_task(_drive())
    await asyncio.sleep(0.05)
    # pause 等待期间：零产出、零投递（不得 deferred 后失联）
    assert chunks == []
    assert manager.interact_calls == []

    # 模拟 pause 收尾：旧资源已清，完成事件置位
    state["pause_done"] = True
    pause_gate.set()
    await asyncio.wait_for(driver, timeout=2)

    # 追问按首请求重新分类（进入 preparation），全程未走 follow-up 通道
    assert len(preparation_calls) == 1
    assert manager.interact_calls == []
    assert all(
        not (isinstance(c.payload, dict)
             and c.payload.get("event_type") == "chat.processing_status_deferred")
        for c in chunks
    ), "pause 中追问不得回 deferred"
    assert chunks and chunks[0].payload.get("error") == "test-stop"


@pytest.mark.anyio
async def test_process_team_message_stream_pause_wait_timeout_rejects(monkeypatch):
    """超时路径：pause 等待超时回诚实可重试错误——
    消息未投递，不得只发 deferred 后静默失联。

    帧形态钉死：终帧即错误帧（单个 is_complete=True 的 chat.error）。
    旧形态「非终态 chat.error + payload=None 空终帧」被 gateway_normalize 转成
    e2a.complete succeeded，前端把从未投递的被拒消息记成「已完成」。"""

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        def __init__(self) -> None:
            super().__init__()
            self.interact_calls: list = []

        @staticmethod
        def is_pause_in_progress(session_id: str) -> bool:
            return True

        @staticmethod
        async def wait_pause_finished(session_id: str, timeout_sec: float = 120.0) -> bool:
            return False

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

        async def interact(self, session_id: str, query, *, request_metadata=None):
            self.interact_calls.append((session_id, query))
            return True, None

    manager = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    request = AgentRequest(
        session_id="sess-pause-timeout",
        request_id="req-pause-timeout",
        channel_id="web",
        metadata={},
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request, {"query": "补充信息"}, object(),
    ):
        chunks.append(chunk)

    assert len(chunks) == 1
    assert chunks[0].payload["event_type"] == "chat.error"
    assert "pausing" in chunks[0].payload["error"]
    assert chunks[0].is_complete is True, "终帧即错误帧：空终帧会被转成 succeeded 误记已完成"
    assert manager.interact_calls == [], "等待超时拒绝的消息不得投递"


@pytest.mark.anyio
async def test_start_team_stream_round_refreshes_active_team_trace(monkeypatch):
    """每轮起跑前刷新在跑团队的计费 trace（2026-10-08 专家团「扣点为 0」修复）。

    桌面团队会话每个用户轮次都按新流首请求起跑（RESUME_FROM_PAUSE 复用池中
    暂停的运行时），运行团队的模型池 trace 头仍是首轮装配值——不刷新则次轮起
    模型调用 x-hag-trace-id 冻结在首轮，云端按 trace 归集后后续轮 FINISH
    consumedPoints=0。这里钉死接线：_start_team_stream_round 必须在流任务
    起跑前以本轮 request_metadata 调 refresh_active_team_trace_for_round。
    """
    calls: dict[str, Any] = {}
    trace_metadata = {
        TRACE_CONTEXT_METADATA_KEY: {
            "version": 1,
            "trace_id": "sess-refresh&r2abcd12",
            "conversation_id": "sess-refresh",
            "interaction_id": "r2abcd12",
        }
    }

    class _FakeManager:
        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str) -> None:
            calls["prepared"] = (session_id, team_name)

        @staticmethod
        async def refresh_active_team_trace_for_round(
                session_id: str, team_name: str, request_metadata: dict | None
        ) -> None:
            # 刷新必须先于流任务起跑（register_stream_task 时刷新已完成）
            assert "registered" not in calls, "trace refresh must run before stream task starts"
            calls["refreshed"] = (session_id, team_name, request_metadata)

        @staticmethod
        def add_waiter(session_id: str, request_id: str, queue: object) -> None:
            calls["waiter"] = (session_id, request_id)

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            calls["registered"] = session_id

    async def _fake_consume(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda _sid: 3)

    await team_helpers._start_team_stream_round(
        channel_id="desktop",
        session_id="sess-refresh",
        request_id="req-refresh",
        team_manager=_FakeManager(),
        team_name="unit-team",
        team_spec=SimpleNamespace(),
        query="查一下紫金矿业",
        request_metadata=trace_metadata,
    )
    await asyncio.sleep(0)

    assert calls["prepared"] == ("sess-refresh", "unit-team")
    assert calls["refreshed"] == ("sess-refresh", "unit-team", trace_metadata)
    assert calls["registered"] == "sess-refresh"


@pytest.mark.anyio
async def test_start_team_stream_round_skips_trace_refresh_without_manager_support(
        monkeypatch,
) -> None:
    """老形态/假 manager 无 refresh_active_team_trace_for_round 时静默跳过（兼容兜底）。"""

    class _LegacyManager:
        @staticmethod
        async def prepare_runtime_activation(_session_id: str, _team_name: str) -> None:
            return None

        @staticmethod
        def add_waiter(_session_id: str, _request_id: str, _queue: object) -> None:
            return None

        @staticmethod
        def register_stream_task(_session_id: str, _task: object) -> None:
            return None

    async def _fake_consume(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda _sid: 1)

    await team_helpers._start_team_stream_round(
        channel_id="desktop",
        session_id="sess-legacy",
        request_id="req-legacy",
        team_manager=_LegacyManager(),
        team_name="unit-team",
        team_spec=SimpleNamespace(),
        query="你好",
    )
    await asyncio.sleep(0)


@pytest.mark.anyio
async def test_process_team_message_stream_retries_followup_while_native_starts(monkeypatch):
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-followup-starting"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: str):
            cls.interact_calls.append((session_id, query))
            return (
                False,
                "deliver_to_leader_failed:[123023] deepagent runtime error, "
                "reason: NativeHarness not started.",
            )

    async def _fake_retry(
            team_manager: object,
            session_id: str,
            query: str,
            *,
            initial_reason: str | None = None,
    ):
        assert team_manager is not None
        assert initial_reason == (
            "deliver_to_leader_failed:[123023] deepagent runtime error, "
            "reason: NativeHarness not started."
        )
        _FakeManager.interact_calls.append((session_id, f"retry:{query}"))
        return team_helpers._FollowupInteractBoundaryResult(
            success=True,
            reason=None,
            first_request_ready=False,
        )

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)

    request = SimpleNamespace(
        session_id="sess-team-followup-starting",
        request_id="req-team-followup-starting",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "启动中追问"},
            object(),
    ):
        chunks.append(chunk)

    assert _FakeManager.interact_calls == [
        ("sess-team-followup-starting", "启动中追问"),
        ("sess-team-followup-starting", "retry:启动中追问"),
    ]
    assert chunks[0].payload == {
        "event_type": "chat.processing_status_deferred",
        "session_id": "sess-team-followup-starting",
    }
    # 2026-10-08 起 follow-up 短流不再自发 is_complete 终帧——终止帧由外层
    # facade（interface.py 消费循环结尾）统一补发，避免双终止帧穿透桌面端
    # deferred 守卫（专家团 HITL 续跑计费提前收口事故）
    assert len(chunks) == 1
    assert chunks[-1].is_complete is False


@pytest.mark.anyio
async def test_process_team_message_stream_restarts_round_after_shutdown_race(monkeypatch):
    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []
        skills_ready_calls: list[tuple[str, str]] = []
        stream_active = True

        @classmethod
        def has_stream_task(cls, session_id: str) -> bool:
            assert session_id == "sess-team-followup-stopped"
            return cls.stream_active

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @classmethod
        async def interact(cls, session_id: str, query: str):
            cls.interact_calls.append((session_id, query))
            return (
                False,
                "deliver_to_leader_failed:[123023] deepagent runtime error, "
                "reason: NativeHarness already stopped.",
            )

        @classmethod
        def ensure_team_shared_skills_ready_for_session(cls, session_id: str, team_spec: object):
            cls.skills_ready_calls.append((session_id, team_spec.team_name))

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            captured["prepared"] = (session_id, team_name)

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            captured["registered"] = session_id

    async def _fake_retry(
            team_manager: object,
            session_id: str,
            query: str,
            *,
            initial_reason: str | None = None,
    ):
        assert team_manager is not None
        assert session_id == "sess-team-followup-stopped"
        assert query
        assert initial_reason == (
            "deliver_to_leader_failed:[123023] deepagent runtime error, "
            "reason: NativeHarness already stopped."
        )
        _FakeManager.stream_active = False
        return team_helpers._FollowupInteractBoundaryResult(
            success=False,
            reason=initial_reason,
            first_request_ready=True,
        )

    async def _fake_consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            *,
            round_id: int,
            request_id: str | None = None,
            envs: dict | None = None,
    ) -> None:
        _ = channel_id, spec, envs
        captured["consumed"] = (session_id, query, round_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 7)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = SimpleNamespace(
        session_id="sess-team-followup-stopped",
        request_id="req-team-followup-stopped",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "查询杭州天气"},
            object(),
    ):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert _FakeManager.interact_calls == [
        ("sess-team-followup-stopped", "查询杭州天气"),
    ]
    assert _FakeManager.skills_ready_calls == [
        ("sess-team-followup-stopped", "unit-team"),
    ]
    assert captured["prepared"] == ("sess-team-followup-stopped", "unit-team")
    assert captured["registered"] == "sess-team-followup-stopped"
    assert captured["consumed"] == ("sess-team-followup-stopped", "查询杭州天气", 7)
    assert chunks[-1].is_complete is True
    assert not any(
        chunk.payload
        and chunk.payload.get("error") == "Failed to send message, please try again later"
        for chunk in chunks
    )


@pytest.mark.anyio
async def test_process_team_message_stream_fallback_reuses_first_request_directives(monkeypatch):
    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []
        stream_active = True

        @classmethod
        def has_stream_task(cls, session_id: str) -> bool:
            assert session_id == "sess-team-followup-directives"
            return cls.stream_active

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @classmethod
        async def interact(cls, session_id: str, query: str):
            cls.interact_calls.append((session_id, query))
            return False, "gate_closed"

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            captured["prepared"] = (session_id, team_name)

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            captured["registered"] = session_id

    async def _fake_retry(
            team_manager: object,
            session_id: str,
            query: str,
            *,
            initial_reason: str | None = None,
    ):
        assert team_manager is not None
        assert session_id == "sess-team-followup-directives"
        assert query == "/hide_dm /debug weather"
        assert initial_reason == "gate_closed"
        _FakeManager.stream_active = False
        return team_helpers._FollowupInteractBoundaryResult(
            success=False,
            reason=initial_reason,
            first_request_ready=True,
        )

    async def _fake_consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            *,
            round_id: int,
            request_id: str | None = None,
            envs: dict | None = None,
    ) -> None:
        _ = channel_id, spec
        captured["consumed"] = (session_id, query, round_id, envs)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 9)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = SimpleNamespace(
        session_id="sess-team-followup-directives",
        request_id="req-team-followup-directives",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "/hide_dm /debug weather"},
            object(),
    ):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert _FakeManager.interact_calls == [
        ("sess-team-followup-directives", "/hide_dm /debug weather"),
    ]
    assert captured["prepared"] == ("sess-team-followup-directives", "unit-team")
    assert captured["registered"] == "sess-team-followup-directives"
    assert captured["consumed"][:3] == ("sess-team-followup-directives", "weather", 9)
    stream_envs = captured["consumed"][3]
    assert stream_envs["hide_dm"] is True
    assert stream_envs["JIUWENSWARM_TEAM_STREAM_TRACE"] == "1"
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_gate_closed_reports_error_when_shutdown_race_times_out(monkeypatch):
    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-followup-timeout"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @staticmethod
        async def interact(session_id: str, query: str):
            assert session_id == "sess-team-followup-timeout"
            assert query == "还在收尾"
            return False, "gate_closed"

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            raise AssertionError("timed-out shutdown race should not start a new stream")

    async def _fake_retry(
            team_manager: object,
            session_id: str,
            query: str,
            *,
            initial_reason: str | None = None,
    ):
        assert team_manager is not None
        assert session_id == "sess-team-followup-timeout"
        assert query
        assert initial_reason == "gate_closed"
        return team_helpers._FollowupInteractBoundaryResult(
            success=False,
            reason=initial_reason,
            first_request_ready=False,
        )

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)

    request = SimpleNamespace(
        session_id="sess-team-followup-timeout",
        request_id="req-team-followup-timeout",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "还在收尾"},
            object(),
    ):
        chunks.append(chunk)

    # gate_closed 不再静默（消息未投递成功即被吞 → 前端空终帧当成功
    # 空回合、整轮卡片含身份行消失）——广播 chat.error 留痕后再收尾
    assert chunks[-1].is_complete is True
    errors = [
        chunk for chunk in chunks
        if chunk.payload and chunk.payload.get("event_type") == "chat.error"
    ]
    assert len(errors) == 1
    assert errors[0].payload["error"] == "Team is shutting down, please try again later (in about 10 seconds)"


@pytest.mark.anyio
async def test_gate_closed_stale_entry_terminated_then_cold_rebuild(monkeypatch):
    """运行时残留 + gate 已关（拆除卡死/中断的中间态）的 follow-up：主动拆残留 →
    落冷重建（_prepare_first_team_request），不再报 gate_closed 错误——
    修复前该状态永不自愈（用户只能重启进程），修复后单请求内自愈。"""
    state = {"stream_alive": True, "terminated": False, "prepare_called": False}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-stale-gate"
            return state["stream_alive"]

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @staticmethod
        async def interact(session_id: str, query: str):
            return False, "gate_closed"

        async def terminate_session_runtime(self, session_id: str, reason: str = "") -> None:
            assert session_id == "sess-team-stale-gate"
            assert "gate_closed" in reason
            state["terminated"] = True
            state["stream_alive"] = False

    async def _fake_retry(team_manager, session_id, query, *, initial_reason=None):
        return team_helpers._FollowupInteractBoundaryResult(
            success=False, reason="gate_closed", first_request_ready=False,
        )

    async def _fake_prepare(**kwargs):
        state["prepare_called"] = True
        return team_helpers._FirstTeamRequestPreparation(
            recovered_runtime=True,
            query="再问一次",
            hide_dm=False,
            debug=False,
            error_chunks=[
                team_helpers.AgentResponseChunk(
                    request_id="req-team-stale-gate",
                    channel_id="web",
                    payload={"event_type": "chat.error", "error": "cold-rebuild-sentinel"},
                    is_complete=True,
                )
            ],
        )

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_deliver_followup_interact_across_boundary", _fake_retry)
    monkeypatch.setattr(team_helpers, "_prepare_first_team_request", _fake_prepare)

    request = SimpleNamespace(
        session_id="sess-team-stale-gate",
        request_id="req-team-stale-gate",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "再问一次"},
            object(),
    ):
        chunks.append(chunk)

    assert state["terminated"] is True  # 残留运行时被主动拆除
    assert state["prepare_called"] is True  # 落入冷重建而非报错
    errors = [
        chunk for chunk in chunks
        if chunk.payload and chunk.payload.get("event_type") == "chat.error"
    ]
    assert len(errors) == 1
    assert errors[0].payload["error"] == "cold-rebuild-sentinel"


@pytest.mark.anyio
async def test_process_team_message_stream_passes_interactive_input_to_followup(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "exit_plan_mode_call_1",
        {"approved": True, "auto_confirm": False, "feedback": ""},
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, Any]] = []

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-plan-followup"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: Any):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = SimpleNamespace(
        session_id="sess-team-plan-followup",
        request_id="req-team-plan-followup",
        channel_id="web",
        metadata=None,
        params={"mode": "team.plan"},
    )
    inputs = {"query": approval_input}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    assert _FakeManager.interact_calls == [
        ("sess-team-plan-followup", approval_input),
    ]
    # 2026-10-08 起 follow-up 短流不再自发 is_complete 终帧（终止帧由外层 facade
    # interface.py 消费循环结尾统一补发），双终止帧会穿透桌面端 deferred 守卫
    # （专家团 HITL 续跑计费提前收口事故）
    assert chunks[-1].is_complete is False


@pytest.mark.anyio
async def test_process_team_message_stream_resumes_active_session_without_stream_task(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    ask_answer_input = InteractiveInput()
    ask_answer_input.update(
        "tool-ask-1",
        {
            "answers": {"你希望用什么技术实现？": "浏览器（HTML/CSS/JS）"},
            "original_request": "做一个斗地主游戏",
        },
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, Any]] = []

        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "sess-team-ask-followup"
            return True

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-ask-followup"
            return False

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-ask-followup"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: Any):
            cls.interact_calls.append((session_id, query))
            return True, None

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(*_args, **_kwargs):
            pytest.fail("active team sessions should not be treated as first requests")

        @staticmethod
        async def prepare_runtime_activation(*_args, **_kwargs):
            pytest.fail("active team sessions should not be recreated")

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = SimpleNamespace(
        session_id="sess-team-ask-followup",
        request_id="req-team-ask-followup",
        channel_id="web",
        metadata=None,
        params={"mode": "team.plan", "source": "ask_user_interrupt"},
    )
    inputs = {"query": ask_answer_input}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    assert _FakeManager.interact_calls == [
        ("sess-team-ask-followup", ask_answer_input),
    ]
    # 2026-10-08 起 follow-up 短流不再自发 is_complete 终帧（终止帧由外层 facade
    # interface.py 消费循环结尾统一补发），双终止帧会穿透桌面端 deferred 守卫
    # （专家团 HITL 续跑计费提前收口事故）
    assert chunks[-1].is_complete is False


@pytest.mark.anyio
async def test_process_team_message_stream_routes_evolution_interrupt_to_active_runtime(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "team_skill_evolve_req1",
        {"answers": {"approve": True}},
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, Any]] = []

        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "sess-team-evolution-resume"
            return True

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-evolution-resume"
            return False

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-evolution-resume"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(session_id: str, spec: Any):
            pytest.fail("active evolution interrupt resume should not prepare shared skills")

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            pytest.fail("active evolution interrupt resume should not recreate runtime")

        @staticmethod
        def register_stream_task(session_id: str, task: asyncio.Task) -> None:
            pytest.fail("active evolution interrupt resume should not start a stream task")

        @classmethod
        async def interact(cls, session_id: str, query: Any):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = SimpleNamespace(
        session_id="sess-team-evolution-resume",
        request_id="req-team-evolution-resume",
        channel_id="web",
        metadata=None,
        params={"mode": "team", "source": "evolution_interrupt"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": approval_input},
            object(),
    ):
        chunks.append(chunk)

    assert _FakeManager.interact_calls == [
        ("sess-team-evolution-resume", approval_input),
    ]
    assert not any(
        chunk.payload
        and chunk.payload.get("error") == "Failed to send message, please try again later"
        for chunk in chunks
    )
    # 2026-10-08 起 follow-up 短流不再自发 is_complete 终帧（终止帧由外层 facade
    # interface.py 消费循环结尾统一补发），双终止帧会穿透桌面端 deferred 守卫
    # （专家团 HITL 续跑计费提前收口事故）
    assert chunks[-1].is_complete is False


@pytest.mark.anyio
async def test_process_team_message_stream_resumes_structured_team_plan_confirm_after_runtime_recovery(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "exit_plan_mode_call_1",
        {"approved": True, "auto_confirm": False, "feedback": ""},
    )

    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        runtime_ready = False
        interact_calls: list[tuple[str, Any]] = []

        @classmethod
        def is_runtime_active(cls, session_id: str) -> bool:
            assert session_id == "sess-team-plan-resume"
            return cls.runtime_ready

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-plan-resume"
            return False

        @classmethod
        async def session_has_runtime(cls, session_id: str) -> bool:
            assert session_id == "sess-team-plan-resume"
            return cls.runtime_ready

        @classmethod
        async def wait_for_resumable_runtime(cls, session_id: str, **_kwargs) -> bool:
            assert session_id == "sess-team-plan-resume"
            cls.runtime_ready = True
            return True

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-plan-resume"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @classmethod
        async def interact(cls, session_id: str, query: Any):
            cls.interact_calls.append((session_id, query))
            return True, None

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(session_id: str, spec: Any):
            captured["skills_ready"] = (session_id, spec.team_name)

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            raise AssertionError("prepare_runtime_activation should not run for resumed approval")

        @staticmethod
        def register_stream_task(session_id: str, task: asyncio.Task) -> None:
            raise AssertionError("register_stream_task should not run for resumed approval")

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)

    request = SimpleNamespace(
        session_id="sess-team-plan-resume",
        request_id="req-team-plan-resume",
        channel_id="web",
        metadata=None,
        params={
            "mode": "team.plan",
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# 团队计划",
            "plan_language": "cn",
        },
    )
    inputs = {"query": approval_input}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    await asyncio.sleep(0)

    assert _FakeManager.interact_calls == [
        ("sess-team-plan-resume", approval_input),
    ]
    assert "skills_ready" not in captured
    # 2026-10-08 起 follow-up 短流不再自发 is_complete 终帧（终止帧由外层 facade
    # interface.py 消费循环结尾统一补发），双终止帧会穿透桌面端 deferred 守卫
    # （专家团 HITL 续跑计费提前收口事故）
    assert chunks[-1].is_complete is False


@pytest.mark.anyio
async def test_process_team_message_stream_rejects_orphaned_interactive_input(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    ask_answer_input = InteractiveInput()
    ask_answer_input.update(
        "tool-ask-1",
        {
            "answers": {"你希望用什么技术实现？": "浏览器（HTML/CSS/JS）"},
            "original_request": "做一个斗地主游戏",
        },
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "sess-team-orphan-answer"
            return False

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-orphan-answer"
            return False

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-orphan-answer"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**_kwargs):
            pytest.fail("orphaned interactive inputs should not recreate team runtime")

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(*_args, **_kwargs):
            pytest.fail("orphaned interactive inputs should not activate team runtime")

        @staticmethod
        async def prepare_runtime_activation(*_args, **_kwargs):
            pytest.fail("orphaned interactive inputs should not activate team runtime")

        @staticmethod
        async def interact(*_args, **_kwargs):
            pytest.fail("orphaned interactive inputs cannot resume a missing runtime")

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = SimpleNamespace(
        session_id="sess-team-orphan-answer",
        request_id="req-team-orphan-answer",
        channel_id="web",
        metadata=None,
        params={"mode": "team.plan", "source": "ask_user_interrupt"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": ask_answer_input},
            object(),
    ):
        chunks.append(chunk)

    assert chunks[0].payload == {
        "event_type": "chat.error",
        "error": "Team runtime is not active, please restart the task",
    }
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_recovers_paused_runtime_for_interactive_input(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    approval_input = InteractiveInput()
    approval_input.update(
        "exit_plan_mode_call_1",
        {"approved": True, "auto_confirm": False, "feedback": ""},
    )

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        runtime_ready = False
        interact_calls: list[tuple[str, Any]] = []

        @classmethod
        def is_runtime_active(cls, session_id: str) -> bool:
            assert session_id == "sess-team-plan-recover"
            return cls.runtime_ready

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-plan-recover"
            return False

        @classmethod
        async def session_has_runtime(cls, session_id: str) -> bool:
            assert session_id == "sess-team-plan-recover"
            return cls.runtime_ready

        @classmethod
        async def wait_for_resumable_runtime(cls, session_id: str, **_kwargs) -> bool:
            assert session_id == "sess-team-plan-recover"
            cls.runtime_ready = True
            return True

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-plan-recover"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**_kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: Any):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = SimpleNamespace(
        session_id="sess-team-plan-recover",
        request_id="req-team-plan-recover",
        channel_id="web",
        metadata=None,
        params={"mode": "team.plan", "source": "confirm_interrupt"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": approval_input},
            object(),
    ):
        chunks.append(chunk)

    assert _FakeManager.interact_calls == [
        ("sess-team-plan-recover", approval_input),
    ]
    # follow-up short stream emits chat.processing_status_deferred
    # so the Gateway does not auto-emit is_processing=False, preventing
    # "finished -> wait -> running again" flashing. See
    # team_helpers.process_team_message_stream.
    assert chunks[0].payload == {
        "event_type": "chat.processing_status_deferred",
        "session_id": "sess-team-plan-recover",
    }
    # 2026-10-08 起 follow-up 短流不再自发 is_complete 终帧（终止帧由外层 facade
    # interface.py 消费循环结尾统一补发），双终止帧会穿透桌面端 deferred 守卫
    # （专家团 HITL 续跑计费提前收口事故）
    assert chunks[-1].is_complete is False


@pytest.mark.anyio
async def test_process_team_message_stream_treats_plain_query_as_first_request_after_round_end(monkeypatch):
    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "sess-team-new-round"
            return False

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "sess-team-new-round"
            return False

        @staticmethod
        async def session_has_runtime(session_id: str) -> bool:
            assert session_id == "sess-team-new-round"
            return True

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-new-round"
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**_kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(session_id: str, spec: Any):
            captured["skills_ready"] = (session_id, spec.team_name)

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            captured["prepared"] = (session_id, team_name)

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            captured["registered"] = session_id

        @staticmethod
        async def interact(*_args, **_kwargs):
            raise AssertionError("plain text query after round end should start a new team round")

    async def _fake_consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            *,
            round_id: int,
            request_id: str | None = None,
            envs: dict | None = None,
    ) -> None:
        _ = channel_id, spec, envs
        captured["consumed"] = (session_id, query, round_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = SimpleNamespace(
        session_id="sess-team-new-round",
        request_id="req-team-new-round",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "你好"},
            object(),
    ):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert captured["prepared"] == ("sess-team-new-round", "unit-team")
    assert captured["registered"] == "sess-team-new-round"
    assert captured["consumed"] == ("sess-team-new-round", "你好", 1)
    assert captured["skills_ready"] == ("sess-team-new-round", "unit-team")
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_survives_skill_link_init_failure(monkeypatch):
    """ensure_team_shared_skills_ready_for_session
    抛 PermissionError（EDR 拦截 cmd.exe → junction WinError 5）时，
    团队流不得整体失败——技能共享链接是增强能力，降级为不带共享技能继续。
    """
    captured: dict[str, Any] = {}

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            return False

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            return False

        @staticmethod
        async def session_has_runtime(session_id: str) -> bool:
            return True

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**_kwargs):
            return SimpleNamespace(team_name="unit-team", enable_swarmflow=False)

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(session_id: str, spec: Any):
            raise PermissionError(5, "拒绝访问")

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str):
            captured["prepared"] = (session_id, team_name)

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            captured["registered"] = session_id

        @staticmethod
        async def interact(*_args, **_kwargs):
            raise AssertionError("plain text query should start a new team round")

    async def _fake_consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            *,
            round_id: int,
            request_id: str | None = None,
            envs: dict | None = None,
    ) -> None:
        _ = channel_id, spec, envs
        captured["consumed"] = (session_id, query, round_id)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = SimpleNamespace(
        session_id="sess-team-skill-link-fail",
        request_id="req-team-skill-link-fail",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            {"query": "你好"},
            object(),
    ):
        chunks.append(chunk)
    await asyncio.sleep(0)

    # 技能链接初始化炸了，流照样走完且不带 chat.error
    assert captured["consumed"] == ("sess-team-skill-link-fail", "你好", 1)
    assert chunks[-1].is_complete is True
    assert not any(
        (chunk.payload or {}).get("event_type") == "chat.error"
        for chunk in chunks
        if isinstance(chunk.payload, dict)
    )


@pytest.mark.anyio
async def test_process_team_message_stream_converts_a2ui_followup_event(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_A2UI_ENABLED", "true")

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        interact_calls: list[tuple[str, str]] = []

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "sess-team-a2ui"
            return True

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(team_name="unit-team")

        @classmethod
        async def interact(cls, session_id: str, query: str):
            cls.interact_calls.append((session_id, query))
            return True, None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = SimpleNamespace(
        session_id="sess-team-a2ui",
        request_id="req-team-a2ui",
        channel_id="web",
        metadata={"language": "zh"},
        params={"mode": "team"},
    )
    inputs = {
        "query": {
            "type": "a2ui.client_event",
            "protocolVersion": "0.8",
            "event": {
                "userAction": {
                    "name": "submitDietForm",
                    "surfaceId": "diet-preferences",
                    "sourceComponentId": "submit-btn",
                    "context": {"name": "Codex", "dietType": ["balanced"]},
                },
            },
        },
    }

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    assert len(_FakeManager.interact_calls) == 1
    session_id, prompt = _FakeManager.interact_calls[0]
    assert session_id == "sess-team-a2ui"
    assert isinstance(prompt, str)
    assert "A2UI" in prompt
    assert "submitDietForm" in prompt
    assert "dietType" in prompt
    # follow-up short stream emits chat.processing_status_deferred
    # so the Gateway does not auto-emit is_processing=False, preventing
    # "finished -> wait -> running again" flashing. See
    # team_helpers.process_team_message_stream.
    assert chunks[0].payload == {
        "event_type": "chat.processing_status_deferred",
        "session_id": "sess-team-a2ui",
    }
    # 2026-10-08 起 follow-up 短流不再自发 is_complete 终帧（终止帧由外层 facade
    # interface.py 消费循环结尾统一补发），双终止帧会穿透桌面端 deferred 守卫
    # （专家团 HITL 续跑计费提前收口事故）
    assert chunks[-1].is_complete is False


@pytest.mark.anyio
async def test_process_team_message_stream_defers_first_evolve_until_team_runtime_exists(monkeypatch, tmp_path):
    captured_queries: list[str] = []
    user_intent = "没有特殊要求时格式尽量简洁，如果使用颜色也需要保持美观"
    _write_team_skill(tmp_path, "xlsx")

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @classmethod
        def has_stream_task(cls, session_id: str) -> bool:
            return False

        @classmethod
        async def get_swarm_enriched_team_spec(cls, **kwargs):
            return SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(session_id: str, team_spec: object) -> None:
            return None

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str) -> None:
            return None

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            return None

    async def _fake_consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            *,
            round_id: int,
            request_id: str | None = None,
            envs: dict | None = None,
    ) -> None:
        captured_queries.append(query)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = SimpleNamespace(
        session_id="sess-first-evolve",
        request_id="req-first-evolve",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )
    inputs = {"query": f"/evolve xlsx {user_intent}"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(request, inputs, object()):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert len(captured_queries) == 1
    assert "prepare_skill_evolution" in captured_queries[0]
    assert user_intent in captured_queries[0]
    assert not any(
        chunk.payload
        and chunk.payload.get("event_type") == "chat.error"
        and "TeamSkillEvolutionRail" in str(chunk.payload.get("error", ""))
        for chunk in chunks
    )


@pytest.mark.anyio
async def test_process_team_message_stream_syncs_team_skills_before_evolve_slash(monkeypatch, tmp_path):
    captured_queries: list[str] = []
    user_intent = "没有特殊要求时格式尽量简洁，如果使用颜色也需要保持美观"

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(session_id: str, team_spec: object) -> None:
            _write_team_skill(tmp_path, "xlsx")

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str) -> None:
            return None

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            return None

    async def _fake_consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            *,
            round_id: int,
            request_id: str | None = None,
            envs: dict | None = None,
    ) -> None:
        captured_queries.append(query)

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)
    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = SimpleNamespace(
        session_id="sess-sync-evolve",
        request_id="req-sync-evolve",
        channel_id="web",
        metadata=None,
        params={"mode": "team"},
    )
    inputs = {"query": f"/evolve xlsx {user_intent}"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(request, inputs, object()):
        chunks.append(chunk)
    await asyncio.sleep(0)

    assert captured_queries
    assert "prepare_skill_evolution" in captured_queries[0]
    assert user_intent in captured_queries[0]
    assert not any(
        chunk.payload
        and chunk.payload.get("event_type") == "chat.error"
        and "未找到 Skill 'xlsx'" in str(chunk.payload.get("error", ""))
        for chunk in chunks
    )


@pytest.mark.anyio
async def test_process_team_message_stream_runs_evolve_followup_without_rail(monkeypatch, tmp_path):
    captured_queries: list[str] = []
    _write_team_skill(tmp_path, "demo-skill")

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(session_id: str, team_spec: object) -> None:
            return None

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str) -> None:
            return None

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            return None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)

    async def _fake_consume_stream_with_query(
            channel_id: str | None,
            session_id: str,
            spec: object,
            query: str,
            *,
            round_id: int,
            request_id: str | None = None,
            envs: dict | None = None,
    ) -> None:
        captured_queries.append(query)

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = SimpleNamespace(
        session_id="sess-team-evolve",
        request_id="req-team-evolve",
        channel_id="web",
        metadata=None,
    )
    inputs = {"query": "/evolve demo-skill improve review flow"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    await asyncio.sleep(0)
    assert captured_queries
    assert "prepare_skill_evolution" in captured_queries[0]
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_process_team_message_stream_does_not_emit_evolution_status_for_no_evolve_records(monkeypatch, tmp_path):
    _write_team_skill(tmp_path, "demo-skill")

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            return SimpleNamespace(
                team_name="unit-team",
                workspace=SimpleNamespace(root_path=str(tmp_path / "team-workspace")),
            )

        @staticmethod
        def ensure_team_shared_skills_ready_for_session(session_id: str, team_spec: object) -> None:
            return None

        @staticmethod
        async def prepare_runtime_activation(session_id: str, team_name: str) -> None:
            return None

        @staticmethod
        def register_stream_task(session_id: str, task: object) -> None:
            return None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "increment_session_round_count", lambda session_id: 1)

    async def _fake_consume_stream_with_query(*args, **kwargs) -> None:
        return None

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume_stream_with_query)

    request = SimpleNamespace(
        session_id="sess-team-evolve-noop",
        request_id="req-team-evolve-noop",
        channel_id="web",
        metadata=None,
    )
    inputs = {"query": "/evolve demo-skill improve review flow"}

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(
            request,
            inputs,
            object(),
    ):
        chunks.append(chunk)

    assert [chunk.payload["event_type"] for chunk in chunks if chunk.payload] == []
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
async def test_consume_stream_with_query_broadcasts_leader_and_teammate_outputs(monkeypatch):
    broadcasted: list[dict] = []
    ready_calls: list[tuple[str, str]] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="team.runtime_ready",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "demo-team",
                "activation_kind": "create",
            },
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "leader answer"}, "result_type": "answer"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="llm_reasoning",
            payload={"content": "teammate private reasoning"},
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "teammate answer"}, "result_type": "answer"},
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )
        yield SimpleNamespace(
            type="answer",
            payload={"output": {"output": "human answer"}, "result_type": "answer"},
            role=SimpleNamespace(value=TeamRole.HUMAN_AGENT.value),
            source_member="human_agent",
        )
        yield SimpleNamespace(
            type="team.completed",
            payload={"event_type": "team.completed"},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            ready_calls.append((session_id, team_name))

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(
                team_name: str,
                session_id: str,
                channel_id: str,
        ) -> None:
            pass

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *args, **kwargs: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-leader-only",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    assert ready_calls == [("sess-leader-only", "demo-team")]
    # 终态判定改为状态真值后：chat.final 不再逐次发终态（有成员产出的轮次
    # 非干净纯文本，走 settle/team.completed 路径）；回合终态只在
    # team.completed 处发一次。
    assert [event["event_type"] for event in broadcasted] == [
        "chat.processing_status",
        "team.runtime_ready",
        'chat.final',
        'chat.final',
        'chat.final',
        "chat.processing_status",
        'team.completed',
    ]
    # Round-start processing_status
    assert broadcasted[0]["is_processing"] is True
    assert broadcasted[0]["is_complete"] is False
    # Round-end processing_status (from team.completed)
    assert broadcasted[-2]["is_processing"] is False
    assert broadcasted[-2]["is_complete"] is True


@pytest.mark.anyio
async def test_cancelled_stream_does_not_block_on_full_waiter_queue(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    session_id = "sess-cancel-full-waiter"
    manager = TeamManager()
    waiter: asyncio.Queue = asyncio.Queue(maxsize=1)
    waiter.put_nowait({"event_type": "already.queued"})
    manager.add_waiter(session_id, "req-cancel", waiter)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)

    stream_task = asyncio.create_task(
        _TeamHelpersTestApi.consume_stream_with_query(
            "tui",
            session_id,
            SimpleNamespace(team_name="demo-team"),
            "hello",
        )
    )
    manager.register_stream_task(session_id, stream_task)
    await asyncio.sleep(0)
    assert stream_task.done() is False

    stream_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stream_task, timeout=0.5)
    assert manager.has_stream_task(session_id) is False


@pytest.mark.anyio
async def test_failed_stream_cancel_does_not_reenter_full_waiter_queue(monkeypatch):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    runner_failed = asyncio.Event()

    async def failing_stream(**_kwargs):
        runner_failed.set()
        if False:
            yield None
        raise RuntimeError("runner failed")

    class _FailingRunner:
        run_agent_team_streaming = staticmethod(failing_stream)

    session_id = "sess-failed-cancel-full-waiter"
    manager = TeamManager()
    waiter: asyncio.Queue = asyncio.Queue(maxsize=1)
    manager.add_waiter(session_id, "req-failed-cancel", waiter)
    monkeypatch.setattr(team_helpers, "Runner", _FailingRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: manager)

    stream_task = asyncio.create_task(
        _TeamHelpersTestApi.consume_stream_with_query(
            "tui",
            session_id,
            SimpleNamespace(team_name="demo-team"),
            "hello",
        )
    )
    manager.register_stream_task(session_id, stream_task)
    await asyncio.wait_for(runner_failed.wait(), timeout=0.5)
    await asyncio.sleep(0)
    assert stream_task.done() is False

    stream_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stream_task, timeout=0.5)
    assert manager.has_stream_task(session_id) is False


@pytest.mark.anyio
async def test_consume_stream_with_query_broadcasts_leader_task_failed_detail_and_final(monkeypatch):
    broadcasted: list[dict] = []
    detail = (
        "[181001] model call failed, reason: openAI API async stream error: "
        "BadRequestError: deepseek-v4-X is invalid, use deepseek-v4-pro or deepseek-v4-flash"
    )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-leader-error",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    assert [event["event_type"] for event in broadcasted] == [
        "chat.processing_status",
        "chat.error",
        "chat.final",
        "chat.processing_status",
        "team.completed",
    ]
    assert "deepseek-v4-X" in broadcasted[1]["error"]
    assert "deepseek-v4-pro" in broadcasted[1]["error"]
    assert broadcasted[1]["rid"] == 1
    assert broadcasted[2] == {
        "event_type": "chat.final",
        "content": "",
        "session_id": "sess-leader-error",
        "rid": 1,
    }
    # （旧契约为"此路径不发终态帧"，已反转）：
    # leader task_failed 后流结束仍零终态 → finally 强制补带 error 的终态帧，
    # error 复用本轮未恢复错误史（round_unrecovered_error），前端即时记失败，
    # 不再等 45s 自愈对账
    terminal = broadcasted[3]
    assert terminal["is_processing"] is False
    assert terminal["is_complete"] is True
    assert "deepseek-v4-X" in str(terminal.get("error") or "")


@pytest.mark.anyio
async def test_team_completed_carries_unrecovered_leader_error(monkeypatch):
    """leader 重试耗尽（chat.error 后无恢复产出）时，team.completed
    转换的 processing_status 必须携带 error——否则前端把失败回合记成"已完成"。"""
    broadcasted: list[dict] = []
    detail = (
        "[181001] model call failed, reason: openAI API async stream error: "
        "AuthenticationError: Error code: 401 - invalid proxy key"
    )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
            },
            role=TeamRole.LEADER,
        )
        # 零成员/零任务时 team.completed 空虚成立
        yield SimpleNamespace(
            type="team.completed",
            payload={"member_count": 0, "task_count": 0},
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    assert [event["event_type"] for event in broadcasted] == [
        "chat.processing_status",
        "chat.error",
        "chat.final",
        "chat.processing_status",
        "team.completed",
    ]
    completion = broadcasted[3]
    assert completion["is_complete"] is True
    assert completion["is_processing"] is False
    assert "181001" in completion["error"]
    assert "invalid proxy key" in completion["error"]


@pytest.mark.anyio
async def test_degraded_chat_error_stays_warning_and_completion_clean(monkeypatch):
    """degraded 标记的 chat.error（build_team 熔断降级）只广播+落盘告警：

    不进 leader 错误史、不补空 chat.final、不挂死亡探针；且 leader final 后
    settle 复核撞"团队从未建立"（TeamNotEstablishedError）时按「完成+告警」
    干净收口——不被判死、不级联收流（检视意见：降级轮被第四态误杀回归钉）。
    """
    broadcasted: list[dict] = []
    persisted: list[dict] = []
    cascaded: list[dict] = []
    detail = "[132001] build_team failed: RuntimeError: Failed to create team t"
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    async def _fake_stream(**kwargs):
        # 成员状态帧：非干净纯文本轮 → chat.final 触发 settle 复核
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
                "metadata": {"degraded": True},
            },
            role=TeamRole.LEADER,
        )
        # leader 降级单干产出实质正文 + 原生 final 帧（生产形态）
        yield SimpleNamespace(
            type="llm_output",
            payload={"content": "已降级由主理人完成"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="answer",
            payload={"output": "已降级由主理人完成", "result_type": "answer"},
            role=TeamRole.LEADER,
        )
        # 流保持足够久让 settle 静默窗到点
        await asyncio.sleep(0.05)

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 'demo-team'")

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            # 静默窗/兜底补帧以“流任务在册”为前提（与生产一致）
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: persisted.append(kw))
    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(
        team_helpers,
        "_cascade_park_runtime_after_terminal",
        lambda *a, **k: cascaded.append({"a": a, "k": k}),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    event_types = [event["event_type"] for event in broadcasted]
    # 告警广播照发且带 degraded 透传标记
    error_events = [e for e in broadcasted if e["event_type"] == "chat.error"]
    assert len(error_events) == 1
    assert error_events[0].get("degraded") is True
    assert "132001" in error_events[0]["error"]
    # 降级轮判死回归钉：settle 补的终态不得带 error、不得级联收流；
    # 无探针补帧用的空 chat.final（leader 原生 final 有正文，不算）
    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "settle 静默窗应补终态"
    assert all("error" not in t for t in terminals)
    assert cascaded == []
    empty_finals = [
        e for e in broadcasted
        if e["event_type"] == "chat.final" and not str(e.get("content") or "").strip()
    ]
    assert empty_finals == []
    # 落盘留痕仍是 warning 级
    assert len(persisted) == 1
    assert persisted[0]["extra"]["warning"] is True


@pytest.mark.anyio
async def test_degraded_session_flag_survives_fresh_start_round(monkeypatch):
    """第二轮追问形态：

    首轮降级收官后 fresh-start 起新流实例（流内局部标记随旧实例销毁），
    追问轮 leader 遵守首轮降级指令不再调 build_team → 本轮无 degraded 帧。
    会话级标记（TeamManager）存活 → settle 撞「团队未建立」仍按
    「完成+告警」干净收口——不带 error、不级联收流。
    """
    broadcasted: list[dict] = []
    cascaded: list[dict] = []
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    async def _fake_stream(**kwargs):
        # 无 degraded 帧、无 build_team：leader 直接单干（有工具调用 →
        # 非干净纯文本轮，final 才走 settle 复核）+ 原生 final
        yield SimpleNamespace(type="tool", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(
            type="answer",
            payload="追问轮仍由主理人单干完成",
            role=TeamRole.LEADER,
        )
        # 流保持足够久让 settle 静默窗到点
        await asyncio.sleep(0.05)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "tool":
            return {
                "event_type": "chat.tool_call",
                "tool_call": {"name": "write_file", "tool_call_id": "c1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 'demo-team'")

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)
    fake_mgr = _FakeManager()
    # 首轮（旧流实例）留下的会话级降级标记——fresh-start 后仍然存活
    fake_mgr.mark_session_degraded("sess")
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(
        team_helpers,
        "_cascade_park_runtime_after_terminal",
        lambda *a, **k: cascaded.append({"a": a, "k": k}),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "follow up",
    )

    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "settle 静默窗应补终态"
    assert all("error" not in t for t in terminals), "追问降级轮不得判死"
    assert cascaded == [], "追问降级轮不得级联收流"


@pytest.mark.anyio
async def test_degraded_settle_terminal_carries_unrecovered_error(monkeypatch):
    """降级轮的 settle 收口不得丢弃 leader 未恢复错误史。

    降级会话（标记已在）内 leader 模型错误后只产出空 final（
    不清错误史）→ settle 撞「团队未建立」走降级分支——终态仍须携带 error
    （与 team.completed 分支同口径），否则实际失败的轮次被记成「已完成」。
    降级语义其余不变：不级联收流。
    """
    broadcasted: list[dict] = []
    cascaded: list[dict] = []
    detail = "[181001] model call failed, reason: exhausted"
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    async def _fake_stream(**kwargs):
        # leader 模型重试耗尽（非 degraded 的 chat.error → 记错误史+挂探针）
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
            },
            role=TeamRole.LEADER,
        )
        # 空 final（无实质正文 → 错误史不清除；final 帧活性让探针收敛）
        yield SimpleNamespace(
            type="answer",
            payload={"output": "", "result_type": "answer"},
            role=TeamRole.LEADER,
        )
        # 流保持足够久让 settle 静默窗到点
        await asyncio.sleep(0.05)

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 'demo-team'")

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    # 本会话此前已降级（首轮熔断降级告警）——settle 应走降级分支
    fake_mgr.mark_session_degraded("sess")
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(
        team_helpers,
        "_cascade_park_runtime_after_terminal",
        lambda *a, **k: cascaded.append({"a": a, "k": k}),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "settle 静默窗应补终态"
    assert any(t.get("error") and "181001" in t["error"] for t in terminals), (
        "降级轮挂着未恢复错误史时终态必须携带 error"
    )
    assert cascaded == [], "降级分支不级联收流"


@pytest.mark.anyio
async def test_degraded_zero_content_round_not_marked_completed(monkeypatch):
    """检视意见（第四轮）回归钉：零正文产出的降级轮不得记为已完成。

    降级告警帧（degraded=True，跳过错误史/探针/空 final 补发）后 leader
    只产出空 final（残余形态：空+有用量不触发 181001）→ settle 撞
    「团队未建立」走降级分支——终态必须携带 error（复用降级告警详情），
    否则空回合被前端记成「已完成」。仍不级联收流（运行时存活可追问）。
    """
    broadcasted: list[dict] = []
    cascaded: list[dict] = []
    detail = "[132001] build_team failed: RuntimeError: Failed to create team t"
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    async def _fake_stream(**kwargs):
        # 降级告警帧（置位会话级标记+详情；不进错误史、不挂探针）
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
                "metadata": {"degraded": True},
            },
            role=TeamRole.LEADER,
        )
        # 零正文产出：空 final（不清错误史、也不算内容判据）
        yield SimpleNamespace(
            type="answer",
            payload={"output": "", "result_type": "answer"},
            role=TeamRole.LEADER,
        )
        # 流保持足够久让 settle 静默窗到点
        await asyncio.sleep(0.05)

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 'demo-team'")

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(
        team_helpers,
        "_cascade_park_runtime_after_terminal",
        lambda *a, **k: cascaded.append({"a": a, "k": k}),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "settle 静默窗应补终态"
    assert any(t.get("error") and "132001" in t["error"] for t in terminals), (
        "零产出降级轮的终态必须携带 error（降级告警详情），空回合不得记已完成"
    )
    assert cascaded == [], "零产出降级轮仍不级联收流（运行时可追问）"


@pytest.mark.anyio
async def test_runtime_ready_clears_degraded_marker(monkeypatch):
    """检视第七轮④回归钉：runtime_ready ≠ 团队建成。

    runtime_ready 在 activation 时即发（先于 build_team，建团失败轮/resume
    轮都有）——它不得清除会话级降级标记（否则追问轮标记被抹、settle 撞
    未建立误判死），也不得计入 dissolved 判据。清除点=真实团队事件
    （team.member 等，见 test_dissolved_team_settles_clean_not_killed）。

    流形：degraded 告警（置位标记）→ runtime_ready（不得清除）→
    工具调用+正文 final → settle 撞「团队未建立」→ 标记存活 → 降级分支
    干净收口（不判死、不级联）。
    """
    broadcasted: list[dict] = []
    cascaded: list[dict] = []
    detail = "[132001] build_team failed: RuntimeError: Failed to create team t"
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
                "metadata": {"degraded": True},
            },
            role=TeamRole.LEADER,
        )
        # 团队随后真建成（如锁释放后重试成功）
        yield SimpleNamespace(type="runtime_ready", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="tool", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="answer", payload="正文", role=TeamRole.LEADER)
        await asyncio.sleep(0.05)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "controller_output":
            return {
                "event_type": "chat.error",
                "error": detail,
                "degraded": True,
            }
        if ctype == "runtime_ready":
            return {"event_type": "team.runtime_ready", "team_name": "demo-team"}
        if ctype == "tool":
            return {
                "event_type": "chat.tool_call",
                "tool_call": {"name": "bash", "tool_call_id": "c1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 'demo-team'")

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)
    monkeypatch.setattr(
        team_helpers, "sync_team_identity_metadata", lambda **kw: None
    )

    async def _noop_ensure(*_a, **_kw):
        return None

    monkeypatch.setattr(
        team_helpers, "ensure_monitor_handlers_for_active_runtime", _noop_ensure
    )
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(
        team_helpers,
        "_cascade_park_runtime_after_terminal",
        lambda *a, **k: cascaded.append({"a": a, "k": k}),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    # runtime_ready 不得清除降级标记（清除点=真实团队事件）
    assert fake_mgr.has_session_degraded("sess"), (
        "runtime_ready 不等于团队建成，不得清除降级标记"
    )
    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "settle 静默窗应补终态"
    # 标记存活 → 降级分支干净收口（有正文、无错误史 → 不带 error）
    assert all("error" not in t for t in terminals), "降级轮按「完成+告警」干净收口"
    assert cascaded == [], "降级轮不级联收流"


@pytest.mark.anyio
async def test_degraded_silent_death_stream_end_forced_terminal(monkeypatch):
    """降级告警后零产出且流直接结束（无 final、无 settle
    调度）——流末 finally 的强制兜底是唯一收口，必须带 error（降级告警详情），
    不得补干净终态把空回合记成「已完成」。"""
    broadcasted: list[dict] = []
    detail = "[132001] build_team failed: RuntimeError: Failed to create team t"

    async def _fake_stream(**kwargs):
        # 只有降级告警帧，随后流直接结束（无 final）
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
                "metadata": {"degraded": True},
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)

    async def _raise_not_established(_cid, _sid):
        from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
            TeamNotEstablishedError,
        )
        raise TeamNotEstablishedError("team_info has no row for team 'demo-team'")

    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1, "流末强制兜底应补且仅补一条终态"
    assert "132001" in (terminals[0].get("error") or ""), (
        "降级静默死亡（零产出）的流末兜底终态必须携带 error"
    )


@pytest.mark.anyio
async def test_fresh_start_preserves_degraded_marker(monkeypatch):
    """fresh-start 的 cancel 会统一释放会话标记
    （_clear_terminal_session_markers 已含 _degraded_sessions）——
    _fresh_start_if_round_terminal 必须 capture/restore 降级标记。"""

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        def __init__(self) -> None:
            super().__init__()
            self.cancelled: list[str] = []

        def has_stream_task(self, session_id: str) -> bool:
            return True

        def is_stream_round_terminal(self, session_id: str) -> bool:
            return True

        async def cancel_session_runtime(self, session_id: str, reason: str = ""):
            self.cancelled.append(reason)
            # 模拟生产行为：cancel 的 finalize 统一释放会话标记
            self._degraded_sessions.pop(session_id, None)

        @staticmethod
        def clear_session_initialized(session_id: str) -> None:
            pass

        @staticmethod
        def clear_waiters(session_id: str) -> None:
            pass

    fake_mgr = _FakeManager()
    fake_mgr.mark_session_degraded("sess", "[132001] build_team failed: db locked")

    result = await team_helpers._fresh_start_if_round_terminal(fake_mgr, "sess", "追问")

    assert result is True
    assert fake_mgr.cancelled == ["round-terminal fresh start"]
    assert fake_mgr.session_degraded_detail("sess") == (
        "[132001] build_team failed: db locked"
    ), "fresh-start 后降级标记（含详情）必须存活"


@pytest.mark.anyio
async def test_dissolved_team_settles_clean_not_killed(monkeypatch):
    """clean_team 主动解散（删 team_info 行）不得误判死。

    本会话广播过团队事件（team.member 帧）= 团队真实存在过 → settle 撞
    「team_info 无行」是解散而非建团失败：干净收口（不带 error）、不级联
    收流（leader 运行时存活可追问）。从未见过团队事件的形态仍判死
    （由 test_team_round_settle 的集成用例兜底）。
    """
    broadcasted: list[dict] = []
    cascaded: list[dict] = []
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    async def _fake_stream(**kwargs):
        # 团队事件帧（成员关停广播）→ 本会话见过团队活动
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        # leader 汇报解散完成 + 原生 final
        yield SimpleNamespace(
            type="answer",
            payload={"output": "团队已解散", "result_type": "answer"},
            role=TeamRole.LEADER,
        )
        # 流保持足够久让 settle 静默窗到点
        await asyncio.sleep(0.05)

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError(
            "team_info has no row for team 'demo-team' (team never built or already deleted)"
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    # 预置降级标记：团队事件（team.member）到达时必须清除——团队真建成/
    # 存在过的实证帧才是合法的清除点
    fake_mgr.mark_session_degraded("sess", "[132001] build_team failed: earlier")
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(
        team_helpers,
        "_cascade_park_runtime_after_terminal",
        lambda *a, **k: cascaded.append({"a": a, "k": k}),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "解散团队",
    )

    # 团队事件帧到达 → 降级标记已清除
    assert not fake_mgr.has_session_degraded("sess"), "团队事件必须清除降级标记"
    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "settle 静默窗应补终态"
    assert all("error" not in t for t in terminals), "主动解散的回合不得判死"
    assert cascaded == [], "主动解散不得级联收流（leader 运行时存活可追问）"


@pytest.mark.anyio
async def test_solo_round_without_build_attempt_settles_clean(monkeypatch):
    """纯单干轮（主理人从未调 build_team）撞「团队未
    建立」不得判死——团队本来就不必要，「未建立」是正常形态。

    流形：非 build_team 工具调用 + 正文 final → settle 撞 TeamNotEstablishedError
    → 干净收口（不带 error）+ 级联 pause park（solo round 没有团队现场需要
    保活；pause 后追问仍可 RESUME_FROM_PAUSE）。
    对照：build_team 尝试过的真·建团失败仍判死（test_team_round_settle 的
    集成用例兜底）。
    """
    broadcasted: list[dict] = []
    cascaded: list[dict] = []
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    async def _fake_stream(**kwargs):
        # 单干：只用了普通工具，没碰 build_team
        yield SimpleNamespace(type="tool", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="answer", payload="直接回答完毕", role=TeamRole.LEADER)
        await asyncio.sleep(0.05)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "tool":
            return {
                "event_type": "chat.tool_call",
                "tool_call": {"name": "write_file", "tool_call_id": "c1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 'demo-team'")

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(
        team_helpers,
        "_cascade_park_runtime_after_terminal",
        lambda *a, **k: cascaded.append({"a": a, "k": k}),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "一个不需要团队的小问题",
    )

    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "settle 静默窗应补终态"
    assert all("error" not in t for t in terminals), "纯单干轮不得判死"
    assert [c["k"].get("source") for c in cascaded] == ["solo-round"], (
        "纯单干轮软收口后应级联 pause park，避免主理人协程/EventBus 驻留"
    )


@pytest.mark.anyio
async def test_settle_terminal_skipped_when_pause_in_progress(monkeypatch):
    """settle 静默窗到点时 pause 进行中（用户已停止）
    → 不得补终态（否则「已停止」被翻成「失败/完成」）。

    流形：工具帧 + final → settle 撞「团队未建立」→ 静默窗到点时
    is_pause_in_progress=True → 零终态帧、零级联。
    """
    broadcasted: list[dict] = []
    cascaded: list[dict] = []
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="tool", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="answer", payload="正文", role=TeamRole.LEADER)
        # 流保持足够久让静默窗到点
        await asyncio.sleep(0.05)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "tool":
            return {
                "event_type": "chat.tool_call",
                "tool_call": {"name": "build_team", "tool_call_id": "c1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 'demo-team'")

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

        @staticmethod
        def is_pause_in_progress(session_id: str) -> bool:
            # 用户在静默窗期间点了停止
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(
        team_helpers,
        "_cascade_park_runtime_after_terminal",
        lambda *a, **k: cascaded.append({"a": a, "k": k}),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "问",
    )

    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals == [], "pause 进行中 settle 不得补任何终态"
    assert cascaded == [], "pause 进行中不得级联收流"


@pytest.mark.anyio
async def test_settle_not_blocked_after_hitl_answered(monkeypatch):
    """HITL 挂起标记是轮级语义——答案到达恢复产出后
    必须清除，否则同流后续轮的 settle 补终态被永久拦死（流永挂）。

    流形：ask_user_question（置位）→ 答案到达后恢复产出（delta 清除标记）
    → final → settle 落定 → 终态正常补发。
    """
    broadcasted: list[dict] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="ask", payload={}, role=TeamRole.LEADER)
        # 用户作答后恢复产出
        yield SimpleNamespace(type="delta", payload="继续", role=TeamRole.LEADER)
        yield SimpleNamespace(type="tool", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="answer", payload="正文", role=TeamRole.LEADER)
        await asyncio.sleep(0.05)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "ask":
            return {
                "event_type": "chat.ask_user_question",
                "request_id": "q1",
                "questions": [{"question": "继续吗？"}],
            }
        if ctype == "delta":
            # 用户作答被接受 = 新用户轮次（真实链路在 TeamManager.interact
            # 投递确认后 bump；本测试直驱流函数，在答案恢复产出前补 bump）
            fake_mgr.bump_user_turn_epoch("sess")
            return {"event_type": "chat.delta", "content": chunk.payload}
        if ctype == "tool":
            return {
                "event_type": "chat.tool_call",
                "tool_call": {"name": "write_file", "tool_call_id": "c1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    async def _settled_true(_cid, _sid):
        return True

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled_true)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "问",
    )

    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "HITL 作答恢复后 settle 必须能补终态（挂起标记已随恢复产出清除）"


@pytest.mark.anyio
async def test_settle_not_blocked_after_hitl_answered_final_only(monkeypatch):
    """恢复轮全程只产 final（无 delta/reasoning/tool_call 前导——纯文本回合
    的 task_completion 合成 final 即此形态）也必须清除 HITL 挂起标记：
    清除面若只认内容帧，标记留成流级粘性，同流后续轮 settle 补终态被永久
    拦死（流永挂）。
    """
    broadcasted: list[dict] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="ask", payload={}, role=TeamRole.LEADER)
        # 用户作答后恢复轮只产 final
        yield SimpleNamespace(type="answer", payload="正文", role=TeamRole.LEADER)
        await asyncio.sleep(0.05)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "ask":
            return {
                "event_type": "chat.ask_user_question",
                "request_id": "q1",
                "questions": [{"question": "继续吗？"}],
            }
        if ctype == "answer":
            # 用户作答被接受 = 新用户轮次（真实链路在 TeamManager.interact
            # 投递确认后 bump；本测试直驱流函数，在恢复产出前补 bump）
            fake_mgr.bump_user_turn_epoch("sess")
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    async def _settled_true(_cid, _sid):
        return True

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled_true)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "问",
    )

    terminals = [
        e for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals, "恢复轮只产 final 时挂起标记也必须清除，settle 得以补终态"


@pytest.mark.anyio
@pytest.mark.parametrize("pool_running", [True, False])
async def test_zero_output_stream_running_pool_entry_teardown(monkeypatch, pool_running):
    """零产出流 + Runner 池中 RUNNING 条目（reject_running
    失同步）→ 调度残留拆除（下一问冷重建）；无 RUNNING 条目 → 不拆（原行为）。

    两种形态都必须照常广播「零产出」chat.error。
    """
    broadcasted: list[dict] = []
    teardowns: list[str] = []

    async def _fake_stream(**kwargs):
        return
        yield  # 零产出流（reject_running 形状）

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)

    async def _probe(_sid):
        return pool_running

    monkeypatch.setattr(team_helpers, "_runner_pool_has_running_team", _probe)
    monkeypatch.setattr(
        team_helpers,
        "_schedule_stale_running_entry_teardown",
        lambda _tm, sid: teardowns.append(sid),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "问",
    )

    errors = [e for e in broadcasted if e["event_type"] == "chat.error"]
    assert errors and "no output" in errors[0]["error"]
    if pool_running:
        assert teardowns == ["sess"], "RUNNING 池条目必须调度拆除（自愈）"
    else:
        assert teardowns == [], "无 RUNNING 池条目不得拆除"


@pytest.mark.anyio
async def test_runner_pool_probe_via_repo_helper(monkeypatch):
    """探针经仓库既有 _runner_team_runtime_manager 取管理器（直读 runner 的
    _team_runtime_manager 属性，缺省自建）——不依赖 agent-core 版本是否带
    公开访问器；RUNNING/PAUSING 命中，PAUSED/空池/坏形状保守 False。"""
    import jiuwenswarm.server.runtime.agent_adapter.team_helpers as th
    import openjiuwen.core.runner.runner as runner_mod
    from openjiuwen.agent_teams.runtime.pool import RuntimeState

    class _FakePool:
        def __init__(self, state):
            self._state = state

        async def teams_for_session(self, session_id: str):
            if self._state is None:
                return []
            return [SimpleNamespace(state=self._state)]

    def _runner_with_state(state):
        return SimpleNamespace(
            _team_runtime_manager=SimpleNamespace(pool=_FakePool(state))
        )

    monkeypatch.setattr(
        runner_mod, "GLOBAL_RUNNER", _runner_with_state(RuntimeState.RUNNING)
    )
    assert await th._runner_pool_has_running_team("sess") is True

    # PAUSING 也命中（旧版 agent-core 无该枚举时 getattr 回退只认 RUNNING）
    pausing = getattr(RuntimeState, "PAUSING", None)
    if pausing is not None:
        monkeypatch.setattr(
            runner_mod, "GLOBAL_RUNNER", _runner_with_state(pausing)
        )
        assert await th._runner_pool_has_running_team("sess") is True

    # PAUSED = 挂起可热恢复，不是失同步残留
    # （PAUSED 在各版本枚举中恒存在，裸访问无需 getattr；仅 PAUSING 是
    # R1b 新增、须 getattr 兼容旧版 agent-core）
    monkeypatch.setattr(
        runner_mod, "GLOBAL_RUNNER", _runner_with_state(RuntimeState.PAUSED)
    )
    assert await th._runner_pool_has_running_team("sess") is False

    # 空池
    monkeypatch.setattr(
        runner_mod, "GLOBAL_RUNNER", _runner_with_state(None)
    )
    assert await th._runner_pool_has_running_team("sess") is False

    # 坏形状（manager 无 pool.teams_for_session）→ 保守 False 且不落异常
    monkeypatch.setattr(
        runner_mod,
        "GLOBAL_RUNNER",
        SimpleNamespace(_team_runtime_manager=SimpleNamespace()),
    )
    assert await th._runner_pool_has_running_team("sess") is False

    # 探测抛异常 → 保守 False（日志由实现内 logger.warning 携带）
    class _BoomMgr:
        @property
        def pool(self):
            raise RuntimeError("wedged")

    monkeypatch.setattr(
        runner_mod,
        "GLOBAL_RUNNER",
        SimpleNamespace(_team_runtime_manager=_BoomMgr()),
    )
    assert await th._runner_pool_has_running_team("sess") is False


@pytest.mark.anyio
async def test_zero_output_stream_teardown_skipped_when_pause_in_progress(monkeypatch):
    """用户主动停止（pause 进行中）+ 零产出流：池条目是「挂起可热恢复」凭据，
    不是失同步残留——不得调度拆除（拆除会丢 resume_from_pause 的暂停语义）。"""
    broadcasted: list[dict] = []
    teardowns: list[str] = []

    async def _fake_stream(**kwargs):
        return
        yield  # 零产出流

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

        @staticmethod
        def is_pause_in_progress(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)

    async def _probe(_sid):
        return True

    monkeypatch.setattr(team_helpers, "_runner_pool_has_running_team", _probe)
    monkeypatch.setattr(
        team_helpers,
        "_schedule_stale_running_entry_teardown",
        lambda _tm, sid: teardowns.append(sid),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "问",
    )

    errors = [e for e in broadcasted if e["event_type"] == "chat.error"]
    assert errors and "no output" in errors[0]["error"], "零产出 error 照常广播"
    assert teardowns == [], "pause 进行中不得拆除可热恢复的运行时"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "stream_task,runtime_active,pool_running,expect_teardown",
    [
        (True, False, True, False),  # 窗口内新流已在跑 → 不拆
        (False, True, True, False),  # 运行时已重新注册 → 不拆
        (False, False, False, False),  # 池条目已消失/落定 → 不拆
        (False, False, True, True),  # 仍是失同步残留 → 拆
    ],
)
async def test_stale_entry_teardown_reverifies_before_terminate(
        monkeypatch, stream_task, runtime_active, pool_running, expect_teardown
):
    """拆除回调执行前复核「此刻仍是那条失同步残留」：调度到执行之间隔着
    本流 finally 的收尾窗口，窗口内冷重建出的健康运行时不得误拆。"""
    import jiuwenswarm.server.runtime.agent_adapter.team_helpers as th

    terminated: list[str] = []

    class _Mgr:
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return stream_task

        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            return runtime_active

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            return False

        @staticmethod
        async def terminate_session_runtime(session_id: str, reason: str = "") -> bool:
            terminated.append(session_id)
            return True

    async def _probe(_sid):
        return pool_running

    monkeypatch.setattr(th, "_runner_pool_has_running_team", _probe)

    async def _driver():
        th._schedule_stale_running_entry_teardown(_Mgr(), "sess")

    driver = asyncio.create_task(_driver())
    await driver  # driver 完成 → done_callback 调度 _teardown
    await asyncio.sleep(0.05)
    assert bool(terminated) is expect_teardown


@pytest.mark.anyio
async def test_interact_bumps_user_turn_epoch(monkeypatch):
    """interact 是所有用户侧投递（追问/HITL 作答/人类成员回复/godview）的
    统一漏斗——作答型载荷（InteractiveInput/HumanAgentMessage）必须在投递
    被确认接受后推进用户轮次号：否则不经 process_team_message_stream 的
    恢复通道（如 swarmflow 人类成员回复 interface_deep.py 直调
    team_manager.interact）恢复后，HITL 挂起标记因 epoch 未推进永不解除；
    同时失败投递（not_active/runner_failed）不得推进 epoch——挂起期间一次
    失败投递会让 epoch != pending_interaction_turn 成立，同轮晚到
    final/delta 误清挂起标记，流末兜底给仍在等待作答的回合补带 error 的
    终态帧。（载荷类型维度的收窄——非作答载荷不 bump——由
    test_team_manager_registry.py::test_interact_bumps_user_turn_epoch_only_for_answer_payloads
    钉案。）"""
    from unittest.mock import AsyncMock

    from openjiuwen.agent_teams.interaction.payload import HumanAgentMessage

    from jiuwenswarm.agents.harness.team import team_manager as tm_mod
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    tm = TeamManager()
    monkeypatch.setattr(tm, "wait_for_resumable_runtime", AsyncMock(return_value=False))

    # 失败投递（运行时未激活）不推进轮次
    ok, reason = await tm.interact("sess-epoch", "x")
    assert ok is False and reason == "not_active"
    assert tm.user_turn_epoch("sess-epoch") == 0, "失败投递不得推进轮次号"

    # 作答型载荷被 Runner 运行时接受后才推进
    monkeypatch.setattr(tm, "is_runtime_active", lambda sid: True)
    monkeypatch.setattr(tm, "get_active_team_name", lambda sid: "demo-team")
    monkeypatch.setattr(tm, "update_model_capabilities", lambda *a, **k: None)
    monkeypatch.setattr(tm, "_refresh_active_team_trace", AsyncMock(return_value=None))
    monkeypatch.setattr(
        tm_mod.Runner, "interact_agent_team", AsyncMock(return_value=True)
    )

    answer = HumanAgentMessage(sender="user", target="corr-1", body="y")
    ok, reason = await tm.interact("sess-epoch", answer)
    assert ok is True and reason is None
    assert tm.user_turn_epoch("sess-epoch") == 1, "作答被接受才推进轮次"

    # Runner 侧失败（runner_failed）同样不推进（作答型载荷也不例外）
    monkeypatch.setattr(
        tm_mod.Runner, "interact_agent_team", AsyncMock(return_value=False)
    )
    ok, reason = await tm.interact("sess-epoch", answer)
    assert ok is False and reason == "runner_failed"
    assert tm.user_turn_epoch("sess-epoch") == 1, "runner 失败投递不得推进轮次号"


@pytest.mark.anyio
async def test_terminate_probes_runner_pool_before_early_exit(monkeypatch):
    """失同步形态（本地注册已清、Runner 池仍 RUNNING）下 terminate 不得
    静默早退"""
    from unittest.mock import AsyncMock

    import jiuwenswarm.server.runtime.agent_adapter.team_helpers as th
    from jiuwenswarm.agents.harness.team import team_manager as tm_mod
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    tm = TeamManager()
    stopped: list[str] = []

    async def _probe_true(_sid):
        return True

    monkeypatch.setattr(th, "_runner_pool_has_running_team", _probe_true)
    monkeypatch.setattr(tm, "_has_local_team_runtime", lambda sid: False)
    monkeypatch.setattr(tm, "_resolve_session_team_name", lambda sid: "demo-team")

    async def _fake_stop(sid, team, caller):
        stopped.append(team)
        return True

    monkeypatch.setattr(tm, "_stop_runner_team_runtime", _fake_stop)

    async def _fake_finalize(sid, caller):
        return None

    monkeypatch.setattr(tm, "_finalize_runtime_cleanup", _fake_finalize)
    monkeypatch.setattr(
        tm_mod.kv_cache_hooks, "dispatch_signal", AsyncMock(return_value=None)
    )

    result = await tm.terminate_session_runtime("sess-desync", reason="test")
    assert result is True
    assert stopped == ["demo-team"], "池有 RUNNING 残留时不得静默早退"

    async def _probe_false(_sid):
        return False

    monkeypatch.setattr(th, "_runner_pool_has_running_team", _probe_false)
    result = await tm.terminate_session_runtime("sess-clean", reason="test")
    assert result is False, "池干净才允许早退"


@pytest.mark.anyio
async def test_cancel_probes_runner_pool_before_early_exit(monkeypatch):
    """失同步形态（本地注册已清、Runner 池仍 RUNNING）下 cancel 不得静默
    早退——与 terminate 同规：早退闸门不探池会让下方按会话反查 team_name
    的停池兜底不可达，池条目残留。"""
    from unittest.mock import AsyncMock

    import jiuwenswarm.server.runtime.agent_adapter.team_helpers as th
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    tm = TeamManager()
    stopped: list[str] = []

    async def _probe_true(_sid):
        return True

    monkeypatch.setattr(th, "_runner_pool_has_running_team", _probe_true)
    monkeypatch.setattr(tm, "_has_local_team_runtime", lambda sid: False)
    monkeypatch.setattr(tm, "_resolve_session_team_name", lambda sid: "demo-team")

    async def _fake_stop(sid, team, caller):
        stopped.append(team)
        return True

    monkeypatch.setattr(tm, "_stop_runner_team_runtime", _fake_stop)

    async def _fake_stop_transport(sid):
        return None

    monkeypatch.setattr(tm, "_stop_runner_team_agent_transport", _fake_stop_transport)

    async def _fake_finalize(sid, caller):
        return None

    monkeypatch.setattr(tm, "_finalize_runtime_cleanup", _fake_finalize)

    result = await tm.cancel_session_runtime("sess-desync", reason="test")
    assert result is True
    assert stopped == ["demo-team"], "池有 RUNNING 残留时 cancel 不得静默早退"

    async def _probe_false(_sid):
        return False

    monkeypatch.setattr(th, "_runner_pool_has_running_team", _probe_false)
    result = await tm.cancel_session_runtime("sess-clean", reason="test")
    assert result is False, "池干净才允许早退"


@pytest.mark.anyio
async def test_terminate_resolves_team_name_from_runner_pool_when_local_missing(
        monkeypatch,
):
    """失同步残留形态下本地三源（active/pending/metadata）全空：terminate 必须
    按会话从 Runner 池反查 team_name 再停池——否则 _stop_runner_team_runtime
    被 team_name 空守卫跳过，拆除静默空转。"""
    from unittest.mock import AsyncMock

    import jiuwenswarm.server.runtime.agent_adapter.team_helpers as th
    from jiuwenswarm.agents.harness.team import team_manager as tm_mod
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    tm = TeamManager()
    stopped: list[str] = []

    async def _probe_true(_sid):
        return True

    monkeypatch.setattr(th, "_runner_pool_has_running_team", _probe_true)
    monkeypatch.setattr(tm, "_has_local_team_runtime", lambda sid: False)
    # 本地三源全空（失同步残留形态）
    monkeypatch.setattr(tm, "_resolve_session_team_name", lambda sid: None)

    # Runner 池条目自带 team_name（pool 以其为键），可按会话反查
    fake_pool = SimpleNamespace(
        teams_for_session=AsyncMock(
            return_value=[SimpleNamespace(team_name="pool-team")]
        )
    )
    monkeypatch.setattr(
        tm_mod,
        "_runner_team_runtime_manager",
        lambda _runner: SimpleNamespace(pool=fake_pool),
    )

    async def _fake_stop(sid, team, caller):
        stopped.append(team)
        return True

    monkeypatch.setattr(tm, "_stop_runner_team_runtime", _fake_stop)
    monkeypatch.setattr(tm, "_finalize_runtime_cleanup", AsyncMock(return_value=None))
    monkeypatch.setattr(
        tm_mod.kv_cache_hooks, "dispatch_signal", AsyncMock(return_value=None)
    )

    result = await tm.terminate_session_runtime("sess-orphan", reason="test")
    assert result is True
    assert stopped == ["pool-team"], "本地三源全空时须从池反查 team_name 停池"

    # 池反查也落空（池已空）：停池跳过但清理照常，拆除结果由调用侧
    # 后置探池观测（_teardown 的 incomplete 告警）
    fake_pool.teams_for_session = AsyncMock(return_value=[])
    stopped.clear()
    result = await tm.terminate_session_runtime("sess-empty", reason="test")
    assert result is True
    assert stopped == [], "池反查不到时不调用停池"


@pytest.mark.anyio
async def test_stale_entry_teardown_warns_when_pool_entry_survives(monkeypatch):
    """terminate 报成功但池条目仍在 = 拆除目标未达成：必须告警留痕（不自旋
    重试，下一问零产出分支会再调度）；terminate 早退 False（条目在探池到
    拆除之间已落定）= 竞态良性，只记 info 不告警。"""
    from unittest.mock import MagicMock

    import jiuwenswarm.server.runtime.agent_adapter.team_helpers as th

    class _Mgr:
        def __init__(self, terminate_result: bool) -> None:
            self._terminate_result = terminate_result

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return False

        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            return False

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            return False

        async def terminate_session_runtime(
                self, session_id: str, reason: str = ""
        ) -> bool:
            return self._terminate_result

    async def _probe_true(_sid):
        return True

    monkeypatch.setattr(th, "_runner_pool_has_running_team", _probe_true)
    logger_spy = MagicMock()
    monkeypatch.setattr(th, "logger", logger_spy)

    async def _drive(mgr) -> None:
        async def _driver():
            th._schedule_stale_running_entry_teardown(mgr, "sess")

        driver = asyncio.create_task(_driver())
        await driver  # driver 完成 → done_callback 调度 _teardown
        await asyncio.sleep(0.05)

    def _warnings() -> list[str]:
        return [
            c.args[0] % c.args[1:] if len(c.args) > 1 else str(c.args[0])
            for c in logger_spy.warning.call_args_list
            if c.args
        ]

    # terminate True 但池条目仍在 → 拆除未遂告警
    await _drive(_Mgr(terminate_result=True))
    assert any("teardown incomplete" in m for m in _warnings()), (
        "terminate 后池条目仍在须告警（拆除目标未达成）"
    )

    # terminate False（竞态良性落定）→ 不告警
    logger_spy.reset_mock()
    await _drive(_Mgr(terminate_result=False))
    assert not any("teardown incomplete" in m for m in _warnings()), (
        "条目竞态落定（terminate False）是良性，不得告警"
    )


@pytest.mark.anyio
async def test_hitl_pending_flag_survives_same_turn_late_final(monkeypatch):
    """同一暂停轮 ask 之后晚到的带正文 final（轮次号未推进）不得清除
    挂起标记——否则流末强制兜底会给「挂起待作答」的回合补带 error 的终态帧。
    """
    broadcasted: list[dict] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="ask", payload={}, role=TeamRole.LEADER)
        # 同一轮内晚到的带正文 final（leader 先输出正文再调提问工具的乱序形态）
        yield SimpleNamespace(type="answer", payload="正文", role=TeamRole.LEADER)
        await asyncio.sleep(0.05)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "ask":
            return {
                "event_type": "chat.ask_user_question",
                "request_id": "q1",
                "questions": [{"question": "继续吗？"}],
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)

    # settle 路径必须真实到点运行，否则「零终态」无法区分「挂起标记保住」
    # 与「settle 压根没跑」（假绿）：桩落定=True + 静默窗 0.01s（流在 final
    # 后 sleep 0.05s，窗口必到点）——若轮次号门被回退（final 误清标记），
    # settle 会补出终态，断言即红。
    async def _settled_true(_cid, _sid):
        return True

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled_true)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess",
        SimpleNamespace(team_name="demo-team"),
        "问",
    )

    terminals = [
        e
        for e in broadcasted
        if e["event_type"] == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals == [], "挂起待作答的回合不得被补任何终态（同轮晚到 final 不算恢复）"


@pytest.mark.anyio
async def test_team_completed_clean_when_leader_recovered_after_error(monkeypatch):
    """防误杀：leader chat.error 之后有实质正文产出（已恢复），
    team.completed 的收尾帧不得携带 error。"""
    broadcasted: list[dict] = []
    detail = "[181001] model call failed, reason: transient"

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
            },
            role=TeamRole.LEADER,
        )
        # leader 恢复产出实质正文 → 错误史应被清除
        yield SimpleNamespace(
            type="llm_output",
            payload={"content": "已恢复，继续执行"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="team.completed",
            payload={"member_count": 0, "task_count": 0},
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-recover",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    completions = [
        event
        for event in broadcasted
        if event.get("event_type") == "chat.processing_status"
           and event.get("is_complete") is True
    ]
    assert len(completions) == 1
    assert "error" not in completions[0]


@pytest.mark.anyio
async def test_team_chat_error_persisted_as_non_terminal_warning(monkeypatch):
    """团队 chat.error（leader/成员）广播之外必须落盘，带 warning=True
    非终态标记——否则重启后"本轮曾出错"留痕蒸发；成员错误附 member_name 归因。"""
    broadcasted: list[dict] = []
    persisted: list[dict] = []
    detail = "[181001] model call failed, reason: transient"

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={"type": "task_failed", "data": [{"type": "text", "text": detail}]},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="controller_output",
            payload={"type": "task_failed", "data": [{"type": "text", "text": detail}]},
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(
        team_helpers,
        "append_history_record",
        lambda **kw: persisted.append(kw),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-warn-persist",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    error_records = [r for r in persisted if r.get("event_type") == "chat.error"]
    assert len(error_records) == 2
    assert all(r["extra"].get("warning") is True for r in error_records)
    assert all(detail in r["content"] for r in error_records)
    assert all(r["mode"] == "team" for r in error_records)
    # 成员错误带归因，leader 不带
    assert any(r["extra"].get("member_name") == "analyst" for r in error_records)
    assert any("member_name" not in r["extra"] for r in error_records)


@pytest.mark.anyio
async def test_leader_death_probe_survives_member_death_frame(monkeypatch):
    """leader 重试耗尽挂探针后，成员的死讯帧（同流紧随到达）不得污染
    探针活性基线——修复前 received_chunks 计数含成员帧，探针误判"有活动"放弃，
    回合零终态帧、前端误标"已完成"。修复后活性只数 leader 帧，探针照常判死。"""
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_SEC", 0.02)
    broadcasted: list[dict] = []
    detail = "[181001] model call failed, reason: APIConnectionError"
    stream_open = asyncio.Event()

    async def _fake_stream(**kwargs):
        # leader 耗尽
        yield SimpleNamespace(
            type="controller_output",
            payload={"type": "task_failed", "data": [{"type": "text", "text": detail}]},
            role=TeamRole.LEADER,
        )
        # 成员的死讯帧紧随（同流，修复前会把 received_chunks 基线冲掉）
        yield SimpleNamespace(
            type="controller_output",
            payload={"type": "task_failed", "data": [{"type": "text", "text": detail}]},
            role=TeamRole.TEAMMATE,
            source_member="frontend-dev",
        )
        # 长寿命流不结束：等测试放行（真实场景流跨轮次存活）
        await stream_open.wait()

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return True

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: None)

    consumer = asyncio.create_task(
        _TeamHelpersTestApi.consume_stream_with_query(
            "web",
            "sess-probe-member-death",
            SimpleNamespace(team_name="demo-team"),
            "hello",
        )
    )
    await asyncio.sleep(0.3)  # 覆盖探针窗口（0.02s）+ 余量
    stream_open.set()
    await consumer

    terminal = [
        event
        for event in broadcasted
        if event.get("event_type") == "chat.processing_status" and event.get("is_complete") is True
    ]
    assert any("181001" in str(event.get("error") or "") for event in terminal)


@pytest.mark.anyio
async def test_consume_stream_with_query_does_not_final_teammate_task_failed(monkeypatch):
    broadcasted: list[dict] = []
    detail = (
        "[181001] model call failed, reason: openAI API async stream error: "
        "BadRequestError: deepseek-v4-X is invalid, use deepseek-v4-pro or deepseek-v4-flash"
    )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={
                "type": "task_failed",
                "data": [{"type": "text", "text": detail}],
            },
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-teammate-error",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    assert [event["event_type"] for event in broadcasted] == [
        "chat.processing_status",
        "chat.error",
        "chat.processing_status",
        "team.completed",
    ]
    assert "deepseek-v4-X" in broadcasted[1]["error"]
    assert broadcasted[1]["role"] == TeamRole.TEAMMATE.value
    assert broadcasted[1]["member_name"] == "analyst"
    # 规则 2：成员失败且流末零终态 → finally 强制补带 error 的
    # 终态帧（成员错误不入 round_unrecovered_error，用通用不明状态文案）
    terminal = broadcasted[2]
    assert terminal["is_processing"] is False
    assert terminal["is_complete"] is True
    assert terminal.get("error")


def test_extract_query_directives_strips_hide_dm_prefix_and_flags():
    cleaned, hide_dm, debug = _TeamHelpersTestApi.extract_query_directives(
        "/hide_dm please summarize"
    )
    assert hide_dm is True
    assert debug is False
    assert cleaned == "please summarize"


@pytest.mark.anyio
async def test_consume_stream_with_query_deduplicates_ask_user_questions(monkeypatch):
    broadcasted: list[dict] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "request_id": "tool-ask-1",
                "questions": [{"question": "请选择", "header": "选择", "options": []}],
            },
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "request_id": "tool-ask-1",
                "questions": [{"question": "请选择", "header": "选择", "options": []}],
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcasted, fake_mgr),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-ask-dedupe",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    ask_events = [
        event
        for event in broadcasted
        if event.get("event_type") == "chat.ask_user_question"
    ]
    assert len(ask_events) == 1
    assert ask_events[0]["request_id"] == "tool-ask-1"


def test_extract_query_directives_ignores_non_prefix():
    cleaned, hide_dm, debug = _TeamHelpersTestApi.extract_query_directives(
        "/hide_dmsomething else"
    )
    assert hide_dm is False
    assert debug is False
    assert cleaned == "/hide_dmsomething else"


def test_extract_query_directives_handles_bare_hide_dm():
    cleaned, hide_dm, debug = _TeamHelpersTestApi.extract_query_directives("/hide_dm")
    assert hide_dm is True
    assert debug is False
    assert cleaned == ""


@pytest.mark.anyio
async def test_consume_stream_with_query_propagates_hide_dm_to_monitor(monkeypatch):
    captured: dict[str, object] = {}

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="team.runtime_ready",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "demo-team",
                "activation_kind": "create",
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            captured["team_name"] = team_name
            captured["session_id"] = session_id
            captured["hide_dm"] = hide_dm
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            pass

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(
                team_name: str,
                session_id: str,
                channel_id: str,
        ) -> None:
            pass

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(team_helpers, "_broadcast_event", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda session_id: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-hide-dm",
        SimpleNamespace(team_name="demo-team"),
        "hello",
        round_id=1,
        envs={"hide_dm": True},
    )

    assert captured == {
        "team_name": "demo-team",
        "session_id": "sess-hide-dm",
        "hide_dm": True,
    }


@pytest.mark.anyio
async def test_handle_team_slash_command_requires_skill_name_for_bare_evolve():
    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve",
    )

    assert result == {
        "output": "请补充 Skill 名称：`/evolve <skill_name> [user_query]`",
        "result_type": "error",
    }


@pytest.mark.anyio
async def test_handle_team_slash_command_submits_evolve_request_without_intent(tmp_path):
    skills_dir = _write_team_skill(tmp_path, "demo-skill")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve demo-skill",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "followup"
    assert result["action"] == "run_evolve_followup"
    assert result["skill_name"] == "demo-skill"
    assert "prepare_skill_evolution" in result["followup_prompt"]
    assert 'subject={"kind": "swarm-skill", "name": "demo-skill"}' in result["followup_prompt"]
    assert 'user_intent=""' in result["followup_prompt"]


@pytest.mark.anyio
async def test_handle_team_slash_command_submits_explicit_evolve_request(tmp_path):
    skills_dir = _write_team_skill(tmp_path, "demo-skill")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve demo-skill improve review flow",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "followup"
    assert result["action"] == "run_evolve_followup"
    assert result["skill_name"] == "demo-skill"
    assert "prepare_skill_evolution" in result["followup_prompt"]
    assert 'subject={"kind": "swarm-skill", "name": "demo-skill"}' in result["followup_prompt"]
    assert "improve review flow" in result["followup_prompt"]


@pytest.mark.anyio
async def test_handle_team_slash_command_uses_regular_skill_subject_kind(tmp_path):
    skills_dir = _write_regular_skill(tmp_path, "regular-skill")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve regular-skill improve review flow",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "followup"
    assert result["action"] == "run_evolve_followup"
    assert result["skill_name"] == "regular-skill"
    assert 'subject={"kind": "skill", "name": "regular-skill"}' in result["followup_prompt"]
    assert "swarm-skill" not in result["followup_prompt"]


@pytest.mark.anyio
async def test_handle_team_slash_command_returns_agent_driven_followup_for_xlsx(tmp_path):
    user_intent = "没有特殊要求时格式尽量简洁，如果使用颜色也需要保持美观"
    skills_dir = _write_team_skill(tmp_path, "xlsx")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        f"/evolve xlsx {user_intent}",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["action"] == "run_evolve_followup"
    assert result["skill_name"] == "xlsx"
    assert result["result_type"] == "followup"
    assert user_intent in result["followup_prompt"]


@pytest.mark.anyio
async def test_handle_team_slash_command_reports_missing_skill(tmp_path):
    skills_dir = str(tmp_path / "team-workspace" / "skills")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve demo-skill improve review flow",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "error"
    assert "未找到 Skill 'demo-skill'" in result["output"]


@pytest.mark.anyio
async def test_handle_team_slash_command_simplify_reports_noop(tmp_path):
    skills_dir = _write_team_skill(tmp_path, "demo-skill")

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-simplify",
        "/evolve_simplify demo-skill",
        skills_dir=skills_dir,
    )

    assert result == {
        "output": "Skill 'demo-skill' 暂无演进经验，无需整理。",
        "result_type": "answer",
    }


@pytest.mark.anyio
async def test_handle_team_slash_command_lists_regular_skill_records(tmp_path):
    skills_dir = _write_regular_skill(
        tmp_path,
        "regular-skill",
        records=[_evolution_record("Improve regular retry flow")],
    )

    result = await _TeamHelpersTestApi.handle_team_slash_command(
        "web",
        "sess-team-evolve",
        "/evolve_list regular-skill",
        skills_dir=skills_dir,
    )

    assert result is not None
    assert result["result_type"] == "answer"
    assert 'Skill "regular-skill"' in result["output"]
    assert "Improve regular retry flow" in result["output"]


# ---------------------------------------------------------------------------
# WorkflowMonitorHandler integration tests
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_ensure_monitor_handlers_creates_workflow_handler_when_swarmflow_enabled(monkeypatch):
    """creates a WorkflowMonitorHandler and registers it when enable_swarmflow=True."""
    registered_handlers: dict[str, object] = {}
    channel_id = "web"
    session_id = "sess-wf-int"
    team_name = "demo-team"

    class _FakeMonitor:
        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def workflow_events(self):
            return
            yield

        async def events(self):
            return
            yield

    class _FakeRunner:
        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, **kwargs):
            return _FakeMonitor()

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_monitor(sid: str):
            return None

        @staticmethod
        def register_monitor(sid: str, handler: object) -> None:
            pass

        @staticmethod
        def get_workflow_handler(sid: str):
            return registered_handlers.get(sid)

        @staticmethod
        def register_workflow_handler(sid: str, handler: object) -> None:
            registered_handlers[sid] = handler

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _FakeManager())

    consume_calls: list[tuple] = []

    async def _fake_consume_wf(cid, sid, handler):
        consume_calls.append((cid, sid, handler))

    async def _fake_consume_monitor(cid, sid, handler):
        pass

    monkeypatch.setattr(team_helpers, "_consume_workflow_events", _fake_consume_wf)
    monkeypatch.setattr(team_helpers, "_consume_monitor_events", _fake_consume_monitor)

    await team_helpers.ensure_monitor_handlers_for_active_runtime(
        channel_id, session_id, team_name, enable_swarmflow=True,
    )

    wf_handler = registered_handlers.get(session_id)
    assert wf_handler is not None
    assert wf_handler.session_id == session_id
    assert wf_handler.is_running is True

    await asyncio.sleep(0)
    assert len(consume_calls) == 1
    assert consume_calls[0][0] == channel_id
    assert consume_calls[0][1] == session_id


@pytest.mark.anyio
async def test_ensure_monitor_handlers_skips_workflow_handler_when_swarmflow_disabled(monkeypatch):
    """not create WorkflowMonitorHandler when enable_swarmflow=False (the default)."""
    registered_wf_handlers: dict[str, object] = {}
    channel_id = "web"
    session_id = "sess-no-swarmflow"
    team_name = "demo-team"

    class _FakeMonitor:
        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def events(self):
            return
            yield

    class _FakeRunner:
        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, **kwargs):
            return _FakeMonitor()

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def get_monitor(sid: str):
            return None

        @staticmethod
        def register_monitor(sid: str, handler: object) -> None:
            pass

        @staticmethod
        def get_workflow_handler(sid: str):
            return registered_wf_handlers.get(sid)

        @staticmethod
        def register_workflow_handler(sid: str, handler: object) -> None:
            registered_wf_handlers[sid] = handler

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _FakeManager())
    monkeypatch.setattr(team_helpers, "_consume_monitor_events", lambda *a: None)

    await team_helpers.ensure_monitor_handlers_for_active_runtime(
        channel_id, session_id, team_name, enable_swarmflow=False,
    )

    assert registered_wf_handlers.get(session_id) is None


@pytest.mark.anyio
async def test_consume_workflow_events_broadcasts_raw_for_tui(monkeypatch):
    """On the TUI channel _consume_workflow_events broadcasts workflow.updated as-is."""
    broadcasted: list[dict[str, object]] = []
    event = {
        "event_type": "workflow.updated",
        "session_id": "sess-wf-consume",
        "workflow": {"name": "test-flow", "status": "running"},
    }

    class _FakeWorkflowHandler:
        is_running = True

        async def events(self):
            yield event

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))

    handler = _FakeWorkflowHandler()
    await _TeamHelpersTestApi.consume_workflow_events(
        "tui", "sess-wf-consume", handler,
    )

    assert broadcasted == [event]


@pytest.mark.anyio
async def test_consume_workflow_events_converts_to_team_events_for_web(monkeypatch):
    """On a web channel _consume_workflow_events converts workflow.updated into team events."""
    broadcasted: list[dict[str, object]] = []
    event = {
        "event_type": "workflow.updated",
        "session_id": "sess-wf-web",
        "workflow": {
            "id": "run-9",
            "name": "test-flow",
            "status": "running",
            "phases": [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "running",
                    "agents": [
                        {"id": "researcher-1", "name": "researcher", "status": "running"}
                    ],
                }
            ],
        },
    }

    class _FakeWorkflowHandler:
        is_running = True

        async def events(self):
            yield event

    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))

    handler = _FakeWorkflowHandler()
    await _TeamHelpersTestApi.consume_workflow_events(
        "web", "sess-wf-web", handler,
    )

    # No raw workflow.updated leaks to web; only team.* envelopes.
    assert broadcasted
    assert all(e["event_type"] in ("team.member", "team.task") for e in broadcasted)
    types = [e["event"]["type"] for e in broadcasted]
    assert "team.task.claimed" in types
    assert "team.member.spawned" in types


@pytest.mark.anyio
async def test_consume_stream_with_query_calls_ensure_workflow_handler_after_runtime_ready(monkeypatch):
    """After runtime_ready, calls ensure_workflow_handler_for_active_runtime if a team_agent is available."""
    calls: list[str] = []

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="team.runtime_ready",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "demo-team",
                "activation_kind": "create",
            },
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    def _record_add_event_listener(cb):
        calls.append("add_event_listener")

    fake_team_agent = SimpleNamespace()
    fake_team_agent.add_event_listener = _record_add_event_listener

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            calls.append(f"commit:{session_id}:{team_name}")

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(**kwargs) -> None:
            calls.append("hooks")

        @staticmethod
        def resolve_team_agent(session_id: str):
            return fake_team_agent

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            calls.append("register_workflow_handler")

        @staticmethod
        def register_stream_task(session_id: str, task: asyncio.Task) -> None:
            calls.append("register_stream_task")

    async def _fake_monitor(*args, **kwargs):
        calls.append("ensure_monitor_handlers")

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _FakeManager())
    monkeypatch.setattr(team_helpers, "_broadcast_event", _noop_broadcast)
    monkeypatch.setattr(team_helpers, "sync_team_identity_metadata", lambda **kw: calls.append("sync"))
    monkeypatch.setattr(team_helpers, "ensure_monitor_handlers_for_active_runtime", _fake_monitor)
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **kw: calls.append("watcher"))
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda sid: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kw: None)
    monkeypatch.setattr(team_helpers, "_consume_workflow_events", lambda *a: None)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-wf-ready",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    # The merged function is called once for both monitor and workflow handler
    assert "ensure_monitor_handlers" in calls


class _CancellableStreamTask:
    """Minimal asyncio.Task stand-in: supports done/cancel/await like production code expects."""

    def __init__(self, *, cancelled: list[str], session_id: str) -> None:
        self._cancelled = cancelled
        self._session_id = session_id
        self._done = False

    def done(self) -> bool:
        return self._done

    def cancel(self) -> None:
        self._done = True

    def __await__(self):
        async def _finish() -> None:
            if self._done:
                self._cancelled.append(self._session_id)
                raise asyncio.CancelledError()
            await asyncio.Event().wait()

        return _finish().__await__()


def _make_cancellable_stream_task(*, cancelled: list[str], session_id: str) -> _CancellableStreamTask:
    return _CancellableStreamTask(cancelled=cancelled, session_id=session_id)


@pytest.mark.anyio
async def test_try_finish_cron_team_stream_cancels_background_task(monkeypatch):
    """Cron waiter should end the team stream once workflow completes and leader reports."""
    _CronFakeManager.reset()
    channel_id = "tui"
    session_id = "sess-cron-finish"
    waiter_key = (channel_id, session_id)

    cancelled: list[str] = []
    processing_done: list[dict[str, object]] = []

    _CronFakeManager._stream_tasks[session_id] = _make_cancellable_stream_task(
        cancelled=cancelled, session_id=session_id,
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _CronFakeManager)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(processing_done),
    )

    _TeamHelpersTestApi.seed_cron_team_waiter(waiter_key, "cron-job-1:123")

    _TeamHelpersTestApi.try_finish_cron_team_stream(
        channel_id,
        session_id,
        {
            "event_type": "chat.final",
            "content": "最终报告即将生成，请稍候。",
            "rid": 7,
        },
    )
    _TeamHelpersTestApi.try_finish_cron_team_stream(
        channel_id,
        session_id,
        {
            "event_type": "workflow.updated",
            "workflow": {"status": "completed"},
        },
    )
    await asyncio.sleep(0)
    assert cancelled == []

    _TeamHelpersTestApi.try_finish_cron_team_stream(
        channel_id,
        session_id,
        {
            "event_type": "chat.final",
            "content": "## 审查完成\n\n最终建议: approve",
            "rid": 7,
        },
    )
    await asyncio.sleep(0)

    assert cancelled == [session_id]
    assert processing_done[-1]["event_type"] == "chat.processing_status"
    assert processing_done[-1]["is_processing"] is False
    _TeamHelpersTestApi.clear_cron_team_waiter(waiter_key)


@pytest.mark.anyio
async def test_try_finish_cron_team_stream_on_leader_final_without_team_completed(monkeypatch):
    """Harness teams may emit chat.final without team.completed."""
    _CronFakeManager.reset()
    channel_id = "tui"
    session_id = "sess-cron-final-only"
    waiter_key = (channel_id, session_id)

    cancelled: list[str] = []
    processing_done: list[dict[str, object]] = []

    _CronFakeManager._stream_tasks[session_id] = _make_cancellable_stream_task(
        cancelled=cancelled, session_id=session_id,
    )
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda cid: _CronFakeManager)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(processing_done),
    )
    monkeypatch.setattr(team_helpers, "_CRON_DELEGATION_GRACE_SECONDS", 0.0)

    _TeamHelpersTestApi.seed_cron_team_waiter(waiter_key, "cron-job-2:456")

    _TeamHelpersTestApi.try_finish_cron_team_stream(
        channel_id,
        session_id,
        {
            "event_type": "chat.final",
            "content": "## GLM vs DeepSeek\n\n对比汇总完成。",
            "rid": 3,
        },
    )
    await asyncio.sleep(0.05)

    assert cancelled == [session_id]
    assert processing_done[-1]["event_type"] == "chat.processing_status"
    assert processing_done[-1]["is_processing"] is False
    _TeamHelpersTestApi.clear_cron_team_waiter(waiter_key)


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_broadcasts_member_and_task_status(monkeypatch):
    broadcast_events: list[dict] = []

    class _FakeMonitorHandler:
        @staticmethod
        async def get_team_snapshot():
            return {
                "team_id": "team-snapshot-test",
                "members": [
                    {"member_id": "agent1", "status": "ready"},
                    {"member_id": "agent2", "status": "busy"},
                ],
                "tasks": [
                    {"task_id": "task-1", "status": "completed", "assignee": "agent1"},
                    {"task_id": "task-2", "status": "in_progress", "assignee": "agent2"},
                ],
            }

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

        @staticmethod
        def get_member_status_last_seen(session_id: str):
            # 快照帧只发「有广播记录且构成合法迁移」的成员——
            # 喂合法边 busy→ready / ready→busy
            return {"agent1": "busy", "agent2": "ready"}

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snapshot-test")

    # Verify member snapshots
    member_events = [e for e in broadcast_events if e.get("event_type") == "team.member"]
    assert len(member_events) == 2
    assert member_events[0]["event"]["member_id"] == "agent1"
    assert member_events[0]["event"]["old_status"] == "busy"
    assert member_events[0]["event"]["new_status"] == "ready"
    assert member_events[1]["event"]["member_id"] == "agent2"
    assert member_events[1]["event"]["old_status"] == "ready"
    assert member_events[1]["event"]["new_status"] == "busy"

    # Verify task snapshots
    task_events = [e for e in broadcast_events if e.get("event_type") == "team.task"]
    assert len(task_events) == 2
    assert task_events[0]["event"]["task_id"] == "task-1"
    assert task_events[0]["event"]["status"] == "completed"
    assert task_events[1]["event"]["task_id"] == "task-2"
    assert task_events[1]["event"]["status"] == "in_progress"


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_noop_when_no_monitor(monkeypatch):
    broadcast_events: list[dict] = []

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return None

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )

    await team_helpers._broadcast_team_state_snapshot("web", "sess-no-monitor")
    assert broadcast_events == []


@pytest.mark.anyio
async def test_broadcast_team_state_snapshot_task_event_carries_title_content_and_flags(monkeypatch):
    """The ``team.task.status_snapshot`` event must carry title/content and, when
    the snapshot task dict carries truncation flags (added by
    ``get_team_snapshot`` in T2.1), pass them through via ``t.get(...)`` so they
    are present ONLY when the field was actually truncated (absent otherwise)."""
    broadcast_events: list[dict] = []

    long_title = "T" * 542  # > 512 → truncated
    short_content = "do the research"  # ≤ 512 → not truncated

    class _FakeMonitorHandler:
        @staticmethod
        async def get_team_snapshot():
            # Mirror the shape produced by TeamMonitorHandler.get_team_snapshot
            # after T2.1: title truncated + flags, content plain (no flags).
            return {
                "team_id": "team-snap-trunc",
                "members": [],
                "tasks": [
                    {
                        "task_id": "task-trunc",
                        "team_name": "team-snap-trunc",
                        "title": "T" * 512 + "…(truncated, total 542 chars)",
                        "title_truncated": True,
                        "title_original_size": 542,
                        "content": short_content,
                        "status": "in_progress",
                        "assignee": "agent1",
                        "updated_at": None,
                    },
                    {
                        "task_id": "task-plain",
                        "team_name": "team-snap-trunc",
                        "title": "plain title",
                        "content": "plain content",
                        "status": "completed",
                        "assignee": None,
                        "updated_at": None,
                    },
                ],
            }

    class _FakeManager:
        @staticmethod
        def get_monitor_handler(session_id: str):
            return _FakeMonitorHandler()

        @staticmethod
        def get_member_status_last_seen(session_id: str):
            return {}

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        _broadcast_recorder(broadcast_events),
    )
    # _persist_team_history_event hits a real DB path; stub it to a no-op so
    # the test stays isolated (production call unchanged).
    monkeypatch.setattr(team_helpers, "_persist_team_history_event", lambda *args, **kwargs: None)

    await team_helpers._broadcast_team_state_snapshot("web", "sess-snap-trunc")

    task_events = [e for e in broadcast_events if e.get("event_type") == "team.task"]
    assert len(task_events) == 2

    # Truncated task: title/content ride along, flags ride along (present).
    trunc_evt = task_events[0]["event"]
    assert trunc_evt["type"] == "team.task.status_snapshot"
    assert trunc_evt["task_id"] == "task-trunc"
    assert trunc_evt["title"] == "T" * 512 + "…(truncated, total 542 chars)"
    assert trunc_evt["content"] == short_content
    assert trunc_evt["title_truncated"] is True
    assert trunc_evt["title_original_size"] == 542
    # content was NOT truncated in the source dict, so the source has no
    # content_* flag keys. The broadcast uses ``t.get(...)`` (per spec) so
    # the event carries them as ``None`` (falsy) — the frontend treats them
    # as optional/truthy, so None is equivalent to "not truncated".
    assert trunc_evt["content_truncated"] is None
    assert trunc_evt["content_original_size"] is None
    # Non-body fields still present.
    assert trunc_evt["status"] == "in_progress"
    assert trunc_evt["assignee"] == "agent1"

    # Plain task: title/content ride along; flag keys present as None (t.get
    # on a source dict that omits them). Frontend reads truthiness → falsy.
    plain_evt = task_events[1]["event"]
    assert plain_evt["task_id"] == "task-plain"
    assert plain_evt["title"] == "plain title"
    assert plain_evt["content"] == "plain content"
    assert plain_evt["title_truncated"] is None
    assert plain_evt["title_original_size"] is None
    assert plain_evt["content_truncated"] is None
    assert plain_evt["content_original_size"] is None


# ---------------------------------------------------------------------------
# swarmflow workflow.updated -> web team.member / team.task conversion
# ---------------------------------------------------------------------------


def _wf_event(phases: list[dict], *, run_id: str = "run-1", name: str = "wf") -> dict:
    return {
        "event_type": "workflow.updated",
        "session_id": "sess-wf",
        "workflow": {"id": run_id, "name": name, "phases": phases},
    }


def test_workflow_updated_to_team_events_ignores_non_workflow_events():
    out = team_helpers._workflow_updated_to_team_events(
        {"event_type": "team.member", "event": {}}, "sess-wf", {}, {}, set()
    )
    assert out == []


def test_workflow_updated_to_team_events_planned_phase_creates_task():
    seen_phase, seen_agent, spawned = {}, {}, set()
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event([{"id": "planning-1", "name": "planning", "status": "planned"}]),
        "sess-wf",
        seen_phase,
        seen_agent,
        spawned,
    )
    assert len(out) == 1
    ev = out[0]
    assert ev["event_type"] == "team.task"
    assert ev["session_id"] == "sess-wf"
    assert ev["event"]["type"] == "team.task.created"
    assert ev["event"]["task_id"] == "run-1:planning-1"
    assert ev["event"]["title"] == "planning"
    assert ev["event"]["team_id"] == "wf"


def test_workflow_updated_to_team_events_running_agent_spawns_member_and_claims_task():
    seen_phase, seen_agent, spawned = {}, {}, set()
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "running",
                    "agents": [
                        {"id": "researcher-1", "name": "researcher", "status": "running"}
                    ],
                }
            ]
        ),
        "sess-wf",
        seen_phase,
        seen_agent,
        spawned,
    )
    types = [e["event"]["type"] for e in out]
    assert "team.task.claimed" in types
    assert "team.member.spawned" in types
    member = next(e for e in out if e["event"]["type"] == "team.member.spawned")
    assert member["event"]["member_id"] == "run-1:researcher-1"
    assert member["event"]["name"] == "researcher"
    # running agent should not also emit a status_changed
    assert "team.member.status_changed" not in types


def test_workflow_updated_to_team_events_dedups_repeated_running_delta():
    seen_phase, seen_agent, spawned = {}, {}, set()
    phases = [
        {
            "id": "planning-1",
            "name": "planning",
            "status": "running",
            "agents": [{"id": "researcher-1", "name": "researcher", "status": "running"}],
        }
    ]
    first = team_helpers._workflow_updated_to_team_events(
        _wf_event(phases), "sess-wf", seen_phase, seen_agent, spawned
    )
    assert first  # first delta emits events
    # Same delta again (e.g. another agent_started re-includes the running phase)
    second = team_helpers._workflow_updated_to_team_events(
        _wf_event(phases), "sess-wf", seen_phase, seen_agent, spawned
    )
    assert second == []  # no status change -> nothing re-emitted


def test_workflow_updated_to_team_events_agent_completed_changes_member_status():
    seen_phase, seen_agent, spawned = {}, {}, set()
    # First: agent running
    team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "running",
                    "agents": [{"id": "researcher-1", "name": "researcher", "status": "running"}],
                }
            ]
        ),
        "sess-wf",
        seen_phase,
        seen_agent,
        spawned,
    )
    # Then: agent completed, phase completed
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "planning-1",
                    "name": "planning",
                    "status": "completed",
                    "agents": [{"id": "researcher-1", "name": "researcher", "status": "completed"}],
                }
            ]
        ),
        "sess-wf",
        seen_phase,
        seen_agent,
        spawned,
    )
    types = [e["event"]["type"] for e in out]
    assert "team.task.completed" in types
    status_changed = next(e for e in out if e["event"]["type"] == "team.member.status_changed")
    assert status_changed["event"]["member_id"] == "run-1:researcher-1"
    assert status_changed["event"]["new_status"] == "completed"
    assert status_changed["event"]["old_status"] == "running"
    # already spawned -> no second spawn
    assert "team.member.spawned" not in types


def test_workflow_updated_to_team_events_first_sight_terminal_spawns_then_status():
    seen_phase, seen_agent, spawned = {}, {}, set()
    out = team_helpers._workflow_updated_to_team_events(
        _wf_event(
            [
                {
                    "id": "exec-1",
                    "name": "execution",
                    "status": "failed",
                    "agents": [{"id": "coder-1", "name": "coder", "status": "failed"}],
                }
            ]
        ),
        "sess-wf",
        seen_phase,
        seen_agent,
        spawned,
    )
    member_types = [e["event"]["type"] for e in out if e["event_type"] == "team.member"]
    assert member_types == ["team.member.spawned", "team.member.status_changed"]
    task = next(e for e in out if e["event_type"] == "team.task")
    assert task["event"]["type"] == "team.task.cancelled"


def test_persist_team_file_monitor_roots_replaces_stale_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    """_persist_team_file_monitor_roots 应替换旧 root,而非累积合并。"""
    written: list[dict[str, Any]] = []
    write_kwargs: list[dict[str, Any]] = []

    def _fake_read_metadata(session_id: str, cache_bust: bool = False) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "team_file_monitor_roots": ["/old/stale/workspace"],
        }

    def _fake_enqueue_write(
            session_id: str, metadata: dict[str, Any], **kwargs: Any
    ) -> None:
        written.append(metadata)
        write_kwargs.append(kwargs)

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._read_metadata",
        _fake_read_metadata,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._enqueue_write",
        _fake_enqueue_write,
    )
    fake_home = Path("/team/home/unit-team")
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.team_home",
        lambda name: fake_home,
    )
    # independent_member_workspace 内部调用 openjiuwen 的 get_openjiuwen_home(),
    # 无法被 team_home patch 覆盖,这里显式 patch 以保持测试路径稳定。
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.independent_member_workspace",
        lambda name: fake_home / f"{name}_workspace",
    )

    team_spec = SimpleNamespace(
        team_name="unit-team",
        workspace=SimpleNamespace(root_path="/team/home/unit-team/team-workspace"),
        agents={
            "worker": SimpleNamespace(
                workspace=SimpleNamespace(root_path="/team/home/unit-team/workspaces/worker_workspace"),
            ),
        },
    )
    team_helpers._persist_team_file_monitor_roots("sess-1", team_spec)

    assert len(written) == 1
    persisted_roots = written[0]["team_file_monitor_roots"]
    # 旧 root 应被清除
    assert "/old/stale/workspace" not in persisted_roots
    # 新 root 应包含 team-workspace 和 member workspace(路径经 resolve 归一化)
    home = fake_home.resolve()
    assert str(home / "team-workspace") in persisted_roots
    assert str(home / "workspaces") in persisted_roots
    # session_id 经 _safe_segment sanitize(此处 "sess-1" 无特殊字符,保持原样)
    assert str(home / "sessions" / "sess-1" / "worktrees") in persisted_roots
    assert str(home / "workspaces" / "worker_workspace") in persisted_roots
    # 漏洞4修复: independent_member_workspace 路径也应被收集
    assert str(home / "worker_workspace") in persisted_roots
    assert write_kwargs[0]["sync_write"] is True
    assert write_kwargs[0]["preserve_pin_fields"] is True


def test_persist_team_file_monitor_roots_noop_when_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """当 roots 未变化时不应触发写盘。"""
    written: list[dict[str, Any]] = []
    fake_home = Path("/team/home/unit-team")

    expected_roots = [
        str(fake_home.resolve() / "team-workspace"),
        str(fake_home.resolve() / "workspaces"),
        str(fake_home.resolve() / "sessions" / "sess-1" / "worktrees"),
        str(fake_home.resolve() / "workspaces" / "worker_workspace"),
        # 漏洞4修复: independent_member_workspace 路径
        str(fake_home.resolve() / "worker_workspace"),
    ]

    def _fake_read_metadata(session_id: str, cache_bust: bool = False) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "team_file_monitor_roots": list(expected_roots),
        }

    def _fake_enqueue_write(
            session_id: str, metadata: dict[str, Any], **kwargs: Any
    ) -> None:
        written.append(metadata)

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._read_metadata",
        _fake_read_metadata,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._enqueue_write",
        _fake_enqueue_write,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.team_home",
        lambda name: fake_home,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.independent_member_workspace",
        lambda name: fake_home / f"{name}_workspace",
    )

    team_spec = SimpleNamespace(
        team_name="unit-team",
        workspace=SimpleNamespace(root_path="/team/home/unit-team/team-workspace"),
        agents={
            "worker": SimpleNamespace(
                workspace=SimpleNamespace(root_path="/team/home/unit-team/workspaces/worker_workspace"),
            ),
        },
    )
    team_helpers._persist_team_file_monitor_roots("sess-1", team_spec)

    assert len(written) == 0


def test_persist_member_final_output_writes_attributed_history(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """teammate chat.final 按 member_name 归因落盘；无归属/非 final 不写。"""
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kw: persisted.append(kw)
    )

    team_helpers._persist_member_final_output(
        "web", "s1",
        {"event_type": "chat.final", "member_name": "member1", "content": "骨架完成"},
    )
    assert len(persisted) == 1
    assert persisted[0]["extra"]["member_name"] == "member1"
    assert persisted[0]["content"] == "骨架完成"
    assert persisted[0]["mode"] == "team"
    assert persisted[0]["event_type"] == "chat.final"

    # 无 member_name（leader/无归属）不落
    team_helpers._persist_member_final_output(
        "web", "s1", {"event_type": "chat.final", "content": "leader 正文"}
    )
    # 非 chat.final 不落
    team_helpers._persist_member_final_output(
        "web", "s1", {"event_type": "chat.delta", "member_name": "member1", "content": "增量"}
    )
    assert len(persisted) == 1


def test_persist_team_history_event_accepts_p2p_message_with_full_content(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """team.message p2p/broadcast 入白名单，正文保留全文（不落盘截断）。"""
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kw: persisted.append(kw)
    )

    team_helpers._persist_team_history_event(
        "web", "s1",
        {
            "event_type": "team.message",
            "event": {
                "type": "team.message.p2p",
                "from_member": "member1",
                "to_member": "member2",
                "content": "x" * 600,
            },
        },
    )
    assert len(persisted) == 1
    assert persisted[0]["event_type"] == "team.message"
    saved_content = persisted[0]["extra"]["event"]["content"]
    assert saved_content == "x" * 600
    assert not saved_content.endswith("…")


def test_persist_team_history_event_rejects_non_whitelisted_message_types(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非 p2p/broadcast 的 team.message 子类型仍不落盘。"""
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kw: persisted.append(kw)
    )

    team_helpers._persist_team_history_event(
        "web", "s1",
        {"event_type": "team.message", "event": {"type": "team.message.notice", "from_member": "m1"}},
    )
    assert persisted == []


def test_persist_member_tool_event_writes_attributed_history(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成员工具事件按 member_name 归因落盘；结果超 512 截断；无归属不落。"""
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kw: persisted.append(kw)
    )

    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_result",
            "member_name": "member1",
            "tool_name": "read_file",
            "tool_call_id": "call-1",
            "result": "r" * 600,
        },
    )
    assert len(persisted) == 1
    rec = persisted[0]
    assert rec["event_type"] == "chat.tool_result"
    assert rec["extra"]["member_name"] == "member1"
    assert rec["extra"]["tool_name"] == "read_file"
    assert rec["extra"]["tool_call_id"] == "call-1"
    assert rec["content"].endswith("…")
    assert len(rec["content"]) == 513

    # tool_call 同样落（开始相位）
    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_call",
            "member_name": "member1",
            "tool_call": {"tool_name": "write_file", "tool_id": "call-2"},
        },
    )
    assert len(persisted) == 2
    assert persisted[1]["event_type"] == "chat.tool_call"

    # 无 member_name（leader 工具帧）不落
    team_helpers._persist_member_tool_event(
        "web", "s1",
        {"event_type": "chat.tool_result", "tool_name": "read_file", "result": "x"},
    )
    assert len(persisted) == 2


def test_persist_member_tool_event_extracts_tool_paths(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """路径字段在 content 截断前提取入 extra.tool_paths（不截断）。

    write_file 入参的 content 全文必超 512 被截断成残缺 JSON，前端概览面板
    的产物提取依赖 tool_paths 旁路。call 相位从 args（dict/JSON 字符串）、
    result 相位从 repr 文本正则提取。
    """
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kw: persisted.append(kw)
    )

    # call 相位：dict 入参
    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_call",
            "member_name": "member1",
            "tool_call": {
                "tool_name": "write_file",
                "tool_call_id": "call-1",
                "arguments": {
                    "file_path": "D:\\xiaoyiwork\\tank-battle\\index.html",
                    "content": "<html>" + "x" * 600,
                },
            },
        },
    )
    # call 相位：JSON 字符串入参（含 files 数组）
    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_call",
            "member_name": "member1",
            "tool_call": {
                "tool_name": "read_file",
                "tool_call_id": "call-2",
                "arguments": '{"files": ["a/b.md", "c.txt"], "query": "无关文本"}',
            },
        },
    )
    # result 相位：repr 文本里的 'file_path': '...'
    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_result",
            "member_name": "member1",
            "tool_name": "write_file",
            "tool_call_id": "call-1",
            "result": "success=True data={'file_path': 'D:/xiaoyiwork/tank-battle/index.html', 'bytes_written': 28876} error=None",
        },
    )
    # 无路径字段 → 不带 tool_paths 键
    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_call",
            "member_name": "member1",
            "tool_call": {"tool_name": "view_task", "tool_call_id": "call-3", "arguments": {"action": "list"}},
        },
    )

    assert len(persisted) == 4
    assert persisted[0]["extra"]["tool_paths"] == ["D:\\xiaoyiwork\\tank-battle\\index.html"]
    assert persisted[1]["extra"]["tool_paths"] == ["a/b.md", "c.txt"]
    assert persisted[2]["extra"]["tool_paths"] == ["D:/xiaoyiwork/tank-battle/index.html"]
    assert "tool_paths" not in persisted[3]["extra"]


def test_persist_member_tool_event_preserves_dehydrated_raw_output(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kw: persisted.append(kw)
    )
    raw_output = {
        "content": "Image file read: D:/images/a.jpg",
        "multimodal": [{
            "type": "image_ref",
            "path": "D:/images/a.jpg",
            "mime_type": "image/jpeg",
        }],
    }

    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_result",
            "member_name": "member1",
            "tool_name": "read_file",
            "tool_call_id": "call-image",
            "result": raw_output["content"],
            "raw_output": raw_output,
        },
    )

    assert persisted[0]["content"] == raw_output["content"]
    assert persisted[0]["extra"]["raw_output"] == raw_output


def test_persist_member_tool_event_slims_large_raw_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """大结构化 raw_output 落盘前必须裁剪：长文本/嵌套大字段剥离，image_ref 保留。"""
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kw: persisted.append(kw)
    )
    big_text = "x" * 5000
    raw_output = {
        "content": big_text,
        "multimodal": [{
            "type": "image_ref",
            "path": "D:/images/a.jpg",
            "mime_type": "image/jpeg",
            "bytes": 12345,
        }],
        "extra_nested": {"long_field": big_text, "count": 3},
    }

    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_result",
            "member_name": "member1",
            "tool_name": "read_file",
            "tool_call_id": "call-big",
            "result": "Image file read: D:/images/a.jpg",
            "raw_output": raw_output,
        },
    )

    slim = persisted[0]["extra"]["raw_output"]
    # image_ref 完整保留
    assert slim["multimodal"] == raw_output["multimodal"]
    # 长文本字段被剥离
    assert "content" not in slim
    assert slim["extra_nested"] == {"count": 3}
    # 落盘体积远小于原始
    import json as _json
    assert len(_json.dumps(slim)) < 512


def test_persist_member_tool_event_omits_raw_output_when_fully_slimmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """raw_output 全是大文本时裁剪为 None，extra 不再写入该字段。"""
    persisted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        team_helpers, "append_history_record", lambda **kw: persisted.append(kw)
    )
    raw_output = {"content": "y" * 100000, "stdout": "z" * 100000}

    team_helpers._persist_member_tool_event(
        "web", "s1",
        {
            "event_type": "chat.tool_result",
            "member_name": "member1",
            "tool_name": "bash",
            "tool_call_id": "call-text",
            "result": "truncated",
            "raw_output": raw_output,
        },
    )

    assert "raw_output" not in persisted[0]["extra"]


class _RecordingTeamManager(_InactiveTeamRuntimeManagerMixin):
    """记录 broadcast_event 的测试管理器（finally 段需要的 runtime 清理方法置空）。"""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict] = []

    def broadcast_event(self, session_id: str, event: dict) -> None:
        self.events.append(event)

    @staticmethod
    def get_monitor_handler(session_id: str):
        return None

    @staticmethod
    def clear_pending_runtime(session_id: str) -> None:
        pass

    @staticmethod
    def clear_active_runtime(session_id: str) -> None:
        pass

    @staticmethod
    def resolve_team_agent(session_id: str):
        return None


def _completion_chunk(output: str):
    """leader 轮末 controller_output/task_completion chunk（parse 会丢弃它）。"""
    return SimpleNamespace(
        type="controller_output",
        payload=SimpleNamespace(
            type="task_completion",
            data=[SimpleNamespace(data={"output": output, "result_type": "answer"})],
        ),
        role=None,
    )


@pytest.mark.asyncio
async def test_plain_text_round_emits_final_and_finishes_stream_early(monkeypatch):
    """纯文本回合（无团队事件）——leader task_completion 合成 chat.final
    （内容为本轮累计正文），广播回合完成信号后即时收尾（trailing chunk 不再处理）。"""
    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        if getattr(chunk, "type", None) == "content_chunk":
            return {"event_type": "chat.delta", "content": chunk.payload["content"]}
        return None  # task_completion 被 parse 丢弃（生产行为）

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="content_chunk", payload={"content": "你好"}, role=None)
        yield _completion_chunk("你好")
        # 收尾后的 trailing chunk：不应再被广播（验证 break）
        yield SimpleNamespace(type="content_chunk", payload={"content": "不应出现"}, role=None)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-plain", SimpleNamespace(team_name="spec-team"), "你好",
    )

    deltas = [e for e in manager.events if e.get("event_type") == "chat.delta"]
    assert [e.get("content") for e in deltas] == ["你好"]
    finals = [e for e in manager.events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1
    assert finals[0]["content"] == "你好"
    assert finals[0].get("role") == "leader"
    complete = [
        e for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete")
    ]
    assert complete, "纯文本回合应广播回合完成信号"


@pytest.mark.asyncio
async def test_workflow_round_does_not_break_early(monkeypatch):
    """工作流回合（本轮已有团队事件）：chat.final 照广播但不提前断流——
    leader 总结后成员仍可能有收尾消息（实测成员确认晚于主理人总结到达）。"""
    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "content_chunk":
            return {"event_type": "chat.delta", "content": chunk.payload["content"]}
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        # 团队事件先行（成员 spawn/状态）——本回合标 seen，不触发即时收尾
        yield SimpleNamespace(
            type="team.member",
            payload={},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(type="content_chunk", payload={"content": "总结"}, role=None)
        yield _completion_chunk("总结")
        # 工作流回合不提前断：leader 总结后的成员消息仍应送达
        yield SimpleNamespace(
            type="content_chunk",
            payload={"content": "成员收尾"},
            role=TeamRole.TEAMMATE,
        )

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-wf", SimpleNamespace(team_name="spec-team"), "做个任务",
    )

    deltas = [e for e in manager.events if e.get("event_type") == "chat.delta"]
    assert [e.get("content") for e in deltas] == ["总结", "成员收尾"]


@pytest.mark.asyncio
async def test_native_final_suppresses_completion_synthesis(monkeypatch):
    """leader 答案以 answer chunk（原生 chat.final）与 task_completion（同文全文）
    两种形态各到一次——合成兜底在「本周期已发原生 final」时必须跳过，
    否则同文双发；下一周期无原生 final 时合成仍应生效
    （周期标记已复位）。"""
    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None  # task_completion 被 parse 丢弃（生产行为）

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        # 团队事件先行（防纯文本回合即时收尾提前断流，干扰断言）
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        # 周期一：原生 final + 同文 task_completion → 只应广播一次 final
        yield SimpleNamespace(type="answer", payload="同文答案", role=None)
        yield _completion_chunk("同文答案")
        # 周期二：无原生 final → 合成兜底仍应生效（验证周期标记已复位）
        yield _completion_chunk("第二轮只有 completion")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-dup", SimpleNamespace(team_name="spec-team"), "问",
    )

    finals = [e for e in manager.events if e.get("event_type") == "chat.final"]
    assert [e.get("content") for e in finals] == ["同文答案", "第二轮只有 completion"]


def _llm_output_chunk(text: str):
    """leader 正文流式 chunk（parse 转 chat.delta，不产生原生 final）。"""
    return SimpleNamespace(type="llm_output", payload=text, role=None)


def _answer_chunk(text: str):
    """leader 答案的原生"正式帧"（parse 转原生 chat.final）。"""
    return SimpleNamespace(type="answer", payload=text, role=None)


@pytest.mark.asyncio
async def test_late_native_final_same_text_dropped(monkeypatch):
    """task_completion 先于 answer 原生帧到达——
    合成兜底先行（bubble_seq=0），迟到的同文原生 final 必须丢弃
    （不广播、不占泡序号），否则同文双发开两卡 + 历史同 id 双写。"""
    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "llm_output":
            return {"event_type": "chat.delta", "content": chunk.payload}
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None  # task_completion 被 parse 丢弃（生产行为）

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        # 团队事件先行（防纯文本回合即时收尾提前断流，干扰断言）
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        # 实证顺序：正文 delta → task_completion → answer 原生帧
        yield _llm_output_chunk("同文答案")
        yield _completion_chunk("同文答案")
        yield _answer_chunk("同文答案")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-late-native", SimpleNamespace(team_name="spec-team"), "问",
    )

    finals = [e for e in manager.events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1
    assert finals[0]["content"] == "同文答案"
    assert finals[0]["bubble_seq"] == 0


@pytest.mark.asyncio
async def test_late_native_final_different_text_passes(monkeypatch):
    """迟到原生帧与合成文本不同（轮末真重新生成）→ 正常放行开新卡。"""

    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield _completion_chunk("答案A")
        yield _answer_chunk("答案B-重新生成")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-regen", SimpleNamespace(team_name="spec-team"), "问",
    )

    finals = [e for e in manager.events if e.get("event_type") == "chat.final"]
    assert [e.get("content") for e in finals] == ["答案A", "答案B-重新生成"]
    assert [e.get("bubble_seq") for e in finals] == [0, 1]


@pytest.mark.asyncio
async def test_retry_hint_chunk_dropped_from_business_stream(monkeypatch):
    """agent-core 自愈重试的可见化提示帧（llm_output + payload.retrying）不进
    业务流：不广播为 chat.delta、不计入 leader_round_text（防 "[Retry N/10]"
    文本污染合成 final 与成员子聊天框）。"""

    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "llm_output":
            payload = chunk.payload
            return {
                "event_type": "chat.delta",
                "content": payload.get("content") if isinstance(payload, dict) else payload,
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        # 重试提示帧（生产形态：llm_output + retrying 标记）
        yield SimpleNamespace(
            type="llm_output",
            payload={
                "content": "\n\n[Retry 1/10] [181001] model call failed, reason: ...\n\n",
                "retrying": True,
                "attempt": 1,
            },
            role=TeamRole.LEADER,
        )
        # 正常正文
        yield SimpleNamespace(type="llm_output", payload={"content": "正常正文"}, role=TeamRole.LEADER)
        yield _completion_chunk("正常正文")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-retry-hint", SimpleNamespace(team_name="spec-team"), "问",
    )

    deltas = [e for e in manager.events if e.get("event_type") == "chat.delta"]
    assert [e.get("content") for e in deltas] == ["正常正文"]
    finals = [e for e in manager.events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1
    assert "[Retry" not in finals[0]["content"]


@pytest.mark.asyncio
async def test_retry_hint_chunk_broadcast_as_retry_status(monkeypatch):
    """retrying 帧不进文本业务流，但改道 chat.retry_status 广播（
    重试过程可见——attempt/max_attempts/error 结构化下发，不污染 delta/final）。"""

    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "llm_output":
            payload = chunk.payload
            return {
                "event_type": "chat.delta",
                "content": payload.get("content") if isinstance(payload, dict) else payload,
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="llm_output",
            payload={
                "content": "[Retry 3/10] [181001] model call failed",
                "retrying": True,
                "attempt": 3,
                "max_attempts": 10,
            },
            role=TeamRole.LEADER,
        )
        yield _completion_chunk("正文")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-retry-status", SimpleNamespace(team_name="spec-team"), "问",
    )

    retry_events = [e for e in manager.events if e.get("event_type") == "chat.retry_status"]
    assert len(retry_events) == 1
    assert retry_events[0]["attempt"] == 3
    assert retry_events[0]["max_attempts"] == 10
    assert "181001" in retry_events[0]["error"]
    # 不污染文本通道
    deltas = [e for e in manager.events if e.get("event_type") == "chat.delta"]
    assert all("[Retry" not in str(e.get("content") or "") for e in deltas)


@pytest.mark.asyncio
async def test_multi_speech_double_completion_single_card_each(monkeypatch):
    """每发言 = [task_completion ×2, answer 原生帧]——每次发言只留一张卡（合成帧），
    同文迟到原生均丢弃，泡序号连续不跳号。"""

    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        for text in ("发言一", "发言二"):
            yield _completion_chunk(text)
            yield _completion_chunk(text)
            yield _answer_chunk(text)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-multi-speech", SimpleNamespace(team_name="spec-team"), "问",
    )

    finals = [e for e in manager.events if e.get("event_type") == "chat.final"]
    assert [e.get("content") for e in finals] == ["发言一", "发言二"]
    assert [e.get("bubble_seq") for e in finals] == [0, 1]


class _ProbeFakeMonitorHandler:
    """get_team_snapshot 的可编程 fake：members 由测试随时改。"""

    def __init__(self, members: list[dict] | None = None) -> None:
        self._members = members or []

    async def get_team_snapshot(self):
        return {"members": list(self._members), "tasks": [], "team_id": "t"}


class _ProbeFakeManager:
    """leader 轮死亡探针的最小 TeamManager fake。"""

    def __init__(self, stream_alive: bool = True, monitor_handler=None) -> None:
        self._stream_alive = stream_alive
        self._monitor_handler = monitor_handler

    def has_stream_task(self, _session_id: str) -> bool:
        return self._stream_alive

    def get_monitor_handler(self, _session_id: str):
        return self._monitor_handler


def _make_probe_arbiter(broadcasted: list[dict]) -> RoundTerminalArbiter:
    """探针/看门狗直调测试的最小裁决器（design/team/24 接线后终态由裁决器
    发帧）：终态帧落入 broadcasted（与旧 broadcast 注入的断言面一致）。"""

    async def _rec(payload: dict) -> None:
        broadcasted.append(payload)

    async def _unsettled():
        return None

    return RoundTerminalArbiter(
        session_id="s1",
        round_id=1,
        broadcast=_rec,
        settled_check=_unsettled,
        has_stream_task=lambda: True,
        is_pause_in_progress=lambda: False,
        mark_round_terminal=lambda: None,
        clear_round_terminal=lambda: None,
    )


@pytest.mark.asyncio
async def test_leader_round_death_probe_fires_on_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    """错误后窗口内零产出且无收尾信号 → 补发 processing_status(error) 终态。"""
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_SEC", 0.02)
    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda _cid: _ProbeFakeManager(stream_alive=True)
    )
    broadcasted: list[dict] = []
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    arbiter = _make_probe_arbiter(broadcasted)

    task = team_helpers._schedule_leader_round_death_probe(
        "desktop",
        "s1",
        1,
        error_text="[181001] model call failed",
        liveness=lambda: 10,
        completion_signals=lambda: 0,
        previous=None,
        propose=arbiter.propose,
    )
    await task
    assert len(broadcasted) == 1
    event = broadcasted[0]
    assert event["event_type"] == "chat.processing_status"
    assert event["is_processing"] is False
    assert event["is_complete"] is True
    assert event["error"] == "[181001] model call failed"


@pytest.mark.asyncio
async def test_leader_round_death_probe_skipped_when_recovered(monkeypatch: pytest.MonkeyPatch) -> None:
    """窗口内有产出（重试成功）→ 不补终态。"""
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_SEC", 0.02)
    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda _cid: _ProbeFakeManager(stream_alive=True)
    )
    broadcasted: list[dict] = []
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    arbiter = _make_probe_arbiter(broadcasted)

    chunks = {"n": 10}

    async def _produce() -> None:
        await asyncio.sleep(0.005)
        chunks["n"] = 11

    producer = asyncio.create_task(_produce())
    task = team_helpers._schedule_leader_round_death_probe(
        "desktop",
        "s1",
        1,
        error_text="err",
        liveness=lambda: chunks["n"],
        completion_signals=lambda: 0,
        previous=None,
        propose=arbiter.propose,
    )
    await asyncio.gather(task, producer)
    assert broadcasted == []


@pytest.mark.asyncio
async def test_leader_round_death_probe_skipped_when_round_completed(monkeypatch: pytest.MonkeyPatch) -> None:
    """窗口内已有回合收尾信号（completed 增长）→ 不补终态（防误杀已完成回合）。"""
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_SEC", 0.02)
    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda _cid: _ProbeFakeManager(stream_alive=True)
    )
    broadcasted: list[dict] = []
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    arbiter = _make_probe_arbiter(broadcasted)

    signals = {"n": 0}

    async def _complete() -> None:
        await asyncio.sleep(0.005)
        signals["n"] = 1

    completer = asyncio.create_task(_complete())
    task = team_helpers._schedule_leader_round_death_probe(
        "desktop",
        "s1",
        1,
        error_text="err",
        liveness=lambda: 10,
        completion_signals=lambda: signals["n"],
        previous=None,
        propose=arbiter.propose,
    )
    await asyncio.gather(task, completer)
    assert broadcasted == []


@pytest.mark.asyncio
async def test_leader_round_death_probe_skipped_when_stream_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """流已终结（回合完成/被停）→ 不补终态。"""
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_SEC", 0.02)
    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda _cid: _ProbeFakeManager(stream_alive=False)
    )
    broadcasted: list[dict] = []
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    arbiter = _make_probe_arbiter(broadcasted)

    task = team_helpers._schedule_leader_round_death_probe(
        "desktop",
        "s1",
        1,
        error_text="err",
        liveness=lambda: 10,
        completion_signals=lambda: 0,
        previous=None,
        propose=arbiter.propose,
    )
    await task
    assert broadcasted == []


@pytest.mark.asyncio
async def test_leader_round_death_probe_reschedule_cancels_previous(monkeypatch: pytest.MonkeyPatch) -> None:
    """连续错误重调度：旧探针被取消，只有新探针可能生效。"""
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_SEC", 0.02)
    monkeypatch.setattr(
        team_helpers, "get_team_manager", lambda _cid: _ProbeFakeManager(stream_alive=True)
    )
    broadcasted: list[dict] = []
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    arbiter = _make_probe_arbiter(broadcasted)

    first = team_helpers._schedule_leader_round_death_probe(
        "desktop", "s1", 1,
        error_text="第一次", liveness=lambda: 10, completion_signals=lambda: 0, previous=None,
        propose=arbiter.propose,
    )
    second = team_helpers._schedule_leader_round_death_probe(
        "desktop", "s1", 1,
        error_text="第二次", liveness=lambda: 10, completion_signals=lambda: 0, previous=first,
        propose=arbiter.propose,
    )
    await asyncio.gather(first, second, return_exceptions=True)
    assert first.done()
    # 只有第二次调度的探针可能广播（第一次未启动即被取消）
    assert len(broadcasted) <= 1
    if broadcasted:
        assert broadcasted[0]["error"] == "第二次"


@pytest.mark.asyncio
async def test_leader_round_death_probe_waits_while_members_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    """有成员在途工作 → 不补终态：先广播"团队仍在运行"等待警告并续探；
    成员全部落定后下一次醒来才补终态。"""
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_SEC", 0.02)
    handler = _ProbeFakeMonitorHandler(
        [{"member_id": "m1", "status": "busy", "execution_status": "running"}]
    )
    monkeypatch.setattr(
        team_helpers, "get_team_manager",
        lambda _cid: _ProbeFakeManager(stream_alive=True, monitor_handler=handler),
    )
    broadcasted: list[dict] = []
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    arbiter = _make_probe_arbiter(broadcasted)

    async def _settle() -> None:
        await asyncio.sleep(0.025)  # 第一次醒来（busy→警告+续探）之后落定
        handler._members = [{"member_id": "m1", "status": "ready", "execution_status": "idle"}]

    settler = asyncio.create_task(_settle())
    task = team_helpers._schedule_leader_round_death_probe(
        "desktop",
        "s1",
        1,
        error_text="[181001] model call failed",
        liveness=lambda: 10,
        completion_signals=lambda: 0,
        previous=None,
        propose=arbiter.propose,
    )
    await asyncio.gather(task, settler)

    warnings = [e for e in broadcasted if e.get("event_type") == "chat.error"]
    terminals = [e for e in broadcasted if e.get("event_type") == "chat.processing_status"]
    assert len(warnings) == 1
    assert "团队仍在运行" in warnings[0]["error"]
    assert warnings[0]["rid"] == 1
    assert len(terminals) == 1
    assert terminals[0]["is_complete"] is True
    assert terminals[0]["error"] == "[181001] model call failed"
    # 广播顺序：先等待警告，后终态
    assert broadcasted.index(warnings[0]) < broadcasted.index(terminals[0])
    # 终态发射点统一复位（原 on_fired 回调语义收编进裁决器）：
    # 错误史已清，再提案不携带陈旧 error
    assert arbiter._ledger.unrecovered_error is None
    assert arbiter.completion_signals == 1


@pytest.mark.asyncio
async def test_leader_round_death_probe_extension_cap_forces_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """成员永忙（卡死）→ 续探上限兜底：超过上限仍补终态，轮次不永挂；
    等待警告只在首次续探广播一次。"""
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_SEC", 0.02)
    monkeypatch.setattr(team_helpers, "_LEADER_ROUND_DEATH_PROBE_MAX_EXTENSIONS", 2)
    handler = _ProbeFakeMonitorHandler(
        [{"member_id": "m1", "status": "busy", "execution_status": "running"}]
    )
    monkeypatch.setattr(
        team_helpers, "get_team_manager",
        lambda _cid: _ProbeFakeManager(stream_alive=True, monitor_handler=handler),
    )
    broadcasted: list[dict] = []
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted))
    arbiter = _make_probe_arbiter(broadcasted)

    task = team_helpers._schedule_leader_round_death_probe(
        "desktop",
        "s1",
        1,
        error_text="err",
        liveness=lambda: 10,
        completion_signals=lambda: 0,
        previous=None,
        propose=arbiter.propose,
    )
    await task

    warnings = [e for e in broadcasted if e.get("event_type") == "chat.error"]
    terminals = [e for e in broadcasted if e.get("event_type") == "chat.processing_status"]
    assert len(warnings) == 1
    assert len(terminals) == 1
    assert terminals[0]["is_complete"] is True


@pytest.mark.asyncio
async def test_count_in_flight_members_status_and_exec(monkeypatch: pytest.MonkeyPatch) -> None:
    """busy 状态或执行中状态（starting/running/completing）均计为在途；
    快照不可用（无 monitor handler / 返回 None）按 0，退化为补终态的旧行为。"""
    handler = _ProbeFakeMonitorHandler([
        {"member_id": "m1", "status": "ready", "execution_status": "idle"},
        {"member_id": "m2", "status": "busy", "execution_status": "idle"},
        {"member_id": "m3", "status": "ready", "execution_status": "running"},
        {"member_id": "m4", "status": "paused", "execution_status": "idle"},
    ])
    monkeypatch.setattr(
        team_helpers, "get_team_manager",
        lambda _cid: _ProbeFakeManager(stream_alive=True, monitor_handler=handler),
    )
    assert await team_helpers._count_in_flight_members("desktop", "s1") == 2

    monkeypatch.setattr(
        team_helpers, "get_team_manager",
        lambda _cid: _ProbeFakeManager(stream_alive=True),
    )
    assert await team_helpers._count_in_flight_members("desktop", "s1") == 0


@pytest.mark.anyio
async def test_process_team_message_stream_create_failure_terminal_error(monkeypatch):
    """团队建立失败（如 .team 挂载 WinError 183）：终帧必须是携带 chat.error 的
    is_complete 帧——gateway_normalize 将其转换为 failed 终帧。
    旧实现：错误帧非终态 + 补 payload=None 空终帧 → e2a.complete succeeded，
    前端把建立失败的回合记成"已完成"。"""

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            return False

        @staticmethod
        async def get_swarm_enriched_team_spec(**kwargs):
            raise OSError("[WinError 183] 当文件已存在时，无法创建该文件")

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: _FakeManager())

    request = SimpleNamespace(
        session_id="sess-team-create-fail",
        request_id="req-create-fail",
        channel_id="web",
        metadata=None,
    )

    chunks = []
    async for chunk in team_helpers.process_team_message_stream(request, {"query": "hi"}, object()):
        chunks.append(chunk)

    assert len(chunks) == 1
    assert chunks[0].payload["event_type"] == "chat.error"
    assert "WinError 183" in chunks[0].payload["error"]
    assert chunks[0].is_complete is True


@pytest.mark.anyio
async def test_team_retry_notice_broadcast_but_not_persisted(monkeypatch):
    """重试通知（"模型调用异常…第 N 次重试"）是过程不是结果：广播照发（前端
    扫光条），但不落盘——否则一次重试一条留痕，刷新后警告聚合计数失真。"""
    broadcasted: list[dict] = []
    persisted: list[dict] = []
    notice = "模型调用异常，将在 0.5 秒后进行第 1 次重试（共 2 次）"
    real_error = "[181001] model call failed, reason: stream timeout"

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="controller_output",
            payload={"type": "task_failed", "data": [{"type": "text", "text": notice}]},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="controller_output",
            payload={"type": "task_failed", "data": [{"type": "text", "text": real_error}]},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted, fake_mgr))
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: persisted.append(kw))

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-retry-notice-filter",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    # 两条都广播（进行中扫光条）
    error_broadcasts = [e for e in broadcasted if e.get("event_type") == "chat.error"]
    assert len(error_broadcasts) == 2
    # 只有真实错误落盘，重试通知不落
    error_records = [r for r in persisted if r.get("event_type") == "chat.error"]
    assert len(error_records) == 1
    assert real_error in error_records[0]["content"]


@pytest.mark.anyio
async def test_team_retry_notice_flag_prevents_persistence(monkeypatch):
    """结构化标记优先：chat.error 带 retry_notice=True 时无论文案如何都不落盘
    （openjiuwen rail 文案改动不击穿过滤链）；无标记时回退文案匹配。"""
    broadcasted: list[dict] = []
    persisted: list[dict] = []
    flagged = " Completely reworded notice "  # 文案不含任何关键词

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(
            type="error",
            payload={"error": flagged, "retry_notice": True},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="error",
            payload={"error": "模型调用异常，将在 0.5 秒后进行第 1 次重试（共 2 次）"},
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="error",
            payload={"error": "[181001] model call failed, reason: real failure"},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            pass

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            pass

    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: fake_mgr)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder(broadcasted, fake_mgr))
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kw: persisted.append(kw))

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-retry-flag-filter",
        SimpleNamespace(team_name="demo-team"),
        "hello",
    )

    error_records = [r for r in persisted if r.get("event_type") == "chat.error"]
    assert len(error_records) == 1
    assert "real failure" in error_records[0]["content"]


class _StallFakeMonitorHandler:
    """停摆看门狗的可编程快照 fake：members/tasks 由测试给出。"""

    def __init__(self, members: list[dict] | None = None, tasks: list[dict] | None = None) -> None:
        self._members = members or []
        self._tasks = tasks or []

    async def get_team_snapshot(self):
        return {"members": list(self._members), "tasks": list(self._tasks), "team_id": "t"}


def _install_stall_watchdog_fakes(monkeypatch: pytest.MonkeyPatch, broadcasted: list[dict], handler) -> None:
    # 看门狗已抽为独立模块 team_stall_watchdog：常量/get_team_manager 打在那里，
    # broadcast 由调用点注入（不反向 import team_helpers，防循环依赖）
    monkeypatch.setattr(team_stall_watchdog, "TEAM_STALL_WATCHDOG_SEC", 0.02)
    # 新增的“进度数据连续不可用”门限也压到 3 窗口：默认 6×0.02s 与 0.12s
    # sleep 恰好相等，会让终端帧落入调度竞态（flaky）。
    monkeypatch.setattr(
        team_stall_watchdog,
        "TEAM_PROGRESS_UNAVAILABLE_TERMINAL_WINDOWS",
        3,
    )

    # 默认 DB 对照确认“零在途 + 有一项 pending”：停摆类用例走 DB 确认通道，
    # 不再依赖旧的“DB 不可用 → live-only 立即判死”语义。
    # 形状与生产 team_progress_snapshot_db 一致：四元组，第 4 位是 DB roster
    # 成员数（看门狗用 *extra 兼容旧 3 元 fake）。
    async def _db_confirmed(_cid, _sid):
        return (0, 1, False, 0)

    monkeypatch.setattr(
        team_stall_watchdog,
        "team_progress_snapshot_db",
        _db_confirmed,
    )
    monkeypatch.setattr(
        team_stall_watchdog,
        "get_team_manager",
        lambda _cid: _ProbeFakeManager(stream_alive=True, monitor_handler=handler),
    )


@pytest.mark.asyncio
async def test_team_stall_watchdog_fires_after_confirmed_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    """leader 静默 + 有未终态任务 + 零在途成员，连续两窗口成立 → 补失败终态（OPT-41）。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-stall", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    terminals = [
        e for e in broadcasted
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete")
    ]
    assert len(terminals) == 1
    assert "停摆" in terminals[0]["error"]


@pytest.mark.asyncio
async def test_team_stall_watchdog_quiet_when_members_in_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    """有成员在途工作（busy/执行中）→ 不停摆、不补终态。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(
        members=[{"member_id": "m1", "status": "busy", "execution_status": "running"}],
        tasks=[{"task_id": "t1", "status": "pending"}],
    )
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-busy", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_quiet_when_no_pending_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """任务全部终态（或本轮无任务）→ 不停摆（完成检测缺口不属本看门狗职责）。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "completed"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-done", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_resets_on_stream_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    """窗口间有流帧活动 → 停摆计数重置，不补终态。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)
    chunks = [0]

    async def _bump():
        # 持续活动（每 0.025s 一帧）：每个窗口都能看到新帧 → 停摆计数恒重置
        while True:
            await asyncio.sleep(0.025)
            chunks[0] += 1

    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-active", 1, liveness=lambda: chunks[0], completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    bumper = asyncio.create_task(_bump())
    await asyncio.sleep(0.12)
    task.cancel()
    bumper.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_quiet_when_members_starting(monkeypatch: pytest.MonkeyPatch) -> None:
    """成员在拉起/重启途中（status=starting/restarting，拉起链可超 90s）→ 算在途，
    不误判停摆（"成员还在跑却被判死"主场景）。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(
        members=[
            {"member_id": "m1", "status": "starting", "execution_status": "idle"},
            {"member_id": "m2", "status": "restarting", "execution_status": "idle"},
        ],
        tasks=[{"task_id": "t1", "status": "pending"}],
    )
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-starting", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_quiet_when_recent_task_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    """窗口内有任务流转（updated_at 新鲜）= 刚发生认领/推进 → 不停摆。"""
    broadcasted: list[dict] = []
    now_ms = int(time.time() * 1000)
    handler = _StallFakeMonitorHandler(
        tasks=[{"task_id": "t1", "status": "in_progress", "updated_at": now_ms}],
    )
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-recent", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_quiet_when_db_shows_in_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    """live 快照判零在途但 DB 对照显示有成员在途（live 内存视图滞后于 DAO 直写）
    → 不停摆。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    async def _db_in_flight(_cid, _sid):
        return (1, 1, False)  # DB：1 个在途成员

    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot_db", _db_in_flight)
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-dbcheck", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_fires_when_progress_data_unavailable(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """进度读数连续不可用（DB 初始化/读取失败、team_name/快照解析不到）→
    不按 live-only 立即判“停摆”；达到独立门限后按“团队状态数据不可用”收口。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    async def _db_none(_cid, _sid):
        return None

    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot_db", _db_none)
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-dbfail", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    terminals = [
        e for e in broadcasted
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete")
    ]
    assert len(terminals) == 1
    assert "团队状态数据不可用" in terminals[0]["error"]
    assert "停摆" not in terminals[0]["error"]


@pytest.mark.asyncio
async def test_team_stall_watchdog_defers_when_progress_unavailable_below_threshold(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """进度读数不可用未达门限 → 不提前收口（保留 live 证据，等下一窗口）。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    async def _db_none(_cid, _sid):
        return None

    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot_db", _db_none)
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-dbfail-below", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    # 2 个窗口 < 压缩后的 3 窗口门限
    await asyncio.sleep(0.04)
    task.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_fires_after_intermittent_progress_unavailable(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DB 间歇失败（None/确认交替）不会把两个门限互相清零：DB 确认窗口继续
    累计停摆证据，最终仍按“停摆”收口（回归评审 P2）。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)
    calls = [0]

    async def _db_alternating(_cid, _sid):
        calls[0] += 1
        return None if calls[0] % 2 == 1 else (0, 1, False)

    monkeypatch.setattr(
        team_stall_watchdog, "team_progress_snapshot_db", _db_alternating
    )
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-dbflaky", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    terminals = [
        e for e in broadcasted
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete")
    ]
    assert len(terminals) == 1
    assert "停摆" in terminals[0]["error"]


@pytest.mark.asyncio
async def test_team_stall_watchdog_quiet_when_leader_kernel_running(monkeypatch: pytest.MonkeyPatch) -> None:
    """leader kernel running + leader 确有在途回合 = 回合仍在推进（agentic 迭代
    间隙/leader 长考期间成员与 leader 的状态采样都是 ready）→ 不停摆。

    问题一后收窄：kernel running 本身不再是赦免证据，零成员形态下还要
    leader 自身在途（见下方零成员用例）。
    """
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    async def _alive(_cid, _sid):
        return True

    async def _leader_busy(_cid, _sid):
        return True

    monkeypatch.setattr(team_stall_watchdog, "team_runtime_liveness", _alive)
    monkeypatch.setattr(team_stall_watchdog, "team_leader_in_flight", _leader_busy)
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-kernel", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_fires_when_zero_members_and_leader_idle(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """零成员 + pending + leader 空闲：kernel running 不得永久赦免。

    事故形态：build_team 半初始化（团队行已落库、零成员），leader 转 idle，协调循环仍
    running——旧判定每窗口都把停摆计数清零，零成员时只有 leader 在途才算活。
    """
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    async def _alive(_cid, _sid):
        return True

    async def _leader_idle(_cid, _sid):
        return False

    async def _db_progress(_cid, _sid):
        return (0, 1, False, 0)

    monkeypatch.setattr(team_stall_watchdog, "team_runtime_liveness", _alive)
    monkeypatch.setattr(team_stall_watchdog, "team_leader_in_flight", _leader_idle)
    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot_db", _db_progress)
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-zero-member", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    terminals = [
        e for e in broadcasted
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete")
    ]
    assert len(terminals) == 1
    assert "可执行成员" in terminals[0]["error"]


@pytest.mark.asyncio
async def test_team_stall_watchdog_quiet_zero_members_when_db_roster_not_empty(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """live 快照零成员但 DB roster 非空（live 视图滞后）→ 保守不判死。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    async def _alive(_cid, _sid):
        return True

    async def _leader_idle(_cid, _sid):
        return False

    async def _db_progress(_cid, _sid):
        return (0, 1, False, 2)

    monkeypatch.setattr(team_stall_watchdog, "team_runtime_liveness", _alive)
    monkeypatch.setattr(team_stall_watchdog, "team_leader_in_flight", _leader_idle)
    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot_db", _db_progress)
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-zero-lag", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    assert [e for e in broadcasted if e.get("event_type") == "chat.processing_status"] == []


@pytest.mark.asyncio
async def test_team_stall_watchdog_fires_when_leader_reading_stays_unreadable(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """leader 读数持续 None：宽限有界且不擦除既有停摆证据 → 最终仍判死。

    旧实现宽限窗口把 stall_windows 清零、耗尽后又把宽限计数
    归零，读数持续/间歇不可得时会在 1/0 间振荡，永远到不了确认门限。
    """
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    async def _alive(_cid, _sid):
        return True

    async def _leader_unreadable(_cid, _sid):
        return None

    async def _db_progress(_cid, _sid):
        return (0, 1, False, 0)

    monkeypatch.setattr(team_stall_watchdog, "team_runtime_liveness", _alive)
    monkeypatch.setattr(
        team_stall_watchdog, "team_leader_in_flight", _leader_unreadable
    )
    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot_db", _db_progress)
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-zero-unreadable", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.3)
    task.cancel()

    terminals = [
        e for e in broadcasted
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete")
    ]
    assert len(terminals) == 1
    assert "可执行成员" in terminals[0]["error"]


@pytest.mark.asyncio
async def test_team_stall_watchdog_fires_when_leader_kernel_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    """kernel 存在但非 running（paused/stopped）= leader 确实停了（有效停摆证据）
    → 真停摆照常补终态。"""
    broadcasted: list[dict] = []
    handler = _StallFakeMonitorHandler(tasks=[{"task_id": "t1", "status": "pending"}])
    _install_stall_watchdog_fakes(monkeypatch, broadcasted, handler)

    async def _stopped(_cid, _sid):
        return False

    monkeypatch.setattr(team_stall_watchdog, "team_runtime_liveness", _stopped)
    task = team_stall_watchdog.schedule_team_stall_watchdog(
        "web", "s-kstopped", 1, liveness=lambda: 0, completion_signals=lambda: 0,
        # 判死提案入裁决器（终态帧落入同一 broadcasted 断言面）
        propose=_make_probe_arbiter(broadcasted).propose,
    )
    await asyncio.sleep(0.12)
    task.cancel()

    terminals = [
        e for e in broadcasted
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete")
    ]
    assert len(terminals) == 1


@pytest.mark.asyncio
async def test_retry_hint_teammate_chunk_carries_member_name(monkeypatch):
    """成员重试提示帧改道 chat.retry_status 时带 member_name 归因（chunk.source_member），
    前端据此把重试状态路由到成员行；leader 帧不带（走主对话重试行）。"""

    manager = _RecordingTeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)

    def _fake_parse(chunk):
        if getattr(chunk, "type", None) == "llm_output":
            payload = chunk.payload
            return {
                "event_type": "chat.delta",
                "content": payload.get("content") if isinstance(payload, dict) else payload,
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        # 成员重试帧（teammate 角色 + source_member 归因）
        yield SimpleNamespace(
            type="llm_output",
            payload={"content": "[Retry 2/10] [181001] model call failed", "retrying": True,
                     "attempt": 2, "max_attempts": 10},
            role=TeamRole.TEAMMATE,
            source_member="qa",
        )
        # leader 重试帧（无 source_member）
        yield SimpleNamespace(
            type="llm_output",
            payload={"content": "[Retry 1/10] [181001] model call failed", "retrying": True,
                     "attempt": 1, "max_attempts": 10},
            role=TeamRole.LEADER,
        )
        yield _completion_chunk("正文")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web", "sess-retry-member", SimpleNamespace(team_name="spec-team"), "问",
    )

    retry_events = [e for e in manager.events if e.get("event_type") == "chat.retry_status"]
    assert len(retry_events) == 2
    member_event = next(e for e in retry_events if e.get("attempt") == 2)
    leader_event = next(e for e in retry_events if e.get("attempt") == 1)
    assert member_event.get("member_name") == "qa"
    assert "member_name" not in leader_event


@pytest.mark.anyio
async def test_broadcast_event_tracks_member_status_last_seen(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """广播漏斗登记成员状态——快照补发帧 old_status 的数据源。"""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(
        manager, "broadcast_event", lambda session_id, event: sent.append(event)
    )

    await team_helpers._broadcast_event(
        "web",
        "sess-pm80",
        {
            "event_type": "team.member",
            "session_id": "sess-pm80",
            "event": {
                "type": "team.member.status_changed",
                "team_id": "t1",
                "member_id": "frontend-dev",
                "old_status": "busy",
                "new_status": "ready",
            },
        },
    )
    # 非成员帧/非 status_changed 不登记
    await team_helpers._broadcast_event(
        "web",
        "sess-pm80",
        {"event_type": "chat.final", "session_id": "sess-pm80", "content": "x"},
    )

    assert manager.get_member_status_last_seen("sess-pm80") == {"frontend-dev": "ready"}

    # spawned 帧携带初始状态，同样登记（否则首轮即快照的成员零记录）
    await team_helpers._broadcast_event(
        "web",
        "sess-pm80",
        {
            "event_type": "team.member",
            "session_id": "sess-pm80",
            "event": {
                "type": "team.member.spawned",
                "team_id": "t1",
                "member_id": "backend-dev",
                "status": "busy",
            },
        },
    )
    assert manager.get_member_status_last_seen("sess-pm80") == {
        "frontend-dev": "ready",
        "backend-dev": "busy",
    }


@pytest.mark.anyio
async def test_snapshot_member_frames_carry_last_seen_old_status(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """快照补发帧：合法迁移带 old_status=客户端上次所信；无迁移跳过；
    零记录/非法压缩跳变降级发帧（不带 old_status——最后通道不吞帧，
    且帧经漏斗登记收敛跟踪表）。"""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(
        manager, "broadcast_event", lambda session_id, event: sent.append(event)
    )
    monkeypatch.setattr(team_helpers, "append_history_record", lambda **kwargs: None)

    class _FakeMonitor:
        async def get_team_snapshot(self):
            return {
                "team_id": "t1",
                "members": [
                    {"member_id": "frontend-dev", "status": "paused"},
                    {"member_id": "backend-dev", "status": "paused"},
                    {"member_id": "qa", "status": "ready"},
                    {"member_id": "ghost", "status": "paused"},
                ],
                "tasks": [],
            }

    manager.register_monitor("sess-pm80", _FakeMonitor())
    # frontend-dev：上次所信 ready → 现 paused（ready→paused 合法边）→ 带 old_status
    manager.note_member_status_broadcast("sess-pm80", "frontend-dev", "ready")
    # qa：上次所信 ready → 现 ready（无迁移）→ 跳过
    manager.note_member_status_broadcast("sess-pm80", "qa", "ready")
    # ghost：上次所信 shutdown → 现 paused（shutdown→paused 非法边，
    # 中间帧死在流间空窗的压缩跳变）→ 降级发帧不带 old_status + WARNING
    manager.note_member_status_broadcast("sess-pm80", "ghost", "shutdown")
    # backend-dev：本会话零广播记录 → 降级发帧不带 old_status

    await team_helpers._broadcast_team_state_snapshot("web", "sess-pm80")

    member_frames = [e for e in sent if e.get("event_type") == "team.member"]
    assert len(member_frames) == 3
    by_member = {e["event"]["member_id"]: e["event"] for e in member_frames}
    # 合法迁移：带客户端上次所信
    assert by_member["frontend-dev"]["old_status"] == "ready"
    assert by_member["frontend-dev"]["new_status"] == "paused"
    # 非法压缩跳变：降级发帧不带 old_status（jiuwen-test M1 对非法边硬断言）
    assert "old_status" not in by_member["ghost"]
    assert by_member["ghost"]["new_status"] == "paused"
    # 零记录：降级发帧不带 old_status
    assert "old_status" not in by_member["backend-dev"]
    assert by_member["backend-dev"]["new_status"] == "paused"
    # qa 无迁移被跳过
    assert "qa" not in by_member
    # 三帧均经漏斗广播 → 跟踪表全部收敛到最新值（下轮不再重复降级/告警）
    last_seen = manager.get_member_status_last_seen("sess-pm80")
    assert last_seen["frontend-dev"] == "paused"
    assert last_seen["ghost"] == "paused"
    assert last_seen["backend-dev"] == "paused"
    assert last_seen["qa"] == "ready"


@pytest.mark.anyio
async def test_member_status_last_seen_survives_pause_cleanup_cleared_on_destroy() -> None:
    """跟踪表跨 pause 驻留（cleanup_locals 不清），会话终毁才清。"""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    manager.note_member_status_broadcast("sess-pm80", "m1", "ready")

    # pause 驻留路径走 _cleanup_runtime_locals——跟踪表必须存活（跨流语义）
    await manager._cleanup_runtime_locals("sess-pm80")
    assert manager.get_member_status_last_seen("sess-pm80") == {"m1": "ready"}

    # 会话终毁（_destroy_team）清除——无 team_agent 早期返回前已清
    await manager._destroy_team("sess-pm80")
    assert manager.get_member_status_last_seen("sess-pm80") == {}


@pytest.mark.anyio
async def test_consume_stream_compression_boundary_uses_current_user_request_id(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    """压缩 boundary 的 request_id 取自事件时 TeamManager 当前用户轮，不取流启动缓存。"""
    persisted: list[dict[str, Any]] = []
    compression_payload = {
        "event_type": "context.compression_state",
        "status": "completed",
        "phase": "get_context_window",
        "processor": "DialogueCompressor",
        "compact_summary": "compressed summary",
        "before": {"messages": 3, "tokens": 200000},
        "after": {"messages": 1, "tokens": 1000},
        "saved": {"messages": 2, "tokens": 199000, "percent": 99.5},
        "duration_ms": 10,
    }

    async def _fake_stream(**_kwargs):
        yield SimpleNamespace(
            type="team.runtime_ready",
            payload={
                "event_type": "team.runtime_ready",
                "team_name": "demo-team",
                "activation_kind": "create",
            },
            role=TeamRole.LEADER,
        )
        yield SimpleNamespace(
            type="context.compression_state",
            payload=compression_payload,
            role=TeamRole.TEAMMATE,
            source_member="analyst",
        )
        yield SimpleNamespace(
            type="team.completed",
            payload={"event_type": "team.completed"},
            role=TeamRole.LEADER,
        )

    class _FakeRunner:
        run_agent_team_streaming = staticmethod(_fake_stream)

        @staticmethod
        async def get_agent_team_monitor(team_name: str, session_id: str, hide_dm: bool = False):
            return None

    class _FakeManager(_InactiveTeamRuntimeManagerMixin):
        @staticmethod
        def current_request_id(session_id: str) -> str:
            assert session_id == "sess-current-turn"
            return "current-user-turn-rid"

        @staticmethod
        def commit_runtime_ready(session_id: str, team_name: str) -> None:
            return None

        @staticmethod
        def clear_pending_runtime(session_id: str) -> None:
            return None

        @staticmethod
        def pop_stream_task(session_id: str) -> None:
            return None

        @staticmethod
        def get_monitor(session_id: str):
            return None

        @staticmethod
        async def attach_distributed_hooks_for_runner_runtime(
                team_name: str, session_id: str, channel_id: str,
        ) -> None:
            return None

        @staticmethod
        def resolve_team_agent(session_id: str):
            return None

        @staticmethod
        def get_workflow_handler(session_id: str):
            return None

        @staticmethod
        def register_workflow_handler(session_id: str, handler: object) -> None:
            return None

    fake_mgr = _FakeManager()
    monkeypatch.setattr(team_helpers, "Runner", _FakeRunner)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel_id: fake_mgr)
    monkeypatch.setattr(team_helpers, "_broadcast_event", _broadcast_recorder([], fake_mgr))
    monkeypatch.setattr(team_helpers, "ensure_team_evolution_watcher", lambda *a, **k: None)
    monkeypatch.setattr(team_helpers, "get_session_metadata", lambda _sid: {})
    monkeypatch.setattr(team_helpers, "update_session_metadata", lambda **kwargs: None)
    monkeypatch.setattr(
        team_helpers,
        "_persist_team_compression_state",
        lambda *args, **kwargs: persisted.append(kwargs),
    )

    await _TeamHelpersTestApi.consume_stream_with_query(
        "web",
        "sess-current-turn",
        SimpleNamespace(team_name="demo-team"),
        "hello",
        request_id="stream-start-rid",
    )

    assert len(persisted) == 1
    assert persisted[0]["request_id"] == "current-user-turn-rid"
    assert persisted[0]["request_id_source"] == "session_current"
