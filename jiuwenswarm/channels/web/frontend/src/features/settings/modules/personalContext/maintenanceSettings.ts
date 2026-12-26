import type { KnowledgeMaintenanceOptions, PersonalContextConfig } from '../../../../services/personalContextApi';
import type { SettingItemDefinition, SettingValue } from '../../registry/types';

const bounds = { maintenance_max_directories: 50, maintenance_max_documents: 500 } as const;
type LimitKey = keyof typeof bounds;

export const personalContextMaintenanceSettings: SettingItemDefinition[] = [
  { id: 'personal-context-maintenance-switch', component: 'switch', source: 'personalContext', key: 'maintenance_enabled' },
  ...Object.keys(bounds).map((key) => ({
    id: `personal-context-${key.replaceAll('_', '-')}`,
    component: 'input' as const,
    source: 'personalContext' as const,
    key,
    errorDisplay: 'inline' as const,
    inputMode: 'numeric' as const,
  })),
];

export function maintenanceSettingValues(config: PersonalContextConfig): Record<string, SettingValue> {
  return {
    maintenance_enabled: config.maintenance_enabled ?? config.strategy_profile === 'agent',
    maintenance_max_directories: config.maintenance_max_directories ?? 5,
    maintenance_max_documents: config.maintenance_max_documents ?? 50,
  };
}

export function parseMaintenanceUpdate(
  updates: Record<string, SettingValue>,
): KnowledgeMaintenanceOptions | null | undefined {
  const keys = Object.keys(updates);
  const fields = keys.filter((key) => key === 'maintenance_enabled' || Object.hasOwn(bounds, key));
  if (!fields.length) return undefined;
  if (fields.length !== keys.length) return null;
  const result: KnowledgeMaintenanceOptions = {};
  for (const key of fields) {
    const value = updates[key];
    if (key === 'maintenance_enabled') {
      if (typeof value !== 'boolean') return null;
      result[key] = value;
      continue;
    }
    if (typeof value === 'boolean' || !/^\d+$/.test(String(value).trim())) return null;
    const field = key as LimitKey;
    const count = Number(value);
    if (!Number.isInteger(count) || count < 1 || count > bounds[field]) return null;
    result[field] = count;
  }
  return result;
}
