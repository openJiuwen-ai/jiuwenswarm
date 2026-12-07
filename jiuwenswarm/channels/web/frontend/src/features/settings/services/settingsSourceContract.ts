import type { SettingValue, SettingsSource } from '../registry/types';
import { SETTINGS_CONFIG_FIELD_BY_KEY } from './settingsContract';
import { MULTIMODAL_CAPABILITIES } from './multimodalSettings';
import { LOCAL_SETTING_COMPONENTS } from './localSettings';

type SimpleSettingComponent = 'switch' | 'select' | 'input';

const BROWSER_SETTING_COMPONENTS = new Map<string, SimpleSettingComponent>([
  ['chrome_path', 'input'],
  ['headless', 'select'],
  ['decision_mode', 'select'],
  ['decision_provider', 'select'],
]);
const LOCALE_SETTING_COMPONENTS = new Map<string, SimpleSettingComponent>([['preferred_language', 'select']]);

export function isSettingsSource(value: unknown): value is SettingsSource {
  return value === 'config' || value === 'browser' || value === 'locale' || value === 'multimodal' || value === 'personalContext' || value === 'local';
}

export function isSettingsSourceKey(source: SettingsSource, key: string): boolean {
  if (source === 'multimodal') return MULTIMODAL_CAPABILITIES.some((tool) => key === `${tool}_enabled` || key === `${tool}_model_id`);
  if (source === 'local') return LOCAL_SETTING_COMPONENTS.has(key);
  if (source === 'config') return SETTINGS_CONFIG_FIELD_BY_KEY.has(key);
  if (source === 'browser') return BROWSER_SETTING_COMPONENTS.has(key);
  if (source === 'locale') return LOCALE_SETTING_COMPONENTS.has(key);
  if (source === 'personalContext') return key === 'max_context_size_mb';
  return false;
}

export function isSettingsSourceComponent(
  source: SettingsSource,
  key: string,
  component: SimpleSettingComponent,
): boolean {
  if (source === 'multimodal') return isSettingsSourceKey(source, key)
    && ((key.endsWith('_enabled') && component === 'switch') || (key.endsWith('_model_id') && component === 'select'));
  if (source === 'local') return LOCAL_SETTING_COMPONENTS.get(key) === component;
  if (source === 'browser') return BROWSER_SETTING_COMPONENTS.get(key) === component;
  if (source === 'locale') return LOCALE_SETTING_COMPONENTS.get(key) === component;
  if (source === 'personalContext') return key === 'max_context_size_mb' && component === 'input';
  const field = SETTINGS_CONFIG_FIELD_BY_KEY.get(key);
  if (!field) return false;
  if (component === 'switch') return field.kind === 'boolean';
  if (component === 'input') return field.kind === 'text';
  return true;
}

export function serializeConfigSettingValue(value: SettingValue): string {
  return typeof value === 'string' ? value : String(value);
}
