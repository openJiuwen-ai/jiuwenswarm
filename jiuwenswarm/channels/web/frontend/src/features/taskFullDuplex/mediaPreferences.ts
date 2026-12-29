import { useSyncExternalStore } from 'react';
import { createBrowserBooleanPreference } from '../../utils/browserBooleanPreference';

const STORAGE_KEY = 'jiuwen.taskFullDuplex.screenSharing';
const screenSharingPreference = createBrowserBooleanPreference(() => STORAGE_KEY);

export function isTaskDuplexScreenSharingEnabled(): boolean {
  return screenSharingPreference.read();
}

export function setTaskDuplexScreenSharingEnabled(enabled: boolean): void {
  try {
    screenSharingPreference.write(enabled);
  } catch {
    // Browser storage can be disabled; sharing remains opt-in for each start.
  }
}

export function useTaskDuplexScreenSharingEnabled(): boolean {
  return useSyncExternalStore(
    screenSharingPreference.subscribe,
    isTaskDuplexScreenSharingEnabled,
    () => false,
  );
}
