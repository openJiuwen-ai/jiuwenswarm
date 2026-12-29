import { getPortalDocument } from './portalDocument';

const STYLE_ID = 'workswarm-portal-surface';
const HOST_ATTRIBUTES = [
  'data-theme', 'data-color-mode', 'data-webui-appearance', 'data-webui-background', 'data-webui-surface',
];

/**
 * Let a theme background show through the Portal page. The Portal is a separate document that paints its own opaque
 * page and sidebar, so the frame's surface alone is not enough. Memory rows and the calendar have no color of their
 * own and get the card surface, so that their text does not sit on the picture. Dialogs, inputs and tooltips read
 * --color-surface-content, which stays opaque. Without a theme background, or in dark mode (the Portal only has dark
 * text), the Portal keeps its own colors.
 */
export function applyPortalSurface(frame: HTMLIFrameElement | null): void {
  const portal = frame && getPortalDocument(frame);
  if (!portal) return;
  const existing = portal.getElementById(STYLE_ID);
  const host = document.documentElement;
  const { webuiSurface, webuiBackground, colorMode } = host.dataset;
  if (webuiSurface !== 'translucent' || webuiBackground !== 'active' || colorMode === 'dark') {
    existing?.remove();
    return;
  }
  const computed = window.getComputedStyle(host);
  const surface = (name: string) => computed.getPropertyValue(name).trim();
  const style = existing ?? portal.createElement('style');
  style.id = STYLE_ID;
  style.textContent = [
    `:root{background:transparent;--color-sidebar-surface:${surface('--color-sidebar-surface')}}`,
    `.memory-row,.calendar-panel{background:${surface('--color-surface-card')}}`,
  ].join('\n');
  if (!style.isConnected) portal.head.append(style);
}

/** Call the listener after the host theme, its background or its panel opacity changes. */
export function watchHostSurface(listener: () => void): () => void {
  const observer = new window.MutationObserver(listener);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: HOST_ATTRIBUTES });
  return () => observer.disconnect();
}
