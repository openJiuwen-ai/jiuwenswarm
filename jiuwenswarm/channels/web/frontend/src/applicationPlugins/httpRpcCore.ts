export interface ApplicationPluginRpcScope {
  cluster_id: string;
  group_id: string;
  bot_id: string;
  user_id: string;
}

export type ApplicationPluginHttpRpc = (
  pluginId: string,
  method: string,
  params: Record<string, unknown>,
  signal?: AbortSignal,
) => Promise<Response>;

export type ApplicationPluginRpcHost = {
  workswarmPluginRpc?: ApplicationPluginHttpRpc;
};

export type ApplicationPluginRpcFetcher = (
  input: string,
  init: RequestInit,
) => Promise<Response>;

const SAFE_PLUGIN_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;

export function isValidApplicationPluginId(pluginId: string): boolean {
  return SAFE_PLUGIN_ID_RE.test(pluginId) && !pluginId.includes('..');
}

export function buildApplicationPluginRpcUrl(pluginId: string, pluginsBase = '/api/application-plugins'): string {
  const normalized = pluginId.trim();
  if (!isValidApplicationPluginId(normalized)) {
    throw new RangeError(`Invalid application plugin ID: ${pluginId}`);
  }
  const base = pluginsBase.replace(/\/+$/, '');
  return `${base}/${encodeURIComponent(normalized)}/rpc`;
}

export function buildEnterprisePluginRpcHeaders(selected: ApplicationPluginRpcScope): Record<string, string> {
  return {
    'Content-Type': 'application/json',
    'X-Cluster-Id': selected.cluster_id,
    'X-Group-Id': selected.group_id,
    'X-Bot-Id': selected.bot_id,
    'X-User-Id': selected.user_id,
  };
}

export function createApplicationPluginHttpRpc(
  selected: ApplicationPluginRpcScope,
  fetcher: ApplicationPluginRpcFetcher,
  pluginsBase = '/api/application-plugins',
): ApplicationPluginHttpRpc {
  return (pluginId, method, params, signal) => {
    const url = buildApplicationPluginRpcUrl(pluginId, pluginsBase);
    return fetcher(url, {
      method: 'POST',
      headers: buildEnterprisePluginRpcHeaders(selected),
      body: JSON.stringify({ method, params }),
      signal,
    });
  };
}

export function installApplicationPluginHttpRpc(
  target: ApplicationPluginRpcHost,
  selected: ApplicationPluginRpcScope,
  fetcher: ApplicationPluginRpcFetcher,
  pluginsBase = '/api/application-plugins',
): void {
  // Only same-origin application plugin frames can read this bridge.
  // Scope headers come strictly from the authenticated host entry.
  target.workswarmPluginRpc = createApplicationPluginHttpRpc(selected, fetcher, pluginsBase);
}

export function uninstallApplicationPluginHttpRpc(target: ApplicationPluginRpcHost): void {
  delete target.workswarmPluginRpc;
}

export function isApplicationPluginHttpRpcReady(target?: ApplicationPluginRpcHost | null): boolean {
  return Boolean(target && typeof target.workswarmPluginRpc === 'function');
}
