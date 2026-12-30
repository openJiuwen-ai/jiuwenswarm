import { webRequest } from './webClient';
import i18n from '../i18n';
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
  normalizeAvatarUrl,
} from '../features/agentManagement/adapter';
import type { AgentFileContent, DefinitionFileEntry } from '../features/agentManagement/types';
import type { RawAgentFileListPayload, RawAgentFileReadPayload } from '../features/agentManagement/raw';

export interface SystemPluginReport {
  package_id?: string;
  status?: string;
  error?: { code?: string; message?: string } | null;
}

export interface SystemPluginReportPayload {
  reports: SystemPluginReport[];
  pending_conflict?: boolean;
  pending_package_ids?: string[];
  pending_packages?: { package_id: string; version: string; operation_id?: string }[];
}

export interface PluginDependencyCycle {
  members: string[];
  versions: Record<string, string>;
  states: Record<string, 'enabled' | 'disabled' | 'running' | 'builtin' | 'enabling' | 'installing'>;
  retained: Record<string, string>;
  dependencies: Record<string, string[]>;
}

export interface SystemPluginConflict {
  id: string;
  message: string;
  packages: string[];
  options: string[];
  domain: string;
  package_names?: Record<string, string>;
  bundles?: Record<string, { id: string; name: string; version: string; staged?: boolean }>;
  cycle?: PluginDependencyCycle;
}

export interface SystemPluginBatchResult {
  package_id?: string;
  ok?: boolean;
  skipped?: boolean;
  pending_conflict?: boolean;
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
    ...(raw.avatar !== undefined ? { avatar: normalizeAvatarUrl(raw.avatar) } : {}),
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

// Installs can include downloads and a user decision. A single toggle should only
// need the host's load acknowledgement (up to 30s) plus transport time.
const INSTALL_TIMEOUT_MS = 360_000;
const TOGGLE_TIMEOUT_MS = 60_000;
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
// Client-only signal. The server identifies a cancelled operation by its ID.
export const CONFLICT_INSTALL_CANCELLED = 'CONFLICT_INSTALL_CANCELLED';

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

const cancelledConflictInstalls = new Map<string, number>();
const conflictListeners = new Set<() => void>();

function notifyPendingConflict(): void {
  for (const listener of conflictListeners) listener();
}

function validCycle(issue: SystemPluginConflict, cycle: PluginDependencyCycle): boolean {
  if (!cycle || !Array.isArray(cycle.members) || cycle.members.length < 2) return false;
  const members = new Set(cycle.members);
  if (members.size !== cycle.members.length || !cycle.members.every((id) => issue.packages.includes(id))) return false;
  const fields = [cycle.states, cycle.versions, cycle.dependencies, cycle.retained];
  if (fields.some((field) => !field || Array.isArray(field) || typeof field !== 'object')) return false;
  const editable = ['enabled', 'enabling', 'installing'];
  return issue.packages.every((id) => {
    const state = cycle.states[id];
    const dependencies = cycle.dependencies[id];
    if (typeof cycle.versions[id] !== 'string' || !cycle.versions[id]) return false;
    if (!Array.isArray(dependencies) || !dependencies.every((key) => issue.packages.includes(key))) return false;
    if (members.has(id) && !dependencies.some((key) => members.has(key))) return false;
    return (issue.options.includes(id) ? editable : ['disabled', 'running', 'builtin']).includes(state);
  }) && Object.entries(cycle.retained).every(([id, version]) => issue.options.includes(id)
    && typeof version === 'string' && !!version);
}

function validIssue(issue: SystemPluginConflict): boolean {
  if (!issue || typeof issue.id !== 'string' || !issue.id || typeof issue.message !== 'string'
    || !Array.isArray(issue.packages) || !issue.packages.every((id) => typeof id === 'string')
    || !Array.isArray(issue.options) || !issue.options.length
    || !issue.options.every((id) => typeof id === 'string' && !!id && issue.packages.includes(id))) return false;
  if (issue.package_names !== undefined && (!issue.package_names || typeof issue.package_names !== 'object'
    || Object.values(issue.package_names).some((name) => typeof name !== 'string'))) return false;
  if (issue.cycle !== undefined && !validCycle(issue, issue.cycle)) return false;
  const bundles = issue.bundles;
  if (bundles === undefined) return true;
  return !!bundles && !Array.isArray(bundles) && typeof bundles === 'object'
    && Object.entries(bundles).every(([id, bundle]) => issue.options.includes(id)
      && !!bundle && typeof bundle.id === 'string' && !!bundle.id && typeof bundle.name === 'string'
      && typeof bundle.version === 'string' && !!bundle.version
      && (bundle.staged === undefined || typeof bundle.staged === 'boolean'));
}

function pluginLocale(): 'zh' | 'en' {
  return i18n.language.startsWith('en') ? 'en' : 'zh';
}

async function readConflictSnapshot(locale: 'zh' | 'en', grouped = false) {
  const params = grouped ? { conflict_groups: true, locale } : { conflicts: true, locale };
  const payload = await readPluginState('extensions.v2.query', params) as {
    conflicts?: SystemPluginConflict[]; cancelled_operations?: string[];
  } | null;
  if (!Array.isArray(payload?.conflicts) || !payload.conflicts.every(validIssue)
    || (payload.cancelled_operations !== undefined && !Array.isArray(payload.cancelled_operations))) {
    throw new Error(i18n.t('connectorMarket.systemPlugin.conflictRetry'));
  }
  return {
    conflicts: [...new Map(payload.conflicts.map((issue) => [issue.id, issue])).values()],
    cancelled: payload.cancelled_operations ?? [],
  };
}

function blocksInstall(issue: SystemPluginConflict, packageId: string, version: string): boolean {
  // A dependency can be listed in packages even after its own installation finished.
  return issue.options.some((option) => {
    const bundle = issue.bundles && Object.hasOwn(issue.bundles, option) ? issue.bundles[option] : undefined;
    if (bundle) return bundle.id === packageId && bundle.version === version;
    return option === packageId;
  });
}

async function waitForConflictInstall(payload: SystemPluginReportPayload | null, started: number): Promise<void> {
  if (!payload?.pending_conflict) return;
  notifyPendingConflict();
  const targets = payload.pending_packages;
  if (!targets?.length || targets.some((target) => !target.package_id || !target.version)) {
    throw new Error(i18n.t('connectorMarket.systemPlugin.conflictInstallFailed'));
  }
  const deadline = Date.now() + INSTALL_TIMEOUT_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) => window.setTimeout(resolve, 2000));
    const locale = pluginLocale();
    let snapshot;
    try {
      snapshot = await readConflictSnapshot(locale);
    } catch {
      continue;
    }
    if (targets.some(({ package_id, version, operation_id }) => operation_id
      ? snapshot.cancelled.includes(operation_id)
      : (cancelledConflictInstalls.get(`${package_id}\0${version}`) ?? 0) >= started)) {
      throw failureError({
        code: CONFLICT_INSTALL_CANCELLED,
        message: i18n.t('connectorMarket.systemPlugin.conflictInstallCancelled'),
      });
    }
    const states = await Promise.all(targets.map(async ({ package_id, version }) => {
      // An existing copy of this version can still show its previous state while staged.
      if (snapshot.conflicts.some((issue) => blocksInstall(issue, package_id, version))) return 'pending';
      try {
        // The current local detail includes every installed version. Requesting
        // the target version can instead project Hub metadata before activation.
        const detail = await systemPluginApi.show(package_id);
        return detail?.versionStates?.find((item) => item.version === version)?.status;
      } catch {
        return undefined;
      }
    }));
    if (states.some((status) => status === 'failed' || status === 'uninstalling')) {
      throw new Error(i18n.t('connectorMarket.systemPlugin.conflictInstallFailed'));
    }
    if (states.every((status) => ['active', 'standby', 'disabled', 'partial'].includes(status ?? ''))) return;
  }
  throw new Error(i18n.t('connectorMarket.systemPlugin.conflictInstallTimeout'));
}

export const systemPluginApi = {
  onConflictPending(listener: () => void): () => void {
    conflictListeners.add(listener);
    return () => { conflictListeners.delete(listener); };
  },

  async conflicts(locale: 'zh' | 'en'): Promise<SystemPluginConflict[]> {
    // Gateway refreshes its own pending operations first. Only the dialog needs the dependency graph.
    const { conflicts } = await readConflictSnapshot(locale);
    if (!conflicts.some((item) => item.packages.length > 1)) return conflicts;
    return (await readConflictSnapshot(locale, true)).conflicts;
  },

  async resolveConflict(
    issueId: string, choice: string | string[], locale: 'zh' | 'en', action: 'disable' | 'uninstall' = 'disable',
  ): Promise<void> {
    // For a cycle the client can only opt into removals. The server recomputes all switches to close.
    const target = Array.isArray(choice)
      ? { cycle_id: issueId, uninstall_ids: choice }
      : { issue_id: issueId, package_id: choice, conflict_action: action };
    const result = await webRequest('extensions.v2.set_enabled', {
      ...target,
      enable: false,
      locale,
    }, { timeoutMs: INSTALL_TIMEOUT_MS }) as { cancelled_packages?: { package_id: string; version: string }[] } | null;
    for (const item of result?.cancelled_packages ?? []) {
      cancelledConflictInstalls.set(`${item.package_id}\0${item.version}`, Date.now());
    }
    while (cancelledConflictInstalls.size > 1024) {
      const oldest = cancelledConflictInstalls.keys().next().value;
      if (oldest === undefined) break;
      cancelledConflictInstalls.delete(oldest);
    }
    notifyPluginPackagesChanged();
  },

  async catalog(
    scope: 'catalog' | 'mine',
    refresh = false,
    params: CatalogListParams = {},
  ): Promise<PagedCatalogItems<SystemPluginSummary>> {
    // sourceId is a connector-only parameter; the system catalogue rejects unknown keys.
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
    const started = Date.now();
    try {
      const result = (await webRequest(
        'extensions.v2.install',
        {
          package_ids: [packageId],
          ...(version ? { version } : {}),
          locale: pluginLocale(),
        },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as SystemPluginReportPayload | null;
      throwReportFailure(result, 'INSTALL_FAILED');
      await waitForConflictInstall(result, started);
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async inspectImportPath(path: string): Promise<{ packageId: string; enabled: boolean } | null> {
    const payload = (await readPluginState('extensions.v2.import', { path, inspect: true })) as {
      package_id?: string;
      enabled?: boolean;
    } | null;
    // Older hosts only return the ID. Keep the existing warning in that case.
    return payload?.package_id ? { packageId: payload.package_id, enabled: payload.enabled !== false } : null;
  },

  async importPath(path: string): Promise<void> {
    const started = Date.now();
    try {
      const result = (await webRequest(
        'extensions.v2.import',
        { path, locale: pluginLocale() },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as SystemPluginReportPayload | null;
      throwReportFailure(result, 'IMPORT_FAILED');
      await waitForConflictInstall(result, started);
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async uninstall(packageId: string, version?: string): Promise<void> {
    try {
      const result = (await webRequest(
        'extensions.v2.uninstall',
        { package_id: packageId, ...(version ? { version } : {}), locale: pluginLocale() },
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
        { package_ids: ids, locale: pluginLocale() },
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

  async setEnabled(packageId: string, enable: boolean, version?: string): Promise<boolean> {
    try {
      const result = (await webRequest(
        'extensions.v2.set_enabled',
        { package_id: packageId, enable, ...(version ? { version } : {}), locale: pluginLocale() },
        { timeoutMs: TOGGLE_TIMEOUT_MS },
      )) as SystemPluginReportPayload | null;
      if (result?.pending_conflict) {
        notifyPendingConflict();
        return false;
      }
      throwReportFailure(result, 'SET_ENABLED_FAILED');
      return true;
    } finally {
      notifyPluginPackagesChanged();
    }
  },

  async setEnabledMany(ids: string[], enable: boolean): Promise<SystemPluginBatchResult[]> {
    try {
      const result = (await webRequest(
        'extensions.v2.set_enabled',
        { package_ids: ids, enable, locale: pluginLocale() },
        { timeoutMs: INSTALL_TIMEOUT_MS },
      )) as { results?: SystemPluginBatchResult[] } | null;
      if (!Array.isArray(result?.results)) throw new Error('INVALID_MANAGEMENT_RESPONSE');
      if (result.results.some((item) => item.pending_conflict)) notifyPendingConflict();
      return result.results;
    } finally {
      notifyPluginPackagesChanged();
    }
  },
};
