/**
 * Direct control-plane bridge for enterprise workspace assets (E12 + E13).
 *
 * Routes enterprise skill / expert / connector / plugin catalog, search,
 * detail, install, uninstall, update-check, and ZIP upload operations directly
 * to Manager control-plane `/manager-api/v1/workspace-assets/*`, completely
 * bypassing `agent-gateway`.
 */

import {
  createAssetClient,
  type WorkspaceAssetCatalogItem,
  type WorkspaceAssetType,
} from './assetClient';
import { getRuntimeScope } from '../../services/runtimeScope';

const ENTERPRISE_CONTROL_PLANE_ASSET_METHODS = new Set([
  'skills.list',
  'skills.list_page',
  'skills.installed',
  'skills.source.providers',
  'skills.source.search',
  'skills.source.install',
  'skills.online_search.search',
  'skills.online_search.install',
  'skills.marketplace.list',
  'skills.install',
  'skills.uninstall',
  'skills.uninstall_batch',
  'skills.update',
  'skills.updates.check',
  'agent_templates.list',
  'agent_templates.show',
  'agent_templates.install',
  'agent_templates.uninstall',
  'agent_groups.list',
  'agent_groups.install',
  'agent_groups.uninstall',
  'mcp.sources.providers',
  'mcp.list',
  'mcp.show',
  'mcp.install',
  'mcp.uninstall',
  'plugin_packages.list',
  'plugin_packages.show',
  'plugin_packages.install',
  'plugin_packages.uninstall',
]);

const RUNTIME_LOCAL_LIST_METHODS = new Set([
  'mcp.list',
  'agent_templates.list',
  'agent_groups.list',
  'plugin_packages.list',
]);

const RUNTIME_SHOW_METHODS = new Set([
  'mcp.show',
  'agent_templates.show',
  'plugin_packages.show',
]);

export function isEnterpriseControlPlaneAssetMethod(
  method: string,
  params?: Record<string, unknown>,
): boolean {
  if (!ENTERPRISE_CONTROL_PLANE_ASSET_METHODS.has(method)) {
    return false;
  }
  if (!params) {
    return true;
  }
  if (RUNTIME_LOCAL_LIST_METHODS.has(method)) {
    const filter = (pickString(params.filter) ?? '').toLowerCase();
    const sourceId = pickString(params.source_id);
    if ((filter === 'local' || filter === 'mine') && sourceId !== 'enterprise_catalog') {
      return false;
    }
  }
  if (RUNTIME_SHOW_METHODS.has(method)) {
    const sourceId = pickString(params.source_id);
    if (sourceId !== 'enterprise_catalog') {
      return false;
    }
  }
  return true;
}

function pickString(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  const trimmed = value.trim();
  return trimmed || undefined;
}

function pickPositiveInt(value: unknown, fallback: number): number {
  const num = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(num) && num >= 1 ? Math.floor(num) : fallback;
}

function pickStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((entry): entry is string => typeof entry === 'string' && entry.trim().length > 0)
    .map((entry) => entry.trim());
}

export function resolveEnterpriseAssetScope(
  params: Record<string, unknown> = {},
): { tenantId?: string; assistantId?: string } {
  const runtime = getRuntimeScope();
  const tenantId =
    pickString(params.tenant_id) ??
    pickString(params.group_id) ??
    runtime.groupId;
  const assistantId =
    pickString(params.assistant_id) ??
    pickString(params.bot_id) ??
    runtime.botId ??
    'default';
  return { tenantId, assistantId };
}

function mapSourceType(source: string): 'prebuilt' | 'user' | string {
  if (source === 'preset') return 'prebuilt';
  if (source === 'personal') return 'user';
  return source || 'user';
}

function filterByQuery(
  items: WorkspaceAssetCatalogItem[],
  params: Record<string, unknown>,
): WorkspaceAssetCatalogItem[] {
  const query = (pickString(params.q) ?? pickString(params.query) ?? '').toLowerCase();
  const filter = (pickString(params.filter) ?? '').toLowerCase();
  return items.filter((item) => {
    if ((filter === 'local' || filter === 'mine' || filter === 'installed') && !item.installed) {
      return false;
    }
    if (filter === 'builtin' && item.source !== 'preset') {
      return false;
    }
    if (!query) return true;
    const hay = `${item.asset_id} ${item.display_name} ${item.description}`.toLowerCase();
    return hay.includes(query);
  });
}

function paginateItems<T>(
  items: T[],
  params: Record<string, unknown>,
): { slice: T[]; total: number; page: number; page_size: number; has_more: boolean } {
  const page = pickPositiveInt(params.page, 1);
  const pageSize = pickPositiveInt(params.page_size ?? params.limit, 20);
  const start = (page - 1) * pageSize;
  const slice = items.slice(start, start + pageSize);
  return {
    slice,
    total: items.length,
    page,
    page_size: pageSize,
    has_more: start + slice.length < items.length,
  };
}

function toSkillPanelItem(item: WorkspaceAssetCatalogItem): Record<string, unknown> {
  const version = item.installed_version ?? item.catalog_version ?? '0.0.0';
  return {
    name: item.asset_id,
    display_name: item.display_name || item.asset_id,
    description: item.description || '',
    source: item.source || 'marketplace',
    source_type: mapSourceType(item.source),
    version,
    catalog_version: item.catalog_version,
    installed_version: item.installed_version,
    author: '',
    tags: [],
    allowed_tools: [],
    installed: item.installed,
    enabled: item.installed,
    removable: item.source !== 'preset' || item.can_delete_personal,
    can_delete_personal: item.can_delete_personal,
    sync_status: item.sync_status,
    dependencies: item.dependencies,
    missing_dependencies: item.missing_dependencies,
  };
}

function toSkillCandidateItem(item: WorkspaceAssetCatalogItem, sourceId: string): Record<string, unknown> {
  const version = item.catalog_version ?? item.installed_version ?? '0.0.0';
  return {
    source_id: sourceId,
    skill_id: item.asset_id,
    version_id: `${item.asset_id}@${version}`,
    name: item.asset_id,
    slug: item.asset_id,
    display_name: item.display_name || item.asset_id,
    short_description: item.description || '',
    description: item.description || '',
    version,
    installed: item.installed,
    sync_status: item.sync_status,
    accessible: true,
    tags: [],
  };
}

function toExpertTemplateItem(item: WorkspaceAssetCatalogItem): Record<string, unknown> {
  return {
    id: item.asset_id,
    name: item.asset_id,
    display_name: item.display_name || item.asset_id,
    description: item.description || '',
    source: item.source,
    version: item.installed_version ?? item.catalog_version ?? '0.0.0',
    installed: item.installed,
    sync_status: item.sync_status,
    dependencies: item.dependencies,
    missing_dependencies: item.missing_dependencies,
    can_delete_personal: item.can_delete_personal,
  };
}

function toConnectorSummaryItem(item: WorkspaceAssetCatalogItem): Record<string, unknown> {
  const version = item.catalog_version ?? item.installed_version ?? '0.0.0';
  return {
    id: item.asset_id,
    name: item.asset_id,
    package_name: item.asset_id,
    display_name: item.display_name || item.asset_id,
    description: item.description || '',
    category: 'enterprise',
    integration_type: 'mcp',
    connection_state: item.installed ? 'disconnected' : 'not_installed',
    has_bundled_skills: item.dependencies.length > 0,
    source: item.source === 'preset' ? 'preset' : item.source === 'personal' ? 'local' : 'hub',
    source_id: 'enterprise_catalog',
    installed: item.installed,
    version,
    version_id: `${item.asset_id}@${version}`,
    installedVersion: item.installed_version ?? undefined,
    has_update: item.sync_status === 'update_available',
    connected: false,
    editable: item.can_delete_personal,
    tags: [],
  };
}

function toPluginPackageSummaryItem(item: WorkspaceAssetCatalogItem): Record<string, unknown> {
  const title = item.display_name || item.asset_id;
  const desc = item.description || '';
  return {
    id: item.asset_id,
    packageName: item.asset_id,
    displayName: { zh: title, en: title },
    displayDescription: { zh: desc, en: desc },
    category: 'enterprise',
    tags: [],
    source: item.source === 'preset' ? 'preset' : item.source === 'personal' ? 'local' : 'hub',
    installed: item.installed,
    connection_state: item.installed ? 'ready' : 'not_installed',
    version: item.catalog_version ?? item.installed_version ?? '0.0.0',
    installedVersion: item.installed_version ?? undefined,
    editable: item.can_delete_personal,
  };
}

function resolveAssetId(params: Record<string, unknown>): string {
  const candidate =
    pickString(params.asset_id) ??
    pickString(params.skill_id) ??
    pickString(params.name) ??
    pickString(params.skill_name) ??
    pickString(params.slug) ??
    pickString(params.template_id) ??
    pickString(params.server_id) ??
    pickString(params.package_id) ??
    pickString(params.id);
  if (!candidate) {
    throw new Error('Missing asset identifier for control-plane workspace-asset operation');
  }
  return candidate;
}

export interface ControlPlaneAssetDispatchOptions {
  fetcher?: typeof fetch;
  baseUrl?: string;
}

export async function dispatchEnterpriseControlPlaneAssetRequest<T = unknown>(
  method: string,
  params: Record<string, unknown> = {},
  options: ControlPlaneAssetDispatchOptions = {},
): Promise<T> {
  const client = createAssetClient({
    mode: 'control_plane',
    fetcher: options.fetcher,
    baseUrl: options.baseUrl,
  });
  const scope = resolveEnterpriseAssetScope(params);

  switch (method) {
    case 'skills.list':
    case 'skills.installed': {
      const res = await client.listCatalog({
        ...scope,
        assetType: 'skill',
      });
      const items = method === 'skills.installed'
        ? res.items.filter((item) => item.installed)
        : res.items;
      return {
        skills: items.map(toSkillPanelItem),
        plugins: [],
        catalog: res.items,
      } as T;
    }

    case 'skills.list_page': {
      const res = await client.listCatalog({
        ...scope,
        assetType: 'skill',
      });
      const filtered = filterByQuery(res.items, params);
      const paged = paginateItems(filtered, params);
      return {
        skills: paged.slice.map(toSkillPanelItem),
        items: paged.slice.map(toSkillPanelItem),
        total: paged.total,
        page: paged.page,
        page_size: paged.page_size,
        has_more: paged.has_more,
      } as T;
    }

    case 'skills.source.providers': {
      return {
        success: true,
        providers: [
          {
            source_id: 'enterprise_catalog',
            display_name: 'Enterprise Catalog',
            enabled: true,
            capabilities: ['search', 'install', 'update'],
          },
        ],
      } as T;
    }

    case 'skills.marketplace.list': {
      return {
        success: true,
        marketplaces: [
          {
            name: 'enterprise_catalog',
            enabled: true,
            source: 'control_plane',
          },
        ],
      } as T;
    }

    case 'skills.source.search':
    case 'skills.online_search.search': {
      const sourceId = pickString(params.source_id) ?? 'enterprise_catalog';
      const res = await client.listCatalog({
        ...scope,
        assetType: 'skill',
      });
      const filtered = filterByQuery(res.items, params);
      const paged = paginateItems(filtered, params);
      return {
        success: true,
        items: paged.slice.map((item) => toSkillCandidateItem(item, sourceId)),
        total: paged.total,
        page: paged.page,
        page_size: paged.page_size,
        has_more: paged.has_more,
      } as T;
    }

    case 'skills.updates.check': {
      const res = await client.listCatalog({
        ...scope,
        assetType: 'skill',
      });
      const updates = res.items
        .filter((item) => item.sync_status === 'update_available')
        .map((item) => ({
          source_id: pickString(params.source_id) ?? 'enterprise_catalog',
          name: item.asset_id,
          skill_id: item.asset_id,
          current_version: item.installed_version,
          latest_version: item.catalog_version,
          has_update: true,
          accessible: true,
        }));
      return { success: true, updates } as T;
    }

    case 'skills.install':
    case 'skills.source.install':
    case 'skills.online_search.install':
    case 'skills.update': {
      const assetId = resolveAssetId(params);
      const installed = await client.installFromCatalog({
        assetType: 'skill',
        assetId,
        ...scope,
      });
      return {
        success: true,
        skill: { name: assetId },
        declaration: installed,
      } as T;
    }

    case 'skills.uninstall': {
      const assetId = resolveAssetId(params);
      const personalOnly = params.personal_only === true;
      const result = await client.deleteAsset({
        assetType: 'skill',
        assetId,
        ...scope,
        personalOnly,
      });
      return {
        success: result.deleted,
        deleted: result.deleted,
        name: assetId,
      } as T;
    }

    case 'skills.uninstall_batch': {
      const names = pickStringArray(params.names);
      const personalOnly = params.personal_only === true;
      const results = await Promise.all(
        names.map((assetId) =>
          client.deleteAsset({
            assetType: 'skill',
            assetId,
            ...scope,
            personalOnly,
          }),
        ),
      );
      return {
        success: results.every((r) => r.deleted),
        results,
      } as T;
    }

    case 'agent_templates.list': {
      const res = await client.listCatalog({
        ...scope,
        assetType: 'expert',
      });
      const filtered = filterByQuery(res.items, params);
      return {
        templates: filtered.map(toExpertTemplateItem),
        items: filtered,
      } as T;
    }

    case 'agent_templates.show': {
      const assetId = resolveAssetId(params);
      const res = await client.listCatalog({
        ...scope,
        assetType: 'expert',
      });
      const match = res.items.find((item) => item.asset_id === assetId);
      if (!match) {
        throw new Error(`Expert asset not found in control-plane catalog: ${assetId}`);
      }
      return {
        template: toExpertTemplateItem(match),
        item: match,
      } as T;
    }

    case 'agent_groups.list': {
      const res = await client.listCatalog({
        ...scope,
        assetType: 'expert',
      });
      const filtered = filterByQuery(res.items, params);
      return {
        agentGroups: filtered.map(toExpertTemplateItem),
        items: filtered,
      } as T;
    }

    case 'mcp.sources.providers': {
      return {
        type: 'providers',
        providers: [
          {
            id: 'enterprise_catalog',
            source_id: 'enterprise_catalog',
            name: 'Enterprise Catalog',
            display_name: 'Enterprise Catalog',
            enabled: true,
          },
        ],
      } as T;
    }

    case 'mcp.list': {
      const res = await client.listCatalog({
        ...scope,
        assetType: 'connector',
      });
      const filtered = filterByQuery(res.items, params);
      const paged = paginateItems(filtered, params);
      return {
        items: paged.slice.map(toConnectorSummaryItem),
        total: paged.total,
        page: paged.page,
        page_size: paged.page_size,
        has_more: paged.has_more,
      } as T;
    }

    case 'mcp.show': {
      const assetId = resolveAssetId(params);
      const res = await client.listCatalog({
        ...scope,
        assetType: 'connector',
      });
      const match = res.items.find((item) => item.asset_id === assetId);
      if (!match) {
        throw new Error(`Connector asset not found in control-plane catalog: ${assetId}`);
      }
      return {
        item: {
          ...toConnectorSummaryItem(match),
          tools: [],
          bundled_skills: match.dependencies,
        },
      } as T;
    }

    case 'plugin_packages.list': {
      const res = await client.listCatalog({
        ...scope,
        assetType: 'plugin',
      });
      const filtered = filterByQuery(res.items, params);
      const paged = paginateItems(filtered, params);
      const mapped = paged.slice.map(toPluginPackageSummaryItem);
      return {
        items: mapped,
        packages: mapped,
        total: paged.total,
        page: paged.page,
        page_size: paged.page_size,
        has_more: paged.has_more,
      } as T;
    }

    case 'plugin_packages.show': {
      const assetId = resolveAssetId(params);
      const res = await client.listCatalog({
        ...scope,
        assetType: 'plugin',
      });
      const match = res.items.find((item) => item.asset_id === assetId);
      if (!match) {
        throw new Error(`Plugin package not found in control-plane catalog: ${assetId}`);
      }
      return {
        package: {
          ...toPluginPackageSummaryItem(match),
          skills: match.dependencies,
          mcps: [],
        },
      } as T;
    }

    case 'agent_templates.install':
    case 'agent_groups.install':
    case 'mcp.install':
    case 'plugin_packages.install': {
      const assetType: WorkspaceAssetType =
        method === 'mcp.install'
          ? 'connector'
          : method === 'plugin_packages.install'
            ? 'plugin'
            : 'expert';
      const assetId = resolveAssetId(params);
      const declaration = await client.installFromCatalog({
        assetType,
        assetId,
        ...scope,
      });
      if (method === 'mcp.install') {
        return {
          type: 'installed',
          success: true,
          asset_id: assetId,
          item: { id: assetId, name: assetId, installed: true },
          declaration,
        } as T;
      }
      return {
        success: true,
        asset_id: assetId,
        declaration,
      } as T;
    }

    case 'agent_templates.uninstall':
    case 'agent_groups.uninstall':
    case 'mcp.uninstall':
    case 'plugin_packages.uninstall': {
      const assetType: WorkspaceAssetType =
        method === 'mcp.uninstall'
          ? 'connector'
          : method === 'plugin_packages.uninstall'
            ? 'plugin'
            : 'expert';
      const batchIds = pickStringArray(params.ids);
      const personalOnly = params.personal_only === true;
      if (batchIds.length > 0) {
        const results = await Promise.all(
          batchIds.map(async (assetId) => {
            const res = await client.deleteAsset({
              assetType,
              assetId,
              ...scope,
              personalOnly,
            });
            return { id: assetId, ok: res.deleted, deleted: res.deleted };
          }),
        );
        return {
          success: results.every((r) => r.ok),
          results,
        } as T;
      }
      const assetId = resolveAssetId(params);
      const result = await client.deleteAsset({
        assetType,
        assetId,
        ...scope,
        personalOnly,
      });
      return {
        success: result.deleted,
        deleted: result.deleted,
        asset_id: assetId,
      } as T;
    }

    default:
      throw new Error(`Unsupported control-plane workspace-asset method: ${method}`);
  }
}

export async function uploadEnterpriseAssetZipDirect(params: {
  assetType: WorkspaceAssetType;
  file: Blob | File;
  filename?: string;
  tenantId?: string;
  assistantId?: string;
  fetcher?: typeof fetch;
  baseUrl?: string;
}): Promise<Record<string, unknown>> {
  const scope = resolveEnterpriseAssetScope({
    tenant_id: params.tenantId,
    assistant_id: params.assistantId,
  });
  const client = createAssetClient({
    mode: 'control_plane',
    fetcher: params.fetcher,
    baseUrl: params.baseUrl,
  });
  return client.uploadZip({
    assetType: params.assetType,
    file: params.file,
    filename: params.filename,
    tenantId: scope.tenantId,
    assistantId: scope.assistantId,
  });
}
