// AbortSignal.any is not available on the minimum supported Chromium version.
const combined = new WeakMap<AbortSignal, WeakMap<AbortSignal, AbortSignal>>();

export function combineSignals(first: AbortSignal, second: AbortSignal): AbortSignal {
  if (first === second || first.aborted) return first;
  if (second.aborted) return second;
  const children = combined.get(first) ?? new WeakMap<AbortSignal, AbortSignal>();
  const existing = children.get(second);
  if (existing) return existing;
  const controller = new AbortController();
  const options = { once: true, signal: controller.signal };
  first.addEventListener('abort', () => controller.abort(first.reason), options);
  second.addEventListener('abort', () => controller.abort(second.reason), options);
  children.set(second, controller.signal);
  combined.set(first, children);
  return controller.signal;
}
