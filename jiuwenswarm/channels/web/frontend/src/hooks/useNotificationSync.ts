import { useEffect } from 'react';

import { NOTIFICATION_SYNC_INTERVAL_MS, useNotificationStore } from '../stores/notificationStore';
import { useChatStore } from '../stores/chatStore';

/**
 * 通知铃铛的 30s 轮询（与 cron 运行态同步同一节奏）：
 * 页面可见时拉取，切后台暂停，回前台立即补一次。
 * 页面刚打开的首次拉取带 since（localStorage 记录的上次拉取时间），
 * 补齐关页期间错过的事件。
 */
export function useNotificationSync(enabled: boolean): void {
  const poll = useNotificationStore((s) => s.poll);
  const activeSessionId = useChatStore((s) => s.activeSessionId);

  useEffect(() => {
    if (!enabled) {
      return;
    }

    let intervalId: number | undefined;

    const tick = () => {
      if (document.visibilityState !== 'visible') {
        return;
      }
      void poll();
    };

    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        tick();
      }
    };

    tick();
    intervalId = window.setInterval(tick, NOTIFICATION_SYNC_INTERVAL_MS);
    document.addEventListener('visibilitychange', onVisibilityChange);

    return () => {
      if (intervalId !== undefined) {
        window.clearInterval(intervalId);
      }
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [enabled, poll]);

  // 从会话列表切到某会话时立即拉一次：poll 内会把该会话的未读通知
  // 自动标已读（等价蓝点"点进会话即清除"），不等下一拍 30s。
  useEffect(() => {
    if (!enabled || !activeSessionId) return;
    void poll();
  }, [enabled, activeSessionId, poll]);
}
