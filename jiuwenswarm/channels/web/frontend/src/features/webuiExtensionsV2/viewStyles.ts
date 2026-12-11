import type { ExtensionView } from './extensionSdkTypes';

interface ViewFont {
  readonly family: string;
  readonly url: string;
  readonly weight: number;
}

export interface ViewStyles {
  readonly css: string;
  readonly fonts: readonly ViewFont[];
}

export function readViewStyles(view: ExtensionView, assetUrl: (path: string) => string): ViewStyles | undefined {
  if (view.styleSheet === undefined && view.fonts === undefined) return undefined;
  if (typeof view.styleSheet !== 'string' || !view.styleSheet.trim() || view.styleSheet.length > 65536) {
    throw new Error('Expected a WebUI view stylesheet of at most 65536 characters');
  }
  const fonts = view.fonts === undefined ? [] : view.fonts;
  if (!Array.isArray(fonts) || fonts.length > 16) throw new Error('Invalid WebUI view fonts');
  const faces = new Set<string>();
  return Object.freeze({
    css: view.styleSheet,
    fonts: Object.freeze(fonts.map((font) => {
      if (!font || typeof font.family !== 'string' || !/^[a-z][a-z0-9-]{0,63}$/.test(font.family)
        || typeof font.src !== 'string' || !font.src.endsWith('.woff2')
        || !Number.isInteger(font.weight) || font.weight < 1 || font.weight > 1000) {
        throw new Error('Invalid WebUI view font');
      }
      const key = font.family + ':' + font.weight;
      if (faces.has(key)) throw new Error('Duplicate WebUI view font');
      faces.add(key);
      return Object.freeze({ family: font.family, url: assetUrl(font.src), weight: font.weight });
    })),
  });
}
