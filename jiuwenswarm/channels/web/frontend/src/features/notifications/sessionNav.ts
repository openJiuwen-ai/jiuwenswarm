/**
 * 通知跳转通道：铃铛点击跳到对应会话。
 *
 * 铃铛不直接依赖 App 的会话恢复入口（避免循环依赖与层级耦合），
 * 派发 window 事件由 App 统一监听后走会话恢复（恢复历史 + 置当前）。
 */

export const OPEN_SESSION_EVENT = 'jiuwen:open-session';

export type OpenSessionDetail = {
  sessionId: string;
  title?: string;
  /** 通用跳转（通知铃铛等）：标题原样使用，不追加模式前缀。 */
  plainTitle?: boolean;
  /** 跳转目标属于定时任务会话组：侧栏行在 cron 组里，不进普通会话列表。 */
  cronJobId?: string;
};

export function requestOpenSession(detail: OpenSessionDetail): void {
  window.dispatchEvent(new CustomEvent<OpenSessionDetail>(OPEN_SESSION_EVENT, { detail }));
}
