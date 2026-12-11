"""Enterprise sessions register only the chat.send mcp list; omission does not add presets."""

from __future__ import annotations

import asyncio
import copy
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.enterprise.config import config_provider
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


def _child(servers: list[object]) -> SimpleNamespace:
    child = SimpleNamespace(
        _instance=object(),
        _config_base_cache={"mcp": {"servers": [{"name": "local-only"}]}},
        _session_selected_mcp=set(),
        _pending_skill_scan_mcp_names=set(),
        _load_enterprise_config=AsyncMock(
            return_value=SimpleNamespace(config={"mcp": {"servers": servers}}),
        ),
        register_mcp_by_name=AsyncMock(),
        unregister_mcp_by_name=AsyncMock(),
        clear_pending_skill_scan_mcp_names=Mock(),
        refresh_skill_rails=AsyncMock(),
        discard_transient_skill_retrieval_session_profile=Mock(),
    )
    child.load_enterprise_mcp_names = MethodType(
        JiuWenSwarmDeepAdapter.load_enterprise_mcp_names, child,
    )
    return child


@pytest.mark.asyncio
async def test_enterprise_mcp_names_normalize_and_filter_entries():
    child = _child([
        None, "invalid", {}, {"name": "   "}, {"name": None},
        {"name": "disabled", "enabled": False},
        {"name": " policy-mcp "}, {"name": "policy-mcp", "enabled": True},
    ])
    request = SimpleNamespace(channel_id="web")

    assert await child.load_enterprise_mcp_names(request) == {"policy-mcp"}
    child._load_enterprise_config.assert_awaited_once_with(
        request, base={"mcp": {"servers": [{"name": "local-only"}]}},
    )
    assert child._config_base_cache == child._load_enterprise_config.return_value.config
    assert child._config_base_cache is not child._load_enterprise_config.return_value.config


@pytest.mark.asyncio
@pytest.mark.parametrize("config", [{}, {"mcp": None}, {"mcp": {}}])
async def test_enterprise_mcp_names_allow_missing_section(config):
    child = _child([])
    child._config_base_cache = None
    child._load_enterprise_config.return_value.config = config
    request = SimpleNamespace(channel_id="web")

    assert await child.load_enterprise_mcp_names(request) == set()
    child._load_enterprise_config.assert_awaited_once_with(request, base={})


@pytest.fixture
def enterprise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        config_provider, "resolve_config_source",
        lambda: config_provider.ConfigSource.ENTERPRISE,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("picker", [None, []])
async def test_enterprise_policy_loads_when_picker_empty_and_is_idempotent(enterprise, picker):
    """An omitted mcp list loads the policy cache and does not register presets."""
    child = _child([{"name": "policy-mcp", "enabled": True}, {"name": "disabled", "enabled": False}])
    original_base = child._config_base_cache
    baseline = copy.deepcopy(original_base)
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    request = SimpleNamespace(channel_id="web", session_id="session-a")

    await adapter.reconcile_session_mcp("session-a", picker, execution_request=request)
    await adapter.reconcile_session_mcp("session-a", picker, execution_request=request)

    assert child._session_selected_mcp == set()
    child.register_mcp_by_name.assert_not_awaited()
    child.unregister_mcp_by_name.assert_not_awaited()
    assert child._config_base_cache["mcp"]["servers"][0]["name"] == "policy-mcp"
    assert child._load_enterprise_config.await_args.args == (request,)
    assert original_base == baseline


@pytest.mark.asyncio
async def test_enterprise_omitted_mcp_does_not_add_template_presets(enterprise):
    """Omit chat.send ``mcp`` → keep the caller list and do not add template presets."""
    child = _child([{"name": "policy-mcp", "enabled": True}])
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    await adapter.reconcile_session_mcp(
        "session-a",
        ["harmonyos-mcp"],
        execution_request=SimpleNamespace(channel_id="web"),
    )

    assert child._session_selected_mcp == {"harmonyos-mcp"}
    child.register_mcp_by_name.assert_awaited_once_with("harmonyos-mcp")


@pytest.mark.asyncio
async def test_enterprise_explicit_mcp_skips_forced_union(enterprise):
    """chat.send includes ``mcp`` → session + panel selection is authoritative."""
    child = _child([{"name": "policy-mcp", "enabled": True}])
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["harmonyos-mcp"]},
    )

    await adapter.reconcile_session_mcp(
        "session-a",
        ["harmonyos-mcp"],
        execution_request=request,
    )

    assert child._session_selected_mcp == {"harmonyos-mcp"}
    child.register_mcp_by_name.assert_awaited_once_with("harmonyos-mcp")
    child._load_enterprise_config.assert_awaited()


@pytest.mark.asyncio
async def test_enterprise_explicit_empty_mcp_disables_presets(enterprise):
    child = _child([{"name": "policy-mcp", "enabled": True}])
    child._session_selected_mcp.add("policy-mcp")
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    request = SimpleNamespace(channel_id="web", params={"mcp": []})

    await adapter.reconcile_session_mcp(
        "session-a",
        [],
        execution_request=request,
    )

    assert child._session_selected_mcp == set()
    child.unregister_mcp_by_name.assert_awaited_once_with("policy-mcp")
    child.register_mcp_by_name.assert_not_awaited()


@pytest.mark.asyncio
async def test_enabled_enterprise_preset_failure_notifies_and_continues(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """An enabled enterprise preset that cannot register is skipped; the turn continues."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.get_mcp_server_config",
        lambda name: None,
    )
    child = _child([{"name": "preset-mcp-demo", "enabled": True}])
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    request = SimpleNamespace(
        channel_id="web",
        request_id="req-preset",
        params={"mcp": ["preset-mcp-demo", "harmonyos-mcp"]},
    )

    async def register(name: str) -> None:
        if name == "preset-mcp-demo":
            raise RuntimeError("connection refused")

    child.register_mcp_by_name.side_effect = register

    await adapter.reconcile_session_mcp(
        "session-a",
        ["preset-mcp-demo", "harmonyos-mcp"],
        execution_request=request,
    )

    assert child._session_selected_mcp == {"harmonyos-mcp"}
    assert {call.args[0] for call in child.register_mcp_by_name.await_args_list} == {
        "preset-mcp-demo",
        "harmonyos-mcp",
    }
    child.discard_transient_skill_retrieval_session_profile.assert_called_once_with()
    child.unregister_mcp_by_name.assert_not_awaited()
    assert adapter.pop_skipped_mcp_notice("other-request") is None
    notice = adapter.pop_skipped_mcp_notice("req-preset")
    assert notice["notice_type"] == "enterprise_mcp_skipped"
    assert notice["event_type"] == "chat.notice"
    assert "preset-mcp-demo" in notice["content"]
    assert "暂不可用" in notice["content"]
    assert adapter.pop_skipped_mcp_notice("req-preset") is None


@pytest.mark.asyncio
async def test_local_same_name_entry_still_raises(enterprise, monkeypatch: pytest.MonkeyPatch):
    """A local config entry with the same name still stops the turn."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.get_mcp_server_config",
        lambda name: {"name": name} if name == "preset-mcp-demo" else None,
    )
    child = _child([{"name": "preset-mcp-demo", "enabled": True}])
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    request = SimpleNamespace(
        channel_id="web",
        request_id="req-local",
        params={"mcp": ["preset-mcp-demo"]},
    )
    child.register_mcp_by_name.side_effect = RuntimeError("connection refused")

    with pytest.raises(RuntimeError, match="Requested MCP capability unavailable: preset-mcp-demo"):
        await adapter.reconcile_session_mcp(
            "session-a",
            ["preset-mcp-demo"],
            execution_request=request,
        )

    assert child._session_selected_mcp == set()
    assert adapter.pop_skipped_mcp_notice("req-local") is None


@pytest.mark.asyncio
async def test_unregister_failure_does_not_abort_when_connector_is_off(enterprise):
    """Turning a connector off logs the failure and lets the turn continue."""
    child = _child([])
    child._session_selected_mcp.add("preset-mcp-demo")
    child.unregister_mcp_by_name.side_effect = RuntimeError("connection refused")
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    await adapter.reconcile_session_mcp(
        "session-a",
        [],
        execution_request=SimpleNamespace(channel_id="web", params={"mcp": []}),
    )

    assert child._session_selected_mcp == set()
    child.unregister_mcp_by_name.assert_awaited_once_with("preset-mcp-demo")
    child.discard_transient_skill_retrieval_session_profile.assert_not_called()


@pytest.mark.asyncio
async def test_enterprise_explicit_mcp_can_keep_preset_enabled(enterprise):
    child = _child([{"name": "policy-mcp", "enabled": True}])
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["policy-mcp", "harmonyos-mcp"]},
    )

    await adapter.reconcile_session_mcp(
        "session-a",
        ["policy-mcp", "harmonyos-mcp"],
        execution_request=request,
    )

    assert child._session_selected_mcp == {"policy-mcp", "harmonyos-mcp"}


@pytest.mark.asyncio
async def test_enterprise_empty_picker_unloads_marketplace_only_mcp(enterprise):
    child = _child([])
    child._session_selected_mcp.add("harmonyos-mcp")
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    await adapter.reconcile_session_mcp(
        "session-a", [], execution_request=SimpleNamespace(channel_id="web"),
    )

    assert child._session_selected_mcp == set()
    child.unregister_mcp_by_name.assert_awaited_once_with("harmonyos-mcp")
    child.register_mcp_by_name.assert_not_awaited()


@pytest.mark.asyncio
async def test_enterprise_keeps_marketplace_mcp_when_not_in_template(enterprise):
    child = _child([{"name": "other-policy", "enabled": True}])
    child._session_selected_mcp.add("harmonyos-mcp")
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    await adapter.reconcile_session_mcp(
        "session-a",
        ["harmonyos-mcp"],
        execution_request=SimpleNamespace(channel_id="web"),
    )

    assert child._session_selected_mcp == {"harmonyos-mcp"}
    child.unregister_mcp_by_name.assert_not_awaited()
    child.register_mcp_by_name.assert_not_awaited()
    child._load_enterprise_config.assert_awaited()
    assert child._config_base_cache["mcp"]["servers"][0]["name"] == "other-policy"


@pytest.mark.asyncio
async def test_enterprise_agent_sessions_keep_distinct_policies(enterprise):
    children = {"a": _child([{"name": "only-a"}]), "b": _child([])}
    adapter = object.__new__(JiuWenSwarmDeepAdapter)

    async def get_child(session_id: str, **kwargs) -> SimpleNamespace:
        return children[session_id]

    adapter._get_or_create_session_adapter = get_child
    await adapter.reconcile_session_mcp(
        "a", [], execution_request=SimpleNamespace(channel_id="web"),
    )
    await adapter.reconcile_session_mcp(
        "b", ["picked-on-b"], execution_request=SimpleNamespace(channel_id="web"),
    )

    assert children["a"]._session_selected_mcp == set()
    assert children["b"]._session_selected_mcp == {"picked-on-b"}
    children["a"].register_mcp_by_name.assert_not_awaited()
    children["b"].register_mcp_by_name.assert_awaited_once_with("picked-on-b")
    assert children["a"]._config_base_cache["mcp"]["servers"] == [{"name": "only-a"}]
    assert children["b"]._config_base_cache["mcp"]["servers"] == []
    assert children["a"]._config_base_cache is not children["b"]._config_base_cache


@pytest.mark.asyncio
async def test_enterprise_policy_load_failure_keeps_picker(enterprise):
    child = _child([])
    child._load_enterprise_config = AsyncMock(side_effect=RuntimeError("policy down"))
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    await adapter.reconcile_session_mcp(
        "session-a",
        ["harmonyos-mcp"],
        execution_request=SimpleNamespace(channel_id="web"),
    )

    assert child._session_selected_mcp == {"harmonyos-mcp"}
    child.register_mcp_by_name.assert_awaited_once_with("harmonyos-mcp")


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [set(), {"existing-mcp"}])
@pytest.mark.parametrize("error_type", [RuntimeError, TimeoutError])
@pytest.mark.parametrize("picker", [None, [], ["picked-mcp"]])
async def test_enterprise_load_failure_uses_picker(enterprise, selected, error_type, picker):
    child = _child([])
    child._session_selected_mcp.update(selected)
    child._load_enterprise_config.side_effect = error_type("policy store unavailable")
    original_base = child._config_base_cache
    baseline = copy.deepcopy(original_base)
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    await adapter.reconcile_session_mcp(
        "session-a", picker,
        execution_request=SimpleNamespace(channel_id="web"),
    )

    expected = set(picker or [])
    assert child._session_selected_mcp == expected
    assert child._config_base_cache is original_base
    assert original_base == baseline
    if expected:
        child.register_mcp_by_name.assert_awaited_once_with("picked-mcp")
    else:
        child.register_mcp_by_name.assert_not_awaited()
    if selected:
        child.unregister_mcp_by_name.assert_awaited_once_with("existing-mcp")
    else:
        child.unregister_mcp_by_name.assert_not_awaited()


@pytest.mark.asyncio
async def test_enterprise_load_failure_returns_none():
    child = _child([])
    child._session_selected_mcp.add("existing-mcp")
    child._load_enterprise_config.side_effect = RuntimeError("policy store unavailable")

    names = await child.load_enterprise_mcp_names(SimpleNamespace(channel_id="web"))
    assert names is None

    assert child._session_selected_mcp == {"existing-mcp"}


@pytest.mark.asyncio
async def test_enterprise_load_retries_without_auto_register(enterprise):
    child = _child([])
    child._session_selected_mcp.add("old-mcp")
    child._load_enterprise_config.side_effect = [
        RuntimeError("policy store unavailable"),
        SimpleNamespace(config={"mcp": {"servers": [{"name": "new-mcp"}]}}),
    ]
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    request = SimpleNamespace(channel_id="web")

    await adapter.reconcile_session_mcp("session-a", ["picked-mcp"], execution_request=request)
    assert child._session_selected_mcp == {"picked-mcp"}
    child.register_mcp_by_name.assert_awaited_once_with("picked-mcp")
    child.unregister_mcp_by_name.assert_awaited_once_with("old-mcp")
    child.register_mcp_by_name.reset_mock()
    child.unregister_mcp_by_name.reset_mock()

    await adapter.reconcile_session_mcp("session-a", None, execution_request=request)

    assert child._load_enterprise_config.await_count == 2
    assert child._config_base_cache["mcp"]["servers"][0]["name"] == "new-mcp"
    assert child._session_selected_mcp == set()
    child.register_mcp_by_name.assert_not_awaited()
    child.unregister_mcp_by_name.assert_awaited_once_with("picked-mcp")


@pytest.mark.asyncio
async def test_enterprise_load_cancellation_propagates(enterprise):
    child = _child([])
    child._session_selected_mcp.add("existing-mcp")
    child._load_enterprise_config.side_effect = asyncio.CancelledError()
    original_base = child._config_base_cache
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    with pytest.raises(asyncio.CancelledError):
        await adapter.reconcile_session_mcp(
            "session-a", None, execution_request=SimpleNamespace(channel_id="web"),
        )

    assert child._session_selected_mcp == {"existing-mcp"}
    assert child._config_base_cache is original_base
    child.register_mcp_by_name.assert_not_awaited()
    child.unregister_mcp_by_name.assert_not_awaited()


@pytest.mark.asyncio
async def test_local_config_keeps_per_message_selection(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config_provider, "resolve_config_source", lambda: None)
    child = _child([{"name": "enterprise-only"}])
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)

    await adapter.reconcile_session_mcp(
        "local", ["picked-mcp"], execution_request=SimpleNamespace(channel_id="web"),
    )
    await adapter.reconcile_session_mcp(
        "local", [], execution_request=SimpleNamespace(channel_id="web"),
    )

    child._load_enterprise_config.assert_not_awaited()
    child.register_mcp_by_name.assert_awaited_once_with("picked-mcp")
    child.unregister_mcp_by_name.assert_awaited_once_with("picked-mcp")


@pytest.mark.asyncio
async def test_omitted_mcp_keeps_stored_list(monkeypatch: pytest.MonkeyPatch):
    """Omitting mcp does not write the template presets into the session snapshot."""
    from jiuwenswarm.server.runtime.session.session_metadata import _KEEP_SESSION_MCP

    monkeypatch.setattr(
        config_provider, "resolve_config_source", lambda: config_provider.ConfigSource.ENTERPRISE,
    )
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter.load_enterprise_mcp_names = AsyncMock(return_value={"preset-mcp-demo", "mcp-demo"})
    request = SimpleNamespace(params={"query": "hi"})

    mcp, extra = await adapter._persisted_mcp_selection(request)

    assert mcp is _KEEP_SESSION_MCP
    assert extra == {}
    adapter.load_enterprise_mcp_names.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_empty_mcp_stays_empty(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        config_provider, "resolve_config_source", lambda: config_provider.ConfigSource.ENTERPRISE,
    )
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter.load_enterprise_mcp_names = AsyncMock(return_value={"mcp-demo"})
    request = SimpleNamespace(params={"mcp": [], "preset_mcp_applied": ["mcp-demo"]})

    mcp, extra = await adapter._persisted_mcp_selection(request)

    assert mcp == []
    assert extra["preset_mcp_applied"] == ["mcp-demo"]
    adapter.load_enterprise_mcp_names.assert_not_awaited()
