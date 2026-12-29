import type { ModelEntry, ModelPlan, ModelReasoningProfile, VendorPreset, VendorPresetMap } from '../../../../types';
import {
  DEFAULT_CONTEXT_WINDOW_TOKENS,
  normalizeContextWindowTokens,
  resolveDraftContextWindowTokens,
} from './contextWindow';
import {
  defaultOutputTokens,
  normalizeOutputTokens,
  resolveDraftOutputTokens,
} from './outputTokens';
import {
  isReasoningLevelSupported,
  parseReasoningCapabilities,
  parseReasoningCatalog,
  parseReasoningRules,
  reasoningDefaults,
  resolveModelReasoning,
  savedReasoningFields,
} from './modelReasoning';

export type ModelProtocol = 'openai' | 'anthropic';
export type ModelInputMode = 'options' | 'manual';

export const CUSTOM_VENDOR_SELECTION = 'custom';
export const OPENAI_ACCOUNT_SELECTION = 'openai-account';
export const OPENAI_ACCOUNT_DEFAULT_API_BASE = 'https://chatgpt.com/backend-api/codex';

export type ModelDraft = {
  kv_cache_affinity: boolean;
  alias: string;
  protocol: ModelProtocol;
  vendor_selection: string;
  model_name: string;
  model_input_mode: ModelInputMode;
  api_key: string;
  api_base: string;
  reasoning_level: string;
  reasoning_template: string;
  custom_reasoning_level: string;
  reasoning_value: string;
  context_window_tokens: string;
  max_tokens: string;
  max_tokens_is_default: boolean;
  is_default: boolean;
};

const MODEL_DRAFT_FIELDS: readonly (keyof ModelDraft)[] = [
  'kv_cache_affinity',
  'alias',
  'protocol',
  'vendor_selection',
  'model_name',
  'model_input_mode',
  'api_key',
  'api_base',
  'reasoning_level',
  'reasoning_template',
  'custom_reasoning_level',
  'reasoning_value',
  'context_window_tokens',
  'max_tokens',
  'max_tokens_is_default',
  'is_default',
];

export function rebaseModelDraft(
  current: ModelDraft,
  previousBaseline: ModelDraft,
  nextBaseline: ModelDraft,
): ModelDraft {
  return Object.fromEntries(
    MODEL_DRAFT_FIELDS.map((field) => [
      field,
      Object.is(current[field], previousBaseline[field]) ? nextBaseline[field] : current[field],
    ]),
  ) as ModelDraft;
}

export function vendorSelectionKey(plan: ModelPlan, vendorKey: string): string {
  return `${plan}:${vendorKey}`;
}

export function flattenVendorCatalog(catalog: VendorPresetMap): VendorPreset[] {
  return [...catalog.token_plan, ...catalog.coding_plan, ...catalog.custom_api];
}

function isNullableString(value: unknown): value is string | null | undefined {
  return value === undefined || value === null || typeof value === 'string';
}

export function parseVendorCatalog(value: unknown): VendorPresetMap {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('INVALID_VENDOR_CATALOG');
  const payload = value as Record<string, unknown>;
  const result = {} as VendorPresetMap;
  try {
    result.reasoning = parseReasoningCatalog(payload.reasoning);
  } catch {
    throw new Error('INVALID_VENDOR_CATALOG');
  }
  for (const plan of ['token_plan', 'coding_plan', 'custom_api'] as const) {
    const presets = payload[plan];
    if (!Array.isArray(presets)) throw new Error('INVALID_VENDOR_CATALOG');
    result[plan] = presets.map((entry) => {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) throw new Error('INVALID_VENDOR_CATALOG');
      const preset = entry as Record<string, unknown>;
      if (
        typeof preset.vendor_key !== 'string' ||
        typeof preset.display_name !== 'string' ||
        preset.plan !== plan ||
        typeof preset.client_provider !== 'string' ||
        typeof preset.api_base !== 'string' ||
        !isNullableString(preset.endpoint_profile) ||
        typeof preset.default_model !== 'string' ||
        !Array.isArray(preset.model_options) ||
        !preset.model_options.every((model) => typeof model === 'string') ||
        typeof preset.icon_key !== 'string' ||
        !isNullableString(preset.models_endpoint) ||
        typeof preset.models_needs_key !== 'boolean' ||
        (preset.generation_only !== undefined && typeof preset.generation_only !== 'boolean') ||
        typeof preset.supports_anthropic !== 'boolean' ||
        !isNullableString(preset.anthropic_base) ||
        !isNullableString(preset.anthropic_client_provider)
      ) {
        throw new Error('INVALID_VENDOR_CATALOG');
      }
      try {
        return {
          ...preset,
          reasoning_capabilities: parseReasoningCapabilities(preset.reasoning_capabilities),
          reasoning_rules: parseReasoningRules(preset.reasoning_rules),
        } as unknown as VendorPreset;
      } catch {
        throw new Error('INVALID_VENDOR_CATALOG');
      }
    });
  }
  return result;
}

/** Chat and understanding models must not offer generation-only vendors such as vLLM-Omni. */
export function withoutGenerationOnlyPresets(catalog: VendorPresetMap): VendorPresetMap {
  return {
    ...catalog,
    token_plan: catalog.token_plan.filter((preset) => !preset.generation_only),
    coding_plan: catalog.coding_plan.filter((preset) => !preset.generation_only),
    custom_api: catalog.custom_api.filter((preset) => !preset.generation_only),
  };
}

export function findVendorPreset(catalog: VendorPresetMap, selection: string): VendorPreset | undefined {
  return flattenVendorCatalog(catalog).find(
    (preset) => vendorSelectionKey(preset.plan, preset.vendor_key) === selection,
  );
}

/** Normalize the draft after capabilities load or the model changes; never persist it here. */
export function reconcileModelReasoning(draft: ModelDraft, catalog: VendorPresetMap): ModelDraft {
  if (!catalog.reasoning) return draft;
  if (draft.vendor_selection === CUSTOM_VENDOR_SELECTION) {
    return draft.reasoning_level ? { ...draft, reasoning_level: '' } : draft;
  }
  const capability = resolveModelReasoning(
    catalog,
    findVendorPreset(catalog, draft.vendor_selection),
    draft.model_name,
    draft.protocol,
  );
  return (!capability || !isReasoningLevelSupported(draft.reasoning_level, capability))
    ? { ...draft, reasoning_level: '' }
    : draft;
}

/** Reconcile only an untouched protocol default when its selected model changes. */
export function reconcileModelOutputTokens(draft: ModelDraft): ModelDraft {
  if (!draft.max_tokens_is_default) return draft;
  const maxTokens = defaultOutputTokens(draft.protocol, draft.model_name);
  return draft.max_tokens === maxTokens ? draft : { ...draft, max_tokens: maxTokens };
}

export function normalizeModelOptions(options: readonly string[]): string[] {
  return Array.from(new Set(options.map((option) => option.trim()).filter(Boolean)));
}

export function selectProviderDefaultModel(currentModel: string, options: readonly string[]): string {
  const normalizedOptions = normalizeModelOptions(options);
  const normalizedCurrentModel = currentModel.trim();
  return normalizedOptions.includes(normalizedCurrentModel) ? normalizedCurrentModel : (normalizedOptions[0] ?? '');
}

/** Keep display name in sync with model_name until the user customizes it. */
export function syncDisplayNameWithModelName<T extends { alias: string; model_name: string }>(
  draft: T,
  previousModelName: string,
): T {
  const nextModelName = draft.model_name.trim();
  const currentAlias = draft.alias.trim();
  const previous = previousModelName.trim();
  if (!currentAlias || currentAlias === previous) {
    return { ...draft, alias: nextModelName };
  }
  return draft;
}

export function resolveModelPreset(model: ModelEntry, catalog: VendorPresetMap): VendorPreset | undefined {
  if (!model.vendor_key) return undefined;
  if (model.plan) {
    return findVendorPreset(catalog, vendorSelectionKey(model.plan, model.vendor_key));
  }
  const matches = flattenVendorCatalog(catalog).filter((preset) => preset.vendor_key === model.vendor_key);
  return matches.length === 1 ? matches[0] : undefined;
}

export function createModelDraft(model: ModelEntry | undefined, catalog: VendorPresetMap): ModelDraft {
  if (!model) {
    return {
      kv_cache_affinity: false,
      ...reasoningDefaults(''),
      alias: '',
      protocol: 'openai',
      vendor_selection: '',
      model_name: '',
      model_input_mode: 'options',
      api_key: '',
      api_base: '',
      reasoning_level: '',
      context_window_tokens: normalizeContextWindowTokens(DEFAULT_CONTEXT_WINDOW_TOKENS),
      max_tokens: defaultOutputTokens('openai', ''),
      max_tokens_is_default: true,
      is_default: false,
    };
  }

  // Display name is required; seed from model_name when alias was historically empty.
  const alias = (model.alias ?? '').trim() || model.model_name;
  const contextWindowTokens = normalizeContextWindowTokens(model.context_window_tokens);

  if (model.model_provider === 'OpenAIAccount') {
    return {
      kv_cache_affinity: false,
      ...reasoningDefaults(''),
      alias,
      protocol: 'openai',
      vendor_selection: OPENAI_ACCOUNT_SELECTION,
      model_name: model.model_name,
      model_input_mode: 'options',
      api_key: '',
      api_base: model.api_base,
      reasoning_level: model.reasoning_level ?? '',
      context_window_tokens: contextWindowTokens,
      max_tokens: normalizeOutputTokens(model.max_tokens),
      max_tokens_is_default: model.max_tokens === undefined,
      is_default: model.is_default ?? false,
    };
  }

  const preset = resolveModelPreset(model, catalog);
  const protocol: ModelProtocol = model.model_provider === 'Anthropic' ? 'anthropic' : 'openai';
  const vendorSelection = preset
    ? vendorSelectionKey(preset.plan, preset.vendor_key)
    : model.vendor_key
      ? ''
      : CUSTOM_VENDOR_SELECTION;
  const profile = vendorSelection === CUSTOM_VENDOR_SELECTION ? model.extensions?.reasoning_profile : undefined;
  return {
    kv_cache_affinity: model.extensions?.kv_cache?.mode === 'affinity' || model.model_provider === 'AscendAffinity',
    alias,
    protocol,
    vendor_selection: vendorSelection,
    model_name: model.model_name,
    model_input_mode: preset ? 'options' : 'manual',
    api_key: model.api_key,
    api_base: model.api_base,
    reasoning_level: vendorSelection === CUSTOM_VENDOR_SELECTION ? '' : (model.reasoning_level ?? ''),
    ...savedReasoningFields(profile),
    context_window_tokens: contextWindowTokens,
    max_tokens: model.max_tokens === undefined
      ? defaultOutputTokens(protocol, model.model_name)
      : normalizeOutputTokens(model.max_tokens),
    max_tokens_is_default: model.max_tokens === undefined,
    is_default: model.is_default ?? false,
  };
}

export function applyVendorSelection(draft: ModelDraft, selection: string, catalog: VendorPresetMap): ModelDraft {
  const reset = { ...draft, ...reasoningDefaults(''), kv_cache_affinity: false };
  if (selection === OPENAI_ACCOUNT_SELECTION) {
    return {
      ...reset,
      protocol: 'openai',
      vendor_selection: selection,
      model_name: '',
      model_input_mode: 'options',
      api_key: '',
      api_base: OPENAI_ACCOUNT_DEFAULT_API_BASE,
    };
  }

  if (selection === CUSTOM_VENDOR_SELECTION) {
    return {
      ...reset,
      vendor_selection: selection,
      model_name: '',
      model_input_mode: 'manual',
      api_key: '',
      api_base: '',
      reasoning_level: '',
    };
  }

  const preset = findVendorPreset(catalog, selection);
  if (!preset) return { ...reset, vendor_selection: selection };
  const anthropic = draft.protocol === 'anthropic' && preset.supports_anthropic;
  return {
    ...reset,
    protocol: anthropic ? 'anthropic' : 'openai',
    vendor_selection: selection,
    model_name: preset.default_model,
    model_input_mode: 'options',
    api_key: '',
    api_base: anthropic ? (preset.anthropic_base ?? '') : preset.api_base,
  };
}

export function applyModelProtocol(draft: ModelDraft, protocol: ModelProtocol, catalog: VendorPresetMap): ModelDraft {
  const preset = findVendorPreset(catalog, draft.vendor_selection);
  return reconcileModelOutputTokens({
    ...draft,
    ...reasoningDefaults(draft.vendor_selection === CUSTOM_VENDOR_SELECTION ? draft.custom_reasoning_level : '', protocol),
    kv_cache_affinity: false,
    protocol,
    api_base: preset ? (protocol === 'anthropic' ? (preset.anthropic_base ?? '') : preset.api_base) : draft.api_base,
  });
}

/**
 * Resolve the address a preset entry saves with.
 *
 * A preset that names its own address always wins. A preset that leaves it to
 * the user (OpenCode Go) saves the draft value, but not one the draft merely
 * inherited: an address that is still byte-for-byte the edited entry's own and
 * belongs to another vendor would point the new entry at the previous provider.
 * Switching vendors in the dialog already clears the field, so this only guards
 * the untouched value; anything the user typed, even over a switched vendor, is
 * kept (FR-002 lets the user name any usable address).
 */
function resolvePresetApiBase(
  preset: VendorPreset,
  protocol: ModelProtocol,
  existing: ModelEntry | undefined,
  draftApiBase: string,
): string {
  const presetApiBase = protocol === 'anthropic' ? (preset.anthropic_base ?? '') : preset.api_base;
  if (presetApiBase) return presetApiBase;
  const inherited =
    existing !== undefined &&
    existing.vendor_key !== undefined &&
    existing.vendor_key !== preset.vendor_key &&
    draftApiBase === existing.api_base.trim();
  return inherited ? '' : draftApiBase;
}

export function customReasoningProfile(draft: ModelDraft): ModelReasoningProfile | null {
  if (draft.vendor_selection !== CUSTOM_VENDOR_SELECTION) return null;
  if (!draft.custom_reasoning_level) return null;
  return {
    template: draft.reasoning_template,
    level: draft.custom_reasoning_level,
    value: draft.reasoning_value.trim(),
  };
}

export function modelDraftToEntry(
  draft: ModelDraft,
  existing: ModelEntry | undefined,
  catalog: VendorPresetMap,
  connectionChanged: boolean,
): ModelEntry {
  const normalizedDraft = reconcileModelReasoning(draft, catalog);
  const next: ModelEntry = {
    ...existing,
    alias: draft.alias.trim(),
    model_name: draft.model_name.trim(),
    api_key: draft.api_key.trim(),
    api_base: draft.api_base.trim(),
    model_provider: existing?.model_provider ?? '',
    reasoning_level: normalizedDraft.reasoning_level,
    context_window_tokens: resolveDraftContextWindowTokens(draft.context_window_tokens),
    max_tokens: resolveModelMaxTokens(draft, existing),
    is_default: draft.is_default,
  };

  const profile = customReasoningProfile(draft);
  if (profile || existing?.extensions?.reasoning_profile) {
    next.extensions = { ...next.extensions, reasoning_profile: profile };
  }

  const affinityEditable = draft.vendor_selection === CUSTOM_VENDOR_SELECTION && draft.protocol === 'openai';
  const wasAffinity = existing?.extensions?.kv_cache?.mode === 'affinity' || existing?.model_provider === 'AscendAffinity';
  if (existing && wasAffinity && !affinityEditable && !connectionChanged &&
    draft.vendor_selection === createModelDraft(existing, catalog).vendor_selection &&
    draft.protocol === displayModelProtocol(existing) &&
    next.model_name === existing.model_name && next.api_base === existing.api_base) {
    // Hidden legacy declarations survive unrelated edits, but never a change of service identity.
    return next;
  }

  if (draft.vendor_selection === OPENAI_ACCOUNT_SELECTION) {
    next.model_provider = 'OpenAIAccount';
    next.api_key = '';
    delete next.vendor_key;
    delete next.plan;
    delete next.endpoint_profile;
    return applyDraftAffinity(next, draft, existing);
  }

  const preset = findVendorPreset(catalog, draft.vendor_selection);
  if (preset) {
    next.vendor_key = preset.vendor_key;
    next.plan = preset.plan;
    if (draft.protocol === 'anthropic') {
      next.model_provider = preset.anthropic_client_provider ?? '';
      next.api_base = resolvePresetApiBase(preset, 'anthropic', existing, next.api_base);
      delete next.endpoint_profile;
    } else {
      next.model_provider = preset.client_provider;
      next.api_base = resolvePresetApiBase(preset, 'openai', existing, next.api_base);
      if (preset.endpoint_profile) next.endpoint_profile = preset.endpoint_profile;
      else delete next.endpoint_profile;
    }
    return applyDraftAffinity(next, draft, existing);
  }

  delete next.vendor_key;
  delete next.plan;
  if (!existing || connectionChanged) {
    next.model_provider = draft.protocol === 'anthropic' ? 'Anthropic' : 'OpenAI';
    delete next.endpoint_profile;
  }
  return applyDraftAffinity(next, draft, existing);
}

export function displayModelProtocol(model: ModelEntry): ModelProtocol {
  return model.model_provider === 'Anthropic' ? 'anthropic' : 'openai';
}

function resolveModelMaxTokens(draft: ModelDraft, existing: ModelEntry | undefined): number | null | undefined {
  const maxTokens = resolveDraftOutputTokens(draft.max_tokens);
  const preservesLegacyAnthropicDefault =
    existing !== undefined &&
    existing.max_tokens === undefined &&
    displayModelProtocol(existing) === 'anthropic' &&
    draft.protocol === 'anthropic' &&
    draft.max_tokens_is_default;
  return preservesLegacyAnthropicDefault ? undefined : maxTokens;
}

function applyDraftAffinity(next: ModelEntry, draft: ModelDraft, existing: ModelEntry | undefined): ModelEntry {
  const allowed = draft.vendor_selection === CUSTOM_VENDOR_SELECTION && draft.protocol === 'openai';
  const enabled = allowed && draft.kv_cache_affinity;
  const wasAffinity = existing?.extensions?.kv_cache?.mode === 'affinity' || existing?.model_provider === 'AscendAffinity';
  if (enabled || wasAffinity) {
    next.extensions = {
      ...next.extensions,
      kv_cache: { ...next.extensions?.kv_cache, mode: enabled ? 'affinity' : 'none' },
    };
  }
  if (next.model_provider === 'AscendAffinity' && !enabled) next.model_provider = 'OpenAI';
  return next;
}
