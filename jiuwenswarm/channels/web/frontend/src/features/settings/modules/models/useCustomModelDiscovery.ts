import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { SettingsRequest } from '../../services/settingsContract';
import {
  buildCustomDiscoveryParams,
  canDiscoverCustomModels,
  customDiscoveryIdentity,
  customDiscoveryLoading,
  describeCustomDiscovery,
  type CustomDiscoveryOutcome,
} from './customModelDiscovery';

type DiscoveryState = CustomDiscoveryOutcome & { identity: string; fetching: boolean };

const IDLE: DiscoveryState = {
  identity: '',
  options: [],
  status: '',
  statusTone: 'neutral',
  loaded: false,
  fetching: false,
};

/**
 * Fetch the model list of a custom provider so the model name can be picked from a list.
 *
 * The list is only a suggestion source: a failed or empty fetch leaves manual input
 * untouched. State belongs to one draft connection (address, key, protocol); once any
 * of them changes, the previous result and status are no longer shown.
 */
export function useCustomModelDiscovery({
  active,
  apiBase,
  apiKey,
  protocol,
  modelId = '',
  request,
}: {
  active: boolean;
  apiBase: string;
  apiKey: string;
  protocol: string;
  /** Identifies a saved entry so its stored credential reference can be resolved server-side. */
  modelId?: string;
  request: SettingsRequest;
}) {
  const { t } = useTranslation();
  const identity = customDiscoveryIdentity(apiBase, apiKey, protocol);
  const eligible = active && canDiscoverCustomModels(apiBase, protocol);
  const [state, setState] = useState<DiscoveryState>(IDLE);
  const requestId = useRef(0);
  /** Identities whose latest attempt finished, whether or not it found models. */
  const settled = useRef(new Set<string>());
  const inFlight = useRef(new Set<string>());

  const run = useCallback(async () => {
    if (!eligible || inFlight.current.has(identity)) return;
    const currentRequestId = ++requestId.current;
    inFlight.current.add(identity);
    setState({ ...customDiscoveryLoading(t), identity, fetching: true });
    let outcome: CustomDiscoveryOutcome;
    try {
      outcome = describeCustomDiscovery(
        await request(
          'config.validate_model',
          buildCustomDiscoveryParams(apiBase, apiKey, protocol, modelId),
          { timeoutMs: 15_000 },
        ),
        t,
      );
    } catch {
      outcome = describeCustomDiscovery(null, t);
    }
    inFlight.current.delete(identity);
    settled.current.add(identity);
    // A newer request owns the visible state; this result is still remembered for its own identity.
    if (currentRequestId !== requestId.current) return;
    setState({ ...outcome, identity, fetching: false });
  }, [apiBase, apiKey, eligible, identity, modelId, protocol, request, t]);

  /** Fetch once per draft connection; a failed attempt waits for refresh or changed credentials. */
  const ensureLoaded = useCallback(() => {
    if (settled.current.has(identity)) return;
    void run();
  }, [identity, run]);

  const refresh = useCallback(() => {
    void run();
  }, [run]);

  /** Leaving the address or key field. Waits for both, so moving from the address to an
   *  empty key field does not send a request the provider is bound to reject. */
  const onConnectionFieldBlur = useCallback(() => {
    if (apiKey.trim()) ensureLoaded();
  }, [apiKey, ensureLoaded]);

  useEffect(() => {
    // Fires when the field becomes ready for a custom vendor: on mount, or once an
    // asynchronously loaded vendor catalog has settled which vendor this is. Editing the
    // connection fields afterwards does not re-run it, so typing an address never sends
    // requests for half-typed URLs; those wait for leaving a field or opening the list.
    // No cleanup invalidates a request on purpose. One already in flight belongs to its
    // connection identity and only shows while that identity is current, so leaving and
    // returning to the custom vendor keeps waiting for it instead of sending a second one.
    if (active && apiBase.trim() && apiKey.trim()) void run();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);

  const current = eligible && state.identity === identity ? state : IDLE;
  return {
    supported: eligible,
    options: current.options,
    status: current.status,
    statusTone: current.statusTone,
    fetching: current.fetching,
    ensureLoaded,
    onConnectionFieldBlur,
    refresh,
  };
}
