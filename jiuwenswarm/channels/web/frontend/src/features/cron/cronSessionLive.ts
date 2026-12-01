/**
 * 企业版「立即执行」会话页的结果监听。
 *
 * 个人版靠长连接收结果；企业版是普通 HTTP，没有这条长连接。
 * 这里盯着 Gateway 的 /sessions/{id}/live，把过程写进当前会话。
 * 加载历史不代表执行已结束，后续直播帧继续交给现有聊天处理；
 * 历史（或已完成的回复）已经覆盖的回放帧不再重复上屏。
 *
 * 切走页面时不能停订：后台继续盯 lastRunSessionId，直到整趟结束，
 * 否则侧边栏会一直转圈，蓝点也标不上。
 * 整趟结束后要停订，人还在看这个会话也一样。结果已经画在页面上，
 * 接着聊天、点允许之后的续写都不走这条连接。空挂着会让 Redis 订阅干等，
 * 超过读超时就被记成故障。
 *
 * 重要：live_bus 会回放近一段帧。后台已订过再点进会话、或 effect 重建订阅时，
 * 若不去重就会把同一份终稿画两遍。用跨订阅的 live_seq + 终稿正文去重挡住。
 * 终态帧（processing=false / error）不受 live_seq 拦截：漏掉一次就再也停不下
 * 「任务执行 Xs」。但已见过的终态帧只用于收尾，不再重复注入——chat.error
 * 重复上屏会多出一条错误气泡。
 *
 * 前台停订只能认「第一次见到的终态」：回放旧终态若也 abort，同一会话紧接着的
 * 新 run 会彻底收不到帧。后台仍可用回放终态确认收尾。停订后若会话再次进入
 * processing，由 App 重建订阅。
 */
import { isEnterprise } from '../../edition';
import { consumeSseBuffer, sseFrameToWsEvent } from '../../services/webHttpClient';
import {
  getManagerAccessToken,
  hasManagerSessionCredentials,
  managerAuthenticatedFetch,
} from '../../auth/manager/authSession';
import { buildRuntimeIdentityHeaders } from '../../services/runtimeScope';
import { webClient } from '../../services/webClient';
import { useChatStore } from '../../stores/chatStore';
import { useCronStore } from '../../stores/cronStore';
import { normalizeFinalContent } from '../../utils/finalContent';
import { getGatewayHttpBase, getWebTransport } from '../../utils/env';
import { isCronExecutionSession } from './cronProcessingGuard';

export { isCronExecutionSession, shouldKeepLocalCronProcessing } from './cronProcessingGuard';

/** 执行过程里要画到会话页上的帧。和网关放进直播的那一组一致。 */
const CRON_LIVE_EVENTS = new Set([
  'chat.reasoning',
  'chat.delta',
  'chat.tool_call',
  'chat.tool_update',
  'chat.tool_result',
  'chat.processing_status',
  'chat.ask_user_question',
  'chat.usage_summary',
  'chat.file',
  'chat.media',
  'chat.final',
  'chat.error',
  'cron.run.updated',
]);

/** 跨 watch 实例保留：同一浏览器页里换订阅也不会把回放帧再画一遍。 */
const seenLiveSeqBySession = new Map<string, Set<number>>();

function rememberLiveSeq(sessionId: string, sequence: number): boolean {
  // true = 新帧，应画；false = 已见过，跳过
  let bucket = seenLiveSeqBySession.get(sessionId);
  if (!bucket) {
    bucket = new Set<number>();
    seenLiveSeqBySession.set(sessionId, bucket);
  }
  if (bucket.has(sequence)) return false;
  bucket.add(sequence);
  if (bucket.size > 4096) {
    const first = bucket.values().next().value;
    if (typeof first === 'number') bucket.delete(first);
  }
  return true;
}

/** 历史（或已完成的回复）已覆盖回放时，这些帧仍然要画：提问卡片、错误、执行状态更新；
 * 发文件可能比历史落库更早到 live，也要接着画。 */
const CRON_LIVE_KEEP_AFTER_HISTORY = new Set([
  'chat.ask_user_question',
  'chat.error',
  'cron.run.updated',
  'chat.file',
  'chat.media',
]);

function finalContentAlreadyShown(sessionId: string, payload: Record<string, unknown>): boolean {
  const content = String(payload.content || '').trim();
  if (!content) return false;
  const runtime = useChatStore.getState().getRuntime(sessionId);
  if (!runtime?.messages?.length) return false;
  return runtime.messages.some(
    (message) => message.role === 'assistant' && String(message.content || '').trim() === content,
  );
}

function authenticatedFetch(input: RequestInfo | URL, init: RequestInit): Promise<Response> {
  if (isEnterprise() && hasManagerSessionCredentials()) {
    const headers = new Headers(init.headers);
    const authorization = headers.get('Authorization');
    const accessToken = getManagerAccessToken();
    if (authorization && authorization !== (accessToken ? `Bearer ${accessToken}` : null)) {
      return fetch(input, init);
    }
    return managerAuthenticatedFetch(input, init);
  }
  return fetch(input, init);
}

/** Receive online run hints even when no execution session is open. */
export function watchCronRunUpdates(onDisconnect: () => void): () => void {
  if (getWebTransport() !== 'http') return () => undefined;
  const controller = new AbortController();
  const run = async () => {
    while (!controller.signal.aborted) {
      try {
        const response = await authenticatedFetch(`${getGatewayHttpBase()}/cron/runs/live`, {
          method: 'GET', cache: 'no-store', signal: controller.signal,
          headers: { ...buildRuntimeIdentityHeaders('cron-runs-live', {}), Accept: 'text/event-stream' },
        });
        if (!response.ok || !response.body) throw new Error('cron notification subscription failed');
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        try {
          while (!controller.signal.aborted) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const consumed = consumeSseBuffer(buffer);
            buffer = consumed.rest;
            for (const frame of consumed.frames) {
              const event = sseFrameToWsEvent(frame);
              if (event?.event === 'cron.run.updated') webClient.injectEvent(event);
            }
          }
        } finally {
          await reader.cancel().catch(() => undefined);
        }
      } catch {
        if (controller.signal.aborted) return;
      }
      if (controller.signal.aborted) return;
      onDisconnect();
      await new Promise((resolve) => window.setTimeout(resolve, 2000));
    }
  };
  void run();
  return () => controller.abort();
}

function lookupJobIdForSession(sessionId: string): string {
  const map = useCronStore.getState().lastRunSessionId;
  for (const [jobId, sid] of Object.entries(map)) {
    if (sid === sessionId) return jobId;
  }
  return '';
}

/**
 * 只在「整趟收尾」帧上补 job_id（processing=false / error）。
 * 不要补到中间段 chat.final 上——企业版一段回复结束也会发 final，
 * 补上 job_id 会被误标成未读蓝点，而会话其实还在跑。
 */
function ensureCronMetaOnSettle(
  sessionId: string,
  eventName: string,
  payload: Record<string, unknown>,
): void {
  const isSettle =
    eventName === 'chat.error' ||
    (eventName === 'chat.processing_status' && payload.is_processing === false);
  if (!isSettle) return;
  const existing = payload.cron;
  if (
    existing &&
    typeof existing === 'object' &&
    typeof (existing as { job_id?: unknown }).job_id === 'string' &&
    String((existing as { job_id: string }).job_id).trim()
  ) {
    return;
  }
  const jobId = lookupJobIdForSession(sessionId);
  if (!jobId) return;
  const base =
    existing && typeof existing === 'object'
      ? { ...(existing as Record<string, unknown>) }
      : {};
  payload.cron = {
    ...base,
    job_id: jobId,
    exec_session_id: sessionId,
    is_placeholder: false,
  };
}

function isCronLiveSettledEvent(eventName: string, payload: Record<string, unknown>): boolean {
  if (eventName === 'chat.error') return true;
  return eventName === 'chat.processing_status' && payload.is_processing === false;
}

export type WatchCronExecutionOptions = {
  /**
   * 收到 processing=false / error 后停订。
   * 人还在页上也要停：空挂着没有新内容，只会把 Redis 订阅留到读超时。
   * 任务还在跑、连接中途断了，循环仍会重连。
   */
  stopOnSettled?: boolean;
  /**
   * 已见过的终态回放是否也触发停订。
   * 后台默认 true（确认收尾即可关）；前台必须 false，否则旧终态回放会误杀新 run。
   */
  stopOnReplaySettle?: boolean;
  /** develop：统一会话未必是 cron_ 前缀，靠 cron_id 元数据放行。 */
  hasCronMetadata?: boolean;
};

/**
 * 企业版 HTTP 下，盯住定时任务执行会话。
 * 思考、逐字正文、工具调用和终稿都交给现有的聊天处理去画。
 * 历史只抑制已覆盖的首次回放；新输出、提问和执行结束状态继续转发。
 * 其它传输、其它会话直接返回空的停止函数。
 */
export function watchCronExecutionSession(
  sessionId: string,
  options?: WatchCronExecutionOptions | boolean,
): () => void {
  // 兼容旧调用：第二参传布尔 = hasCronMetadata（见 cronRunNotifications.test.mjs）
  const opts: WatchCronExecutionOptions =
    typeof options === 'boolean' ? { hasCronMetadata: options } : (options || {});
  const hasCronMetadata = Boolean(opts.hasCronMetadata);
  if (getWebTransport() !== 'http' || (!hasCronMetadata && !isCronExecutionSession(sessionId))) {
    return () => undefined;
  }
  const stopOnSettled = Boolean(opts.stopOnSettled);
  // 未显式传入时保持旧行为（后台/单测：回放终态也可收尾停订）。
  const stopOnReplaySettle = opts.stopOnReplaySettle !== false;
  const controller = new AbortController();
  let stopped = false;
  const seenSequences = new Set<number>();
  let lastLiveSequence = 0;

  const run = async () => {
    while (!stopped) {
      try {
        const resuming = seenSequences.size > 0;
        const liveUrl = `${getGatewayHttpBase()}/sessions/${encodeURIComponent(sessionId)}/live`;
        const response = await authenticatedFetch(liveUrl, {
          method: 'GET',
          headers: {
            ...buildRuntimeIdentityHeaders(`cron-live-${sessionId}`, { session_id: sessionId }),
            Accept: 'text/event-stream',
          },
          cache: 'no-store',
          signal: controller.signal,
        });
        if (stopped) return;
        if (!response.ok || !response.body) {
          throw new Error(`cron live watch failed (${response.status})`);
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (!stopped) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const consumed = consumeSseBuffer(buffer);
          buffer = consumed.rest;
          let settled = false;
          for (const frame of consumed.frames) {
            const event = sseFrameToWsEvent(frame);
            if (!event || (
              !CRON_LIVE_EVENTS.has(event.event) && !event.event.startsWith('team.') && !event.event.startsWith('workflow.')
            )) continue;
            const cron = event.payload.cron;
            const isPlaceholder = Boolean(
              cron && typeof cron === 'object' && (cron as { is_placeholder?: boolean }).is_placeholder,
            );
            if (isPlaceholder) continue;
            const settleEvent = isCronLiveSettledEvent(event.event, event.payload);
            const sequence = event.payload.live_seq;
            if (typeof sequence === 'number' && Number.isSafeInteger(sequence) && sequence > 0) {
              // 模块级去重：订阅重建 / 点进会话时回放不会把同一帧再画一遍。
              // 终态帧不能因为「已见过」被整帧丢掉，否则新的订阅者再也停不下
              // 「任务执行 Xs」；但也不要再次上屏：重复注入 chat.error 会多出错误气泡。
              const fresh = rememberLiveSeq(sessionId, sequence);
              if (!fresh && !settleEvent) continue;
              if (sequence > lastLiveSequence) lastLiveSequence = sequence;
              seenSequences.add(sequence);
              if (!fresh) {
                // 已见终态：后台可借回放确认收尾；前台只跳过上屏，不停订。
                if (stopOnSettled && stopOnReplaySettle && settleEvent) settled = true;
                continue;
              }
            }
            const runtime = useChatStore.getState().getRuntime(sessionId);
            // A restored timeline already contains the initial backlog. New
            // frames and unseen reconnect frames must still reach the renderer.
            const replayingInitialBacklog = event.payload.live_replay === true
              && Boolean(runtime?.historyPagerMeta) && !resuming;
            // Only frames that identify themselves with the completed reply's
            // request (or output phase) are treated as duplicates; untagged
            // frames are new output and must pass.
            const requestKey = event.payload.request_id || event.payload.output_phase_id || "";
            const hasCompletedReply = Boolean(requestKey) && Boolean(runtime?.historyPagerMeta)
              && Boolean(runtime?.messages.some((message) =>
                message.role === 'assistant' && !message.isStreaming && !message.toolCall && !message.toolResult
                && Boolean(message.content.trim())
                && (event.payload.request_id
                  ? message.outputOrder?.requestId === event.payload.request_id
                  : message.outputPhaseId === event.payload.output_phase_id),
              ));
            if (replayingInitialBacklog || hasCompletedReply) {
              if (event.event === 'chat.final' && replayingInitialBacklog) {
                const content = normalizeFinalContent(event.payload).trim();
                if (content && runtime?.messages.some(message =>
                  message.role === 'assistant' && message.content.trim() === content,
                )) continue;
              } else if (event.event === 'chat.processing_status') {
                if (event.payload.is_processing !== false) continue;
              } else if (!CRON_LIVE_KEEP_AFTER_HISTORY.has(event.event)) {
                continue;
              }
            }
            // 后台已画过终稿后，再点进会话触发回放：正文已在 messages 里就跳过
            if (event.event === 'chat.final' && finalContentAlreadyShown(sessionId, event.payload)) {
              continue;
            }
            if (!event.payload.session_id) {
              event.payload.session_id = sessionId;
            }
            ensureCronMetaOnSettle(sessionId, event.event, event.payload);
            webClient.injectEvent(event);
            if (stopOnSettled && settleEvent) {
              settled = true;
            }
          }
          if (settled) {
            stopped = true;
            controller.abort();
            return;
          }
        }
      } catch {
        if (stopped || controller.signal.aborted) return;
      }
      if (stopped) return;
      await new Promise((resolve) => {
        window.setTimeout(resolve, 2000);
      });
    }
  };

  void run();
  return () => {
    stopped = true;
    controller.abort();
  };
}

/**
 * 同时盯多个 cron 执行会话：当前打开的 + 立即执行记下的后台会话。
 * 整趟结束后都停订，包括人正在看的那个；前台不认旧终态回放为停订条件。
 * 任务进行中断线仍会重连。
 */
export function watchCronExecutionSessions(
  sessionIds: string[],
  foregroundSessionId?: string,
  foregroundHasCronMetadata = false,
): () => void {
  const unique = [...new Set(sessionIds.map((id) => String(id || '').trim()).filter(Boolean))];
  const stoppers = unique.map((id) =>
    watchCronExecutionSession(id, {
      stopOnSettled: true,
      // 前台：仅新鲜终态停订；后台：回放终态也可停。
      stopOnReplaySettle: id !== foregroundSessionId,
      // 后台会话来自 lastRun / active_session_id，已是 cron 执行会话（未必 cron_ 前缀）
      hasCronMetadata:
        id === foregroundSessionId ? foregroundHasCronMetadata : true,
    }),
  );
  return () => {
    for (const stop of stoppers) stop();
  };
}
