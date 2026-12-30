import { useRef, useState } from 'react';
import { Check } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../../../components/ui';
import { Form, FormDialog, useForm, useFormState, type FormItem } from '../../../../components/form';
import { SettingsConfirmDialog } from '../../components';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { useSettingsFormDialogClose } from '../../services/useSettingsFormDialogClose';
import { validateVectorModelDraft, type VectorModelDraft } from './vectorModelConfig';
import {
  buildVectorDraftProbePayload,
  describeProbeOutcome,
  runProbePayloads,
  VECTOR_PROBE_OPERATION,
} from './mediaModelProbe';

export function VectorModelDialog({
  mode,
  initialValues,
  apiKeyConfigured,
  save,
  onClose,
}: {
  mode: 'add' | 'edit';
  initialValues: VectorModelDraft;
  apiKeyConfigured: boolean;
  save: (draft: VectorModelDraft) => Promise<void>;
  onClose: () => void;
}) {
  const testIdPrefix = 'settings-vector-model-dialog';
  const { t } = useTranslation();
  const { isConnected, request } = useSettingsServices();
  const form = useForm<VectorModelDraft>({ initialValues });
  useFormState(form);
  const busy = useRef(false);
  const probeRequestId = useRef(0);
  const [submitting, setSubmitting] = useState(false);
  const [testing, setTesting] = useState(false);
  const [probeStatus, setProbeStatus] = useState<{ success: boolean; message: string } | null>(null);
  const [saveError, setSaveError] = useState('');
  const { discardConfirmationOpen, requestClose, cancelDiscard, confirmDiscard } = useSettingsFormDialogClose({
    id: testIdPrefix,
    form,
    closeBlocked: submitting,
    onClose,
  });
  const items: FormItem<VectorModelDraft>[] = [
    {
      name: 'enabled',
      label: t('settingsPanel.vector.enabled'),
      component: 'switch',
      switchLabel: t('settingsPanel.vector.enabled'),
      description: t('settingsPanel.vector.enabledDescription'),
    },
    {
      name: 'base_url',
      label: t('settingsPanel.vector.baseUrl'),
      component: 'input',
      required: true,
      placeholder: t('settingsPanel.vector.baseUrlPlaceholder'),
    },
    {
      name: 'model',
      label: t('settingsPanel.vector.model'),
      component: 'input',
      required: true,
      placeholder: t('settingsPanel.vector.modelPlaceholder'),
    },
    {
      name: 'api_key',
      label: t('settingsPanel.vector.apiKey'),
      component: 'input',
      type: 'password',
      required: !apiKeyConfigured,
      placeholder: apiKeyConfigured
        ? t('settingsPanel.vector.apiKeyKeepPlaceholder')
        : t('settingsPanel.vector.apiKeyPlaceholder'),
      passwordVisibilityLabels: {
        show: t('settingsPanel.common.showValue'),
        hide: t('settingsPanel.common.hideValue'),
      },
    },
  ];
  const confirm = async () => {
    if (busy.current || !isConnected) return;
    const result = form.validate();
    if (!result.valid) return;
    busy.current = true;
    setSubmitting(true);
    setSaveError('');
    try {
      await save(result.values);
      onClose();
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : t('settingsPanel.feedback.saveFailed'));
    } finally {
      busy.current = false;
      setSubmitting(false);
    }
  };
  const testConnection = async () => {
    if (testing || !isConnected) return;
    const result = form.validate();
    if (!result.valid) return;
    const requestId = ++probeRequestId.current;
    setTesting(true);
    setProbeStatus(null);
    try {
      const outcome = await runProbePayloads(request, [{
        operation: VECTOR_PROBE_OPERATION,
        params: buildVectorDraftProbePayload(result.values),
      }]);
      if (requestId !== probeRequestId.current) return;
      setProbeStatus({ success: outcome.success, message: describeProbeOutcome(outcome, t) });
    } finally {
      if (requestId === probeRequestId.current) setTesting(false);
    }
  };
  return (
    <>
      <FormDialog
        open
        title={t(mode === 'add' ? 'settingsPanel.vector.add' : 'settingsPanel.vector.edit')}
        submitting={submitting}
        confirmDisabled={!isConnected || testing}
        confirmLabel={t('common.confirm')}
        cancelLabel={t('common.cancel')}
        secondaryAction={
          <Button
            size="sm"
            loading={testing}
            disabled={!isConnected || submitting || testing}
            onClick={() => void testConnection()}
            data-testid={`${testIdPrefix}-test-btn`}
          >
            {t('settingsPanel.models.testConnection')}
          </Button>
        }
        status={probeStatus ? (
          <div
            className={`settings-models__toast settings-models__toast--${probeStatus.success ? 'success' : 'error'}`}
            role={probeStatus.success ? 'status' : 'alert'}
            aria-live="polite"
            data-testid={`${testIdPrefix}-probe-status`}
            data-variant={probeStatus.success ? 'success' : 'error'}
          >
            {probeStatus.success ? <Check aria-hidden /> : null}
            <span>{probeStatus.message}</span>
          </div>
        ) : null}
        dialogClassName="settings-model-dialog"
        testIdPrefix={testIdPrefix}
        onConfirm={() => void confirm()}
        onCancel={requestClose}
      >
        <Form
          form={form}
          items={items}
          disabled={submitting || !isConnected}
          showOptional={false}
          optionalText={t('common.optional')}
          testIdPrefix={testIdPrefix}
          rules={Object.fromEntries(['base_url', 'model', 'api_key'].map((name) => [name, [{
            validator: (_value: unknown, draft: VectorModelDraft) => {
              const key = validateVectorModelDraft(draft, apiKeyConfigured)[name as keyof VectorModelDraft];
              return key ? t(key) : undefined;
            },
          }]]))}
        />
        {saveError ? (
          <div className="settings-page__error" role="alert" data-testid={`${testIdPrefix}-error`}>
            {saveError}
          </div>
        ) : null}
      </FormDialog>
      <SettingsConfirmDialog
        open={discardConfirmationOpen}
        title={t('settingsPanel.dialog.discardTitle')}
        message={t('settingsPanel.dialog.discardConfirm')}
        onConfirm={confirmDiscard}
        onCancel={cancelDiscard}
      />
    </>
  );
}
