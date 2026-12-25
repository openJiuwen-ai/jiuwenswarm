import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { settingsActionIcons } from '../../../../assets/settings';
import { Button, Loading, Switch, Tag } from '../../../../components/ui';
import { SettingsConfirmDialog, SettingsSection } from '../../components';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { useSettingsConfig } from '../../services/useSettingsConfig';
import { toConfigBoolean } from '../../services/settingsContract';
import { VectorModelDialog } from './VectorModelDialog';
import {
  buildVectorModelClearUpdates,
  buildVectorModelUpdates,
  createVectorModelDraft,
  hasVectorModel,
  parseVectorModelConfig,
  VECTOR_MODEL_MAX_MODELS,
  type VectorModelDraft,
} from './vectorModelConfig';

export function VectorModelSettings({ disabled = false }: { disabled?: boolean }) {
  const { t } = useTranslation();
  const { isConnected } = useSettingsServices();
  const { config, loading, error, save: saveConfigFields } = useSettingsConfig();
  const [dialogMode, setDialogMode] = useState<'add' | 'edit' | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const model = parseVectorModelConfig(config);
  const configured = hasVectorModel(model);
  const blocked = disabled || !isConnected || loading || Boolean(error) || busy;
  const saveDraft = async (draft: VectorModelDraft) => {
    await saveConfigFields(
      buildVectorModelUpdates(draft, dialogMode === 'edit' && model.api_key_configured),
      'settingsPanel.vector.configTitle',
    );
  };
  const toggleEnabled = async (checked: boolean) => {
    setBusy(true);
    setActionError('');
    try {
      await saveConfigFields({ embed_enabled: toConfigBoolean(checked) }, 'settingsPanel.vector.configTitle');
    } catch (saveError) {
      setActionError(saveError instanceof Error ? saveError.message : t('settingsPanel.feedback.saveFailed'));
    } finally {
      setBusy(false);
    }
  };
  const confirmDelete = async () => {
    setBusy(true);
    setActionError('');
    try {
      await saveConfigFields(buildVectorModelClearUpdates(), 'settingsPanel.vector.configTitle');
      setDeleting(false);
    } catch (deleteError) {
      setActionError(deleteError instanceof Error ? deleteError.message : t('settingsPanel.feedback.saveFailed'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <SettingsSection
        title={t('settingsPanel.vector.tab')}
        description={t('settingsPanel.vector.tabHelp')}
        separatedRows
        action={
          <Button
            variant="primary"
            disabled={blocked || configured}
            title={configured ? t('settingsPanel.vector.maxReached') : undefined}
            onClick={() => { setActionError(''); setDialogMode('add'); }}
            data-testid="settings-vector-model-add-btn"
          >
            {t('settingsPanel.vector.add')}
          </Button>
        }
      >
        {loading && !Object.keys(config).length ? <Loading /> : null}
        {error ? (
          <div className="settings-page__error" role="alert" data-testid="settings-vector-model-load-error">
            {error}
          </div>
        ) : null}
        {!error && !loading && !configured ? (
          <div className="settings-models__empty" data-testid="settings-vector-model-empty">
            <p data-testid="settings-vector-model-empty-title">{t('settingsPanel.vector.empty')}</p>
            <p data-testid="settings-vector-model-empty-description">
              {t('settingsPanel.vector.emptyDescription')}
            </p>
          </div>
        ) : null}
        {actionError && !deleting ? (
          <div className="settings-page__error" role="alert" data-testid="settings-vector-model-error">
            {actionError}
          </div>
        ) : null}
        {configured ? (
          <div className="settings-models__list" data-testid="settings-vector-model-list" aria-busy={busy || undefined}>
            <article className="settings-model-card settings-model-card--no-logo" data-testid="settings-vector-model-card">
              <div className="settings-model-card__copy">
                <div className="settings-model-card__title-row">
                  <h3 title={model.model} data-testid="settings-vector-model-name">{model.model}</h3>
                  <Tag
                    variant={model.enabled ? 'success' : 'neutral'}
                    data-testid="settings-vector-model-status"
                  >
                    {t(model.enabled ? 'settingsPanel.vector.enabledStatus' : 'settingsPanel.vector.disabledStatus')}
                  </Tag>
                </div>
                <p title={model.base_url} data-testid="settings-vector-model-metadata">{model.base_url}</p>
              </div>
              <div className="settings-model-card__actions">
                <Switch
                  checked={model.enabled}
                  disabled={blocked}
                  aria-label={t('settingsPanel.vector.enabled')}
                  onChange={(checked) => void toggleEnabled(checked)}
                  data-testid="settings-vector-model-enabled-switch"
                />
                <Button
                  icon={<settingsActionIcons.edit aria-hidden />}
                  aria-label={t('common.modify')}
                  title={t('common.modify')}
                  disabled={blocked}
                  onClick={() => { setActionError(''); setDialogMode('edit'); }}
                  data-testid="settings-vector-model-edit-btn"
                />
                <Button
                  variant="quiet"
                  icon={<settingsActionIcons.delete aria-hidden />}
                  aria-label={t('common.delete')}
                  title={t('common.delete')}
                  disabled={blocked}
                  onClick={() => { setActionError(''); setDeleting(true); }}
                  data-testid="settings-vector-model-delete-btn"
                />
              </div>
            </article>
            <p className="settings-vector-model__limit">
              {t('settingsPanel.vector.limitHint', { count: VECTOR_MODEL_MAX_MODELS })}
            </p>
          </div>
        ) : null}
      </SettingsSection>
      {dialogMode ? (
        <VectorModelDialog
          mode={dialogMode}
          initialValues={dialogMode === 'add'
            ? { enabled: true, base_url: '', model: '', api_key: '' }
            : createVectorModelDraft(model)}
          apiKeyConfigured={dialogMode === 'edit' && model.api_key_configured}
          save={saveDraft}
          onClose={() => setDialogMode(null)}
        />
      ) : null}
      <SettingsConfirmDialog
        open={deleting}
        title={t('settingsPanel.vector.deleteTitle')}
        message={t('settingsPanel.vector.deleteMessage')}
        confirming={busy}
        error={actionError || undefined}
        confirmLabel={t('common.delete')}
        confirmVariant="danger"
        onConfirm={() => void confirmDelete()}
        onCancel={() => { if (!busy) { setDeleting(false); setActionError(''); } }}
      />
    </>
  );
}
