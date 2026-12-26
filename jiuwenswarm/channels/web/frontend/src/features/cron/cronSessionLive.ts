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
 * The enterprise foreground uses the regular session live connection.
 * Background watches stop when the run settles.
 *
 * 重要：live_bus 会回放近一段帧。后台已订过再点进会话、或 effect 重建订阅时，
 * 若不去重就会把同一份终稿画两遍。用跨订阅的 live_seq + 终稿正文去重挡住。
 * 终态帧（processing=false / error）不受 live_seq 拦截：漏掉一次就再也停不下
 * 「任务执行 Xs」。但已见过的终态帧只用于收尾，不再重复注入——chat.error
 * 重复上屏会多出一条错误气泡。
 *
 * 前台停订只能认「第一次见到的终态」：回放旧终态若也 abort，同一会话紧接着的
 * 新 run 会彻底收不到帧。后台仍可用回放终态确认收尾。下一趟定时任务是新
 * 会话号，由 App 的 sessionId / lastRunSessionId 变化订新的 /live；不要靠
 * isProcessing 闪灯重建，中间段 chat.final 会误拆还在说的连接。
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
import { getGatewayHttpBase, getWebTransport } from '../../utils/env';
import { classifyCronLiveEvent, isCronLiveSettledEvent } from './cronLiveEvent';
import { isCronExecutionSession } from './cronProcessingGuard';

export { isCronExecutionSession } from './cronProcessingGuard';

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
  onSettled?: () => void;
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
  let receivedSequence = false;

  const run = async () => {
    while (!stopped) {
      try {
        const resuming = receivedSequence;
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
            if (!event) continue;
            const decision = classifyCronLiveEvent(sessionId, event, resuming);
            if (decision === 'ignored') continue;
            if (typeof event.payload.live_seq === 'number') receivedSequence = true;
            if (decision === 'forward') webClient.injectEvent(event);
            if (stopOnSettled && (decision === 'forward' || stopOnReplaySettle)
              && isCronLiveSettledEvent(event.event, event.payload)) {
              settled = true;
            }
          }
          if (settled) {
            stopped = true;
            controller.abort();
            opts.onSettled?.();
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

/** Watch last-run sessions outside the enterprise foreground connection. */
export function watchCronExecutionSessions(
  sessionIds: string[],
  foregroundSessionId?: string,
  foregroundHasCronMetadata = false,
): () => void {
  const unique = [...new Set(sessionIds.map((id) => String(id || '').trim()).filter(Boolean))];
  if (getWebTransport() !== 'http') return () => undefined;
  // WebHttpClient already owns the active enterprise session, including
  // reconnect, permission recovery and readiness for team follow-ups.
  const background = unique.filter((id) => !isEnterprise() || id !== foregroundSessionId);
  const pending = background.filter(
    (id) => id !== foregroundSessionId || foregroundHasCronMetadata || isCronExecutionSession(id),
  );
  const active = new Map<string, () => void>();
  let disposed = false;
  const startNext = () => {
    const id = pending.shift();
    if (!id || disposed) return;
    active.set(
      id,
      watchCronExecutionSession(id, {
        onSettled: () => {
          active.delete(id);
          startNext();
        },
        stopOnSettled: true,
        // 前台：仅新鲜终态停订；后台：回放终态也可停。
        stopOnReplaySettle: id !== foregroundSessionId,
        // 后台会话来自 lastRun / active_session_id，已是 cron 执行会话（未必 cron_ 前缀）
        hasCronMetadata: id === foregroundSessionId ? foregroundHasCronMetadata : true,
      }),
    );
  };
  const maxConcurrentRuns = 2;
  for (let slot = 0; slot < maxConcurrentRuns; slot++) startNext();
  return () => {
    disposed = true;
    for (const stop of active.values()) stop();
  };
}
