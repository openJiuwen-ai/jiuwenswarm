import { isRecord, validDeclaredInstanceKey } from '../webui/protocol/utils';
import type { WebUISlotScope } from '../webui/catalog/types';
import { readSettingsCatalog, type Declaration as SettingsDeclaration } from '../settings/registry/pluginSettingsCatalog';
import { deploymentPathPattern, identityPattern, validPackagePath, versionPattern } from './packagePaths';
import type {
  ConversationSourceRef, EntryWindowControl, LocalizedText, NativeServiceDeclaration, SourceAppearance,
} from './extensionSdkTypes';

export const WEBUI_STARTUP_ID = 'workswarm-webui-startup';
export const WEBUI_PUBLISH_PREFIX = '/webui/releases/';
const indexPattern = /^(.*)\/webui\/releases\/([a-f0-9]{64})\/index\.json$/;
const activationPattern = /^(?:[a-f0-9]{32}|[a-f0-9]{64})$/;
export { validPackagePath } from './packagePaths';

export interface EntryRef {
  packageId: string;
  id: string;
  version?: string;
  activation?: string;
}

export interface WebUIBrand {
  title: LocalizedText;
  logo: string;
  splash: string;
  splashLabel: LocalizedText;
  splashLayout?: 'viewport';
  appIcon?: Partial<Record<'windows' | 'macos' | 'linux', string>>;
  sourceAppearance?: readonly (SourceAppearance & { source: ConversationSourceRef })[];
}

export interface WebUIStartup {
  schemaVersion: 1;
  indexUrl: string | null;
  deploymentPath?: string;
  requiredEntry?: EntryRef;
  entryWindows?: Readonly<Record<string, EntryWindowProfile>>;
  brand?: WebUIBrand;
}

interface EntryWindowProfile {
  width: number;
  height: number;
  minWidth: number;
  minHeight: number;
  frame: boolean;
  controls: readonly EntryWindowControl[];
}

export interface ViewDeclaration {
  id: string;
  slot: string;
  scope: WebUISlotScope;
  instanceKey?: string;
  splash?: { skippable: boolean; maxDurationMs: number };
  order: number;
}

export interface InstalledWebUIExtension {
  id: string;
  version: string;
  activation: string;
  deploymentPath: string;
  entryUrl: string;
  resources: readonly string[];
  dependencies: readonly { id: string; version: string }[];
  entryGate?: string;
  nativeServices?: Readonly<Record<string, NativeServiceDeclaration>>;
  views: readonly ViewDeclaration[];
  settings?: readonly SettingsDeclaration[];
}

export const standardStartup: WebUIStartup = Object.freeze({ schemaVersion: 1, indexUrl: null });

function validNativeServices(value: unknown): value is Record<string, NativeServiceDeclaration> {
  const port = (value: unknown) => typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 65535;
  const http = (target: unknown) => isRecord(target) && Object.keys(target).every((k) => ['transport', 'port', 'routes'].includes(k))
    && ['http', 'https'].includes(target.transport as string) && port(target.port)
    && Array.isArray(target.routes) && target.routes.length > 0;
  return isRecord(value) && Object.keys(value).length <= 16 && Object.entries(value).every(([id, rule]) => {
    if (!entryId(id) || !isRecord(rule)
      || !Object.keys(rule).every((key) => ['transport', 'port', 'http', 'requestBindings', 'errorMappings'].includes(key))) return false;
    if (id === 'local' && (rule.transport !== 'local' || 'http' in rule || 'port' in rule)) return false;
    if (id !== 'local' && (rule.transport === undefined
      ? !rule.http || 'port' in rule : !['ws', 'wss'].includes(rule.transport as string))) return false;
    if ((rule.port !== undefined && !port(rule.port)) || (rule.http !== undefined && !http(rule.http))
      || (rule.requestBindings !== undefined && !Array.isArray(rule.requestBindings))) return false;
    if (rule.errorMappings === undefined) return true;
    if (!Array.isArray(rule.errorMappings)) return false;
    const seen = new Set<string>();
    return rule.errorMappings.every((mapping: unknown) => {
      if (!isRecord(mapping) || Object.keys(mapping).length !== 3 || !entryId(mapping.to)) return false;
      const { source, code } = mapping;
      if (source === 'http.status' ? !rule.http : !rule.transport) return false;
      let valid: boolean;
      switch (source) {
        case 'http.status': valid = Number.isInteger(code) && typeof code === 'number' && code >= 400 && code <= 599; break;
        case 'ws.handshake': valid = Number.isInteger(code) && typeof code === 'number' && code >= 100 && code <= 599 && code !== 101; break;
        case 'ws.close':
          valid = typeof code === 'number' && Number.isInteger(code) && (code === 1002 || code === 1003
            || code >= 1007 && code <= 1014 || code >= 3000 && code <= 4999);
          break;
        case 'ws.event':
        case 'ws.response': valid = typeof code === 'string' && code.length > 0; break;
        default: return false;
      }
      const key = JSON.stringify([source, code]);
      if (!valid || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  });
}

function releasePath(indexUrl: string) {
  const match = indexPattern.exec(indexUrl);
  if (!match || !deploymentPathPattern.test(match[1])) throw new Error('Invalid WebUI release path');
  return { prefix: match[1], revision: match[2] };
}

export function webUIDeploymentPath(startup: WebUIStartup | null | undefined): string {
  return startup?.indexUrl ? releasePath(startup.indexUrl).prefix : startup?.deploymentPath ?? '';
}

export function entryId(value: unknown): value is string {
  return typeof value === 'string' && identityPattern.test(value);
}

export function entryWindowRole(value: unknown): value is string {
  return entryId(value) && value !== 'workspace';
}

export function validLocalizedText(value: unknown): value is LocalizedText {
  return isRecord(value) && ['zh', 'en'].every((key) => typeof value[key] === 'string'
    && (value[key] as string).trim().length > 0 && (value[key] as string).length <= 200);
}

export function packageResourceUrl(indexUrl: string, pkg: Pick<InstalledWebUIExtension, 'id' | 'version' | 'resources'>, path: string): string {
  if (!validPackagePath(path) || !pkg.resources.includes(path)) throw new Error('WebUI extension asset is not published');
  return indexUrl.replace(/index\.json$/, `packages/${pkg.id}/${encodeURIComponent(pkg.version)}/${path}`);
}

function validPublishedUrl(value: unknown, indexUrl: string): value is string {
  return typeof value === 'string' && value.startsWith(indexUrl.replace(/index\.json$/, 'packages/'))
    && !/[?#\\]|(?:^|\/)\.{1,2}(?:\/|$)|%(?!2B)/i.test(value);
}

function referencedBrand(value: unknown, indexUrl: string): value is WebUIBrand {
  if (!isRecord(value) || !validLocalizedText(value.title) || !validLocalizedText(value.splashLabel)
    || !validPublishedUrl(value.logo, indexUrl) || !validPublishedUrl(value.splash, indexUrl)) return false;
  if (value.appIcon !== undefined && (!isRecord(value.appIcon) || !Object.entries(value.appIcon)
    .every(([key, url]) => ['windows', 'macos', 'linux'].includes(key) && validPublishedUrl(url, indexUrl)))) return false;
  if (value.splashLayout !== undefined && (value.splashLayout !== 'viewport' || !value.splash.endsWith('.svg'))) return false;
  return value.sourceAppearance === undefined || Array.isArray(value.sourceAppearance) && value.sourceAppearance.every((item) =>
    isRecord(item) && isRecord(item.source) && entryId(item.source.packageId) && entryId(item.source.sourceId)
    && validPublishedUrl(item.icon, indexUrl) && validLocalizedText(item.label));
}

export function readWebUIStartup(doc: Document): WebUIStartup | null {
  const embedded = doc.getElementById(WEBUI_STARTUP_ID);
  // Vite serves the source HTML. The splash gate or the first configured page discovers the publication.
  if (!embedded) return doc.location?.protocol === 'file:' ? standardStartup : null;
  const value: unknown = JSON.parse(embedded.textContent ?? '');
  // The Web server embeds {} until a publication is available for this launch.
  return isRecord(value) && Object.keys(value).length === 0 ? null : parseWebUIStartup(value);
}

// The desktop HTTP server can accept requests before the current launch commits its publication.
const publicationRetryDelays = [500, 1000, 2000, 4000];

export async function readCurrentWebUIStartup(
  deploymentPath: string, signal: AbortSignal, mode: 'workspace' | 'splash' = 'workspace',
): Promise<WebUIStartup> {
  const splash = mode === 'splash';
  const headers = splash ? undefined : { Prefer: 'wait=15' };
  let failedAttempts = 0;
  for (;;) {
    signal.throwIfAborted();
    const response = await fetch(`${deploymentPath}/webui/current.json`, {
      cache: 'no-store', redirect: 'error', signal, headers,
    });
    // The Web process returns 204 when its wait ends before a release is committed.
    if (!splash && response.status === 204) continue;
    if (response.ok) {
      const startup = parseWebUIStartup(await response.json());
      if (webUIDeploymentPath(startup) !== deploymentPath) throw new Error('Unexpected WebUI deployment');
      // No pointer exists yet. A committed empty release has a real index with zero packages.
      if (startup.indexUrl || !splash) return startup;
    } else if (response.status !== 503 || (!splash && failedAttempts >= publicationRetryDelays.length)) {
      throw new Error(`Current WebUI release unavailable (${response.status})`);
    }
    signal.throwIfAborted();
    // The splash controller owns the deadline for a pending launch, independently of config.get.
    const delay = splash ? publicationRetryDelays[0] : publicationRetryDelays[failedAttempts++];
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => {
        signal.removeEventListener('abort', abort);
        resolve();
      }, delay);
      const abort = () => {
        clearTimeout(timer);
        reject(signal.reason);
      };
      signal.addEventListener('abort', abort, { once: true });
    });
  }
}

function parseWebUIStartup(value: unknown): WebUIStartup {
  if (!isRecord(value) || value.schemaVersion !== 1
    || (value.indexUrl !== null && typeof value.indexUrl !== 'string')
    || (value.deploymentPath !== undefined && (typeof value.deploymentPath !== 'string'
      || !deploymentPathPattern.test(value.deploymentPath)))) {
    throw new Error('Invalid WebUI startup descriptor');
  }
  if (typeof value.indexUrl === 'string' && typeof value.deploymentPath === 'string'
    && releasePath(value.indexUrl).prefix !== value.deploymentPath) throw new Error('Invalid WebUI deployment path');
  if (typeof value.indexUrl === 'string') releasePath(value.indexUrl);
  if (value.requiredEntry !== undefined && (value.indexUrl === null || !isRecord(value.requiredEntry)
    || !entryId(value.requiredEntry.packageId) || !entryId(value.requiredEntry.id)
    || (value.requiredEntry.version !== undefined && (typeof value.requiredEntry.version !== 'string'
      || !versionPattern.test(value.requiredEntry.version)))
    || (value.requiredEntry.activation !== undefined && (typeof value.requiredEntry.activation !== 'string'
      || !activationPattern.test(value.requiredEntry.activation))))) {
    throw new Error('Invalid required WebUI entry');
  }
  if (value.entryWindows !== undefined && (!value.requiredEntry || !validEntryWindows(value.entryWindows))) {
    throw new Error('Invalid WebUI entry window declaration');
  }
  if (value.brand !== undefined && (typeof value.indexUrl !== 'string' || !referencedBrand(value.brand, value.indexUrl))) {
    throw new Error('Invalid WebUI brand descriptor');
  }
  return value as unknown as WebUIStartup;
}

function validEntryWindows(value: unknown): value is NonNullable<WebUIStartup['entryWindows']> {
  if (!isRecord(value)) return false;
  const profiles = Object.entries(value);
  if (!profiles.length) return false;
  const sizes = ['width', 'height', 'minWidth', 'minHeight'] as const;
  const actions = ['close', 'quit', 'minimize', 'toggleMaximize', 'toggleFullscreen'];
  return profiles.every(([role, profile]) => {
    if (!entryWindowRole(role) || !isRecord(profile) || Object.keys(profile).length !== sizes.length + 2) {
      return false;
    }
    if (!sizes.every((field) => {
      const size = profile[field];
      return Object.hasOwn(profile, field) && typeof size === 'number' && Number.isInteger(size) && size >= 320 && size <= 4096;
    })
      || (profile.minWidth as number) > (profile.width as number) || (profile.minHeight as number) > (profile.height as number)) {
      return false;
    }
    return Object.hasOwn(profile, 'frame') && typeof profile.frame === 'boolean'
      && Object.hasOwn(profile, 'controls') && Array.isArray(profile.controls)
      && profile.controls.every((action) => actions.includes(action)) && new Set(profile.controls).size === profile.controls.length;
  });
}

function matchesEntryWindows(value: unknown, expected: WebUIStartup['entryWindows']): boolean {
  if (!expected) return value === undefined;
  if (!validEntryWindows(value) || Object.keys(value).length !== Object.keys(expected).length) return false;
  return Object.entries(expected).every(([role, profile]) => {
    if (!Object.hasOwn(value, role)) return false;
    const candidate = value[role];
    if (!(['width', 'height', 'minWidth', 'minHeight'] as const).every((field) => candidate[field] === profile[field])) {
      return false;
    }
    return candidate.frame === profile.frame && candidate.controls.length === profile.controls.length
      && candidate.controls.every((action) => profile.controls.includes(action));
  });
}

function readExtension(value: unknown, indexUrl: string): InstalledWebUIExtension {
  if (!isRecord(value) || value.domain !== 'webui' || !entryId(value.id)
    || typeof value.version !== 'string' || !versionPattern.test(value.version)
    || (value.activation !== undefined && (typeof value.activation !== 'string' || !activationPattern.test(value.activation)))
    || typeof value.entry !== 'string' || !/\.(mjs|js)$/.test(value.entry)
    || !Array.isArray(value.resources) || !value.resources.every(validPackagePath)
    || new Set(value.resources).size !== value.resources.length
    || !Array.isArray(value.dependencies) || !value.dependencies.every((dep) => isRecord(dep) && entryId(dep.id)
      && typeof dep.version === 'string' && versionPattern.test(dep.version))
    || (value.entryGate !== undefined && !entryId(value.entryGate))
    || (value.nativeServices !== undefined && (!value.entryGate || !validNativeServices(value.nativeServices)))
    || !Array.isArray(value.views) || !value.views.every((view) => isRecord(view) && entryId(view.id) && entryId(view.slot)
      && ['draft', 'session', 'application'].includes(view.scope as string)
      && (view.instanceKey === undefined || validDeclaredInstanceKey(view.instanceKey))
      && (view.splash === undefined || (view.slot === 'application.splash' && isRecord(view.splash)
        && typeof view.splash.skippable === 'boolean' && Number.isSafeInteger(view.splash.maxDurationMs)
        && (view.splash.maxDurationMs as number) >= 1000 && (view.splash.maxDurationMs as number) <= 60000))
      && typeof view.order === 'number' && Number.isSafeInteger(view.order))
    || new Set(value.views.map((view) => view.id)).size !== value.views.length) {
    throw new Error('Invalid WebUI release package descriptor');
  }
  const extension = value as unknown as InstalledWebUIExtension;
  if (value.settings !== undefined && (!Array.isArray(value.settings) || !value.settings.every(isRecord))) {
    throw new Error('Invalid WebUI settings declarations');
  }
  const settings = (value.settings === undefined ? [] : readSettingsCatalog({
    revision: 'publication', errors: {}, items: value.settings.map((item) => ({ ...item, package_id: extension.id })),
  }).items).map((item) => Object.freeze(item));
  const views = [...extension.views];
  for (const item of settings) {
    if (item.kind !== 'item') continue;
    views.push({ id: item.id, scope: item.scope!, slot: 'application.settings', instanceKey: item.instance_key, order: 0 });
  }
  const ids = [...extension.views, ...settings].map((item) => item.id);
  if (new Set(ids).size !== ids.length) throw new Error('Duplicate WebUI contribution id');
  const targets = views.map((view) => JSON.stringify([view.slot, view.scope, view.instanceKey ?? view.id]));
  if (new Set(targets).size !== targets.length) throw new Error('Duplicate WebUI render target');
  const { revision, prefix } = releasePath(indexUrl);
  return Object.freeze({
    id: extension.id,
    version: extension.version,
    activation: extension.activation ?? revision,
    deploymentPath: prefix,
    entryUrl: packageResourceUrl(indexUrl, extension, value.entry),
    resources: Object.freeze([...extension.resources]),
    dependencies: Object.freeze(extension.dependencies.map((dependency) => Object.freeze(dependency))),
    entryGate: extension.entryGate,
    nativeServices: extension.nativeServices && Object.freeze(extension.nativeServices),
    views: Object.freeze(views.map((view) => Object.freeze(view))),
    settings: Object.freeze(settings),
  });
}

export async function readInstalledExtensions(startup: WebUIStartup, signal: AbortSignal): Promise<InstalledWebUIExtension[]> {
  if (!startup.indexUrl) return [];
  const { indexUrl } = startup;
  releasePath(indexUrl);
  const response = await fetch(indexUrl, { redirect: 'error', signal });
  if (!response.ok) throw new Error(`WebUI release unavailable (${response.status})`);
  const value: unknown = await response.json();
  if (!isRecord(value) || value.schemaVersion !== 1 || !Array.isArray(value.packages)) {
    throw new Error('Invalid WebUI release index');
  }
  if (!matchesEntryWindows(value.entryWindows, startup.entryWindows)) {
    throw new Error('WebUI entry window declaration differs from its publication');
  }
  const packages = value.packages.map((pkg) => readExtension(pkg, indexUrl));
  if (new Set(packages.map((pkg) => pkg.id)).size !== packages.length) {
    throw new Error('WebUI release contains multiple active versions of a package');
  }
  return packages;
}
