import type { SettingValue, SettingsSource } from '../registry/types';
import { SETTINGS_CONFIG_FIELD_BY_KEY } from './settingsContract';
import { MULTIMODAL_CAPABILITIES } from './multimodalSettings';

type SimpleSettingComponent = 'switch' | 'select' | 'input';

const BROWSER_SETTING_COMPONENTS = new Map<string, SimpleSettingComponent>([
  ['chrome_path', 'input'],
  ['headless', 'select'],
  ['decision_mode', 'select'],
  ['decision_provider', 'select'],
]);
const LOCALE_SETTING_COMPONENTS = new Map<string, SimpleSettingComponent>([['preferred_language', 'select']]);
const MODEL_RESPONSE_LANGUAGE_COMPONENTS = new Map<string, SimpleSettingComponent>([
  ['model_response_language', 'select'],
]);

export function isSettingsSource(value: unknown): value is SettingsSource {
  return value === 'config' || value === 'browser' || value === 'locale' || value === 'multimodal'
    || value === 'personalContext' || value === 'modelResponseLanguage' || value === 'voicePlayback';
}

export function isSettingsSourceKey(source: SettingsSource, key: string): boolean {
  if (source === 'personalContext') return key === 'vision_model_ref' || key === 'max_context_size_mb' || key === 'agent_use_enabled';
  if (source === 'multimodal') return MULTIMODAL_CAPABILITIES.some((tool) => key === `${tool}_enabled` || key === `${tool}_model_id`);
  if (source === 'config') return SETTINGS_CONFIG_FIELD_BY_KEY.has(key);
  if (source === 'browser') return BROWSER_SETTING_COMPONENTS.has(key);
  if (source === 'locale') return LOCALE_SETTING_COMPONENTS.has(key);
  if (source === 'modelResponseLanguage') return MODEL_RESPONSE_LANGUAGE_COMPONENTS.has(key);
  if (source === 'voicePlayback') return key === 'automatic_tts_enabled';
  return false;
}

export function isSettingsSourceComponent(
  source: SettingsSource,
  key: string,
  component: SimpleSettingComponent,
): boolean {
  if (source === 'personalContext') return (key === 'vision_model_ref' && component === 'select')
    || (key === 'max_context_size_mb' && component === 'input')
    || (key === 'agent_use_enabled' && component === 'switch');
  if (source === 'multimodal') return isSettingsSourceKey(source, key)
    && ((key.endsWith('_enabled') && component === 'switch') || (key.endsWith('_model_id') && component === 'select'));
  if (source === 'browser') return BROWSER_SETTING_COMPONENTS.get(key) === component;
  if (source === 'locale') return LOCALE_SETTING_COMPONENTS.get(key) === component;
  if (source === 'modelResponseLanguage') return MODEL_RESPONSE_LANGUAGE_COMPONENTS.get(key) === component;
  if (source === 'voicePlayback') return key === 'automatic_tts_enabled' && component === 'switch';
  const field = SETTINGS_CONFIG_FIELD_BY_KEY.get(key);
  if (!field) return false;
  if (component === 'switch') return field.kind === 'boolean';
  if (component === 'input') return field.kind === 'text';
  return true;
}

export function serializeConfigSettingValue(value: SettingValue): string {
  return typeof value === 'string' ? value : String(value);
}
