/**
 * 插件设置目录（webui.settings.catalog）的应用级缓存。
 *
 * 设置页随导航卸载、重建；目录若只放在页面自己的状态里，每次回到设置页都要等一次请求，
 * 插件菜单才会出现（#7257）。这里按 WebUI 运行时保存最近一次有效目录：运行时由 WebUIAppRoot
 * 为整个页面创建一次，缓存随页面一起消失，不写入 localStorage。
 *
 * - 回到设置页时先用缓存，再在后台刷新；revision 不变时保持同一个对象，菜单不重挂载。
 * - invalidate() 让在途请求作废（连接断开、插件安装、启停或卸载）：晚到的旧响应不会写回，已显示的菜单保留。
 *   目录与登录账号无关：AgentServer 与 Gateway 都按本机已启用的包生成，登录、退出或切换账号不清空。
 * - 可恢复失败按退避静默重试；退避等待期间再次进入设置或窗口聚焦，立即重试，不必等满计时器。
 * - 快照同时记录最近一次有效请求是否失败：不论失败来自哪一次刷新，设置页都从这里读取并提示
 *   （S_18：失败明确提示，不把失败当作空目录）。普通失败保留已有目录；需要登录的失败（Gateway 的
 *   登录门槛拒绝了未登录的连接）说明当前连接已看不到目录，一并清空。合法的空目录照常生效。
 */

import type { SettingsLocation } from './pluginLocations';
import { WEBUI_ICON_NAMES } from '../../webui/icons/names';
import { componentCatalog } from '../../webui/catalog/componentCatalog';
import { validDeclaredInstanceKey } from '../../webui/protocol/utils';

export type Translation = { zh: string; en: string };
export type Declaration = {
  package_id: string;
  id: string;
  kind: 'menu' | 'section' | 'item';
  location: SettingsLocation;
  title?: Translation;
  description?: Translation;
  icon?: string;
  scope?: 'session' | 'application';
  instance_key?: string;
  presentation?: 'row' | 'content';
};
export type Catalog = { revision: string; items: Declaration[]; errors: Record<string, string> };

// Listeners for "a system plugin was installed, imported, enabled, disabled, reloaded or uninstalled here".
// The management actions and the settings catalog live in the same bundle, so no window event is needed.
const packageChangeListeners = new Set<() => void>();

/** Tell the page that its plugin settings may have changed; the catalog warmup reloads it. */
export function notifyPluginPackagesChanged(): void {
  for (const listener of packageChangeListeners) listener();
}

/** Subscribe to notifyPluginPackagesChanged(); returns the unsubscribe function. */
export function onPluginPackagesChanged(listener: () => void): () => void {
  packageChangeListeners.add(listener);
  return () => {
    packageChangeListeners.delete(listener);
  };
}
export type CatalogFetch = () => Promise<unknown>;
/** updated：写入了新目录；unchanged：revision 未变；stale：期间被作废；failed：请求失败。 */
export type CatalogRefreshResult = 'updated' | 'unchanged' | 'stale' | 'failed';
/** catalog：最近一次有效目录，本页还没取得过或已被需要登录的失败清空时为 null；failed：最近一次有效请求失败了。 */
export type CatalogSnapshot = {
  readonly catalog: Catalog | null;
  readonly failed: boolean;
  /** A previous failure is being rechecked; it is not the outcome of the new request. */
  readonly retrying: boolean;
};
export const EMPTY_CATALOG_SNAPSHOT: CatalogSnapshot = Object.freeze({ catalog: null, failed: false, retrying: false });

/** 存档还原重启后的静默重试间隔：期间不提示“无法加载插件设置”。 */
const SETTINGS_RETRY_DELAYS = [1000, 3000, 6000, 12000, 24000];

/** 只有后端重启窗口内的可恢复失败才值得重试；权限、声明非法等永久错误应立即提示。 */
const RETRYABLE_SETTINGS_CODES = new Set([
  'CONTEXT_CHANGED',
  'WS_NOT_READY',
  'WS_CLOSED',
  'REQUEST_TIMEOUT',
  'REQUEST_ABORTED',
  'AGENT_SERVER_TIMEOUT',
  'SERVICE_UNAVAILABLE',
]);

export function isRetryableSettingsError(error: unknown): boolean {
  const code = (error as { code?: unknown } | null)?.code;
  return typeof code === 'string' && RETRYABLE_SETTINGS_CODES.has(code);
}

/** 与 App 的判定一致：服务端要求先登录，当前连接已看不到目录，此前取得的目录不再展示。 */
function isAuthRequiredSettingsError(error: unknown): boolean {
  const value = error as { code?: unknown; status?: unknown; payload?: { code?: unknown; status?: unknown } } | null;
  if (!value || typeof value !== 'object') return false;
  if (value.code === 'AUTH_REQUIRED' || value.code === 'UNAUTHORIZED' || value.status === 401) return true;
  return value.payload?.code === 'AUTH_REQUIRED' || value.payload?.status === 401;
}

function isText(value: unknown): value is Translation {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const text = value as Record<string, unknown>;
  return (
    Object.keys(text).length === 2 && ['zh', 'en'].every((key) => typeof text[key] === 'string' && !!text[key].trim())
  );
}

export function readSettingsCatalog(value: unknown): Catalog {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Invalid settings catalog');
  const raw = value as Catalog;
  if (
    typeof raw.revision !== 'string' ||
    !raw.revision ||
    !Array.isArray(raw.items) ||
    raw.items.length > 512 ||
    !raw.errors ||
    typeof raw.errors !== 'object' ||
    Array.isArray(raw.errors) ||
    Object.values(raw.errors).some((error) => typeof error !== 'string')
  ) {
    throw new Error('Invalid settings catalog');
  }
  const seen = new Set<string>();
  const targets = new Set<string>();
  for (const item of raw.items) {
    if (
      !item ||
      typeof item !== 'object' ||
      !['menu', 'section', 'item'].includes(item.kind) ||
      typeof item.package_id !== 'string' ||
      !item.package_id.trim() ||
      typeof item.id !== 'string' ||
      !item.id.trim() ||
      (item.title !== undefined && !isText(item.title)) ||
      (item.kind !== 'item' && !isText(item.title)) ||
      (item.description !== undefined && (!item.title || !isText(item.description)))
    )
      throw new Error('Invalid settings declaration');
    if (
      item.kind === 'item' &&
      (!item.scope || !componentCatalog.getSlot('application.settings')?.scopes.includes(item.scope) ||
        !validDeclaredInstanceKey(item.instance_key) ||
        !['row', 'content'].includes(item.presentation ?? '') ||
        (item.presentation === 'row') !== (item.title !== undefined))
    )
      throw new Error('Invalid settings item target');
    if (
      item.kind !== 'item' &&
      (item.scope !== undefined || item.instance_key !== undefined || item.presentation !== undefined)
    )
      throw new Error('Invalid settings group target');
    if (item.kind === 'item') {
      const target = JSON.stringify([item.package_id, item.scope, item.instance_key]);
      if (targets.has(target)) throw new Error('Duplicate settings render target');
      targets.add(target);
    }
    const location = item.location;
    const parent = item.kind === 'menu' ? [] : item.kind === 'section' ? ['menu'] : ['menu', 'section'];
    if (
      !location ||
      typeof location !== 'object' ||
      Array.isArray(location) ||
      parent.some((key) => typeof location[key as keyof SettingsLocation] !== 'string') ||
      Object.keys(location).some((key) => ![...parent, 'before', 'after'].includes(key)) ||
      (location.before !== undefined && location.after !== undefined) ||
      Object.values(location).some((entry) => typeof entry !== 'string' || !entry.trim())
    )
      throw new Error('Invalid settings location');
    if (item.kind === 'menu' && !WEBUI_ICON_NAMES.includes(item.icon as (typeof WEBUI_ICON_NAMES)[number]))
      throw new Error('Invalid settings icon');
    const identity = JSON.stringify([item.package_id, item.id]);
    if (seen.has(identity)) throw new Error('Duplicate settings declaration');
    seen.add(identity);
  }
  // Package order is canonical; declaration order within a package remains significant.
  return {
    revision: raw.revision,
    items: raw.items
      .map((item, index) => ({ item, index }))
      .sort((a, b) =>
        a.item.package_id < b.item.package_id ? -1 : a.item.package_id > b.item.package_id ? 1 : a.index - b.index,
      )
      .map(({ item }) => item),
    errors: raw.errors,
  };
}

export interface PluginSettingsCatalogStore {
  /** 最近一次有效目录及其请求结果；同一状态返回同一对象。 */
  getSnapshot(): CatalogSnapshot;
  subscribe(listener: () => void): () => void;
  /**
   * 取一次目录；同一时段内的并发调用共用一个请求。若该请求正处于失败后的退避等待，立即重试并取消原定重试。
   * 结果同时写入快照并通知订阅方。
   */
  refresh(fetch: CatalogFetch): Promise<CatalogRefreshResult>;
  /** 作废在途请求，保留已显示的目录（连接断开、插件包变化）；调用方随后再 refresh。 */
  invalidate(): void;
}

function createStore(retryDelays: readonly number[]): PluginSettingsCatalogStore {
  let snapshot: CatalogSnapshot = EMPTY_CATALOG_SNAPSHOT;
  let generation = 0;
  let inflight: { generation: number; promise: Promise<CatalogRefreshResult> } | null = null;
  /** Ends the backoff wait of the current request early; null while no retry is pending. */
  let retryNow: (() => void) | null = null;
  const listeners = new Set<() => void>();

  function publish(catalog: Catalog | null, failed: boolean, retrying = false): void {
    if (snapshot.catalog === catalog && snapshot.failed === failed && snapshot.retrying === retrying) return;
    snapshot = catalog === null && !failed ? EMPTY_CATALOG_SNAPSHOT : Object.freeze({ catalog, failed, retrying });
    for (const listener of [...listeners]) listener();
  }

  async function load(fetch: CatalogFetch, started: number): Promise<CatalogRefreshResult> {
    for (let attempt = 0; ; attempt += 1) {
      try {
        const next = readSettingsCatalog(await fetch());
        if (started !== generation) return 'stale';
        if (snapshot.catalog?.revision === next.revision) {
          publish(snapshot.catalog, false);
          return 'unchanged';
        }
        publish(next, false);
        return 'updated';
      } catch (error) {
        if (started !== generation) return 'stale';
        const delay = isRetryableSettingsError(error) ? retryDelays[attempt] : undefined;
        if (delay === undefined) {
          publish(isAuthRequiredSettingsError(error) ? null : snapshot.catalog, true);
          return 'failed';
        }
        await new Promise<void>((resolve) => {
          const finish = () => {
            clearTimeout(timer);
            if (retryNow === finish) retryNow = null;
            resolve();
          };
          const timer = setTimeout(finish, delay);
          retryNow = finish;
        });
        if (started !== generation) return 'stale';
      }
    }
  }

  function voidInflight(): void {
    generation += 1;
    inflight = null;
    // A voided request waiting for its retry ends now instead of holding a timer.
    retryNow?.();
  }

  return {
    getSnapshot: () => snapshot,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    refresh(fetch) {
      if (inflight?.generation === generation) {
        // A request on the wire is shared; one only waiting for its retry goes again now (Settings reopened
        // or the window focused: the service may be back) and its scheduled retry is dropped.
        retryNow?.();
        return inflight.promise;
      }
      const started = generation;
      if (snapshot.failed) publish(snapshot.catalog, true, true);
      const promise = load(fetch, started);
      inflight = { generation: started, promise };
      void promise.finally(() => {
        if (inflight?.promise === promise) inflight = null;
      });
      return promise;
    },
    invalidate: voidInflight,
  };
}

const stores = new WeakMap<object, PluginSettingsCatalogStore>();

/**
 * 某个 WebUI 运行时的目录缓存。键是运行时对象本身：页面重新加载会得到新的运行时和空缓存，
 * 旧运行时的请求晚到也只会写进已无人读取的旧缓存。
 */
export function pluginSettingsCatalogStore(
  owner: object,
  options: { retryDelays?: readonly number[] } = {},
): PluginSettingsCatalogStore {
  let store = stores.get(owner);
  if (!store) {
    store = createStore(options.retryDelays ?? SETTINGS_RETRY_DELAYS);
    stores.set(owner, store);
  }
  return store;
}
