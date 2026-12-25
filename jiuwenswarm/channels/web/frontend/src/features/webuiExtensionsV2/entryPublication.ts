import { combineSignals } from './combineSignals';
import {
  readCurrentWebUIStartup,
  sameActivation,
  type InstalledWebUIExtension,
  type WebUIStartup,
} from './readInstalledExtensions';
import type { RegisteredView, WebUIRegistry } from './webuiRegistry';

export const ENTRY_INITIALIZATION_MS = 15000;

export function uniqueWorkspaceEntry(packages: readonly InstalledWebUIExtension[]) {
  const candidates = packages.flatMap((pkg) =>
    pkg.views.filter((view) => view.entryMode === 'beforeWorkspace').map((view) => ({ pkg, view })),
  );
  return candidates.length === 1 ? candidates[0] : undefined;
}

/** The Web server can long-poll for a publication. Never wait indefinitely for permission to enter. */
export async function readEntryPublication(
  prefix: string,
  lifetime: AbortSignal,
  previous?: { entry: RegisteredView; indexUrl: string; registry: WebUIRegistry; revision: () => number },
): Promise<WebUIStartup> {
  const request = new AbortController();
  const signal = combineSignals(lifetime, request.signal);
  const timer = setTimeout(() => request.abort(), ENTRY_INITIALIZATION_MS);
  try {
    // A publication change during verification invalidates the answer, not the user's decision.
    for (;;) {
      const revision = previous?.revision();
      const current = await readCurrentWebUIStartup(prefix, signal, 'entry');
      signal.throwIfAborted();
      if (revision !== previous?.revision()) continue;
      if (current.builtin_conflicts?.length) return current;
      if (!current.indexUrl) throw new Error('The current WebUI release has not been published');
      if (!previous || current.indexUrl === previous.indexUrl) return current;
      const packages = await previous.registry.readRelease(current, signal);
      signal.throwIfAborted();
      if (revision !== previous.revision()) continue;
      const { pkg, view } = uniqueWorkspaceEntry(packages) ?? {};
      const old = previous.entry.activation.extension;
      // The publisher advances the activation on any transitive dependency change.
      if (!pkg || view?.id !== previous.entry.id || !sameActivation(old, pkg)) {
        throw new Error('The entry activation has changed');
      }
      return current;
    }
  } finally {
    clearTimeout(timer);
    request.abort();
  }
}
