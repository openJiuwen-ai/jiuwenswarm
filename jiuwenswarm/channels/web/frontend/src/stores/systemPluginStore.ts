import { create } from 'zustand';
import { normalizeAvatarUrl } from '../features/agentManagement/adapter';
import { catalogScope, scheduleCatalogRefresh } from '../features/catalogCache';
import type { CatalogListParams } from '../features/equipmentListParams';
import { replaceCatalogPage } from '../features/equipmentListParams';
import {
  isTransientManagementError,
  systemPluginApi,
  waitForClientContext,
} from '../services/extensionsV2Api';
import type { SystemPluginDetail, SystemPluginSummary } from '../types/systemPlugin';

type MutationFailure = { ok: false; error: string; code?: string };
type MutationResult = { ok: true; pendingConflict?: boolean } | MutationFailure;
type UninstallSuccess = { ok: true; detail: 'removed' | 'updated' | 'unavailable' };
type UninstallResult = UninstallSuccess | MutationFailure;
type SystemPluginLoadOptions = {
  refresh?: boolean;
  silent?: boolean;
  params?: CatalogListParams;
  /** Reuse the last query for this scope; mutation refreshes must keep paging. */
  reuseParams?: boolean;
  append?: boolean;
};
/** ``reportError: false`` keeps the failure out of the global error toast;
 *  the caller shows its own, more specific prompt. */
type MutationOptions = { reportError?: boolean };
type ListLoadResult = { ok: true; packages?: SystemPluginSummary[] } | { ok: false };

export interface SystemPluginListMeta {
  total: number;
  page: number;
  pageSize: number;
  hasMore: boolean;
  degraded: boolean;
  truncated: boolean;
  categories: Array<{ category: string; count: number }>;
}

export const EMPTY_SYSTEM_PLUGIN_LIST_META: SystemPluginListMeta = {
  total: 0,
  page: 1,
  pageSize: 20,
  hasMore: false,
  degraded: false,
  truncated: false,
  categories: [],
};

export interface SystemPluginBatchResult {
  id: string;
  ok: boolean;
  skipped?: boolean;
  pendingConflict?: boolean;
  code?: string;
  error?: string;
}

// Hub preview links are short-lived presigned URLs that change on every request.
const PREVIEW_URL_TTL_MS = 20 * 60 * 1000;
const PREVIEW_URL_LIMIT = 32;
const previewUrls = new Map<string, { url: string; at: number }>();

function resolveDetailPreview(detail: SystemPluginDetail): SystemPluginDetail {
  // Local signed URLs belong to the current user and must bypass the Hub cache.
  if (detail.preview?.startsWith('/file-api/download?')) {
    return { ...detail, preview: normalizeAvatarUrl(detail.preview) };
  }
  if (!detail.preview || !/^https?:\/\//i.test(detail.preview)) return detail;
  const key = `${detail.assetId || detail.packageId || detail.id}@${detail.version}`;
  const cached = previewUrls.get(key);
  if (cached && Date.now() - cached.at < PREVIEW_URL_TTL_MS) {
    previewUrls.delete(key);
    previewUrls.set(key, cached);
    return { ...detail, preview: cached.url };
  }
  previewUrls.set(key, { url: detail.preview, at: Date.now() });
  while (previewUrls.size > PREVIEW_URL_LIMIT) {
    const oldest = previewUrls.keys().next().value;
    if (oldest === undefined) break;
    previewUrls.delete(oldest);
  }
  return detail;
}

interface SystemPluginState {
  catalog: SystemPluginSummary[];
  mine: SystemPluginSummary[];
  detailCache: Record<string, SystemPluginDetail>;
  busyIds: Record<string, boolean>;
  /** 安装请求进行中（卡片展示“安装中”），区别于卸载/开关的 busy。 */
  installingIds: Record<string, boolean>;
  loading: boolean;
  error: string | null;
  /** Stable report code of the last failure, e.g. ``EXTENSION_PACKAGE_BUSY``. */
  errorCode: string | null;
  listMeta: Record<'catalog' | 'mine', SystemPluginListMeta>;
  listParams: Record<'catalog' | 'mine', CatalogListParams>;
  loadCatalog: (options?: SystemPluginLoadOptions) => Promise<boolean>;
  loadMine: (options?: SystemPluginLoadOptions) => Promise<boolean>;
  loadDetail: (id: string, version?: string, cacheId?: string) => Promise<boolean>;
  install: (id: string, version?: string, options?: MutationOptions) => Promise<MutationResult>;
  importPath: (path: string) => Promise<MutationResult>;
  uninstall: (id: string, version?: string, detailId?: string) => Promise<UninstallResult>;
  /** Batch uninstall: disable an enabled package first, then uninstall, one by one. */
  uninstallMany: (ids: string[]) => Promise<SystemPluginBatchResult[]>;
  reload: (id: string, version?: string) => Promise<MutationResult>;
  setEnabled: (id: string, enable: boolean, version?: string) => Promise<MutationResult>;
  /** Batch enable/disable, skipping packages already in the requested state. */
  setEnabledMany: (ids: string[], enable: boolean) => Promise<SystemPluginBatchResult[]>;
  refreshAfterConflict: (ids: string[]) => Promise<void>;
  clearError: () => void;
}

function uniqueById<T extends { id: string }>(items: T[]): T[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (seen.has(item.id)) return false;
    seen.add(item.id);
    return true;
  });
}

function mergeSystemPages(
  existing: SystemPluginSummary[],
  fresh: SystemPluginSummary[],
): SystemPluginSummary[] {
  return uniqueById([...existing, ...fresh]);
}

function systemMetaFromResponse(
  response: SystemPluginSummary[],
): SystemPluginListMeta {
  const page = response as unknown as Partial<SystemPluginListMeta>;
  return {
    total: typeof page.total === 'number' ? page.total : response.length,
    page: typeof page.page === 'number' ? page.page : 1,
    pageSize: typeof page.pageSize === 'number' ? page.pageSize : response.length,
    hasMore: page.hasMore === true,
    degraded: page.degraded === true,
    truncated: page.truncated === true,
    categories: Array.isArray(page.categories) ? page.categories : [],
  };
}

function messageOf(error: unknown): string {
  return error instanceof Error && error.message ? error.message : String(error);
}

function errorCodeOf(error: unknown): string | undefined {
  if (!error || typeof error !== 'object' || !('code' in error)) return undefined;
  const code = (error as { code?: unknown }).code;
  return typeof code === 'string' ? code : undefined;
}

export const useSystemPluginStore = create<SystemPluginState>((set, get) => {
  const setBusy = (id: string, busy: boolean) =>
    set((state) => ({ busyIds: { ...state.busyIds, [id]: busy } }));

  const refresh = async () => {
    // Keep the pages the user already appended: a non-silent reload of page N
    // would replace the whole catalogue with that single page.
    await Promise.all([
      get().loadCatalog({ silent: true, reuseParams: true }),
      get().loadMine({ silent: true, reuseParams: true }),
    ]);
  };

  const isListed = (id: string) =>
    [...get().catalog, ...get().mine].some((item) => item.id === id);

  const syncDetail = async (id: string) => {
    if (!get().detailCache[id]) return;
    if (isListed(id)) {
      await get().loadDetail(id);
      return;
    }
    set((state) => {
      const detailCache = { ...state.detailCache };
      delete detailCache[id];
      return { detailCache };
    });
  };

  let pendingLoads = 0;
  const listRequestSeq: Record<'catalog' | 'mine', number> = { catalog: 0, mine: 0 };

  const load = async (scope: 'catalog' | 'mine', options?: SystemPluginLoadOptions): Promise<ListLoadResult> => {
    const silent = options?.silent ?? false;
    const seq = ++listRequestSeq[scope];
    const requestScope = catalogScope();
    const append = options?.append === true;
    const meta = get().listMeta[scope];
    const reuse = options?.reuseParams === true || append;
    const baseParams = options?.params
      ?? (reuse ? get().listParams[scope] ?? {} : {});
    // Non-market consumers keep the legacy full list by omitting paging; reusing
    // an empty bucket must not silently switch it to page 1.
    const paged = options?.params !== undefined
      || append
      || (options?.reuseParams === true && Object.keys(baseParams).length > 0);
    const requestParams: CatalogListParams = {
      ...baseParams,
      filter: baseParams.filter ?? (scope === 'mine' ? 'mine' : 'plaza'),
      ...(paged
        ? {
            page: append ? (meta.page || 1) + 1 : (baseParams.page ?? 1),
            page_size: baseParams.page_size ?? meta.pageSize ?? 20,
          }
        : {}),
    };
    if (!silent) {
      pendingLoads += 1;
      set((state) => ({
        loading: true,
        // A pending page 1 must not be raced by an append against the old window.
        ...(append ? {} : {
          listMeta: {
            ...state.listMeta,
            [scope]: { ...EMPTY_SYSTEM_PLUGIN_LIST_META },
          },
        }),
      }));
    }
    try {
      const result = await systemPluginApi.catalog(scope, options?.refresh === true, requestParams);
      if (requestScope !== catalogScope()) return { ok: true };
      const fresh = uniqueById(result);
      const packages = append
        ? mergeSystemPages(
            scope === 'catalog' ? get().catalog : get().mine,
            fresh,
          )
        : silent && requestParams.page && requestParams.page > 1
          ? replaceCatalogPage(
              scope === 'catalog' ? get().catalog : get().mine,
              fresh,
              requestParams.page,
              requestParams.page_size ?? meta.pageSize,
            )
          : fresh;
      if (result.cache) Object.assign(packages, { cache: result.cache });
      if (listRequestSeq[scope] === seq) {
        const nextMeta = systemMetaFromResponse(result);
        scheduleCatalogRefresh(
          `systemPluginStore.ts:${scope}`,
          result.cache,
          () => { void load(scope, { silent: true, reuseParams: true }); },
          () => listRequestSeq[scope] === seq,
        );
        set((state) => ({
          ...(scope === 'catalog' ? { catalog: packages } : { mine: packages }),
          listMeta: { ...state.listMeta, [scope]: nextMeta },
          listParams: paged
            ? { ...state.listParams, [scope]: requestParams }
            : state.listParams,
        }));
      }
      return { ok: true, packages };
    } catch (error) {
      if (requestScope !== catalogScope() || listRequestSeq[scope] !== seq) return { ok: true };
      if (!silent && !isTransientManagementError(error)) set({ error: messageOf(error), errorCode: null });
      return { ok: false };
    } finally {
      if (!silent) {
        pendingLoads -= 1;
        if (pendingLoads === 0) set({ loading: false });
      }
    }
  };

  // The toggle result is authoritative once the management call has resolved: the follow-up
  // catalog/detail reads can still be answered from a snapshot taken before it, or be rejected
  // while the client declarations swap, which left the switch showing the old state until a
  // manual reload. Keep the confirmed value on the item instead of relying on those reads.
  const applyEnabled = (id: string, enable: boolean) =>
    set((state) => {
      const patch = <T extends SystemPluginSummary>(item: T): T =>
        item.id === id || item.packageId === id ? { ...item, enabled: enable, active: enable } : item;
      const detail = state.detailCache[id];
      return {
        catalog: state.catalog.map(patch),
        mine: state.mine.map(patch),
        ...(detail ? { detailCache: { ...state.detailCache, [id]: patch(detail) } } : {}),
      };
    });

  const mutate = async <T extends { ok: true }>(
    id: string,
    action: () => Promise<T>,
    options?: MutationOptions,
  ): Promise<T | MutationFailure> => {
    setBusy(id, true);
    try {
      return await action();
    } catch (error) {
      const message = messageOf(error);
      const code = errorCodeOf(error);
      if (options?.reportError !== false) set({ error: message, errorCode: code ?? null });
      return { ok: false, error: message, code };
    } finally {
      setBusy(id, false);
    }
  };

  const mutateAndSync = (
    id: string,
    action: () => Promise<void | boolean>,
    options?: { tolerateTransient?: boolean; confirmed?: () => void } & MutationOptions,
  ): Promise<MutationResult> =>
    mutate(id, async () => {
      let handled = false;
      try {
        // A pending toggle changed no installed state. Release the switch now;
        // the dialog refreshes the affected packages after the actual decision.
        if ((await action()) === false) return { ok: true, pendingConflict: true };
        handled = true;
      } catch (error) {
        // Only the toggle can fall back to the state below: its result is re-read and no
        // destructive UI action depends on it. Install/uninstall/reload must report failures,
        // otherwise a denied call would close the detail page as if the package was removed.
        if (!options?.tolerateTransient || !isTransientManagementError(error)) throw error;
        await waitForClientContext();
      }
      if (handled) options?.confirmed?.();
      await refresh();
      await syncDetail(id);
      if (handled) options?.confirmed?.();
      return { ok: true };
    }, options);

  return {
    catalog: [],
    mine: [],
    detailCache: {},
    busyIds: {},
    installingIds: {},
    loading: false,
    error: null,
    errorCode: null,
    listMeta: {
      catalog: EMPTY_SYSTEM_PLUGIN_LIST_META,
      mine: EMPTY_SYSTEM_PLUGIN_LIST_META,
    },
    listParams: { catalog: {}, mine: {} },

    clearError: () => set({ error: null, errorCode: null }),

    loadCatalog: async (options) => (await load('catalog', options)).ok,

    loadMine: async (options) => (await load('mine', options)).ok,

    refreshAfterConflict: async (ids) => {
      const affected = new Set(ids);
      const { catalog, mine, listParams } = get();
      const options = { silent: true, reuseParams: true };
      await Promise.all([
        (catalog.length || Object.keys(listParams.catalog).length) && get().loadCatalog(options),
        (mine.length || Object.keys(listParams.mine).length) && get().loadMine(options),
      ]);
      const cached = Object.entries(get().detailCache).filter(([key, detail]) =>
        affected.has(key) || affected.has(detail.id) || affected.has(detail.packageId ?? ''));
      await Promise.all(cached.map(([key]) => syncDetail(key)));
    },

    loadDetail: async (id, version, cacheId = id) => {
      try {
        const detail = await systemPluginApi.show(id, version);
        if (!detail) return false;
        const next = resolveDetailPreview(detail);
        set((state) => ({ detailCache: { ...state.detailCache, [id]: next, [cacheId]: next } }));
        return true;
      } catch (error) {
        if (!isTransientManagementError(error)) set({ error: messageOf(error), errorCode: null });
        return false;
      }
    },

    install: async (id, version, options) => {
      set((state) => ({ installingIds: { ...state.installingIds, [id]: true } }));
      try {
        return await mutateAndSync(id, () => systemPluginApi.install(id, version), options);
      } finally {
        set((state) => {
          const installingIds = { ...state.installingIds };
          delete installingIds[id];
          return { installingIds };
        });
      }
    },
    importPath: async (path) => {
      set({ loading: true });
      try {
        await systemPluginApi.importPath(path);
        await refresh();
        return { ok: true };
      } catch (error) {
        return { ok: false, error: messageOf(error), code: errorCodeOf(error) };
      } finally {
        set({ loading: false });
      }
    },
    uninstall: (id, version, detailId = id) =>
      mutate<UninstallSuccess>(id, async () => {
        await systemPluginApi.uninstall(id, version);
        void load('catalog', { silent: true, reuseParams: true });
        const mine = await load('mine', { reuseParams: true });
        // The marketplace can keep listing Hub and preset packages after uninstall.
        const installed = mine.ok ? mine.packages?.some((item) => item.id === id || item.packageId === id) : undefined;
        if (version && installed && (await get().loadDetail(id, undefined, detailId))) {
          return { ok: true, detail: 'updated' };
        }
        set((state) => {
          const detailCache = { ...state.detailCache };
          for (const [key, detail] of Object.entries(detailCache)) {
            if (key === id || key === detailId || detail.packageId === id) delete detailCache[key];
          }
          return { detailCache };
        });
        return { ok: true, detail: !version || installed === false ? 'removed' : 'unavailable' };
      }),
    reload: (id, version) => mutateAndSync(id, () => systemPluginApi.reload(id, version)),
    uninstallMany: async (ids) => {
      const unique = Array.from(new Set(ids.filter(Boolean)));
      for (const id of unique) setBusy(id, true);
      try {
        const raw = await systemPluginApi.uninstallMany(unique);
        const byId = new Map(raw.map((item) => [item.package_id, item]));
        const results: SystemPluginBatchResult[] = unique.map((id) => {
          const item = byId.get(id);
          if (!item) return { id, ok: false, error: 'INVALID_MANAGEMENT_RESPONSE' };
          return {
            id,
            ok: item.ok !== false,
            ...(item.code ? { code: item.code } : {}),
            ...(item.error ? { error: item.error } : {}),
          };
        });
        await refresh();
        const removed = new Set(results.filter((result) => result.ok).map((result) => result.id));
        if (removed.size) {
          set((state) => {
            const detailCache = { ...state.detailCache };
            for (const [key, detail] of Object.entries(detailCache)) {
              if (removed.has(key) || removed.has(detail.id) || (detail.packageId && removed.has(detail.packageId))) {
                delete detailCache[key];
              }
            }
            return { detailCache };
          });
        }
        const failed = results.find((result) => !result.ok);
        if (failed) set({ error: failed.error ?? null, errorCode: failed.code ?? null });
        return results;
      } catch (error) {
        const failed = { id: '', ok: false, error: messageOf(error), code: errorCodeOf(error) };
        set({ error: failed.error, errorCode: failed.code ?? null });
        return unique.map((id) => ({ ...failed, id }));
      } finally {
        for (const id of unique) setBusy(id, false);
      }
    },
    setEnabledMany: async (ids, enable) => {
      const unique = Array.from(new Set(ids.filter(Boolean)));
      for (const id of unique) setBusy(id, true);
      try {
        const raw = await systemPluginApi.setEnabledMany(unique, enable);
        const byId = new Map(raw.map((item) => [item.package_id, item]));
        const results: SystemPluginBatchResult[] = unique.map((id) => {
          const item = byId.get(id);
          if (!item) return { id, ok: false, error: 'INVALID_MANAGEMENT_RESPONSE' };
          return {
            id,
            ok: item.ok !== false && item.pending_conflict !== true,
            skipped: item.skipped === true,
            ...(item.pending_conflict ? { pendingConflict: true } : {}),
            ...(item.code ? { code: item.code } : {}),
            ...(item.error ? { error: item.error } : {}),
          };
        });
        const confirmed = results.filter((result) => result.ok && !result.skipped);
        for (const result of confirmed) applyEnabled(result.id, enable);
        await refresh();
        // Re-apply after refresh so a stale snapshot cannot regress confirmed toggles.
        for (const result of confirmed) applyEnabled(result.id, enable);
        const failed = results.find((result) => !result.ok);
        if (failed) set({ error: failed.error ?? null, errorCode: failed.code ?? null });
        return results;
      } catch (error) {
        const failed = { id: '', ok: false, error: messageOf(error), code: errorCodeOf(error) };
        set({ error: failed.error, errorCode: failed.code ?? null });
        return unique.map((id) => ({ ...failed, id }));
      } finally {
        for (const id of unique) setBusy(id, false);
      }
    },
    setEnabled: (id, enable, version) =>
      mutateAndSync(id, () => systemPluginApi.setEnabled(id, enable, version), {
        tolerateTransient: true,
        confirmed: () => applyEnabled(id, enable),
      }),
  };
});
