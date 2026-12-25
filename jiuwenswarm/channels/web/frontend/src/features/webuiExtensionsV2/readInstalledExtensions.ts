import {
  appearanceAssets,
  backgroundAsset,
  validateAppearance,
  type WebUIAppearanceChange,
} from '../webui/appearance/appearance';
import { isRecord, validDeclaredInstanceKey } from '../webui/protocol/utils';
import type { WebUISlotScope } from '../webui/catalog/types';
import { readSettingsCatalog, type Declaration as SettingsDeclaration } from '../settings/registry/pluginSettingsCatalog';
import { activationPattern, identityPattern, validPackagePath, versionPattern } from './packagePaths';
import { parseWebUIStartup, releasePath, webUIDeploymentPath, type WebUIStartup } from './startupDescriptor';
import type { LocalizedText } from './extensionSdkTypes';

export { WEBUI_STARTUP_ID, readWebUIStartup, standardStartup, webUIDeploymentPath, type WebUIStartup } from './startupDescriptor';
export const WEBUI_PUBLISH_PREFIX = '/webui/releases/';
export { validPackagePath } from './packagePaths';

export interface StartupMedia {
  id: string;
  src: string;
  audio?: string;
  poster?: string;
  policy: 'session' | 'daily' | 'version';
}

export interface ViewDeclaration {
  entryMode?: 'beforeWorkspace' | 'overlay';
  startup?: readonly StartupMedia[];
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
  entryUrl?: string;
  readonly httpServices?: readonly string[];
  identityNames?: LocalizedText;
  appearance?: WebUIAppearanceChange;
  resources: readonly string[];
  dependencies: readonly { id: string; version: string }[];
  views: readonly ViewDeclaration[];
  settings?: readonly SettingsDeclaration[];
}

/** Entry verification and registry reuse must agree on the identity of an activation. */
export function sameActivation(previous: InstalledWebUIExtension, pkg: InstalledWebUIExtension): boolean {
  return (
    previous.id === pkg.id &&
    previous.version === pkg.version &&
    previous.activation === pkg.activation &&
    previous.dependencies.length === pkg.dependencies.length &&
    pkg.dependencies.every(
      ({ id, version }, index) =>
        previous.dependencies[index].id === id && previous.dependencies[index].version === version,
    )
  );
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


// The desktop HTTP server can accept requests before the current launch commits its publication.
const publicationRetryDelays = [500, 1000, 2000, 4000];

export async function readCurrentWebUIStartup(
  deploymentPath: string,
  signal: AbortSignal,
  mode: 'workspace' | 'splash' | 'entry' = 'workspace',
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
    if (response.status === 204 && mode === 'entry') throw new Error('WebUI publication pending');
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

function staticAppearance(indexUrl: string, pkg: InstalledWebUIExtension, raw: unknown) {
  const url = (path: string) => packageResourceUrl(indexUrl, pkg, path);
  // Only the build step consumes platform icons. No runtime Ops can override them.
  const input = structuredClone(raw);
  let identityNames: LocalizedText | undefined;
  if (isRecord(input) && isRecord(input.identity)) {
    const iconOnly =
      Object.keys(input).length === 1 && Object.keys(input.identity).length === 1 && isRecord(input.identity.appIcon);
    delete input.identity.appIcon;
    if (iconOnly) return {};
    const names = input.identity.name;
    if (typeof names === 'object') {
      if (
        !validLocalizedText(names) ||
        Object.keys(names).length !== 2 ||
        [names.zh, names.en].some((name) => [...name].length > 32 || /[\p{Cc}\p{Zl}\p{Zp}]/u.test(name))
      ) {
        throw new Error('Invalid localized WebUI name');
      }
      identityNames = Object.freeze({ ...names });
      input.identity.name = names.zh;
    }
    if (!Object.keys(input.identity).length) delete input.identity;
  }
  if (!isRecord(input)) throw new Error('Invalid static WebUI appearance');
  const convert = (item: unknown, fields?: string[]) => {
    if (!isRecord(item)) return;
    for (const name of fields ?? Object.keys(item)) {
      const path = item[name];
      if (typeof path === 'string' && validPackagePath(path)) item[name] = url(path);
    }
  };
  convert(input.identity, ['logo', 'favicon', 'sidebarLogo']);
  if (isRecord(input.identity)) convert(input.identity.splash, ['src', 'poster']);
  convert(input.mascot, ['src', 'hoverSrc']);
  convert(input.replyAvatar);
  convert(input.subagentAvatar);
  if (Array.isArray(input.teamMemberAvatars)) {
    for (const member of input.teamMemberAvatars) {
      if (isRecord(member))
        convert(
          member,
          Object.keys(member).filter((name) => name !== 'role' && name !== 'memberId'),
        );
    }
  }
  if (isRecord(input.colors) && isRecord(input.colors.surfaces)) {
    for (const style of Object.values(input.colors.surfaces)) {
      if (!isRecord(style) || typeof style.backgroundImage !== 'string') continue;
      const path = backgroundAsset(style.backgroundImage, validPackagePath);
      if (path) style.backgroundImage = 'url(' + url(path) + ')';
    }
  }
  const appearance = validateAppearance(input, 'page');
  const own = new Set(pkg.resources.map(url));
  if (!appearance || appearanceAssets(appearance).some((asset) => !own.has(asset))) {
    throw new Error('Invalid static WebUI appearance');
  }
  return { appearance, identityNames };
}

/** Keep the bilingual source in the registration. The runtime and all dynamic Ops use strings. */
export function appearanceForLocale(pkg: InstalledWebUIExtension, locale: 'zh' | 'en') {
  const { appearance, identityNames } = pkg;
  if (!appearance?.identity || !identityNames) return appearance;
  return { ...appearance, identity: { ...appearance.identity, name: identityNames[locale] } };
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
    || (value.services !== undefined && (!value.entry || !value.activation))
    || (value.entry !== undefined && (typeof value.entry !== 'string' || !/\.(mjs|js)$/.test(value.entry)))
    || !Array.isArray(value.resources) || !value.resources.every(validPackagePath)
    || new Set(value.resources).size !== value.resources.length
    || !Array.isArray(value.dependencies) || !value.dependencies.every((dep) => isRecord(dep) && entryId(dep.id)
      && typeof dep.version === 'string' && versionPattern.test(dep.version))
    || !Array.isArray(value.views) || !value.views.every((view) => isRecord(view) && entryId(view.id) && entryId(view.slot)
      && ['draft', 'session', 'application'].includes(view.scope as string)
      && (view.instanceKey === undefined || validDeclaredInstanceKey(view.instanceKey))
      && (view.entryMode === undefined || (view.slot === 'application.entry' && (view.entryMode === 'beforeWorkspace' || view.entryMode === 'overlay')))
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
  for (const view of views) {
    if (view.startup === undefined) continue;
    if (
      !view.splash ||
      !Array.isArray(view.startup) ||
      !view.startup.length ||
      view.startup.length > 32 ||
      view.startup.some(
        (item) =>
          !isRecord(item) ||
          !entryId(item.id) ||
          !['session', 'daily', 'version'].includes(item.policy as string) ||
          !validPackagePath(item.src) ||
          !item.src.endsWith('.html') ||
          !extension.resources.includes(item.src) ||
          [item.audio, item.poster].some(
            (path) => path !== undefined && (!validPackagePath(path) || !extension.resources.includes(path)),
          ),
      ) ||
      new Set(view.startup.map((item) => item.id)).size !== view.startup.length
    )
      throw new Error('Invalid startup media');
  }
  for (const item of settings) {
    if (item.kind !== 'item') continue;
    views.push({ id: item.id, scope: item.scope!, slot: 'application.settings', instanceKey: item.instance_key, order: 0 });
  }
  const ids = [...extension.views, ...settings].map((item) => item.id);
  if (new Set(ids).size !== ids.length) throw new Error('Duplicate WebUI contribution id');
  const targets = views.map((view) => JSON.stringify([view.slot, view.scope, view.instanceKey ?? view.id]));
  if (new Set(targets).size !== targets.length) throw new Error('Duplicate WebUI render target');
  const appearance =
    value.appearance === undefined ? undefined : staticAppearance(indexUrl, extension, value.appearance);
  if (!value.entry && (!appearance || views.length || settings.length)) throw new Error('Missing WebUI entry');
  const { revision, prefix } = releasePath(indexUrl);
  return Object.freeze({
    id: extension.id,
    version: extension.version,
    activation: extension.activation ?? revision,
    deploymentPath: prefix,
    ...(value.services !== undefined && { httpServices: httpServiceIds(value.services) }),
    ...(typeof value.entry === 'string' && { entryUrl: packageResourceUrl(indexUrl, extension, value.entry) }),
    ...appearance,
    resources: Object.freeze([...extension.resources]),
    dependencies: Object.freeze(extension.dependencies.map((dependency) => Object.freeze(dependency))),
    views: Object.freeze(views.map((view) => Object.freeze(view))),
    settings: Object.freeze(settings),
  });
}

export async function readInstalledExtensions(
  startup: WebUIStartup,
  signal: AbortSignal,
  errors?: Map<string, string>,
): Promise<InstalledWebUIExtension[]> {
  if (!startup.indexUrl) return [];
  const { indexUrl } = startup;
  releasePath(indexUrl);
  const response = await fetch(indexUrl, { redirect: 'error', signal });
  if (!response.ok) throw new Error(`WebUI release unavailable (${response.status})`);
  const value: unknown = await response.json();
  if (!isRecord(value) || value.schemaVersion !== 1 || !Array.isArray(value.packages)) {
    throw new Error('Invalid WebUI release index');
  }
  const packages: InstalledWebUIExtension[] = [];
  for (const pkg of value.packages) {
    try {
      packages.push(readExtension(pkg, indexUrl));
    } catch (error) {
      if (!isRecord(pkg) || !entryId(pkg.id) || typeof pkg.version !== 'string' || !versionPattern.test(pkg.version))
        throw error;
      errors?.set(pkg.id, 'INVALID_DESCRIPTOR');
      console.error('Rejected WebUI package', pkg.id, error);
    }
  }
  if (new Set(packages.map((pkg) => pkg.id)).size !== packages.length) {
    throw new Error('WebUI release contains multiple active versions of a package');
  }
  return packages;
}
