export const WEBUI_IFRAME_MESSAGE_EVENT = 'jiuwenswarm:webui-iframe-message';
export const WEBUI_IFRAME_SEND_EVENT = 'jiuwenswarm:webui-iframe-send';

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
