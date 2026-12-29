import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Loading, toast } from '../../../components/ui';
import type { SettingValue, SettingsSource } from '../registry/types';
import { useMultimodalSettings } from './useMultimodalSettings';
import { MULTIMODAL_CAPABILITIES, multimodalModelOptions, type MultimodalCapability } from './multimodalSettings';
import { useSettingsServices } from './SettingsServicesProvider';
import { serializeConfigSettingValue } from './settingsSourceContract';
import { useSettingsConfig } from './useSettingsConfig';
import { applyBrowserDisplaySettings, browserDisplayRevision } from '../../desktopBrowserDisplay';
import { usePersonalContextStore } from '../../../stores/personalContextStore';
import { parseContextCapacity } from '../modules/personalContext/capacitySetting';
import {
  maintenanceSettingValues,
  parseMaintenanceUpdate,
} from '../modules/personalContext/maintenanceSettings';
import { PersonalContextVisionSettings, personalContextVisionModelOptions } from './personalContextVisionSettings';
import { useSessionStore } from '../../../stores/sessionStore';
import {
  getAutomaticTtsEnabled,
  setAutomaticTtsEnabled,
  subscribeAutomaticTts,
} from '../../voice/automaticTtsPreference';

export type SettingsSourceOption = { value: SettingValue; label: string; title?: string; icon?: ReactNode };

export type SettingsSourceController = {
  loading?: boolean;
  optionsFor?: (key: string) => readonly SettingsSourceOption[];
  feedbackFor?: (key: string) => { message: string; error?: boolean } | undefined;
  requiresConfiguration?: (key: string) => boolean;
  values: Readonly<Record<string, unknown>>;
  savingKeys: ReadonlySet<string>;
  save: (
    updates: Record<string, SettingValue>,
    operation: string,
    options?: { optimistic?: boolean },
  ) => Promise<unknown>;
  patchLocal: (updates: Record<string, unknown>) => void;
};

const SettingsSourceContext = createContext<SettingsSourceController | null>(null);

export function SettingsControllerProvider({ value, children }: { value: SettingsSourceController; children: ReactNode }) {
  return <SettingsSourceContext.Provider value={value}>{children}</SettingsSourceContext.Provider>;
}

export function useSettingsSource(): SettingsSourceController {
  const value = useContext(SettingsSourceContext);
  if (!value) throw new Error('Settings item requires a module settings source');
  return value;
}

function addSavingKeys(current: ReadonlySet<string>, keys: readonly string[]): Set<string> {
  return new Set([...current, ...keys]);
}

function removeSavingKeys(current: ReadonlySet<string>, keys: readonly string[]): Set<string> {
  const next = new Set(current);
  keys.forEach((key) => next.delete(key));
  return next;
}

function ConfigSourceProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { config, setConfig, loading, error, save: saveConfig } = useSettingsConfig();
  const [savingKeys, setSavingKeys] = useState<ReadonlySet<string>>(() => new Set());

  const save = useCallback(
    async (updates: Record<string, SettingValue>, operation: string, options?: { optimistic?: boolean }) => {
      const serialized = Object.fromEntries(
        Object.entries(updates).map(([key, value]) => [key, serializeConfigSettingValue(value)]),
      );
      const keys = Object.keys(serialized);
      const previous = Object.fromEntries(keys.map((key) => [key, config[key]]));
      setSavingKeys((current) => addSavingKeys(current, keys));
      const optimistic = options?.optimistic !== false;
      const visible = { ...serialized };
      delete visible.moa_jev_api_key;
      delete visible.moa_jev_api_key_clear;
      if (optimistic) setConfig((current) => ({ ...current, ...visible }));
      try {
        return await saveConfig(serialized, operation);
      } catch (saveError) {
        if (optimistic) {
          setConfig((current) => {
            const next = { ...current };
            Object.keys(visible).forEach((key) => {
              if (previous[key] === undefined) delete next[key];
              else next[key] = previous[key];
            });
            return next;
          });
        }
        throw saveError;
      } finally {
        setSavingKeys((current) => removeSavingKeys(current, keys));
      }
    },
    [config, saveConfig, setConfig],
  );
  const patchLocal = useCallback(
    (updates: Record<string, unknown>) => setConfig((current) => ({ ...current, ...updates })),
    [setConfig],
  );
  const value = useMemo<SettingsSourceController>(
    () => ({ values: config, savingKeys, save, patchLocal }),
    [config, patchLocal, save, savingKeys],
  );

  if (loading)
    return (
      <div className="settings-page__loading" data-testid="settings-source-loading" data-variant="config">
        <Loading aria-label={t('common.loading')} />
      </div>
    );
  if (error)
    return (
      <div className="settings-page__error" role="alert" data-testid="settings-source-error" data-variant="config">
        {error}
      </div>
    );
  return <SettingsSourceContext.Provider value={value}>{children}</SettingsSourceContext.Provider>;
}

type BrowserDecisionMode = 'llm' | 'shadow' | 'hybrid';
type BrowserDecisionProvider = 'openrouter' | 'typesafe' | 'custom';

type BrowserSettingsState = {
  chrome_path: string;
  headless: boolean;
  decision_mode: BrowserDecisionMode;
  decision_provider: BrowserDecisionProvider;
  decision_model: string;
  decision_display_name: string;
  decision_api_base: string;
  // Read-only: path.get reports whether the provider's key is set, never the key.
  jev_key_configured: boolean;
};

const BROWSER_DECISION_MODES: readonly unknown[] = ['llm', 'shadow', 'hybrid'];
const BROWSER_DECISION_PROVIDERS: readonly unknown[] = ['openrouter', 'typesafe', 'custom'];

function normalizeBrowserState(value: Record<string, unknown> | undefined): BrowserSettingsState {
  return {
    chrome_path: typeof value?.chrome_path === 'string' ? value.chrome_path : '',
    headless: value?.headless === undefined ? true : value.headless === true,
    decision_mode: BROWSER_DECISION_MODES.includes(value?.decision_mode)
      ? (value?.decision_mode as BrowserDecisionMode)
      : 'llm',
    decision_provider: BROWSER_DECISION_PROVIDERS.includes(value?.decision_provider)
      ? (value?.decision_provider as BrowserDecisionProvider)
      : 'typesafe',
    jev_key_configured: value?.jev_key_configured === true,
    decision_model: typeof value?.decision_model === 'string' ? value.decision_model : '',
    decision_display_name: typeof value?.decision_display_name === 'string' ? value.decision_display_name : '',
    decision_api_base: typeof value?.decision_api_base === 'string' ? value.decision_api_base : '',
  };
}

function BrowserSourceProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { isConnected, request, saveQueue } = useSettingsServices();
  const [values, setValues] = useState<BrowserSettingsState>(() => normalizeBrowserState(undefined));
  const [savingKeys, setSavingKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const requestId = useRef(0);

  useEffect(() => {
    if (!isConnected) {
      setLoading(false);
      return undefined;
    }
    const id = ++requestId.current;
    const displayRevision = browserDisplayRevision();
    setLoading(true);
    setError('');
    void request<Record<string, unknown>>('path.get')
      .then((payload) => {
        if (id === requestId.current) {
          setValues(normalizeBrowserState(payload));
          void applyBrowserDisplaySettings(payload, displayRevision);
        }
      })
      .catch((loadError) => {
        if (id === requestId.current)
          setError(loadError instanceof Error ? loadError.message : t('browser.errors.loadPath'));
      })
      .finally(() => {
        if (id === requestId.current) setLoading(false);
      });
    return () => {
      requestId.current += 1;
    };
  }, [isConnected, request, t]);

  const save = useCallback(
    async (updates: Record<string, SettingValue>, operation: string) => {
      const keys = Object.keys(updates);
      const previous = values;
      const next = normalizeBrowserState({ ...values, ...updates });
      setValues(next);
      setError('');
      setSavingKeys((current) => addSavingKeys(current, keys));
      try {
        const result = await saveQueue.enqueue(operation, () =>
          request<Record<string, unknown>>('path.set', {
            ...next,
            // Only the Jev dialog edits these fields; unrelated saves must not reset them.
            decision_model: updates.decision_model,
            decision_display_name: updates.decision_display_name,
            decision_api_base: updates.decision_api_base,
          }, { timeoutMs: 600_000 }),
        );
        setValues((current) => normalizeBrowserState({ ...current, ...result }));
        await applyBrowserDisplaySettings(result);
        return result;
      } catch (saveError) {
        setValues((current) =>
          normalizeBrowserState({
            ...current,
            ...Object.fromEntries(keys.map((key) => [key, previous[key as keyof BrowserSettingsState]])),
          }),
        );
        throw saveError;
      } finally {
        setSavingKeys((current) => removeSavingKeys(current, keys));
      }
    },
    [request, saveQueue, t, values],
  );
  const patchLocal = useCallback((updates: Record<string, unknown>) => {
    setValues((current) => normalizeBrowserState({ ...current, ...updates }));
  }, []);
  const value = useMemo<SettingsSourceController>(
    () => ({ values, savingKeys, save, patchLocal }),
    [patchLocal, save, savingKeys, values],
  );

  if (loading)
    return (
      <div className="settings-page__loading" data-testid="settings-source-loading" data-variant="browser">
        <Loading aria-label={t('common.loading')} />
      </div>
    );
  if (error)
    return (
      <div className="settings-page__error" role="alert" data-testid="settings-source-error" data-variant="browser">
        {error}
      </div>
    );
  return <SettingsSourceContext.Provider value={value}>{children}</SettingsSourceContext.Provider>;
}

function LocaleSourceProvider({ children }: { children: ReactNode }) {
  const { i18n } = useTranslation();
  const { request, saveQueue } = useSettingsServices();
  const [language, setLanguage] = useState(i18n.language.startsWith('zh') ? 'zh' : 'en');
  const [savingKeys, setSavingKeys] = useState<ReadonlySet<string>>(() => new Set());

  const save = useCallback(
    async (updates: Record<string, SettingValue>, operation: string) => {
      if (Object.keys(updates).length !== 1 || typeof updates.preferred_language !== 'string') {
        throw new Error('Locale settings source only accepts preferred_language');
      }
      const next = updates.preferred_language;
      if (next !== 'zh' && next !== 'en') throw new Error(`Unsupported settings language: ${next}`);
      const previous = language;
      setLanguage(next);
      setSavingKeys(new Set(['preferred_language']));
      try {
        await i18n.changeLanguage(next);
        return await saveQueue.enqueue(operation, () => request('locale.set_conf', { preferred_language: next }));
      } catch (saveError) {
        setLanguage(previous);
        await i18n.changeLanguage(previous);
        throw saveError;
      } finally {
        setSavingKeys(new Set());
      }
    },
    [i18n, language, request, saveQueue],
  );
  const patchLocal = useCallback((updates: Record<string, unknown>) => {
    if (updates.preferred_language === 'zh' || updates.preferred_language === 'en') {
      setLanguage(updates.preferred_language);
    }
  }, []);
  const value = useMemo<SettingsSourceController>(
    () => ({ values: { preferred_language: language }, savingKeys, save, patchLocal }),
    [language, patchLocal, save, savingKeys],
  );
  return <SettingsSourceContext.Provider value={value}>{children}</SettingsSourceContext.Provider>;
}

function MultimodalSourceProvider({ children }: { children: ReactNode }) {
  const { snapshot, store } = useMultimodalSettings();
  const [savingKeys, setSavingKeys] = useState<ReadonlySet<string>>(() => new Set());
  const values = useMemo(() => Object.fromEntries(MULTIMODAL_CAPABILITIES.flatMap((tool) => [
    [`${tool}_enabled`, snapshot?.tools[tool].enabled ?? false],
    [`${tool}_model_id`, snapshot?.tools[tool].model_id ?? ''],
  ])), [snapshot]);
  const save = useCallback(async (updates: Record<string, SettingValue>) => {
    // A row writes one tool. Binding and enabled are submitted together when
    // present; the server owns automatic selection, confirmation and projection.
    const tool = MULTIMODAL_CAPABILITIES.find((id) => `${id}_enabled` in updates || `${id}_model_id` in updates);
    if (!tool) throw new Error('Unknown multimodal setting');
    const params: Record<string, unknown> = { tool_id: tool };
    if (`${tool}_enabled` in updates) params.enabled = updates[`${tool}_enabled`];
    if (`${tool}_model_id` in updates) params.model_id = updates[`${tool}_model_id`];
    const keys = [`${tool}_enabled`, `${tool}_model_id`];
    setSavingKeys((current) => addSavingKeys(current, keys));
    try {
      return await store.write('tools.update', params);
    } finally {
      setSavingKeys((current) => removeSavingKeys(current, keys));
    }
  }, [store]);
  const controller = useMemo<SettingsSourceController>(() => ({
    values,
    savingKeys: snapshot ? savingKeys : new Set(Object.keys(values)),
    save,
    patchLocal: () => undefined,
    requiresConfiguration: (key) => !snapshot?.tools[key.replace(/_enabled$/, '') as MultimodalCapability]?.model_id,
    optionsFor: (key) => {
      const tool = key.replace(/_model_id$/, '') as MultimodalCapability;
      return multimodalModelOptions(snapshot?.models ?? [], tool);
    },
  }), [save, savingKeys, snapshot, values]);
  return <SettingsSourceContext.Provider value={controller}>{children}</SettingsSourceContext.Provider>;
}

function PersonalContextSourceProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { request, isConnected } = useSettingsServices();
  const models = useSessionStore((state) => state.chatAvailableModels);
  const store = useMemo(() => new PersonalContextVisionSettings(request), [request]);
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);
  useEffect(() => { if (isConnected) void store.load(); }, [isConnected, store]);
  const config = usePersonalContextStore((state) => state.config);
  const pending = usePersonalContextStore((state) => state.pendingWrites);
  const setMaxContextSize = usePersonalContextStore((state) => state.setMaxContextSize);
  const setKnowledgeMaintenance = usePersonalContextStore((state) => state.setKnowledgeMaintenance);
  const setAgentUseEnabled = usePersonalContextStore((state) => state.setAgentUseEnabled);
  const save = useCallback(async (updates: Record<string, SettingValue>) => {
    if (Object.hasOwn(updates, 'agent_use_enabled')) {
      await setAgentUseEnabled(updates.agent_use_enabled === true);
      return;
    }
    const maintenance = parseMaintenanceUpdate(updates);
    if (maintenance === null) throw new Error(t('personalContext.maintenance.invalidSettings'));
    if (maintenance !== undefined) return setKnowledgeMaintenance(maintenance);
    if (!Object.hasOwn(updates, 'max_context_size_mb')) return store.save(updates);
    const size = parseContextCapacity(updates.max_context_size_mb);
    if (Object.keys(updates).length !== 1 || size === null) {
      throw new Error(t('settingsPanel.fields.max_context_size_mb.invalid'));
    }
    await setMaxContextSize(size);
  }, [setAgentUseEnabled, setMaxContextSize, setKnowledgeMaintenance, store, t]);
  const controller = useMemo<SettingsSourceController>(() => ({
    values: {
      ...state.values, ...state.pending, ...maintenanceSettingValues(config),
      max_context_size_mb: config.max_context_size_mb ?? 50,
      agent_use_enabled: config.agent_use_enabled,
    },
    savingKeys: new Set([
      ...Object.keys(pending).filter((key) => pending[key]),
      ...(state.loading ? ['vision_model_ref'] : Object.keys(state.pending)),
    ]),
    save,
    patchLocal: () => undefined,
    optionsFor: (key) => {
      if (key !== 'vision_model_ref') return [];
      const options = [{ value: '', label: t('personalContext.vision.none') }, ...personalContextVisionModelOptions(models)];
      const selected = state.values.vision_model_ref;
      if (typeof selected === 'string' && selected && !options.some((option) => option.value === selected)) {
        options.push({ value: selected, label: t('personalContext.vision.unavailable') });
      }
      return options;
    },
    feedbackFor: (key) => state.feedback?.key === key ? {
      message: (state.feedback.state === 'error'
        ? state.feedback.code === 'REQUEST_TIMEOUT' ? t('network.requestTimeout') : state.feedback.message || t('personalContext.vision.failed')
        : t(`personalContext.vision.${state.feedback.state}`))
        + (state.feedback.unconfirmed ? ` ${t('personalContext.vision.unconfirmed')}` : ''),
      error: state.feedback.state === 'error',
    } : undefined,
  }), [config, models, pending, save, state, t]);
  return <SettingsSourceContext.Provider value={controller}>{children}</SettingsSourceContext.Provider>;
}

function ModelResponseLanguageSourceProvider({ children }: { children: ReactNode }) {
  const { request, saveQueue, isConnected } = useSettingsServices();
  const [language, setLanguage] = useState('auto');
  const [visible, setVisible] = useState(false);
  const [savingKeys, setSavingKeys] = useState<ReadonlySet<string>>(() => new Set());

  useEffect(() => {
    if (!isConnected) {
      setVisible(false);
      return;
    }
    let cancelled = false;
    void request<Record<string, unknown>>('locale.get_conf', {}).then((payload) => {
      if (cancelled) return;
      const value = payload?.model_response_language;
      if (value !== 'auto' && value !== 'zh' && value !== 'en') {
        setVisible(false);
        return;
      }
      setLanguage(value);
      setVisible(true);
    }).catch(() => {
      if (!cancelled) setVisible(false);
    });
    return () => {
      cancelled = true;
    };
  }, [isConnected, request]);

  const save = useCallback(async (updates: Record<string, SettingValue>, operation: string) => {
    if (Object.keys(updates).length !== 1 || typeof updates.model_response_language !== 'string') {
      throw new Error('Model response language source only accepts model_response_language');
    }
    const next = updates.model_response_language;
    if (next !== 'auto' && next !== 'zh' && next !== 'en') {
      throw new Error(`Unsupported model response language: ${next}`);
    }
    const previous = language;
    setLanguage(next);
    setSavingKeys(new Set(['model_response_language']));
    try {
      return await saveQueue.enqueue(operation, () => request('locale.set_conf', { model_response_language: next }));
    } catch (saveError) {
      setLanguage(previous);
      throw saveError;
    } finally {
      setSavingKeys(new Set());
    }
  }, [language, request, saveQueue]);
  const patchLocal = useCallback((updates: Record<string, unknown>) => {
    const next = updates.model_response_language;
    if (next === 'auto' || next === 'zh' || next === 'en') setLanguage(next);
  }, []);
  const value = useMemo<SettingsSourceController>(
    () => ({ values: { model_response_language: language }, savingKeys, save, patchLocal }),
    [language, patchLocal, save, savingKeys],
  );
  if (!visible) return null;
  return <SettingsSourceContext.Provider value={value}>{children}</SettingsSourceContext.Provider>;
}

function VoicePlaybackSourceProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const enabled = useSyncExternalStore(subscribeAutomaticTts, getAutomaticTtsEnabled, () => false);
  const controller = useMemo<SettingsSourceController>(() => ({
    values: { automatic_tts_enabled: enabled },
    savingKeys: new Set(),
    async save(updates) {
      const next = updates.automatic_tts_enabled;
      if (typeof next !== 'boolean') throw new Error('Automatic TTS preference must be a boolean');
      try {
        setAutomaticTtsEnabled(next);
      } catch (error) {
        toast.open({ content: t('settingsPanel.feedback.saveFailed'), variant: 'error' });
        throw error;
      }
    },
    patchLocal: () => undefined,
  }), [enabled, t]);
  return <SettingsControllerProvider value={controller}>{children}</SettingsControllerProvider>;
}

export function SettingsSourceProvider({ source, children }: { source?: SettingsSource; children: ReactNode }) {
  if (source === 'config') return <ConfigSourceProvider>{children}</ConfigSourceProvider>;
  if (source === 'browser') return <BrowserSourceProvider>{children}</BrowserSourceProvider>;
  if (source === 'locale') return <LocaleSourceProvider>{children}</LocaleSourceProvider>;
  if (source === 'multimodal') return <MultimodalSourceProvider>{children}</MultimodalSourceProvider>;
  if (source === 'personalContext') return <PersonalContextSourceProvider>{children}</PersonalContextSourceProvider>;
  if (source === 'modelResponseLanguage') return <ModelResponseLanguageSourceProvider>{children}</ModelResponseLanguageSourceProvider>;
  if (source === 'voicePlayback') return <VoicePlaybackSourceProvider>{children}</VoicePlaybackSourceProvider>;
  return children;
}
