import { create } from 'zustand';
import { webRequest } from '../services/webClient';
import { useChatStore } from './chatStore';
import { useCronStore } from './cronStore';
import { clearSessionUnreadDots } from '../features/notifications/unreadDots';

export interface NotificationItem {
  nid: string;
  /** 自增行 id：展开更多的翻页游标。 */
  id?: number | null;
  user_id: string;
  source: string; // cron_run | session_turn
  result: string; // completed | aborted | failed | awaiting_approval
  title: string;
  session_id: string;
  request_id?: string | null;
  run_id?: string | null;
  job_id?: string | null;
  job_name?: string | null;
  /** 产物条数：明细在运行历史（cron_run）侧查询。 */
  artifact_count?: number | null;
  read_at?: string | null;
  created_at: string;
}

const SYNC_INTERVAL_MS = 30_000;

interface NotificationState {
  items: NotificationItem[];
  unreadCount: number;
  /** 后端不支持通知接口（旧网关）时为 false，前端隐藏铃铛。 */
  available: boolean;
  loading: boolean;
  /** 30s 轮询（与 cron 同步同一节奏）。 */
  poll: () => Promise<void>;
  markRead: (ids: string[]) => Promise<void>;
  markAllRead: () => Promise<void>;
  /** 删除通知（单条列表或一键清空）。 */
  remove: (ids: string[]) => Promise<void>;
  removeAll: () => Promise<void>;
  /** 前台会话的完成通知自动标已读（等价于蓝点的"点进会话即清除"）。 */
  autoReadActiveSession: () => Promise<void>;
  /** 展开更多：游标取后续页（不足一页即无更多）。 */
  hasMore: boolean;
  loadMore: () => Promise<void>;
}

export const useNotificationStore = create<NotificationState>((set, get) => {
  const applyItems = (items: NotificationItem[], unreadCount: number, pageLimit: number) => {
    // 轮询整体替换会把已展开的后续页冲掉——已展开（比首页多）时按
    // nid 合并去重：新首页在前，旧尾部（更老）追加在后。
    const existing = get().items;
    let merged = items;
    if (existing.length > items.length) {
      const seen = new Set(items.map((item) => item.nid));
      merged = [...items, ...existing.filter((item) => !seen.has(item.nid))];
    }
    set({ items: merged, unreadCount, available: true, hasMore: items.length >= pageLimit });
    // 前台正打开的会话，其完成通知即刻视为已读。
    void get().autoReadActiveSession();
  };

  /** 通知被删除/已读时，同步清除对应会话在侧栏的未读蓝点。 */
  const clearUnreadDotsFor = (items: NotificationItem[]) => {
    const sessionIds = items
      .filter((item) => item.source === 'session_turn')
      .map((item) => String(item.session_id || '').trim())
      .filter(Boolean);
    clearSessionUnreadDots(sessionIds);
    const cron = useCronStore.getState();
    for (const item of items) {
      if (item.source === 'cron_run' && item.job_id) {
        cron.clearCronJobUnread(item.job_id);
      }
    }
  };

  return {
    items: [],
    unreadCount: 0,
    available: true,
    loading: false,
    hasMore: false,

    poll: async () => {
      if (get().loading) return;
      set({ loading: true });
      try {
        // 不带 since 过滤：列表本身即最新 N 条（关页期间的事件已在其中），
        // 而 unread_count 统计全量未读——过滤会造成"铃铛显示 3 条未读但列
        // 表只看到 1 条"的错位，旧未读通知在面板里不可见也无法标已读。
        const payload = await webRequest<{ items?: NotificationItem[]; unread_count?: number }>(
          'notification.list',
          { limit: 20 },
        );
        applyItems(
          Array.isArray(payload?.items) ? payload.items : [],
          typeof payload?.unread_count === 'number' ? payload.unread_count : 0,
          20,
        );
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        // 旧网关无此接口（HTTP 404 / WS 方法不存在）：隐藏铃铛，不报错刷屏。
        // 优先读 WebError.code（结构化契约），文案正则兜底。
        const code = String((err as { code?: unknown } | null | undefined)?.code ?? '');
        if (/404|NOT_FOUND|METHOD_NOT_FOUND|not available/i.test(`${code} ${message}`)) {
          set({ available: false, loading: false });
          return;
        }
        // 其余错误静默（30s 后重试）。
      } finally {
        set({ loading: false });
      }
    },

    markRead: async (ids: string[]) => {
      const targets = ids.map((x) => String(x || '').trim()).filter(Boolean);
      if (targets.length === 0) return;
      const affected = get().items.filter((item) => targets.includes(item.nid));
      try {
        await webRequest('notification.read', { ids: targets });
      } catch {
        /* best-effort */
      }
      clearUnreadDotsFor(affected);
      set((state) => {
        const now = new Date().toISOString();
        const idSet = new Set(targets);
        let unread = 0;
        const items = state.items.map((item) => {
          if (idSet.has(item.nid) && !item.read_at) {
            unread += 1;
            return { ...item, read_at: now };
          }
          return item;
        });
        return { items, unreadCount: Math.max(0, state.unreadCount - unread) };
      });
    },

    markAllRead: async () => {
      try {
        await webRequest('notification.read', { all: true });
      } catch {
        /* best-effort */
      }
      clearUnreadDotsFor(get().items);
      const now = new Date().toISOString();
      set((state) => ({
        items: state.items.map((item) => (item.read_at ? item : { ...item, read_at: now })),
        unreadCount: 0,
      }));
    },

    remove: async (ids: string[]) => {
      const targets = ids.map((x) => String(x || '').trim()).filter(Boolean);
      if (targets.length === 0) return;
      const affected = get().items.filter((item) => targets.includes(item.nid));
      try {
        await webRequest('notification.delete', { ids: targets });
      } catch {
        /* best-effort */
      }
      clearUnreadDotsFor(affected);
      // 角标用乐观递减而不是按截断列表重算：列表只存最新 20 条，
      // 重算会把窗口外的未读丢掉导致角标跳变。
      const removedUnread = affected.filter((item) => !item.read_at).length;
      set((state) => {
        const idSet = new Set(targets);
        const items = state.items.filter((item) => !idSet.has(item.nid));
        return { items, unreadCount: Math.max(0, state.unreadCount - removedUnread) };
      });
    },

    removeAll: async () => {
      const affected = get().items;
      try {
        await webRequest('notification.delete', { all: true });
      } catch {
        /* best-effort */
      }
      clearUnreadDotsFor(affected);
      set({ items: [], unreadCount: 0 });
    },

    loadMore: async () => {
      const state = get();
      if (state.loading || !state.hasMore) return;
      const last = state.items[state.items.length - 1];
      const beforeId = Number(last?.id ?? 0);
      if (!beforeId) return;
      set({ loading: true });
      try {
        const payload = await webRequest<{ items?: NotificationItem[] }>(
          'notification.list',
          { limit: 20, before_id: beforeId },
        );
        const fetched = Array.isArray(payload?.items) ? payload.items : [];
        const seen = new Set(get().items.map((item) => item.nid));
        const fresh = fetched.filter((item) => !seen.has(item.nid));
        // 不足一页即到底；unread_count 已在首页口径，不随翻页覆盖。
        set((current) => ({
          items: [...current.items, ...fresh],
          hasMore: fetched.length >= 20,
        }));
      } catch {
        /* best-effort：失败保持现状，按钮仍在可重试 */
      } finally {
        set({ loading: false });
      }
    },

    autoReadActiveSession: async () => {
      const activeSessionId = String(useChatStore.getState().activeSessionId || '').trim();
      if (!activeSessionId) return;
      const targets = get()
        .items.filter((item) => !item.read_at && item.session_id === activeSessionId)
        .map((item) => item.nid);
      if (targets.length === 0) return;
      await get().markRead(targets);
    },
  };
});

export const NOTIFICATION_SYNC_INTERVAL_MS = SYNC_INTERVAL_MS;

let refreshTimer: ReturnType<typeof setTimeout> | undefined;

/**
 * 会话/定时任务完成事件到达时调用：去抖合并一次轮询，让未读角标与侧栏
 * 蓝点同步出现。常规轮询 30s 一拍，事件触发补上两拍之间的窗口期；
 * 通知写入与事件到达同刻发生（网关在同一流上落库），800ms 去抖足够覆盖。
 */
export function scheduleNotificationRefresh(): void {
  if (refreshTimer !== undefined) return;
  refreshTimer = setTimeout(() => {
    refreshTimer = undefined;
    void useNotificationStore.getState().poll();
  }, 800);
}
