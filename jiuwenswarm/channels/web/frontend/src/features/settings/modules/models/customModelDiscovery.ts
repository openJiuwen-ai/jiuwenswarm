import type { TFunction } from 'i18next';
import type { VendorFetchModelsResult } from '../../../../types';
import { normalizeModelOptions } from './modelAdapters';

export type CustomDiscoveryStatusTone = 'neutral' | 'warning';

export type CustomDiscoveryOutcome = {
  options: string[];
  status: string;
  statusTone: CustomDiscoveryStatusTone;
  /** False when the list could not be loaded and manual input is the only way. */
  loaded: boolean;
};

/** How the backend reports a provider that offers no models. */
const EMPTY_LIST_REASON = 'remote returned empty model list';

/** Reasons the backend reports verbatim, mapped onto the shared vendor fetch wording. */
const REASON_KEYS: Record<string, string> = {
  'remote returned HTTP 401': 'remoteAuthFailed',
  'remote returned HTTP 403': 'remoteAuthFailed',
  'remote returned HTTP 404': 'noEndpoint',
  'remote returned HTTP 429': 'remoteRateLimited',
  'remote fetch failed or empty': 'remoteFailed',
  'remote returned unexpected body shape': 'unexpectedBody',
  [EMPTY_LIST_REASON]: 'empty',
};

/** Any other HTTP status is named with its number, which tells a failing proxy from a wrong path. */
const HTTP_STATUS_REASON = /^remote returned HTTP (\d{3})$/;

/** Only OpenAI- and Anthropic-compatible endpoints expose a model list this feature knows how to read. */
export function supportsCustomModelDiscovery(protocol: string): boolean {
  return protocol === 'openai' || protocol === 'anthropic';
}

export function canDiscoverCustomModels(apiBase: string, protocol: string): boolean {
  return supportsCustomModelDiscovery(protocol) && /^https?:\/\//i.test(apiBase.trim());
}

/** One draft connection. Results and retries are tracked per identity so editing the key starts over. */
export function customDiscoveryIdentity(apiBase: string, apiKey: string, protocol: string): string {
  return JSON.stringify([apiBase.trim(), apiKey.trim(), protocol]);
}

export function buildCustomDiscoveryParams(
  apiBase: string,
  apiKey: string,
  protocol: string,
  modelId = '',
): Record<string, unknown> {
  const params: Record<string, unknown> = {
    operation: 'list_models',
    api_base: apiBase.trim(),
    api_key: apiKey.trim(),
    model_provider: protocol === 'anthropic' ? 'Anthropic' : 'OpenAI',
  };
  // Lets the backend resolve a stored credential reference instead of sending it as a token.
  if (modelId) params.model_id = modelId;
  return params;
}

export function customDiscoveryLoading(t: TFunction): CustomDiscoveryOutcome {
  return { options: [], status: t('settingsPanel.models.fetchModelsLoading'), statusTone: 'neutral', loaded: false };
}

/** The wording for a reason the backend reports; empty when the reason is not a known one. */
function describeReason(reason: string | undefined, t: TFunction): string {
  const reasonKey = REASON_KEYS[reason ?? ''];
  if (reasonKey) return t(`settingsPanel.models.fetchReasons.${reasonKey}`);
  const status = HTTP_STATUS_REASON.exec(reason ?? '')?.[1];
  return status ? t('settingsPanel.models.fetchReasons.remoteHttpError', { status }) : '';
}

function customDiscoveryUnavailable(t: TFunction, reason?: string): CustomDiscoveryOutcome {
  const cause = describeReason(reason, t);
  const status = cause
    ? t('settingsPanel.models.customModelsUnavailableWithReason', { reason: cause })
    : t('settingsPanel.models.customModelsUnavailable');
  return { options: [], status, statusTone: 'warning', loaded: false };
}

/** Turn a list_models response into dropdown options and a status line; never throws. */
export function describeCustomDiscovery(result: unknown, t: TFunction): CustomDiscoveryOutcome {
  const payload = result as Partial<VendorFetchModelsResult> | null;
  if (!payload || payload.source !== 'remote') return customDiscoveryUnavailable(t, payload?.reason);
  if (!Array.isArray(payload.models) || !payload.models.every((name) => typeof name === 'string')) {
    return customDiscoveryUnavailable(t);
  }
  const options = normalizeModelOptions(payload.models);
  // A remote source that carries no models reads the way the backend reports an empty list.
  if (options.length === 0) return customDiscoveryUnavailable(t, EMPTY_LIST_REASON);
  return {
    options,
    status: t('settingsPanel.models.fetchModelsRemote', { count: options.length }),
    statusTone: 'neutral',
    loaded: true,
  };
}
