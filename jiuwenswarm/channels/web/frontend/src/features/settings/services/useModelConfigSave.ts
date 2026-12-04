import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ModelConfigSaveCancelled } from '../modules/agent/modelConfigDialogExtension';

/** Shared save state, cancellation and error handling for connection editors. */
export function useModelConfigSave(onClose: () => void) {
  const { t } = useTranslation();
  const [submitting, setSubmitting] = useState(false);
  const [saveError, setSaveError] = useState('');
  const persist = async (write: () => Promise<unknown>) => {
    setSubmitting(true);
    setSaveError('');
    try {
      await write();
      onClose();
    } catch (error) {
      if (!(error instanceof ModelConfigSaveCancelled)) {
        setSaveError(error instanceof Error ? error.message : t('settingsPanel.feedback.saveFailed'));
      }
    } finally { setSubmitting(false); }
  };
  return { submitting, saveError, setSaveError, persist };
}
