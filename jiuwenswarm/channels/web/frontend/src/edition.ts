function readInjectedEdition(): string {
  const host =
    typeof window !== 'undefined'
      ? (window as Window & { __JIUWENSWARM_EDITION__?: string })
      : (globalThis as { window?: { __JIUWENSWARM_EDITION__?: string } }).window;
  return String(host?.__JIUWENSWARM_EDITION__ ?? '');
}

function readEdition(): string {
  const injected = readInjectedEdition().trim().toLowerCase();
  if (injected && !injected.startsWith('__')) return injected;
  return String(import.meta.env?.VITE_JIUWENSWARM_EDITION ?? '')
    .trim()
    .toLowerCase();
}

export function isEnterprise(): boolean {
  return readEdition() === 'enterprise';
}

export function isLocalDesktop(): boolean {
  const host =
    typeof window !== 'undefined'
      ? (window as Window & { __WORKSWARM_HYBRID_LOCAL__?: boolean })
      : (globalThis as { window?: { __WORKSWARM_HYBRID_LOCAL__?: boolean } }).window;
  return host?.__WORKSWARM_HYBRID_LOCAL__ === true;
}

/** Only the personal Web host publishes and serves WebUI extensions. */
export function supportsWebUIExtensions(): boolean {
  return !isEnterprise();
}

/** Enterprise deployment administration belongs to Manager, not User Web. */
export const ENTERPRISE_HIDDEN_NAV_ITEMS = [
  // connectorMarket is shown on enterprise user web (mcp.* over websocket).
  'rea',
  'appMarket',
  'experiments',
  'personalContext',
  'personalContextSettings',
  'updatepanel',
] as const;

/** Team list is an enterprise control-plane page. Personal edition keeps in-chat team mode. */
export const PERSONAL_HIDDEN_NAV_ITEMS = ['teams'] as const;
