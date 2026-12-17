import { useRef, useState, type ChangeEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../../../components/ui';
import { SettingRow } from '../../components';
import type { SettingsCustomItemProps } from '../../registry/types';
import { useSettingsServices } from '../../services/SettingsServicesProvider';

type VoiceCatalogResponse = {
  success: boolean;
  voices?: Array<{ name: string; voice_id: string; languages: string[] }>;
};

export function VoiceCatalogSetting({ disabled }: SettingsCustomItemProps) {
  const { t } = useTranslation();
  const { isConnected, request } = useSettingsServices();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [uploading, setUploading] = useState(false);
  const [feedback, setFeedback] = useState<{ success: boolean; message: string } | null>(null);

  const upload = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || disabled || !isConnected || uploading) return;
    setUploading(true);
    setFeedback(null);
    try {
      const response = await request<VoiceCatalogResponse>(
        'tts.voice_catalog.upload',
        { content: await file.text() },
        { timeoutMs: 30_000 },
      );
      if (!response.success) {
        throw new Error(t('settingsPanel.voice.catalogFailed'));
      }
      setFeedback({
        success: true,
        message: t('settingsPanel.voice.catalogSuccess', { count: response.voices?.length ?? 0 }),
      });
    } catch (error) {
      setFeedback({
        success: false,
        message: error instanceof Error ? error.message : t('settingsPanel.voice.catalogFailed'),
      });
    } finally {
      setUploading(false);
    }
  };

  return (
    <SettingRow
      title={<span data-testid="settings-voice-catalog-title">{t('settingsPanel.voice.catalogTitle')}</span>}
      description={
        <span data-testid="settings-voice-catalog-description">
          {t('settingsPanel.voice.catalogDescription')}
        </span>
      }
      subSettings={feedback ? (
        <div
          className={feedback.success ? 'p-4 text-sm text-text-secondary' : 'settings-page__error'}
          role={feedback.success ? 'status' : 'alert'}
          data-testid="settings-voice-catalog-feedback"
          data-variant={feedback.success ? 'success' : 'error'}
        >
          {feedback.message}
        </div>
      ) : undefined}
    >
      <input
        ref={inputRef}
        type="file"
        accept=".yaml,.yml,.json,text/yaml,application/yaml,application/json"
        hidden
        onChange={(event) => void upload(event)}
        data-testid="settings-voice-catalog-input"
      />
      <Button
        disabled={disabled || !isConnected || uploading}
        loading={uploading}
        onClick={() => inputRef.current?.click()}
        data-testid="settings-voice-catalog-upload-btn"
      >
        {t(uploading ? 'settingsPanel.voice.catalogUploading' : 'settingsPanel.voice.catalogButton')}
      </Button>
    </SettingRow>
  );
}
