import { useSyncExternalStore } from 'react';
import type { RuntimeOS } from '../../utils/frontendPlatform';

let reaFeatureEnabled = true;
const reaFeatureListeners = new Set<() => void>();

export function setREAFeatureEnabled(enabled: boolean): void {
  if (reaFeatureEnabled === enabled) return;
  reaFeatureEnabled = enabled;
  reaFeatureListeners.forEach((listener) => listener());
}

export function isREAFeatureEnabled(): boolean {
  return reaFeatureEnabled;
}

function subscribeREAFeatureEnabled(listener: () => void): () => void {
  reaFeatureListeners.add(listener);
  return () => {
    reaFeatureListeners.delete(listener);
  };
}

export function useREAFeatureEnabled(): boolean {
  return useSyncExternalStore(
    subscribeREAFeatureEnabled,
    isREAFeatureEnabled,
    isREAFeatureEnabled,
  );
}

export function normalizeREAEnabled(value: unknown): boolean {
  if (typeof value === 'boolean') return value;
  if (value === undefined || value === null || value === '') return reaFeatureEnabled;
  const text = String(value)
    .trim()
    .toLowerCase();
  return !['0', 'false', 'no', 'off'].includes(text);
}

export function isREAPlatformSupported(runtimeOS: RuntimeOS): boolean {
  return runtimeOS !== 'linux';
}
