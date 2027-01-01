/**
 * HTTP/SSE 任务流生命周期判定（无 i18n / fetch 依赖，便于单测）。
 */
import { isEnterprise } from '../edition';
import type { WsEvent } from '../types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

/** STEER 注入已有 execution：正文仍走父 SSE，本请求只做短回执。 */
export function isSteerSessionInputParams(
  params?: Record<string, unknown> | null
): boolean {
  if (!params) {
    return false;
  }
  const raw = params.input_mode ?? params.runtime_mode;
  return String(raw ?? '').trim().toLowerCase() === 'steer';
}

/** STEER 短回执终态：本 SSE 只做 ACK，正文仍在父流。 */
export function isSteerReceiptSseTerminal(event: WsEvent): boolean {
  return (
    event.event === 'runtime.accepted' &&
    isRecord(event.payload) &&
    event.payload.input_boundary === 'stream'
  );
}

/** 出站队列溢出只结束这条回复连接，不代表会话已经空闲。 */
export function isSseOutboundOverflow(event: WsEvent): boolean {
  return (
    event.event === 'chat.error' &&
    isRecord(event.payload) &&
    event.payload.code === 'SSE_OUTBOUND_OVERFLOW'
  );
}

export function isChatSseTerminal(event: WsEvent): boolean {
  // STEER 短回执：runtime.accepted(input_boundary=stream) 后本 SSE 不再承载正文，
  // 必须结束泵流，否则会一直等 processing_status(false)（Gateway 对 STEER 不发）。
  if (isSteerReceiptSseTerminal(event)) {
    return true;
  }
  if (isSseOutboundOverflow(event)) {
    return true;
  }
  // 仅企业版使用任务级 SSE 生命周期：chat.final 只是回复段结束，
  // 必须继续读到 processing_status(false)，避免工具状态停在 pending。
  // 个人版保持原有 chat.final 即结束的协议，避免改变个人版行为。
  if (!isEnterprise()) {
    return event.event === 'chat.final' || event.event === 'chat.error';
  }
  if (
    event.event !== 'chat.processing_status' ||
    !isRecord(event.payload) ||
    event.payload.is_processing !== false
  ) {
    return false;
  }
  // idle 只关灯。回复连接留到没有 idle 的结束帧，或流本身结束。
  return event.payload.idle !== true;
}

/** 仍在接收的回复流在连接额度里的登记项。 */
export interface ReplyStreamSlot {
  sessionId: string;
  /** 服务端已就本流开始回应。还没接收的流一旦中止会被当成发送失败，不能让位。 */
  accepted?: boolean;
}

/**
 * HTTP/1.1 下浏览器对同一域名只给 6 条并发连接。企业版团队回合的回复连接会开到回合
 * 结束，不在前台看的会话也各占一条，加上 /live 之后普通请求就没有连接可用。
 * 后台回复流超过 limit 时，从最早接收的那条起挑出需要让位的请求 id。
 * streams 的迭代顺序必须是发送顺序。
 */
export function selectReplyStreamsToYield<T extends ReplyStreamSlot>(
  streams: ReadonlyMap<string, T>,
  keepSessionIds: ReadonlySet<string>,
  limit: number,
): string[] {
  const background: string[] = [];
  streams.forEach((slot, requestId) => {
    if (slot.accepted === true && slot.sessionId && !keepSessionIds.has(slot.sessionId)) {
      background.push(requestId);
    }
  });
  return background.slice(0, Math.max(0, background.length - limit));
}
