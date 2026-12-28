# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Generic provider discovery and lifecycle contracts, using synthetic tokens."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import json
import time

import httpx
import pytest

from jiuwenswarm.server.runtime.mcp import oauth_flow as oauth, credential, registry

RESOURCE = 'https://mcp.example.test/team/stream'
ISSUER = 'https://login.example.test'
META = 'https://mcp.example.test/custom/resource'


def client_factory(handler):
    return lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


@pytest.fixture
def package(monkeypatch, tmp_path):
    obj = SimpleNamespace(credentials_type='oauth', integration_type='remote-mcp',
                          raw={'oauth': {'client_name': 'Example MCP Client', 'scopes': ['mcp:tools']}},
                          server_config={'url': RESOURCE, 'type': 'streamable-http'})
    monkeypatch.setattr(registry, '_resolve_package', lambda name: obj)
    monkeypatch.setattr(oauth, 'get_workspace_dir', lambda: tmp_path)
    monkeypatch.setattr(credential, 'get_workspace_dir', lambda: tmp_path)
    return obj


def discovery_handler(request):
    assert 'authorization' not in request.headers
    url = str(request.url)
    if url == RESOURCE:
        assert request.method == 'POST'
        assert json.loads(request.content)['method'] == 'initialize'
        return httpx.Response(401, headers={'WWW-Authenticate': f'Bearer error_description="one, two", resource_metadata="{META}"'})
    if url == META:
        return httpx.Response(200, json={'resource': RESOURCE, 'authorization_servers': [ISSUER]})
    if url == ISSUER + '/.well-known/oauth-authorization-server':
        return httpx.Response(200, json={'issuer': ISSUER, 'authorization_endpoint': ISSUER + '/authorize',
            'token_endpoint': ISSUER + '/token', 'registration_endpoint': ISSUER + '/register',
            'revocation_endpoint': ISSUER + '/revoke', 'response_types_supported': ['code'],
            'token_endpoint_auth_methods_supported': ['none'], 'code_challenge_methods_supported': ['S256']})
    if url == ISSUER + '/register':
        body = json.loads(request.content)
        assert body['client_name'] == 'Example MCP Client'
        assert body['application_type'] == 'native'
        return httpx.Response(201, json={'client_id': 'synthetic-client'})
    if url == ISSUER + '/token':
        data = parse_qs(request.content.decode())
        assert data['resource'] == [RESOURCE]
        return httpx.Response(200, json={'access_token': 'synthetic-access', 'refresh_token': 'synthetic-refresh', 'expires_in': 3600})
    raise AssertionError(url)


def test_package_authorization_roundtrip_and_restart(package, tmp_path):
    factory = client_factory(discovery_handler)
    manager = oauth.OAuthFlowManager(tmp_path, http_client=factory)
    start = manager.start('example', 'http://127.0.0.1:19000')
    query = parse_qs(urlsplit(start['auth_url']).query)
    assert query['resource'] == [RESOURCE]
    assert query['code_challenge_method'] == ['S256']
    restarted = oauth.OAuthFlowManager(tmp_path, http_client=factory)
    assert restarted.complete({'state': query['state'][0], 'code': 'synthetic-code'})
    store = credential.CredentialStore(workspace_dir=tmp_path)
    data = store.get_all('example')
    assert data['OAUTH_RESOURCE'] == RESOURCE
    assert data['OAUTH_REVOCATION_ENDPOINT'] == ISSUER + '/revoke'
    assert float(data['OAUTH_EXPIRES_AT']) > time.time()
    assert 'synthetic-access' not in store._path('example').read_text()


@pytest.mark.parametrize('kind', ['token', 'cli-oauth', ''])
def test_non_oauth_package_is_not_promoted(package, kind):
    package.credentials_type = kind
    with pytest.raises(oauth.McpOAuthError, match='does not declare'):
        oauth.OAuthFlowManager._provider('example')


@pytest.mark.parametrize('url', ['http://example.test/meta', 'https://user:pass@example.test/meta', 'https://example.test/meta#fragment'])
def test_unsafe_hint_rejected(url):
    with pytest.raises(oauth.McpOAuthError):
        oauth._resource_metadata_hint(f'Bearer resource_metadata="{url}"')


def test_other_challenge_does_not_supply_bearer_metadata():
    assert oauth._resource_metadata_hint('Basic realm="demo", resource_metadata="https://bad.test/meta"') is None
    assert oauth._resource_metadata_hint(f'Basic realm="demo", Bearer resource_metadata="{META}"') == META


@pytest.mark.parametrize('fallback', ['path', 'root'])
def test_discovery_fallback_without_hint(fallback):
    paths = []
    def handler(request):
        paths.append(str(request.url))
        if request.method == 'POST':
            return httpx.Response(401)
        target = 'https://mcp.example.test/.well-known/oauth-protected-resource'
        if fallback == 'path':
            target += '/team/stream'
        return httpx.Response(200, json={'resource': RESOURCE}) if str(request.url) == target else httpx.Response(404)
    with client_factory(handler)() as client:
        assert oauth._discover_protected_resource(client, {'mcp_url': RESOURCE, 'package_oauth': True})['resource'] == RESOURCE
    assert len(paths) == (2 if fallback == 'path' else 3)


@pytest.mark.parametrize('status,body', [(302, {}), (200, {}), (200, {'resource': RESOURCE + '/'})])
def test_advertised_metadata_cannot_downgrade(status, body):
    calls = []
    def handler(request):
        calls.append(str(request.url))
        if request.method == 'POST':
            return httpx.Response(401, headers={'WWW-Authenticate': f'Bearer resource_metadata="{META}"'})
        return httpx.Response(status, json=body, headers={'Location': 'https://other.test/'})
    with client_factory(handler)() as client, pytest.raises(oauth.McpOAuthError):
        oauth._discover_protected_resource(client, {'mcp_url': RESOURCE, 'package_oauth': True})
    assert calls == [RESOURCE, META]


def grant(tmp_path, name='example', **extra):
    store = credential.CredentialStore(workspace_dir=tmp_path)
    data = {'OAUTH_RESOURCE': RESOURCE, 'OAUTH_CLIENT_ID': 'synthetic-client',
            'OAUTH_ACCESS_TOKEN': 'synthetic-old', 'OAUTH_REFRESH_TOKEN': 'synthetic-refresh',
            'OAUTH_TOKEN_ENDPOINT': ISSUER + '/token', 'OAUTH_REVOCATION_ENDPOINT': ISSUER + '/revoke',
            'OAUTH_EXPIRES_AT': '1'}
    data.update(extra)
    store.replace_all(name, data)
    return store


def test_concurrent_refresh_rotates_once_and_survives_restart(tmp_path):
    store = grant(tmp_path)
    calls = []
    def handler(request):
        calls.append(parse_qs(request.content.decode()))
        time.sleep(0.03)
        return httpx.Response(200, json={'access_token': 'synthetic-new', 'refresh_token': 'synthetic-rotated', 'expires_in': 3600})
    def access(_):
        return oauth.access_token_for_request('example', tmp_path, RESOURCE, client_factory=client_factory(handler))
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(access, range(8))) == ['synthetic-new'] * 8
    assert len(calls) == 1
    assert calls[0]['resource'] == [RESOURCE]
    assert credential.CredentialStore(workspace_dir=tmp_path).get_all('example')['OAUTH_REFRESH_TOKEN'] == 'synthetic-rotated'
    assert store.get_all('example')['OAUTH_ACCESS_TOKEN'] == 'synthetic-new'


@pytest.mark.parametrize('error,status', [('invalid_grant', 400), ('temporarily_unavailable', 503)])
def test_refresh_failure_isolated(tmp_path, error, status):
    store = grant(tmp_path)
    grant(tmp_path, name='unrelated')
    with pytest.raises(oauth.McpOAuthError):
        oauth.access_token_for_request('example', tmp_path, RESOURCE,
            client_factory=client_factory(lambda request: httpx.Response(status, json={'error': error})))
    assert bool(store.get_all('example')) is (status == 503)
    assert store.get_all('unrelated')['OAUTH_ACCESS_TOKEN'] == 'synthetic-old'


def test_missing_rotated_refresh_token_retains_previous(tmp_path):
    store = grant(tmp_path)
    oauth.access_token_for_request('example', tmp_path, RESOURCE,
        client_factory=client_factory(lambda request: httpx.Response(200, json={'access_token': 'synthetic-new', 'expires_in': 90})))
    assert store.get_all('example')['OAUTH_REFRESH_TOKEN'] == 'synthetic-refresh'


@pytest.mark.parametrize('status', [200, 503])
def test_disconnect_revokes_and_always_deletes(tmp_path, status):
    store = grant(tmp_path)
    calls = []
    def handler(request):
        calls.append(parse_qs(request.content.decode()))
        return httpx.Response(status)
    oauth.disconnect_oauth('example', tmp_path, client_factory=client_factory(handler))
    assert [x['token_type_hint'][0] for x in calls] == ['refresh_token', 'access_token']
    assert store.get_all('example') == {}
    with pytest.raises(oauth.McpOAuthError):
        oauth.access_token_for_request('example', tmp_path, RESOURCE)


def test_refresh_cleanup_failure_keeps_original_error(tmp_path, monkeypatch):
    grant(tmp_path)
    def fail(self, name):
        raise RuntimeError('MCP credential storage unavailable')
    monkeypatch.setattr(credential.CredentialStore, 'delete_mcp', fail)
    with pytest.raises(oauth.McpOAuthError):
        oauth.access_token_for_request('example', tmp_path, RESOURCE,
            client_factory=client_factory(lambda request: httpx.Response(400, json={'error': 'invalid_grant'})))


def test_disconnect_survives_credential_cleanup_failure(tmp_path, monkeypatch):
    store = grant(tmp_path)
    def fail(self, name):
        raise RuntimeError('MCP credential storage unavailable')
    monkeypatch.setattr(credential.CredentialStore, 'delete_mcp', fail)
    oauth.disconnect_oauth('example', tmp_path, client_factory=client_factory(lambda request: httpx.Response(200)))
    assert store.get_all('example')['OAUTH_ACCESS_TOKEN'] == 'synthetic-old'


def test_callback_after_disconnect_cannot_restore_grant(package, tmp_path):
    manager = oauth.OAuthFlowManager(tmp_path, http_client=client_factory(discovery_handler))
    start = manager.start('example', 'http://127.0.0.1:19000')
    query = parse_qs(urlsplit(start['auth_url']).query)
    oauth.disconnect_oauth('example', tmp_path)
    with pytest.raises(oauth.McpOAuthError, match='disconnected'):
        manager.complete({'state': query['state'][0], 'code': 'synthetic-code'})
    assert credential.CredentialStore(workspace_dir=tmp_path).get_all('example') == {}


@pytest.mark.asyncio
async def test_request_time_auth_reloads_and_does_not_replay_401(tmp_path):
    store = grant(tmp_path, OAUTH_EXPIRES_AT=str(time.time() + 3600))
    binding = {'name': 'example', 'workspace': str(tmp_path), 'resource': RESOURCE}
    auth = oauth.HostOAuthAuth(binding)
    seen = []
    def handler(request):
        seen.append(request.headers['Authorization'])
        return httpx.Response(401 if len(seen) == 2 else 200)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), auth=auth) as client:
        assert (await client.post(RESOURCE)).status_code == 200
        data = store.get_all('example')
        data['OAUTH_ACCESS_TOKEN'] = 'synthetic-new'
        store.replace_all('example', data)
        assert (await client.post(RESOURCE)).status_code == 401
        with pytest.raises(oauth.McpOAuthError):
            await client.post('https://unrelated.test/mcp')
    assert seen == ['Bearer synthetic-old', 'Bearer synthetic-new']
    assert store.get_all('example')['OAUTH_EXPIRES_AT'] == '0'


def test_runtime_binding_requires_resource_and_placeholder(tmp_path, monkeypatch):
    from jiuwenswarm.common.mcp_config import build_mcp_credential_resolver, build_mcp_server_config
    monkeypatch.setattr(credential, 'get_workspace_dir', lambda: tmp_path)
    grant(tmp_path)
    resolver = build_mcp_credential_resolver('example')
    entry = {'name': 'example', 'transport': 'streamable-http', 'url': RESOURCE,
             'headers': {'Authorization': 'Bearer ${OAUTH_ACCESS_TOKEN}'}}
    runtime = build_mcp_server_config(entry, credential_resolver=resolver)
    assert runtime.params['host_oauth_binding']['resource'] == RESOURCE
    assert 'Authorization' not in runtime.auth_headers
    entry['url'] = 'https://different.test/mcp'
    assert build_mcp_server_config(entry, credential_resolver=resolver) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('transport', ['sse', 'streamable-http'])
async def test_real_sdk_uses_persisted_grant_per_request(tmp_path, transport):
    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import StreamableHttpClient
    from jiuwenswarm.common import mcp_dynamic_token_patch as patch
    from tests.unit_tests.common.test_mcp_dynamic_token_patch import (
        _serve, _build_sse_gateway_app, _build_streamable_gateway_app, _auth_for, _wait_record,
    )
    patch._reset_dynamic_token_state_for_tests()
    patch.apply_mcp_dynamic_token_patch()
    records = []
    app = _build_sse_gateway_app(records) if transport == 'sse' else _build_streamable_gateway_app(records)
    async with _serve(app) as base:
        resource = base + ('/sse' if transport == 'sse' else '/mcp')
        store = grant(tmp_path, OAUTH_RESOURCE=resource, OAUTH_EXPIRES_AT=str(time.time() + 3600))
        binding = {'name': 'example', 'workspace': str(tmp_path), 'resource': resource}
        cls = SseClient if transport == 'sse' else StreamableHttpClient
        client = cls(McpServerConfig(server_name='example', client_type=transport, server_path=resource,
                                     params={'host_oauth_binding': binding}))
        try:
            assert await client.connect(timeout=10)
            await _wait_record(records, 'notifications/initialized')
            assert _auth_for(records, 'initialize') == 'Bearer synthetic-old'
            data = store.get_all('example')
            data['OAUTH_ACCESS_TOKEN'] = 'synthetic-new'
            store.replace_all('example', data)
            records.clear()
            await client.call_tool('echo', {'text': 'hello'}, timeout=10)
            assert _auth_for(records, 'tools/call') == 'Bearer synthetic-new'
        finally:
            await client.disconnect(timeout=5)
            patch._reset_dynamic_token_state_for_tests()


def test_refresh_disconnect_race_cannot_restore_credentials(tmp_path):
    import threading
    store = grant(tmp_path)
    started, release = threading.Event(), threading.Event()
    def refresh_handler(request):
        started.set()
        assert release.wait(5)
        return httpx.Response(200, json={'access_token': 'synthetic-new', 'refresh_token': 'synthetic-new-refresh', 'expires_in': 3600})
    revoked = []
    def revoke_handler(request):
        revoked.append(parse_qs(request.content.decode())['token'][0])
        return httpx.Response(200)
    with ThreadPoolExecutor(max_workers=2) as pool:
        refreshing = pool.submit(oauth.access_token_for_request, 'example', tmp_path, RESOURCE,
                                 client_factory=client_factory(refresh_handler))
        assert started.wait(5)
        deleting = pool.submit(oauth.disconnect_oauth, 'example', tmp_path,
                               client_factory=client_factory(revoke_handler))
        release.set()
        assert refreshing.result(timeout=10) == 'synthetic-new'
        deleting.result(timeout=10)
    assert store.get_all('example') == {}
    assert revoked == ['synthetic-new-refresh', 'synthetic-new']


def _process_refresh(workspace):
    from pathlib import Path
    log = Path(workspace) / 'refresh-count.txt'
    def handler(request):
        with log.open('a') as output:
            output.write('refresh\n')
        time.sleep(0.05)
        return httpx.Response(200, json={'access_token': 'synthetic-process-token', 'expires_in': 3600})
    return oauth.access_token_for_request('example', Path(workspace), RESOURCE, client_factory=client_factory(handler))


def test_refresh_serializes_across_processes(tmp_path):
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    grant(tmp_path)
    with ProcessPoolExecutor(max_workers=3, mp_context=multiprocessing.get_context('spawn')) as pool:
        assert list(pool.map(_process_refresh, [str(tmp_path)] * 3)) == ['synthetic-process-token'] * 3
    assert (tmp_path / 'refresh-count.txt').read_text().splitlines() == ['refresh']


def test_old_401_does_not_expire_new_grant(tmp_path):
    store = grant(tmp_path, OAUTH_ACCESS_TOKEN='newer', OAUTH_EXPIRES_AT='9999999999')
    auth = oauth.HostOAuthAuth({'name': 'example', 'workspace': str(tmp_path), 'resource': RESOURCE})
    auth._rejected('older')
    assert store.get_all('example')['OAUTH_EXPIRES_AT'] == '9999999999'


def test_credential_write_failure_is_not_reported_as_success(tmp_path, monkeypatch):
    import os
    store = credential.CredentialStore(workspace_dir=tmp_path)
    def fail(*args):
        raise OSError('synthetic write failure')
    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(RuntimeError):
        store.replace_all('example', {'OAUTH_ACCESS_TOKEN': 'synthetic'})
    assert store.get_all('example') == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('location', ['https://mcp.example.test/other', 'https://foreign.test/mcp'])
async def test_transport_guard_blocks_redirect_without_leaking(tmp_path, monkeypatch, location):
    from mcp.client import sse
    from jiuwenswarm.common.mcp_host_oauth_transport import install_host_oauth_transport
    grant(tmp_path, OAUTH_EXPIRES_AT=str(time.time() + 3600))
    auth = oauth.HostOAuthAuth({'name': 'example', 'workspace': str(tmp_path), 'resource': RESOURCE})
    sent = []
    def handler(request):
        sent.append(str(request.url))
        return httpx.Response(307, headers={'Location': location})
    def base_factory(*args, **kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), auth=auth, follow_redirects=True)
    def original(*args, **kwargs):
        return kwargs['httpx_client_factory']()
    monkeypatch.setattr(sse, 'sse_client', original)
    install_host_oauth_transport()
    async with sse.sse_client(RESOURCE, auth=auth, httpx_client_factory=base_factory) as client:
        with pytest.raises(httpx.RequestError, match='redirects'):
            await client.post(RESOURCE)
    assert sent == [RESOURCE]


@pytest.mark.asyncio
async def test_probe_carries_host_oauth_binding(tmp_path, monkeypatch):
    from jiuwenswarm.common import mcp_config
    grant(tmp_path, OAUTH_EXPIRES_AT=str(time.time() + 3600))
    monkeypatch.setattr(credential, 'get_workspace_dir', lambda: tmp_path)
    monkeypatch.setattr(mcp_config, 'get_mcp_server_config', lambda name: {
        'name': name, 'transport': 'streamable-http', 'url': RESOURCE,
        'headers': {'Authorization': 'Bearer ${OAUTH_ACCESS_TOKEN}'},
    })
    captured = []
    async def preflight(config):
        captured.append(config.params['host_oauth_binding'])
        return False, 'synthetic stop before network'
    monkeypatch.setattr(mcp_config, 'preflight_mcp_server_reachable', preflight)
    ok, reason = await mcp_config.probe_mcp_live_connection('example')
    assert not ok
    assert captured == [{'name': 'example', 'workspace': str(tmp_path), 'resource': RESOURCE}]


@pytest.mark.asyncio
async def test_detail_tools_fetch_keeps_oauth_binding_before_static_resolution(tmp_path, monkeypatch):
    from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr
    from jiuwenswarm.common.mcp_config import fetch_mcp_tools_via_temp_connection
    grant(tmp_path, OAUTH_EXPIRES_AT=str(time.time() + 3600))
    monkeypatch.setattr(credential, 'get_workspace_dir', lambda: tmp_path)
    captured = []
    class Client:
        async def connect(self):
            return True
        async def list_tools(self):
            return []
        async def disconnect(self):
            pass
    def create(config):
        captured.append(config)
        return Client()
    monkeypatch.setattr(ToolMgr, '_create_client', create)
    assert await fetch_mcp_tools_via_temp_connection({
        'name': 'example', 'transport': 'streamable-http', 'url': RESOURCE,
        'headers': {'Authorization': 'Bearer ${OAUTH_ACCESS_TOKEN}'},
    }) == []
    assert captured[0].params['host_oauth_binding']['resource'] == RESOURCE
    assert not captured[0].auth_headers


@pytest.mark.asyncio
@pytest.mark.parametrize('entrypoint', ['gateway', 'management'])
async def test_config_precheck_resolves_host_oauth(tmp_path, monkeypatch, entrypoint):
    from jiuwenswarm.common import mcp_config
    from jiuwenswarm.server.handlers.mcp import _pre_check_mcp_http_auth
    from jiuwenswarm.server.management.mcp import McpManagement
    grant(tmp_path, OAUTH_EXPIRES_AT=str(time.time() + 3600))
    monkeypatch.setattr(credential, 'get_workspace_dir', lambda: tmp_path)
    captured = []
    async def preflight(config):
        captured.append(config)
        return True, 'synthetic probe'
    monkeypatch.setattr(mcp_config, 'preflight_mcp_server_reachable', preflight)
    probe = _pre_check_mcp_http_auth if entrypoint == 'gateway' else McpManagement._pre_check_mcp_http_auth
    ok, _ = await probe({'name': 'example', 'transport': 'streamable-http', 'url': RESOURCE,
                        'headers': {'Authorization': 'Bearer ${OAUTH_ACCESS_TOKEN}'}})
    assert ok
    assert captured[0].params['host_oauth_binding']['workspace'] == str(tmp_path)
    assert 'Authorization' not in (captured[0].auth_headers or {})


@pytest.mark.asyncio
@pytest.mark.parametrize('transport', ['sse', 'streamable-http'])
@pytest.mark.parametrize('foreign_origin', [False, True])
async def test_real_sdk_blocks_oauth_redirects(tmp_path, monkeypatch, transport, foreign_origin):
    from mcp.client import sse, streamable_http
    # Reproduce a cold start even after another test installed both guards.
    for module, name in ((sse, 'sse_client'), (streamable_http, 'streamablehttp_client')):
        factory = getattr(module, name)
        if getattr(factory, 'jiuwen_host_oauth_guard', False):
            factory = factory.__wrapped__
        monkeypatch.setattr(module, name, factory)
    from starlette.applications import Starlette
    from starlette.responses import RedirectResponse, Response
    from starlette.routing import Route
    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import StreamableHttpClient
    from jiuwenswarm.common import mcp_dynamic_token_patch as patch
    from tests.unit_tests.common.test_mcp_dynamic_token_patch import _serve
    patch._reset_dynamic_token_state_for_tests()
    patch.apply_mcp_dynamic_token_patch()
    sent, leaked = [], []
    async def target(request):
        leaked.append(request.headers.get('authorization'))
        return Response(status_code=400)
    async with _serve(Starlette(routes=[Route('/target', target, methods=['GET', 'POST'])])) as other:
        async def redirect(request):
            sent.append(request.headers.get('authorization'))
            return RedirectResponse(other + '/target' if foreign_origin else '/target', status_code=307)
        app = Starlette(routes=[Route('/mcp', redirect, methods=['GET', 'POST']),
                                Route('/target', target, methods=['GET', 'POST'])])
        async with _serve(app) as base:
            resource = base + '/mcp'
            grant(tmp_path, OAUTH_RESOURCE=resource, OAUTH_EXPIRES_AT=str(time.time() + 3600))
            binding = {'name': 'example', 'workspace': str(tmp_path), 'resource': resource}
            cls = SseClient if transport == 'sse' else StreamableHttpClient
            client = cls(McpServerConfig(server_name='example', client_type=transport,
                                         server_path=resource, params={'host_oauth_binding': binding}))
            try:
                import asyncio
                result = await asyncio.gather(client.connect(timeout=3), return_exceptions=True)
                assert result[0] is False or isinstance(result[0], BaseException)
            finally:
                await client.disconnect(timeout=3)
                patch._reset_dynamic_token_state_for_tests()
    assert sent == ['Bearer synthetic-old']
    assert leaked == []


@pytest.mark.parametrize('source', ['mcp_builtins', 'mcp_hub', 'mcp_local'])
def test_oauth_package_resolution_matches_credentials(tmp_path, monkeypatch, source):
    from tests.unit_tests.agentserver.mcp.manifest_helpers import write_manifest

    for module in (credential, registry):
        monkeypatch.setattr(module, 'get_workspace_dir', lambda: tmp_path)
    folder = tmp_path / 'mcp' / source / 'example'
    folder.mkdir(parents=True)
    write_manifest(folder, 'remote-mcp', credentials_type='oauth')
    path = folder / 'manifest.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    manifest['oauth'] = {'client_name': 'Example MCP Client', 'scopes': ['mcp:tools']}
    path.write_text(json.dumps(manifest), encoding='utf-8')
    config = {'mcpServers': {'example': {'url': RESOURCE, 'type': 'streamable-http'}}}
    (folder / 'mcp.json').write_text(json.dumps(config), encoding='utf-8')

    assert credential.detect_credential_kind('example') == credential.KIND_OAUTH
    assert oauth.is_host_oauth_mcp('example')
    assert oauth.OAuthFlowManager._provider('example')['mcp_url'] == RESOURCE


@pytest.mark.asyncio
@pytest.mark.parametrize('message', [
    'OAuth callback must be a loopback base URL',
    'OAuth resource discovery failed',
    'OAuth client registration failed (403)',
    'untrusted error: state=synthetic-secret',
])
async def test_oauth_start_failure_warning(monkeypatch, caplog, message):
    import asyncio
    from jiuwenswarm.server.management import mcp

    def reject(name, callback_url):
        raise oauth.McpOAuthError(message)

    responses = []

    async def capture(ws, wire):
        responses.append(wire)

    monkeypatch.setattr(oauth, 'start_oauth_flow', reject)
    monkeypatch.setattr(mcp, 'encode_agent_response_for_wire', lambda resp, **kwargs: resp)
    monkeypatch.setattr(mcp, 'send_wire_payload', capture)
    request = SimpleNamespace(request_id='r', channel_id='c', params={
        'name': 'example', 'callback_url': 'http://localhost:5173/?state=synthetic-secret',
    })
    with caplog.at_level('WARNING', logger=mcp.__name__):
        await mcp.McpManagement(SimpleNamespace())._handle_mcp_oauth_start(None, request, asyncio.Lock())
    assert not responses[0].ok
    assert responses[0].payload == {
        'type': 'connect_failed', 'name': 'example', 'error': message, 'code': 'MCP_AUTH_FAILED',
    }
    reason = 'OAuth startup rejected' if 'synthetic-secret' in message else message
    assert any(r.levelname == 'WARNING' and f'mcp.oauth.start failed for example: {reason}' in r.message
               for r in caplog.records)
    assert 'synthetic-secret' not in caplog.text
    assert 'localhost' not in caplog.text


@pytest.mark.parametrize('failure', ['token_type', 'expires_in', 'write', 'lock'])
def test_callback_grant_failure_removes_processing_flow(package, tmp_path, monkeypatch, failure):
    from filelock import Timeout

    def handler(request):
        if str(request.url) == ISSUER + '/token' and failure in ('token_type', 'expires_in'):
            return httpx.Response(200, json={'access_token': 'synthetic', failure: 'invalid'})
        return discovery_handler(request)

    def fail_write(*args):
        raise OSError('synthetic storage failure')

    def fail_lock(*args):
        raise Timeout('synthetic.lock')

    factory = client_factory(handler)
    manager = oauth.OAuthFlowManager(tmp_path, http_client=factory)
    start = manager.start('example', 'http://127.0.0.1:19000')
    state = parse_qs(urlsplit(start['auth_url']).query)['state'][0]
    query = {'state': state, 'code': 'synthetic-code'}
    if failure == 'write':
        monkeypatch.setattr(credential.CredentialStore, 'replace_all', fail_write)
    if failure == 'lock':
        monkeypatch.setattr(oauth, '_grant_lock', fail_lock)
    with pytest.raises(oauth.McpOAuthError, match='token type|token expiry|storage failed'):
        manager.complete(query)
    for instance in (manager, oauth.OAuthFlowManager(tmp_path, http_client=factory)):
        with pytest.raises(oauth.McpOAuthError, match='unknown or expired'):
            instance.complete(query)
    assert 'OAUTH_ACCESS_TOKEN' not in credential.CredentialStore(workspace_dir=tmp_path).get_all('example')
