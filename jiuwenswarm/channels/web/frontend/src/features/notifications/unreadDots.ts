/**
 * 会话未读蓝点与通知的同步清理。
 *
 * 通知被删除或标记已读时，对应会话在侧栏的未读蓝点一并清除：
 * - cron 来源 → cronStore.clearCronJobUnread(job_id)；
 * - 会话来源 → 侧栏的未读集合是组件本地态（localStorage 持久化），
 *   这里直接改 localStorage 并派发事件，侧栏监听后重读。
 */

export const SESSION_UNREAD_KEY = 'jiuwenswarm_session_unread';
export const SESSION_UNREAD_CHANGED_EVENT = 'jiuwenswarm:session-unread-changed';

function loadUnreadSet(): Set<string> {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(SESSION_UNREAD_KEY) || '[]');
    if (!Array.isArray(value)) return new Set();
    return new Set(value.filter((id): id is string => typeof id === 'string'));
  } catch {
    return new Set();
  }
}

/** 清除指定会话的未读蓝点（通知删除/已读时调用）。 */
export function clearSessionUnreadDots(sessionIds: string[]): void {
  const targets = sessionIds.map((x) => String(x || '').trim()).filter(Boolean);
  if (targets.length === 0) return;
  try {
    const current = loadUnreadSet();
    let changed = false;
    for (const id of targets) {
      if (current.delete(id)) changed = true;
    }
    if (changed) {
      localStorage.setItem(SESSION_UNREAD_KEY, JSON.stringify([...current]));
      window.dispatchEvent(new CustomEvent(SESSION_UNREAD_CHANGED_EVENT));
    }
  } catch {
    /* localStorage 不可用时静默：侧栏下次挂载会重读 */
  }
}
