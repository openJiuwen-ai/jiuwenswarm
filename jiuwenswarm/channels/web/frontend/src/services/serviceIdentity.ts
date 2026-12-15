import type { ModelSelection } from '../types';

export const serviceIdPattern = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/;
export const nativeModelIdPattern = /^native_[0-9a-f]{64}$/;

export interface NativeWorkspaceOwner {
  readonly packageId: string;
  readonly accountId: string;
  readonly services: readonly { id: string; accountId: string; endpoint?: string }[];
}

export function remoteEntityKey(serviceId: string, rawId: string): string {
  if (!serviceIdPattern.test(serviceId) || serviceId === 'local' || !rawId) throw new TypeError('Invalid remote entity');
  return `${serviceId}:${rawId}`;
}

export function parseEntityKey(key: string): { serviceId?: string; rawId: string } {
  if (!key) throw new TypeError('Empty entity key');
  const separator = key.indexOf(':');
  if (separator < 0) return { rawId: key };
  const serviceId = key.slice(0, separator);
  const rawId = key.slice(separator + 1);
  if (!serviceIdPattern.test(serviceId) || serviceId === 'local' || !rawId) throw new TypeError('Invalid entity key');
  return { serviceId, rawId };
}

/** Keep even an expired native reference until the user picks another model. */
export function isNativeModelSelection(selection: ModelSelection | null | undefined): boolean {
  return selection?.type === 'model' && nativeModelIdPattern.test(selection.id);
}

export function entityServiceId(key: string | null | undefined): string | undefined {
  return key ? parseEntityKey(key).serviceId ?? 'local' : undefined;
}

export function draftKey(serviceId?: string): string {
  return !serviceId || serviceId === 'local' ? 'new' : remoteEntityKey(serviceId, 'new');
}

export function isConversationDraft(key: string | null | undefined): boolean {
  return !!key && parseEntityKey(key).rawId === 'new';
}

export function rawServiceId(key: string): string {
  return parseEntityKey(key).rawId;
}
