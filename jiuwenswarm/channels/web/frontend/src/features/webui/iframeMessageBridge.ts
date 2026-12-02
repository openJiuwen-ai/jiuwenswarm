export const WEBUI_IFRAME_MESSAGE_EVENT = 'jiuwenswarm:webui-iframe-message';
export const WEBUI_IFRAME_SEND_EVENT = 'jiuwenswarm:webui-iframe-send';
export const TRAJECTORY_SWARMSKILL_PACKAGE_ID = 'jiuwenswarm.trajectory-swarmskill';
export const TRAJECTORY_SWARMSKILL_SOURCE = 'trajectory-swarmskill';
export const TRAJECTORY_SELECT_RANGES = 'select_ranges';
export const TRAJECTORY_SELECTION_RESULT = 'selection_result';

/** Host policy; plugin-authored schema cannot grant this capability. */
export function allowsIframeMessageBridge(packageId: string, slotId: string): boolean {
  return packageId === TRAJECTORY_SWARMSKILL_PACKAGE_ID && slotId === 'conversation.panel.right';
}

export interface WebUIIframeMessageDetail {
  packageId: string;
  sessionId: string;
  message: unknown;
}

export function publishWebUIIframeMessage(detail: WebUIIframeMessageDetail): void {
  window.dispatchEvent(new CustomEvent(WEBUI_IFRAME_MESSAGE_EVENT, { detail }));
}

export function sendWebUIIframeMessage(detail: WebUIIframeMessageDetail): void {
  window.dispatchEvent(new CustomEvent(WEBUI_IFRAME_SEND_EVENT, { detail }));
}

/** Bind replies to a verified origin or to the requesting opaque document's port. */
export function bindIframeMessageBridge(
  frame: HTMLIFrameElement,
  scope: { packageId: string; sessionId: string; sourceOrigin: string | null; opaqueToken: string | null },
): () => void {
  const replies = new Map<string, MessagePort>();
  const onMessage = (event: MessageEvent<unknown>) => {
    if (event.source !== frame.contentWindow) return;
    if (scope.sourceOrigin !== null && event.origin !== scope.sourceOrigin) return;
    if (scope.sourceOrigin === null && event.origin !== 'null') return;
    if (!event.data || typeof event.data !== 'object' || Array.isArray(event.data)) return;
    const message = event.data as Record<string, unknown>;
    if (scope.sourceOrigin === null) {
      // Sandboxed documents have opaque origins. Never send their data to a WindowProxy:
      // a transferred port belongs to the original document and cannot follow navigation.
      if (!scope.opaqueToken || message.bridge_token !== scope.opaqueToken || !event.ports[0]) return;
      if (typeof message.request_id !== 'string' || !message.request_id) return;
      if (replies.has(message.request_id)) return;
      replies.set(message.request_id, event.ports[0]);
    }
    const payload = { ...message };
    delete payload.bridge_token;
    publishWebUIIframeMessage({ packageId: scope.packageId, sessionId: scope.sessionId, message: payload });
  };
  const onReply = (event: Event) => {
    const detail = (event as CustomEvent<WebUIIframeMessageDetail>).detail;
    if (detail?.packageId !== scope.packageId || detail.sessionId !== scope.sessionId) return;
    if (scope.sourceOrigin !== null) {
      frame.contentWindow?.postMessage(detail.message, scope.sourceOrigin);
      return;
    }
    const message = detail.message as { request_id?: string } | null;
    const requestId = message?.request_id;
    if (!requestId) return;
    const port = replies.get(requestId);
    if (!port) return;
    replies.delete(requestId);
    port.postMessage(detail.message);
    port.close();
  };
  const closePorts = () => {
    for (const port of replies.values()) port.close();
    replies.clear();
  };
  window.addEventListener('message', onMessage);
  window.addEventListener(WEBUI_IFRAME_SEND_EVENT, onReply);
  frame.addEventListener('load', closePorts);
  return () => {
    window.removeEventListener('message', onMessage);
    window.removeEventListener(WEBUI_IFRAME_SEND_EVENT, onReply);
    frame.removeEventListener('load', closePorts);
    closePorts();
  };
}
