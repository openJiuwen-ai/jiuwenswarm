/**
 * 对话定位：按会话登记待定位请求，等待该会话的时间线消费。
 *
 * 纯逻辑模块：不读取 store、不执行滚动。宿主先登记请求，再发布历史批次；时间线在目标行
 * 出现在已发布内容中时滚动到该行，并通过 `settleTimelineReveal` 清除请求。
 */
export interface TimelineRevealRequest {
  readonly sessionId: string;
  /** 目标行的时间线行 key。 */
  readonly key: string;
  /** 自增编号，供消费方区分同一会话的前后两个请求。 */
  readonly nonce: number;
}

/** 待定位请求只保留最近访问的会话，与视口缓存的上限一致。 */
const MAX_PENDING_SESSIONS = 20;

const pending = new Map<string, TimelineRevealRequest>();
const listenersBySession = new Map<string, Set<() => void>>();
let nonceCounter = 0;

/** 登记待定位请求并同步通知该会话的订阅者；同一会话只保留最新一条。 */
export function requestTimelineReveal(sessionId: string, key: string): TimelineRevealRequest {
  const request: TimelineRevealRequest = { sessionId, key, nonce: ++nonceCounter };
  pending.delete(sessionId);
  pending.set(sessionId, request);
  while (pending.size > MAX_PENDING_SESSIONS) {
    const oldest = pending.keys().next().value;
    if (oldest === undefined) break;
    pending.delete(oldest);
  }
  listenersBySession.get(sessionId)?.forEach((listener) => listener());
  return request;
}

export function getPendingTimelineReveal(sessionId: string): TimelineRevealRequest | null {
  return pending.get(sessionId) ?? null;
}

/** 清除已被时间线消费的请求；`nonce` 与当前请求不一致时不清除。 */
export function settleTimelineReveal(sessionId: string, nonce: number): void {
  if (pending.get(sessionId)?.nonce !== nonce) return;
  pending.delete(sessionId);
  listenersBySession.get(sessionId)?.forEach((listener) => listener());
}

/** 会话永久删除时丢弃其未消费的请求。 */
export function clearTimelineReveal(sessionId: string): void {
  if (!pending.delete(sessionId)) return;
  listenersBySession.get(sessionId)?.forEach((listener) => listener());
}

/** 订阅某会话待定位请求的变化；登记与清除都在同一调用栈内同步通知。 */
export function subscribeTimelineReveal(sessionId: string, listener: () => void): () => void {
  let listeners = listenersBySession.get(sessionId);
  if (!listeners) {
    listeners = new Set();
    listenersBySession.set(sessionId, listeners);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (!listeners.size) listenersBySession.delete(sessionId);
  };
}
