import { useCallback, useEffect, useRef, useState } from 'react';
import { Check } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { settingsActionIcons } from '../../../../assets/settings';
import { Button, Loading, Tag } from '../../../../components/ui';
import { SettingsConfirmDialog, SettingsSection } from '../../components';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { useMultimodalSettings } from '../../services/useMultimodalSettings';
import { multimodalErrorDetails, multimodalProviderLabel, type MultimodalCapability, type MultimodalModel, type PublicMultimodalModel } from '../../services/multimodalSettings';
import { MultimodalModelDialog } from './MultimodalModelDialog';
import { multimodalErrorMessage, MultimodalReferenceMessage, MultimodalSettingsFeedback } from './MultimodalSettingsFeedback';
import {
  buildStoredMediaProbePayload,
  describeProbeOutcome,
  probeOperationsForCapabilities,
  runProbePayloads,
} from './mediaModelProbe';

type Deletion = { model: PublicMultimodalModel; tools: MultimodalCapability[] };

export function MultimodalModelsSettings({ disabled = false }: { disabled?: boolean }) {
  const { t } = useTranslation();
  const { isConnected, request } = useSettingsServices();
  const { snapshot, saving, loading, store } = useMultimodalSettings();
  const [dialog, setDialog] = useState<{ model?: MultimodalModel } | null>(null);
  const [opening, setOpening] = useState(false);
  const [deletion, setDeletion] = useState<Deletion | null>(null);
  const [error, setError] = useState('');
  const [testingModelId, setTestingModelId] = useState<string | null>(null);
  const [probeToast, setProbeToast] = useState<{ success: boolean; message: string } | null>(null);
  const probeRequestId = useRef(0);
  const probeToastTimer = useRef<number | null>(null);
  const blocked = disabled || !isConnected || saving || loading || opening || !snapshot || testingModelId !== null;
  useEffect(() => () => {
    if (probeToastTimer.current !== null) window.clearTimeout(probeToastTimer.current);
  }, []);
  const showProbeToast = useCallback((toast: { success: boolean; message: string }) => {
    if (probeToastTimer.current !== null) window.clearTimeout(probeToastTimer.current);
    setProbeToast(toast);
    probeToastTimer.current = window.setTimeout(() => setProbeToast(null), 4000);
  }, []);
  const testModel = async (model: PublicMultimodalModel) => {
    const operations = probeOperationsForCapabilities(model.capabilities);
    if (!operations.length) return;
    const requestId = ++probeRequestId.current;
    setTestingModelId(model.model_id);
    try {
      const outcome = await runProbePayloads(request, operations.map((operation) => ({
        operation,
        params: buildStoredMediaProbePayload(model.model_id, operation),
      })));
      if (requestId !== probeRequestId.current) return;
      showProbeToast({ success: outcome.success, message: describeProbeOutcome(outcome, t) });
    } finally {
      if (requestId === probeRequestId.current) setTestingModelId(null);
    }
  };
  const edit = async (modelId: string) => {
    setOpening(true);
    setError('');
    try {
      const result = await store.getModel(modelId);
      setDialog({ model: result.model });
    } catch (error) {
      setError(multimodalErrorMessage(error, t));
      void store.load(true);
    } finally {
      setOpening(false);
    }
  };
  const remove = async () => {
    if (!deletion) return;
    setError('');
    try {
      await store.write('models.delete', { model_id: deletion.model.model_id, confirmed_tools: deletion.tools });
      setDeletion(null);
    } catch (error) {
      setError(multimodalErrorMessage(error, t));
      const details = multimodalErrorDetails(error);
      if (details.code === 'MM_CONFIRM_REQUIRED' && details.affected_tools) {
        setDeletion({ ...deletion, tools: details.affected_tools });
        void store.load(true);
      }
    }
  };
  return <>
    <MultimodalSettingsFeedback />
    <SettingsSection separatedRows title={t('settingsPanel.multimodal.tab')} action={
      <>
        <Button variant="primary" disabled={blocked} onClick={() => setDialog({})}
          data-testid="settings-multimodal-add-btn">{t('settingsPanel.models.addModel')}</Button>
      </>
    }>
      {loading && !snapshot ? <Loading /> : null}
      {error && !deletion ? <div className="settings-page__error" role="alert" data-testid="settings-multimodal-list-error">{error}</div> : null}
      {snapshot && snapshot.models.length === 0 ? <div className="settings-models__empty" data-testid="settings-multimodal-empty">
        <p data-testid="settings-multimodal-empty-title">{t('settingsPanel.multimodal.empty')}</p>
        <p data-testid="settings-multimodal-empty-description">{t('settingsPanel.multimodal.emptyDescription')}</p>
      </div> : null}
      <div className="settings-models__list" data-testid="settings-multimodal-model-list" aria-busy={saving || undefined}>
        {snapshot?.models.map((model) => <article key={model.model_id} className="settings-model-card settings-model-card--no-logo"
          data-testid="settings-multimodal-model-card" data-variant={model.model_id}>
          <div className="settings-model-card__copy">
            <div className="settings-model-card__title-row">
              <h3 data-testid="settings-multimodal-model-name">{model.display_name}</h3>
              <Tag variant="neutral" data-testid="settings-multimodal-model-purpose">{t(`settingsPanel.multimodal.${model.purpose}`)}</Tag>
            </div>
            <p data-testid="settings-multimodal-model-metadata">{[multimodalProviderLabel(model, t), model.model_name].filter(Boolean).join(' · ')}</p>
            <p data-testid="settings-multimodal-model-capabilities">{model.capabilities.map((tool) => t(`settingsPanel.multimodal.tools.${tool}`)).join(t('settingsPanel.multimodal.separator'))}</p>
          </div>
          <div className="settings-model-card__actions">
            {probeOperationsForCapabilities(model.capabilities).length ? (
              <Button icon={<settingsActionIcons.test aria-hidden />} disabled={blocked}
                loading={testingModelId === model.model_id}
                aria-label={t('settingsPanel.models.testConnection')}
                title={t('settingsPanel.models.testConnection')}
                onClick={() => void testModel(model)} data-testid="settings-multimodal-test-btn"
                data-variant={model.model_id} />
            ) : null}
            <Button icon={<settingsActionIcons.edit aria-hidden />} disabled={blocked} aria-label={t('common.modify')}
              title={t('common.modify')} onClick={() => void edit(model.model_id)} data-testid="settings-multimodal-edit-btn" />
            <Button icon={<settingsActionIcons.delete aria-hidden />} disabled={blocked} aria-label={t('common.delete')}
              title={t('common.delete')} onClick={() => { setError(''); setDeletion({ model, tools: model.references }); }}
              data-testid="settings-multimodal-delete-btn" />
          </div>
        </article>)}
      </div>
    </SettingsSection>
    {dialog ? <MultimodalModelDialog {...dialog} onClose={() => setDialog(null)} /> : null}
    <SettingsConfirmDialog open={deletion !== null} title={t('settingsPanel.multimodal.deleteTitle')}
      message={<MultimodalReferenceMessage tools={deletion?.tools ?? []} operation="delete" />}
      confirming={saving} error={error || undefined} confirmVariant="danger" confirmLabel={t('settingsPanel.multimodal.confirmDelete')}
      onConfirm={() => void remove()} onCancel={() => { if (!saving) { setDeletion(null); setError(''); } }} />
    {probeToast ? (
      <div
        className={`settings-models__toast settings-models__toast--${probeToast.success ? 'success' : 'error'}`}
        role={probeToast.success ? 'status' : 'alert'}
        aria-live="polite"
        data-testid="settings-multimodal-probe-toast"
        data-variant={probeToast.success ? 'success' : 'error'}
      >
        {probeToast.success ? <Check aria-hidden /> : null}
        <span>{probeToast.message}</span>
      </div>
    ) : null}
  </>;
}
