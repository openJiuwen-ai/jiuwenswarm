from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from openjiuwen.core.single_agent.schema.agent_card import AgentCard

import jiuwenswarm.common.team_runtime_registry as team_registry
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


class _Context:
    def __init__(self, token_counter):
        self._token_counter = token_counter

    def token_counter(self):
        return self._token_counter

    @staticmethod
    def get_messages():
        return [SimpleNamespace(content="hello")]

    @staticmethod
    def statistic():
        return SimpleNamespace(total_messages=1)


def _make_adapter(*, token_counter, tools):
    context = _Context(token_counter)
    react_agent = SimpleNamespace(
        context_engine=SimpleNamespace(get_context=lambda session_id: context),
        ability_manager=SimpleNamespace(list=lambda: tools),
    )
    instance = SimpleNamespace(
        react_agent=react_agent,
        get_context_usage=lambda session_id: {
            "total_tokens": 0,
            "context_window_tokens": 1000,
            "usage_percent": 0,
        },
    )
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._is_session_scoped_adapter = True
    adapter._instance = instance
    adapter._get_agent_system_prompt = lambda: "system prompt"
    return adapter


@pytest.mark.asyncio
async def test_context_usage_estimates_registered_tools_without_token_counter():
    adapter = _make_adapter(
        token_counter=None,
        tools=[
            SimpleNamespace(
                name="read_file",
                description="Read a file from disk",
                input_params={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                },
            )
        ],
    )

    result = await adapter.get_context_usage("session-1")

    assert result["tools_tokens"] > 0
    assert result["total_tokens"] == (
        result["system_prompt_tokens"]
        + result["messages_tokens"]
        + result["tools_tokens"]
    )


@pytest.mark.asyncio
async def test_context_usage_keeps_token_counter_tool_count():
    token_counter = MagicMock()
    token_counter.count.return_value = 11
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 33
    adapter = _make_adapter(
        token_counter=token_counter,
        tools=[SimpleNamespace(name="read_file", description="Read", input_params={})],
    )

    result = await adapter.get_context_usage("session-1")

    assert result["tools_tokens"] == 33
    token_counter.count_tools.assert_called_once()


@pytest.mark.asyncio
async def test_context_usage_keeps_zero_tools_when_none_are_registered():
    adapter = _make_adapter(token_counter=None, tools=[])

    result = await adapter.get_context_usage("session-1")

    assert result["tools_tokens"] == 0


@pytest.mark.asyncio
async def test_manual_compact_counts_agent_cards_without_input_schema():
    token_counter = MagicMock()
    token_counter.count.return_value = 11
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 33
    adapter = _make_adapter(
        token_counter=token_counter,
        tools=[AgentCard(name="helper", description="Delegate a task")],
    )
    context_engine = adapter._instance.react_agent.context_engine
    context_engine.compress_context = AsyncMock(return_value="noop")

    result = await adapter.compress_context("session-1")

    assert result["result"] == "noop"
    context_engine.compress_context.assert_awaited_once()
    tools, = token_counter.count_tools.call_args.args
    assert [(tool.name, tool.parameters) for tool in tools] == [("helper", {})]


@pytest.mark.asyncio
async def test_context_usage_counts_agent_cards_without_input_schema():
    token_counter = MagicMock()
    token_counter.count.return_value = 11
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 33
    adapter = _make_adapter(
        token_counter=token_counter,
        tools=[AgentCard(name="helper", description="Delegate a task")],
    )

    result = await adapter.get_context_usage("session-1")

    assert result["tools_tokens"] == 33
    tools, = token_counter.count_tools.call_args.args
    assert [(tool.name, tool.parameters) for tool in tools] == [("helper", {})]


@pytest.mark.parametrize("measurements", [[RuntimeError("before")], [1000, RuntimeError("after")]])
@pytest.mark.asyncio
async def test_manual_compact_saves_context_when_token_statistics_fail(monkeypatch, measurements):
    from jiuwenswarm.server.runtime.session import context_snapshot

    adapter = _make_adapter(token_counter=None, tools=[])
    context_engine = adapter._instance.react_agent.context_engine
    context_engine.compress_context = AsyncMock(return_value={"result": "compressed", "compact_summary": "summary"})
    adapter._count_full_context_tokens = AsyncMock(side_effect=measurements)
    save_snapshot = AsyncMock()
    monkeypatch.setattr(context_snapshot, "commit_context", save_snapshot)
    session = object()

    result = await adapter.compress_context("session-1", session=session)

    assert result == {"result": "compressed", "stats": None, "summary": "summary", "compact_summary": "summary"}
    context_engine.compress_context.assert_awaited_once()
    save_snapshot.assert_awaited_once_with(context_engine=context_engine, session=session)


def _make_team_adapter(
    monkeypatch,
    *,
    session_id: str = "team-session-1",
    token_counter=None,
    team_agent=None,
    usage_error: bool = False,
    window_resolver=None,
    leader_session_id: str | None = None,
    leader_session_missing: bool = False,
):
    session = SimpleNamespace(get_session_id=lambda: session_id, commit=AsyncMock())
    leader_context = _Context(token_counter)
    leader_context.get_session_ref = lambda: session
    leader_engine = SimpleNamespace(
        get_context=lambda session_id: leader_context,
        compress_context=AsyncMock(
            return_value={
                "result": "compressed",
                "compact_summary": "team summary",
                "state": {"compact_summary": "team summary"},
            }
        ),
    )
    leader_react_agent = SimpleNamespace(
        context_engine=leader_engine,
        ability_manager=SimpleNamespace(list=lambda: []),
        prompt_builder=SimpleNamespace(build=lambda: "leader prompt"),
        _config=SimpleNamespace(
            context_processors=[("RoundLevelCompressor", "leader-cfg")]
        ),
        build_context_usage_snapshot=AsyncMock(
            return_value={
                "session_id": session_id,
                "context_window": {
                    "limit_tokens": 1000,
                    "input_tokens": 100,
                    "occupancy_rate": 0.1,
                },
            }
        ),
    )
    if leader_session_missing:
        leader_session = None
    else:
        leader_session = (
            SimpleNamespace(get_session_id=lambda: leader_session_id, commit=AsyncMock())
            if leader_session_id is not None
            else session
        )
    if usage_error:
        get_context_usage = MagicMock(side_effect=RuntimeError("usage failed"))
    else:
        get_context_usage = lambda session_id: {
            "total_tokens": 100,
            "context_window_tokens": 1000,
            "usage_percent": 10,
        }
    leader_native = SimpleNamespace(
        react_agent=leader_react_agent,
        session=leader_session,
        get_context_usage=get_context_usage,
    )
    if window_resolver is not None:
        leader_native._resolve_context_window_tokens = window_resolver
    if team_agent is None:
        team_agent = SimpleNamespace(
            harness=SimpleNamespace(get_deep_agent=lambda: leader_native)
        )

    outer_engine = SimpleNamespace(
        get_context=lambda session_id: None,
        compress_context=AsyncMock(),
    )
    outer_instance = SimpleNamespace(
        react_agent=SimpleNamespace(context_engine=outer_engine),
        get_context_usage=MagicMock(side_effect=AssertionError("outer usage used")),
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._is_session_scoped_adapter = True
    adapter._session_instance_mode = "team"
    adapter._instance = outer_instance
    adapter._get_agent_system_prompt = MagicMock(
        side_effect=AssertionError("outer prompt used")
    )

    manager = SimpleNamespace(
        get_team_agent=lambda requested_id: team_agent
        if requested_id == session_id
        else None
    )
    monkeypatch.setattr(
        team_registry, "get_existing_team_manager", lambda: manager
    )
    return (
        adapter,
        session,
        leader_context,
        leader_engine,
        leader_react_agent,
        outer_engine,
    )


@pytest.mark.asyncio
async def test_team_compact_uses_leader_context_and_commits_leader_session(
    monkeypatch,
):
    from jiuwenswarm.server.runtime.session import context_snapshot

    token_counter = MagicMock()
    token_counter.count.return_value = 11
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 33
    (
        adapter,
        session,
        leader_context,
        leader_engine,
        _leader_react_agent,
        outer_engine,
    ) = _make_team_adapter(monkeypatch, token_counter=token_counter)
    save_snapshot = AsyncMock()
    monkeypatch.setattr(context_snapshot, "commit_context", save_snapshot)

    result = await adapter.compress_context("team-session-1", return_state=True)

    assert result["result"] == "compressed"
    assert result["summary"] == "team summary"
    assert result["stats"] == {
        "total_messages": 1,
        "total_tokens": 33,
        "raw_total_tokens": 33,
    }
    leader_engine.compress_context.assert_awaited_once()
    assert leader_engine.compress_context.await_args.kwargs["session"] is session
    assert leader_engine.compress_context.await_args.kwargs["session_id"] == "team-session-1"
    outer_engine.compress_context.assert_not_awaited()
    token_counter.count.assert_called_with("leader prompt")
    save_snapshot.assert_awaited_once_with(
        context_engine=leader_engine, session=session
    )
    assert leader_context.get_messages() == [SimpleNamespace(content="hello")]


@pytest.mark.asyncio
async def test_team_compact_restores_leader_context_from_restored_session(monkeypatch):
    from jiuwenswarm.server.runtime.session import context_snapshot

    token_counter = MagicMock()
    token_counter.count.return_value = 11
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 33
    adapter, session, leader_context, leader_engine, _leader_react_agent, _ = (
        _make_team_adapter(monkeypatch, token_counter=token_counter)
    )
    current = {"context": None}
    leader_engine.get_context = lambda session_id: current["context"]

    async def create_context(**kwargs):
        current["context"] = leader_context
        return leader_context

    leader_engine.create_context = AsyncMock(side_effect=create_context)
    save_snapshot = AsyncMock()
    monkeypatch.setattr(context_snapshot, "commit_context", save_snapshot)

    result = await adapter.compress_context("team-session-1", return_state=True)

    assert result["result"] == "compressed"
    assert result["summary"] == "team summary"
    leader_engine.create_context.assert_awaited_once_with(
        session=session,
        processors=[("RoundLevelCompressor", "leader-cfg")],
    )
    leader_engine.compress_context.assert_awaited_once()
    save_snapshot.assert_awaited_once_with(
        context_engine=leader_engine, session=session
    )


@pytest.mark.asyncio
async def test_team_context_usage_restores_leader_context_after_silent_restore(
    monkeypatch,
):
    adapter, _session, leader_context, leader_engine, _react_agent, _ = (
        _make_team_adapter(monkeypatch)
    )
    current = {"context": None}
    leader_engine.get_context = lambda session_id: current["context"]

    async def create_context(**kwargs):
        current["context"] = leader_context
        return leader_context

    leader_engine.create_context = AsyncMock(side_effect=create_context)

    result = await adapter.get_context_usage("team-session-1")

    leader_engine.create_context.assert_awaited_once()
    assert result["total_tokens"] == 100
    assert result["context_window_limit"] == 1000


@pytest.mark.asyncio
async def test_team_context_usage_event_restores_leader_context_after_silent_restore(
    monkeypatch,
):
    adapter, session, leader_context, leader_engine, leader_react_agent, _ = (
        _make_team_adapter(monkeypatch)
    )
    current = {"context": None}
    leader_engine.get_context = lambda session_id: current["context"]

    async def create_context(**kwargs):
        current["context"] = leader_context
        return leader_context

    leader_engine.create_context = AsyncMock(side_effect=create_context)

    usage = await adapter.get_context_usage_event(
        "team-session-1", request_id="req-team-1"
    )

    leader_engine.create_context.assert_awaited_once()
    assert usage is not None
    assert usage["role"] == "leader"
    snapshot_call = leader_react_agent.build_context_usage_snapshot.await_args
    assert snapshot_call.args[0] is leader_context
    assert snapshot_call.kwargs["session"] is session


@pytest.mark.asyncio
async def test_team_compact_without_leader_session_does_not_create_context(
    monkeypatch, caplog
):
    adapter, _session, _leader_context, leader_engine, _react_agent, _ = (
        _make_team_adapter(monkeypatch, leader_session_missing=True)
    )
    leader_engine.get_context = lambda session_id: None
    leader_engine.create_context = AsyncMock()

    with caplog.at_level("WARNING"):
        result = await adapter.compress_context("team-session-1")

    assert result == {"result": "noop", "stats": None}
    leader_engine.create_context.assert_not_awaited()
    messages = [record.getMessage() for record in caplog.records]
    assert any("team leader session is not ready for context restore" in m for m in messages)
    assert any("no context available for manual compaction" in m for m in messages)


@pytest.mark.asyncio
async def test_team_compact_raises_when_leader_context_is_missing(monkeypatch):
    adapter, *_ = _make_team_adapter(monkeypatch, team_agent=None)
    monkeypatch.setattr(
        team_registry,
        "get_existing_team_manager",
        lambda: SimpleNamespace(get_team_agent=lambda session_id: None),
    )

    with pytest.raises(RuntimeError, match="Team leader context is not available"):
        await adapter.compress_context("team-session-1")


@pytest.mark.asyncio
async def test_team_compact_raises_when_leader_native_is_missing(monkeypatch):
    adapter, *_ = _make_team_adapter(
        monkeypatch,
        team_agent=SimpleNamespace(
            harness=SimpleNamespace(get_deep_agent=lambda: None)
        ),
    )

    with pytest.raises(RuntimeError, match="Team leader context is not available"):
        await adapter.compress_context("team-session-1")


@pytest.mark.asyncio
async def test_team_compact_is_noop_for_external_leader(monkeypatch):
    external_harness = SimpleNamespace()
    adapter, *_ = _make_team_adapter(
        monkeypatch,
        team_agent=SimpleNamespace(harness=external_harness),
    )

    result = await adapter.compress_context("team-session-1")

    assert result == {"result": "noop", "stats": None}


@pytest.mark.asyncio
async def test_team_context_usage_event_returns_none_when_leader_is_unavailable(
    monkeypatch,
):
    adapter, *_ = _make_team_adapter(
        monkeypatch,
        team_agent=SimpleNamespace(harness=SimpleNamespace()),
    )

    assert (
        await adapter.get_context_usage_event(
            "team-session-1", request_id="req-team-1"
        )
        is None
    )


@pytest.mark.asyncio
async def test_team_context_usage_raises_when_leader_context_is_missing(monkeypatch):
    adapter, *_ = _make_team_adapter(monkeypatch, team_agent=None)
    monkeypatch.setattr(
        team_registry,
        "get_existing_team_manager",
        lambda: SimpleNamespace(get_team_agent=lambda session_id: None),
    )

    with pytest.raises(RuntimeError, match="Team leader context is not available"):
        await adapter.get_context_usage("team-session-1")


@pytest.mark.asyncio
async def test_team_context_usage_is_zero_for_external_leader(monkeypatch):
    adapter, *_ = _make_team_adapter(
        monkeypatch,
        team_agent=SimpleNamespace(harness=SimpleNamespace()),
    )

    result = await adapter.get_context_usage("team-session-1")

    assert result["context_window_limit"] == 0
    assert result["total_tokens"] == 0
    assert result["context_occupancy"] is None


@pytest.mark.asyncio
async def test_team_context_usage_event_uses_leader_snapshot_with_leader_role(
    monkeypatch,
):
    adapter, session, _leader_context, _leader_engine, leader_react_agent, _ = (
        _make_team_adapter(monkeypatch)
    )

    usage = await adapter.get_context_usage_event(
        "team-session-1", request_id="req-team-1"
    )

    assert usage is not None
    assert usage["role"] == "leader"
    assert usage["event_type"] == "context.usage"
    assert usage["session_id"] == "team-session-1"
    assert usage["context_window"]["limit_tokens"] == 1000
    assert usage["rate"] == 10
    snapshot_call = leader_react_agent.build_context_usage_snapshot.await_args
    assert snapshot_call.kwargs["session"] is session
    assert snapshot_call.kwargs["request_id"] == "req-team-1"
    assert snapshot_call.kwargs["phase"] == "post_compact"


@pytest.mark.asyncio
async def test_team_context_usage_uses_leader_prompt_and_usage(monkeypatch):
    token_counter = MagicMock()
    token_counter.count.return_value = 7
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 0
    adapter, _session, _leader_context, _leader_engine, _leader_react_agent, _ = (
        _make_team_adapter(monkeypatch, token_counter=token_counter)
    )

    result = await adapter.get_context_usage("team-session-1")

    assert result["system_prompt_tokens"] == 7
    assert result["total_tokens"] == 100
    assert result["context_window_limit"] == 1000
    assert result["occupancy_rate"] == 10
    token_counter.count.assert_called_with("leader prompt")


@pytest.mark.asyncio
async def test_team_context_usage_fallback_uses_leader_window(monkeypatch):
    token_counter = MagicMock()
    token_counter.count.return_value = 7
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 0
    adapter, *_ = _make_team_adapter(
        monkeypatch,
        token_counter=token_counter,
        usage_error=True,
        window_resolver=lambda: 2000,
    )
    adapter._model_request_config = SimpleNamespace(model_name="outer-model")
    adapter._config_cache = {"context_window_tokens": 123}
    adapter._selected_model_context_window_tokens = 123

    result = await adapter.get_context_usage("team-session-1")

    assert result["context_window_limit"] == 2000
    assert result["total_tokens"] == 29
    assert result["occupancy_rate"] == round(29 / 2000 * 100, 1)


@pytest.mark.asyncio
async def test_team_compact_rejects_leader_session_mismatch(monkeypatch):
    adapter, *_ = _make_team_adapter(
        monkeypatch,
        leader_session_id="other-team-session",
    )

    with pytest.raises(RuntimeError, match="Team leader context is not available"):
        await adapter.compress_context("team-session-1")


@pytest.mark.asyncio
async def test_team_compact_ignores_request_model_switching(monkeypatch):
    from jiuwenswarm.server.runtime.session import context_snapshot

    adapter, _session, _leader_context, leader_engine, _react_agent, _ = (
        _make_team_adapter(monkeypatch)
    )
    monkeypatch.setattr(context_snapshot, "commit_context", AsyncMock())
    adapter._ensure_enterprise_models = AsyncMock(
        side_effect=AssertionError("outer enterprise models used")
    )
    adapter._resolve_model_for_request = MagicMock(
        side_effect=AssertionError("outer request model used")
    )

    result = await adapter.compress_context(
        "team-session-1", request=SimpleNamespace(session_id="team-session-1")
    )

    assert result["result"] == "compressed"
    leader_engine.compress_context.assert_awaited_once()


@pytest.mark.asyncio
async def test_outer_external_binding_keeps_noop_compact_and_zero_usage():
    adapter = _make_adapter(token_counter=None, tools=[])
    adapter._session_instance_mode = "agent"
    adapter._external_harness_binding = {"provider": "external"}

    assert await adapter.compress_context("session-1") == {
        "result": "noop",
        "stats": None,
    }
    usage = await adapter.get_context_usage("session-1")
    assert usage["total_tokens"] == 0
    assert usage["context_occupancy"] is None
