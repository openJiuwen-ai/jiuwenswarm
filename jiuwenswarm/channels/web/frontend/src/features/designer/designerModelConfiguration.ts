import type { PublicMultimodalModel } from '../settings/services/multimodalSettings';

export const DESIGN_GENERATION_SLOTS = ['video_gen', 'visual_gen'] as const;
export type DesignGenerationSlot = (typeof DESIGN_GENERATION_SLOTS)[number];

export type DesignGenerationSelection = Record<DesignGenerationSlot, string | null>;

// Protocols whose native payload Design can call, including reference images.
// Keep this aligned with gen_toolkits.NATIVE_BACKENDS.
const DESIGN_NATIVE_PROTOCOLS = new Set(['minimax', 'modelark', 'dashscope', 'vllm-omni']);
// Mirrors gen_toolkits.py's _MINIMAX_HOST / _MODELARK_HOST / _DASHSCOPE_HOST /
// _OPENROUTER_HOST exactly - a saved protocol label is free text (no enum
// constraint in multimodal_models.py), so a row can have a missing or
// mismatched protocol (e.g. "openai") while its api_base is still a real
// vendor host; the backend falls back to host detection in that case, and
// the picker must too or it disagrees with what a call actually supports.
const MINIMAX_HOST = /(^|\.)minimax(i)?\.(io|com)$/i;
const MODELARK_HOST = /^ark\.[\w-]+\.(bytepluses\.com|volces\.com)$/i;
const DASHSCOPE_HOST = /^dashscope(-intl)?\.aliyuncs\.com$/i;
const OPENROUTER_HOST = /(^|\.)openrouter\.ai$/i;

/** Mirrors gen_toolkits.py's _host_of: scheme is optional, unlike a plain URL parse. */
function hostOf(apiBase: string): string {
  return apiBase.trim().replace(/^https?:\/\//i, '').split('/')[0].split(':')[0].toLowerCase();
}

/**
 * The vendor-native backend for a saved protocol and API URL, or null.
 * Null means the OpenRouter-style path. A known protocol wins; otherwise the
 * API host can still identify MiniMax, ModelArk or DashScope.
 * Keep aligned with gen_toolkits.backend_from_protocol.
 */
function nativeBackendFromProtocol(protocol: string, apiBase: string): string | null {
  if (DESIGN_NATIVE_PROTOCOLS.has(protocol)) return protocol;
  const host = hostOf(apiBase);
  if (MINIMAX_HOST.test(host)) return 'minimax';
  if (MODELARK_HOST.test(host)) return 'modelark';
  if (DASHSCOPE_HOST.test(host)) return 'dashscope';
  return null;
}

/**
 * True for a connection routed through OpenRouter: saved as ``openrouter``,
 * or its API URL is an openrouter.ai host. A catalogue row driven through
 * OpenRouter keeps the underlying vendor's own protocol label for display
 * (e.g. ``google``, ``bytedance``), so that label alone would not be in
 * ``DESIGN_NATIVE_PROTOCOLS`` - the host is what actually identifies it.
 * Keep aligned with gen_toolkits.is_openrouter.
 */
function isOpenRouterConnection(protocol: string, apiBase: string): boolean {
  if (protocol === 'openrouter') return true;
  return OPENROUTER_HOST.test(hostOf(apiBase));
}

/**
 * The backend a generation call would actually use for this connection, or
 * null when none applies. Keep aligned with gen_toolkits.effective_backend.
 */
function effectiveBackend(protocol: string, apiBase: string): string | null {
  const backend = nativeBackendFromProtocol(protocol, apiBase);
  if (backend === null && apiBase && isOpenRouterConnection(protocol, apiBase)) return 'openrouter';
  return backend;
}

/**
 * True when Design can call this generation connection: a vendor-native
 * protocol/host, or an OpenRouter-routed one (Design's own generation call
 * drives OpenRouter natively, reference images included - see
 * ``media_generation.py``'s module docstring). Keep aligned with
 * gen_toolkits.effective_backend / design_generation_selection.py.
 */
export function designGenerationProtocolSupported(
  protocol: string | null | undefined,
  apiBase: string | null | undefined = '',
): boolean {
  const normalizedProtocol = String(protocol ?? '').trim().toLowerCase();
  const normalizedApiBase = String(apiBase ?? '').trim();
  return effectiveBackend(normalizedProtocol, normalizedApiBase) !== null;
}

/** Every multimodal model that can generate this modality, in catalogue order. */
export function modelsForSlot(
  models: readonly PublicMultimodalModel[],
  slot: DesignGenerationSlot,
): PublicMultimodalModel[] {
  return models.filter((model) => model.capabilities.includes(slot));
}

/** Catalogue rows of this modality whose protocol Design can call. */
export function supportedModelsForSlot(
  models: readonly PublicMultimodalModel[],
  slot: DesignGenerationSlot,
): PublicMultimodalModel[] {
  return modelsForSlot(models, slot).filter(
    (model) => designGenerationProtocolSupported(model.protocol, model.api_base),
  );
}

/**
 * Saved choice when that model is still selectable, otherwise the first
 * supported row. Unsupported rows stay visible but are not a choice. No
 * supported row resolves to null, the same as an empty modality.
 */
export function resolvedGenerationModelId(
  models: readonly PublicMultimodalModel[],
  slot: DesignGenerationSlot,
  savedId: string | null | undefined,
): string | null {
  const listed = supportedModelsForSlot(models, slot);
  const wanted = String(savedId ?? '').trim();
  if (wanted && listed.some((model) => model.model_id === wanted)) return wanted;
  return listed[0]?.model_id ?? null;
}

export function readGenerationSelection(
  value: unknown,
  models: readonly PublicMultimodalModel[],
): DesignGenerationSelection {
  const record = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  const saved = (slot: DesignGenerationSlot) => (
    typeof record[slot] === 'string' ? record[slot] : null
  );
  return {
    video_gen: resolvedGenerationModelId(models, 'video_gen', saved('video_gen')),
    visual_gen: resolvedGenerationModelId(models, 'visual_gen', saved('visual_gen')),
  };
}

export function selectionAfterPick(
  current: DesignGenerationSelection,
  slot: DesignGenerationSlot,
  modelId: string,
  models: readonly PublicMultimodalModel[],
): DesignGenerationSelection {
  return readGenerationSelection({ ...current, [slot]: modelId }, models);
}

/** Slots that a reload started at ``reloadStartedEpoch`` must not overwrite.

A write may finish (and drop its pending mark) before a previously issued
``config.get`` resolves; any pick made after that reload started still has
to keep the current UI value.
*/
export function slotsToKeepOnReload(
  pendingSlots: Iterable<DesignGenerationSlot>,
  lastPickEpoch: ReadonlyMap<DesignGenerationSlot, number>,
  reloadStartedEpoch: number,
): DesignGenerationSlot[] {
  const pending = new Set(pendingSlots);
  return DESIGN_GENERATION_SLOTS.filter(
    (slot) => pending.has(slot) || (lastPickEpoch.get(slot) ?? 0) > reloadStartedEpoch,
  );
}

/** Keep in-flight picks when a later config reload would otherwise overwrite them. */
export function selectionForReload(
  saved: DesignGenerationSelection,
  current: DesignGenerationSelection,
  pendingSlots: Iterable<DesignGenerationSlot>,
  models: readonly PublicMultimodalModel[],
): DesignGenerationSelection {
  const pending = new Set(pendingSlots);
  return readGenerationSelection({
    video_gen: pending.has('video_gen') ? current.video_gen : saved.video_gen,
    visual_gen: pending.has('visual_gen') ? current.visual_gen : saved.visual_gen,
  }, models);
}
