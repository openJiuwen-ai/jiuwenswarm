import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  sendWebUIIframeMessage,
  TRAJECTORY_SELECT_RANGES,
  TRAJECTORY_SELECTION_RESULT,
  TRAJECTORY_SWARMSKILL_PACKAGE_ID,
  TRAJECTORY_SWARMSKILL_SOURCE,
  WEBUI_IFRAME_MESSAGE_EVENT,
  type WebUIIframeMessageDetail,
} from '../webui/iframeMessageBridge';

export interface PluginTrajectorySelection {
  requestId: string;
  packageId: string;
  sessionId: string;
}

export interface PluginTrajectorySelectionResult {
  requestId: string;
  ranges?: Array<{ subject_id: string; start_unix_nano: string; end_unix_nano: string }>;
  cancelled?: boolean;
}

function reply(request: PluginTrajectorySelection, result: PluginTrajectorySelectionResult): void {
  sendWebUIIframeMessage({
    packageId: request.packageId,
    sessionId: request.sessionId,
    message: {
      source: TRAJECTORY_SWARMSKILL_SOURCE,
      type: TRAJECTORY_SELECTION_RESULT,
      request_id: request.requestId,
      ranges: result.ranges ?? [],
      cancelled: result.cancelled === true,
    },
  });
}

/** Keep a selection request owned by one currently available chat session. */
export function usePluginTrajectorySelection(
  sessionId: string,
  available: boolean,
  selectView: (view: 'chat' | 'diagnosis') => void,
) {
  const [selection, setSelection] = useState<PluginTrajectorySelection | null>(null);
  const pending = useRef<PluginTrajectorySelection | null>(null);
  const current = useRef({ sessionId, available });
  current.current = { sessionId, available };

  useLayoutEffect(() => {
    const request = pending.current;
    if (!request || (request.sessionId === sessionId && available)) return;
    pending.current = null;
    setSelection(null);
    reply(request, { requestId: request.requestId, cancelled: true });
  }, [sessionId, available]);

  useEffect(() => {
    const onMessage = (event: Event) => {
      const detail = (event as CustomEvent<WebUIIframeMessageDetail>).detail;
      if (detail?.packageId !== TRAJECTORY_SWARMSKILL_PACKAGE_ID
        || detail.sessionId !== current.current.sessionId) return;
      const payload = detail.message as Record<string, unknown> | null;
      if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return;
      if (payload.source !== TRAJECTORY_SWARMSKILL_SOURCE || payload.type !== TRAJECTORY_SELECT_RANGES) return;
      if (typeof payload.request_id !== 'string' || !payload.request_id) return;
      const request = { requestId: payload.request_id, packageId: detail.packageId, sessionId: detail.sessionId };
      if (!current.current.available) {
        reply(request, { requestId: request.requestId, cancelled: true });
        return;
      }
      if (pending.current) reply(pending.current, { requestId: pending.current.requestId, cancelled: true });
      pending.current = request;
      setSelection(request);
      selectView('diagnosis');
    };
    window.addEventListener(WEBUI_IFRAME_MESSAGE_EVENT, onMessage);
    return () => window.removeEventListener(WEBUI_IFRAME_MESSAGE_EVENT, onMessage);
  }, [sessionId, available, selectView]);

  useEffect(() => () => {
    const request = pending.current;
    pending.current = null;
    if (request) reply(request, { requestId: request.requestId, cancelled: true });
  }, []);

  const complete = useCallback((result: PluginTrajectorySelectionResult) => {
    const request = pending.current;
    if (!request || result.requestId !== request.requestId) return;
    pending.current = null;
    setSelection(null);
    const owned = request.sessionId === current.current.sessionId && current.current.available;
    reply(request, owned ? result : { requestId: request.requestId, cancelled: true });
    if (owned) selectView('chat');
  }, [selectView]);

  return { selection: selection?.sessionId === sessionId && available ? selection : null, complete };
}
