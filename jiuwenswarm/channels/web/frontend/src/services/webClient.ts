import {
  Session,
  WebConnectOptions,
  WebConnectionState,
  WebError,
  WebMessage,
  WebRequestOptions,
  WsEvent,
  WsRequest,
  WsResponse,
} from '../types';
import { getWebTransport, getWsBase } from '../utils/env';
import { resolveUserId } from '../utils/userId';
import { WebHttpClient } from './webHttpClient';
import { readStoredSessionId } from './authClient';
import i18n from '../i18n';
import { appendRuntimeScopeQuery } from './runtimeScope';
import { withExpertUiLanguage } from './expertUiLanguage';
import { withSwarmChatSurface } from './swarmChatSurface';
import { GoalRecord } from '../types/goal';
import { createSessionEventGate } from './sessionEventGate';
import { RuntimeResume } from './runtimeResume';
import { useChatStore } from '../stores/chatStore';
import { browserClientCapabilities } from '../features/webui/client/browserClient.ts';
import { shouldReportWorkerInterruption } from '../features/interruptSettleGuard';
import { generateUuidV4 } from '../utils/uuid';
import { gatewayFetch } from './gatewayFetch';
import {
  NativeConnections, type NativeConnectionHost, type ServiceHandshake, type ConnectionFailure, type WsIngressObserver,
} from './nativeConnections';

type RuntimeResumeQuery = ReturnType<RuntimeResume['queries']>[number];
type RuntimeRecoveryMetadata = Pick<Session, 'status' | 'is_processing'> & { runtime?: Record<string, unknown> };

type EventHandler = (event: WsEvent) => void;
type TypedEventHandler<TPayload> = (event: WsEvent & { payload: TPayload }) => void;
type StateHandler = (state: WebConnectionState) => void;

interface PendingRequest {
  control: boolean;
  settled: Set<() => void>;
  resolve: (value: unknown) => void;
  reject: (reason?: unknown) => void;
  timeoutId: number | undefined;
  awaitRuntimeAccepted: boolean;
  awaitUserAnswerResult: boolean;
}

const MAX_RECONNECT_ATTEMPTS = 5;
const DEFAULT_TIMEOUT_MS = 15000;
const NATIVE_CONNECT_TIMEOUT_MS = 15000;
const MAX_RECOVERY_ATTEMPTS = 3;
const MIN_RECOVERY_RETRY_MS = 1000;

const MAX_RECOVERY_RETRY_MS = 30_000;

/** 暂停期间暂存、恢复后回放的流式事件 */
export const PAUSABLE_STREAM_EVENTS = new Set([
  'chat.delta', 'chat.final', 'chat.media', 'chat.file',
  'chat.tool_call', 'chat.tool_result', 'chat.tool_update',
  'chat.reasoning',
  'todo.updated', 'context.compressed', 'context.usage',
  'chat.subtask_update', 'chat.subagent_activity', 'chat.usage_summary',
]);

export interface PauseBufferHook {
  isActive: () => boolean;
  onBuffer: (event: WsEvent) => void;
}

// 重连后等待适配器注入新声明的上限；超时后宿主会整页刷新，这里只需避免请求瞬间失败。
const DECLARATION_WAIT_MS = 8000;

const LEGACY_EVENT_MAP: Record<string, string> = {
  connection_ack: 'connection.ack',
  content_chunk: 'chat.delta',
  content: 'chat.final',
  media_content: 'chat.media',
  file_content: 'chat.file',
  tool_call: 'chat.tool_call',
  tool_update: 'chat.tool_update',
  tool_result: 'chat.tool_result',
  error: 'chat.error',
  interrupt_result: 'chat.interrupt_result',
  subtask_update: 'chat.subtask_update',
  ask_user_question: 'chat.ask_user_question',
  todo_update: 'todo.updated',
  session_update: 'session.updated',
  processing_status: 'chat.processing_status',
  heartbeat: 'connection.heartbeat',
  security_alert: 'security.alert',
  chat_retract: 'chat.retract',
};

interface DevWsLogEntry {
  direction: 'outgoing' | 'incoming' | 'lifecycle';
  messageType?: 'req' | 'res' | 'event';
  data: unknown;
}

function logDevWsTraffic(entry: DevWsLogEntry): void {
  if (!import.meta.env.DEV) {
    return;
  }

  const data = entry.data as Record<string, unknown> | null;
  if (data && typeof data === 'object') {
    if (data.event === 'client.operation') entry = { ...entry, data: { type: data.type, event: data.event } };
    else if (data.type === 'res') entry = { ...entry, data: { type: data.type, id: data.id, ok: data.ok, code: data.code } };
    else if (typeof data.event === 'string' && data.event.startsWith('webui.')) {
      entry = { ...entry, data: { type: data.type, event: data.event } };
    }
    else if (data.method === 'webui.dispatch') entry = { ...entry, data: { type: data.type, id: data.id, method: data.method } };
    else if ('request_context' in data) {
      const { request_context: _context, ...safe } = data;
      entry = { ...entry, data: safe };
    }
  }
  const body = {
    ...entry,
    at: new Date().toISOString(),
  };

  void fetch('/__dev/ws-log', {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
    },
    body: JSON.stringify(body),
    keepalive: true,
  }).catch(() => {
    // 仅用于本地调试日志，失败时不影响业务逻辑
  });
}

class WebClient {
  private readonly runtimeResume = new RuntimeResume();
  private resumeOwner = '';
  private readonly resumeRequests = new Map<string, Promise<RuntimeRecoveryMetadata | undefined>>();
  private readonly resumeRetryTimers = new Map<string, number>();
  private connectedOnce = false;
  private connectionRetainers = 0;
  retainConnection(): () => void {
    this.connectionRetainers++;
    let released = false;
    return () => {
      if (released) return;
      released = true;
      if (--this.connectionRetainers === 0) void this.disconnect();
    };
  }
  constructor(private readonly nativeService?: ServiceHandshake) {
    if (nativeService) return;
    browserClientCapabilities.setInvocationWaiter((id) => {
      const pending = this.pending.get(id);
      return pending ? new Promise<void>((resolve) => pending.settled.add(resolve)) : Promise.resolve();
    });
    browserClientCapabilities.subscribe(({ phase }) => {
      if (phase !== 'changing') return;
      for (const [id, pending] of this.pending) {
        if (pending.control) continue;
        window.clearTimeout(pending.timeoutId);
        this.finishPending(id);
        pending.reject(this.createWebError(i18n.t('network.requestAborted'), 'CONTEXT_CHANGED', id, false));
      }
    });
  }
  private ws: WebSocket | null = null;
  private wsLifetime?: AbortController;
  private wsIngress?: WsIngressObserver;
  private wsAccount?: string;
  private wsBoundSource?: AbortSignal;

  setWsIngressObserver(observer: WsIngressObserver): void {
    this.wsIngress = observer;
  }

  refreshWsOwnership(): void {
    if (this.ws && this.wsBoundSource?.aborted) void this.connect(this.lastConnectOptions).catch(() => undefined);
  }

  private state: WebConnectionState = 'idle';
  private handlers = new Map<string, Set<EventHandler>>();
  private stateHandlers = new Set<StateHandler>();
  private pending = new Map<string, PendingRequest>();
  private reconnectTimer: number | null = null;
  private reconnectAttempts = 0;
  private manualClose = false;
  private connectPromise: Promise<void> | null = null;
  private lastConnectOptions: WebConnectOptions = {};
  private requestSeq = 0;
  // The gate drops queued events whose account or workspace lifetime was replaced before they were released.
  private readonly sessionEventGate = createSessionEventGate((event) => this.dispatchEventNow(event));

  private resetAccount(): void {
    this.wsIngress?.accountChanged?.();
  }

  getState(): WebConnectionState {
    return this.state;
  }

  onStateChange(handler: StateHandler): () => void {
    this.stateHandlers.add(handler);
    return () => {
      this.stateHandlers.delete(handler);
    };
  }

  on<TPayload = Record<string, unknown>>(eventName: string, handler: TypedEventHandler<TPayload>): () => void {
    const set = this.handlers.get(eventName) ?? new Set<EventHandler>();
    const eventHandler = handler as EventHandler;
    set.add(eventHandler);
    this.handlers.set(eventName, set);

    return () => {
      const target = this.handlers.get(eventName);
      if (!target) {
        return;
      }
      target.delete(eventHandler);
      if (target.size === 0) {
        this.handlers.delete(eventName);
      }
    };
  }

  suspendSessionEvents(sessionId: string): () => void {
    return this.sessionEventGate.suspend(sessionId);
  }

  /** 丢弃已缓冲的会话事件，不再回放（用于账号切换后清理上一个账号的数据）。 */
  discardSessionEvents(sessionId: string): void {
    this.sessionEventGate.discard(sessionId);
  }

  async connect(options: WebConnectOptions = {}): Promise<void> {
    this.lastConnectOptions = options;
    const url = this.buildWsUrl(options);
    const target = new URL(url, window.location.href);
    const account = JSON.stringify([target.origin, target.pathname,
      ...['user_id', 'group_id', 'bot_id', 'auth_session'].map((key) => target.searchParams.get(key))]);
    if (this.wsAccount !== undefined && account !== this.wsAccount) {
      this.resetAccount();
      this.runtimeResume.clear();
      // disconnect retires this.ws synchronously; late callbacks check their original socket.
      if (this.ws) void this.disconnect('WebSocket account changed');
    }
    this.wsAccount = account;

    if (this.wsBoundSource?.aborted) {
      this.runtimeResume.clear();
      // disconnect retires this.ws synchronously; late callbacks check their original socket.
      if (this.ws) void this.disconnect('WebSocket account changed');
    }
    if (this.connectPromise) {
      return this.connectPromise;
    }
    if (this.ws?.readyState === WebSocket.OPEN) {
      return;
    }

    const owner = this.nativeService?.accountId ?? resolveUserId() ?? '';
    if (owner !== this.resumeOwner) this.runtimeResume.clear();
    this.resumeOwner = owner;
    this.manualClose = false;
    this.updateState(this.reconnectAttempts > 0 ? 'reconnecting' : 'connecting');

    this.connectPromise = new Promise<void>((resolve, reject) => {
      const ws = new WebSocket(url);
      this.ws = ws;
      const source = this.wsIngress?.accountSignal();
      this.wsBoundSource = source;
      const lifetime = new AbortController();
      this.wsLifetime = lifetime;
      let openTimeout: number | undefined;
      let settled = false;
      let terminal: ConnectionFailure | undefined;
      const finishOpen = () => {
        window.clearTimeout(openTimeout);
        this.reconnectAttempts = 0;
        this.updateState('ready');
        this.connectPromise = null;
        settled = true;
        resolve();
        if (this.connectedOnce) void this.resumeExecutions();
        this.connectedOnce = true;
      };
      const rejectClosedConnection = () => {
        settled = true;
        reject(this.createWebError(i18n.t('network.connectionClosed'), 'WS_CLOSED', undefined, false));
      };
      // A service socket is never rescheduled on its own: a caller waiting for it learns how it closed.
      const rejectUnopened = (code: number) => {
        settled = true;
        reject(this.createWebError(i18n.t('network.connectionClosedWithCode', { code }), 'WS_DISCONNECTED', undefined, true));
      };
      if (this.nativeService) {
        openTimeout = window.setTimeout(() => {
          if (this.ws === ws && this.state !== 'ready') ws.close(4000, 'Native service timeout');
        }, NATIVE_CONNECT_TIMEOUT_MS);
      }

      ws.onopen = () => {
        if (this.ws !== ws) {
          rejectClosedConnection();
          return;
        }
        logDevWsTraffic({
          direction: 'lifecycle',
          data: { event: 'open' },
        });
        const native = this.nativeService;
        if (native) {
          // The web server holds the credentials behind this identifier.
          ws.send(JSON.stringify({ type: 'webui.service.open', connectionId: native.connectionId }));
        } else {
          finishOpen();
        }
      };

      ws.onmessage = (event) => {
        if (this.ws !== ws || source?.aborted) return;
        this.handleIncoming(event.data, lifetime.signal, source, finishOpen, (failure) => {
          if (terminal) return;
          if (failure.source === 'host.connection' || failure.source === 'ws.handshake' || failure.source === 'ws.close'
            || failure.mappedCode === 'authRejected') {
            // The tunnel sends the original business failure first and closes immediately after the control frame.
            terminal = failure;
          } else {
            this.nativeService?.onFailure(failure);
          }
        });
      };

      ws.onerror = () => {
        if (this.ws !== ws) {
          rejectClosedConnection();
          return;
        }
        logDevWsTraffic({
          direction: 'lifecycle',
          data: { event: 'error' },
        });
        const error = this.createWebError(i18n.t('network.wsError'), 'WS_ERROR', undefined, true);
        this.connectPromise = null;
        if (this.state !== 'ready') {
          settled = true;
          reject(error);
        }
      };

      ws.onclose = (closeEvent) => {
        lifetime.abort();
        window.clearTimeout(openTimeout);
        if (this.ws !== ws) {
          rejectClosedConnection();
          return;
        }
        logDevWsTraffic({
          direction: 'lifecycle',
          data: {
            event: 'close',
            code: closeEvent.code,
            reason: closeEvent.reason,
            wasClean: closeEvent.wasClean,
          },
        });
        this.ws = null;
        this.clearExecutionRecovery();
        this.connectPromise = null;
        const error = this.createWebError(i18n.t('network.connectionClosedWithCode', {
          code: terminal?.rawCode ?? closeEvent.code,
        }), terminal ? terminal.mappedCode ?? String(terminal.rawCode ?? 'WS_DISCONNECTED') : 'WS_DISCONNECTED', undefined, true);
        if (terminal?.rawCode !== undefined) error.rawCode = terminal.rawCode;
        this.rejectAllPending(error);
        if (terminal) {
          this.nativeService?.onFailure(terminal);
          if (!settled) { settled = true; reject(error); }
        }
        if (this.manualClose || closeEvent.code === 1000 || terminal?.origin === 'host' || terminal?.mappedCode === 'authRejected') {
          this.updateState('closed');
          if (this.nativeService && !settled) rejectUnopened(closeEvent.code);
          return;
        }
        this.scheduleReconnect();
        if (this.nativeService && !settled) rejectUnopened(closeEvent.code);
      };
    });

    return this.connectPromise;
  }

  /**
   * 断开后立刻用同一组参数重连。
   *
   * 登录态变化时必须调这个：登录会话 id 是 **WS 握手时**从 cookie / 请求头读的，
   * 之后这条连接就一直用那份值。而登录走的是 HTTP，发生在握手之后——不重连的话，
   * 连接上停留的还是登录前那份，服务端据此取凭据会取不到，
   * 表现为"选了免费模型却跑了配置的模型"。
   */
  async reconnect(reason = 'Auth changed'): Promise<void> {
    const options = this.lastConnectOptions;
    this.wsAccount = undefined;
    this.resetAccount();
    await this.disconnect(reason);
    await this.connect(options);
  }

  disconnect(reason = 'User disconnect'): Promise<void> {
    this.wsLifetime?.abort();
    this.manualClose = true;
    this.clearReconnectTimer();
    this.clearExecutionRecovery();
    this.rejectAllPending(this.createWebError(i18n.t('network.connectionClosed'), 'WS_CLOSED', undefined, false));
    const currentWs = this.ws;
    let closedPromise = Promise.resolve();
    if (currentWs) {
      closedPromise = new Promise<void>((resolve) => {
        let finished = false;
        const finish = () => {
          if (finished) {
            return;
          }
          finished = true;
          resolve();
        };
        const timeoutId = window.setTimeout(() => {
          finish();
        }, 800);
        currentWs.addEventListener(
          'close',
          () => {
            window.clearTimeout(timeoutId);
            finish();
          },
          { once: true },
        );
        currentWs.close(1000, reason);
      });
    }
    this.ws = null;
    this.connectPromise = null;
    this.updateState('closed');
    return closedPromise;
  }

  async request<T = unknown>(
    method: string,
    params?: Record<string, unknown>,
    options: WebRequestOptions = {},
  ): Promise<T> {
    await this.ensureReady();
    if (!this.nativeService) await this.waitForClientContext();

    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      throw this.createWebError(i18n.t('network.connectionUnavailable'), 'WS_NOT_READY', undefined, true);
    }

    const id = this.generateRequestId();
    const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    const frame: WsRequest = {
      type: 'req',
      id,
      method,
      params: this.nativeService ? params : withSwarmChatSurface(method, withExpertUiLanguage(method, params)),
      ...(options.isStream ? { is_stream: true } : {}),
    };
    const message = this.nativeService ? frame : browserClientCapabilities.bindWebSocket(frame);

    // Extension management requests change the declarations themselves; aborting them as
    // the change lands would report a false failure for a completed operation.
    const control = method === 'webui.dispatch' || method.startsWith('extensions.v2.');

    if (!this.nativeService && !control && browserClientCapabilities.isChanging()) {
      throw this.createWebError(i18n.t('network.requestAborted'), 'CONTEXT_CHANGED', id, false);
    }

    return new Promise<T>((resolve, reject) => {
      const timeoutId = timeoutMs === 0 ? undefined : window.setTimeout(() => {
        this.finishPending(id);
        reject(this.createWebError(i18n.t('network.requestTimeout'), 'REQUEST_TIMEOUT', id, true));
      }, timeoutMs);

      const pending: PendingRequest = {
        control, settled: new Set(),
        resolve: (value) => resolve(value as T),
        reject,
        timeoutId,
        awaitRuntimeAccepted: options.awaitRuntimeAccepted === true,
        awaitUserAnswerResult: method === 'chat.user_answer' && options.awaitUserAnswerResult === true,
      };
      this.pending.set(id, pending);

      if (options.signal) {
        const onAbort = () => {
          if (!this.pending.has(id)) {
            return;
          }
          window.clearTimeout(timeoutId);
          this.finishPending(id);
          reject(this.createWebError(i18n.t('network.requestAborted'), 'REQUEST_ABORTED', id, false));
        };
        if (options.signal.aborted) {
          onAbort();
          return;
        }
        options.signal.addEventListener('abort', onAbort, { once: true });
      }

      logDevWsTraffic({
        direction: 'outgoing',
        messageType: 'req',
        data: message,
      });
      try {
        options.onRequestId?.(id);
        this.ws!.send(JSON.stringify(message));
      } catch (error) {
        window.clearTimeout(timeoutId);
        this.finishPending(id);
        reject(error);
      }
    }).then(async (value) => {
      if (method === 'session.get_metadata' && !options.skipExecutionRecovery &&
          !params?.runtime_resume && typeof params?.session_id === 'string') {
        const metadata = value as RuntimeRecoveryMetadata | null;
        const runtime = metadata?.runtime;
        if (
          metadata &&
          (runtime?.recovery_pending === true ||
            (Array.isArray(runtime?.dispatches) && runtime.dispatches.some(dispatch =>
              Array.isArray(dispatch?.pending_interactions) && dispatch.pending_interactions.length > 0)) ||
            (runtime?.is_processing === true && typeof runtime.worker_instance === 'string') ||
            (this.resumeRetryTimers.has(params.session_id) &&
              runtime?.is_processing === false && runtime.history_required === true))
        ) {
          // Recovery applies a newer snapshot. Return that same metadata so the
          // caller cannot overwrite it with the state from the initial query.
          const recovered = await this.recoverSessionExecution(
            params.session_id,
            typeof runtime.worker_instance === 'string' ? runtime.worker_instance : '',
            options.signal,
          );
          if (recovered) return recovered as T;

          // Keep the session details. The first processing snapshot may already have been superseded.
          const { status: _status, is_processing: _isProcessing, runtime: _runtime, ...session } = metadata;
          return session as T;
        }
      }
      return value;
    });
  }

  /**
   * 发出去就不等了——给那些正常路径上压根不会有 res 的 is_stream 请求用（目前是 command.goal
   * 的 set/resume，见 backend-requests.md #4：process_stream/_chunk_to_message 对每个 chunk
   * 无条件 type="event"，没有能产出 res 的分支，连"需要用户确认"这类失败也是走
   * goal.confirm_required 事件）。跟 request() 共用同一套就绪检查（没连上照样立刻抛错，这个
   * 检查本身不依赖等 res），区别只是不注册 pending/不设超时——没有 res 要等，也就没有"超时"
   * 这回事，真实状态全靠调用方自己订阅事件拿。
   */
  async sendFireAndForget(
    method: string,
    params?: Record<string, unknown>,
    options: { isStream?: boolean; signal?: AbortSignal; onRequestId?: (requestId: string) => void } = {},
  ): Promise<void> {
    options.signal?.throwIfAborted();
    await this.ensureReady();
    if (!this.nativeService) await this.waitForClientContext();
    options.signal?.throwIfAborted();

    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      throw this.createWebError(i18n.t('network.connectionUnavailable'), 'WS_NOT_READY', undefined, true);
    }

    const frame: WsRequest = {
      type: 'req',
      id: this.generateRequestId(),
      method,
      params: withSwarmChatSurface(method, params) ?? {},
      ...(options.isStream ? { is_stream: true } : {}),
    };
    const message = this.nativeService ? frame : browserClientCapabilities.bindWebSocket(frame);

    if (!this.nativeService && browserClientCapabilities.isChanging()) {
      throw this.createWebError(i18n.t('network.requestAborted'), 'CONTEXT_CHANGED', message.id, false);
    }

    logDevWsTraffic({
      direction: 'outgoing',
      messageType: 'req',
      data: message,
    });
    options.onRequestId?.(message.id);
    this.ws.send(JSON.stringify(message));
  }

  async ensureReady(): Promise<void> {
    if (this.ws?.readyState === WebSocket.OPEN && this.state === 'ready') {
      return;
    }
    await this.connect(this.lastConnectOptions);
  }

  /**
   * 重连后业务处于“等待新声明”的暂停状态：此时直接发请求会被
   * CLIENT_DECLARATIONS_REQUIRED 判为失败，列表/设置页会短暂报错。
   * 这里等适配器注入快照后再继续发送；超时仍无快照则由宿主整页刷新兜底。
   */
  private async waitForClientContext(): Promise<void> {
    const host = browserClientCapabilities;
    if (!host.isUnavailable()) {
      return;
    }
    await new Promise<void>((resolve) => {
      let timerId = 0;
      const finish = () => {
        window.clearTimeout(timerId);
        unsubscribe();
        resolve();
      };
      const unsubscribe = host.subscribe((change) => {
        if (change.phase === 'ready' && !host.isUnavailable()) {
          finish();
        }
      });
      timerId = window.setTimeout(finish, DECLARATION_WAIT_MS);
    });
  }

  private handleIncoming(
    rawData: string,
    socket: AbortSignal,
    source: AbortSignal | undefined,
    onNativeReady?: () => void,
    onNativeFailure?: (failure: ConnectionFailure) => void,
  ): void {
    let parsed: unknown;
    try {
      parsed = JSON.parse(rawData);
    } catch {
      logDevWsTraffic({
        direction: 'incoming',
        data: { parse: 'failed' },
      });
      return;
    }

    if (this.nativeService && parsed && typeof parsed === 'object' && 'type' in parsed
      && parsed.type === 'webui.service.failed') {
      // The tunnel strips this reserved frame type from upstream traffic.
      onNativeFailure?.(parsed as ConnectionFailure & { type: 'webui.service.failed' });
      return;
    }
    const message = this.normalizeIncoming(parsed);
    if (!message) {
      logDevWsTraffic({
        direction: 'incoming',
        data: { normalize: 'ignored' },
      });
      return;
    }

    logDevWsTraffic({
      direction: 'incoming',
      messageType: message.type,
      data: message,
    });

    if (message.type === 'res') {
      this.resolvePending(message);
      return;
    }

    if (this.nativeService && this.state !== 'ready'
      && (message.event === 'connection.ack' || message.event === 'hello')) onNativeReady?.();
    if (!this.nativeService && !message.event.startsWith('connection.') && !message.event.startsWith('webui.')
      && message.event !== 'client.operation' && message.event !== 'client.declarations'
      && browserClientCapabilities.isUnavailable()) return;

    if (!this.runtimeResume.observe(message)) return;
    this.resolveRuntimeAcceptedPending(message);
    this.wsIngress?.capture(message, socket);
    this.sessionEventGate.dispatch(message, source);
  }

  private normalizeIncoming(input: unknown): WsResponse | WsEvent | null {
    if (!input || typeof input !== 'object') {
      return null;
    }
    const msg = input as Record<string, unknown>;
    const rawType = msg.type;
    if (rawType === 'res') {
      if (typeof msg.id !== 'string') {
        return null;
      }
      return {
        type: 'res',
        id: msg.id,
        ok: Boolean(msg.ok),
        payload: msg.payload,
        error: typeof msg.error === 'string' ? msg.error : undefined,
        code: typeof msg.code === 'string' ? msg.code : undefined,
        rawCode: this.nativeService && typeof msg.rawCode === 'string' ? msg.rawCode : undefined,
      };
    }

    if (rawType === 'event') {
      const eventName = typeof msg.event === 'string' ? msg.event : '';
      if (!eventName) {
        return null;
      }
      const payload = this.normalizePayload(msg.payload);
      return {
        type: 'event',
        // Older gateways wrap control ACKs in chat.final; an ACK must never close a turn.
        event: eventName === 'chat.final' && payload.event_type === 'runtime.accepted' ? 'runtime.accepted' : eventName,
        payload,
        seq: typeof msg.seq === 'number' ? msg.seq : undefined,
        stream_id: typeof msg.stream_id === 'string' ? msg.stream_id : undefined,
      };
    }

    if (typeof rawType === 'string') {
      const mappedEvent = LEGACY_EVENT_MAP[rawType];
      if (!mappedEvent) {
        return null;
      }
      const payload = this.normalizePayload(msg.payload);
      return {
        type: 'event',
        event:
          mappedEvent === 'chat.final' && payload.event_type === 'runtime.accepted' ? 'runtime.accepted' : mappedEvent,
        payload,
      };
    }

    return null;
  }

  private async resumeExecutions(queries = this.runtimeResume.queries(), retryDelayMs = 0): Promise<void> {
    await Promise.allSettled(queries.map((query) => this.resumeExecution(query, retryDelayMs)));
  }

  isRecoveringExecution(sessionId: string): boolean {
    return this.resumeRequests.has(sessionId) || this.resumeRetryTimers.has(sessionId);
  }

  async reconcileIdleExecution(sessionId: string): Promise<void> {
    const local = useChatStore.getState().getRuntime(sessionId);
    if (!local?.foregroundIsProcessing) return;
    const socket = this.ws;
    const owner = this.resumeOwner;
    const turnRevision = local.turnRevision;
    const isCurrent = () => {
      const current = useChatStore.getState().getRuntime(sessionId);
      return this.ws === socket && this.resumeOwner === owner && this.state === 'ready' &&
        current?.turnRevision === turnRevision && current.foregroundIsProcessing &&
        !this.isRecoveringExecution(sessionId);
    };
    if (!isCurrent()) return;

    const readMetadata = () => this.request<RuntimeRecoveryMetadata>('session.get_metadata', {
      session_id: sessionId,
    }, { skipExecutionRecovery: true });
    let metadata: RuntimeRecoveryMetadata;
    try {
      metadata = await readMetadata();
    } catch (error) {
      if ((error as WebError | undefined)?.code !== 'REQUEST_TIMEOUT') throw error;
      if (!isCurrent()) return;
      metadata = await readMetadata();
    }
    if (!isCurrent() || metadata?.runtime?.recovery_pending === true ||
        metadata?.runtime?.is_processing !== false) return;
    this.dispatchEvent({
      type: 'event',
      event: 'chat.processing_status',
      payload: { session_id: sessionId, is_processing: false, runtime_recovery_revision: turnRevision },
    });
  }

  private recoverSessionExecution(
    sessionId: string,
    workerInstance: string,
    signal?: AbortSignal,
  ): Promise<RuntimeRecoveryMetadata | undefined> {
    if (signal?.aborted) return Promise.resolve(undefined);
    const query = this.runtimeResume.queries().find((item) => item.session_id === sessionId) ?? {
      session_id: sessionId,
      runtime_resume: { worker_instance: workerInstance, after: 0 },
    };
    const recovery = this.resumeExecution(query);
    if (!signal) return recovery;
    // A caller can cancel its wait independently of the session's shared subscription.
    return new Promise((resolve, reject) => {
      const onAbort = () => resolve(undefined);
      signal.addEventListener('abort', onAbort, { once: true });
      void recovery.then(resolve, reject).finally(() => signal.removeEventListener('abort', onAbort));
    });
  }

  private clearExecutionRecovery(): void {
    for (const timer of this.resumeRetryTimers.values()) window.clearTimeout(timer);
    this.resumeRetryTimers.clear();
    this.resumeRequests.clear();
  }

  private resumeExecution(query: RuntimeResumeQuery, retryDelayMs = 0): Promise<RuntimeRecoveryMetadata | undefined> {
    const sessionId = query.session_id;
    const existing = this.resumeRequests.get(sessionId);
    if (existing) return existing;
    const timer = this.resumeRetryTimers.get(sessionId);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      this.resumeRetryTimers.delete(sessionId);
    }
    const request = this.queryExecutionRecovery(query, retryDelayMs).finally(() => {
      if (this.resumeRequests.get(sessionId) === request) this.resumeRequests.delete(sessionId);
    });
    this.resumeRequests.set(sessionId, request);
    return request;
  }

  private async queryExecutionRecovery(
    query: RuntimeResumeQuery,
    retryDelayMs: number,
  ): Promise<RuntimeRecoveryMetadata | undefined> {
    const sessionId = query.session_id;
    const socket = this.ws;
    const owner = this.resumeOwner;
    const runtimeKey = this.nativeService?.sessionKey(sessionId) ?? sessionId;
    const turnRevision = useChatStore.getState().getRuntime(runtimeKey)?.turnRevision ?? 0;
    const settlementEpoch = useChatStore.getState().getRuntime(runtimeKey)?.interruptSettledEpoch ?? null;
    const isCurrent = () =>
      this.ws === socket && this.resumeOwner === owner && this.state === 'ready' &&
      (useChatStore.getState().getRuntime(runtimeKey)?.turnRevision ?? 0) === turnRevision;
    const shouldRetry = () =>
      isCurrent() && useChatStore.getState().getRuntime(runtimeKey)?.foregroundIsProcessing;
    const retry = () => {
      if (!shouldRetry()) return;
      const delay = retryDelayMs === 0 ? MIN_RECOVERY_RETRY_MS : Math.min(retryDelayMs * 2, MAX_RECOVERY_RETRY_MS);
      const timer = window.setTimeout(() => {
        this.resumeRetryTimers.delete(sessionId);
        if (!shouldRetry()) return;
        const latest = this.runtimeResume.queries().find((item) => item.session_id === sessionId);
        void this.resumeExecutions([latest ?? query], delay);
      }, delay);
      this.resumeRetryTimers.set(sessionId, timer);
    };
    const attempts = retryDelayMs === 0 ? MAX_RECOVERY_ATTEMPTS : 1;
    for (let attempt = 0; ; attempt += 1) {
      if (!isCurrent()) return;
      try {
        const metadata = await this.request<RuntimeRecoveryMetadata>('session.get_metadata', query, {
          timeoutMs: 10_000,
        });
        if (!isCurrent()) return;
        const runtime = metadata?.runtime;
        if (!runtime) return metadata;
        this.dispatchEvent({
          type: 'event',
          event: 'runtime.snapshot',
          payload: {
            ...runtime, session_id: query.session_id,
            runtime_recovery_revision: turnRevision,
            runtime_recovery_settlement: settlementEpoch,
          },
        });
        if (runtime.recovery_pending === true) {
          // An unfinished snapshot cannot clear a running task. Retry only the
          // metadata/cursor query, preserving the original accepted execution.
          if (attempt + 1 < attempts) {
            const delay =
              typeof runtime.retry_after_ms === 'number' && Number.isFinite(runtime.retry_after_ms)
                ? Math.max(100, Math.min(1000, runtime.retry_after_ms))
                : 300;
            await new Promise<void>((resolve) => window.setTimeout(resolve, delay));
            continue;
          }
          retry();
          return metadata;
        }
        const localRuntime = useChatStore.getState().getRuntime(runtimeKey);
        const missingTerminal = runtime.is_processing === false && localRuntime?.foregroundIsProcessing === true;
        const segments = localRuntime?.reasoningSegments;
        const lastReasoning = segments?.[segments.length - 1];
        if (typeof runtime.is_processing === 'boolean') {
          this.dispatchEvent({
            type: 'event',
            event: 'chat.processing_status',
            payload: {
              session_id: sessionId,
              is_processing: runtime.is_processing,
              runtime_recovery_revision: turnRevision,
              ...(missingTerminal && lastReasoning && !lastReasoning.closed
                ? { timestamp: lastReasoning.updatedAt }
                : {}),
            },
          });
        }
        const dispatches = Array.isArray(runtime.dispatches) ? runtime.dispatches : [];
        // A worker-instance mismatch invalidates the resume cursor and requires
        // a history reload, but an idle session was not interrupted. Treat the
        // snapshot as an execution failure only while work is still active.
        if (shouldReportWorkerInterruption(
          runtime.interrupted === true,
          runtime.is_processing === true,
          localRuntime?.foregroundIsProcessing === true,
        )) {
          this.dispatchEvent({
            type: 'event',
            event: 'chat.error',
            payload: {
              session_id: query.session_id,
              code: 'WORKER_EXECUTION_INTERRUPTED',
              error: i18n.t('network.workerExecutionInterrupted'),
              recoverable: false,
            },
          });
        }
        for (const dispatch of dispatches) {
          const interactions = Array.isArray(dispatch.pending_interactions) ? dispatch.pending_interactions : [];
          for (const interaction of interactions) {
            if (typeof interaction.event_type === 'string') {
              this.dispatchEvent({
                type: 'event',
                event: interaction.event_type,
                payload: { ...interaction, session_id: query.session_id },
              });
            }
          }
        }
        if (runtime.history_required === true || missingTerminal) {
          this.dispatchEvent({
            type: 'event',
            event: 'runtime.history_required',
            payload: { session_id: sessionId },
          });
        }
        return metadata;
      } catch (error) {
        if ((error as WebError | undefined)?.code === 'REQUEST_TIMEOUT') retry();
        return;
      }
    }
  }

  private normalizePayload(payload: unknown): Record<string, unknown> {
    if (!payload || typeof payload !== 'object') {
      return {};
    }
    return payload as Record<string, unknown>;
  }

  private resolvePending(message: WsResponse): void {
    const pending = this.pending.get(message.id);
    if (!pending) {
      return;
    }
    if (message.ok && pending.awaitRuntimeAccepted) {
      return;
    }
    if (message.ok && pending.awaitUserAnswerResult &&
      typeof this.normalizePayload(message.payload).resolved !== 'boolean') {
      return;
    }
    window.clearTimeout(pending.timeoutId);
    this.finishPending(message.id);

    if (message.ok) {
      pending.resolve(message.payload);
      return;
    }

    const error = this.createWebError(message.error ?? i18n.t('network.requestFailed'), message.code,
      message.id, this.isRetriableCode(message.code), message.payload);
    if (message.rawCode !== undefined) error.rawCode = message.rawCode;
    pending.reject(error);
  }

  private resolveRuntimeAcceptedPending(message: WsEvent): void {
    if (message.event !== 'runtime.accepted' && message.event !== 'chat.error') {
      return;
    }
    const requestId = message.payload.request_id;
    if (typeof requestId !== 'string') {
      return;
    }
    const pending = this.pending.get(requestId);
    if (!pending || (!pending.awaitRuntimeAccepted &&
      !(message.event === 'chat.error' && pending.awaitUserAnswerResult))) {
      return;
    }
    window.clearTimeout(pending.timeoutId);
    this.finishPending(requestId);
    if (message.event === 'runtime.accepted') {
      pending.resolve(message.payload);
      return;
    }
    const error = typeof message.payload.error === 'string' ? message.payload.error : i18n.t('network.requestFailed');
    const code = typeof message.payload.code === 'string' ? message.payload.code : undefined;
    pending.reject(this.createWebError(error, code, requestId, true, message.payload));
  }

  private dispatchEvent(event: WsEvent): void {
    this.sessionEventGate.dispatch(event);
  }

  /** 把定时任务监听流上的帧送进现有 chat.* 处理。长连接模式用不到。 */
  injectEvent(event: WsEvent): void {
    this.dispatchEvent(event);
  }

  private dispatchEventNow(event: WsEvent): void {
    this.wsIngress?.deliver(event);
    const handlers = this.handlers.get(event.event);
    if (!handlers || handlers.size === 0) {
      return;
    }
    handlers.forEach((handler) => {
      handler(event);
    });
  }

  private scheduleReconnect(): void {
    this.clearReconnectTimer();
    this.reconnectAttempts += 1;
    this.updateState('reconnecting');

    // 前 N 次使用指数退避，超过后改为固定间隔持续重试，后端恢复后能自动检测并恢复连接
    const delay =
      this.reconnectAttempts <= MAX_RECONNECT_ATTEMPTS
        ? Math.min(1000 * 2 ** (this.reconnectAttempts - 1), 30000)
        : 2000; // 每 2 秒持续尝试

    this.reconnectTimer = window.setTimeout(() => {
      void this.connect(this.lastConnectOptions).catch(() => undefined);
    }, delay);
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private rejectAllPending(error: WebError): void {
    this.pending.forEach((entry, id) => {
      window.clearTimeout(entry.timeoutId);
      this.finishPending(id);
      entry.reject(error);
    });
    this.pending.clear();
  }

  private finishPending(id: string): void {
    const pending = this.pending.get(id);
    this.pending.delete(id);
    pending?.settled.forEach((resolve) => resolve());
  }

  private updateState(state: WebConnectionState): void {
    this.state = state;
    // 重连成功后若始终收不到声明，由宿主在超时后整页刷新，避免导航请求永久被
    // CLIENT_DECLARATIONS_REQUIRED 拦截；断开期间不启动该计时。
    if (!this.nativeService) {
      if (state === 'ready') browserClientCapabilities.armDeclarationTimeout();
      else browserClientCapabilities.clearDeclarationTimeout();
      if (state === 'closed' || state === 'reconnecting') browserClientCapabilities.suspendConnection();
    }
    this.stateHandlers.forEach((handler) => {
      handler(state);
    });
  }

  private buildWsUrl(options: WebConnectOptions): string {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    if (this.nativeService) {
      // The web server serves the tunnel beside the gateway socket, on the same base.
      const base = getWsBase() || `${protocol}//${window.location.host}`;
      const tunnel = `${base.endsWith('/ws') ? base : `${base}/ws`}/webui-service`;
      // A browser WebSocket carries no custom header, so the login session travels as a query.
      const authSession = readStoredSessionId();
      return authSession ? `${tunnel}?auth_session=${encodeURIComponent(authSession)}` : tunnel;
    }
    const wsBase = getWsBase();
    const host = window.location.host;
    const base = wsBase || `${protocol}//${host}`;
    const path = base.endsWith('/ws') || base.endsWith('/ws/gateway') ? '' : '/ws';
    const params = new URLSearchParams();
    if (options.provider) params.set('provider', options.provider);
    if (options.apiKey) params.set('api_key', options.apiKey);
    if (options.apiBase) params.set('api_base', options.apiBase);
    if (options.model) params.set('model', options.model);
    if (options.projectDir) params.set('project_dir', options.projectDir);
    // 浏览器 new WebSocket 无法设置自定义 header，身份走 query：
    // user_id / group_id / bot_id（见 runtimeScope.ts；个人版可仅有 user_id）。
    appendRuntimeScopeQuery(params);
    // 鸿蒙 WebView 拿不到系统浏览器的登录 cookie，也不能给 WebSocket 设置自定义 header。
    // authClient 在本地存下的会话 id 通过 query 传给 Gateway，登录后重连时重新读取。
    const authSession = readStoredSessionId();
    if (authSession) params.set('auth_session', authSession);
    const query = params.toString();
    const target = `${base}${path}`;
    return query ? `${target}?${query}` : target;
  }

  private generateRequestId(): string {
    this.requestSeq += 1;
    const stamp = Date.now().toString(36);
    return `req_${stamp}_${this.requestSeq}${this.nativeService ? `_${generateUuidV4()}` : ''}`;
  }

  private createWebError(
    message: string,
    code?: string,
    requestId?: string,
    retriable = false,
    payload?: unknown,
  ): WebError {
    const error = new Error(code === 'NATIVE_SERVICE_UNAVAILABLE' ? i18n.t('network.connectionUnavailable') : message) as WebError;
    error.code = code;
    error.requestId = requestId;
    error.retriable = retriable;
    error.payload = payload;
    return error;
  }

  private isRetriableCode(code?: string): boolean {
    return code === 'REQUEST_TIMEOUT' || code === 'WS_DISCONNECTED' || code === 'WS_NOT_READY';
  }
}

export const webClient =
  getWebTransport() === 'http' ? new WebHttpClient() : new WebClient();
const nativeConnectionHost: NativeConnectionHost = {
  // The connection API is served under the tunnel's path, reached through the gateway socket's base.
  base: getWsBase().replace(/^ws/, 'http'),
  session: readStoredSessionId,
  localFetch: gatewayFetch,
};
export const nativeConnections = new NativeConnections(
  webClient,
  (handshake) => new WebClient(handshake),
  nativeConnectionHost,
);

export async function webRequest<T = unknown>(
  method: string,
  params?: Record<string, unknown>,
  options?: WebRequestOptions,
): Promise<T> {
  return nativeConnections.request<T>(method, params, options);
}

// ── SwarmFlow workflow 分页 RPC 封装（command.workflows） ─────────

export interface WorkflowListResponse {
  type?: string;
  workflows?: unknown[];
  session_id?: string;
  total?: number;
  has_more?: boolean;
}

export interface WorkflowDetailResponse {
  type?: string;
  workflow?: unknown;
  session_id?: string;
  phase_total?: number;
  has_more?: boolean;
}

export interface WorkflowPhaseResponse {
  type?: string;
  phase?: unknown;
  session_id?: string;
  agent_total?: number;
  has_more?: boolean;
  error?: unknown;
}

export interface WorkflowAgentResponse {
  type?: string;
  agent?: unknown;
  session_id?: string;
  error?: unknown;
}

export async function requestWorkflowList(
  sessionId: string,
  offset = 0,
  limit?: number,
): Promise<WorkflowListResponse> {
  return webRequest<WorkflowListResponse>('command.workflows', {
    session_id: sessionId,
    action: 'list',
    offset,
    ...(limit == null ? {} : { limit }),
  });
}

export async function requestWorkflowDetail(
  sessionId: string,
  workflowId: string,
  phaseOffset = 0,
  phaseLimit?: number,
): Promise<WorkflowDetailResponse> {
  return webRequest<WorkflowDetailResponse>('command.workflows', {
    session_id: sessionId,
    action: 'get_workflow',
    workflow_id: workflowId,
    phase_offset: phaseOffset,
    ...(phaseLimit == null ? {} : { phase_limit: phaseLimit }),
  });
}

export async function requestPhaseAgents(
  sessionId: string,
  workflowId: string,
  phaseId: string,
  agentOffset = 0,
  agentLimit?: number,
): Promise<WorkflowPhaseResponse> {
  return webRequest<WorkflowPhaseResponse>('command.workflows', {
    session_id: sessionId,
    action: 'get_phase',
    workflow_id: workflowId,
    phase_id: phaseId,
    agent_offset: agentOffset,
    ...(agentLimit == null ? {} : { agent_limit: agentLimit }),
  });
}

export async function requestAgentDetail(
  sessionId: string,
  workflowId: string,
  phaseId: string,
  agentId: string,
): Promise<WorkflowAgentResponse> {
  return webRequest<WorkflowAgentResponse>('command.workflows', {
    session_id: sessionId,
    action: 'get_agent',
    workflow_id: workflowId,
    phase_id: phaseId,
    agent_id: agentId,
  });
}

interface GoalCommandResponsePayload {
  action?: string;
  message?: string;
  goal?: GoalRecord | null;
  record?: GoalRecord | null;
  cleared_goal?: GoalRecord | null;
  existing_goal?: GoalRecord | null;
  requested_objective?: string | null;
  code?: string | null;
}

/**
 * Goal（持续目标）控制里"有真正 res"的三个一次性动作：get/pause/clear。这三个走的是非流式
 * 一次性响应（interface.py 的 process_message()），正常应该秒回，用默认超时兜底——这里超时
 * 是真的有问题，不是误判。见 cjh/goal/Goal持续目标Web前端对接.md §4。
 * clear 成功后 goal 应视为已清空，不用 cleared_goal 兜底出一个"已清除的目标"。
 */
export async function requestGoalAction(params: {
  sessionId: string;
  action: 'get' | 'pause' | 'clear';
  /** 当前会话模式（如 'agent'），协议文档 v2 §2.1 要求带上，不要写死 'code.normal' */
  mode?: string;
}): Promise<GoalRecord | null> {
  const { sessionId, action, mode } = params;
  const payload = await webRequest<GoalCommandResponsePayload>('command.goal', {
    session_id: sessionId,
    action,
    mode: mode ?? 'agent',
  });
  if (action === 'clear') {
    return null;
  }
  return payload?.goal ?? payload?.record ?? null;
}

/**
 * set/resume：is_stream:true，抢到监听席位后正常路径上永远不会有 res——`process_stream`/
 * `_chunk_to_message`（gateway/message_handler/message_handler.py）对每个 chunk 无条件
 * `type="event"`，没有能产出 res 的分支；连"目标已存在，需要 overwrite_confirmed 确认"这类
 * 失败，协议里对应的也是 `goal.confirm_required` 事件，不是 res（见 backend-requests.md #4）。
 * 所以这两个动作干脆不等 res：发出去就返回，真实状态全靠 goal.snapshot/goal.updated 事件驱动
 * （`useWebSocket.ts` 的 `applyGoalSnapshot`），不再需要一个"等不到就超时"的 Promise。
 */
export async function sendGoalStreamCommand(params: {
  sessionId: string;
  action: 'set' | 'resume';
  objective?: string;
  mode?: string;
  modelName?: string | null;
  modelParams?: Record<string, unknown>;
  onRequestId?: (requestId: string) => void;
}): Promise<void> {
  const { sessionId, action, objective, mode, modelName, modelParams, onRequestId } = params;
  const outgoingModel =
    modelParams && Object.keys(modelParams).length > 0
      ? modelParams
      : modelName
        ? { model_name: modelName }
        : {};
  await nativeConnections.sendStream('command.goal', {
    session_id: sessionId,
    action,
    mode: mode ?? 'agent',
    ...(action === 'set' ? { objective, overwrite_confirmed: true } : {}),
    ...outgoingModel,
  }, onRequestId);
}

// Expose webClient to window for debugging in development
if (import.meta.env.DEV) {
  (window as any).webClient = webClient;
}

export type { WsEvent, WebMessage };
