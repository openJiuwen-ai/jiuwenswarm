import { entityServiceId, type NativeWorkspaceOwner } from './serviceIdentity';

interface WorkspaceContext {
  owner: NativeWorkspaceOwner;
  defaultConnection: string;
}

let workspace: WorkspaceContext | undefined;

export const getWorkspaceContext = () => workspace;

export function setWorkspaceContext(context?: WorkspaceContext): void {
  workspace = context;
}

export function nativeWorkspaceIdentity(owner: NativeWorkspaceOwner, id?: string): string {
  const services = owner.services.filter((service) => !id || service.id === id)
    .map((service) => [service.id, service.accountId, service.endpoint ?? null] as const)
    .sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
  return JSON.stringify([owner.packageId, owner.accountId, services]);
}

function storagePrefix(owner: NativeWorkspaceOwner, id?: string): string {
  return 'jiuwenswarm.native-workspace:' + nativeWorkspaceIdentity(owner, id) + ':';
}

export function workspaceStorageKey(key: string, entity?: string): string {
  return workspace ? storagePrefix(workspace.owner, entityServiceId(entity)) + key : key;
}

export function clearWorkspaceStorage(owner: NativeWorkspaceOwner): void {
  const prefixes = [storagePrefix(owner), ...owner.services.map((service) => storagePrefix(owner, service.id))];
  for (const kind of ['localStorage', 'sessionStorage'] as const) {
    try {
      const storage = window[kind];
      for (let i = storage.length - 1; i >= 0; i--) {
        const key = storage.key(i);
        if (key && prefixes.some((prefix) => key.startsWith(prefix))) storage.removeItem(key);
      }
    } catch {
      // Browser policy may disable this storage.
    }
  }
}
