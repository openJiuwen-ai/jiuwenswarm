// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useEffect, useRef, useState, type ChangeEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../../../components/ui';
import { SettingRow } from '../../components';
import type { SettingsCustomItemProps } from '../../registry/types';
import { useSettingsServices } from '../../services/SettingsServicesProvider';

type VoiceCatalogResponse = {
  success: boolean;
  path?: string;
  configured?: boolean;
  voices?: Array<{ name: string; voice_id: string; languages: string[] }>;
  error?: string;
};

const CATALOG_FORMAT = `voices:
  - name: Anna
    voice_id: provider-voice-id
    languages: [en, zh-CN]
    description: Steady female voice
    models: [provider-model]`;

export function VoiceCatalogSetting({ disabled }: SettingsCustomItemProps) {
  const { t } = useTranslation();
  const { isConnected, request } = useSettingsServices();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [catalog, setCatalog] = useState<VoiceCatalogResponse | null>(null);
  const [uploading, setUploading] = useState(false);
  const [feedback, setFeedback] = useState<{ success: boolean; message: string } | null>(null);

  useEffect(() => {
    if (!isConnected) return;
    let cancelled = false;
    void request<VoiceCatalogResponse>('tts.voice_catalog.get', {}, { timeoutMs: 30_000 })
      .then((response) => {
        if (!cancelled) setCatalog(response);
      })
      .catch(() => {
        if (!cancelled) setCatalog(null);
      });
    return () => {
      cancelled = true;
    };
  }, [isConnected, request]);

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
        throw new Error(response.error || t('settingsPanel.voice.catalogFailed'));
      }
      setCatalog(response);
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
        <span data-testid="settings-voice-catalog-description">{t('settingsPanel.voice.catalogDescription')}</span>
      }
      subSettings={
        <div className="space-y-3" data-testid="settings-voice-catalog-details">
          <div className="text-xs text-text-secondary">
            <span>{t('settingsPanel.voice.catalogPath')}: </span>
            <code className="break-all" data-testid="settings-voice-catalog-path">
              {catalog?.path || '—'}
            </code>
          </div>
          {catalog?.error ? (
            <div className="settings-page__error" role="alert" data-testid="settings-voice-catalog-error">
              {catalog.error}
            </div>
          ) : null}
          {catalog && catalog.configured === false ? (
            <div className="text-xs text-text-secondary" data-testid="settings-voice-catalog-empty">
              {t('settingsPanel.voice.catalogNotConfigured')}
            </div>
          ) : null}
          <div>
            <div className="mb-1 text-xs text-text-secondary">{t('settingsPanel.voice.catalogFormat')}</div>
            <pre
              className="m-0 overflow-x-auto whitespace-pre-wrap break-words rounded border border-border bg-card p-3 text-xs"
              data-testid="settings-voice-catalog-format"
            >
              {CATALOG_FORMAT}
            </pre>
          </div>
          {feedback ? (
            <div
              className={feedback.success ? 'p-4 text-sm text-text-secondary' : 'settings-page__error'}
              role={feedback.success ? 'status' : 'alert'}
              data-testid="settings-voice-catalog-feedback"
              data-variant={feedback.success ? 'success' : 'error'}
            >
              {feedback.message}
            </div>
          ) : null}
        </div>
      }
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
