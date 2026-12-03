import { createContext, useContext, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../../../components/ui';
import { SettingItemRenderer } from '../../components/SettingItemRenderer';
import { SettingsControllerProvider, type SettingsSourceController } from '../../services/SettingsSourceProvider';
import { useMultimodalSettings } from '../../services/useMultimodalSettings';
import { webRequest } from '../../../../services/webClient';
import { ScreenSharingSetting } from '../voice/ScreenSharingSetting';
import { MultimodalModelDialog } from '../models/MultimodalModelDialog';
import { settingsActionIcons } from '../../../../assets/settings';
import { CheckCircle2, LoaderCircle } from 'lucide-react';
import qwenLogo from '../../../../assets/providers/qwen.svg';
import doubaoLogo from '../../../../assets/providers/doubao.svg';

const DuplexModelContext = createContext<{ select: (id: string) => Promise<void>; test: () => void; disabled: boolean; testing: boolean; connected: boolean; connectionError: string; error: string } | null>(null);
function AddRealtimeModel({ onClose }: { onClose: () => void }) {
  const context = useContext(DuplexModelContext)!;
  return <MultimodalModelDialog defaultPurpose="realtime" onClose={onClose} onSaved={context.select} />;
}
function TestRealtimeConnection() {
  const { t } = useTranslation();
  const context = useContext(DuplexModelContext)!;
  return <>
    {context.connected ? <CheckCircle2 className="video-duplex-model-settings__connected"
      aria-label={t('settingsPanel.voice.connectionSuccess')} data-testid="settings-voice-connection-success" /> : null}
    <Button variant="quiet" size="sm"
    icon={context.testing ? <LoaderCircle className="chat-input-btn-icon--spin" aria-hidden /> : <settingsActionIcons.test aria-hidden />}
    title={t('settingsPanel.voice.testConnection')} aria-label={t('settingsPanel.voice.testConnection')}
    disabled={context.disabled} onClick={context.test} data-testid="settings-voice-test-connection" />
  </>;
}

function DuplexConnectionError() {
  const context = useContext(DuplexModelContext)!;
  return context.connectionError ? <div className="video-duplex-model-settings__error" role="alert"
    data-testid="settings-voice-connection-error">{context.connectionError}</div> : null;
}
function DuplexSettingsError() {
  const context = useContext(DuplexModelContext)!;
  return context.error ? <div role="alert" className="settings-page__error">{context.error}</div> : null;
}

export function VideoDuplexModelSettings({ disabled = false, enabled, onEnabledChange }: {
  disabled?: boolean; enabled: boolean;
  onEnabledChange: (enabled: boolean) => Promise<void>;
  onConfigured?: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const { snapshot } = useMultimodalSettings();
  const [selected, setSelected] = useState('');
  const [language, setLanguage] = useState('match');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [testing, setTesting] = useState(false);
  const [connected, setConnected] = useState(false);
  const [connectionError, setConnectionError] = useState('');
  useEffect(() => {
    let active = true;
    void webRequest<{ values: { realtime_model_id?: string; reply_language?: string } }>('video.duplex.settings.get', {})
      .then((payload) => { if (active) { setSelected(payload.values.realtime_model_id || ''); setLanguage(payload.values.reply_language || 'match'); } })
      .catch((cause) => { if (active) setError(String(cause)); });
    return () => { active = false; };
  }, []);
  const models = snapshot?.models.filter((model) => model.purpose === 'realtime') ?? [];
  async function selectModel(modelId: string) {
    setSaving(true);
    setError('');
    try {
      await webRequest('video.duplex.settings.update', { values: { realtime_model_id: modelId } });
      setSelected(modelId);
      setConnected(false);
      setConnectionError('');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t('settingsPanel.feedback.saveFailed'));
      throw cause;
    } finally {
      setSaving(false);
    }
  }
  const controller: SettingsSourceController = {
    values: { realtime_model_id: selected, realtime_reply_language: language, task_full_duplex_enabled: enabled },
    savingKeys: saving ? new Set(['realtime_model_id', 'realtime_reply_language']) : new Set(),
    optionsFor: () => models.map((model) => ({ value: model.model_id, label: model.display_name, icon: <img src={model.provider === 'doubao' ? doubaoLogo : qwenLogo} alt="" aria-hidden data-testid="settings-video-duplex-model-icon" /> })),
    patchLocal: () => undefined,
    save: async (updates) => {
      if ('task_full_duplex_enabled' in updates) return onEnabledChange(Boolean(updates.task_full_duplex_enabled));
      if ('realtime_model_id' in updates) return selectModel(String(updates.realtime_model_id));
      setSaving(true);
      try {
        await webRequest('video.duplex.settings.update', { values: { reply_language: updates.realtime_reply_language } });
        setLanguage(String(updates.realtime_reply_language));
      } catch (cause) { setError(String(cause)); throw cause; }
      finally { setSaving(false); }
    },
  };
  const testConnection = () => {
    setConnectionError('');
    setConnected(false);
    setTesting(true);
    void webRequest('video.duplex.settings.test', {}, { timeoutMs: 20000 })
      .then(() => setConnected(true))
      .catch(() => setConnectionError(t('settingsPanel.voice.connectionFailed'))).finally(() => setTesting(false));
  };
  return <DuplexModelContext.Provider value={{ select: selectModel, test: testConnection, disabled: disabled || saving || testing || !models.some((model) => model.model_id === selected), testing, connected, connectionError, error }}>
    <SettingsControllerProvider value={controller}>
    <SettingItemRenderer disabled={disabled || saving || testing}
      item={{ id: 'duplex-enabled', component: 'switch', key: 'task_full_duplex_enabled', optimistic: false,
        subItems: { show: 'when-parent-checked', disabled: 'when-parent-unchecked', items: [
          { id: 'duplex-model', component: 'select', key: 'realtime_model_id', options: [], optionsFromSource: true,
            placeholderKey: 'settingsPanel.realtimeModel.select', configure: AddRealtimeModel, controlSuffix: TestRealtimeConnection },
          { id: 'duplex-connection-error', component: 'custom', render: DuplexConnectionError },
          { id: 'duplex-reply-language', component: 'select', key: 'realtime_reply_language', options: [
            { value: 'match', labelKey: 'settingsPanel.videoDuplex.replyLanguageMatch' },
            { value: 'zh-CN', labelKey: 'settingsPanel.videoDuplex.replyLanguageZhCN' },
            { value: 'en', labelKey: 'settingsPanel.videoDuplex.replyLanguageEn' },
          ] },
          { id: 'screen-sharing', component: 'custom', render: ScreenSharingSetting },
          { id: 'duplex-settings-error', component: 'custom', render: DuplexSettingsError },
        ] },
      }} />
    </SettingsControllerProvider>
  </DuplexModelContext.Provider>;
}
