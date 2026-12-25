import { managerAuthenticatedFetch } from '../auth/manager/authSession';
import type { EnterpriseAgentContext } from '../services/enterpriseContext';
import {
  installApplicationPluginHttpRpc,
  isApplicationPluginHttpRpcReady,
  uninstallApplicationPluginHttpRpc,
  type ApplicationPluginRpcHost,
} from './httpRpcCore';
import { applicationPluginsBase } from './manifest';

export type { ApplicationPluginHttpRpc, ApplicationPluginRpcHost } from './httpRpcCore';
export {
  buildApplicationPluginRpcUrl,
  buildEnterprisePluginRpcHeaders,
  isValidApplicationPluginId,
} from './httpRpcCore';

export function installEnterpriseApplicationPluginHttpRpc(selected: EnterpriseAgentContext): void {
  if (typeof window === 'undefined') return;
  installApplicationPluginHttpRpc(
    window as unknown as ApplicationPluginRpcHost,
    selected,
    managerAuthenticatedFetch,
    applicationPluginsBase(),
  );
}

export function uninstallEnterpriseApplicationPluginHttpRpc(): void {
  if (typeof window === 'undefined') return;
  uninstallApplicationPluginHttpRpc(window as unknown as ApplicationPluginRpcHost);
}

export function isEnterpriseApplicationPluginHttpRpcReady(): boolean {
  if (typeof window === 'undefined') return false;
  return isApplicationPluginHttpRpcReady(window as unknown as ApplicationPluginRpcHost);
}
