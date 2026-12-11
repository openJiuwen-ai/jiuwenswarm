import { useCallback, useEffect, useRef, useState } from 'react';
import type { SettingValue } from '../registry/types';
import { SETTINGS_CONFIG_CHANGED_EVENT } from './settingsContract';
import { useSettingsServices } from './SettingsServicesProvider';
import type { SettingsSaveQueue } from './SettingsSaveQueue';
import type { SettingsRequest } from './settingsContract';

type ConfirmedSettings = { values?: Record<string, unknown>; revision: number };
const confirmedSettings = new WeakMap<SettingsSaveQueue, WeakMap<SettingsRequest, Map<string, ConfirmedSettings>>>();

function confirmedSource(queue: SettingsSaveQueue, request: SettingsRequest, key: string): ConfirmedSettings {
  let requests = confirmedSettings.get(queue);
  if (!requests) { requests = new WeakMap(); confirmedSettings.set(queue, requests); }
  let sources = requests.get(request);
  if (!sources) { sources = new Map(); requests.set(request, sources); }
  let source = sources.get(key);
  if (!source) { source = { revision: 0 }; sources.set(key, source); }
  return source;
}

/** Adapt a settings RPC to the shared queue, reconnect and refresh contract. */
export function useRpcSettingsSource(getMethod: string, updateMethod: string, fields: Readonly<Record<string, string>>) {
  const { request, isConnected, saveQueue } = useSettingsServices();
  const confirmed = confirmedSource(saveQueue, request, JSON.stringify([getMethod, updateMethod, fields]));
  const [local, setLocal] = useState(() => ({ source: confirmed, values: confirmed.values ?? {} }));
  const drafts = useRef({ source: confirmed, values: {} as Record<string, unknown> });
  const values = local.source === confirmed ? local.values : confirmed.values ?? {};
  const mergeLocal = useCallback((updates: Record<string, unknown>) => setLocal((current) => ({
    source: confirmed,
    values: { ...(current.source === confirmed ? current.values : confirmed.values), ...updates,
      ...(drafts.current.source === confirmed ? drafts.current.values : {}) },
  })), [confirmed]);
  const patchLocal = useCallback((updates: Record<string, unknown>) => {
    drafts.current = { source: confirmed,
      values: { ...(drafts.current.source === confirmed ? drafts.current.values : {}), ...updates } };
    mergeLocal(updates);
  }, [confirmed, mergeLocal]);
  const [savingKeys, setSavingKeys] = useState<ReadonlySet<string>>(new Set());
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(!confirmed.values);
  const revision = useRef(0);
  const mounted = useRef(false);
  const refresh = useCallback(async (preserveError = false) => {
    if (!isConnected) return;
    const current = ++revision.current;
    const confirmedRevision = confirmed.revision;
    try {
      const payload = await request<{ values: Record<string, unknown> }>(getMethod, {});
      if (!mounted.current || current !== revision.current || confirmedRevision !== confirmed.revision) return;
      const next = Object.fromEntries(Object.entries(fields).map(([key, remote]) => [key, payload.values[remote] ?? '']));
      confirmed.values = next;
      setLocal({ source: confirmed,
        values: { ...next, ...(drafts.current.source === confirmed ? drafts.current.values : {}) } });
      if (!preserveError) setError('');
    } catch (cause) {
      if (mounted.current && current === revision.current) {
        setLocal((previous) => previous.source === confirmed
          ? previous : { source: confirmed, values: confirmed.values ?? {} });
        if (!preserveError) setError(String(cause));
      }
    } finally {
      if (mounted.current && current === revision.current) setLoading(false);
    }
  }, [confirmed, fields, getMethod, isConnected, request]);
  useEffect(() => {
    if (drafts.current.source !== confirmed) drafts.current = { source: confirmed, values: {} };
    mounted.current = true;
    setLoading(!confirmed.values);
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
    ++confirmed.revision;
    const savingDrafts = drafts.current;
    setSavingKeys((current) => new Set([...current, ...Object.keys(updates)]));
    try {
      await saveQueue.enqueue(operation, () => request(updateMethod, { values: remote }));
      ++confirmed.revision;
      confirmed.values = { ...confirmed.values, ...updates };
      if (drafts.current.source === confirmed && savingDrafts.source === confirmed) {
        const remaining = { ...drafts.current.values };
        for (const key of Object.keys(updates)) {
          if (Object.is(remaining[key], savingDrafts.values[key])) delete remaining[key];
        }
        drafts.current = { source: confirmed, values: remaining };
      }
      if (mounted.current) { mergeLocal(updates); setError(''); }
      window.dispatchEvent(new window.Event(SETTINGS_CONFIG_CHANGED_EVENT));
    } catch (cause) {
      if (mounted.current) { setError(String(cause)); void refresh(true); }
      throw cause;
    } finally {
      if (mounted.current) {
        setLoading(false);
        setSavingKeys((current) => new Set([...current].filter((key) => !(key in updates))));
      }
    }
  }, [confirmed, fields, mergeLocal, refresh, request, saveQueue, updateMethod]);
  return { values, savingKeys, save, patchLocal,
    loading: !confirmed.values && (loading || local.source !== confirmed), error };
}
