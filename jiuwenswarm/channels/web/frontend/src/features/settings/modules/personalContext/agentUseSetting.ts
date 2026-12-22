import type { SettingItemDefinition } from '../../registry/types';

export const personalContextAgentUseSetting: SettingItemDefinition = {
  id: 'personal-context-agent-use',
  component: 'switch',
  source: 'personalContext',
  key: 'agent_use_enabled',
};
