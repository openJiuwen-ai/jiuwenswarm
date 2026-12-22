/**
 * 工作台首屏外观：工作台第一次展示前就要准备好的页内槽位。
 * 这两个槽位不依赖工作台配置，宿主在允许进入工作台后立即开放它们；其余槽位仍按各自的条件初始化。
 */

import { APPEARANCE_SLOT_ID } from './preparation.ts';
import { backgroundAsset, type WebUIAppearanceSnapshot } from './appearance.ts';

export const BACKGROUND_SLOT_ID = 'application.background';

/** The page slots the workbench shows first. */
export const LOOK_SLOTS: ReadonlySet<string> = new Set([APPEARANCE_SLOT_ID, BACKGROUND_SLOT_ID]);

export function isLookSlot(slot: string | undefined): boolean {
  return slot !== undefined && LOOK_SLOTS.has(slot);
}

/**
 * The pictures the workbench shows on its first screen, read from the appearance the Runtime has in
 * effect: the mascot, the brand spots and the surface backgrounds. A picture that was replaced is not
 * among them. The avatars of replies and team members are not on it; they load when they appear.
 */
export function lookImages(appearance: WebUIAppearanceSnapshot | null): string[] {
  const urls = new Set<string>();
  const { mascot, identity, colors } = appearance?.parts ?? {};
  if (mascot?.value.src) urls.add(mascot.value.src);
  // An animation that starts when the page appears shows its first picture at once.
  if (mascot?.value.playOn === 'enter' && mascot.value.hoverSrc) urls.add(mascot.value.hoverSrc);
  if (identity?.value.logo) urls.add(identity.value.logo);
  if (identity?.value.sidebarLogo) urls.add(identity.value.sidebarLogo);
  for (const surface of Object.values(colors?.value.surfaces ?? {})) {
    // The image is already a published address here; the package path check is for manifests.
    const image = surface.backgroundImage && backgroundAsset(surface.backgroundImage, () => true);
    if (image) urls.add(image);
  }
  return [...urls];
}

export type PictureTasks = Map<string, { ready: Promise<void>; cancel: () => void }>;

/** One gate owns these decodes. Replacing a URL cancels only its private preloader, never a displayed image. */
export function preloadImages(urls: readonly string[], pending: PictureTasks = new Map()): Promise<void[]> {
  const selected = new Set(urls);
  for (const [url, task] of pending) {
    if (selected.has(url)) continue;
    pending.delete(url);
    task.cancel();
  }
  return Promise.all(
    urls.map((url) => {
      const known = pending.get(url);
      if (known) return known.ready;
      let cancel = () => {};
      const ready = new Promise<void>((resolve) => {
        const image = new Image();
        if (typeof image.decode !== 'function') {
          resolve();
          return;
        }
        image.src = url;
        cancel = () => {
          image.removeAttribute?.('src');
          resolve();
        };
        image.decode().then(resolve, () => resolve());
      })
        .catch((error) => {
          console.warn('WebUI picture preparation failed', error);
        })
        .finally(() => {
          cancel = () => {};
        });
      pending.set(url, { ready, cancel: () => cancel() });
      return ready;
    }),
  );
}
