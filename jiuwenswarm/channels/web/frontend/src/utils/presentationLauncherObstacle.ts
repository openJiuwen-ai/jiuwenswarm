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
