# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import copy
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    memory_portal_configuration,
    memory_provider_identity,
)
from jiuwenswarm.agents.harness.common.memory.portal_registry import ProviderRegistry
from jiuwenswarm.common.config_panel.memory_config import flatten_memory_config, parse_memory_updates
from jiuwenswarm.server.runtime.memory_portal import MemoryPortalService


class Provider:
    def __init__(self, *, fail=False):
        self.is_initialized = False
        self.closed = 0
        self.links = 0
        self.fail = fail
        self.identity = None

    async def initialize(self, **identity):
        await asyncio.sleep(0)
        self.identity = identity
        if self.fail:
            raise RuntimeError('initialization failed')
        self.is_initialized = True

    async def shutdown(self):
        self.is_initialized = False
        self.closed += 1

    async def open_portal(self):
        self.links += 1
        return f'http://127.0.0.1:12345/portal/#access=one-use-{self.links}'


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr('jiuwenswarm.common.paths.get_user_workspace_dir', lambda: tmp_path)
    monkeypatch.setattr(
        'jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder._inject_sdk_creds_and_root',
        lambda sdk, _: sdk,
    )
    return {
        'react': {'agent_name': 'runtime-agent-name'},
        'memory': {'mode': 'local', 'engine': 'builtin', 'builtin': {
            'provider': 'jiuwen', 'jiuwen': {
                'mode': 'sdk', 'scope_id': 'org', 'user_id': 'alice', 'portal': {'enabled': True},
            },
        }},
    }


@pytest.mark.asyncio
async def test_open_refusals_leave_a_diagnosable_trace(config, monkeypatch, caplog):
    """Silent Portal refusals previously made outages undiagnosable.

    The 2026-12-23 outage lost its diagnosis window to two behaviors at once:
    refusal branches returned ``unavailable`` without logging anything, and
    the generic handler logged only the exception type while subsystem
    ValueErrors carry the actual precondition that was refused.
    """
    import logging

    async def refuse(_config):
        raise ValueError('Built-in memory HTTP service is not running')

    config['memory']['builtin']['jiuwen']['portal']['enabled'] = False
    with caplog.at_level(logging.INFO, logger='jiuwenswarm.server.runtime.memory_portal'):
        service = MemoryPortalService(managed_open=refuse)
        try:
            disabled = await service.open(config)
            assert disabled == {'mode': 'http', 'status': 'disabled', 'code': 'not_enabled'}
            assert 'portal or builtin memory disabled' in caplog.text

            config['memory']['builtin']['jiuwen']['portal']['enabled'] = True
            result = await service.open(config)
            assert result == {'mode': 'http', 'status': 'unavailable', 'code': 'portal_unavailable'}
            assert 'Built-in memory HTTP service is not running' in caplog.text
        finally:
            await service.close()


@pytest.mark.asyncio
async def test_offline_managed_portal_does_not_fall_back_to_sdk(config):
    launch = AsyncMock(side_effect=ValueError('listener stopped'))
    service = MemoryPortalService(factory=lambda *_: pytest.fail('must not create SDK'), managed_open=launch)
    assert await service.open(config) == {'mode': 'http', 'status': 'unavailable', 'code': 'portal_unavailable'}
    launch.assert_awaited_once_with(config)
    config['memory']['builtin']['jiuwen']['portal']['enabled'] = False
    assert await service.open(config) == {'mode': 'http', 'status': 'disabled', 'code': 'not_enabled'}
    assert launch.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['local', 'http', 'sdk'])
@pytest.mark.parametrize('failure', [None, 'missing_key', 'wrong_origin'])
async def test_deployment_http_portal_bypasses_personal_services(config, monkeypatch, mode, failure):
    import httpx
    from jiuwenswarm.server.runtime import managed_memory_http as managed

    monkeypatch.setenv('JIUWENSWARM_EDITION', 'personal')
    monkeypatch.setenv('JIUWEN_MEMORY_EXTERNAL_ENABLED', 'true')
    monkeypatch.setenv('JIUWEN_MEMORY_BASE_URL', 'https://memory.example.test')
    monkeypatch.setenv('JIUWEN_MEMORY_API_KEY', '' if failure == 'missing_key' else 'deployment-key')
    config['memory']['builtin']['jiuwen'].update(
        mode=mode, managed=True, base_url='http://127.0.0.1:8137', agent_id='writer',
    )
    origin = 'https://wrong.example.test' if failure == 'wrong_origin' else 'https://memory.example.test'
    url = origin + '/portal/#access=one-use'
    response = httpx.Response(200, json={'portal_url': url}, request=httpx.Request('POST', origin))
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(httpx.AsyncClient, 'post', post)
    monkeypatch.setattr(managed, 'supports_managed_memory_portal', lambda: False)
    monkeypatch.setattr(managed.managed_memory_http, 'ensure_portal_endpoint', lambda *_: pytest.fail('loopback'))
    service = MemoryPortalService(
        ProviderRegistry(), lambda *_: pytest.fail('unexpected local provider'),
        managed_open=managed.open_bundled_memory_portal,
    )
    try:
        result = await service.open(config)
        if failure:
            assert result == {'mode': 'http', 'status': 'unavailable', 'code': 'portal_unavailable'}
        else:
            assert result == {'mode': 'http', 'status': 'ready', 'agent': 'writer', 'url': url}
        if failure == 'missing_key':
            post.assert_not_awaited()
        else:
            post.assert_awaited_once_with(
                'https://memory.example.test/portal/api/launch',
                headers={'Origin': 'https://memory.example.test', 'Authorization': 'Bearer deployment-key'},
                json={'write_target': {'space': '', 'agent': 'writer', 'session': ''}},
            )
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_explicit_external_http_portal_keeps_existing_provider(config):
    config['memory']['builtin']['jiuwen'].update(mode='http', base_url='http://127.0.0.1:8137')
    launch = AsyncMock()
    provider = Provider()
    service = MemoryPortalService(ProviderRegistry(), lambda *_: provider, managed_open=launch)
    try:
        assert (await service.open(config))['status'] == 'ready'
        assert provider.links == 1
        launch.assert_not_awaited()
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("configured_home", [False, True])
async def test_personal_local_portal_uses_operator_session(config, monkeypatch, tmp_path, configured_home):
    from unittest.mock import Mock, create_autospec

    pytest.importorskip("jiuwen_memory_entry.local.portal_agents")
    from jiuwen_memory_entry.local.home import MemoryHome
    from jiuwen_memory_entry.local.portal_agents import operator_url

    settings = config["memory"]["builtin"]["jiuwen"]
    settings.update(mode="local", connection="local", install_id="jiuwenswarm-test", managed=True)
    home = MemoryHome(tmp_path / ("swarm-memory" if configured_home else "memory/agent-memory"))
    if configured_home:
        settings["local_home"] = str(home.root)
    launch = create_autospec(
        operator_url,
        return_value='http://127.0.0.1:12345/portal/?tab=agents&source=swarm#access=operator-once',
    )
    endpoint = Mock()
    publish = Mock(return_value=endpoint)
    monkeypatch.setattr('jiuwen_memory_entry.local.portal_agents.operator_url', launch)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.publish_portal_endpoint', publish)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.is_enterprise', lambda: False)
    provider = Provider()
    service = MemoryPortalService(ProviderRegistry(), lambda *_: provider)
    try:
        result = await service.open(config)
        agent_id = memory_provider_identity(config)['agent_id']
        assert result == {
            'mode': 'local',
            'status': 'ready',
            'agent': agent_id,
            'url': '/portal/?source=swarm#access=operator-once',
        }
        assert provider.links == 0
        launch.assert_called_once_with(
            home,
            target_install_id='jiuwenswarm-test',
            agent=agent_id,
        )
        publish.assert_called_once_with(12345)
    finally:
        await service.close()
    endpoint.remove.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_personal_local_portal_reuses_current_endpoint(config, monkeypatch):
    from unittest.mock import Mock, create_autospec

    from jiuwen_memory_entry.local.portal_agents import operator_url
    from jiuwenswarm.common.memory_portal_endpoint import PortalEndpoint

    config['memory']['builtin']['jiuwen'].update(connection='local', install_id='jiuwenswarm-test')
    launch = create_autospec(
        operator_url,
        return_value='http://127.0.0.1:12345/portal/#access=operator-once',
    )
    endpoint = Mock(spec=PortalEndpoint, port=12345)
    endpoint.is_current.return_value = True
    publish = Mock(side_effect=AssertionError('must reuse the current endpoint'))
    monkeypatch.setattr('jiuwen_memory_entry.local.portal_agents.operator_url', launch)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.publish_portal_endpoint', publish)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.is_enterprise', lambda: False)
    service = MemoryPortalService(ProviderRegistry(), lambda *_: pytest.fail('must not create provider'))
    service._configuration = memory_portal_configuration(config)
    service._portal_endpoint = endpoint
    try:
        result = await service.open(config)
        assert result['status'] == 'ready'
        publish.assert_not_called()
        endpoint.remove.assert_not_called()
    finally:
        await service.close()
    endpoint.remove.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_personal_local_portal_replaces_changed_endpoint_after_publish(config, monkeypatch):
    from unittest.mock import Mock, create_autospec

    from jiuwen_memory_entry.local.portal_agents import operator_url
    from jiuwenswarm.common.memory_portal_endpoint import PortalEndpoint

    config['memory']['builtin']['jiuwen'].update(connection='local', install_id='jiuwenswarm-test')
    launch = create_autospec(
        operator_url,
        return_value='http://127.0.0.1:12345/portal/#access=operator-once',
    )
    old = Mock(spec=PortalEndpoint, port=12344)
    new = Mock(spec=PortalEndpoint, port=12345)
    events = []

    def publish(port):
        events.append(('publish', port))
        return new

    old.remove.side_effect = lambda: events.append(('remove', old.port))
    monkeypatch.setattr('jiuwen_memory_entry.local.portal_agents.operator_url', launch)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.publish_portal_endpoint', publish)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.is_enterprise', lambda: False)
    service = MemoryPortalService(ProviderRegistry(), lambda *_: pytest.fail('must not create provider'))
    service._configuration = memory_portal_configuration(config)
    service._portal_endpoint = old
    try:
        result = await service.open(config)
        assert result['status'] == 'ready'
        assert events == [('publish', 12345), ('remove', 12344)]
    finally:
        await service.close()
    new.remove.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_personal_local_portal_publish_failure_keeps_current_endpoint(config, monkeypatch):
    from unittest.mock import Mock, create_autospec

    from jiuwen_memory_entry.local.portal_agents import operator_url
    from jiuwenswarm.common.memory_portal_endpoint import PortalEndpoint

    config['memory']['builtin']['jiuwen'].update(connection='local', install_id='jiuwenswarm-test')
    launch = create_autospec(
        operator_url,
        return_value='http://127.0.0.1:12345/portal/#access=operator-once',
    )
    endpoint = Mock(spec=PortalEndpoint, port=12344)
    endpoint.is_current.return_value = True
    publish = Mock(side_effect=OSError('replace failed'))
    monkeypatch.setattr('jiuwen_memory_entry.local.portal_agents.operator_url', launch)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.publish_portal_endpoint', publish)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.is_enterprise', lambda: False)
    service = MemoryPortalService(ProviderRegistry(), lambda *_: pytest.fail('must not create provider'))
    service._configuration = memory_portal_configuration(config)
    service._portal_endpoint = endpoint
    try:
        assert await service.open(config) == {
            'mode': 'local',
            'agent': memory_provider_identity(config)['agent_id'],
            'status': 'unavailable',
            'code': 'portal_unavailable',
        }
        endpoint.remove.assert_not_called()
        assert service._portal_endpoint is endpoint
    finally:
        await service.close()


@pytest.mark.parametrize('error_type', [OSError, TimeoutError])
@pytest.mark.asyncio
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_personal_local_portal_endpoint_failure_does_not_skip_provider_shutdown(
    error_type,
):
    from unittest.mock import Mock

    endpoint = Mock()
    endpoint.remove.side_effect = error_type('temporary withdrawal failure')
    provider = Provider()
    service = MemoryPortalService()
    service._owned = provider
    service._portal_endpoint = endpoint

    await service.close()
    await service.close()

    endpoint.remove.assert_called_once_with()
    assert provider.closed == 1


@pytest.mark.asyncio
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_personal_local_portal_does_not_fallback_without_install_id(config, monkeypatch):
    from unittest.mock import Mock

    config['memory']['builtin']['jiuwen']['connection'] = 'local'
    launch = Mock(side_effect=AssertionError('launch requires a target installation'))
    publish = Mock(side_effect=AssertionError('missing install must not publish a proxy target'))
    monkeypatch.setattr('jiuwen_memory_entry.local.portal_agents.operator_url', launch)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.publish_portal_endpoint', publish)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.is_enterprise', lambda: False)
    provider = Provider()
    service = MemoryPortalService(ProviderRegistry(), lambda *_: provider)
    try:
        result = await service.open(config)
        assert result == {'mode': 'local', 'status': 'unavailable', 'code': 'portal_unavailable'}
        assert provider.links == 0
        launch.assert_not_called()
        publish.assert_not_called()
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_personal_local_portal_does_not_fallback_when_proxy_registration_fails(
    config, monkeypatch,
):
    from unittest.mock import Mock

    config['memory']['builtin']['jiuwen'].update(connection='local', install_id='jiuwenswarm-test')
    launch = Mock(return_value='http://127.0.0.1:12345/portal/#access=operator-once')
    publish = Mock(side_effect=OSError('private run directory unavailable'))
    monkeypatch.setattr('jiuwen_memory_entry.local.portal_agents.operator_url', launch)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.publish_portal_endpoint', publish)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.is_enterprise', lambda: False)
    service = MemoryPortalService(ProviderRegistry(), lambda *_: pytest.fail('must not create provider'))
    try:
        assert await service.open(config) == {
            'mode': 'local',
            'agent': memory_provider_identity(config)['agent_id'],
            'status': 'unavailable',
            'code': 'portal_unavailable',
        }
        publish.assert_called_once_with(12345)
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_enterprise_local_portal_keeps_ordinary_provider(config, monkeypatch):
    from unittest.mock import Mock

    config['memory']['builtin']['jiuwen'].update(connection='local', install_id='jiuwenswarm-test')
    launch = Mock(side_effect=AssertionError('enterprise must not use the local operator session'))
    monkeypatch.setattr('jiuwen_memory_entry.local.portal_agents.operator_url', launch)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.is_enterprise', lambda: True)
    provider = Provider()
    service = MemoryPortalService(ProviderRegistry(), lambda *_: provider)
    try:
        result = await service.open(config)
        assert result['status'] == 'ready'
        assert provider.links == 1
        launch.assert_not_called()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_default_agent_preferred_then_binding_is_stable(config):
    registry = ProviderRegistry()
    service = MemoryPortalService(registry, factory=lambda *_: pytest.fail('must borrow'))
    key = memory_portal_configuration(config)
    providers = [Provider() for _ in range(3)]
    for provider, agent in zip(providers, ['other', 'main_agent', 'main_agent']):
        await provider.initialize()
        registry.register(provider, key, agent)
    result = await service.open(config)
    assert result['agent'] == 'main_agent'
    assert [provider.links for provider in providers] == [0, 1, 0]
    await service.open(config)
    assert providers[1].links == 2
    await service.close()
    assert [provider.closed for provider in providers] == [0, 0, 0]


@pytest.mark.asyncio
async def test_other_agent_is_not_selected_when_no_matching_provider_exists(config):
    registry = ProviderRegistry()
    other, owned = Provider(), Provider()
    await other.initialize()
    registry.register(other, memory_portal_configuration(config), 'team-expert')
    service = MemoryPortalService(registry, lambda *_: owned)
    try:
        result = await service.open(config)
        assert result['agent'] == 'main_agent'
        assert other.links == 0
        assert owned.identity['agent_id'] == 'main_agent'
    finally:
        await service.close()
    assert other.closed == 0
    assert owned.closed == 1


@pytest.mark.asyncio
async def test_concurrent_opens_initialize_once_and_close_on_config_change(config):
    made = []
    def factory(*_):
        provider = Provider()
        made.append(provider)
        return provider
    service = MemoryPortalService(ProviderRegistry(), factory)
    results = await asyncio.gather(*(service.open(config) for _ in range(12)))
    assert len(made) == 1
    assert len({result['url'] for result in results}) == 12
    assert made[0].identity == {
        'user_id': 'alice', 'scope_id': 'org', 'agent_id': 'main_agent',
        'session_id': '', 'space': '',
    }
    changed = copy.deepcopy(config)
    changed['memory']['builtin']['jiuwen']['space'] = 'other-space'
    await service.configure(changed)
    assert made[0].closed == 1
    await service.open(changed)
    assert len(made) == 2
    await service.close()
    assert made[1].closed == 1


@pytest.mark.asyncio
async def test_failed_initialization_cleans_resources_and_can_retry(config):
    failed, success = Provider(fail=True), Provider()
    candidates = iter([failed, success])
    service = MemoryPortalService(ProviderRegistry(), lambda *_: next(candidates))
    assert (await service.open(config))['status'] == 'unavailable'
    assert failed.closed == 1
    assert (await service.open(config))['status'] == 'ready'
    await service.close()


@pytest.mark.asyncio
async def test_transient_failure_does_not_switch_agent(config):
    class Unavailable(Provider):
        async def open_portal(self):
            raise TimeoutError()
    first, second = Unavailable(), Provider()
    registry = ProviderRegistry()
    key = memory_portal_configuration(config)
    for provider, agent in [(first, 'main_agent'), (second, 'other')]:
        await provider.initialize()
        registry.register(provider, key, agent)
    service = MemoryPortalService(registry)
    for _ in range(2):
        result = await service.open(config)
        assert result['code'] == 'timeout'
        assert result['agent'] == 'main_agent'
    assert second.links == 0


@pytest.mark.asyncio
async def test_wrong_identity_not_borrowed_and_toggle_reuses_owned(config):
    registry = ProviderRegistry()
    stranger, owned = Provider(), Provider()
    await stranger.initialize()
    other = copy.deepcopy(config)
    other['memory']['builtin']['jiuwen']['user_id'] = 'bob'
    registry.register(stranger, memory_portal_configuration(other), 'main_agent')
    service = MemoryPortalService(registry, lambda *_: owned)
    try:
        opened = await service.open(config)
        assert stranger.links == 0
        off = copy.deepcopy(config)
        off['memory']['builtin']['jiuwen']['portal'] = {'enabled': False}
        for _ in range(3):
            links = owned.links
            await service.configure(off)
            assert (await service.open(off))['status'] == 'disabled'
            assert owned.links == links
            assert owned.closed == 0
            await service.configure(config)
            reopened = await service.open(config)
            assert reopened['status'] == 'ready'
            assert reopened['url'] != opened['url']
            assert owned.closed == 0
            opened = reopened
        off['memory']['builtin']['jiuwen']['space'] = 'other-space'
        await service.configure(off)
        assert owned.closed == 1
    finally:
        await service.close()
        await stranger.shutdown()
    assert owned.closed == 1
    assert stranger.links == 0


@pytest.mark.parametrize('value', [None, '', 'yes', 0, 1, [], {}])
def test_invalid_portal_switch_rejected(value):
    with pytest.raises(ValueError):
        parse_memory_updates({'memory_portal_enabled': value})


@pytest.mark.asyncio
async def test_missing_portal_switch_defaults_to_disabled(config):
    config['memory']['builtin']['jiuwen'].pop('portal')
    assert flatten_memory_config({}) == {'memory_portal_enabled': 'false'}
    assert flatten_memory_config(config) == {'memory_portal_enabled': 'false'}
    service = MemoryPortalService(ProviderRegistry(), factory=lambda *_: pytest.fail('must not create'))
    try:
        assert (await service.open(config))['status'] == 'disabled'
    finally:
        await service.close()


def test_settings_expose_only_portal_switch(config):
    config['memory']['builtin']['jiuwen']['api_key'] = 'do-not-return'
    assert flatten_memory_config(config) == {'memory_portal_enabled': 'true'}
    assert parse_memory_updates({'memory_portal_enabled': 'false'}) == {'memory_portal_enabled': False}
    assert parse_memory_updates({'memory_portal_enabled': True}) == {'memory_portal_enabled': True}


def test_config_save_preserves_connection_and_mode_options(tmp_path, monkeypatch):
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.common.config_panel import config_set_handlers as handlers

    path = tmp_path / 'config.yaml'
    path.write_text('memory:\n  builtin:\n    provider: jiuwen\n    jiuwen:\n      mode: sdk\n      sdk:\n        globals:\n          untouched: true\n')
    monkeypatch.setattr(config_module, 'CONFIG_YAML_PATH', path)
    monkeypatch.setattr(handlers, 'get_config_raw', lambda: config_module.load_yaml_round_trip(path))
    monkeypatch.setattr('jiuwenswarm.common.utils.external_cli_state_sidecar_path',
                        lambda _workspace: tmp_path / 'external-cli-state.json')
    original = copy.deepcopy(config_module.load_yaml_round_trip(path)['memory']['builtin'])
    for enabled in ('false', 'true'):
        changed = handlers.apply_config_payload({'memory_portal_enabled': enabled})
        assert set(changed.yaml_updated) == {'memory_portal_enabled'}
        saved = config_module.load_yaml_round_trip(path)
        builtin = copy.deepcopy(saved['memory']['builtin'])
        assert builtin['jiuwen'].pop('portal')['enabled'] is (enabled == 'true')
        assert builtin == original
        assert 'enabled' not in saved['memory']
        changes = handlers.ConfigChangeSet(changed.env_updates, changed.yaml_updated)
        assert changes.reload_options['reload_scopes'] == ['web_ui']
        assert flatten_memory_config(saved) == {'memory_portal_enabled': enabled}


@pytest.mark.asyncio
async def test_portal_rpc_uses_server_identity_not_request_parameters(config, monkeypatch):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import ConfigAdapter

    provider = Provider()
    service = MemoryPortalService(ProviderRegistry(), lambda *_: provider)
    monkeypatch.setattr('jiuwenswarm.common.config.get_config', lambda: config)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.get_memory_portal_service', lambda: service)
    request = AgentRequest(
        request_id='portal-open', channel_id='web', session_id='untrusted-session',
        user_id='untrusted-user', req_method=ReqMethod.MEMORY_PORTAL_OPEN,
        params={'user_id': 'bob', 'agent_id': 'another-agent'},
    )
    try:
        response = await ConfigAdapter().handle(request)
        assert response.ok and response.payload['status'] == 'ready'
        assert provider.identity['user_id'] == 'alice'
        assert provider.identity['agent_id'] == 'main_agent'
        assert provider.identity['session_id'] == ''
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_portal_save_does_not_reload_agents_or_stop_teams(config, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import reload_runtime_after_config_save

    service = SimpleNamespace(configure=AsyncMock())
    manager = SimpleNamespace(reload_agents_config=AsyncMock())
    monkeypatch.setattr('jiuwenswarm.common.config.get_config', lambda: config)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.get_memory_portal_service', lambda: service)
    stop_paused = AsyncMock(return_value=0)
    monkeypatch.setattr(
        'jiuwenswarm.agents.harness.team.stop_all_paused_team_session_runtimes_across_managers',
        stop_paused,
    )
    await reload_runtime_after_config_save(
        manager, {'memory_portal_enabled'}, config_payload={'modes': {}},
        reload_options={'reload_scopes': ['web_ui'], 'target_channel_id': 'web'},
    )
    service.configure.assert_awaited_once_with(config)
    stop_paused.assert_not_awaited()
    manager.reload_agents_config.assert_not_awaited()
    await reload_runtime_after_config_save(
        manager, {'memory_portal_enabled', 'models.defaults'}, config_payload=config,
        reload_options={'reload_scopes': ['web_ui', 'model'], 'target_channel_id': 'web'},
    )
    manager.reload_agents_config.assert_awaited_once()
    assert manager.reload_agents_config.await_args.kwargs['target_channel_id'] == 'web'
    stop_paused.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['save', 'rpc'])
@pytest.mark.parametrize('reload_fails', [False, True])
async def test_portal_failure_does_not_change_agent_reload_result(config, monkeypatch, caplog, entry, reload_fails):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from jiuwenswarm.server.handlers.ops import handle_agent_reload_config
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import reload_runtime_after_config_save

    service = SimpleNamespace(configure=AsyncMock(side_effect=RuntimeError('portal-fake-secret')))
    reload = AsyncMock(side_effect=RuntimeError('agent reload failed') if reload_fails else None)
    manager = SimpleNamespace(reload_agents_config=reload)
    monkeypatch.setattr('jiuwenswarm.server.runtime.memory_portal.get_memory_portal_service', lambda: service)
    monkeypatch.setattr(
        'jiuwenswarm.agents.harness.team.stop_all_paused_team_session_runtimes_across_managers',
        AsyncMock(return_value=0),
    )
    if entry == 'save':
        operation = reload_runtime_after_config_save(
            manager, {'permissions_enabled'}, config_payload=config,
            reload_options={'reload_scopes': ['permissions']},
        )
        if reload_fails:
            with pytest.raises(RuntimeError, match='agent reload failed'):
                await operation
        else:
            assert await operation is True
    else:
        sink = SimpleNamespace(send_response=AsyncMock())
        ctx = SimpleNamespace(
            request=SimpleNamespace(request_id='reload-test', channel_id='web', params={
                'config': config, 'reload_scopes': ['permissions'],
            }),
            services=SimpleNamespace(agent_manager=manager), sink=sink,
        )
        await handle_agent_reload_config(ctx)
        assert sink.send_response.await_args.args[0].ok is not reload_fails
    service.configure.assert_awaited_once_with(config)
    reload.assert_awaited_once()
    assert 'Memory Portal configuration update failed (RuntimeError)' in caplog.text
    assert 'portal-fake-secret' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('change_connection', [False, True])
async def test_config_save_during_initialization_remains_responsive(config, monkeypatch, change_connection):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from jiuwenswarm.server.runtime import memory_portal
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import reload_runtime_after_config_save

    started, resume = asyncio.Event(), asyncio.Event()

    class SlowProvider(Provider):
        async def initialize(self, **identity):
            started.set()
            await resume.wait()
            await super().initialize(**identity)

    providers = [SlowProvider(), Provider()]
    made = []

    def factory(*_):
        provider = providers[len(made)]
        made.append(provider)
        return provider

    service = MemoryPortalService(ProviderRegistry(), factory)
    manager = SimpleNamespace(reload_agents_config=AsyncMock())
    monkeypatch.setattr(memory_portal, 'get_memory_portal_service', lambda: service)
    monkeypatch.setattr(memory_portal, '_CONFIGURE_LOCK_WAIT_SECONDS', 0.01, raising=False)
    saved = copy.deepcopy(config)
    if change_connection:
        saved['memory']['builtin']['jiuwen']['space'] = 'new-space'
    else:
        saved['memory']['builtin']['jiuwen']['portal']['enabled'] = False
    opening = asyncio.create_task(service.open(config))
    try:
        await asyncio.wait_for(started.wait(), 1)
        changed_keys = {'memory_connection'} if change_connection else {'memory_portal_enabled'}
        assert await asyncio.wait_for(reload_runtime_after_config_save(
            manager, changed_keys, config_payload=saved,
        ), 1)
        assert not opening.done()
        if change_connection:
            manager.reload_agents_config.assert_awaited_once()
        else:
            manager.reload_agents_config.assert_not_awaited()
        resume.set()
        assert (await opening)['status'] == 'ready'
        result = await service.open(saved)
        if change_connection:
            assert result['status'] == 'ready'
            assert providers[0].closed == 1
            assert providers[1].identity['space'] == 'new-space'
        else:
            assert result['status'] == 'disabled'
            assert providers[0].closed == 0
            assert (await service.open(config))['status'] == 'ready'
            assert len(made) == 1
    finally:
        resume.set()
        await opening
        await service.close()


@pytest.mark.asyncio
async def test_borrowed_provider_is_called_on_its_initialization_loop(config):
    from threading import Thread

    loop = asyncio.new_event_loop()
    thread = Thread(target=loop.run_forever, daemon=True)
    thread.start()
    registry = ProviderRegistry()

    class LoopProvider(Provider):
        async def open_portal(self):
            assert asyncio.get_running_loop() is loop
            return await super().open_portal()

    provider = LoopProvider()

    async def initialize():
        await provider.initialize()
        registry.register(provider, memory_portal_configuration(config), 'main_agent')

    service = MemoryPortalService(registry, lambda *_: pytest.fail('must borrow'))
    try:
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(initialize(), loop))
        assert (await service.open(config))['status'] == 'ready'
        await service.close()
        assert provider.closed == 0
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(provider.shutdown(), loop))
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()


@pytest.mark.asyncio
async def test_shutdown_failure_does_not_prevent_other_provider_cleanup(config, monkeypatch):
    from jiuwenswarm.server.runtime import memory_portal

    class RetryShutdown(Provider):
        async def shutdown(self):
            if self.fail:
                self.fail = False
                raise RuntimeError('temporary close error')
            await super().shutdown()

    failed, good = RetryShutdown(), Provider()
    first = MemoryPortalService(ProviderRegistry(), lambda *_: failed)
    second = MemoryPortalService(ProviderRegistry(), lambda *_: good)
    await first.open(config)
    await second.open(config)
    failed.fail = True
    services = {'first': first, 'second': second}
    monkeypatch.setattr(memory_portal, '_services', services)
    await memory_portal.close_memory_portal_services()
    assert good.closed == 1
    assert list(services) == ['first']
    await memory_portal.close_memory_portal_services()
    assert failed.closed == 1
    assert not services


@pytest.mark.asyncio
async def test_portal_is_independent_of_single_agent_engine_and_memory_switches(config):
    config['memory'].update(engine='external', mode='cloud')
    config['modes'] = {'agent': {'memory': {'enabled': False}}, 'code': {'memory': {'enabled': False}}}
    provider = Provider()
    service = MemoryPortalService(ProviderRegistry(), lambda *_: provider)
    try:
        assert (await service.open(config))['status'] == 'ready'
        config['memory']['builtin']['jiuwen']['portal'] = {'enabled': False}
        assert (await service.open(config))['status'] == 'disabled'
        assert provider.closed == 0
    finally:
        await service.close()
    assert provider.closed == 1


def test_portal_preserves_configured_identity_instead_of_runtime_name(config):
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import memory_provider_identity

    config['memory']['builtin']['jiuwen'].update(agent_id='configured-agent', session_id='memory-session')
    assert memory_provider_identity(config, 'runtime-agent-name')['agent_id'] == 'configured-agent'
    assert memory_provider_identity(config, 'another-runtime')['session_id'] == 'memory-session'


def test_factory_reuses_connection_holder_without_per_session_portal_ids(config, monkeypatch):
    from types import SimpleNamespace
    adapter = pytest.importorskip('jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider')
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder

    class CaptureProvider:
        def __init__(self, **options):
            self.options = options

        def is_available(self):
            return True

    holder = SimpleNamespace()
    monkeypatch.setattr(adapter, 'AgentMemoryMemoryProvider', CaptureProvider)
    monkeypatch.setattr(builder, 'memory_connection_options', lambda _: ({'document_runtime_holder': holder}, None))
    first = builder.build_jiuwen_memory_provider(config, 'runtime-a')
    second = builder.build_jiuwen_memory_provider(config, 'runtime-b')
    assert first.options['document_runtime_holder'] is second.options['document_runtime_holder'] is holder
    assert first.options['agent_id'] == second.options['agent_id'] == 'main_agent'
    assert 'instance_id' not in first.options['portal']
    assert 'port' not in first.options['portal']


@pytest.mark.parametrize('scene', ['agent', 'code', 'team'])
def test_portal_switch_does_not_block_rail_construction(config, scene, monkeypatch):
    from types import SimpleNamespace
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder

    config['memory']['enabled'] = False
    config['memory']['builtin']['jiuwen']['portal'] = {'enabled': False}
    provider = SimpleNamespace(is_available=lambda: True)
    rail = object()
    spec = SimpleNamespace(provider_options={}, rail_options={}, rail_factory=lambda *args, **kwargs: rail)
    monkeypatch.setitem(builder.SCENE_FACTORIES, scene, lambda *_: spec)
    monkeypatch.setattr(builder, 'memory_connection_options', lambda *args, **kwargs: ({}, None))
    monkeypatch.setattr(builder, '_instantiate_memory_provider', lambda *args, **kwargs: provider)
    assert builder.build_jiuwen_memory_rail(config, scene=scene) is rail
    assert builder.build_jiuwen_memory_provider(config) is provider


@pytest.mark.parametrize('scene', ['agent', 'code', 'team'])
@pytest.mark.asyncio
async def test_existing_provider_keeps_memory_operations_when_portal_is_disabled(config, scene, monkeypatch):
    from unittest.mock import AsyncMock
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder
    adapter = pytest.importorskip('jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider')

    class Base:
        def __init__(self, **kwargs):
            pass
        prefetch = AsyncMock(return_value='stored fact')
        sync_turn = AsyncMock(return_value={'saved': True})
        handle_tool_call = AsyncMock(return_value='{"success": true}')
        on_session_end = AsyncMock()
        open_portal = AsyncMock(return_value='http://localhost:1234/portal/')
        def get_tool_schemas(self):
            return [{'name': 'read'}]

    monkeypatch.setattr(adapter, 'AgentMemoryMemoryProvider', Base)
    monkeypatch.setattr('jiuwenswarm.common.config.get_config', lambda: config)
    provider = builder._instantiate_memory_provider(
        config, options={}, markdown_root=None, scene=scene, provider_options={}, agent_id='main_agent',
    )
    fingerprint = builder.jiuwen_builtin_config_fingerprint(config)
    config['memory']['enabled'] = False
    config['memory']['builtin']['jiuwen']['portal'] = {'enabled': False}
    assert builder.jiuwen_builtin_config_fingerprint(config) == fingerprint
    assert provider.get_tool_schemas() == [{'name': 'read'}]
    assert await provider.prefetch('query') == 'stored fact'
    assert await provider.sync_turn('user', 'answer') == {'saved': True}
    assert await provider.handle_tool_call('read', {}) == '{"success": true}'
    await provider.on_session_end([])
    assert await provider.open_portal() is None
    for method in (Base.prefetch, Base.sync_turn, Base.handle_tool_call, Base.on_session_end):
        method.assert_awaited_once()
    Base.open_portal.assert_not_awaited()
    config['memory']['builtin']['jiuwen']['portal']['enabled'] = True
    assert await provider.open_portal() == 'http://localhost:1234/portal/'
    Base.open_portal.assert_awaited_once()


def test_portal_switch_preserves_memory_mode_and_engine_gates(config):
    from types import SimpleNamespace
    from jiuwenswarm.agents.harness.common.memory.config import is_memory_enabled
    from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
        is_builtin_memory_allowed, is_external_memory_allowed,
    )
    from jiuwenswarm.common.team_memory_binding import uses_jiuwen_team_memory
    from jiuwenswarm.agents.swarm.providers import team_memory

    config['memory']['enabled'] = False
    config['memory']['builtin']['jiuwen']['portal'] = {'enabled': False}
    config['memory']['engine'] = 'both'
    config['modes'] = {'agent': {'memory': {'enabled': True}}, 'code': {'memory': {'enabled': True}}}
    for mode in ('agent.work.normal', 'agent.code.normal'):
        assert is_memory_enabled(mode, config)
    assert is_builtin_memory_allowed(config)
    assert is_external_memory_allowed(config)
    for mode in ('team.work.normal', 'team.code.normal'):
        ctx = SimpleNamespace(config=config, mode=mode, memory_team='team-key', extras={},
                              memory_project='project', member_name='leader', memory_group='',
                              memory_experts={}, role='leader')
        assert uses_jiuwen_team_memory(config, mode)
        rail = team_memory.build_team_memory({}, ctx)[-1]
        assert isinstance(rail, team_memory.TeamMemoryMount)
    config['modes']['code']['memory']['enabled'] = False
    assert not is_memory_enabled('agent.code.normal', config)
    assert is_memory_enabled('agent.work.normal', config)


def test_frame_origin_option_is_no_longer_forwarded(config):
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import memory_portal_options
    config['memory']['builtin']['jiuwen']['portal'] = {'enabled': True, 'allowed_frame_origins': ['https://old.example']}
    assert memory_portal_options(config) == {'enabled': True}


@pytest.mark.asyncio
@pytest.mark.parametrize('blocked_stage', ['lock', 'configuration'])
async def test_open_timeout_includes_lock_and_configuration(config, monkeypatch, blocked_stage):
    provider = Provider()
    service = MemoryPortalService(ProviderRegistry(), lambda *_: provider)
    unblock = asyncio.Event()
    if blocked_stage == 'lock':
        await service._lock.acquire()
    else:
        assert (await service.open(config))['status'] == 'ready'
        original_shutdown = provider.shutdown

        async def blocked_shutdown():
            await unblock.wait()
            await original_shutdown()

        monkeypatch.setattr(provider, 'shutdown', blocked_shutdown)
        config['memory']['builtin']['jiuwen']['space'] = 'changed'
    original_timeout = asyncio.timeout
    monkeypatch.setattr(asyncio, 'timeout', lambda _: original_timeout(0.02))
    try:
        result = await asyncio.wait_for(service.open(config), timeout=1)
        assert result['status'] == 'unavailable'
        assert result['code'] == 'timeout'
    finally:
        unblock.set()
        if blocked_stage == 'lock':
            service._lock.release()
        monkeypatch.setattr(asyncio, 'timeout', original_timeout)
        await service.close()
    assert (await service.open(config))['status'] == 'ready'
    await service.close()


@pytest.mark.asyncio
async def test_managed_portal_returns_a_same_origin_path(config):
    launch = AsyncMock(return_value=('main_agent', 'http://127.0.0.1:12345/portal/#access=one-use'))
    service = MemoryPortalService(managed_open=launch)
    result = await service.open(config)
    assert result == {'status': 'ready', 'mode': 'http', 'agent': 'main_agent',
                      'url': '/portal/#access=one-use'}


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['/v1/add', '/portal/?target=elsewhere'])
async def test_managed_portal_rejects_unexpected_paths(config, path):
    launch = AsyncMock(return_value=('main_agent', 'http://127.0.0.1:12345' + path))
    result = await MemoryPortalService(managed_open=launch).open(config)
    assert result['status'] == 'unavailable'
    assert 'url' not in result
