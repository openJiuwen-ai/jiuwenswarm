import type { ConnectorSummary } from '../../types/connector';

/**
 * Personal / legacy lookup: first match wins in the given list order.
 * Do not change this path when evolving enterprise multi-source resolve.
 */
export function resolveDetailConnectorPersonal(
  name: string,
  lists: ConnectorSummary[][],
): ConnectorSummary | undefined {
  for (const list of lists) {
    const byAsset = list.find((c) => c.id === name || c.hubAssetId === name);
    if (byAsset) return byAsset;
  }
  for (const list of lists) {
    const byRuntime = list.find((c) => c.runtimePackageName === name);
    if (byRuntime) return byRuntime;
  }
  return undefined;
}

/**
 * Enterprise resolve: same Hub asset_id can appear in both plaza
 * (maybe installed:false on another source tab) and 我的扩展 (installed:true).
 * Prefer an installed match so mine is not shadowed by an earlier plaza card.
 */
export function resolveDetailConnector(
  name: string,
  lists: ConnectorSummary[][],
): ConnectorSummary | undefined {
  const byAsset: ConnectorSummary[] = [];
  for (const list of lists) {
    for (const item of list) {
      if (item.id === name || item.hubAssetId === name) byAsset.push(item);
    }
  }
  if (byAsset.length > 0) {
    return byAsset.find((item) => item.installed) ?? byAsset[0];
  }
  for (const list of lists) {
    const byRuntime = list.find((item) => item.runtimePackageName === name);
    if (byRuntime) return byRuntime;
  }
  return undefined;
}

/**
 * mcp.show source for an enterprise detail page.
 *
 * Installed Hub cards are looked up by package name. Without source=hub the
 * backend prefers a same-name preset, so a plaza leftover would open as the
 * admin-delivered card. Uninstalled Hub cards already query by asset id.
 * Personal edition keeps the previous unscoped show.
 */
export function detailShowSource(connector: {
  source?: string;
  installed?: boolean;
  conflictWithPreset?: boolean;
} | undefined, enterprise: boolean): string | undefined {
  if (!enterprise || connector == null) return undefined;
  if (connector.conflictWithPreset === true) {
    const source = String(connector.source || '').trim();
    return source || undefined;
  }
  if (connector.source === 'hub' && connector.installed === true) return 'hub';
  return undefined;
}
