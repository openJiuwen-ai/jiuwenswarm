import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { navigatorRailLayout } from './conversationNavigatorLayout';
import { setActiveConversationQuery } from '../../features/chatTimeline/conversationQueries';

export interface ConversationNavigatorFlyoutProps {
  title: string;
  /** 这些提问所属的会话；当前提问按会话记录，并通过宿主事件告诉页内插件。 */
  sessionId: string;
  /** 当前会话的提问，按时间顺序；`key` 是时间线行标识。 */
  queries: readonly { readonly key: string; readonly text: string }[];
  /** 把时间线定位到某个提问。 */
  onReveal: (key: string) => void;
  /** 页内插件提交的提问列表，悬停时展开。 */
  content: ReactNode;
}

const SCROLL_ROOT = '[data-timeline-scroll-root]';
const TIMELINE_ROW = '[data-testid="chat-panel-timeline-row"]';
const USER_BUBBLE = '[data-testid="chat-panel-message-bubble"][data-variant="user"]';

/** 当前阅读位置对应的提问：时间线里最后一个顶部位于视口上沿以下约 40% 高度内的用户提问行。 */
function readActiveKey(shell: HTMLElement, keys: ReadonlySet<string>): string | null {
  const root = shell.querySelector<HTMLElement>(SCROLL_ROOT);
  if (!root) return null;
  const threshold = root.getBoundingClientRect().top + root.clientHeight * 0.4;
  let active: string | null = null;
  for (const row of root.querySelectorAll<HTMLElement>(TIMELINE_ROW)) {
    const key = row.dataset.variant ?? '';
    if (keys.has(key) && row.querySelector(USER_BUBBLE) && row.getBoundingClientRect().top <= threshold) active = key;
  }
  return active;
}

/**
 * 「对话定位」刻度导航：会话里有提问时自动浮在对话区域右侧中部，不占用对话宽度。
 * 收起时是一列刻度（每个提问一个，当前阅读位置的刻度最长，悬停的次之），点击刻度直接定位；
 * 鼠标悬停或键盘聚焦时从刻度处展开提问列表，列表每一行右端的横线与刻度对齐，像是从刻度里长出来；
 * 移开后收回刻度。
 */
export function ConversationNavigatorFlyout({ title, sessionId, queries, onReveal, content }: ConversationNavigatorFlyoutProps) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const layout = navigatorRailLayout(queries.length);
  const queryKeys = useMemo(() => new Set(queries.map((query) => query.key)), [queries]);

  // 跟随时间线的滚动位置高亮当前提问的刻度，并记录当前提问。
  useEffect(() => {
    const shell = rootRef.current?.closest<HTMLElement>('.chat-panel-shell');
    if (!shell) return undefined;
    const keys = queryKeys;
    let frame = 0;
    const update = () => {
      frame = 0;
      const key = readActiveKey(shell, keys);
      setActiveKey(key);
      // 页内插件据此加长列表里当前提问的横线。
      setActiveConversationQuery(sessionId, key);
    };
    const schedule = () => {
      if (!frame) frame = window.requestAnimationFrame(update);
    };
    const root = shell.querySelector<HTMLElement>(SCROLL_ROOT);
    root?.addEventListener('scroll', schedule, { passive: true });
    schedule();
    return () => {
      root?.removeEventListener('scroll', schedule);
      if (frame) window.cancelAnimationFrame(frame);
    };
  }, [queryKeys, sessionId]);

  return (
    <div
      ref={rootRef}
      className="chat-conversation-navigator"
      role="navigation"
      aria-label={title}
      data-testid="chat-conversation-navigator"
    >
      <div
        className="chat-conversation-navigator__rail"
        style={{ height: layout.height }}
        data-testid="chat-conversation-navigator-rail"
      >
        {queries.map((query, index) => (
          <button
            key={query.key}
            type="button"
            className="chat-conversation-navigator__tick"
            style={{ top: layout.tops[index] }}
            data-active={query.key === activeKey ? 'true' : undefined}
            aria-label={query.text || title}
            title={query.text}
            data-testid="chat-conversation-navigator-tick"
            onClick={() => onReveal(query.key)}
          />
        ))}
      </div>
      <div className="chat-conversation-navigator__panel" data-testid="chat-conversation-navigator-panel">
        {content}
      </div>
    </div>
  );
}
