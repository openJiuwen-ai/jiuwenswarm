import { webRequest } from './webClient';
import { withCatalogCache, type CatalogCacheMetadata } from '../features/catalogCache';
import {
  attachCatalogPageMeta,
  type CatalogListParams,
  type PagedCatalogItems,
} from '../features/equipmentListParams';
import { browserClientCapabilities } from '../features/webui/client/browserClient';
import { notifyPluginPackagesChanged } from '../features/settings/registry/pluginSettingsCatalog';
import type { SystemPluginDetail, SystemPluginSummary } from '../types/systemPlugin';
import {
  normalizeAgentFileContent,
  normalizeAgentFileTree,
  type AgentFileContent,
  type DefinitionFileEntry,
} from '../features/agentManagement';
import type { RawAgentFileListPayload, RawAgentFileReadPayload } from '../features/agentManagement/raw';

export interface SystemPluginReport {
  package_id?: string;
  status?: string;
  error?: { code?: string; message?: string } | null;
}

export interface SystemPluginReportPayload {
  reports: SystemPluginReport[];
}

export interface SystemPluginBatchResult {
  package_id?: string;
  ok?: boolean;
  skipped?: boolean;
  code?: string;
  error?: string;
}

interface SystemPluginCatalogPayload {
  packages?: SystemPluginSummary[];
  items?: SystemPluginSummary[];
  total?: number;
  page?: number;
  page_size?: number;
  has_more?: boolean;
  degraded?: boolean;
  truncated?: boolean;
  categories?: Array<{ category?: string; count?: number }>;
  cache?: CatalogCacheMetadata;
}

type RawSystemPluginSummary = SystemPluginSummary & {
  update_time?: number;
  publisher_name?: string;
  install_count?: number;
  view_count?: number;
  like_count?: number;
  star_count?: number;
  hot_score?: number;
};
type RawSystemPluginDetail = SystemPluginDetail & { update_time?: number };

function normalizeSystemPlugin(raw: RawSystemPluginSummary): SystemPluginSummary {
  return {
    ...raw,
    ...(raw.category !== undefined ? { category: raw.category } : {}),
    ...(typeof raw.update_time === 'number'
      ? { updateTime: raw.update_time }
      : raw.updateTime !== undefined
        ? { updateTime: raw.updateTime }
        : {}),
    ...(raw.publisher_name ? { publisherName: raw.publisher_name } : {}),
    ...(typeof raw.install_count === 'number' ? { installCount: raw.install_count } : {}),
    ...(typeof raw.view_count === 'number' ? { viewCount: raw.view_count } : {}),
    ...(typeof raw.like_count === 'number' ? { likeCount: raw.like_count } : {}),
    ...(typeof raw.star_count === 'number' ? { starCount: raw.star_count } : {}),
    ...(typeof raw.hot_score === 'number' ? { hotScore: raw.hot_score } : {}),
  };
}

// The Gateway waits dependency_timeout (default 300s) + 30s for the AgentServer; the
// client keeps another 30s so the server-side timeout error reaches the UI first.
const INSTALL_TIMEOUT_MS = 360_000;
const READ_TIMEOUT_MS = 30_000;

async function readPluginState(method: string, params: Record<string, unknown>): Promise<unknown> {
  try {
    return await webRequest(method, params, { timeoutMs: READ_TIMEOUT_MS });
  } catch (error) {
    if (errorCode(error) !== 'CONTEXT_CHANGED') {
      throw error;
    }
    if (!(await waitForClientContext())) throw error;
    return webRequest(method, params, { timeoutMs: READ_TIMEOUT_MS });
  }
}

function errorCode(error: unknown): string | undefined {
  if (!error || typeof error !== 'object' || !('code' in error)) return undefined;
  const code = (error as { code?: unknown }).code;
  return typeof code === 'string' ? code : undefined;
}

/**
 * A declarations swap can reject a management call without the package state being
 * wrong; callers resync instead of surfacing a failure. A missing login session is not
 * transient: hiding it would show an empty list or report a rejected toggle as done.
 */
export function isTransientManagementError(error: unknown): boolean {
  return errorCode(error) === 'CONTEXT_CHANGED';
}

/** Resolve once the browser has applied the current client declarations. */
export async function waitForClientContext(): Promise<boolean> {
  const host = browserClientCapabilities;
  if (!host.isChanging()) return !host.isUnavailable();
  return new Promise<boolean>((resolve) => {
    const finish = (available: boolean) => {
      window.clearTimeout(timeoutId);
      unsubscribe();
      resolve(available);
    };
    const unsubscribe = host.subscribe((change) => {
      if (change.phase === 'ready' && !host.isChanging()) finish(!host.isUnavailable());
    });
    const timeoutId = window.setTimeout(() => finish(false), READ_TIMEOUT_MS);
  });
}

function reportFailure(
  payload: SystemPluginReportPayload | null | undefined,
): { message: string; code?: string } | null {
  if (!payload || !Array.isArray(payload.reports)) {
    return { message: 'INVALID_MANAGEMENT_RESPONSE' };
  }
  const failed = (payload.reports ?? []).find((report) => report.status !== 'SUCCESS');
  if (!failed) return null;
  return {
    message: failed.error?.message ?? failed.error?.code ?? 'INSTALL_FAILED',
    code: failed.error?.code,
  };
}

/** Report codes the UI maps to its own copy instead of showing the raw message. */
export const EXTENSION_PACKAGE_BUSY = 'EXTENSION_PACKAGE_BUSY';
export const EXTENSION_HOST_VERSION_TOO_LOW = 'EXTENSION_HOST_VERSION_TOO_LOW';
export const EXTENSION_HOST_VERSION_MISSING = 'EXTENSION_HOST_VERSION_MISSING';

function failureError(failure: { message: string; code?: string }): Error {
  const error = new Error(failure.message);
  if (failure.code) Object.assign(error, { code: failure.code });
  return error;
}

function throwReportFailure(
  payload: SystemPluginReportPayload | null | undefined,
  fallback: string,
): void {
  const failure = payload ? reportFailure(payload) : { message: fallback };
  if (failure) throw failureError(failure);
}

export const systemPluginApi = {
  async catalog(
    scope: 'catalog' | 'mine',
    refresh = false,
    params: CatalogListParams = {},
  ): Promise<PagedCatalogItems<SystemPluginSummary>> {
    // sourceId is a connector-only parameter; the system catalogue rejects
    // unknown keys outright.
    const catalogParams: CatalogListParams = { ...params };
    delete catalogParams.sourceId;
    const result = await readPluginState('extensions.v2.catalog', {
      scope,
      ...catalogParams,
      ...(refresh ? { refresh: true } : {}),
    });
    const payload = result as SystemPluginCatalogPayload | null;
    const raw = Array.isArray(payload?.packages)
      ? payload.packages
      : Array.isArray(payload?.items)
        ? payload.items
        : null;
    if (!raw && scope === 'mine') throw new Error('INVALID_CATALOG_RESPONSE');
    const packages = (raw ?? []).map(normalizeSystemPlugin);
    return attachCatalogPageMeta(
      withCatalogCache(packages, payload?.cache),
      payload ?? {},
    ) as PagedCatalogItems<SystemPluginSummary>;
  },

  async show(packageId: string, version?: string): Promise<SystemPluginDetail | null> {
    const result = await readPluginState('extensions.v2.show', {
      package_id: packageId,
      ...(version ? { version } : {}),
    });
    const pkg = (result as { package?: RawSystemPluginDetail } | null)?.package;
    return pkg ? (normalizeSystemPlugin(pkg) as SystemPluginDetail) : null;
  },

  async files(packageId: string, version?: string): Promise<DefinitionFileEntry[]> {
    const result = await webRequest<RawAgentFileListPayload>('extensions.v2.file.list', {
      package_id: packageId,
      ...(version ? { version } : {}),
    });
    return normalizeAgentFileTree(result?.tree);
  },

  async file(packageId: string, path: string, version?: string): Promise<AgentFileContent> {
    const result = await webRequest<RawAgentFileReadPayload>('extensions.v2.file.read', {
      package_id: packageId,
      path,
      ...(version ? { version } : {}),
    });
    return normalizeAgentFileContent(result ?? { path });
  },

  // Every management action ends with notifyPluginPackagesChanged(), even a failed one: a failure reply can
  // still have changed what is installed or enabled, and the settings catalog reloads from the host's state.
  async install(packageId: string, version?: string): Promise<void> {
    try {
      const result = (await webRequest(
        'extensions.v2.install',
        {
          package_ids: [packageId],
          ...(version ? { version } : {}),
        },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as SystemPluginReportPayload | null;
      throwReportFailure(result, 'INSTALL_FAILED');
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async inspectImportPath(path: string): Promise<string | null> {
    const payload = (await readPluginState('extensions.v2.import', { path, inspect: true })) as {
      package_id?: string;
    } | null;
    return payload?.package_id ?? null;
  },

  async importPath(path: string): Promise<void> {
    try {
      const result = (await webRequest(
        'extensions.v2.import',
        { path },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as SystemPluginReportPayload | null;
      throwReportFailure(result, 'IMPORT_FAILED');
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async uninstall(packageId: string, version?: string): Promise<void> {
    try {
      const result = (await webRequest(
        'extensions.v2.uninstall',
        { package_id: packageId, ...(version ? { version } : {}) },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as SystemPluginReportPayload | null;
      throwReportFailure(result, 'UNINSTALL_FAILED');
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async uninstallMany(ids: string[]): Promise<SystemPluginBatchResult[]> {
    try {
      const result = (await webRequest(
        'extensions.v2.uninstall',
        { package_ids: ids },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as { results?: SystemPluginBatchResult[] } | null;
      if (!Array.isArray(result?.results)) throw new Error('INVALID_MANAGEMENT_RESPONSE');
      return result.results;
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async reload(packageId: string, version?: string): Promise<void> {
    try {
      const result = (await webRequest(
        'extensions.v2.reload',
        { package_id: packageId, ...(version ? { version } : {}) },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as SystemPluginReportPayload | null;
      throwReportFailure(result, 'RELOAD_FAILED');
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async setEnabled(packageId: string, enable: boolean, version?: string): Promise<void> {
    try {
      const result = (await webRequest(
        'extensions.v2.set_enabled',
        { package_id: packageId, enable, ...(version ? { version } : {}) },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as SystemPluginReportPayload | null;
      throwReportFailure(result, 'SET_ENABLED_FAILED');
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async setEnabledMany(ids: string[], enable: boolean): Promise<SystemPluginBatchResult[]> {
    try {
      const result = (await webRequest(
        'extensions.v2.set_enabled',
        { package_ids: ids, enable },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as { results?: SystemPluginBatchResult[] } | null;
      if (!Array.isArray(result?.results)) throw new Error('INVALID_MANAGEMENT_RESPONSE');
      return result.results;
    } finally {
      notifyPluginPackagesChanged();
    }
  },
};
