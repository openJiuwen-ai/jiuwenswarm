export const OPEN_SESSION_EVENT = 'jiuwen:open-session';

export type OpenSessionDetail = {
  sessionId: string;
  title?: string;
  /** 通用跳转（通知铃铛等）：标题原样使用，不追加「长程」前缀。 */
  plainTitle?: boolean;
  /** 跳转目标属于定时任务会话组：侧栏行在 cron 组里，不进普通会话列表。 */
  cronJobId?: string;
  kickQuery?: string;
  taskId?: string;
  stageId?: string;
};

export function requestOpenSession(detail: OpenSessionDetail): void {
  window.dispatchEvent(new CustomEvent<OpenSessionDetail>(OPEN_SESSION_EVENT, { detail }));
}
