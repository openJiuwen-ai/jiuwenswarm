import { useLayoutEffect, type RefObject } from 'react';

/**
 * Agreement between the application-form floating launcher and page controls.
 *
 * A control that must not be covered by the launcher marks its root with
 * `data-presentation-launcher-avoid` and calls
 * `notifyPresentationLauncherObstacles()` on mount, unmount, and resize so the
 * launcher can re-measure its default corner.
 */

export const PRESENTATION_LAUNCHER_AVOID_ATTRIBUTE = 'data-presentation-launcher-avoid';

export const PRESENTATION_LAUNCHER_OBSTACLE_EVENT = 'jiuwen-presentation-launcher-obstacles';

export function notifyPresentationLauncherObstacles(): void {
  if (typeof window === 'undefined') return;
  // Use the window's constructor so JSDOM and iframe realms accept the event.
  window.dispatchEvent(new window.Event(PRESENTATION_LAUNCHER_OBSTACLE_EVENT));
}

export function subscribePresentationLauncherObstacles(handler: () => void): () => void {
  if (typeof window === 'undefined') return () => {};
  window.addEventListener(PRESENTATION_LAUNCHER_OBSTACLE_EVENT, handler);
  return () => window.removeEventListener(PRESENTATION_LAUNCHER_OBSTACLE_EVENT, handler);
}

export function usePresentationLauncherObstacle(ref: RefObject<HTMLElement>): void {
  useLayoutEffect(() => {
    notifyPresentationLauncherObstacles();
    const element = ref.current;
    const observer = element && typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(notifyPresentationLauncherObstacles)
      : null;
    if (element) observer?.observe(element);
    return () => {
      observer?.disconnect();
      // Layout cleanup runs before React removes the obstacle from the DOM.
      queueMicrotask(notifyPresentationLauncherObstacles);
    };
  }, [ref]);
}
