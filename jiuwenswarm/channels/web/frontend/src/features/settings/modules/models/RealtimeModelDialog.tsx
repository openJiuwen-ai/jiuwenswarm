import { useTranslation } from 'react-i18next';
import { Form, FormDialog, useForm, useFormState, type FormItem } from '../../../../components/form';
import type { ModelConfigDialogExtension } from '../agent/modelConfigDialogExtension';
import { useSettingsFormDialogClose } from '../../services/useSettingsFormDialogClose';
import { useModelConfigSave } from '../../services/useModelConfigSave';
import { realtimeConnection, realtimeProviderLabel, realtimeProviderOptions } from '../../services/realtimeModelPresets';
import { SettingsConfirmDialog } from '../../components';
import type { MultimodalConnection } from '../../services/multimodalSettings';

export function RealtimeModelDialog({ initialConnection, extension, titleKey, save: saveConnection, onDraftChange, onClose }: {
  initialConnection: Partial<MultimodalConnection>; extension: ModelConfigDialogExtension; titleKey: string;
  save: (connection: MultimodalConnection) => Promise<void>;
  onDraftChange: (connection: MultimodalConnection) => void; onClose: () => void;
}) {
  const { t } = useTranslation();
  const form = useForm<MultimodalConnection>({ initialValues: realtimeConnection(initialConnection) });
  useFormState(form);
  const connection = form.getValues();
  const { submitting: saving, saveError: error, setSaveError: setError, persist } = useModelConfigSave(onClose);
  const { discardConfirmationOpen, requestClose, cancelDiscard, confirmDiscard } = useSettingsFormDialogClose({
    id: 'realtime-model-dialog', form, closeBlocked: saving, onClose, additionalChanges: extension.dirty,
  });
  const fields: FormItem<MultimodalConnection>[] = [
    {
      name: 'provider', label: t('settingsPanel.realtimeModel.provider'), component: 'select', required: true,
      options: realtimeProviderOptions,
      placeholder: realtimeProviderLabel(connection.provider),
      onChange: (provider) => {
        const next = realtimeConnection({ provider: String(provider) });
        form.setValues(next);
        onDraftChange(next);
        setError('');
      },
    },
    ...(['api_base', 'api_key', 'model_name', 'voice'] as const)
      .filter((field) => connection.provider !== 'vllm_omni_ws' || field !== 'voice')
      .map((field): FormItem<MultimodalConnection> => ({
        name: field, label: t(`settingsPanel.realtimeModel.${field}`), component: 'input',
        type: field === 'api_key' ? 'password' : 'text',
        required: field !== 'voice' && !(field === 'api_key' && connection.provider === 'vllm_omni_ws'),
        onChange: (value) => { onDraftChange({ ...form.getValues(), [field]: value }); setError(''); },
      })),
  ];
  const save = () => {
    setError('');
    const nextConnection = form.getValues();
    // Validate metadata before saving disables the fields and clears their errors.
    if (nextConnection.model_name.trim()) extension.onModelNameCommit(nextConnection.model_name);
    const metadataValid = extension.validate();
    const connectionValid = form.validate().valid;
    if (!metadataValid || !connectionValid) return;
    return persist(() => saveConnection(nextConnection));
  };
  return <>
  <FormDialog open title={t(titleKey)} onCancel={requestClose} dialogClassName="settings-model-dialog"
    testIdPrefix="settings-realtime-model-dialog"
    confirmLabel={t('common.save')} cancelLabel={t('common.cancel')}
    onConfirm={() => void save()} submitting={saving} confirmLoading={saving}
    status={error ? <div role="alert">{error}</div> : undefined}>
    {extension.render(saving)}
    <Form form={form} items={fields} disabled={saving} showOptional={false}
      rules={{
        api_base: [{ validator: (value) => String(value ?? '').trim() ? undefined : t('config.modelList.apiBaseRequired') }],
        api_key: [{ validator: (value) => connection.provider === 'vllm_omni_ws' || String(value ?? '').trim() ? undefined : t('config.modelList.apiKeyRequired') }],
        model_name: [{ validator: (value) => String(value ?? '').trim() ? undefined : t('config.modelList.modelNameRequired') }],
      }}
      optionalText={t('common.optional')} testIdPrefix="settings-realtime-connection" />
    {extension.renderDisplayName(saving)}
  </FormDialog>
  <SettingsConfirmDialog open={discardConfirmationOpen} title={t('settingsPanel.dialog.discardTitle')}
    message={t('settingsPanel.dialog.discardConfirm')} onConfirm={confirmDiscard} onCancel={cancelDiscard} />
  </>;
}
