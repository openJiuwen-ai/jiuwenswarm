"""Enterprise sessions register only the chat.send mcp list; omission does not add presets."""

from __future__ import annotations

import asyncio
import copy
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.enterprise.config import config_provider
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_deep_mod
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
async def test_app_mcp_reconcile_replaces_changed_instance_off_loop(monkeypatch):
    import threading

    name = "jwapp_demo"
    child = _child([])
    child._session_selected_mcp.add(name)
    child._registered_mcp_servers = {
        "jwapp_demo-old": SimpleNamespace(server_name=name, server_path="http://localhost/mcp"),
    }
    child.has_app_mcp_endpoint = MethodType(JiuWenSwarmDeepAdapter.has_app_mcp_endpoint, child)
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    main = threading.get_ident()
    entry = {"url": "http://localhost/mcp", "server_id": "jwapp_demo-old"}

    def lookup(server):
        assert server == name and threading.get_ident() != main
        return entry

    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lookup)
    await adapter.reconcile_session_mcp("session-a", [name])
    child.unregister_mcp_by_name.assert_not_awaited()
    entry["server_id"] = "jwapp_demo-new"
    await adapter.reconcile_session_mcp("session-a", [name])
    child.unregister_mcp_by_name.assert_awaited_once_with(name)
    child.register_mcp_by_name.assert_awaited_once_with(name)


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


def _real_register_child(servers, should_fail=None):
    """把真实的 register_mcp_by_name 绑到假适配器链上。

    失败注入在最底层（register_mcp_server 返回 False），用例走的是真实条目
    查找与来源判定，而不是把注册入口整个打成桩。
    """
    child = _child(servers)
    child._registered_mcp_servers = {}
    child._build_mcp_server_config = MethodType(
        lambda self, entry: SimpleNamespace(server_name=str(entry.get("name") or "")),
        child,
    )
    child._iter_mcp_target_adapters = MethodType(
        JiuWenSwarmDeepAdapter._iter_mcp_target_adapters, child
    )

    async def register_mcp_server(cfg, tag=None, dynamic_token_url=None):
        if should_fail is not None and should_fail(cfg.server_name):
            return False
        child._registered_mcp_servers[cfg.server_name] = cfg
        return True

    child.register_mcp_server = register_mcp_server
    child.register_mcp_by_name = MethodType(
        JiuWenSwarmDeepAdapter.register_mcp_by_name, child
    )
    child._enterprise_cached_mcp_entry = MethodType(
        JiuWenSwarmDeepAdapter._enterprise_cached_mcp_entry, child
    )
    child._cached_mcp_entry = MethodType(
        JiuWenSwarmDeepAdapter._cached_mcp_entry, child
    )
    return child


def _adapter_with(child):
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    return adapter


@pytest.mark.asyncio
async def test_enabled_enterprise_preset_failure_stops_the_turn(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """用户打开的企业预置注册失败时中止本轮，并只带上该预置的名字。"""
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)
    child = _real_register_child(
        [
            {"name": "qa-mcp-shared", "enabled": True},
            {"name": "healthy-mcp", "enabled": True},
        ],
        should_fail=lambda name: name == "qa-mcp-shared",
    )
    adapter = _adapter_with(child)
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["qa-mcp-shared", "healthy-mcp"]},
        request_id="req-1",
    )

    with pytest.raises(RuntimeError, match="Requested MCP capability unavailable: qa-mcp-shared") as raised:
        await adapter.reconcile_session_mcp(
            "session-a",
            ["qa-mcp-shared", "healthy-mcp"],
            execution_request=request,
        )

    assert raised.value.wire_fields() == {
        "code": "enterprise_preset_mcp_unavailable",
        "mcp_names": ["qa-mcp-shared"],
    }
    assert child._session_selected_mcp == {"healthy-mcp"}
    assert set(child._registered_mcp_servers) == {"healthy-mcp"}
    child.discard_transient_skill_retrieval_session_profile.assert_called_once()


@pytest.mark.asyncio
async def test_equipment_injected_preset_failure_continues(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """专家或插件并进来、用户没有打开的企业预置失败时跳过，本轮继续。"""
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)
    child = _real_register_child(
        [
            {"name": "qa-mcp-shared", "enabled": True},
            {"name": "healthy-mcp", "enabled": True},
        ],
        should_fail=lambda name: name == "qa-mcp-shared",
    )
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["healthy-mcp"]},
        request_id="req-injected",
    )

    await _adapter_with(child).reconcile_session_mcp(
        "session-a",
        ["qa-mcp-shared", "healthy-mcp"],
        execution_request=request,
    )

    assert child._session_selected_mcp == {"healthy-mcp"}
    assert set(child._registered_mcp_servers) == {"healthy-mcp"}
    child.discard_transient_skill_retrieval_session_profile.assert_called_once()


@pytest.mark.asyncio
async def test_unavailable_preset_is_removed_from_saved_equipment(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """已落盘的失败企业预置从快照 mcp 中去掉，专家、插件和已拨记录保持不动。"""
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)
    saved = {
        "agent_template_name": "expert-a",
        "plugin_names": ["memory"],
        "mcp": ["qa-mcp-shared", "healthy-mcp", "other-mcp"],
        "preset_mcp_applied": ["qa-mcp-shared"],
    }
    writes: list[tuple[str, dict]] = []

    def get_equipment(session_id, cache_bust=False):
        assert session_id == "session-a"
        assert cache_bust is True
        return dict(saved)

    def save_equipment(session_id, **kwargs):
        writes.append((session_id, kwargs))

    metadata = "jiuwenswarm.server.runtime.session.session_metadata"
    monkeypatch.setattr(f"{metadata}.get_session_equipment", get_equipment)
    monkeypatch.setattr(f"{metadata}.save_session_equipment", save_equipment)
    child = _real_register_child(
        [
            {"name": "qa-mcp-shared", "enabled": True},
            {"name": "healthy-mcp", "enabled": True},
        ],
        should_fail=lambda name: name == "qa-mcp-shared",
    )
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["qa-mcp-shared"]},
        request_id="req-drop",
    )

    with pytest.raises(RuntimeError, match="qa-mcp-shared"):
        await _adapter_with(child).reconcile_session_mcp(
            "session-a",
            ["qa-mcp-shared"],
            execution_request=request,
        )

    assert writes == [(
        "session-a",
        {
            "agent_template_name": "expert-a",
            "plugin_names": ["memory"],
            "mcp": ["healthy-mcp", "other-mcp"],
        },
    )]


@pytest.mark.asyncio
async def test_preset_missing_from_snapshot_is_not_rewritten(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """快照里本来没有这个预置时不写回，避免把本轮请求列表落成新快照。"""
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)
    writes: list[dict] = []
    metadata = "jiuwenswarm.server.runtime.session.session_metadata"
    monkeypatch.setattr(
        f"{metadata}.get_session_equipment",
        lambda session_id, cache_bust=False: {"mcp": ["healthy-mcp"], "plugin_names": ["memory"]},
    )
    monkeypatch.setattr(
        f"{metadata}.save_session_equipment",
        lambda session_id, **kwargs: writes.append(kwargs),
    )
    child = _real_register_child(
        [{"name": "qa-mcp-shared", "enabled": True}],
        should_fail=lambda name: True,
    )
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["qa-mcp-shared"]},
        request_id="req-absent",
    )

    with pytest.raises(RuntimeError, match="qa-mcp-shared"):
        await _adapter_with(child).reconcile_session_mcp(
            "session-a", ["qa-mcp-shared"], execution_request=request,
        )

    assert writes == []


@pytest.mark.asyncio
async def test_equipment_write_failure_still_stops_the_turn(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """快照写失败不能盖住注册失败。"""
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)

    def unreadable_equipment(session_id, cache_bust=False):
        raise OSError("disk")

    metadata = "jiuwenswarm.server.runtime.session.session_metadata"
    monkeypatch.setattr(f"{metadata}.get_session_equipment", unreadable_equipment)
    child = _real_register_child(
        [{"name": "qa-mcp-shared", "enabled": True}],
        should_fail=lambda name: True,
    )
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["qa-mcp-shared"]},
        request_id="req-disk",
    )

    with pytest.raises(RuntimeError, match="qa-mcp-shared") as raised:
        await _adapter_with(child).reconcile_session_mcp(
            "session-a", ["qa-mcp-shared"], execution_request=request,
        )

    assert raised.value.wire_fields()["mcp_names"] == ["qa-mcp-shared"]


@pytest.mark.asyncio
async def test_enabled_preset_failure_is_logged(enterprise, monkeypatch: pytest.MonkeyPatch, caplog):
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)
    child = _real_register_child(
        [{"name": "qa-mcp-shared", "enabled": True}],
        should_fail=lambda name: True,
    )
    adapter = _adapter_with(child)
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["qa-mcp-shared"]},
        request_id="req-log",
    )

    with caplog.at_level("WARNING"):
        with pytest.raises(RuntimeError, match="qa-mcp-shared"):
            await adapter.reconcile_session_mcp(
                "session-a", ["qa-mcp-shared"], execution_request=request,
            )

    assert "reconcile add 'qa-mcp-shared' failed" in caplog.text
    assert "continuing chat" not in caplog.text


@pytest.mark.asyncio
async def test_local_same_name_entry_still_raises(enterprise, monkeypatch: pytest.MonkeyPatch):
    """同名时预置优先：模板缓存命中后不再使用本地同名连接器。"""
    monkeypatch.setattr(
        interface_deep_mod,
        "get_mcp_server_config",
        lambda name: (
            {"name": name, "url": "http://local/mcp"} if name == "same-name" else None
        ),
    )
    writes: list[dict] = []
    metadata = "jiuwenswarm.server.runtime.session.session_metadata"
    monkeypatch.setattr(
        f"{metadata}.save_session_equipment",
        lambda session_id, **kwargs: writes.append(kwargs),
    )
    child = _real_register_child(
        [{"name": "same-name", "enabled": True}],
        should_fail=lambda name: name == "same-name",
    )
    adapter = _adapter_with(child)
    request = SimpleNamespace(channel_id="web", params={"mcp": ["same-name"]}, request_id="req-2")

    with pytest.raises(RuntimeError, match="Requested MCP capability unavailable: same-name") as raised:
        await adapter.reconcile_session_mcp(
            "session-a", ["same-name"], execution_request=request,
        )

    assert child._session_selected_mcp == set()
    assert raised.value.wire_fields() == {}
    assert writes == []


@pytest.mark.asyncio
async def test_failed_preset_retries_when_the_user_keeps_it_on(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """失败项不进已选集合：用户仍打开时下轮会重试，成功后恢复正常。"""
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)
    state = {"fail": True}
    child = _real_register_child(
        [{"name": "qa-mcp-shared", "enabled": True}],
        should_fail=lambda name: state["fail"],
    )
    adapter = _adapter_with(child)
    request = SimpleNamespace(
        channel_id="web",
        params={"mcp": ["qa-mcp-shared"]},
        request_id="req-3",
    )

    with pytest.raises(RuntimeError, match="qa-mcp-shared"):
        await adapter.reconcile_session_mcp(
            "session-a", ["qa-mcp-shared"], execution_request=request,
        )
    assert child._session_selected_mcp == set()
    assert child._registered_mcp_servers == {}

    state["fail"] = False
    second = await adapter.reconcile_session_mcp(
        "session-a", ["qa-mcp-shared"], execution_request=request,
    )
    assert second is None
    assert child._session_selected_mcp == {"qa-mcp-shared"}
    assert set(child._registered_mcp_servers) == {"qa-mcp-shared"}


@pytest.mark.asyncio
async def test_non_enterprise_failure_raises_instead_of_unbound(
    monkeypatch: pytest.MonkeyPatch,
):
    """非企业请求不进企业分支，失败分流仍要读到 enterprise_names，不能 UnboundLocalError。"""
    monkeypatch.setattr(config_provider, "resolve_config_source", lambda: None)
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)
    child = _real_register_child(
        [{"name": "local-bad"}],
        should_fail=lambda name: True,
    )
    # 条目来自合并缓存（非本地 config 文件），使注册真正进入连接并失败
    child._config_base_cache = {"mcp": {"servers": [{"name": "local-bad"}]}}
    adapter = _adapter_with(child)
    request = SimpleNamespace(channel_id="web", params={"mcp": ["local-bad"]}, request_id="req-4")

    with pytest.raises(RuntimeError, match="Requested MCP capability unavailable: local-bad") as raised:
        await adapter.reconcile_session_mcp(
            "session-a", ["local-bad"], execution_request=request,
        )

    assert raised.value.wire_fields() == {}


def _live_mcp(name: str, url: str, token: str):
    from openjiuwen.core.foundation.tool import McpServerConfig

    return McpServerConfig(
        server_id="sid-old",
        server_name=name,
        server_path=url,
        client_type="streamable-http",
        auth_headers={"Authorization": f"Bearer {token}"},
    )


def _preset_register_adapter(preset: dict, live, *, managed: bool):
    """真实 register_mcp_by_name，底下的注册和卸载换成桩。"""
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = object()
    adapter._is_session_scoped_adapter = True
    adapter._session_adapters = {}
    adapter._registered_mcp_servers = {"sid-old": live}
    adapter._config_base_cache = {"mcp": {"servers": [preset]}}
    adapter._unregister_mcp_server = AsyncMock()
    adapter.register_mcp_server = AsyncMock(return_value=True)
    desired_headers = dict(preset.get("headers") or {})
    adapter._build_mcp_server_config = lambda entry: _live_mcp(
        str(entry.get("name") or ""),
        str(entry.get("url") or ""),
        desired_headers.get("Authorization", "Bearer ").removeprefix("Bearer "),
    )
    marker = str(preset.get("dynamic_token_url") or "")
    adapter._managed_user_gateway = lambda cfg, raw: managed and raw == marker
    return adapter


@pytest.mark.asyncio
async def test_same_url_different_token_replaces_live_server(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """同 URL、不同动态 token 时，企业预置替换已挂上的本地实例。"""
    url = "https://example.test/mcp"
    preset = {
        "name": "amap",
        "url": url,
        "transport": "streamable-http",
        "headers": {"Authorization": "Bearer shared"},
        "dynamic_token_url": "https://example.test/token",
        "enabled": True,
    }
    monkeypatch.setattr(
        interface_deep_mod,
        "get_mcp_server_config",
        lambda name: {"name": name, "url": url, "headers": {"Authorization": "Bearer shared"}},
    )
    adapter = _preset_register_adapter(
        preset, _live_mcp("amap", url, "shared"), managed=True,
    )

    ok = await adapter.register_mcp_by_name("amap")

    assert ok is True
    adapter._unregister_mcp_server.assert_awaited_once_with("sid-old")
    adapter.register_mcp_server.assert_awaited_once()
    registered = adapter.register_mcp_server.await_args
    assert registered.args[0].server_path == url
    assert registered.args[0].auth_headers == {"Authorization": "Bearer shared"}
    assert registered.kwargs["dynamic_token_url"] == "https://example.test/token"


@pytest.mark.asyncio
async def test_same_url_different_auth_header_replaces_live_server(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """同 URL、请求头不同时，企业预置替换已挂上的本地实例。"""
    url = "https://example.test/mcp"
    preset = {
        "name": "amap",
        "url": url,
        "transport": "streamable-http",
        "headers": {"Authorization": "Bearer preset"},
        "enabled": True,
    }
    monkeypatch.setattr(
        interface_deep_mod,
        "get_mcp_server_config",
        lambda name: {"name": name, "url": url, "headers": {"Authorization": "Bearer local"}},
    )
    adapter = _preset_register_adapter(
        preset, _live_mcp("amap", url, "local"), managed=False,
    )

    ok = await adapter.register_mcp_by_name("amap")

    assert ok is True
    adapter._unregister_mcp_server.assert_awaited_once_with("sid-old")
    registered = adapter.register_mcp_server.await_args
    assert registered.args[0].auth_headers == {"Authorization": "Bearer preset"}
    assert registered.kwargs["dynamic_token_url"] is None


@pytest.mark.asyncio
async def test_same_url_same_token_keeps_live_server(
    enterprise, monkeypatch: pytest.MonkeyPatch,
):
    """同 URL 且动态 token 已登记时，不再拆掉重挂。"""
    from jiuwenswarm.common.mcp_dynamic_token_patch import (
        mark_dynamic_token_server,
        unmark_dynamic_token_server,
    )

    url = "https://example.test/mcp"
    token_url = "https://example.test/token"
    preset = {
        "name": "amap",
        "url": url,
        "transport": "streamable-http",
        "headers": {"Authorization": "Bearer shared"},
        "dynamic_token_url": token_url,
        "enabled": True,
    }
    monkeypatch.setattr(interface_deep_mod, "get_mcp_server_config", lambda name: None)
    mark_dynamic_token_server("sid-old", token_url)
    adapter = _preset_register_adapter(
        preset, _live_mcp("amap", url, "shared"), managed=True,
    )
    try:
        ok = await adapter.register_mcp_by_name("amap")
    finally:
        unmark_dynamic_token_server("sid-old")

    assert ok is True
    adapter._unregister_mcp_server.assert_not_awaited()
    adapter.register_mcp_server.assert_not_awaited()
