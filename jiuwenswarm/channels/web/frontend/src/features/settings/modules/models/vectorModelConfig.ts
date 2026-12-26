import { parseConfigBoolean, toConfigBoolean } from '../../services/settingsContract';

export const VECTOR_MODEL_MAX_MODELS = 1;

export type VectorModelConfig = {
  enabled: boolean;
  base_url: string;
  model: string;
  api_key_configured: boolean;
};

export type VectorModelDraft = {
  enabled: boolean;
  base_url: string;
  model: string;
  api_key: string;
};

export function parseVectorModelConfig(config: Record<string, unknown>): VectorModelConfig {
  const rawEnabled = config.embed_enabled;
  return {
    enabled: rawEnabled === undefined || rawEnabled === '' ? true : parseConfigBoolean(rawEnabled),
    base_url: String(config.embed_api_base ?? '').trim(),
    model: String(config.embed_model ?? '').trim(),
    api_key_configured: Boolean(String(config.embed_api_key ?? '').trim()),
  };
}

export function hasVectorModel(config: VectorModelConfig): boolean {
  return Boolean(config.base_url || config.model || config.api_key_configured);
}

export function createVectorModelDraft(config: VectorModelConfig): VectorModelDraft {
  return {
    enabled: config.enabled,
    base_url: config.base_url,
    model: config.model,
    api_key: '',
  };
}

export function validateVectorModelDraft(
  draft: VectorModelDraft,
  apiKeyConfigured: boolean,
): Partial<Record<keyof VectorModelDraft, string>> {
  const errors: Partial<Record<keyof VectorModelDraft, string>> = {};
  const baseUrl = draft.base_url.trim();
  if (!baseUrl) {
    errors.base_url = 'settingsPanel.validation.required';
  } else {
    try {
      const parsed = new URL(baseUrl);
      if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) {
        errors.base_url = 'settingsPanel.vector.baseUrlInvalid';
      }
    } catch {
      errors.base_url = 'settingsPanel.vector.baseUrlInvalid';
    }
  }
  if (!draft.model.trim()) errors.model = 'settingsPanel.validation.required';
  if (!draft.api_key.trim() && !apiKeyConfigured) errors.api_key = 'settingsPanel.validation.required';
  return errors;
}

export function buildVectorModelUpdates(
  draft: VectorModelDraft,
  apiKeyConfigured: boolean,
): Record<string, string> {
  const updates: Record<string, string> = {
    embed_enabled: toConfigBoolean(draft.enabled),
    embed_api_base: draft.base_url.trim(),
    embed_model: draft.model.trim(),
  };
  const apiKey = draft.api_key.trim();
  if (apiKey || !apiKeyConfigured) updates.embed_api_key = apiKey;
  return updates;
}

export function buildVectorModelClearUpdates(): Record<string, string> {
  return {
    embed_enabled: toConfigBoolean(false),
    embed_api_base: '',
    embed_model: '',
    embed_api_key: '',
  };
}
