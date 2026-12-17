import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { AlarmClock, Bell, MessageSquare, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import clsx from 'clsx';
import { useNotificationStore, type NotificationItem } from '../../stores/notificationStore';
import { isEnterprise } from '../../edition';
import { useCronStore } from '../../stores/cronStore';
import { requestOpenSession } from '../../features/notifications/sessionNav';

const SOURCE_ICONS: Record<string, typeof Bell> = {
  cron_run: AlarmClock,
  session_turn: MessageSquare,
};

function isToday(iso: string): boolean {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return false;
  const now = new Date();
  return (
    parsed.getFullYear() === now.getFullYear() &&
    parsed.getMonth() === now.getMonth() &&
    parsed.getDate() === now.getDate()
  );
}

function relativeTime(iso: string, t: (key: string, opts?: Record<string, unknown>) => string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return '';
  const diffMs = Date.now() - parsed.getTime();
  const minutes = Math.floor(diffMs / 60000);
  if (minutes < 1) return t('notification.justNow');
  if (minutes < 60) return t('notification.minutesAgo', { count: minutes });
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return t('notification.hoursAgo', { count: hours });
  const days = Math.floor(hours / 24);
  return t('notification.daysAgo', { count: days });
}

function resultClass(result: string): string {
  if (result === 'completed') return 'text-accent';
  if (result === 'failed' || result === 'awaiting_approval') return 'text-warn';
  return 'text-text-muted';
}

export function NotificationBell() {
  const { t } = useTranslation();
  const items = useNotificationStore((s) => s.items);
  const unreadCount = useNotificationStore((s) => s.unreadCount);
  const available = useNotificationStore((s) => s.available);
  const markRead = useNotificationStore((s) => s.markRead);
  const markAllRead = useNotificationStore((s) => s.markAllRead);
  const hasMore = useNotificationStore((s) => s.hasMore);
  const loadMore = useNotificationStore((s) => s.loadMore);
  const poll = useNotificationStore((s) => s.poll);
  const loading = useNotificationStore((s) => s.loading);
  const remove = useNotificationStore((s) => s.remove);
  const removeAll = useNotificationStore((s) => s.removeAll);
  // 还有 N 条：角标全量未读减已展示未读（均为未读口径；读多未少不示数）。
  const remainingUnread = Math.max(
    0,
    unreadCount - items.filter((item) => !item.read_at).length,
  );
  const [open, setOpen] = useState(false);
  const [panelPos, setPanelPos] = useState<{ left: number; top: number } | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);

  // 面板渲染在 body 层（portal），外点关闭须同时豁免触发按钮与面板自身。
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node;
      if (rootRef.current?.contains(target)) return;
      if (panelRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => document.removeEventListener('pointerdown', onPointerDown);
  }, [open]);

  // role="dialog" 面板支持 Escape 关闭（WAI-ARIA dialog 模式要求，
  // 纯键盘用户不依赖外点）。
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      setOpen(false);
      (rootRef.current?.querySelector('button') as HTMLButtonElement | null)?.focus();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [open]);

  const groups = useMemo(() => {
    const today: NotificationItem[] = [];
    const earlier: NotificationItem[] = [];
    for (const item of items) {
      (isToday(String(item.created_at || '')) ? today : earlier).push(item);
    }
    return { today, earlier };
  }, [items]);

  // 通知存储是企业版专属（user_notification 表 + PG PersistentStore）；
  // 个人版不渲染铃铛，避免空壳入口。
  if (!isEnterprise()) return null;
  if (!available) return null;

  const openPanel = (next: boolean) => {
    if (next) {
      // 面板渲染到 body 层（侧栏 overflow:hidden 会裁剪面板），按触发按钮位置定位。
      const rect = rootRef.current?.getBoundingClientRect();
      if (rect) {
        setPanelPos({ left: Math.max(8, rect.left), top: rect.bottom + 8 });
      }
      // 打开面板立即拉一次：常规轮询 30s 一拍，点开瞬间不该等下一拍。
      void poll();
    }
    setOpen(next);
  };

  const handleItemClick = (item: NotificationItem) => {
    if (!item.read_at) {
      void markRead([item.nid]);
    }
    const sessionId = String(item.session_id || '').trim();
    if (!sessionId) {
      openPanel(false);
      return;
    }
    // 跳转到历史会话并让侧栏选中：走统一的 OPEN_SESSION 事件（恢复历史 +
    // 置当前）。定时任务来源额外展开侧栏对应任务组并刷新该项目的 cron
    // 会话列表，让选中态立刻可见；cron 会话的侧栏行在组里，须带
    // cronJobId 标记让跳转方不往普通会话列表里插占位行。
    if (item.source === 'cron_run' && item.job_id) {
      const cron = useCronStore.getState();
      const groupKey = `cron-${item.job_id}`;
      if (!cron.isCronGroupExpanded(groupKey)) {
        cron.toggleCronGroup(groupKey);
      }
      const projectId = cron.jobs.find((job) => job.id === item.job_id)?.project_id;
      if (projectId) {
        void cron.loadCronSessions(projectId, String(item.job_id));
      }
    }
    requestOpenSession({ sessionId });
    openPanel(false);
  };

  const renderItem = (item: NotificationItem) => {
    const SourceIcon = SOURCE_ICONS[item.source] ?? Bell;
    const artifactCount = item.artifact_count ?? 0;
    return (
      <div key={item.nid} className="group/item relative">
        <button
          type="button"
          onClick={() => handleItemClick(item)}
          className={clsx(
            'flex w-full items-start gap-2.5 rounded-md px-3 py-2.5 text-left transition-colors',
            item.read_at ? 'opacity-60 hover:bg-bg-hover' : 'hover:bg-bg-hover',
          )}
          data-testid={`notification-item-${item.nid}`}
        >
          <SourceIcon size={15} className="mt-0.5 shrink-0 text-text-muted" />
          <span className="min-w-0 flex-1">
            <span className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate text-sm text-text" title={item.title}>
                {item.title}
              </span>
            </span>
            <span className="mt-0.5 flex items-center gap-2 text-xs text-text-muted">
              <span className={resultClass(item.result)}>●</span>
              <span>{relativeTime(String(item.created_at || ''), t)}</span>
              {artifactCount > 0 && (
                <span>
                  {t('notification.artifactCount', { count: artifactCount })}
                </span>
              )}
            </span>
          </span>
        </button>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            void remove([item.nid]);
          }}
          className="absolute right-1.5 top-1.5 rounded p-1 text-text-muted hover:bg-bg-hover hover:text-text opacity-100 transition-opacity md:opacity-0 md:group-hover/item:opacity-100 md:focus-visible:opacity-100"
          title={t('notification.delete')}
          aria-label={t('notification.delete')}
        >
          <X size={13} />
        </button>
      </div>
    );
  };

  const badgeText = unreadCount > 99 ? '99+' : String(unreadCount);

  return (
    <div className="relative" ref={rootRef}>
      <button
        type="button"
        className="notification-bell-trigger"
        onClick={() => openPanel(!open)}
        title={t('notification.title')}
        aria-label={t('notification.title')}
        data-testid="notification-bell"
      >
        <span className="relative inline-flex">
          <Bell size={16} strokeWidth={2} />
          {unreadCount > 0 && (
            <span
              className="notification-bell-badge absolute -right-2 -top-1.5 inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] font-bold"
              data-testid="notification-badge"
            >
              {badgeText}
            </span>
          )}
        </span>
      </button>
      {open && panelPos &&
        createPortal(
          <div
            ref={panelRef}
            className="notification-bell-panel fixed z-50 w-80 rounded-lg border border-border bg-card shadow-xl"
            style={{ left: panelPos.left, top: panelPos.top }}
            role="dialog"
            aria-label={t('notification.title')}
          >
            <div className="flex items-center justify-between border-b border-border px-3 py-2.5">
              <span className="text-sm font-semibold text-text-strong">{t('notification.title')}</span>
              <div className="flex items-center gap-3">
                {unreadCount > 0 && (
                  <button
                    type="button"
                    onClick={() => void markAllRead()}
                    className="text-xs text-cron-action-link hover:opacity-80"
                  >
                    {t('notification.markAllRead')}
                  </button>
                )}
                {items.length > 0 && (
                  <button
                    type="button"
                    onClick={() => void removeAll()}
                    className="text-xs text-text-muted hover:text-text"
                    title={t('notification.clearAll')}
                  >
                    {t('notification.clearAll')}
                  </button>
                )}
              </div>
            </div>
            <div className="max-h-[60vh] overflow-y-auto py-1.5">
              {groups.today.length > 0 && (
                <>
                  <p className="px-3 pb-1 pt-1.5 text-xs font-medium text-text-muted">{t('notification.today')}</p>
                  {groups.today.map(renderItem)}
                </>
              )}
              {groups.earlier.length > 0 && (
                <>
                  <p className="px-3 pb-1 pt-2 text-xs font-medium text-text-muted">{t('notification.earlier')}</p>
                  {groups.earlier.map(renderItem)}
                </>
              )}
              {items.length === 0 && (
                <p className="px-3 py-6 text-center text-sm text-text-muted">{t('notification.empty')}</p>
              )}
              {hasMore && items.length > 0 && (
                <button
                  type="button"
                  onClick={() => void loadMore()}
                  disabled={loading}
                  className="w-full border-t border-border-default px-3 py-2.5 text-center text-sm text-text-muted transition-colors hover:bg-bg-hover hover:text-text-primary disabled:cursor-default disabled:opacity-60"
                  data-testid="notification-list-load-more"
                >
                  {remainingUnread > 0
                    ? t('notification.more', { count: remainingUnread })
                    : t('notification.loadMore')}
                </button>
              )}
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}
