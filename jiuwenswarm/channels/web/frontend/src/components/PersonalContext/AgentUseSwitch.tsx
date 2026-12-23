import { useTranslation } from 'react-i18next';
import { Switch } from '../ui/Switch/Switch';
import { usePersonalContextStore } from '../../stores/personalContextStore';

/** Alternate entrances to the same persisted Agent-use setting. */
export function PersonalContextAgentUseSwitch({
  isConnected,
  testId,
}: {
  isConnected: boolean;
  testId: string;
}) {
  const { t } = useTranslation();
  const checked = usePersonalContextStore((state) => state.config.agent_use_enabled);
  const pending = usePersonalContextStore((state) => !!state.pendingWrites.agent_use_enabled);
  const setAgentUseEnabled = usePersonalContextStore((state) => state.setAgentUseEnabled);
  return (
    <Switch
      aria-label={t('settingsPanel.fields.agent_use_enabled.title')}
      data-testid={testId}
      checked={checked}
      disabled={!isConnected || pending}
      onChange={(enabled) => {
        // The shared store rolls all entrances back when persistence fails.
        void setAgentUseEnabled(enabled).catch(() => {});
      }}
    />
  );
}
