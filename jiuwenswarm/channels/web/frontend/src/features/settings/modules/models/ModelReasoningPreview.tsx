import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { ModelReasoningProfile } from '../../../../types';
import { useSettingsServices } from '../../services/SettingsServicesProvider';

export function ModelReasoningPreview({
  profile,
  modelProvider,
  error,
}: {
  profile: ModelReasoningProfile;
  modelProvider: 'OpenAI' | 'Anthropic';
  error?: string;
}) {
  const { t } = useTranslation();
  const { request } = useSettingsServices();
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<string | null>(null);
  const { template, level, value } = profile;

  useEffect(() => {
    setPreview(null);
    if (!open || error) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        // Only the protocol and mapping are needed. Never send connection details or credentials.
        const { reasoning_params: params } = await request<{ reasoning_params: Record<string, unknown> }>(
          'config.validate_model',
          { operation: 'preview_reasoning', model_provider: modelProvider, reasoning_profile: { template, level, value } },
          { timeoutMs: 10_000 },
        );
        if (cancelled) return;
        if (!params || typeof params !== 'object' || Array.isArray(params)) throw new Error('INVALID_PREVIEW');
        setPreview(JSON.stringify(params, null, 2));
      } catch {
        if (!cancelled) setPreview('');
      }
    }, 200);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, error, modelProvider, template, level, value, request]);

  return (
    <details
      className="settings-model-dialog__reasoning-preview"
      data-testid="settings-model-dialog-reasoning-preview"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary data-testid="settings-model-dialog-reasoning-preview-toggle">
        {t('settingsPanel.models.reasoning.preview')}
      </summary>
      {open ? (
        <pre aria-live="polite" data-testid="settings-model-dialog-reasoning-preview-content">
          {error || (preview === null
            ? t('settingsPanel.models.reasoning.loading')
            : preview || t('settingsPanel.models.reasoning.previewFailed'))}
        </pre>
      ) : null}
    </details>
  );
}
