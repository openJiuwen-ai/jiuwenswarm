import { parsePublishedAsset } from './packagePaths';
import type { WebUIAppearanceSnapshot } from '../webui/appearance/appearance';
import type { InstalledWebUIExtension } from './readInstalledExtensions';
import type { WebUIRegistrySnapshot } from './webuiRegistry';

export function desktopStatus() {
  return typeof window === 'undefined' ? undefined : window.jiuwenDesktop?.startup?.({ type: 'status' });
}

export function updateDesktop(pkg: InstalledWebUIExtension, change: Record<string, unknown>) {
  const result = window.jiuwenDesktop?.startup?.({ ...change, id: pkg.id, activation: pkg.activation });
  if (!result || result.error) throw new Error('The desktop publication changed or is unavailable');
  return result.value;
}

/** Convert only the winning package's published resources back to portable asset names. */
export function persistIdentity(release: WebUIRegistrySnapshot, snapshot: WebUIAppearanceSnapshot | null) {
  if (!release.ready || !release.startup?.indexUrl || !desktopStatus()?.managed) return;
  const identity = snapshot?.parts.identity;
  const owner = release.packages?.find((item) => item.id === identity?.packageId);
  const revision = release.startup.indexUrl.split('/').at(-2);
  // During a release switch React can observe a new index and the previous
  // appearance in the same render. Never promote an old value, including a name-only identity.
  if (
    identity?.source &&
    (!owner || identity.source.version !== owner.version || identity.source.activation !== owner.activation)
  )
    return;
  if (!identity?.source || !owner) {
    if (identity && owner) return;
    if (!identity && release.packages?.some((pkg) => pkg.appearance?.identity)) return;
    window.jiuwenDesktop?.startup?.({ type: 'identity', revision, value: null });
    return;
  }
  const asset = (url?: string) => {
    if (!url) return undefined;
    const parsed = parsePublishedAsset(url.split(/[?#]/, 1)[0]);
    if (
      !parsed ||
      parsed.id !== owner.id ||
      parsed.prefix !== owner.deploymentPath ||
      parsed.version !== owner.version ||
      !owner.resources.includes(parsed.path)
    )
      throw new Error('Identity asset does not belong to the active package');
    return parsed.path;
  };
  const { name, logo, sidebarLogo, favicon, splash } = identity.value;
  const value = {
    ...(name !== undefined && { name }),
    logo: asset(logo),
    sidebarLogo: asset(sidebarLogo),
    favicon: asset(favicon),
    splash: splash && { ...splash, src: asset(splash.src), poster: asset(splash.poster) },
  };
  updateDesktop(owner, { type: 'identity', revision, value });
}

/** Two animation frames allow Chromium to commit the next page before the native cover is released. */
export function reportPainted() {
  const api = window.jiuwenDesktop?.startup;
  const cover = document.getElementById('workswarm-neutral');
  if (!api && !cover) return;
  const release = () => {
    cover?.remove();
    api?.({ type: 'painted' });
  };
  if (typeof requestAnimationFrame !== 'function' || (!api && !cover?.hasAttribute('data-waiting'))) {
    release();
    return;
  }
  let id = requestAnimationFrame(() => {
    id = requestAnimationFrame(release);
  });
  return () => cancelAnimationFrame(id);
}
