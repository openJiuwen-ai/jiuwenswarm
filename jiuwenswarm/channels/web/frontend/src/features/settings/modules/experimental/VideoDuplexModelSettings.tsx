import { createContext, useContext, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../../../components/ui';
import { SettingItemRenderer } from '../../components/SettingItemRenderer';
import { SettingsControllerProvider, type SettingsSourceController } from '../../services/SettingsSourceProvider';
import { useMultimodalSettings } from '../../services/useMultimodalSettings';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { useRpcSettingsSource } from '../../services/useRpcSettingsSource';
import { realtimeProviderIcon } from '../../services/realtimeModelPresets';
import { ScreenSharingSetting } from '../voice/ScreenSharingSetting';
import { MultimodalModelDialog } from '../models/MultimodalModelDialog';
import { settingsActionIcons } from '../../../../assets/settings';
import { CheckCircle2, LoaderCircle } from 'lucide-react';

const REALTIME_FIELDS = { realtime_model_id: 'realtime_model_id', realtime_reply_language: 'reply_language' };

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
}) {
  const { t } = useTranslation();
  const { snapshot, error: modelsError } = useMultimodalSettings();
  const { request } = useSettingsServices();
  const source = useRpcSettingsSource('video.duplex.settings.get', 'video.duplex.settings.update', REALTIME_FIELDS);
  const selected = String(source.values.realtime_model_id ?? '');
  const loading = source.loading || (!snapshot && !modelsError);
  const saving = loading || source.savingKeys.size > 0;
  const error = source.error;
  const [testing, setTesting] = useState(false);
  const [connected, setConnected] = useState(false);
  const [connectionError, setConnectionError] = useState('');
  const models = snapshot?.models.filter((model) => model.purpose === 'realtime') ?? [];
  async function selectModel(modelId: string) {
    await source.save({ realtime_model_id: modelId }, 'realtime-model-selection');
    setConnected(false);
    setConnectionError('');
  }
  const controller: SettingsSourceController = {
    ...source,
    loading,
    values: { ...source.values, task_full_duplex_enabled: enabled },
    optionsFor: () => models.map((model) => ({ value: model.model_id, label: model.display_name, icon: realtimeProviderIcon(model.provider) })),
    save: async (updates, operation) => {
      if ('task_full_duplex_enabled' in updates) return onEnabledChange(Boolean(updates.task_full_duplex_enabled));
      if ('realtime_model_id' in updates) return selectModel(String(updates.realtime_model_id));
      return source.save(updates, operation);
    },
  };
  const testConnection = () => {
    setConnectionError('');
    setConnected(false);
    setTesting(true);
    void request('video.duplex.settings.test', {}, { timeoutMs: 20000 })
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
