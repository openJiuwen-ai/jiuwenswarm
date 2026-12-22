import type { WebConnectOptions, WebConnectionState, WebError, WsEvent } from '../types';
import { toast as defaultToast } from '../components/ui/Toast/toastStore';

export const WS_AUTH_NOTICE_TOAST_ID = 'ws-auth-required-notice';

export interface WsAuthNoticeClient {
  on: (eventName: string, handler: (event: WsEvent) => void) => () => void;
  onStateChange: (handler: (state: WebConnectionState) => void) => () => void;
  connect: (options?: WebConnectOptions) => Promise<void>;
}

export interface WsAuthNoticeOptions {
  client: WsAuthNoticeClient;
  t: (key: string) => string;
  getConnectOptions: () => WebConnectOptions;
  onError?: (message: string) => void;
  toastApi?: Pick<typeof defaultToast, 'open' | 'close'>;
}

export function isWsAuthPauseErrorCode(code?: string): boolean {
  return code === 'WS_AUTH_REQUIRED' || code === 'WS_AUTH_CHECK_FAILED';
}

/**
 * Subscribe to `connection.auth_required` and display a single deduplicated
 * bilingual notice with a manual retry action. Clears automatically once the
 * connection becomes `ready` or the subscriber unmounts.
 */
export function subscribeWsAuthNotice({
  client,
  t,
  getConnectOptions,
  onError,
  toastApi = defaultToast,
}: WsAuthNoticeOptions): () => void {
  let activeToastKey: number | null = null;

  const clearNotice = () => {
    if (activeToastKey !== null) {
      const keyToClose = activeToastKey;
      activeToastKey = null;
      toastApi.close(keyToClose);
    }
  };

  const unsubEvent = client.on('connection.auth_required', ({ payload }) => {
    const rawReason =
      payload && typeof payload === 'object' ? (payload as Record<string, unknown>).reason : undefined;
    const isCheckFailed = rawReason === 'session_check_failed';
    const messageKey = isCheckFailed ? 'network.wsAuthCheckFailed' : 'network.wsAuthRequired';

    activeToastKey = toastApi.open({
      id: WS_AUTH_NOTICE_TOAST_ID,
      variant: 'warning',
      duration: 0,
      closable: true,
      testId: 'ws-auth-required-toast',
      dataVariant: isCheckFailed ? 'session_check_failed' : 'auth_required',
      content: t(messageKey),
      actions: [
        {
          label: t('common.retry'),
          onClick: () => {
            void client.connect(getConnectOptions()).catch((error) => {
              const webError = error as WebError;
              if (!isWsAuthPauseErrorCode(webError.code)) {
                onError?.(webError.message || 'WebSocket connection error');
              }
            });
          },
        },
      ],
      onClose: (closedKey) => {
        if (activeToastKey === closedKey) {
          activeToastKey = null;
        }
      },
    });
  });

  const unsubState = client.onStateChange((state) => {
    if (state === 'ready') {
      clearNotice();
    }
  });

  return () => {
    unsubEvent();
    unsubState();
    clearNotice();
  };
}
