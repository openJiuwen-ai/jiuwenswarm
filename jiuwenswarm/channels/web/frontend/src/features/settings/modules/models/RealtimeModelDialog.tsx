import { useState, type ReactNode } from 'react';
import qwenLogo from '../../../../assets/providers/qwen.svg';
import doubaoLogo from '../../../../assets/providers/doubao.svg';
import { useTranslation } from 'react-i18next';
import { Form, FormDialog, useForm, useFormState, type FormItem } from '../../../../components/form';
import { ModelConfigSaveCancelled } from '../agent/modelConfigDialogExtension';
import type { MultimodalConnection } from '../../services/multimodalSettings';

export function RealtimeModelDialog({ initialConnection, metadata, displayName, titleKey, save: saveConnection, onDraftChange, onClose }: {
  initialConnection: Partial<MultimodalConnection>; metadata: ReactNode; displayName: ReactNode; titleKey: string;
  save: (connection: MultimodalConnection) => Promise<void>;
  onDraftChange: (connection: MultimodalConnection) => void; onClose: () => void;
}) {
  const { t } = useTranslation();
  const initialText = (key: keyof MultimodalConnection, fallback: string) =>
    typeof initialConnection[key] === 'string' ? initialConnection[key] as string : fallback;
  const form = useForm<MultimodalConnection>({ initialValues: {
    provider: initialText('provider', 'qwen_omni'), protocol: 'realtime',
    api_base: initialText('api_base', 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime'),
    model_name: initialText('model_name', 'qwen3.5-omni-flash-realtime'),
    api_key: initialText('api_key', ''), voice: initialText('voice', 'Tina'),
  } });
  useFormState(form);
  const connection = form.getValues();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const fields: FormItem<MultimodalConnection>[] = [
    {
      name: 'provider', label: t('settingsPanel.realtimeModel.provider'), component: 'select', required: true,
      options: [
        { value: 'qwen_omni', label: <><span className="settings-select__icon"><img src={qwenLogo} alt="" aria-hidden /></span>Qwen Omni</> },
        { value: 'doubao', label: <><span className="settings-select__icon"><img src={doubaoLogo} alt="" aria-hidden /></span>Doubao Seed-Realtime</> },
      ],
      onChange: (provider) => {
        const next = { ...connection, provider: String(provider), protocol: 'realtime',
          api_base: provider === 'doubao' ? 'wss://openspeech.bytedance.com/api/v3/realtime' : 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime',
          model_name: provider === 'doubao' ? '1.3.0.0' : 'qwen3.5-omni-flash-realtime',
          voice: provider === 'doubao' ? 'zh_female_vv_jupiter_bigtts' : 'Tina', api_key: '',
        };
        form.setValues(next);
        onDraftChange(next);
        setError('');
      },
    },
    ...(['api_base', 'api_key', 'model_name', 'voice'] as const).map((field): FormItem<MultimodalConnection> => ({
      name: field, label: t(`settingsPanel.realtimeModel.${field}`), component: 'input',
      type: field === 'api_key' ? 'password' : 'text', required: field !== 'voice',
      onChange: (value) => { onDraftChange({ ...form.getValues(), [field]: value }); setError(''); },
    })),
  ];
  async function save() {
    setSaving(true);
    setError('');
    try {
      await saveConnection(form.getValues());
      onClose();
    } catch (cause) {
      if (cause instanceof ModelConfigSaveCancelled) return;
      setError(cause instanceof Error ? cause.message : t('settingsPanel.feedback.saveFailed'));
    } finally {
      setSaving(false);
    }
  }
  return <FormDialog open title={t(titleKey)} onCancel={onClose} dialogClassName="settings-model-dialog"
    testIdPrefix="settings-realtime-model-dialog"
    confirmLabel={t('common.save')} cancelLabel={t('common.cancel')}
    onConfirm={() => void save()} submitting={saving} confirmLoading={saving}
    confirmDisabled={!connection.api_base.trim() || !connection.model_name.trim() || !connection.api_key.trim()}
    status={error ? <div role="alert">{error}</div> : undefined}>
    {metadata}
    <Form form={form} items={fields} disabled={saving} showOptional={false}
      optionalText={t('common.optional')} testIdPrefix="settings-realtime-connection" />
    {displayName}
  </FormDialog>;
}
