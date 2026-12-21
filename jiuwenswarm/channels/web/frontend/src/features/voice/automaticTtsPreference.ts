// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useAuthStore } from '../../stores/authStore';

const STORAGE_KEY = 'jiuwenswarm.automatic-tts';
const CHANGE_EVENT = 'jiuwen:automatic-tts-changed';

function preferenceKey(): string {
  const userId = useAuthStore.getState().userId;
  return userId ? `${STORAGE_KEY}.account.${encodeURIComponent(userId)}` : STORAGE_KEY;
}

export function getAutomaticTtsEnabled(): boolean {
  try {
    return window.localStorage.getItem(preferenceKey()) === 'true';
  } catch {
    return false;
  }
}

export function setAutomaticTtsEnabled(enabled: boolean): void {
  const key = preferenceKey();
  if (enabled) window.localStorage.setItem(key, 'true');
  else window.localStorage.removeItem(key);
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

export function subscribeAutomaticTts(listener: () => void): () => void {
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === preferenceKey()) listener();
  };
  const unsubscribeAuth = useAuthStore.subscribe((state, previous) => {
    if (state.userId !== previous.userId) listener();
  });
  window.addEventListener(CHANGE_EVENT, listener);
  window.addEventListener('storage', onStorage);
  return () => {
    unsubscribeAuth();
    window.removeEventListener(CHANGE_EVENT, listener);
    window.removeEventListener('storage', onStorage);
  };
}
