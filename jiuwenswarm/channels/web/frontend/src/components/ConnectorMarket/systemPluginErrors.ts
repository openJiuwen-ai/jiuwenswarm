import type { TFunction } from 'i18next';
import {
  EXTENSION_HOST_VERSION_MISSING,
  EXTENSION_HOST_VERSION_TOO_LOW,
  EXTENSION_PACKAGE_BUSY,
} from '../../services/extensionsV2Api';

/** The backend reason names the required and running versions; keep them in the copy. */
const HOST_VERSION_REASON = /requires host (.+?),\s*current host is ([^',]+)/;
/**
 * The AgentServer waits for a Gateway load result and reports the failure as
 * ``EXTENSION_LOAD_FAILED`` with the Gateway text, so the code alone is not enough.
 */
const HOST_VERSION_TOO_LOW_TEXT = /host version does not satisfy requires\.host/;
const HOST_VERSION_MISSING_TEXT = /host version was not provided for requires\.host/;

/**
 * Localized failure copy for report codes whose Core message is not user-facing.
 * Unmapped codes keep the backend message so actionable detail is not lost.
 */
export function systemPluginFailureText(
  code: string | undefined | null,
  raw: string | undefined,
  t: TFunction,
): string {
  if (code === EXTENSION_PACKAGE_BUSY) {
    return t('connectorMarket.systemPlugin.busyMessage');
  }
  const text = typeof raw === 'string' ? raw : '';
  if (code === EXTENSION_HOST_VERSION_TOO_LOW || HOST_VERSION_TOO_LOW_TEXT.test(text)) {
    const matched = HOST_VERSION_REASON.exec(text);
    return matched
      ? t('connectorMarket.systemPlugin.hostVersionTooLowWithVersions', {
          required: matched[1].trim(),
          current: matched[2].trim(),
        })
      : t('connectorMarket.systemPlugin.hostVersionTooLow');
  }
  if (code === EXTENSION_HOST_VERSION_MISSING || HOST_VERSION_MISSING_TEXT.test(text)) {
    return t('connectorMarket.systemPlugin.hostVersionUnknown');
  }
  return raw ?? t('connectorMarket.common.loadFailed');
}
