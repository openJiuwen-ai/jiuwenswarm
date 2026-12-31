import asyncio
import json
import pytest
from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import HubCatalogCache


@pytest.mark.asyncio
async def test_skill_type_survives_memory_and_disk_cache(tmp_path):
    path = tmp_path / 'typed-catalog.sqlite'
    cache = HubCatalogCache(path)
    cards = [
        {'asset_id': 'ordinary', 'plugin_type': 'skill', 'skill_type': 'skill'},
        {'asset_id': 'pack', 'plugin_type': 'skill', 'skill_type': 'skillpack',
         'tags': ['openjiuwen-skillpack-v1'], 'short_desc': '[技能包] 站会报告'},
    ]

    async def loader():
        yield {'skills': cards, 'items': cards, 'complete': True}

    cache.read('typed', loader)
    await asyncio.sleep(.02)
    data, _ = cache.read('typed', loader)
    assert data['skills'] == cards
    await cache.close()
    cache = HubCatalogCache(path)
    data, state = cache.read('typed', loader)
    assert state['state'] == 'fresh'
    assert data['items'] == cards
    assert data['skills'] == cards
    await cache.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['recommend', 'search'])
async def test_legacy_untyped_skill_cache_is_refetched(tmp_path, monkeypatch, operation):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    cache = HubCatalogCache(tmp_path / 'legacy-catalog.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    manager = SkillManager(workspace_dir=str(tmp_path))
    monkeypatch.setattr(manager, '_resolve_teamskills_hub_auth_with_env', lambda params: {})
    calls = []

    async def fetch(path, **kwargs):
        calls.append(path)
        return {'items': [{'asset_id': 'pack', 'name': 'Pack', 'plugin_type': 'skill',
                           'tags': ['openjiuwen-skillpack-v1'], 'short_desc': '[技能包] 站会报告'}]}

    monkeypatch.setattr(manager, '_team_skills_hub_http_post_data', fetch)
    monkeypatch.setattr(manager, '_team_skills_hub_http_get_data', fetch)
    original_read = cache.read
    observed_keys = []

    def read_with_old_cache(key, loader, **kwargs):
        parts = json.loads(key)
        assert parts[-1] == 'typed-v1'
        old_key = json.dumps(parts[:-1], sort_keys=True)
        if not observed_keys:
            cache._put(old_key, {'success': True, 'skills': [
                {'asset_id': 'pack', 'plugin_type': 'skill'}], 'complete': True}, public=True)
        observed_keys.append(key)
        return original_read(key, loader, **kwargs)

    monkeypatch.setattr(cache, 'read', read_with_old_cache)
    handler = (manager.handle_skills_swarm_skills_hub_recommend if operation == 'recommend'
               else manager.handle_skills_team_skills_hub_search)
    params = {'cache_mode': 'prefer_cache', 'plugin_type': 'skill', '_catalog_anonymous': True}
    miss = await handler(params)
    assert miss['cache']['state'] == 'miss'
    await asyncio.sleep(.02)
    hit = await handler(params)
    assert hit['cache']['state'] == 'fresh'
    assert hit['skills'][0]['skill_type'] == 'skillpack'
    assert len(calls) == 1
    await cache.close()

@pytest.mark.asyncio
async def test_cold_progress_dedup_and_failure_keeps_old(tmp_path):
    cache = HubCatalogCache(tmp_path / 'catalog.sqlite', ttl=0)
    gate = asyncio.Event()
    calls = []
    async def loader():
        calls.append(1)
        yield {'items': [{'asset_id': 'one'}], 'complete': False, 'has_more': True}
        await gate.wait()
        yield {'items': [{'asset_id': 'one'}, {'asset_id': 'two'}], 'complete': True, 'has_more': False}
    data, state = cache.read('public-key', loader)
    assert data is None and state['state'] == 'miss' and state['refreshing']
    await asyncio.sleep(.01)
    data, state = cache.read('public-key', loader)
    assert len(data['items']) == 1 and not state['complete'] and len(calls) == 1
    gate.set()
    await asyncio.sleep(.01)
    async def broken():
        yield {'items': [{'asset_id': 'new'}], 'complete': False, 'has_more': True}
        raise RuntimeError('secret error must not leak')
    data, state = cache.read('public-key', broken)
    assert len(data['items']) == 2
    await asyncio.sleep(.01)
    data, state = cache.read('public-key', broken)
    assert len(data['items']) == 2 and state['state'] == 'stale' and state['error'] == 'refresh_failed'
    await cache.close()

@pytest.mark.asyncio
async def test_disk_public_only_and_safe_metadata(tmp_path):
    path = tmp_path / 'catalog.sqlite'
    cache = HubCatalogCache(path)
    async def loader():
        yield {'items': [{'asset_id': 'ok', 'token': 'secret', 'connection_state': 'connected', 'icon': 'https://x/a?signature=secret', 'credentials': {'key': 'secret'}}], 'complete': True}
    cache.read('public', loader)
    cache.read('private', loader, public=False)
    await asyncio.sleep(.02)
    await cache.close()
    cache = HubCatalogCache(path)
    data, state = cache.read('public', loader)
    # Unsafe values are blanked, not dropped: the allowed key set must stay stable.
    assert data['items'] == [{'asset_id': 'ok', 'icon': ''}]
    assert 'secret' not in json.dumps(data)
    data, state = cache.read('private', loader, public=False)
    assert data is None
    await cache.close()

@pytest.mark.asyncio
async def test_corrupt_disk_and_valid_empty(tmp_path):
    path = tmp_path / 'catalog.sqlite'
    path.write_bytes(b'bad sqlite')
    cache = HubCatalogCache(path)
    async def empty():
        yield {'items': [], 'complete': True, 'has_more': False}
    cache.read('empty', empty)
    await asyncio.sleep(.02)
    data, state = cache.read('empty', empty)
    assert data['items'] == [] and state['state'] == 'fresh' and state['complete']
    await cache.close()

@pytest.mark.asyncio
async def test_asset_catalog_cache_preserves_update_time_and_category_id(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import (
        HubAssetSummary,
        HubSearchPage,
    )
    cache = HubCatalogCache(tmp_path / 'cache.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)

    class Port:
        base_url = 'https://public.test'

        async def search_assets(self, request):
            item = HubAssetSummary(
                kind='mcp',
                asset_id='one',
                display_name='One',
                short_description='',
                public_latest_version='1.0',
                icon_uri='',
                tags=(),
                package_name='one',
                category_name='Office & Productivity',
                category_id='office-productivity',
                update_time=1_700_000_000_000,
                publisher_name='OpenJiuwen',
                install_count=7,
                view_count=42,
                like_count=3,
                star_count=1,
                hot_score=12.5,
            )
            return HubSearchPage((item,), 1, request.page, 100)

    port = Port()
    await module.cached_asset_catalog(port, 'mcp', preload=True)
    await asyncio.sleep(.01)
    items, state = await module.cached_asset_catalog(port, 'mcp')

    assert len(items) == 1 and state['state'] == 'fresh'
    assert items[0].category_id == 'office-productivity'
    assert items[0].update_time == 1_700_000_000_000
    assert items[0].publisher_name == 'OpenJiuwen'
    assert items[0].install_count == 7
    assert items[0].view_count == 42
    assert items[0].like_count == 3
    assert items[0].star_count == 1
    assert items[0].hot_score == 12.5
    await cache.close()


@pytest.mark.asyncio
async def test_asset_preload_extends_all_pages_and_deduplicates(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetSummary, HubSearchPage
    cache = HubCatalogCache(tmp_path / 'cache.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    class Port:
        base_url = 'https://public.test'
        calls = []
        async def search_assets(self, request):
            self.calls.append(request.page)
            item = HubAssetSummary('mcp', str(request.page), 'name', 'desc', '1', '', (), str(request.page))
            return HubSearchPage((item,), 3, request.page, 1)
    port = Port()
    items, state = await module.cached_asset_catalog(port, 'mcp', preload=True)
    assert not items and state['refreshing']
    await asyncio.sleep(.01)
    assert port.calls == [1, 2]
    items, state = await module.cached_asset_catalog(port, 'mcp')
    assert len(items) == 2 and state['has_more'] and state['refreshing']
    await asyncio.sleep(.01)
    items, state = await module.cached_asset_catalog(port, 'mcp')
    assert len(items) == 3 and state['complete'] and port.calls == [1, 2, 1, 2, 3]
    await cache.close()

@pytest.mark.asyncio
async def test_recommend_cache_real_entry_and_session_neutral_prewarm(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    cache = HubCatalogCache(tmp_path / 'cache.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    manager = SkillManager(workspace_dir=str(tmp_path))
    monkeypatch.setattr(manager, '_resolve_teamskills_hub_auth_with_env', lambda params: {})
    calls = []
    async def post(path, **kwargs):
        calls.append(path)
        return {'items': [{'asset_id': 'skill', 'name': 'Skill', 'plugin_type': 'skill'}]}
    monkeypatch.setattr(manager, '_team_skills_hub_http_post_data', post)
    first = await manager.handle_skills_swarm_skills_hub_recommend({'top_k': 50, 'cache_mode': 'prefer_cache', '_catalog_anonymous': True})
    assert first['cache']['state'] == 'miss'
    await asyncio.sleep(.01)
    result = await manager.handle_skills_swarm_skills_hub_recommend({'top_k': 50, 'cache_mode': 'prefer_cache', 'session_id': 'second-session'})
    assert result['skills'][0]['asset_id'] == 'skill'
    assert result['cache']['state'] == 'fresh' and calls == ['/api/v1/recommend']
    # Unverified credentials bypass public reuse, including an already warm key.
    monkeypatch.setattr(manager, '_resolve_teamskills_hub_auth_with_env', lambda params: {'token': 'private'})
    private = await manager.handle_skills_swarm_skills_hub_recommend({'top_k': 50, 'cache_mode': 'prefer_cache'})
    assert private['cache']['state'] == 'miss'
    await asyncio.sleep(.01)
    assert len(calls) == 2
    await cache.close()

@pytest.mark.asyncio
async def test_recommend_cache_fills_signed_icons_before_persist(tmp_path, monkeypatch):
    """Signed icon_uri must become data URL before safe_metadata, or prefer_cache hits lose avatars."""
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    cache = HubCatalogCache(tmp_path / 'icons.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    manager = SkillManager(workspace_dir=str(tmp_path))
    monkeypatch.setattr(manager, '_resolve_teamskills_hub_auth_with_env', lambda params: {})
    signed = 'https://openjiuwen-market.obs.ap-southeast-1.myhuaweicloud.com/skill.png?signature=secret'
    data_url = 'data:image/webp;base64,dGVzdA=='

    async def post(path, **kwargs):
        return {
            'items': [{
                'asset_id': 'with-icon',
                'name': 'WithIcon',
                'plugin_type': 'skill',
                'icon_uri': signed,
            }]
        }

    async def fake_fill(cards):
        for card in cards:
            assert card.get('icon_uri') == signed
            card['icon_uri'] = data_url

    monkeypatch.setattr(manager, '_team_skills_hub_http_post_data', post)
    monkeypatch.setattr(cache.avatars, 'fill', fake_fill)
    miss = await manager.handle_skills_swarm_skills_hub_recommend({
        'top_k': 6, 'plugin_type': 'skill', 'cache_mode': 'prefer_cache', '_catalog_anonymous': True,
    })
    assert miss['cache']['state'] == 'miss'
    await asyncio.sleep(.05)
    hit = await manager.handle_skills_swarm_skills_hub_recommend({
        'top_k': 6, 'plugin_type': 'skill', 'cache_mode': 'prefer_cache', '_catalog_anonymous': True,
    })
    assert hit['cache']['state'] == 'fresh'
    assert hit['skills'][0]['icon_uri'] == data_url
    await cache.close()

@pytest.mark.asyncio
async def test_recommend_icon_uri_key_survives_avatar_fill_timeout(tmp_path, monkeypatch):
    """A card whose avatar is still signed when the fill budget ends may lose its URL, not its key.

    Partial fill mirrors the 20s timeout in HubAvatarCache.fill: converted cards carry a
    data URL, cancelled cards keep the signed URL that safe_metadata must blank in place.
    """
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    path = tmp_path / 'partial-icons.sqlite'
    cache = HubCatalogCache(path)
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    manager = SkillManager(workspace_dir=str(tmp_path))
    monkeypatch.setattr(manager, '_resolve_teamskills_hub_auth_with_env', lambda params: {})
    signed = 'https://openjiuwen-market.obs.ap-southeast-1.myhuaweicloud.com/skill.png?signature=secret'
    data_url = 'data:image/webp;base64,dGVzdA=='
    card_fields = (
        'asset_id', 'name', 'display_name', 'summary', 'short_desc', 'version', 'latest_version',
        'updated_at', 'plugin_type', 'skill_type', 'tags', 'score', 'publisher_name', 'author',
        'install_count', 'like_count', 'view_count', 'icon_uri', 'category_id', 'category_name',
    )

    async def post(path, **kwargs):
        return {
            'items': [
                {'asset_id': 'converted', 'name': 'Converted', 'plugin_type': 'skill', 'icon_uri': signed},
                {'asset_id': 'cancelled', 'name': 'Cancelled', 'plugin_type': 'skill', 'icon_uri': signed},
                {'asset_id': 'no-icon', 'name': 'NoIcon', 'plugin_type': 'skill'},
            ]
        }

    async def partial_fill(cards):
        # Only the first card finishes before the timeout cancels the rest.
        cards[0]['icon_uri'] = data_url

    monkeypatch.setattr(manager, '_team_skills_hub_http_post_data', post)
    monkeypatch.setattr(cache.avatars, 'fill', partial_fill)
    params = {'top_k': 50, 'plugin_type': 'skill', 'cache_mode': 'prefer_cache', '_catalog_anonymous': True}
    assert (await manager.handle_skills_swarm_skills_hub_recommend(params))['cache']['state'] == 'miss'
    await asyncio.sleep(.05)
    hit = await manager.handle_skills_swarm_skills_hub_recommend(params)
    assert hit['cache']['state'] == 'fresh' and hit['count'] == 3
    for card in hit['skills']:
        assert set(card_fields) <= set(card), card['asset_id']
    icons = {card['asset_id']: card['icon_uri'] for card in hit['skills']}
    assert icons == {'converted': data_url, 'cancelled': '', 'no-icon': ''}
    assert 'secret' not in json.dumps(hit)
    await cache.close()

    # The persisted snapshot must satisfy the same contract after a restart.
    cache = HubCatalogCache(path)
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    reloaded = await manager.handle_skills_swarm_skills_hub_recommend(params)
    assert reloaded['cache']['state'] == 'fresh'
    assert {card['asset_id']: card['icon_uri'] for card in reloaded['skills']} == icons
    await cache.close()

@pytest.mark.asyncio
async def test_online_search_caches_hub_source_not_other_sources(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    cache = HubCatalogCache(tmp_path / 'cache.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    manager = SkillManager(workspace_dir=str(tmp_path))
    monkeypatch.setattr(manager, '_get_clawhub_token', lambda: 'configured')
    calls = []
    async def get(path, **kwargs):
        calls.append('hub')
        return {'items': [{'asset_id': 'skill', 'name': 'Skill', 'plugin_type': 'skill'}]}
    async def other(params):
        calls.append('other')
        return {'success': True, 'skills': []}
    monkeypatch.setattr(manager, '_team_skills_hub_http_get_data', get)
    monkeypatch.setattr(manager, 'handle_skills_clawhub_search', other)
    await manager.handle_skills_online_search({'query': 'test', 'cache_mode': 'prefer_cache'})
    await asyncio.sleep(.01)
    result = await manager.handle_skills_online_search({'query': 'test', 'cache_mode': 'prefer_cache'})
    assert result['cache']['state'] == 'fresh'
    assert calls.count('hub') == 1 and calls.count('other') == 2
    await cache.close()

@pytest.mark.asyncio
async def test_retry_after_bounds_concurrency_and_lru(tmp_path):
    cache = HubCatalogCache(tmp_path / 'cache.sqlite', max_entries=2)
    gate = asyncio.Event()
    async def blocked():
        await gate.wait()
        yield {'items': [], 'complete': True}
    cache.read('one', blocked)
    cache.read('two', blocked)
    _, state = cache.read('three', blocked)
    assert not state['refreshing'] and len(cache.tasks) == 2
    gate.set()
    await asyncio.sleep(.01)
    cache.read('three', blocked)
    await asyncio.sleep(.01)
    assert len(cache.entries) == 2
    attempts = []
    async def limited():
        attempts.append(1)
        error = RuntimeError('limited')
        error.retry_after = '120'
        raise error
        yield
    cache.read('rate', limited)
    await asyncio.sleep(.01)
    _, state = cache.read('rate', limited, refresh=True)
    assert state['state'] == 'error' and not state['refreshing'] and attempts == [1]
    import time
    assert next(iter(cache.failures.values()))[1] > time.time() + 110
    await cache.close()

@pytest.mark.asyncio
async def test_signed_url_array_leaves_never_persist(tmp_path):
    path = tmp_path / 'safe.sqlite'
    cache = HubCatalogCache(path)
    async def load():
        yield {'items': [{'asset_id': 'one', 'tags': ['safe', 'https://example.com/icon?signature=secret', ['https://example.com/a?token=nestedsecret']]}], 'complete': True}
    cache.read('public', load)
    await asyncio.sleep(.01)
    data, _ = cache.read('public', load)
    assert 'secret' not in str(data)
    await cache.close()
    assert b'secret' not in path.read_bytes()

@pytest.mark.asyncio
async def test_malformed_card_and_description_url_do_not_break_catalog(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetSummary, HubSearchPage
    cache = HubCatalogCache(tmp_path / 'safe.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    class Port:
        base_url = 'https://public.test'
        async def search_assets(self, request):
            return HubSearchPage((HubAssetSummary('mcp', 'one', 'name', 'https://example.com/docs?lang=en', '1', '', (), 'one'),), 1, 1, 100)
    port = Port()
    await module.cached_asset_catalog(port, 'mcp')
    await asyncio.sleep(.01)
    items, _ = await module.cached_asset_catalog(port, 'mcp')
    assert len(items) == 1 and isinstance(items[0].short_description, str)
    key, (updated, payload) = next(iter(cache.entries.items()))
    payload['items'].insert(0, {'kind': 'mcp'})
    items, _ = await module.cached_asset_catalog(port, 'mcp')
    assert len(items) == 1 and items[0].asset_id == 'one'
    await cache.close()

@pytest.mark.asyncio
async def test_authenticated_clients_share_memory_scope_across_instances(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.marketplace.hub_client import HubClient
    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetSummary, HubSearchPage
    cache = HubCatalogCache(tmp_path / 'scope.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    calls = []
    async def search(self, request):
        calls.append(self.transport.system_token)
        return HubSearchPage((HubAssetSummary('mcp', 'one', 'name', '', '1', '', (), 'one'),), 1, 1, 100)
    monkeypatch.setattr(HubClient, 'search_assets', search)
    await module.cached_asset_catalog(HubClient(base_url='https://hub.test', system_token='server-secret'), 'mcp', preload=True)
    await asyncio.sleep(.01)
    items, state = await module.cached_asset_catalog(HubClient(base_url='https://hub.test', system_token='server-secret'), 'mcp')
    assert len(items) == 1 and state['state'] == 'fresh' and calls == ['server-secret']
    assert cache.db.execute('SELECT COUNT(*) FROM catalog').fetchone()[0] == 0
    items, state = await module.cached_asset_catalog(HubClient(base_url='https://hub.test', system_token='changed-secret'), 'mcp')
    assert items == [] and state['state'] == 'miss'
    await cache.close()

@pytest.mark.asyncio
async def test_server_authenticated_recommendation_is_nonblocking_memory_only(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    cache = HubCatalogCache(tmp_path / 'scope.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    monkeypatch.setenv('TEAM_SKILLS_HUB_SYSTEM_TOKEN', 'server-secret')
    manager = SkillManager(workspace_dir=str(tmp_path))
    gate = asyncio.Event()
    calls = []
    async def post(path, **kwargs):
        calls.append(kwargs['headers'].get('X-System-Token'))
        await gate.wait()
        return {'items': [{'asset_id': 'one', 'name': 'one', 'plugin_type': 'skill'}]}
    monkeypatch.setattr(manager, '_team_skills_hub_http_post_data', post)
    first = await asyncio.wait_for(manager.handle_skills_swarm_skills_hub_recommend({'cache_mode': 'prefer_cache', 'top_k': 50}), .05)
    assert first['cache']['state'] == 'miss'
    gate.set()
    await asyncio.sleep(.01)
    result = await manager.handle_skills_swarm_skills_hub_recommend({'cache_mode': 'prefer_cache', 'top_k': 50, 'session_id': 'new-session'})
    assert result['cache']['state'] == 'fresh' and result['skills'][0]['asset_id'] == 'one'
    assert calls == ['server-secret'] and cache.db.execute('SELECT COUNT(*) FROM catalog').fetchone()[0] == 0
    monkeypatch.setenv('TEAM_SKILLS_HUB_SYSTEM_TOKEN', 'changed-secret')
    result = await manager.handle_skills_swarm_skills_hub_recommend({'cache_mode': 'prefer_cache', 'top_k': 50})
    assert result['cache']['state'] == 'miss'
    await cache.close()

@pytest.mark.asyncio
async def test_invalidation_only_marks_matching_kind(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    cache = HubCatalogCache(tmp_path / 'kinds.sqlite')
    monkeypatch.setattr(module, '_caches', {'test': cache})
    async def load():
        yield {'items': [], 'complete': True}
    cache.read('mcp', load, kind='mcp')
    cache.read('skill', load, kind='skill', public=False)
    await asyncio.sleep(.01)
    module.invalidate_hub_catalog('skill')
    _, mcp = cache.read('mcp', load, kind='mcp')
    _, skill = cache.read('skill', load, kind='skill', public=False)
    assert mcp['state'] == 'fresh' and skill['state'] == 'stale'
    await cache.close()

@pytest.mark.asyncio
async def test_explicit_recommendation_credentials_and_sessions_are_isolated(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    cache = HubCatalogCache(tmp_path / 'scopes.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    manager = SkillManager(workspace_dir=str(tmp_path))
    async def post(path, **kwargs):
        return {'items': [{'asset_id': kwargs['headers']['Authorization'], 'name': 'one', 'plugin_type': 'skill'}]}
    monkeypatch.setattr(manager, '_team_skills_hub_http_post_data', post)
    params = {'cache_mode': 'prefer_cache', 'token': 'first', 'session_id': 'session-a'}
    await manager.handle_skills_swarm_skills_hub_recommend(params)
    await asyncio.sleep(.01)
    hit = await manager.handle_skills_swarm_skills_hub_recommend(params)
    assert hit['cache']['state'] == 'fresh'
    for change in ({'token': 'second'}, {'session_id': 'session-b'}, {'user_id': 'another'}):
        miss = await manager.handle_skills_swarm_skills_hub_recommend({**params, **change})
        assert miss['cache']['state'] == 'miss' and miss['skills'] == []
    assert cache.db.execute('SELECT COUNT(*) FROM catalog').fetchone()[0] == 0
    await cache.close()

@pytest.mark.asyncio
async def test_startup_uses_configured_recommendation_credentials(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    cache = HubCatalogCache(tmp_path / 'startup.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    monkeypatch.setenv('TEAM_SKILLS_HUB_SYSTEM_TOKEN', 'startup-secret')
    monkeypatch.setenv('TEAM_SKILLS_HUB_VERIFY_SSL', 'false')
    manager = SkillManager(workspace_dir=str(tmp_path))
    asset_requests = []
    async def asset(port, kind, **kwargs):
        asset_requests.append((kind, port.transport.verify, kwargs['preload']))
        return [], {}
    async def post(path, **kwargs):
        assert kwargs['headers']['X-System-Token'] == 'startup-secret'
        return {'items': []}
    monkeypatch.setattr(module, 'cached_asset_catalog', asset)
    monkeypatch.setattr(manager, '_team_skills_hub_http_post_data', post)
    await module.start_hub_catalog_preload(manager)
    await asyncio.sleep(.05)
    for plugin_type in ('swarmskill', 'skill'):
        result = await manager.handle_skills_swarm_skills_hub_recommend({
            'cache_mode': 'prefer_cache',
            'top_k': 6,
            'plugin_type': plugin_type,
            'session_id': 'page',
        })
        assert result['cache']['state'] == 'fresh'
    assert asset_requests == [
        ('agent_template', False, True),
        ('agent_group', False, True),
        ('plugin', True, True),
        ('mcp', True, True),
    ]
    assert cache.db.execute('SELECT COUNT(*) FROM catalog').fetchone()[0] == 0
    await cache.close()


@pytest.mark.asyncio
async def test_refresh_timeout_includes_semaphore_queue_wait(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module

    cache = HubCatalogCache(tmp_path / 'queue-timeout.sqlite')
    cache.semaphore = asyncio.Semaphore(1)
    gate = asyncio.Event()

    async def blocker():
        async with cache.semaphore:
            await gate.wait()

    holder = asyncio.create_task(blocker())
    await asyncio.sleep(0)
    monkeypatch.setattr(module, 'HUB_CATALOG_REFRESH_TIMEOUT', 0.15)

    async def loader():
        yield {'items': [], 'complete': True}

    started = asyncio.get_running_loop().time()
    await cache._refresh('queued-key', loader, public=False, old=None)
    elapsed = asyncio.get_running_loop().time() - started
    assert elapsed < 0.6
    assert 'queued-key' in cache.failures

    gate.set()
    await holder
    await cache.close()


@pytest.mark.asyncio
async def test_catalog_request_budget_covers_semaphore_queue_wait(tmp_path, monkeypatch):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubSearchPage

    cache = HubCatalogCache(tmp_path / 'request-timeout.sqlite')
    cache.semaphore = asyncio.Semaphore(1)
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    monkeypatch.setattr(module, 'HUB_CATALOG_REQUEST_TIMEOUT', 0.2)
    monkeypatch.setattr(module, 'HUB_CATALOG_REFRESH_TIMEOUT', 5.0)
    gate = asyncio.Event()

    async def blocker():
        async with cache.semaphore:
            await gate.wait()

    holder = asyncio.create_task(blocker())
    await asyncio.sleep(0)

    class Port:
        base_url = None

        def __init__(self):
            self.calls = []

        async def search_assets(self, request):
            self.calls.append(request.page)
            return HubSearchPage(items=(), total=0, page=request.page, page_size=request.page_size)

    port = Port()
    started = asyncio.get_running_loop().time()
    items, state = await module.cached_asset_catalog(port, 'plugin', wait_on_miss=True)
    elapsed = asyncio.get_running_loop().time() - started
    assert elapsed < 1.0
    assert items == []
    assert state['refreshing'] is True
    assert port.calls == []

    gate.set()
    await holder
    await cache.close()


@pytest.mark.asyncio
async def test_catalog_returns_first_snapshot_before_thumbnails_and_next_page(
    tmp_path, monkeypatch
):
    import jiuwenswarm.server.runtime.marketplace.hub_catalog_cache as module
    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import (
        HubAssetSummary,
        HubSearchPage,
    )

    cache = HubCatalogCache(tmp_path / 'first-snapshot.sqlite')
    monkeypatch.setattr(module, 'get_hub_catalog_cache', lambda: cache)
    fill_gate = asyncio.Event()
    fill_started = asyncio.Event()

    async def slow_fill(cards):
        fill_started.set()
        await fill_gate.wait()

    monkeypatch.setattr(cache.avatars, 'fill', slow_fill)
    page2_gate = asyncio.Event()
    calls = []

    def make_item(asset_id):
        return HubAssetSummary(
            kind='plugin',
            asset_id=asset_id,
            display_name=asset_id,
            short_description='',
            public_latest_version='1.0.0',
            icon_uri=f'https://icons.example.test/{asset_id}.png',
            tags=(),
        )

    class PagedPort:
        base_url = 'https://hub.example.test'

        async def search_assets(self, request):
            calls.append(request.page)
            if request.page == 1:
                return HubSearchPage(items=(make_item('first'),), total=2, page=1, page_size=100)
            await page2_gate.wait()
            return HubSearchPage(items=(make_item('second'),), total=2, page=2, page_size=100)

    port = PagedPort()
    started = asyncio.get_running_loop().time()
    items, state = await module.cached_asset_catalog(port, 'plugin', wait_on_miss=True)
    elapsed = asyncio.get_running_loop().time() - started
    assert [item.asset_id for item in items] == ['first']
    assert state['refreshing'] is True
    assert elapsed < 0.5
    await asyncio.wait_for(fill_started.wait(), timeout=0.5)
    assert calls == [1]

    fill_gate.set()
    page2_gate.set()
    task = next(iter(cache.tasks.values()))
    await asyncio.wait_for(task, timeout=2.0)
    items, state = await module.cached_asset_catalog(port, 'plugin', wait_on_miss=True)
    assert [item.asset_id for item in items] == ['first', 'second']
    assert state['complete'] is True
    await cache.close()
