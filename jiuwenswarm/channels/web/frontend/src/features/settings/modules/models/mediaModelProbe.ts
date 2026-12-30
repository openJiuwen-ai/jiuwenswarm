// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import type { VendorPresetMap } from '../../../../types';
import type { SettingsRequest } from '../../services/settingsContract';
import type { MediaModelDraft } from '../agent/mediaModelConfig';
import { buildMediaModelValidationPayload } from '../agent/mediaModelConfig';
import type { VectorModelDraft } from './vectorModelConfig';

/** ``config.validate_model`` operations handled by the modality probes. */
export type ProbeOperation = 'validate_vision' | 'validate_audio' | 'validate_embed';

export const VECTOR_PROBE_OPERATION: ProbeOperation = 'validate_embed';

export type ProbeOutcome =
  | { success: true }
  | { success: false; failedOperation?: ProbeOperation; detail: string };

/** Probe operations for a multimodal model's capabilities; video reuses the vision probe. */
export function probeOperationsForCapabilities(capabilities: readonly string[]): ProbeOperation[] {
  const operations: ProbeOperation[] = [];
  if (capabilities.includes('vision') || capabilities.includes('video')) operations.push('validate_vision');
  if (capabilities.includes('audio')) operations.push('validate_audio');
  return operations;
}

function probeCapabilityLabelKey(operation: ProbeOperation): string {
  if (operation === 'validate_vision') return 'settingsPanel.multimodal.tools.vision';
  if (operation === 'validate_audio') return 'settingsPanel.multimodal.tools.audio';
  return 'settingsPanel.vector.tab';
}

/** Card-level probe of a saved multimodal model; the backend loads the decrypted connection. */
export function buildStoredMediaProbePayload(modelId: string, operation: ProbeOperation): Record<string, unknown> {
  return { operation, model_id: modelId };
}

/** Dialog-level probe of an unsaved multimodal draft connection. */
export function buildMediaDraftProbePayloads(
  operations: readonly ProbeOperation[],
  draft: MediaModelDraft,
  catalog: VendorPresetMap,
  options: { apiKeyFallback?: string } = {},
): { operation: ProbeOperation; params: Record<string, unknown> }[] {
  return operations.map((operation) => ({
    operation,
    params: {
      operation,
      ...buildMediaModelValidationPayload(draft, catalog, options),
    },
  }));
}

/** Card-level probe of the saved vector model; the backend falls back to the saved embed config. */
export function buildStoredVectorProbePayload(): Record<string, unknown> {
  return { operation: VECTOR_PROBE_OPERATION };
}

/** Dialog-level probe of an unsaved vector model draft; a blank key keeps the saved key. */
export function buildVectorDraftProbePayload(draft: VectorModelDraft): Record<string, unknown> {
  return {
    operation: VECTOR_PROBE_OPERATION,
    api_base: draft.base_url.trim(),
    model: draft.model.trim(),
    api_key: draft.api_key.trim(),
  };
}

/** Run probe payloads in order; the first failure ends the run and names its operation. */
export async function runProbePayloads(
  request: SettingsRequest,
  payloads: readonly { operation: ProbeOperation; params: Record<string, unknown> }[],
): Promise<ProbeOutcome> {
  for (const payload of payloads) {
    try {
      await request('config.validate_model', payload.params, { timeoutMs: 60_000 });
    } catch (error) {
      const detail = error instanceof Error ? error.message.trim() : '';
      return { success: false, failedOperation: payload.operation, detail };
    }
  }
  return { success: true };
}

export function describeProbeOutcome(
  outcome: ProbeOutcome,
  t: (key: string, values?: Record<string, unknown>) => string,
): string {
  if (outcome.success) return t('settingsPanel.models.validationOk');
  const label = outcome.failedOperation && outcome.failedOperation !== VECTOR_PROBE_OPERATION
    ? t(probeCapabilityLabelKey(outcome.failedOperation))
    : '';
  const detail = [label, outcome.detail].filter(Boolean).join(': ');
  return detail
    ? t('settingsPanel.models.validationFailedWithDetail', { detail })
    : t('settingsPanel.models.validationFailed');
}
