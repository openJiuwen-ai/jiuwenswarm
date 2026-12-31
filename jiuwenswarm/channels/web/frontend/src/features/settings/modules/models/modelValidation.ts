import type { ModelEntry, VendorPresetMap } from '../../../../types';
import { formatContextWindowTokens, parseContextWindowTokens } from './contextWindow';
import { getAnthropicOutputTokenCap, parseOutputTokens } from './outputTokens';
import {
  CUSTOM_VENDOR_SELECTION,
  OPENAI_ACCOUNT_SELECTION,
  customReasoningProfile,
  findVendorPreset,
  type ModelDraft,
} from './modelAdapters';
import { getEditableModels } from './modelListOperations';
import { getModelDisplayName } from './modelPresentation';
import {
  CUSTOM_REASONING_LEVELS,
  customReasoningTemplates,
  isReasoningLevelSupported,
  resolveModelReasoning,
} from './modelReasoning';

export function modelErrorDetail(error: unknown, t: (key: string) => string): string {
  const failure = error as { code?: string; payload?: { detail_key?: string } } | null;
  const key = 'settingsPanel.models.reasoningProfileInvalid';
  if (failure?.payload?.detail_key === key || failure?.code === 'MODEL_REASONING_INVALID') return t(key);
  return error instanceof Error ? error.message.trim() : '';
}

export type ModelDraftErrors = Partial<Record<keyof ModelDraft, string>>;

/** Identity of the model being edited; prefer model_id (upsert path), fall back to origin_index. */
export type EditingModelIdentity = {
  model_id?: string;
  origin_index?: number;
};

const MAX_API_KEY_LENGTH = 2048;

function normalizeEditingIdentity(
  editingSelf: EditingModelIdentity | number | undefined,
): EditingModelIdentity | undefined {
  if (editingSelf === undefined) return undefined;
  if (typeof editingSelf === 'number') return { origin_index: editingSelf };
  return editingSelf;
}

function isEditingSelf(model: ModelEntry, editingSelf: EditingModelIdentity | undefined): boolean {
  if (!editingSelf) return false;
  if (editingSelf.model_id && model.model_id === editingSelf.model_id) return true;
  if (
    editingSelf.origin_index !== undefined &&
    model.origin_index !== undefined &&
    model.origin_index === editingSelf.origin_index
  ) {
    return true;
  }
  return false;
}

export function validateModelDraft(
  value: ModelDraft,
  models: ModelEntry[],
  editingSelf: EditingModelIdentity | number | undefined,
  catalog: VendorPresetMap,
  t: (key: string, values?: Record<string, unknown>) => string,
  hasUnchangedApiKey = false,
): ModelDraftErrors {
  const errors: ModelDraftErrors = {};
  const alias = value.alias.trim();
  const modelName = value.model_name.trim();
  const apiBase = value.api_base.trim();
  const apiKey = value.api_key.trim();
  if (parseContextWindowTokens(value.context_window_tokens) === null) {
    errors.context_window_tokens = t('settingsPanel.models.validation.contextWindowInvalid');
  }
  const hasOutputLimit = String(value.max_tokens ?? '').trim().length > 0;
  const outputTokens = parseOutputTokens(value.max_tokens);
  const outputTokenCap = value.protocol === 'anthropic'
    ? getAnthropicOutputTokenCap(value.model_name)
    : undefined;
  if (value.protocol === 'anthropic' && !hasOutputLimit) {
    errors.max_tokens = t('settingsPanel.models.validation.outputTokensRequired');
  } else if (hasOutputLimit && outputTokens === null) {
    errors.max_tokens = t('settingsPanel.models.validation.outputTokensInvalid');
  } else if (outputTokenCap !== undefined && outputTokens !== null && outputTokens > outputTokenCap) {
    errors.max_tokens = t('settingsPanel.models.validation.outputTokensExceedsModelLimit', {
      limit: formatContextWindowTokens(outputTokenCap),
    });
  }
  const account = value.vendor_selection === OPENAI_ACCOUNT_SELECTION;
  const preset = findVendorPreset(catalog, value.vendor_selection);

  if (!alias) errors.alias = t('settingsPanel.models.validation.aliasRequired');
  else if (alias.length > 100) errors.alias = t('config.modelList.aliasTooLong');

  if (!value.vendor_selection) {
    errors.vendor_selection = t('settingsPanel.models.validation.vendorSelectionRequired');
  } else if (
    value.vendor_selection !== CUSTOM_VENDOR_SELECTION &&
    value.vendor_selection !== OPENAI_ACCOUNT_SELECTION &&
    !findVendorPreset(catalog, value.vendor_selection)
  ) {
    errors.vendor_selection = t('settingsPanel.models.validation.vendorSelectionInvalid');
  }

  if (!modelName) errors.model_name = t('config.modelList.modelNameRequired');
  else if (modelName.length > 100) errors.model_name = t('config.modelList.modelNameTooLong');

  if (value.protocol === 'anthropic' && preset && (!preset.supports_anthropic || !preset.anthropic_base)) {
    errors.protocol = t('settingsPanel.models.validation.anthropicUnavailable');
  }

  if (!account) {
    if (!apiBase) errors.api_base = t('config.modelList.apiBaseRequired');
    else if (apiBase.length > 512) errors.api_base = t('config.modelList.apiBaseTooLong');
    else if (!/^https?:\/\//i.test(apiBase)) errors.api_base = t('config.modelList.apiBaseUrlInvalid');
    if (apiKey.length > MAX_API_KEY_LENGTH) errors.api_key = t('settingsPanel.models.apiKeyTooLong');
    else if (!apiKey && !hasUnchangedApiKey) errors.api_key = t('config.modelList.apiKeyRequired');
  }

  const reasoning = value.vendor_selection === CUSTOM_VENDOR_SELECTION
    ? null
    : resolveModelReasoning(catalog, preset, modelName, value.protocol);
  if (!catalog.reasoning) {
    errors.reasoning_level = t('settingsPanel.models.validation.reasoningUnavailable');
  } else if (reasoning && !isReasoningLevelSupported(value.reasoning_level, reasoning)) {
    errors.reasoning_level = t('settingsPanel.models.validation.reasoningUnsupported', {
      value: value.reasoning_level,
    });
  }

  const profile = customReasoningProfile(value);
  if (profile) {
    const anthropicBudget = profile.template === 'anthropic-budget';
    const budget = anthropicBudget || ['thinking-budget', 'anthropic-qwen-budget'].includes(profile.template);
    if (!CUSTOM_REASONING_LEVELS.includes(profile.level)) {
      errors.custom_reasoning_level = t('settingsPanel.models.reasoningProfileInvalid');
    }
    if (!customReasoningTemplates(value.protocol, profile.level, profile.template).includes(profile.template)) {
      errors.reasoning_template = t('settingsPanel.models.reasoningProfileInvalid');
    }
    const validBudget = /^[1-9][0-9]{0,8}$/.test(profile.value);
    if (anthropicBudget && (!validBudget || Number(profile.value) < 1024)) {
      errors.reasoning_value = t('settingsPanel.models.validation.anthropicBudgetInvalid');
    } else if (budget && !validBudget) {
      errors.reasoning_value = t('settingsPanel.models.validation.reasoningBudgetInvalid');
    } else if (budget && outputTokens !== null && Number(profile.value) >= outputTokens) {
      errors.reasoning_value = t('settingsPanel.models.validation.reasoningBudgetTooLarge');
    } else if (!budget && !/^[a-zA-Z0-9._-]{1,64}$/.test(profile.value)) {
      errors.reasoning_value = t('settingsPanel.models.validation.reasoningValueInvalid');
    }
  }

  const identity = normalizeEditingIdentity(editingSelf);
  // Only compare against editable catalog rows. Free/login runtime-granted models are
  // hidden from Settings; colliding with their model_name would block users with no UI
  // way to resolve the conflict (#5808 review).
  const others = getEditableModels(models).filter((model) => !isEditingSelf(model, identity));
  // Display-name uniqueness matches what the UI shows (alias || model_name). Model ID
  // itself is not uniqueness-checked and may collide with another row's display name.
  if (
    alias &&
    !errors.alias &&
    others.some((model) => getModelDisplayName(model).trim() === alias)
  ) {
    errors.alias = t('settingsPanel.models.validation.aliasConflict');
  }

  return errors;
}
