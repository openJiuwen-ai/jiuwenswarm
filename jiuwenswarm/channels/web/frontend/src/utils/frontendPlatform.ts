export type FrontendPlatform = 'web' | 'harmony';
export type RuntimeOS = 'windows' | 'macos' | 'linux' | 'unknown';

export type SidebarNavKey =
  | 'chat'
  | 'skills'
  | 'rea'
  | 'agents'
  | 'workspace'
  | 'approvals'
  | 'design'
  | 'teams'
  | 'connectorMarket'
  | 'appMarket'
  | 'sessions'
  | 'cron'
  | 'memory'
  | 'personalContext'
  | 'personalContextSettings'
  | 'settings'
  | 'updatepanel'
  | 'experiments';

export const DEFAULT_FRONTEND_PLATFORM: FrontendPlatform = 'web';

const PLATFORM_ALIASES: Record<string, FrontendPlatform | null> = {
  web: 'web',
  desktop: 'web',
  harmony: 'harmony',
  openharmony: 'harmony',
  default: null,
  production: null,
  development: null,
  test: null,
};

const RUNTIME_OS_ALIASES: Record<string, RuntimeOS> = {
  win32: 'windows',
  cygwin: 'windows',
  windows: 'windows',
  darwin: 'macos',
  mac: 'macos',
  macos: 'macos',
  linux: 'linux',
  linux2: 'linux',
};

const HIDDEN_NAV_ITEMS_BY_PLATFORM: Record<FrontendPlatform, readonly SidebarNavKey[]> = {
  web: ['sessions'],
  harmony: ['sessions', 'updatepanel', 'connectorMarket', 'appMarket', 'experiments', 'rea'],
};

export function normalizeFrontendPlatform(value: unknown): FrontendPlatform | null {
  const key = String(value ?? '')
    .trim()
    .toLowerCase();
  if (!key) return null;
  return PLATFORM_ALIASES[key] ?? null;
}

export function resolveFrontendPlatform(...sources: unknown[]): FrontendPlatform {
  for (const source of sources) {
    const platform = normalizeFrontendPlatform(source);
    if (platform) return platform;
  }
  return DEFAULT_FRONTEND_PLATFORM;
}

export function normalizeRuntimeOS(value: unknown): RuntimeOS | null {
  const key = String(value ?? '')
    .trim()
    .toLowerCase();
  if (!key) return null;
  return RUNTIME_OS_ALIASES[key] ?? null;
}

export function resolveRuntimeOS(...sources: unknown[]): RuntimeOS {
  for (const source of sources) {
    const runtimeOS = normalizeRuntimeOS(source);
    if (runtimeOS) return runtimeOS;
  }
  return 'unknown';
}

export function getHiddenNavItemsForPlatform(platform: FrontendPlatform): SidebarNavKey[] {
  return [...HIDDEN_NAV_ITEMS_BY_PLATFORM[platform]];
}

declare global {
  interface Window {
    __JIWEN_PLATFORM__?: string;
  }
}
