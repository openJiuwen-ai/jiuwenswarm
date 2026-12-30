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
import { getDefaultRequestTimeoutMs } from '../utils/requestTimeout';
import { isEnterprise } from '../edition';
import { resolveUserId } from '../utils/userId';
import { WebHttpClient } from './webHttpClient';
import { readStoredSessionId } from './authClient';
import i18n from '../i18n';
import { appendRuntimeScopeQuery } from './runtimeScope';
import { withExpertUiLanguage } from './expertUiLanguage';
import { withSwarmChatSurface } from './swarmChatSurface';
import type { GoalExtension, GoalRecord } from '../types/goal';
import { createSessionEventGate } from './sessionEventGate';
import { RuntimeResume } from './runtimeResume';
import { useChatStore } from '../stores/chatStore';
import { browserClientCapabilities } from '../features/webui/client/browserClient.ts';
import { clearRequestParams, requestParamBinder } from '../features/webui/client/requestParams';
import {
  classifyWorkerInterruption,
  workerRecoveryStatusMessageId,
} from '../features/interruptSettleGuard';
import { connectionRetryDelay } from './connectionRetry';
import { createRequestIdGenerator } from './requestId';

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
  permissionAnswer: boolean;
}

const DEFAULT_CONNECT_TIMEOUT_MS = 15000;
const MAX_RECOVERY_ATTEMPTS = 3;
const MIN_RECOVERY_RETRY_MS = 1000;

const MAX_RECOVERY_RETRY_MS = 30_000;

/** 暂停期间暂存、恢复后回放的流式事件 */
export const PAUSABLE_STREAM_EVENTS = new Set([
  'chat.delta', 'chat.final', 'chat.media', 'chat.file',
  'chat.tool_call', 'chat.tool_result', 'chat.tool_update',
  'chat.reasoning',
  'todo.updated', 'context.compressed', 'context.usage',
  'chat.subtask_update', 'chat.subagent_activity', 'chat.ptc_activity', 'chat.usage_summary',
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
  constructor() {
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
  private startupStartedAt: number | null = null;
  private ws: WebSocket | null = null;
  private state: WebConnectionState = 'idle';
  private handlers = new Map<string, Set<EventHandler>>();
  private stateHandlers = new Set<StateHandler>();
  private pending = new Map<string, PendingRequest>();
  private reconnectTimer: number | null = null;
  private reconnectAttempts = 0;
  private manualClose = false;
  private connectPromise: Promise<void> | null = null;
  private lastConnectOptions: WebConnectOptions = {};
  private readonly nextRequestId = createRequestIdGenerator();
  private readonly sessionEventGate = createSessionEventGate((event) => {
    this.dispatchEventNow(event);
  });

  // Subscriptions survive reconnects. Frames and their handlers belong to one socket.
  private frameLifetime?: AbortController;
  readonly onSessionFrame = this.sessionEventGate.onSessionFrame;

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
    if (this.ws?.readyState === WebSocket.OPEN) {
      return;
    }
    if (this.connectPromise) {
      return this.connectPromise;
    }

    const owner = resolveUserId() || '';
    if (owner !== this.resumeOwner) this.runtimeResume.clear();
    this.resumeOwner = owner;
    this.manualClose = false;
    this.updateState(this.reconnectAttempts > 0 ? 'reconnecting' : 'connecting');

    const url = this.buildWsUrl(options);
    if (this.startupStartedAt === null) this.startupStartedAt = performance.now();

    this.connectPromise = new Promise<void>((resolve, reject) => {
      const ws = new WebSocket(url);
      this.ws = ws;
      this.frameLifetime = new AbortController();
      // 连接尝试只允许结算一次：open / error / close 三者存在竞态（某些失败形态只有
      // close 没有 error），若 onclose 不结算 connectPromise，ensureReady 的调用方会
      // 永久挂起且不触发任何超时——表现为上传/请求“无成功也无失败”的静默卡死。
      let settled = false;
      const settleOpen = () => {
        if (settled) return;
        settled = true;
        resolve();
      };
      const rejectClosedConnection = () => {
        if (settled) return;
        settled = true;
        reject(this.createWebError(i18n.t('network.connectionClosed'), 'WS_CLOSED', undefined, false));
      };

      ws.onopen = () => {
        if (this.ws !== ws) {
          rejectClosedConnection();
          return;
        }
        logDevWsTraffic({
          direction: 'lifecycle',
          data: { event: 'open' },
        });
        this.reconnectAttempts = 0;
        this.updateState('ready');
        this.connectPromise = null;
        settleOpen();
        if (this.connectedOnce) void this.resumeExecutions();
        this.connectedOnce = true;
      };

      ws.onmessage = (event) => {
        if (this.ws !== ws) return;
        this.handleIncoming(event.data);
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
        if (this.state !== 'ready' && !settled) {
          settled = true;
          reject(error);
        }
      };

      ws.onclose = (closeEvent) => {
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
        this.rejectAllPending(
          this.createWebError(
            i18n.t('network.connectionClosedWithCode', { code: closeEvent.code }),
            'WS_DISCONNECTED',
            undefined,
            true,
          ),
        );
        // 本 socket 的连接尝试尚未结算时（close 先于 open/error 的失败形态），
        // 必须在这里结算 connectPromise，避免调用方永久挂起。
        rejectClosedConnection();
        if (this.manualClose || closeEvent.code === 1000) {
          this.updateState('closed');
          return;
        }
        this.scheduleReconnect();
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
    await this.disconnect(reason);
    await this.connect(options);
  }

  disconnect(reason = 'User disconnect'): Promise<void> {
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
    const bindParams = requestParamBinder(method);
    await this.ensureReady();
    await this.waitForClientContext();

    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      throw this.createWebError(i18n.t('network.connectionUnavailable'), 'WS_NOT_READY', undefined, true);
    }

    const id = this.generateRequestId();
    const timeoutMs = options.timeoutMs ?? getDefaultRequestTimeoutMs();
    const message: WsRequest = browserClientCapabilities.bindWebSocket({
      type: 'req',
      id,
      method,
      params: withSwarmChatSurface(method, withExpertUiLanguage(method, params)),
      ...(options.isStream ? { is_stream: true } : {}),
    });

    // Extension management requests change the declarations themselves; aborting them as
    // the change lands would report a false failure for a completed operation.
    const control = method === 'webui.dispatch' || method.startsWith('extensions.v2.');

    if (!control && browserClientCapabilities.isChanging()) {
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
        permissionAnswer: method === 'chat.send' && params?.source === 'permission_interrupt' && isEnterprise(),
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
        if (method === 'history.get' || method === 'session.get_metadata' || method === 'chat.interrupt') {
          console.info('[WebClient] request.sent', JSON.stringify({
            session_id: params?.session_id, request_id: id, method,
            cursor: params?.cursor, has_resume: Boolean(params?.runtime_resume),
            target_request_id: params?.target_request_id, target_team_id: params?.target_team_id,
            intent: params?.intent,
          }));
        }
        this.ws!.send(JSON.stringify({ ...message, params: bindParams(message.params) }));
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
    options: { isStream?: boolean; onRequestId?: (requestId: string) => void } = {},
  ): Promise<void> {
    const bindParams = requestParamBinder(method);
    await this.ensureReady();
    await this.waitForClientContext();

    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      throw this.createWebError(i18n.t('network.connectionUnavailable'), 'WS_NOT_READY', undefined, true);
    }

    const message: WsRequest = browserClientCapabilities.bindWebSocket({
      type: 'req',
      id: this.generateRequestId(),
      method,
      params: withSwarmChatSurface(method, params) ?? {},
      ...(options.isStream ? { is_stream: true } : {}),
    });

    if (browserClientCapabilities.isChanging()) {
      throw this.createWebError(i18n.t('network.requestAborted'), 'CONTEXT_CHANGED', message.id, false);
    }

    logDevWsTraffic({
      direction: 'outgoing',
      messageType: 'req',
      data: message,
    });
    options.onRequestId?.(message.id);
    this.ws.send(JSON.stringify({ ...message, params: bindParams(message.params) }));
  }

  private async ensureReady(): Promise<void> {
    if (this.ws?.readyState === WebSocket.OPEN && this.state === 'ready') {
      return;
    }
    let timer: number | undefined;
    const connecting = this.connect(this.lastConnectOptions);
    const connectingWs = this.ws;
    try {
      await Promise.race([
        connecting,
        new Promise<void>((_, reject) => {
          timer = window.setTimeout(() => {
            if (this.ws === connectingWs) {
              this.ws = null;
              this.connectPromise = null;
              if (connectingWs && connectingWs.readyState !== WebSocket.CLOSED) {
                connectingWs.close(4000, 'connect timeout');
              }
              this.updateState('closed');
            }
            reject(
              this.createWebError(
                i18n.t('network.requestTimeout'),
                'WS_CONNECT_TIMEOUT',
                undefined,
                true,
              ),
            );
          }, DEFAULT_CONNECT_TIMEOUT_MS);
        }),
      ]);
    } finally {
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
    }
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

  private handleIncoming(rawData: string): void {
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

    if (!message.event.startsWith('connection.') && !message.event.startsWith('webui.')
      && message.event !== 'client.operation' && message.event !== 'client.declarations'
      && browserClientCapabilities.isUnavailable()) return;

    if (!this.runtimeResume.observe(message)) return;
    this.resolveRuntimeAcceptedPending(message);
    this.sessionEventGate.dispatch(message, this.frameLifetime?.signal);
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
    const turnRevision = useChatStore.getState().getRuntime(sessionId)?.turnRevision ?? 0;
    const settlementEpoch = useChatStore.getState().getRuntime(sessionId)?.interruptSettledEpoch ?? null;
    const isCurrent = () =>
      this.ws === socket && this.resumeOwner === owner && this.state === 'ready' &&
      (useChatStore.getState().getRuntime(sessionId)?.turnRevision ?? 0) === turnRevision;
    const shouldRetry = () =>
      isCurrent() && useChatStore.getState().getRuntime(sessionId)?.foregroundIsProcessing;
    const retry = (serverPending = false) => {
      if (!isCurrent() || (!serverPending && !shouldRetry())) return;
      const delay = retryDelayMs === 0 ? MIN_RECOVERY_RETRY_MS : Math.min(retryDelayMs * 2, MAX_RECOVERY_RETRY_MS);
      const timer = window.setTimeout(() => {
        this.resumeRetryTimers.delete(sessionId);
        if (!isCurrent() || (!serverPending && !shouldRetry())) return;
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
        console.info('[WebClient] recovery.snapshot', JSON.stringify({
          session_id: sessionId, turn_revision: turnRevision,
          worker_instance: runtime.worker_instance, is_processing: runtime.is_processing,
          recovery_pending: runtime.recovery_pending, history_required: runtime.history_required,
          local_processing: useChatStore.getState().getRuntime(sessionId)?.foregroundIsProcessing,
          attempt, after: query.runtime_resume.after,
        }));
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
          retry(true);
          return metadata;
        }
        const localRuntime = useChatStore.getState().getRuntime(sessionId);
        const dispatches = Array.isArray(runtime.dispatches) ? runtime.dispatches : [];
        // A worker-instance mismatch invalidates the resume cursor and requires
        // a history reload, but an idle session was not interrupted and an
        // auto-recovering or already-recovered Team must not ask the user to
        // re-submit the whole task.
        const interruptionOutcome = classifyWorkerInterruption(
          runtime.interrupted === true,
          runtime.is_processing === true,
          localRuntime?.foregroundIsProcessing === true,
          runtime.team_recovery,
        );
        if (interruptionOutcome === 'interrupted') {
          this.dispatchEvent({
            type: 'event',
            event: 'chat.error',
            payload: {
              session_id: query.session_id,
              code: 'WORKER_EXECUTION_INTERRUPTED',
              message_id: workerRecoveryStatusMessageId(query.session_id),
              error: i18n.t('network.workerExecutionInterrupted'),
              recoverable: false,
            },
          });
        } else if (interruptionOutcome === 'checking') {
          this.dispatchEvent({
            type: 'event',
            event: 'chat.notice',
            payload: {
              session_id: query.session_id,
              notice_type: 'worker_recovery',
              message_id: workerRecoveryStatusMessageId(query.session_id),
              recovery_status: 'checking',
              content: i18n.t('network.workerRecoveryChecking'),
            },
          });
        } else if (interruptionOutcome === 'recovered') {
          this.dispatchEvent({
            type: 'event',
            event: 'chat.notice',
            payload: {
              session_id: query.session_id,
              notice_type: 'worker_recovery',
              message_id: workerRecoveryStatusMessageId(query.session_id),
              recovery_status: 'recovered',
              content: i18n.t('network.workerRecoveryContinued'),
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
        if (runtime.history_required === true) {
          console.info('[WebClient] history.refresh_requested', JSON.stringify({
            session_id: sessionId, turn_revision: turnRevision,
            reason: 'replay_expired_or_worker_changed',
            worker_instance: runtime.worker_instance,
          }));
          this.dispatchEvent({
            type: 'event',
            event: 'runtime.history_required',
            payload: { session_id: sessionId },
          });
        }
        if (interruptionOutcome === 'checking') {
          retry(true);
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

    pending.reject(
      this.createWebError(
        message.error ?? i18n.t('network.requestFailed'),
        message.code,
        message.id,
        this.isRetriableCode(message.code),
        message.payload,
      ),
    );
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
    if (!pending) return;
    // A manual answer can be refused before the RPC response. It has no mandatory runtime ACK.
    const expired = pending.permissionAnswer && message.payload.code === 'permission_card_expired';
    const refused = message.event === 'chat.error' && (pending.awaitUserAnswerResult || expired);
    if (!pending.awaitRuntimeAccepted && !refused) {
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

    const delay = connectionRetryDelay(
      this.reconnectAttempts,
      this.buildWsUrl(this.lastConnectOptions),
      this.connectedOnce,
      performance.now() - (this.startupStartedAt ?? performance.now()),
    );

    this.reconnectTimer = window.setTimeout(() => {
      // onclose schedules further attempts; automatic callers do not await them.
      void this.connect(this.lastConnectOptions).catch(() => {});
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
    if (state !== 'ready') {
      this.frameLifetime?.abort();
      this.frameLifetime = undefined;
    }
    // 重连成功后若始终收不到声明，由宿主在超时后整页刷新，避免导航请求永久被
    // CLIENT_DECLARATIONS_REQUIRED 拦截；断开期间不启动该计时。
    if (state === 'ready') browserClientCapabilities.armDeclarationTimeout();
    else browserClientCapabilities.clearDeclarationTimeout();
    if (state === 'closed' || state === 'reconnecting') {
      clearRequestParams();
      browserClientCapabilities.suspendConnection();
    }
    this.stateHandlers.forEach((handler) => {
      handler(state);
    });
  }

  private buildWsUrl(options: WebConnectOptions): string {
    const wsBase = getWsBase();
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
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
    return this.nextRequestId();
  }

  private createWebError(
    message: string,
    code?: string,
    requestId?: string,
    retriable = false,
    payload?: unknown,
  ): WebError {
    const error = new Error(message) as WebError;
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

// Page bindings follow the Gateway context even when this page never opens a WebSocket.
browserClientCapabilities.subscribe(({ phase }) => {
  if (phase === 'changing') clearRequestParams();
});

export const webClient =
  getWebTransport() === 'http' ? new WebHttpClient() : new WebClient();

export async function webRequest<T = unknown>(
  method: string,
  params?: Record<string, unknown>,
  options?: WebRequestOptions,
): Promise<T> {
  return webClient.request<T>(method, params, options);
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
 * get/pause/clear/extend 走非流式一次性响应（interface.py 的 process_message()）。
 * 使用默认超时——这里超时
 * 是真的有问题，不是误判。见 cjh/goal/Goal持续目标Web前端对接.md §4。
 * clear 成功后 goal 应视为已清空，不用 cleared_goal 兜底出一个"已清除的目标"。
 */
export async function requestGoalAction(
  params: { sessionId: string; mode?: string } &
    ({ action: 'get' | 'pause' | 'clear' } | { action: 'extend'; extension: GoalExtension }),
): Promise<GoalRecord | null> {
  const { sessionId, action, mode } = params;
  const payload = await webRequest<GoalCommandResponsePayload>('command.goal', {
    session_id: sessionId,
    action,
    mode: mode ?? 'agent',
    ...(params.action === 'extend'
      ? {
          goal_id: params.extension.goalId,
          expected_revision: params.extension.expectedRevision,
          additional_attempts: params.extension.additionalAttempts,
        }
      : {}),
  }, action === 'extend' ? { timeoutMs: 65_000 } : undefined);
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
  await webClient.sendFireAndForget(
    'command.goal',
    {
      session_id: sessionId,
      action,
      mode: mode ?? 'agent',
      ...(action === 'set' ? { objective, overwrite_confirmed: true } : {}),
      ...outgoingModel,
    },
    { isStream: true, onRequestId },
  );
}

// Expose webClient to window for debugging in development
if (import.meta.env.DEV) {
  (window as any).webClient = webClient;
}

export type { WsEvent, WebMessage };
