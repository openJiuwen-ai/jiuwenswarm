import { isLookSlot } from '../webui/appearance/look';
import { uniqueWorkspaceEntry } from './entryPublication';
import { currentPlayback } from './playbackSelection';
import type { InstalledWebUIExtension, ViewDeclaration } from './readInstalledExtensions';

const compareId = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/** null allows a Gateway intro. A disabled or unreadable local choice ends the attempt. */
function firstSplash(packages: InstalledWebUIExtension[]) {
  const providers = packages.flatMap((pkg) =>
    pkg.views.filter((view) => view.splash).map((view) => ({ packageId: pkg.id, view })),
  );
  if (!providers.length) return null;
  let saved: ReturnType<typeof currentPlayback>;
  try {
    saved = currentPlayback(packages);
  } catch (error) {
    console.warn(
      'Skipping WebUI splash: could not read selection',
      error instanceof Error ? error.name : 'Unavailable',
    );
    return undefined;
  }
  if (saved?.choice && !saved.enabled) return undefined;
  providers.sort((a, b) => compareViews(a.view, a.packageId, b.view, b.packageId));
  const selected = providers.find(
    ({ packageId, view }) => packageId === saved?.id && view.startup?.some((item) => item.id === saved?.choice),
  );
  const withdrawn = saved?.choice === null ? saved.id : undefined;
  return selected ?? providers.find((item) => item.packageId !== withdrawn) ?? null;
}

export function compareViews(a: ViewDeclaration, aPackage: string, b: ViewDeclaration, bPackage: string): number {
  return a.order - b.order || compareId(aPackage, bPackage) || compareId(a.id, b.id);
}

/** Core publishes dependencies before consumers. A shared dependency always belongs to the entry. */
function openingPackages(packages: InstalledWebUIExtension[], owners: string[], splashId?: string) {
  const required = new Set(owners);
  const optional = new Set(splashId ? [splashId] : []);
  for (let i = packages.length - 1; i >= 0; --i) {
    const pkg = packages[i];
    if (required.has(pkg.id)) {
      optional.delete(pkg.id);
      for (const dep of pkg.dependencies) required.add(dep.id);
    } else if (optional.has(pkg.id)) {
      for (const dep of pkg.dependencies) optional.add(dep.id);
    }
  }
  return { selected: packages.filter((pkg) => required.has(pkg.id) || optional.has(pkg.id)), optional };
}

export function lookPackages(packages: InstalledWebUIExtension[]) {
  const owners = packages.filter((pkg) => pkg.views.some((view) => isLookSlot(view.slot))).map((pkg) => pkg.id);
  return openingPackages(packages, owners).selected;
}

export type OpeningOptions =
  | { beforeWorkspace: true; play: boolean; endEntryWait?: () => void }
  | { beforeWorkspace: false; onSelected?: () => void };

export function selectOpening(packages: InstalledWebUIExtension[], options: OpeningOptions) {
  const entry = options.beforeWorkspace ? uniqueWorkspaceEntry(packages) : undefined;
  const splash = !options.beforeWorkspace || options.play ? firstSplash(packages) : null;
  if (splash !== null && !options.beforeWorkspace) options.onSelected?.();
  const { selected, optional } = openingPackages(packages, entry ? [entry.pkg.id] : [], splash?.packageId);
  const views = entry ? [entry.view] : [];
  if (splash) views.push(splash.view);
  const endEntryWait = options.beforeWorkspace ? options.endEntryWait : undefined;
  return { entry: entry?.view, splash: splash && splash.view, selected, views, optional, endEntryWait };
}
