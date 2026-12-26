import type { WebUIAppearanceChange, WebUIAppearanceSnapshot } from '../appearance/appearance.ts';
import type { WebUINormalizedErrorFrame, WebUINormalizedRenderFrame } from '../contracts/normalized.ts';
import type { WebUIInstance } from '../runtime/createWebUIInstance.ts';
import { startDownload, type WebUIDownloadOffer, type WebUIDownloadTarget } from '../transfers/downloads.ts';

export interface LocalAppearance {
  packageId: string;
  defaults?: boolean;
  source?: import('../appearance/appearance').AppearanceSource;
  order: number;
  change: WebUIAppearanceChange;
}

interface BrowserOperations {
  render: { args: [instance: WebUIInstance, frame: WebUINormalizedRenderFrame, connected: boolean]; result: void };
  clear: { args: [instance: WebUIInstance]; result: void };
  renderError: { args: [instance: WebUIInstance, frame: WebUINormalizedErrorFrame, connected: boolean]; result: void };
  composeAppearance: {
    args: [remote: WebUIAppearanceSnapshot | null, local: Iterable<LocalAppearance>];
    result: WebUIAppearanceSnapshot | null;
  };
  download: { args: [offer: WebUIDownloadOffer, target: WebUIDownloadTarget]; result: Promise<void> };
  setDraft: { args: [setDraft: (text: string) => void, text: string]; result: void };
  reload: { args: [reload: () => void]; result: void };
  writeStorage: {
    args: [storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>, key: string, value: string | null];
    result: boolean;
  };
}

const operations: {
  [K in keyof BrowserOperations]: (...args: BrowserOperations[K]['args']) => BrowserOperations[K]['result'];
} = {
  render: (instance, frame, connected) => instance.replace(frame, connected),
  clear: (instance) => instance.clear(),
  renderError: (instance, frame, connected) => instance.setError(frame, connected),
  composeAppearance(remote, local) {
    const contributions = [...local];
    if (!contributions.length) return remote;
    const parts = { ...remote?.parts };
    // Within a package, live parts override static defaults.
    for (const { packageId, change, source } of contributions.sort(
      (a, b) =>
        a.order - b.order || a.packageId.localeCompare(b.packageId) || Number(!!b.defaults) - Number(!!a.defaults),
    )) {
      for (const [part, value] of Object.entries(change)) {
        if (value !== null)
          Object.assign(parts, { [part]: { packageId, value, ...(part === 'identity' && source && { source }) } });
      }
    }
    return { revision: remote?.revision ?? 1, parts };
  },
  download: startDownload,
  setDraft: (setDraft, text) => setDraft(text),
  reload: (reload) => reload(),
  writeStorage(storage, key, value) {
    const previous = storage.getItem(key);
    if (value === null) storage.removeItem(key);
    else storage.setItem(key, value);
    return previous !== value;
  },
};

/** Execute a browser effect after the source adapter has validated its context and input. */
export function executeBrowserOperation<K extends keyof BrowserOperations>(
  name: K,
  ...args: BrowserOperations[K]['args']
): BrowserOperations[K]['result'] {
  return operations[name](...args);
}
