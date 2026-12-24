import type { usePersonalContextStore } from '../../../../stores/personalContextStore';
import type { SettingItemDefinition } from '../../registry/types';

export function isAgentUseWriteBlocked({
  configNeedsReconciliation, pendingWrites, status,
}: Pick<ReturnType<typeof usePersonalContextStore.getState>, 'configNeedsReconciliation' | 'pendingWrites' | 'status'>): boolean {
  return configNeedsReconciliation || status?.state === 'STOPPING' || !!pendingWrites.agent_use_enabled;
}

export const personalContextAgentUseSetting: SettingItemDefinition = {
  id: 'personal-context-agent-use',
  component: 'switch',
  source: 'personalContext',
  key: 'agent_use_enabled',
};
