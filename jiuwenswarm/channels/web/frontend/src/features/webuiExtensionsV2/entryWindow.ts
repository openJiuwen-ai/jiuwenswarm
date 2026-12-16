import type {
  EntryCloseBehavior, EntryCredentialRequest, EntryCredentialResult, EntryCredentialSupport,
  EntryWindowControl, EntryWindowRole, EntryWindowState,
} from './extensionSdkTypes';
import type { WebUIStartup } from './readInstalledExtensions';

interface EntryWindowTarget {
  indexUrl: string;
  packageId: string;
  id: string;
}

export interface EntryWindowNativeApi {
  present(target: EntryWindowTarget & { role: EntryWindowRole | 'workspace' }, lease?: string): Promise<void>;
}

export interface EntryGateNativeApi {
  activate(target: EntryWindowTarget & { activation: string | null }, behavior: EntryCloseBehavior):
    Promise<{ lease: string; credentialSupport: EntryCredentialSupport } | { publicationChanged: true }>;
  release(lease: string): Promise<void>;
  control(lease: string, action: EntryWindowControl): Promise<{ maximized: boolean }>;
  credentials(lease: string, request: EntryCredentialRequest): Promise<EntryCredentialResult>;
}

export class EntryPublicationChanged extends Error {}

export function bindEntryWindow(startup: WebUIStartup | undefined) {
  const native = window.jiuwenDesktop?.entryWindow;
  const entry = startup?.requiredEntry;
  const indexUrl = startup?.indexUrl;
  if (!native || !entry || !indexUrl) return undefined;
  const target = { indexUrl, packageId: entry.packageId, id: entry.id };
  return {
    present: (role: EntryWindowRole | 'workspace', lease?: string) => native.present({ ...target, role }, lease),
  };
}

export function bindEntryGate(
  startup: WebUIStartup | undefined, closeBehavior?: EntryCloseBehavior,
  currentStartup = () => startup,
) {
  const native = window.jiuwenDesktop?.entryGate;
  const entry = startup?.requiredEntry;
  const indexUrl = startup?.indexUrl;
  if (!native || !entry || !indexUrl) return undefined;
  const behavior = closeBehavior ?? 'host';
  let active: Promise<string> | undefined;
  let released = Promise.resolve();
  let credentialSupport: EntryCredentialSupport | undefined;
  const lease = async () => {
    const pending = active;
    if (!pending) throw new Error('Inactive desktop entry');
    const token = await pending;
    if (active !== pending) throw new Error('Inactive desktop entry');
    return token;
  };
  const start = () => {
    if (active) return active;
    const pending: Promise<string> = released.then(async () => {
      const latest = currentStartup();
      const selected = latest?.requiredEntry;
      if (!latest?.indexUrl || selected?.packageId !== entry.packageId || selected?.id !== entry.id
        || selected.activation !== entry.activation) throw new Error('Inactive desktop entry');
      const result = await native.activate({
        indexUrl: latest.indexUrl, packageId: entry.packageId, id: entry.id, activation: entry.activation ?? null,
      }, behavior);
      if ('publicationChanged' in result) throw new EntryPublicationChanged();
      if (active === pending) credentialSupport = result.credentialSupport;
      return result.lease;
    });
    active = pending;
    return pending;
  };
  return {
    get credentialSupport() { return credentialSupport; },
    start,
    stop() {
      const previous = active;
      active = undefined;
      credentialSupport = undefined;
      if (previous) released = previous.then((token) => native.release(token)).catch(() => {});
    },
    currentLease: () => active ? lease() : undefined,
    control: async (action: EntryWindowControl) => native.control(await lease(), action),
    credentials: async (request: EntryCredentialRequest) => native.credentials(await lease(), request),
  };
}

export const undiscoveredEntryWindow: EntryWindowState = Object.freeze({ role: null });
export const unavailableEntryCredentials: EntryCredentialSupport = Object.freeze({ supported: false });
