export type EquipmentKind = 'agent' | 'plugin' | 'mcp';
export type EquipmentScope = 'catalog' | 'mine';
export type EquipmentSource = 'builtin' | 'local' | 'hub' | 'preset';
// Unified contract: plaza/mine are primary; builtin/hub/local stay accepted for older backends.
export type McpListFilter = 'plaza' | 'mine' | 'builtin' | 'hub' | 'local';

export function isPluginBlockedInWorkMode(runtimePackageName: string, workMode: string): boolean {
  return workMode === 'work' && runtimePackageName === 'ttse';
}

/** Format a content update timestamp for equipment detail pages. */
export function formatUpdateTime(ms: number | undefined, language: string): string {
  if (!ms || ms <= 0) return '';
  try {
    return new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(ms));
  } catch {
    return '';
  }
}

export function equipmentListFilter(kind: 'agent' | 'plugin', scope: EquipmentScope): 'builtin+hub' | 'mine';
export function equipmentListFilter(kind: 'mcp', scope: 'catalog'): 'plaza';
export function equipmentListFilter(kind: 'mcp', scope: 'mine'): 'mine';
export function equipmentListFilter(kind: 'mcp', scope: EquipmentScope): McpListFilter;
export function equipmentListFilter(
  kind: EquipmentKind,
  scope: EquipmentScope,
): 'builtin+hub' | 'mine' | McpListFilter {
  if (kind === 'mcp') {
    if (scope === 'mine') return 'mine';
    // Enterprise catalogue is served by filter=hub + source_id; the unified
    // plaza value lets the server resolve that (or the preset shelf personally).
    return 'plaza';
  }
  return scope === 'catalog' ? 'builtin+hub' : 'mine';
}

export function isMcpMineFilter(filter: string): boolean {
  return filter === 'mine' || filter === 'local';
}

export function normalizeEquipmentSource(
  source: string | undefined,
  fallback: Exclude<EquipmentSource, 'hub' | 'preset'>,
): EquipmentSource {
  if (source === 'hub') return 'hub';
  if (source === 'preset' || source === 'template' || source === 'enterprise_preset' || source === 'enterprise') {
    return 'preset';
  }
  if (source === 'builtin' || source === 'built-in' || source === 'builtin-in' || source === 'built_in') {
    return 'builtin';
  }
  if (source === 'local' || source === 'customize') return 'local';
  return fallback;
}

/** Manager-delivered mcp_template cards: session-togglable, not uninstallable. */
export function isPresetConnectorSource(source: string | undefined): boolean {
  return normalizeEquipmentSource(source, 'local') === 'preset';
}

export function normalizeEquipmentIdentity(raw: {
  id?: string;
  packageName?: string;
  package_name?: string;
  name?: string;
  source?: string;
}): { id: string; runtimePackageName: string; hubAssetId?: string } {
  const id = String(raw.id || raw.name || '').trim();
  const runtimePackageName = String(raw.packageName || raw.package_name || raw.name || raw.id || '').trim();
  return {
    id,
    ...(raw.source === 'hub' ? { hubAssetId: id } : {}),
    runtimePackageName,
  };
}

export function resolvePluginPickerIdentifiers(plugin: {
  id: string;
  runtimePackageName: string;
}): { marketplaceId: string; sessionPluginName: string } {
  return {
    marketplaceId: plugin.id,
    sessionPluginName: plugin.runtimePackageName,
  };
}
