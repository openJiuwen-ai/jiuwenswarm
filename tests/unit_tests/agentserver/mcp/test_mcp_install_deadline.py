"""Installation deadlines preserve the installed package on connect timeout."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.server.runtime.mcp import marketplace_ops, marketplace, connection_ops, registry


@pytest.mark.asyncio
async def test_cancelled_install_does_not_continue_connect(monkeypatch):
    started = asyncio.Event()

    async def stall(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(marketplace, 'install_hub_mcp', AsyncMock(return_value={'name': 'feishu'}))
    monkeypatch.setattr(connection_ops, 'run_mcp_connect_flow', stall)
    cancel = []
    monkeypatch.setattr(registry, 'cancel_connect', cancel.append)
    task = asyncio.create_task(marketplace_ops.execute_install(SimpleNamespace(), {'id': 'asset'}))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancel == ['feishu']


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['download', 'connect', 'connected', 'auth_required', 'credentials_required'])
async def test_install_wire_returns_one_terminal_frame(monkeypatch, phase):
    """Exercise the request handler, real E2A encoding and a loopback WebSocket."""
    import json
    import websockets
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.context import build_ws_request_context
    from jiuwenswarm.server.handlers.mcp_hub import handle_mcp_request

    async def stall(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(marketplace_ops, 'INSTALL_DOWNLOAD_TIMEOUT_SECONDS', 0.03, raising=False)
    monkeypatch.setattr(marketplace_ops, 'INSTALL_CONNECT_TIMEOUT_SECONDS', 0.03, raising=False)
    monkeypatch.setattr(marketplace, 'install_hub_mcp', stall if phase == 'download' else AsyncMock(return_value={'name': 'feishu', 'installed': True}))
    monkeypatch.setattr(connection_ops, 'run_mcp_connect_flow', stall if phase == 'connect' else AsyncMock(return_value={'type': phase, 'name': 'feishu'}))
    monkeypatch.setattr(registry, 'cancel_connect', lambda name: None)

    async def dispatch(ws):
        message = json.loads(await ws.recv())
        request = AgentRequest(request_id=message['id'], channel_id='web', req_method=ReqMethod.MCP_INSTALL, params=message['params'])
        await asyncio.wait_for(
            handle_mcp_request(build_ws_request_context(SimpleNamespace(), ws, request, asyncio.Lock())),
            0.5,
        )

    async with websockets.serve(dispatch, '127.0.0.1', 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with websockets.connect(f'ws://127.0.0.1:{port}') as ws:
            await ws.send(json.dumps({'id': 'issue-8440-'+phase, 'params': {'id': 'feishu'}}))
            frame = json.loads(await asyncio.wait_for(ws.recv(), 0.3))
            assert frame['request_id'] == 'issue-8440-' + phase
            assert frame['is_final'] is True
            assert frame['status'] == ('failed' if phase == 'download' else 'succeeded')
            with pytest.raises(websockets.exceptions.ConnectionClosedOK):
                await ws.recv()
            body = frame['body']
            payload = body.get('result') or body.get('details')
            assert payload['type'] == ('install_failed' if phase == 'download' else 'installed')
            if phase != 'download':
                assert payload['connect']['type'] == ('connect_failed' if phase == 'connect' else phase)


@pytest.mark.asyncio
async def test_legacy_worker_install_uses_same_deadline(monkeypatch):
    from jiuwenswarm.server.management.mcp import McpManagement
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod

    async def stall(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(marketplace_ops, 'INSTALL_DOWNLOAD_TIMEOUT_SECONDS', 0.02)
    monkeypatch.setattr(marketplace, 'install_hub_mcp', stall)
    services = SimpleNamespace(encode_response=lambda response, **kwargs: response, send=AsyncMock())
    host = SimpleNamespace(services=services)
    provider = McpManagement(host)
    request = AgentRequest(request_id='legacy-8440', channel_id='web', req_method=ReqMethod.MCP_INSTALL, params={'id': 'feishu'})
    await asyncio.wait_for(provider._handle_mcp_install(None, request, asyncio.Lock()), 0.3)
    response = services.send.await_args.args[1]
    assert response.ok is False
    assert response.payload['type'] == 'install_failed'


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['install', 'status', 'auth', 'skills'])
async def test_timeout_during_cli_steps_does_not_write_connection(monkeypatch, stage):
    import threading
    import time
    from jiuwenswarm.server.runtime.mcp import cli_driver, state_store, skill_installer

    done = threading.Event()
    writes = []
    calls = []
    install = SimpleNamespace(version_ok=True, version='1', min_version='1')

    class Driver:
        manifest = SimpleNamespace(status_cmd='', auth_suppress_browser=False)

        def __init__(self, name):
            pass

        def install(self):
            if stage == 'install':
                time.sleep(0.08)
            return install

        def auth_steps_count(self):
            calls.append('steps')
            return 1

        def status(self):
            if stage == 'status':
                time.sleep(0.08)
            return SimpleNamespace(authenticated=stage != 'auth')

        def auth_step(self, index):
            time.sleep(0.08)
            return SimpleNamespace(needs_user_action=False, succeeded=True)

    def skills(name):
        calls.append('skills')
        if stage == 'skills':
            time.sleep(0.08)
        return {'installed': ['test-skill']}

    def connect(name):
        try:
            return registry._connect_cli(name, 0)
        finally:
            done.set()

    monkeypatch.setattr(cli_driver, 'CliDriver', Driver)
    monkeypatch.setattr(skill_installer, 'install_mcp_skills', skills)
    monkeypatch.setattr(registry, '_marketplace_mcp_cfg', lambda name: None)
    monkeypatch.setattr(state_store, 'upsert_mcp_record', lambda *args, **kwargs: writes.append(args))
    monkeypatch.setattr(registry, 'connect_mcp', connect)
    monkeypatch.setattr(registry, 'cancel_connect', lambda name: {'type': 'cancelled'})
    monkeypatch.setattr(marketplace, 'install_hub_mcp', AsyncMock(return_value={'name': 'feishu'}))
    monkeypatch.setattr(marketplace_ops, 'INSTALL_CONNECT_TIMEOUT_SECONDS', 0.02)
    registry.clear_connect_cancel('feishu')
    ok, payload = await marketplace_ops.execute_install(SimpleNamespace(), {'id': 'asset'})
    assert ok and payload['connect']['type'] == 'connect_failed'
    # A retry must not revive the worker from the previous attempt.
    registry.clear_connect_cancel('feishu')
    assert await asyncio.to_thread(done.wait, 2)
    assert writes == []
    if stage == 'install':
        assert 'steps' not in calls
    if stage == 'status':
        assert 'skills' not in calls


@pytest.mark.asyncio
@pytest.mark.parametrize('slow', [False, True])
async def test_skill_only_connection_commits_only_when_not_cancelled(monkeypatch, slow):
    import threading
    import time
    from jiuwenswarm.server.runtime.mcp import credential, state_store

    done = threading.Event()
    writes = []

    def install_skills(name):
        if slow:
            time.sleep(0.08)
        return ['a-skill']

    def connect(name):
        try:
            return original_connect(name)
        finally:
            done.set()

    original_connect = registry.connect_mcp
    monkeypatch.setattr(registry, '_resolve_package', lambda name: SimpleNamespace(integration_type='skill-only', skill_dirs=['skills']))
    monkeypatch.setattr(registry, 'build_config_entry', lambda name: None)
    monkeypatch.setattr(credential, 'detect_credential_kind', lambda name: '')
    monkeypatch.setattr(credential, 'required_tokens_from_schema', lambda name: [])
    monkeypatch.setattr(registry, '_install_bundled_skills_safe', install_skills)
    monkeypatch.setattr(state_store, 'upsert_mcp_record', lambda *args, **kwargs: writes.append(args))
    monkeypatch.setattr(registry, 'connect_mcp', connect)
    monkeypatch.setattr(registry, 'cancel_connect', lambda name: {'type': 'cancelled'})
    monkeypatch.setattr(marketplace, 'install_hub_mcp', AsyncMock(return_value={'name': 'feishu'}))
    monkeypatch.setattr(marketplace_ops, 'INSTALL_CONNECT_TIMEOUT_SECONDS', 0.02)
    services = SimpleNamespace(agent_manager=SimpleNamespace(probe_mcp_live_connection=AsyncMock(return_value=(True, '')), sync_mcp_credentials=lambda: None))
    registry.clear_connect_cancel('feishu')
    ok, payload = await marketplace_ops.execute_install(services, {'id': 'asset'})
    assert ok
    assert await asyncio.to_thread(done.wait, 2)
    assert bool(writes) is (not slow)
    assert payload['connect']['type'] == ('connect_failed' if slow else 'connected')


def test_cancel_custom_connection_still_rolls_back_to_registered(monkeypatch):
    from jiuwenswarm.server.runtime.mcp import cli_driver, state_store

    writes = []
    monkeypatch.setattr(registry, '_resolve_package', lambda name: None)
    monkeypatch.setattr(state_store, 'get_mcp_record', lambda name: {'state': 'connecting'})
    monkeypatch.setattr(state_store, 'set_mcp_state', lambda name, **kwargs: writes.append((name, kwargs['state'])))
    monkeypatch.setattr(cli_driver, 'cancel_pending_auth_proc', lambda name: None)
    try:
        registry.cancel_connect('custom-8440')
        assert writes == [('custom-8440', 'registered')]
    finally:
        registry.clear_connect_cancel('custom-8440')
