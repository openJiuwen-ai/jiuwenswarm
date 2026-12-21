// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/** Browser-local boolean preference, disabled when the stored value is absent or inaccessible. */
export function createBrowserBooleanPreference(getKey: () => string) {
  const listeners = new Set<() => void>();

  const notify = () => listeners.forEach((listener) => listener());
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === getKey()) notify();
  };

  return {
    read(): boolean {
      try {
        return window.localStorage.getItem(getKey()) === 'true';
      } catch {
        return false;
      }
    },
    write(enabled: boolean): void {
      try {
        window.localStorage.setItem(getKey(), String(enabled));
      } finally {
        notify();
      }
    },
    subscribe(listener: () => void): () => void {
      if (listeners.size === 0) window.addEventListener('storage', onStorage);
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) window.removeEventListener('storage', onStorage);
      };
    },
  };
}
