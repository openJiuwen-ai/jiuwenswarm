// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useAuthStore } from '../../stores/authStore';
import { createBrowserBooleanPreference } from '../../utils/browserBooleanPreference';

const STORAGE_KEY = 'jiuwenswarm.automatic-tts';

function preferenceKey(): string {
  const userId = useAuthStore.getState().userId;
  return userId ? `${STORAGE_KEY}.account.${encodeURIComponent(userId)}` : STORAGE_KEY;
}

const automaticTtsPreference = createBrowserBooleanPreference(preferenceKey);

export function getAutomaticTtsEnabled(): boolean {
  return automaticTtsPreference.read();
}

export function setAutomaticTtsEnabled(enabled: boolean): void {
  automaticTtsPreference.write(enabled);
}

export function subscribeAutomaticTts(listener: () => void): () => void {
  const unsubscribePreference = automaticTtsPreference.subscribe(listener);
  const unsubscribeAuth = useAuthStore.subscribe((state, previous) => {
    if (state.userId !== previous.userId) listener();
  });
  return () => {
    unsubscribeAuth();
    unsubscribePreference();
  };
}
