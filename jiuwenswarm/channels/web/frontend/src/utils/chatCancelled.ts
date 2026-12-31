/**
 * `chat.cancelled` 的终态复位。
 *
 * 后端在流式对话被显式停止/停机取消时补发一帧 `chat.cancelled`，之后不再有
 * delta。这里把「待渲染增量 / pause 缓冲 / 处理中 / 思考中 / 中断执行标记 /
 * 流式光标 / team-leader 气泡 / activeRequestId」一次性收掉，保证“停止 = 立即
 * 静止”，且不写消息、不置错误态。正常停止仍由 `chat.interrupt_result` 收尾，
 * 本函数是兜底：中断结果被请求过滤丢弃或未路由到本 tab 时同样能收口。
 *
 * 独立成纯函数是为了能脱离 React 单测复位顺序与幂等性。
 */

export interface ChatCancelledStore {
  setPaused(sessionId: string, paused: boolean): void;
  setProcessing(sessionId: string, processing: boolean): void;
  setThinking(sessionId: string, thinking: boolean): void;
  markInterruptedExecutions(sessionId: string): void;
  stopStreaming(sessionId: string): void;
}

export interface ChatCancelledDeps {
  flushPendingStreamDelta(sessionId: string): void;
  clearPauseBuffer(): void;
  store: ChatCancelledStore;
  closeActiveTeamLeaderMessages(sessionId: string): void;
  clearActiveRequestId(): void;
}

/**
 * 应用一次取消复位；对同一 session 重复调用是幂等的（所有状态都收敛到 false）。
 */
export function applyChatCancelled(deps: ChatCancelledDeps, sessionId: string): void {
  deps.flushPendingStreamDelta(sessionId);
  deps.clearPauseBuffer();
  deps.store.setPaused(sessionId, false);
  deps.store.setProcessing(sessionId, false);
  deps.store.setThinking(sessionId, false);
  deps.store.markInterruptedExecutions(sessionId);
  deps.store.stopStreaming(sessionId);
  deps.closeActiveTeamLeaderMessages(sessionId);
  deps.clearActiveRequestId();
}
