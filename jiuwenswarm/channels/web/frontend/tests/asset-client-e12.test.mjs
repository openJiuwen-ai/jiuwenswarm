import assert from 'node:assert/strict';
import test from 'node:test';

import {
  createAssetClient,
  resolveDefaultLocale,
} from '../node_modules/.cache/asset-client-e12/assetClient.mjs';
import {
  dispatchEnterpriseControlPlaneAssetRequest,
  isEnterpriseControlPlaneAssetMethod,
  uploadEnterpriseAssetZipDirect,
} from '../node_modules/.cache/asset-client-e12/controlPlaneBridge.mjs';

test('ControlPlaneAssetClient targets /manager-api/v1/workspace-assets bypassing agent-gateway', async () => {
  const calls = [];
  const fetcher = async (url, init) => {
    calls.push({ url: String(url), method: init?.method });
    if (String(url).includes('/catalog')) {
      return new Response(
        JSON.stringify({ tenant_id: 'org-a', user_id: 'alice', assistant_id: 'a1', items: [] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    return new Response(JSON.stringify({ deleted: true, asset_type: 'expert', asset_id: 'e1' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  const client = createAssetClient({ mode: 'control_plane', fetcher });
  await client.listCatalog({ tenantId: 'org-a', assistantId: 'a1', assetType: 'expert' });
  await client.deleteAsset({ assetType: 'expert', assetId: 'e1', personalOnly: true });

  assert.equal(calls[0].url, '/manager-api/v1/workspace-assets/catalog?tenant_id=org-a&assistant_id=a1&asset_type=expert');
  assert.equal(calls[1].url, '/manager-api/v1/workspace-assets/declarations/expert/e1?personal_only=true');
  assert.equal(calls[1].method, 'DELETE');
});

test('EmbeddedAssetClient uses same interface over /api/workspace-assets', async () => {
  const calls = [];
  const client = createAssetClient({
    mode: 'embedded',
    fetcher: async (url, init) => {
      calls.push({ url: String(url), method: init?.method });
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    },
  });
  await client.installFromCatalog({ assetType: 'skill', assetId: 'writer' });
  assert.equal(calls[0].url, '/api/workspace-assets/install');
  assert.equal(calls[0].method, 'POST');
});

test('controlPlaneBridge routes enterprise skill/expert/connector RPCs directly to manager-api bypassing agent-gateway', async () => {
  assert.equal(isEnterpriseControlPlaneAssetMethod('skills.list'), true);
  assert.equal(isEnterpriseControlPlaneAssetMethod('skills.source.install'), true);
  assert.equal(isEnterpriseControlPlaneAssetMethod('skills.uninstall'), true);
  assert.equal(isEnterpriseControlPlaneAssetMethod('agent_templates.list'), true);
  assert.equal(isEnterpriseControlPlaneAssetMethod('agent_templates.list', { filter: 'mine' }), false);
  assert.equal(isEnterpriseControlPlaneAssetMethod('agent_templates.list', { filter: 'local' }), false);
  assert.equal(isEnterpriseControlPlaneAssetMethod('agent_templates.list', { filter: 'hub' }), true);
  assert.equal(isEnterpriseControlPlaneAssetMethod('mcp.list', { filter: 'local' }), false);
  assert.equal(isEnterpriseControlPlaneAssetMethod('mcp.list', { filter: 'builtin', source_id: 'enterprise_catalog' }), true);
  assert.equal(isEnterpriseControlPlaneAssetMethod('mcp.show', { id: 'preset-mcp' }), false);
  assert.equal(isEnterpriseControlPlaneAssetMethod('mcp.show', { id: 'jira-mcp', source_id: 'enterprise_catalog' }), true);
  assert.equal(isEnterpriseControlPlaneAssetMethod('mcp.install'), true);
  assert.equal(isEnterpriseControlPlaneAssetMethod('chat.send'), false);
  assert.equal(isEnterpriseControlPlaneAssetMethod('mcp.connect'), false);

  const calls = [];
  const fetcher = async (url, init) => {
    const urlStr = String(url);
    calls.push({ url: urlStr, method: init?.method, body: init?.body });
    assert.ok(
      urlStr.startsWith('/manager-api/v1/workspace-assets/'),
      `Expected control-plane URL, got ${urlStr}`,
    );
    if (urlStr.includes('/catalog')) {
      return new Response(
        JSON.stringify({
          tenant_id: 'org-a',
          user_id: 'alice',
          assistant_id: 'bot-1',
          items: [
            {
              asset_type: 'skill',
              asset_id: 'writer',
              display_name: 'Writer Skill',
              description: 'Writes docs',
              source: 'preset',
              catalog_version: '2.0.0',
              installed_version: '1.0.0',
              installed: true,
              sync_status: 'update_available',
              dependencies: [],
              missing_dependencies: [],
              can_delete_personal: false,
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (urlStr.includes('/install')) {
      return new Response(JSON.stringify({ asset_id: 'writer', installed: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (urlStr.includes('/upload')) {
      return new Response(JSON.stringify({ asset_id: 'custom-skill', version: '1.0.0' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ deleted: true, asset_type: 'skill', asset_id: 'writer' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  const listed = await dispatchEnterpriseControlPlaneAssetRequest(
    'skills.list',
    { group_id: 'org-a', bot_id: 'bot-1' },
    { fetcher },
  );
  assert.equal(listed.skills.length, 1);
  assert.equal(listed.skills[0].name, 'writer');
  assert.equal(listed.skills[0].source_type, 'prebuilt');
  assert.equal(listed.skills[0].removable, false);

  const updates = await dispatchEnterpriseControlPlaneAssetRequest(
    'skills.updates.check',
    { group_id: 'org-a', bot_id: 'bot-1' },
    { fetcher },
  );
  assert.equal(updates.updates.length, 1);
  assert.equal(updates.updates[0].latest_version, '2.0.0');

  const installed = await dispatchEnterpriseControlPlaneAssetRequest(
    'skills.source.install',
    { group_id: 'org-a', bot_id: 'bot-1', slug: 'writer' },
    { fetcher },
  );
  assert.equal(installed.success, true);

  const uninstalled = await dispatchEnterpriseControlPlaneAssetRequest(
    'skills.uninstall',
    { group_id: 'org-a', bot_id: 'bot-1', name: 'writer' },
    { fetcher },
  );
  assert.equal(uninstalled.deleted, true);

  const uploaded = await uploadEnterpriseAssetZipDirect({
    assetType: 'skill',
    file: new Blob(['zip-bytes'], { type: 'application/zip' }),
    filename: 'custom-skill.zip',
    tenantId: 'org-a',
    assistantId: 'bot-1',
    fetcher,
  });
  assert.equal(uploaded.asset_id, 'custom-skill');
  assert.equal(calls.length, 5);
});

test('controlPlaneBridge covers connector, plugin, expert-group, and skill-source marketplace RPCs without touching gateway', async () => {
  for (const method of [
    'skills.list_page',
    'skills.source.providers',
    'skills.source.search',
    'skills.online_search.search',
    'skills.online_search.install',
    'skills.marketplace.list',
    'mcp.sources.providers',
    'mcp.list',
    'mcp.show',
    'mcp.install',
    'mcp.uninstall',
    'agent_templates.show',
    'agent_groups.list',
    'agent_groups.install',
    'agent_groups.uninstall',
    'plugin_packages.list',
    'plugin_packages.show',
    'plugin_packages.install',
    'plugin_packages.uninstall',
  ]) {
    assert.equal(isEnterpriseControlPlaneAssetMethod(method), true, `Expected ${method} on control plane`);
  }

  const calls = [];
  const fetcher = async (url, init) => {
    const urlStr = String(url);
    calls.push({ url: urlStr, method: init?.method });
    assert.ok(urlStr.startsWith('/manager-api/v1/workspace-assets/'));
    if (urlStr.includes('asset_type=connector')) {
      return new Response(
        JSON.stringify({
          tenant_id: 'org-a',
          user_id: 'alice',
          assistant_id: 'bot-1',
          items: [
            {
              asset_type: 'connector',
              asset_id: 'jira-mcp',
              display_name: 'Jira MCP',
              description: 'Jira connector',
              source: 'marketplace',
              catalog_version: '1.2.0',
              installed_version: null,
              installed: false,
              sync_status: 'available',
              dependencies: [],
              missing_dependencies: [],
              can_delete_personal: false,
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (urlStr.includes('asset_type=plugin')) {
      return new Response(
        JSON.stringify({
          tenant_id: 'org-a',
          user_id: 'alice',
          assistant_id: 'bot-1',
          items: [
            {
              asset_type: 'plugin',
              asset_id: 'ops-pack',
              display_name: 'Ops Pack',
              description: 'Operations bundle',
              source: 'preset',
              catalog_version: '1.0.0',
              installed_version: '1.0.0',
              installed: true,
              sync_status: 'installed',
              dependencies: ['writer'],
              missing_dependencies: [],
              can_delete_personal: false,
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (urlStr.includes('/catalog')) {
      return new Response(
        JSON.stringify({
          tenant_id: 'org-a',
          user_id: 'alice',
          assistant_id: 'bot-1',
          items: [
            {
              asset_type: 'skill',
              asset_id: 'sql-helper',
              display_name: 'SQL Helper',
              description: 'Query assistant',
              source: 'marketplace',
              catalog_version: '1.0.0',
              installed_version: null,
              installed: false,
              sync_status: 'available',
              dependencies: [],
              missing_dependencies: [],
              can_delete_personal: false,
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (urlStr.includes('/install')) {
      return new Response(JSON.stringify({ installed: true }), { status: 200 });
    }
    return new Response(JSON.stringify({ deleted: true, asset_type: 'plugin', asset_id: 'ops-pack' }), {
      status: 200,
    });
  };

  const providers = await dispatchEnterpriseControlPlaneAssetRequest('skills.source.providers', {}, { fetcher });
  assert.equal(providers.success, true);
  assert.equal(providers.providers[0].source_id, 'enterprise_catalog');

  const searched = await dispatchEnterpriseControlPlaneAssetRequest(
    'skills.source.search',
    { group_id: 'org-a', bot_id: 'bot-1', q: 'sql' },
    { fetcher },
  );
  assert.equal(searched.success, true);
  assert.equal(searched.items.length, 1);
  assert.equal(searched.items[0].skill_id, 'sql-helper');

  const connectors = await dispatchEnterpriseControlPlaneAssetRequest(
    'mcp.list',
    { group_id: 'org-a', bot_id: 'bot-1' },
    { fetcher },
  );
  assert.equal(connectors.items.length, 1);
  assert.equal(connectors.items[0].name, 'jira-mcp');

  const installedMcp = await dispatchEnterpriseControlPlaneAssetRequest(
    'mcp.install',
    { group_id: 'org-a', bot_id: 'bot-1', id: 'jira-mcp' },
    { fetcher },
  );
  assert.equal(installedMcp.type, 'installed');

  const plugins = await dispatchEnterpriseControlPlaneAssetRequest(
    'plugin_packages.list',
    { group_id: 'org-a', bot_id: 'bot-1' },
    { fetcher },
  );
  assert.equal(plugins.items.length, 1);
  assert.equal(plugins.items[0].id, 'ops-pack');

  const uninstalledPlugins = await dispatchEnterpriseControlPlaneAssetRequest(
    'plugin_packages.uninstall',
    { group_id: 'org-a', bot_id: 'bot-1', ids: ['ops-pack'] },
    { fetcher },
  );
  assert.equal(uninstalledPlugins.success, true);
  assert.equal(uninstalledPlugins.results[0].ok, true);
});

test('resolveDefaultLocale respects saved -> configured -> browser -> zh without hardcoded en', () => {
  assert.equal(resolveDefaultLocale({ savedLocale: 'en-US', configuredDefault: 'zh' }), 'en');
  assert.equal(resolveDefaultLocale({ configuredDefault: 'en', browserLocale: 'zh-CN' }), 'en');
  assert.equal(resolveDefaultLocale({ configuredDefault: 'zh-CN', browserLocale: 'en-US' }), 'zh');
  assert.equal(resolveDefaultLocale({ browserLocale: 'en-GB' }), 'en');
  assert.equal(resolveDefaultLocale({}), 'zh');
});
