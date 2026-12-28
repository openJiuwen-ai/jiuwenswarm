import type { Message, WsEvent } from '../../types';
import { isRestoredOutputReplay, readOutputOrder } from '../sessionOutput';
import { extractTeamLeaderRawContent, isTeamLeaderSegmentId, teamLeaderSegmentMessageId } from '../teamLeaderMessages';
import { useChatStore } from '../../stores/chatStore';
import { useCronStore } from '../../stores/cronStore';
import { normalizeFinalContent } from '../../utils/finalContent';
import { parseTimestampToMs } from '../../utils/timestamp';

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
  if (!isCronLiveSettledEvent(eventName, payload)) return;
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

export function isCronLiveSettledEvent(eventName: string, payload: Record<string, unknown>): boolean {
  if (eventName === 'chat.error') return true;
  return eventName === 'chat.processing_status' && payload.is_processing === false;
}

/** The history cursor is a byte offset. Only output identities are comparable across the two streams. */
function hasSavedOutput(messages: Message[], name: string, payload: Record<string, unknown>): boolean {
  if (isRestoredOutputReplay(messages, payload)) return true;
  const order = readOutputOrder(payload);
  const segmentId = teamLeaderSegmentMessageId(payload);
  const at = parseTimestampToMs(payload.timestamp);
  const content = name === 'chat.final' ? normalizeFinalContent(payload).trim() : String(payload.content ?? '');
  const requestId = order?.requestId ?? payload.request_id;
  return messages.some((message) => {
    if (message.isStreaming) return false;
    const leader = message.role === 'system' && message.id.startsWith('team-leader-');
    if (!leader && message.role !== 'assistant') return false;
    if (order && message.outputOrder) {
      return message.outputOrder.requestId === order.requestId && message.outputOrder.sequence >= order.sequence;
    }
    if (segmentId && isTeamLeaderSegmentId(message.id) && message.id !== segmentId) return false;
    if (message.outputOrder && requestId && message.outputOrder.requestId !== requestId) return false;
    if (message.outputPhaseId && payload.output_phase_id && message.outputPhaseId !== payload.output_phase_id) return false;
    if (message.outputReplayUntil !== undefined && at > message.outputReplayUntil) return false;
    // Legacy history may have no output identifiers. Compare only against saved text.
    const saved = leader ? extractTeamLeaderRawContent(message.content) : message.content;
    return Boolean(content && (name === 'chat.delta' ? saved.includes(content) : saved.trim() === content));
  });
}

/** History restore paints the saved answer, then releases held live frames.
 * Classify replay only after that restore finishes, otherwise the same final is drawn twice.
 * A scheduled history load may start slightly later; give it 1500ms. An in-flight restore
 * can take longer than that, so keep waiting until it ends, capped by the restore timeout. */
const CRON_HISTORY_WAIT_MS = 1500;
const CRON_HISTORY_RESTORE_WAIT_MS = 30_000;

export function waitForCronHistory(sessionId: string, signal: AbortSignal): Promise<void> {
  const runtime = () => useChatStore.getState().getRuntime(sessionId);
  if (signal.aborted || (runtime()?.historyPagerMeta && !runtime()?.isLoadingHistory)) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    let sawLoading = Boolean(runtime()?.isLoadingHistory);
    const started = Date.now();
    const finish = () => {
      clearTimeout(timer);
      unsubscribe();
      signal.removeEventListener('abort', finish);
      resolve();
    };
    const ready = () => {
      const current = runtime();
      if (current?.isLoadingHistory) {
        sawLoading = true;
        return false;
      }
      return Boolean(current?.historyPagerMeta) || sawLoading;
    };
    const tick = () => {
      if (signal.aborted || ready()) {
        finish();
        return;
      }
      const budget = sawLoading ? CRON_HISTORY_RESTORE_WAIT_MS : CRON_HISTORY_WAIT_MS;
      if (Date.now() - started >= budget) {
        finish();
        return;
      }
      timer = setTimeout(tick, 50);
    };
    let timer = setTimeout(tick, 50);
    const unsubscribe = useChatStore.subscribe(() => {
      if (ready()) finish();
    });
    signal.addEventListener('abort', finish, { once: true });
  });
}

/** Only an already delivered terminal can settle a second subscription without dispatch. */
export function classifyCronLiveEvent(
  sessionId: string,
  event: WsEvent,
  resuming: boolean,
): 'forward' | 'duplicate' | 'ignored' {
  const { event: name, payload } = event;
  if (!CRON_LIVE_EVENTS.has(name) && !name.startsWith('team.') && !name.startsWith('workflow.')) return 'ignored';
  const cron = payload.cron;
  if (cron && typeof cron === 'object' && (cron as { is_placeholder?: boolean }).is_placeholder) return 'ignored';
  const sequence = payload.live_seq;
  if (typeof sequence === 'number' && Number.isSafeInteger(sequence) && sequence > 0) {
    if (!rememberLiveSeq(sessionId, sequence)) return 'duplicate';
  }

  const runtime = useChatStore.getState().getRuntime(sessionId);
  const initialReplay = payload.live_replay === true && !resuming && Boolean(runtime?.historyPagerMeta);
  if (name === 'chat.final' || (initialReplay && name === 'chat.delta')) {
    if (hasSavedOutput(runtime?.messages ?? [], name, payload)) return 'ignored';
  } else if (initialReplay && !isCronLiveSettledEvent(name, payload) && !CRON_LIVE_KEEP_AFTER_HISTORY.has(name)) {
    return 'ignored';
  }
  if (!payload.session_id) payload.session_id = sessionId;
  ensureCronMetaOnSettle(sessionId, name, payload);
  return 'forward';
}
