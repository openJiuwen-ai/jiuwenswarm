import { browserClientCapabilities } from '../features/webui/client/browserClient';
import { gatewayFetch } from './gatewayFetch';
import { entityServiceId } from './serviceIdentity';
import { nativeConnections } from './webClient';

/** Service-generated file links may be relative to the UI or point to an external signed download. */
function sessionFilePath(url: string): string | undefined {
  const target = new URL(url, window.location.href);
  if (!['http:', 'https:'].includes(target.protocol)) return undefined;
  if (target.origin !== window.location.origin && !browserClientCapabilities.isGateway(target)) return undefined;
  return target.pathname + target.search;
}

export function isRemoteSessionFile(sessionKey: string | null | undefined, url: string): boolean {
  return Boolean(sessionKey && entityServiceId(sessionKey) !== 'local' && sessionFilePath(url));
}

export function fetchSessionFile(sessionKey: string | null | undefined, url: string, init?: RequestInit): Promise<Response> {
  const path = sessionKey && sessionFilePath(url);
  if (!sessionKey || !path) return gatewayFetch(url, init);
  return nativeConnections.fileRequest(sessionKey, entityServiceId(sessionKey) === 'local' ? url : path, init);
}
