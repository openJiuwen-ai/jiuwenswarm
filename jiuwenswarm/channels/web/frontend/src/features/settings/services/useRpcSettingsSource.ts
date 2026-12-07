import { useCallback, useEffect, useRef, useState } from 'react';
import type { SettingValue } from '../registry/types';
import { SETTINGS_CONFIG_CHANGED_EVENT } from './settingsContract';
import { useSettingsServices } from './SettingsServicesProvider';

/** Adapt a settings RPC to the shared queue, reconnect and refresh contract. */
export function useRpcSettingsSource(getMethod: string, updateMethod: string, fields: Readonly<Record<string, string>>) {
  const { request, isConnected, saveQueue } = useSettingsServices();
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [savingKeys, setSavingKeys] = useState<ReadonlySet<string>>(new Set());
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const revision = useRef(0);
  const mounted = useRef(false);
  const refresh = useCallback(async () => {
    if (!isConnected) return;
    const current = ++revision.current;
    try {
      const payload = await request<{ values: Record<string, unknown> }>(getMethod, {});
      if (!mounted.current || current !== revision.current) return;
      setValues(Object.fromEntries(Object.entries(fields).map(([key, remote]) => [key, payload.values[remote] ?? ''])));
      setError('');
    } catch (cause) {
      if (mounted.current && current === revision.current) setError(String(cause));
    } finally {
      if (mounted.current && current === revision.current) setLoading(false);
    }
  }, [fields, getMethod, isConnected, request]);
  useEffect(() => {
    mounted.current = true;
    void refresh();
    const changed = () => { void refresh(); };
    window.addEventListener(SETTINGS_CONFIG_CHANGED_EVENT, changed);
    return () => { mounted.current = false; ++revision.current; window.removeEventListener(SETTINGS_CONFIG_CHANGED_EVENT, changed); };
  }, [refresh]);
  const save = useCallback(async (updates: Record<string, SettingValue>, operation: string) => {
    const remote = Object.fromEntries(Object.entries(updates).map(([key, value]) => {
      if (!fields[key]) throw new Error(`Unknown RPC setting: ${key}`);
      return [fields[key], value];
    }));
    ++revision.current;
    setSavingKeys((current) => new Set([...current, ...Object.keys(updates)]));
    try {
      await saveQueue.enqueue(operation, () => request(updateMethod, { values: remote }));
      if (mounted.current) { setValues((current) => ({ ...current, ...updates })); setError(''); }
      window.dispatchEvent(new window.Event(SETTINGS_CONFIG_CHANGED_EVENT));
    } catch (cause) {
      if (mounted.current) setError(String(cause));
      throw cause;
    } finally {
      if (mounted.current) setSavingKeys((current) => new Set([...current].filter((key) => !(key in updates))));
    }
  }, [fields, request, saveQueue, updateMethod]);
  return { values, savingKeys, save, patchLocal: (updates: Record<string, unknown>) => setValues((current) => ({ ...current, ...updates })), loading, error };
}
