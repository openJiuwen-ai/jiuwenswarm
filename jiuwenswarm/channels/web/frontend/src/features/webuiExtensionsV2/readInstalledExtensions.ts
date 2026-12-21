import { isRecord, validDeclaredInstanceKey } from '../webui/protocol/utils';
import type { WebUISlotScope } from '../webui/catalog/types';
import { readSettingsCatalog, type Declaration as SettingsDeclaration } from '../settings/registry/pluginSettingsCatalog';
import { deploymentPathPattern, identityPattern, validPackagePath, versionPattern } from './packagePaths';
import type {
  LocalizedText,
} from './extensionSdkTypes';

export const WEBUI_STARTUP_ID = 'workswarm-webui-startup';
export const WEBUI_PUBLISH_PREFIX = '/webui/releases/';
const indexPattern = /^(.*)\/webui\/releases\/([a-f0-9]{64})\/index\.json$/;
const activationPattern = /^(?:[a-f0-9]{32}|[a-f0-9]{64})$/;
export { validPackagePath } from './packagePaths';



export interface WebUIStartup {
  schemaVersion: 1;
  indexUrl: string | null;
  builtin_conflicts?: { zh: string; en: string }[];
  deploymentPath?: string;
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
  readonly httpServices?: readonly string[];
  resources: readonly string[];
  dependencies: readonly { id: string; version: string }[];
  views: readonly ViewDeclaration[];
  settings?: readonly SettingsDeclaration[];
}

export const standardStartup: WebUIStartup = Object.freeze({ schemaVersion: 1, indexUrl: null });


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


export function validLocalizedText(value: unknown): value is LocalizedText {
  return isRecord(value) && ['zh', 'en'].every((key) => typeof value[key] === 'string'
    && (value[key] as string).trim().length > 0 && (value[key] as string).length <= 200);
}

export function packageResourceUrl(indexUrl: string, pkg: Pick<InstalledWebUIExtension, 'id' | 'version' | 'resources'>, path: string): string {
  if (!validPackagePath(path) || !pkg.resources.includes(path)) throw new Error('WebUI extension asset is not published');
  return indexUrl.replace(/index\.json$/, `packages/${pkg.id}/${encodeURIComponent(pkg.version)}/${path}`);
}


export function readWebUIStartup(doc: Document): WebUIStartup | null {
  const embedded = doc.getElementById(WEBUI_STARTUP_ID);
  // Vite serves the source HTML. The entry point requests the current publication before mounting.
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
    || (value.builtin_conflicts !== undefined && (!Array.isArray(value.builtin_conflicts)
      || value.builtin_conflicts.some(item => !isRecord(item) || typeof item.zh !== 'string' || typeof item.en !== 'string')))
    || (value.indexUrl !== null && typeof value.indexUrl !== 'string')
    || (value.deploymentPath !== undefined && (typeof value.deploymentPath !== 'string'
      || !deploymentPathPattern.test(value.deploymentPath)))) {
    throw new Error('Invalid WebUI startup descriptor');
  }
  if (typeof value.indexUrl === 'string' && typeof value.deploymentPath === 'string'
    && releasePath(value.indexUrl).prefix !== value.deploymentPath) throw new Error('Invalid WebUI deployment path');
  if (typeof value.indexUrl === 'string') releasePath(value.indexUrl);
  return value as unknown as WebUIStartup;
}


/** Only expose the names of HTTP services. The publisher owns routes and bindings. */
function httpServiceIds(services: unknown): readonly string[] {
  if (!isRecord(services)) throw new Error('Invalid WebUI services');
  const entries = Object.entries(services);
  if (!entries.length || entries.length > 16) throw new Error('Invalid WebUI services');
  const ids: string[] = [];
  for (const [id, service] of entries) {
    if (!entryId(id) || !isRecord(service)) throw new Error('Invalid WebUI service');
    if (!isRecord(service.http)) throw new Error('Invalid WebUI HTTP declaration');
    ids.push(id);
  }
  return Object.freeze(ids);
}

function readExtension(value: unknown, indexUrl: string): InstalledWebUIExtension {
  if (!isRecord(value) || value.domain !== 'webui' || !entryId(value.id)
    || typeof value.version !== 'string' || !versionPattern.test(value.version)
    || (value.activation !== undefined && (typeof value.activation !== 'string' || !activationPattern.test(value.activation)))
    || (value.services !== undefined && !value.activation)
    || typeof value.entry !== 'string' || !/\.(mjs|js)$/.test(value.entry)
    || !Array.isArray(value.resources) || !value.resources.every(validPackagePath)
    || new Set(value.resources).size !== value.resources.length
    || !Array.isArray(value.dependencies) || !value.dependencies.every((dep) => isRecord(dep) && entryId(dep.id)
      && typeof dep.version === 'string' && versionPattern.test(dep.version))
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
    ...(value.services !== undefined && { httpServices: httpServiceIds(value.services) }),
    entryUrl: packageResourceUrl(indexUrl, extension, value.entry),
    resources: Object.freeze([...extension.resources]),
    dependencies: Object.freeze(extension.dependencies.map((dependency) => Object.freeze(dependency))),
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
  const packages = value.packages.map((pkg) => readExtension(pkg, indexUrl));
  if (new Set(packages.map((pkg) => pkg.id)).size !== packages.length) {
    throw new Error('WebUI release contains multiple active versions of a package');
  }
  return packages;
}
