import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import clsx from 'clsx';
import { yieldBrowserTask } from '../../utils/yieldBrowserTask';
import { LoaderCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Message, ToolExecution } from '../../types';
import { ContentAfterSlotHost, MessageItem } from './MessageItem';
import { ToolGroupDisplay } from './ToolGroupDisplay';
import { useNow, formatDurationPrecise } from './chatTimelineClock';
import { useAppearancePart, useBrandImage } from '../../features/webui/react/appearanceBrand';
import { TeamLeaderAvatar, TimelineAvatar, type ReplyState } from '../TeamMemberAvatar';
import WaitingStatusIcon from '../../assets/work-mode/status-waiting.svg?react';
import FrameTimeIcon from '../../assets/work-mode/frame-time.svg?react';
import { AgentAvatar } from '../AgentAvatar';
import { parseConversationKey, useChatStore, useSessionStore } from '../../stores';
import { WebUIHost } from '../../features/webui/react/WebUIHost';
import { useOrganizationConversationKey } from '../../features/teamOrganization/conversation';
import { useConversationLeaderIdentity } from '../../features/teamOrganization/leaderIdentity';
import type { AgentGroupIdentity } from '../../features/agentManagement';
import { resolveTeamLeaderDisplayName, type TeamLeaderIdentity } from '../../features/teamLeaderIdentity';
import { resolveTeamGroupDisplayName } from '../../features/teamGroupIdentity';
import type { ReasoningSegment } from '../../stores/chatStore';
import { filterPublishedHistoryBatch } from '../../features/historyPagination';
import { projectTimelineItems, type TimelineDisplayItem } from '../../features/chatTimeline/projectTimelineItems';
import {
  getSessionTimelineViewport,
  saveSessionScrollTop,
  saveSessionTimelineViewport,
  type TimelineViewportState,
} from '../../features/chatTimeline/sessionViewportCache';
import { VirtualTimeline } from './VirtualTimeline';
import { TimelineRowStateProvider, useTimelineRowState } from './timelineRowState';
import { EMPTY_APPLICATION_TASKS, useApplicationTaskStore } from '../../applicationPlugins/taskProgressStore';
import { taskTimelineClock, type TaskTimelineClock } from '../../applicationPlugins/taskTimelineClock';
import {
  buildTimelineItems,
  buildRenderItems,
  buildTurnWorkMeta,
  buildTurnFoldAnchorKeys,
  buildLiveCompletedStreaks,
  buildStreakInputSignature,
  isSettlingForStreak,
  streakMapFingerprint,
  formatStreakSummaryLabel,
  completedWorkDurationMs,
  turnElapsedRangeMs,
  REASONING_COLLAPSE_DELAY_MS,
  STREAK_FOLD_TRANSITION_DELAY_MS,
  type LiveWorkStreak,
  type TurnWorkMeta,
} from '../../features/chatTimeline/buildTurnTimeline';

const EMPTY_EXPANSIONS: Record<string, boolean> = {};
const EMPTY_REASONING: ReasoningSegment[] = [];

interface MessageListProps {
  messages: Message[];
  renderAfterMessage?: (message: Message) => ReactNode;
  canLoadOlderHistory?: boolean;
  onLoadOlderHistory?: () => void | Promise<void>;
  teamLeaderIdentityOverride?: TeamLeaderIdentity | null;
  teamGroupIdentityOverride?: AgentGroupIdentity | null;
  onForkFromMessage?: (message: Message) => Promise<void>;
  revealRequest?: { readonly key: string; readonly nonce: number } | null;
  highlightKey?: string | null;
  onRevealSettled?: (key: string, nonce: number) => void;
  /** The designer dock is narrow; render in normal flow so expanding content reflows. */
  virtualized?: boolean;
  /** Render long user messages verbatim without collapse toggle (static/readonly views). */
  disableCollapse?: boolean;
}

interface ChatTimelineListProps {
  messages: Message[];
  /** Render a caller-owned work block through the personal timeline projection. */
  workItems?: TimelineRenderItems;
  executions?: ToolExecution[];
  reasoningSegments?: ReasoningSegment[];
  /**
   * 历史文件/分享图等静态时间线：强制按「已完成」折叠，
   * 不依赖当前会话的 isProcessing / store 思考段。
   */
  staticTimeline?: boolean;
  /** 静态历史预览可逐批准入；分享导出保持完整静态 DOM。 */
  virtualized?: boolean;
  mode?: string;
  disableA2UIInteraction?: boolean;
  /** Render long user messages verbatim without collapse toggle (static/readonly views). */
  disableCollapse?: boolean;
  incrementalStaticRendering?: boolean;
  renderAfterMessage?: (message: Message) => ReactNode;
  teamLeaderIdentityOverride?: TeamLeaderIdentity | null;
  teamGroupIdentityOverride?: AgentGroupIdentity | null;
  onForkFromMessage?: (message: Message) => Promise<void>;
  /** 交互时间线按会话保存派生快照和逐批准入窗口。 */
  sessionId?: string | null;
  /** 内容不足一屏时继续发布已存在的更早历史。 */
  canLoadOlderHistory?: boolean;
  onLoadOlderHistory?: () => void | Promise<void>;
  /** 对话定位：目标行已发布时滚动到该行并回调；静态时间线不消费。 */
  revealRequest?: { readonly key: string; readonly nonce: number } | null;
  highlightKey?: string | null;
  onRevealSettled?: (key: string, nonce: number) => void;
}

type TimelineDerivationInput = {
  sessionId: string | null;
  messages: Message[];
  executions: ToolExecution[];
  reasoningSegments: ReasoningSegment[];
  isTeamMode: boolean;
  isProcessing: boolean;
};

type TimelineRenderItems = ReturnType<typeof buildRenderItems>;

type TimelineDerivationCacheEntry = TimelineDerivationInput & {
  renderItems: TimelineRenderItems;
};

const timelineDerivationCache = new WeakMap<Message[], TimelineDerivationCacheEntry>();
const executionListCache = new WeakMap<Map<string, ToolExecution>, WeakMap<string[], ToolExecution[]>>();

function deriveTimelineItems(input: TimelineDerivationInput): TimelineRenderItems {
  const cached = timelineDerivationCache.get(input.messages);
  if (
    cached?.sessionId === input.sessionId &&
    cached.executions === input.executions &&
    cached.reasoningSegments === input.reasoningSegments &&
    cached.isTeamMode === input.isTeamMode &&
    cached.isProcessing === input.isProcessing
  ) {
    return cached.renderItems;
  }
  const renderItems = buildRenderItems(
    buildTimelineItems(input.messages, input.executions, input.reasoningSegments),
    input.isTeamMode,
    input.isProcessing,
  );
  timelineDerivationCache.set(input.messages, { ...input, renderItems });
  return renderItems;
}

function getExecutionList(executions: Map<string, ToolExecution>, order: string[]): ToolExecution[] {
  let byOrder = executionListCache.get(executions);
  if (!byOrder) {
    byOrder = new WeakMap();
    executionListCache.set(executions, byOrder);
  }
  const cached = byOrder.get(order);
  if (cached) {
    return cached;
  }
  const next = order
    .map((toolCallId) => executions.get(toolCallId))
    .filter((item): item is ToolExecution => Boolean(item));
  byOrder.set(order, next);
  return next;
}

/** A request without a reply row has no native portrait to show if the package image fails. */
function EmptyReplyAvatar({ src, state }: { src: string; state: ReplyState }) {
  const image = useBrandImage(src, '');
  if (!image.src) return null;
  return (
    <img
      {...image}
      alt=""
      className="h-7 w-7 object-contain"
      data-testid="chat-panel-reply-avatar"
      data-reply-state={state}
    />
  );
}

function TeamLeaderDisplay({ identity, className }: { identity?: TeamLeaderIdentity | null; className?: string }) {
  const { i18n } = useTranslation();
  return (
    <>
      <TeamLeaderAvatar
        className={className}
        originalFace={identity ? <AgentAvatar identityOverride={identity} alt="" className={className} /> : undefined}
      />
      <span className="chat-avatar-name" data-testid={identity ? 'chat-panel-agent-avatar-name' : undefined}>
        {identity ? resolveTeamLeaderDisplayName(identity, i18n.language) : 'Jiuwen'}
      </span>
    </>
  );
}

function TeamGroupDisplay({
  identity,
  leaderIdentity,
  className,
}: {
  identity?: AgentGroupIdentity | null;
  leaderIdentity?: TeamLeaderIdentity | null;
  className?: string;
}) {
  const { i18n } = useTranslation();
  if (identity) {
    return (
      <TeamLeaderDisplay
        identity={{
          agentTemplateId: identity.id,
          displayName: resolveTeamGroupDisplayName(identity, i18n.language),
          ...(identity.avatarUrl ? { avatar: identity.avatarUrl } : {}),
        }}
        className={className}
      />
    );
  }
  return <TeamLeaderDisplay identity={leaderIdentity} className={className} />;
}

function formatElapsedCoarse(ms: number): string {
  const whole = Math.floor(Math.max(0, ms) / 1000);
  if (whole < 60) {
    return `${whole}s`;
  }
  const minutes = Math.floor(whole / 60);
  const seconds = whole % 60;
  return `${minutes}m${seconds.toString().padStart(2, '0')}s`;
}

/** 与 buildTurnTimeline 中异常回退阈值一致：超过则视为 startMs 脏数据。 */
const MAX_PLAUSIBLE_TURN_MS = 24 * 60 * 60 * 1000;

export function TurnElapsed({
  startMs,
  endMs,
  isStarting = false,
  isLastTurn,
  isProcessing,
  taskClock,
  showAvatar,
  agentTemplateName,
  teamLayout,
  teamLeaderIdentity,
  teamGroupIdentity,
}: {
  startMs: number;
  endMs: number;
  isStarting?: boolean;
  isLastTurn: boolean;
  isProcessing: boolean;
  taskClock?: TaskTimelineClock;
  showAvatar?: boolean;
  agentTemplateName?: string;
  teamLayout: boolean;
  teamLeaderIdentity?: TeamLeaderIdentity | null;
  teamGroupIdentity?: AgentGroupIdentity | null;
}) {
  const { t } = useTranslation();
  const active = taskClock?.active ?? (isLastTurn && isProcessing);
  const starting = isStarting && !taskClock;
  const now = useNow(active);
  const end = active ? now : (taskClock?.endMs ?? endMs);
  const rawElapsed = Math.max(0, end - startMs);
  // 进行中若 startMs 异常偏旧，停用实时计时，避免一直飙到数小时。
  const elapsed =
    active && rawElapsed > MAX_PLAUSIBLE_TURN_MS
      ? Math.max(0, endMs - startMs) > MAX_PLAUSIBLE_TURN_MS
        ? 0
        : Math.max(0, endMs - startMs)
      : rawElapsed;
  const showActive = active && rawElapsed <= MAX_PLAUSIBLE_TURN_MS;
  if (!showActive && elapsed <= 0) {
    return null;
  }
  // 不带头像的独立时间行（如成员消息轮次）：team 模式下与 920px 栅格对齐。
  // 与 CompletedWorkChip 同构（is-success 时钟图标），只是不可展开、无 disclosure 箭头。
  const timeLine = (
    <div
      className={clsx('completed-work-chip', showActive && 'is-active', !showAvatar && teamLayout && 'turn-elapsed--team')}
      data-testid="chat-panel-turn-elapsed"
      data-variant={showActive ? (starting ? 'starting' : 'active') : 'finished'}
    >
      <span
        className={clsx('completed-work-chip__icon', showActive ? 'is-active' : 'is-success')}
        aria-hidden="true"
      >
        {showActive ? (
          <LoaderCircle className="animate-spin" size={12} strokeWidth={2.2} />
        ) : (
          <WaitingStatusIcon />
        )}
      </span>
      <span className="completed-work-chip__label">
        <span data-testid="chat-panel-turn-elapsed-label">
          {showActive ? t(starting ? 'chatUi.turnStarting' : 'chatUi.turnRunning') : t('chatUi.turnElapsed')}
        </span>{' '}
        {!(showActive && starting) && (
          <span data-testid="chat-panel-turn-elapsed-value">
            {showActive ? formatElapsedCoarse(elapsed) : formatDurationPrecise(elapsed)}
          </span>
        )}
      </span>
    </div>
  );
  if (!showAvatar) {
    return timeLine;
  }
  // 与折叠条同构：头像 + 名称在第一行，耗时行紧随其下。
  return (
    <div
      className={clsx('completed-work-col', teamLayout && 'completed-work-col--team')}
      data-testid="chat-panel-turn-elapsed-block"
    >
      <div className="completed-work-col__avatar pt-0.5">
        {!teamLayout && agentTemplateName ? (
          <AgentAvatar agentId={agentTemplateName} alt="" className="h-7 w-7" showName />
        ) : (
          <TeamGroupDisplay identity={teamGroupIdentity} leaderIdentity={teamLeaderIdentity} className="h-7 w-7" />
        )}
      </div>
      {timeLine}
    </div>
  );
}

function CompletedWorkChip({
  variant,
  thinkingCount = 0,
  toolCount = 0,
  outcomeTone = 'neutral',
  expanded,
  onToggle,
  showAvatar,
  teamLayout,
  elapsedMs = 0,
  taskClock,
  startMs = 0,
  agentTemplateName,
  teamLeaderIdentity,
  teamGroupIdentity,
}: {
  variant: 'turn' | 'streak';
  thinkingCount?: number;
  toolCount?: number;
  outcomeTone?: 'success' | 'partial' | 'error' | 'neutral';
  expanded: boolean;
  onToggle: () => void;
  showAvatar: boolean;
  teamLayout: boolean;
  elapsedMs?: number;
  taskClock?: TaskTimelineClock;
  startMs?: number;
  agentTemplateName?: string;
  teamLeaderIdentity?: TeamLeaderIdentity | null;
  teamGroupIdentity?: AgentGroupIdentity | null;
}) {
  const { t } = useTranslation();
  const now = useNow(Boolean(taskClock?.active));
  const displayElapsed = taskClock?.active
    ? Math.max(elapsedMs, now - startMs)
    : taskClock?.endMs ? Math.max(elapsedMs, taskClock.endMs - startMs) : elapsedMs;
  // 耗时并入 turn 折叠条文案（原底部 TurnElapsed 已移除），位置唯一不再打架。
  const label =
    variant === 'turn'
      ? displayElapsed > 0
        ? `${t('chatUi.turnElapsed')} ${taskClock?.active ? formatElapsedCoarse(displayElapsed) : formatDurationPrecise(displayElapsed)}`
        : t('chatUi.workCompletedFallback')
      : formatStreakSummaryLabel(t, thinkingCount, toolCount, outcomeTone);
  // 图标统一用 frame-time 时钟资源，状态色仍由 is-success/is-partial/is-error 通过 currentColor 区分。
  const applyOutcome = variant === 'streak';
  const toneClass = !applyOutcome
    ? 'is-success'
    : outcomeTone === 'error'
      ? 'is-error'
      : outcomeTone === 'partial'
        ? 'is-partial'
        : 'is-success';

  const chip = (
    <button
      type="button"
      className={clsx(
        'completed-work-chip',
        variant === 'streak' && 'completed-work-chip--streak',
        expanded && 'is-expanded',
        toneClass,
      )}
      onClick={onToggle}
      aria-expanded={expanded}
      data-testid="chat-panel-completed-work-chip"
      data-variant={variant}
    >
      <span
        className={clsx('completed-work-chip__icon', toneClass)}
        aria-hidden="true"
        data-testid="chat-panel-completed-work-chip-icon"
      >
        <FrameTimeIcon />
      </span>
      <span className="completed-work-chip__label" data-testid="chat-panel-completed-work-chip-label">
        {label}
      </span>
      <span className={clsx('tool-tree-item__disclosure', expanded && 'is-open')} aria-hidden="true">
        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path strokeLinecap="round" strokeLinejoin="round" d="m8 6 4 4-4 4" />
        </svg>
      </span>
    </button>
  );

  if (teamLayout) {
    return (
      <div
        className={clsx(
          'completed-work-col',
          'completed-work-col--team',
          variant === 'streak' && 'completed-work-col--nested',
        )}
      >
        {showAvatar ? (
          <div className="completed-work-col__avatar pt-0.5">
            <TeamGroupDisplay identity={teamGroupIdentity} leaderIdentity={teamLeaderIdentity} className="h-7 w-7" />
          </div>
        ) : null}
        {chip}
      </div>
    );
  }

  return (
    <div className={clsx('completed-work-col', variant === 'streak' && 'completed-work-col--nested')}>
      {showAvatar ? (
        <div className="completed-work-col__avatar">
          {agentTemplateName ? (
            <AgentAvatar agentId={agentTemplateName} alt="" className="h-7 w-7" showName />
          ) : (
            <TeamLeaderDisplay identity={teamLeaderIdentity} className="h-7 w-7" />
          )}
        </div>
      ) : null}
      {chip}
    </div>
  );
}

const REASONING_FOLLOW_THRESHOLD_PX = 32;
// Start a new text node once the tail grows past this size. No content is truncated.
const REASONING_TEXT_NODE_SIZE = 8192;

function ReasoningBody({ body, live }: { body: string; live: boolean }) {
  const bodyRef = useRef<HTMLDivElement>(null);
  const textRef = useRef<HTMLDivElement>(null);
  const renderedText = useRef('');
  const autoScrollRef = useRef(true);

  useLayoutEffect(() => {
    const text = textRef.current;
    const previous = renderedText.current;
    if (!text || previous === body) return;

    const render = () => {
      renderedText.current = body;
      if (!body.startsWith(previous)) {
        text.textContent = body;
        return;
      }
      // This container owns only text nodes. Keep the laid-out prefix intact.
      const tail = text.lastChild as Text | null;
      const delta = body.slice(previous.length);
      if (tail && tail.length < REASONING_TEXT_NODE_SIZE) tail.appendData(delta);
      else text.append(delta);
    };
    if (!previous || !live || typeof requestAnimationFrame === 'undefined') {
      render();
      return;
    }
    // Multiple mutations before one layout can force a full paragraph reshape in Chromium.
    const frame = requestAnimationFrame(render);
    return () => cancelAnimationFrame(frame);
  }, [body, live]);

  useEffect(() => {
    const viewport = bodyRef.current;
    const text = textRef.current;
    if (!live || !viewport || !text || typeof ResizeObserver === 'undefined') return;

    let lastTop = viewport.scrollTop;
    let viewportHeight = 0;
    let textHeight = 0;
    const bottom = () => Math.max(0, textHeight - viewportHeight);
    const updateFollow = () => {
      const top = viewport.scrollTop;
      if (top < lastTop) {
        autoScrollRef.current = false;
      } else if (top > lastTop && bottom() - top <= REASONING_FOLLOW_THRESHOLD_PX) {
        autoScrollRef.current = true;
      }
      lastTop = top;
    };
    const handleWheel = (event: WheelEvent) => {
      // The bottom can move between a wheel gesture and its scroll event.
      if (event.defaultPrevented || event.ctrlKey || event.shiftKey || event.deltaMode !== event.DOM_DELTA_PIXEL) {
        return;
      }
      if (event.deltaY > 0 && lastTop + event.deltaY >= bottom()) {
        autoScrollRef.current = true;
      }
    };

    const observer = new ResizeObserver((entries) => {
      // Compare user movement with the previous layout before accounting for newly wrapped lines.
      const previousBottom = bottom();
      updateFollow();
      for (const entry of entries) {
        if (entry.target === viewport) viewportHeight = entry.contentRect.height;
        else textHeight = entry.contentRect.height;
      }
      // Reflow can clamp scrollTop to a smaller bottom without a user scroll.
      if (bottom() < previousBottom && lastTop >= bottom() - 1) autoScrollRef.current = true;
      if (autoScrollRef.current) {
        viewport.scrollTop = textHeight;
        lastTop = viewport.scrollTop;
      }
    });
    viewport.addEventListener('scroll', updateFollow);
    viewport.addEventListener('wheel', handleWheel, { passive: true });
    observer.observe(viewport);
    observer.observe(text);
    return () => {
      observer.disconnect();
      viewport.removeEventListener('scroll', updateFollow);
      viewport.removeEventListener('wheel', handleWheel);
    };
  }, [live]);

  return (
    <div ref={bodyRef} className="reasoning-panel__body" data-testid="chat-panel-reasoning-panel-body">
      <div ref={textRef} data-testid="chat-panel-reasoning-panel-text" />
    </div>
  );
}

function ReasoningSegmentBlock({
  segment,
  agentTemplateName,
  showAvatar,
  teamLayout,
  teamLeaderIdentity,
  teamGroupIdentity,
}: {
  segment: ReasoningSegment;
  agentTemplateName?: string;
  showAvatar: boolean;
  teamLayout: boolean;
  teamLeaderIdentity?: TeamLeaderIdentity | null;
  teamGroupIdentity?: AgentGroupIdentity | null;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useTimelineRowState('reasoning-open', !segment.closed);
  const [userToggled, setUserToggled] = useTimelineRowState('reasoning-user-toggled', false);
  const userToggledRef = useRef(userToggled);
  userToggledRef.current = userToggled;
  const prevClosedRef = useRef(segment.closed);

  useEffect(() => {
    if (!prevClosedRef.current && segment.closed && !userToggledRef.current) {
      const timer = window.setTimeout(() => {
        if (!userToggledRef.current) {
          setOpen(false);
        }
      }, REASONING_COLLAPSE_DELAY_MS);
      prevClosedRef.current = segment.closed;
      return () => window.clearTimeout(timer);
    }
    prevClosedRef.current = segment.closed;
    return undefined;
  }, [segment.closed, setOpen]);

  const body = segment.text.replace(/\n{3,}/g, '\n\n').trim();

  if (!body) {
    return null;
  }
  const running = !segment.closed;

  const content = (
    <div className="min-w-0 reasoning-panel" data-testid="chat-panel-reasoning-panel">
      <button
        type="button"
        className="tool-tree__header"
        onClick={() => {
          userToggledRef.current = true;
          setUserToggled(true);
          setOpen((current) => !current);
        }}
        aria-expanded={open}
        data-testid="chat-panel-reasoning-panel-header"
      >
        <span className="tool-tree__header-line">
          <span className="tool-tree__cat-icon" aria-hidden="true">
            <svg
              viewBox="0 0 20 20"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M10 3.2a4.4 4.4 0 0 0-2.6 7.95v1.6a.9.9 0 0 0 .9.9h3.4a.9.9 0 0 0 .9-.9v-1.6A4.4 4.4 0 0 0 10 3.2z" />
              <path d="M8.3 16.2h3.4" />
            </svg>
          </span>
          <span
            className={clsx('tool-tree__header-line-text', running && 'is-running')}
            data-testid="chat-panel-reasoning-panel-header-text"
            data-variant={running ? 'thinking' : 'thought'}
          >
            {running ? t('chatUi.reasoning.thinking') : t('chatUi.reasoning.thought')}
          </span>
          <span className={clsx('tool-tree-item__disclosure', open && 'is-open')} aria-hidden="true">
            <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8">
              <path strokeLinecap="round" strokeLinejoin="round" d="m8 6 4 4-4 4" />
            </svg>
          </span>
        </span>
      </button>
      <div className={clsx('reasoning-panel__collapse', open && 'is-open')}>
        <div className="reasoning-panel__collapse-inner">
          <ReasoningBody body={body} live={open && running} />
        </div>
      </div>
    </div>
  );

  if (teamLayout) {
    return (
      <div
        className={clsx('reasoning-col', 'reasoning-col--team')}
        data-testid="chat-panel-reasoning-block"
        data-variant="team"
      >
        {showAvatar ? (
          <div className="reasoning-col__avatar pt-0.5">
            <TeamGroupDisplay identity={teamGroupIdentity} leaderIdentity={teamLeaderIdentity} />
          </div>
        ) : null}
        {content}
      </div>
    );
  }

  return (
    <div className="reasoning-col" data-testid="chat-panel-reasoning-block" data-variant="default">
      {showAvatar ? (
        <div className="reasoning-col__avatar">
          {agentTemplateName ? (
            <AgentAvatar agentId={agentTemplateName} alt="" className="h-7 w-7" showName />
          ) : (
            <TeamLeaderDisplay identity={teamLeaderIdentity} />
          )}
        </div>
      ) : null}
      {content}
    </div>
  );
}

export function ChatTimelineList({
  messages,
  workItems,
  executions = [],
  reasoningSegments: reasoningSegmentsProp,
  staticTimeline = false,
  virtualized = !staticTimeline,
  mode = 'default',
  disableA2UIInteraction = false,
  disableCollapse = false,
  incrementalStaticRendering = false,
  renderAfterMessage,
  sessionId = null,
  canLoadOlderHistory = false,
  onLoadOlderHistory,
  teamLeaderIdentityOverride,
  teamGroupIdentityOverride,
  onForkFromMessage,
  revealRequest,
  highlightKey,
  onRevealSettled,
}: ChatTimelineListProps) {
  const isTeamMode = mode === 'team';
  // A detached file preview has no live roster. Never borrow the currently open conversation.
  const activeSessionId = useChatStore((s) => (staticTimeline ? null : s.activeSessionId));
  const selectedConversation = useOrganizationConversationKey(activeSessionId);
  const conversationId = staticTimeline ? (sessionId ?? '') : selectedConversation;
  const runtimeTeamLeaderIdentity = useConversationLeaderIdentity(activeSessionId);
  const teamLeaderIdentity = teamLeaderIdentityOverride ?? runtimeTeamLeaderIdentity;
  const teamGroupIdentity = teamGroupIdentityOverride;
  const storeIsProcessing = useChatStore((s) => s.runtimes[conversationId]?.isProcessing ?? false);
  const isLoadingHistory = useChatStore((s) => workItems ? false : s.runtimes[s.activeSessionId ?? '']?.isLoadingHistory ?? false);
  const historyPagerMeta = useChatStore((s) => workItems ? null : s.runtimes[s.activeSessionId ?? '']?.historyPagerMeta ?? null);
  const storeReasoningSegments = useChatStore(
    (s) => workItems ? EMPTY_REASONING : s.runtimes[conversationId]?.reasoningSegments ?? EMPTY_REASONING,
  );
  const isProcessing = staticTimeline ? false : storeIsProcessing;
  const applicationTasks = useApplicationTaskStore(state =>
    staticTimeline || workItems ? EMPTY_APPLICATION_TASKS : state.sessions[sessionId ?? conversationId ?? ''] ?? EMPTY_APPLICATION_TASKS);
  const allReasoningSegments = reasoningSegmentsProp ?? (staticTimeline ? EMPTY_REASONING : storeReasoningSegments);
  const publishedBatchSeq = staticTimeline
    ? Number.MAX_SAFE_INTEGER
    : (historyPagerMeta?.publishedBatchSeq ?? Number.MAX_SAFE_INTEGER);
  const selectedMessages = useMemo(
    () => filterPublishedHistoryBatch(messages, publishedBatchSeq),
    [messages, publishedBatchSeq],
  );
  const selectedExecutions = useMemo(
    () => filterPublishedHistoryBatch(executions, publishedBatchSeq),
    [executions, publishedBatchSeq],
  );
  const reasoningSegments = useMemo(
    () => filterPublishedHistoryBatch(allReasoningSegments, publishedBatchSeq),
    [allReasoningSegments, publishedBatchSeq],
  );
  const derivationInput = useMemo<TimelineDerivationInput>(
    () => ({
      sessionId,
      messages: selectedMessages,
      executions: selectedExecutions,
      reasoningSegments,
      isTeamMode,
      isProcessing,
    }),
    [sessionId, selectedMessages, selectedExecutions, reasoningSegments, isTeamMode, isProcessing],
  );
  const renderItems = useMemo(() => workItems ?? deriveTimelineItems(derivationInput), [workItems, derivationInput]);
  const replies = useAppearancePart('replyAvatar');
  const defaultReply = !isTeamMode && !teamLeaderIdentity && !teamGroupIdentity ? replies : null;
  const awaitingAnswer = useChatStore(
    (s) => !staticTimeline && Boolean(s.runtimes[conversationId]?.pendingQuestions?.length),
  );
  // Observe existing rows only. Appearance never controls whether a turn exists.
  const replyStates = useMemo(() => {
    const states = new Map<number, ReplyState>();
    for (const item of renderItems) {
      if (item.type !== 'turnSummary') continue;
      const live = item.isLastTurn && !staticTimeline;
      states.set(
        item.turnId,
        item.replyOutcome ?? (live && awaitingAnswer ? 'question' : live && isProcessing ? 'generating' : 'done'),
      );
    }
    return states;
  }, [renderItems, staticTimeline, awaitingAnswer, isProcessing]);
  // A stopped request or a question may have no response row. Keep its portrait inside
  // the existing request row, without manufacturing an active turn or a work timer.
  const emptyReplyStates = useMemo(() => {
    const states = new Map<string, ReplyState>();
    if (!defaultReply) return states;
    renderItems.forEach((item, index) => {
      if (item.type !== 'message' || item.message.role !== 'user') return;
      const next = renderItems[index + 1];
      if (next && !(next.type === 'message' && next.message.role === 'user')) return;
      if (item.message.inputOutcome === 'stopped') states.set(item.key, 'cancelled');
      else if (item.message.inputOutcome === 'failed') states.set(item.key, 'error');
      else if (!next && awaitingAnswer) states.set(item.key, 'question');
    });
    return states;
  }, [renderItems, defaultReply, awaitingAnswer]);
  const agentTemplateNameByTurn = useMemo(() => {
    const names = new Map<number, string>();
    for (const item of renderItems) {
      const name =
        item.type === 'reasoning'
          ? item.segment.agentTemplateName?.trim()
          : item.type === 'toolGroup'
            ? item.agentTemplateName?.trim()
            : item.type === 'message' && item.message.role === 'assistant'
              ? item.message.agentTemplateName?.trim()
              : undefined;
      if (name) {
        names.set(item.turnId, name);
      }
    }
    return names;
  }, [renderItems]);
  const contentAfterSessionId =
    staticTimeline || workItems
      ? ''
      : conversationId
        ? parseConversationKey(conversationId).sessionId
        : (sessionId ?? activeSessionId ?? '');
  const contentAfterRequestIdByTurn = useMemo(() => {
    const requestIdByTurn = new Map<number, string>();
    if (!contentAfterSessionId) {
      return requestIdByTurn;
    }
    for (const item of renderItems) {
      if (
        item.turnId < 0 ||
        item.type === 'turnSummary' ||
        (item.type === 'message' && item.message.isCommandOutput)
      ) {
        continue;
      }
      let requestId: string | undefined;
      if (item.type === 'reasoning') {
        requestId = item.segment.outputOrder?.requestId;
      } else if (item.type === 'toolGroup') {
        for (let i = item.executions.length - 1; i >= 0; i -= 1) {
          const execRequestId = item.executions[i].outputOrder?.requestId;
          if (execRequestId) {
            requestId = execRequestId;
            break;
          }
        }
      } else if (
        item.type === 'message' &&
        (item.message.role === 'assistant' || item.message.role === 'system')
      ) {
        requestId = item.message.outputOrder?.requestId ?? item.message.teamStream?.requestId;
      }
      if (requestId) {
        requestIdByTurn.set(item.turnId, requestId);
      }
    }
    return requestIdByTurn;
  }, [contentAfterSessionId, renderItems]);
  // Keep only the latest turn's mountOnly owner outside VirtualTimeline (at most 1) so an active turn
  // and its trailing chat.usage_summary survive viewport scrolling without mounting all historical turns.
  const latestContentAfterRequestId = useMemo(() => {
    if (!contentAfterSessionId || contentAfterRequestIdByTurn.size === 0) {
      return undefined;
    }
    let latestTurnId = -1;
    let latestRequestId: string | undefined;
    for (const [turnId, requestId] of contentAfterRequestIdByTurn) {
      if (turnId >= latestTurnId) {
        latestTurnId = turnId;
        latestRequestId = requestId;
      }
    }
    return latestRequestId;
  }, [contentAfterSessionId, contentAfterRequestIdByTurn]);
  const timelineScope = staticTimeline ? 'static' : (sessionId ?? 'interactive');
  const persistViewport = !staticTimeline && Boolean(sessionId);
  const resetSessionId = workItems ? timelineScope : activeSessionId;
  const viewportByScopeRef = useRef(new Map<string, TimelineViewportState>());
  const rowStateRef = useRef(new Map<string, unknown>());
  const settlingForStreak = isSettlingForStreak(renderItems, Date.now());
  const settleNow = useNow(settlingForStreak);
  const streakNowMs = settlingForStreak ? settleNow : Date.now();
  // Embedded work blocks own no message turns; streak grouping and rendering stay shared.
  const turnWorkMeta = useMemo(
    () => workItems ? new Map<number, TurnWorkMeta>() : buildTurnWorkMeta(renderItems, isProcessing),
    [workItems, renderItems, isProcessing],
  );
  const taskClocks = useMemo(() => {
    const summaries = renderItems.filter(item => item.type === 'turnSummary');
    const clocks = new Map<number, TaskTimelineClock>();
    summaries.forEach((summary, index) => {
      const ids = renderItems.flatMap(item => item.type === 'toolGroup' && item.turnId === summary.turnId
        ? item.executions.map(execution => execution.toolCall.id) : []);
      const clock = taskTimelineClock(applicationTasks, summary.startMs,
        summaries[index + 1]?.startMs ?? Number.POSITIVE_INFINITY, ids);
      if (clock) clocks.set(summary.turnId, clock);
    });
    return clocks;
  }, [applicationTasks, renderItems]);
  const turnFoldAnchorKeys = useMemo(
    () => buildTurnFoldAnchorKeys(renderItems, turnWorkMeta),
    [renderItems, turnWorkMeta],
  );
  const streakInputSig = useMemo(() => buildStreakInputSignature(renderItems, streakNowMs), [renderItems, streakNowMs]);
  const streakCacheRef = useRef<{ sig: string; map: Map<string, LiveWorkStreak> }>({
    sig: '',
    map: new Map(),
  });
  if (streakCacheRef.current.sig !== streakInputSig) {
    streakCacheRef.current = {
      sig: streakInputSig,
      map: buildLiveCompletedStreaks(renderItems, streakNowMs),
    };
  }
  const liveStreaksByFirstKey = streakCacheRef.current.map;
  const liveStreakFp = useMemo(() => streakMapFingerprint(liveStreaksByFirstKey), [liveStreaksByFirstKey]);
  const [displayedStreakState, setDisplayedStreakState] = useState<{
    scope: string;
    streaks: Map<string, LiveWorkStreak>;
  }>(() => ({ scope: timelineScope, streaks: new Map() }));
  const displayedStreakFpRef = useRef('');
  const suppressStreakTransitionRef = useRef(true);
  const displayedStreaksByFirstKey =
    displayedStreakState.scope === timelineScope ? displayedStreakState.streaks : liveStreaksByFirstKey;
  const streaksForRender = staticTimeline ? liveStreaksByFirstKey : displayedStreaksByFirstKey;
  const [expandedTurnsByScope, setExpandedTurnsByScope] = useState<Record<string, Record<string, boolean>>>({});
  const [expandedStreaksByScope, setExpandedStreaksByScope] = useState<Record<string, Record<string, boolean>>>({});
  const expandedTurns = expandedTurnsByScope[timelineScope] ?? EMPTY_EXPANSIONS;
  const expandedStreaks = expandedStreaksByScope[timelineScope] ?? EMPTY_EXPANSIONS;
  const displayItems = useMemo(
    () =>
      projectTimelineItems(
        renderItems,
        turnWorkMeta,
        turnFoldAnchorKeys,
        streaksForRender,
        expandedTurns,
        expandedStreaks,
      ),
    [renderItems, turnWorkMeta, turnFoldAnchorKeys, streaksForRender, expandedTurns, expandedStreaks],
  );
  const lastVisibleKeyByTurn = useMemo(() => {
    const lastKeys = new Map<number, string>();
    for (const row of displayItems) {
      if (row.item.turnId < 0) continue;
      // Slash command outputs (including hidden isCompactTaskStatus records) are standalone
      // timeline entries and must not steal a turn's trailing content.after slot.
      if (row.item.type === 'message' && row.item.message.isCommandOutput) continue;
      lastKeys.set(row.item.turnId, row.item.key);
    }
    return lastKeys;
  }, [displayItems]);
  const incrementallyRenderItems = staticTimeline && incrementalStaticRendering;
  const [staticRenderItemCount, setStaticRenderItemCount] = useState(1);
  const visibleRenderItemCount = incrementallyRenderItems
    ? Math.min(staticRenderItemCount, displayItems.length)
    : displayItems.length;
  const staticRenderComplete = !incrementallyRenderItems || visibleRenderItemCount >= displayItems.length;
  const visibleRenderItems = incrementallyRenderItems ? displayItems.slice(0, visibleRenderItemCount) : displayItems;

  useEffect(() => {
    if (!incrementallyRenderItems || staticRenderComplete) return;
    let cancelled = false;
    void yieldBrowserTask().then(() => {
      if (cancelled) return;
      setStaticRenderItemCount((count) => Math.min(count + 1, displayItems.length));
    });
    return () => { cancelled = true; };
  }, [incrementallyRenderItems, displayItems.length, staticRenderComplete, visibleRenderItemCount]);

  useEffect(() => {
    suppressStreakTransitionRef.current = true;
    displayedStreakFpRef.current = '';
    setDisplayedStreakState({ scope: timelineScope, streaks: new Map() });
  }, [resetSessionId, timelineScope]);

  const wasLoadingHistoryRef = useRef(false);
  useEffect(() => {
    if (staticTimeline) {
      return;
    }
    if (isLoadingHistory) {
      wasLoadingHistoryRef.current = true;
      return;
    }
    if (wasLoadingHistoryRef.current) {
      wasLoadingHistoryRef.current = false;
      setExpandedTurnsByScope((current) => ({ ...current, [timelineScope]: {} }));
      setExpandedStreaksByScope((current) => ({ ...current, [timelineScope]: {} }));
      suppressStreakTransitionRef.current = true;
      displayedStreakFpRef.current = '';
      setDisplayedStreakState({ scope: timelineScope, streaks: new Map() });
    }
  }, [staticTimeline, isLoadingHistory, timelineScope]);

  useEffect(() => {
    if (staticTimeline) {
      return;
    }
    if (liveStreakFp === displayedStreakFpRef.current) {
      return;
    }
    const nextMap = liveStreaksByFirstKey;
    if (suppressStreakTransitionRef.current) {
      displayedStreakFpRef.current = liveStreakFp;
      suppressStreakTransitionRef.current = false;
      setDisplayedStreakState({ scope: timelineScope, streaks: nextMap });
      return;
    }
    const timer = window.setTimeout(() => {
      displayedStreakFpRef.current = liveStreakFp;
      setDisplayedStreakState({ scope: timelineScope, streaks: nextMap });
    }, STREAK_FOLD_TRANSITION_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [liveStreakFp, liveStreaksByFirstKey, staticTimeline, timelineScope]);

  if (renderItems.length === 0) {
    return null;
  }

  const toggleTurn = (turnKey: string) => {
    setExpandedTurnsByScope((current) => ({
      ...current,
      [timelineScope]: { ...current[timelineScope], [turnKey]: !current[timelineScope]?.[turnKey] },
    }));
  };

  const toggleStreak = (streakId: string) => {
    setExpandedStreaksByScope((current) => ({
      ...current,
      [timelineScope]: { ...current[timelineScope], [streakId]: !current[timelineScope]?.[streakId] },
    }));
  };

  const renderTurnChip = (turnKey: string, meta: NonNullable<ReturnType<typeof turnWorkMeta.get>>) => (
    <CompletedWorkChip
      key={`${timelineScope}/completed-work-${turnKey}`}
      variant="turn"
      outcomeTone={meta.outcomeTone}
      expanded={Boolean(expandedTurns[turnKey])}
      onToggle={() => toggleTurn(turnKey)}
      elapsedMs={completedWorkDurationMs(meta)}
      startMs={turnElapsedRangeMs(meta).startMs}
      taskClock={taskClocks.get(meta.turnId)}
      showAvatar
      teamLayout={isTeamMode}
      agentTemplateName={agentTemplateNameByTurn.get(meta.turnId)}
      teamLeaderIdentity={teamLeaderIdentity}
      teamGroupIdentity={teamGroupIdentity}
    />
  );

  const renderDisplayItem = (displayItem: TimelineDisplayItem) => {
    const { item, turnKey, turnFoldable, turnOpen, streak, streakOpen, contentOpen, deliverables } = displayItem;
    if (item.type === 'message') {
      const state = emptyReplyStates.get(item.key);
      const src = state && (defaultReply?.[state] ?? defaultReply?.default);
      const messageContentAfterRequestId =
        contentAfterSessionId && lastVisibleKeyByTurn.get(item.turnId) === item.key
          ? contentAfterRequestIdByTurn.get(item.turnId)
          : undefined;
      // 正文始终展示；hideMeta 只控制时间与操作栏，不参与思考/工具折叠。
      return (
        <Fragment key={`${timelineScope}/${item.key}`}>
          <MessageItem
            message={item.message}
            showAvatar={item.showAvatar}
            hideMeta={item.hideMeta}
            contentAfterRequestId={messageContentAfterRequestId}
            contentAfterOwnedExternally={
              Boolean(messageContentAfterRequestId) && messageContentAfterRequestId === latestContentAfterRequestId
            }
            errorActionsSessionId={contentAfterSessionId}
            disableA2UIInteraction={disableA2UIInteraction}
            disableCollapse={disableCollapse}
            enableAssistantAvatar={!isTeamMode}
            teamLeaderIdentityOverride={teamLeaderIdentity}
            teamGroupIdentityOverride={teamGroupIdentity}
            onForkFromMessage={onForkFromMessage}
          />
          {renderAfterMessage?.(item.message)}
          {src && state && <EmptyReplyAvatar src={src} state={state} />}
        </Fragment>
      );
    }

    if (item.type === 'reasoning' || item.type === 'toolGroup') {
      const nodes: ReactNode[] = [];

      // 轮次展开后才露出 streak chip；内容仍可按 streak 再折一层
      // 整轮只有最顶部一颗头像：turn 折叠条 > 该轮第一条 streak > 首条内容
      const isTopStreakInTurn = Boolean(streak && streak.ordinal === 0);
      if (turnOpen && streak && streak.firstKey === item.key) {
        nodes.push(
          <CompletedWorkChip
            key={`${timelineScope}/${streak.id}`}
            variant="streak"
            thinkingCount={streak.thinkingCount}
            toolCount={streak.toolCount}
            outcomeTone={streak.outcomeTone}
            expanded={streakOpen}
            onToggle={() => toggleStreak(streak.id)}
            // 仅当这条 streak 本身吃到了本轮顶部头像时才画；后续 streak 一律不画
            showAvatar={!turnFoldable && isTopStreakInTurn && streak.showAvatar}
            teamLayout={isTeamMode}
            agentTemplateName={agentTemplateNameByTurn.get(item.turnId)}
            teamLeaderIdentity={teamLeaderIdentity}
            teamGroupIdentity={teamGroupIdentity}
          />,
        );
      }

      // 折叠时交付物仍可见（不参与收起动画）
      if (!contentOpen && item.type === 'toolGroup') {
        if (deliverables.length > 0) {
          nodes.push(
            <ToolGroupDisplay
              key={`${timelineScope}/${item.key}-deliverable`}
              executions={deliverables}
              sessionId={sessionId}
              notices={[]}
              showAvatar={false}
              teamLayout={isTeamMode}
              collapseSkillTreeWhenContentStarts={false}
              viewedSkillIds={[]}
              teamLeaderIdentity={teamLeaderIdentity}
            />,
          );
        }
      }

      // 头像已挂在 turn/顶部 streak 上时，展开内容不再重复画。
      const turnChipOwnsAvatar = turnFoldable;
      const streakChipOwnsAvatar = Boolean(!turnFoldable && isTopStreakInTurn && streak?.showAvatar);
      const hideAvatar = Boolean((turnChipOwnsAvatar && turnOpen) || (streakChipOwnsAvatar && streakOpen));

      const body =
        item.type === 'reasoning' ? (
          <ReasoningSegmentBlock
            segment={item.segment}
            agentTemplateName={item.segment.agentTemplateName ?? agentTemplateNameByTurn.get(item.turnId)}
            showAvatar={hideAvatar ? false : item.showAvatar}
            teamLayout={isTeamMode}
            teamLeaderIdentity={teamLeaderIdentity}
            teamGroupIdentity={teamGroupIdentity}
          />
        ) : (
          <ToolGroupDisplay
            executions={item.executions}
            sessionId={sessionId}
            notices={item.notices}
            showAvatar={hideAvatar ? false : item.showAvatar}
            teamLayout={isTeamMode}
            agentTemplateName={agentTemplateNameByTurn.get(item.turnId)}
            teamLeaderIdentity={teamLeaderIdentity}
            collapseSkillTreeWhenContentStarts={item.collapseSkillTreeWhenContentStarts}
            viewedSkillIds={item.viewedSkillIds}
          />
        );

      // Only mounted, visible work participates in row measurement.
      if (contentOpen && (turnFoldable || streak)) {
        nodes.push(
          <div
            key={`${timelineScope}/${item.key}-collapse`}
            className={clsx('timeline-collapse', contentOpen && 'is-open')}
            data-testid="chat-panel-timeline-collapse"
            data-variant={contentOpen ? 'open' : 'closed'}
          >
            <div className="timeline-collapse-inner">{body}</div>
          </div>,
        );
      } else if (contentOpen) {
        nodes.push(<Fragment key={`${timelineScope}/${item.key}`}>{body}</Fragment>);
      }

      return nodes.length === 1 ? nodes[0] : <Fragment key={`${timelineScope}/work-${item.key}`}>{nodes}</Fragment>;
    }

    if (item.type === 'turnSummary') {
      const meta = turnWorkMeta.get(item.turnId);
      // 已完成工作条使用 summary 的顶部位置，避免补充消息或提前输出把折叠条挤到工作区中间。
      if (meta?.completed && meta.hasWork) {
        return renderTurnChip(turnKey, meta);
      }
      const state = replyStates.get(item.turnId);
      const showStatusAvatar =
        state &&
        state !== 'done' &&
        !agentTemplateNameByTurn.has(item.turnId) &&
        Boolean(defaultReply?.[state] ?? defaultReply?.default);
      const range = meta
        ? turnElapsedRangeMs(meta)
        : { startMs: item.startMs, endMs: item.hasWork ? item.workEndMs : item.endMs };
      return (
        <TurnElapsed
          key={`${timelineScope}/${item.key}`}
          startMs={range.startMs}
          endMs={range.endMs}
          isStarting={item.isStarting}
          isLastTurn={item.isLastTurn}
          isProcessing={isProcessing}
          taskClock={taskClocks.get(item.turnId)}
          showAvatar={item.showAvatar || showStatusAvatar}
          agentTemplateName={agentTemplateNameByTurn.get(item.turnId)}
          teamLayout={isTeamMode}
          teamLeaderIdentity={teamLeaderIdentity}
          teamGroupIdentity={teamGroupIdentity}
        />
      );
    }

    return null;
  };

  const renderWithAvatar = (row: TimelineDisplayItem) => {
    const state = replyStates.get(row.item.turnId) ?? 'done';
    const turnId = row.item.turnId;
    const turnRequestId = contentAfterSessionId ? contentAfterRequestIdByTurn.get(turnId) : undefined;
    const isBottomDisplay =
      Boolean(turnRequestId) &&
      row.item.type !== 'message' &&
      lastVisibleKeyByTurn.get(turnId) === row.item.key;
    return (
      <TimelineAvatar.Provider value={{ team: isTeamMode, state, conversationId }}>
        {renderDisplayItem(row)}
        {isBottomDisplay && turnRequestId ? (
          <ContentAfterSlotHost
            key={`${contentAfterSessionId}/${turnRequestId}`}
            sessionId={contentAfterSessionId}
            requestId={turnRequestId}
            ownedExternally={turnRequestId === latestContentAfterRequestId}
          />
        ) : null}
      </TimelineAvatar.Provider>
    );
  };

  const contentAfterMountOwner =
    latestContentAfterRequestId && contentAfterSessionId ? (
      <WebUIHost
        key={`content-after-owner/${contentAfterSessionId}/${latestContentAfterRequestId}`}
        slotId="conversation.session.content.after"
        sessionId={contentAfterSessionId}
        instanceKey={latestContentAfterRequestId}
        mountOnly
      />
    ) : null;

  if (virtualized) {
    return (
      <>
        {contentAfterMountOwner}
        <VirtualTimeline
          key={timelineScope}
          items={displayItems}
          renderItem={(item) => (
            <TimelineRowStateProvider values={rowStateRef.current} prefix={`${timelineScope}/${item.item.key}`}>
              {renderWithAvatar(item)}
            </TimelineRowStateProvider>
          )}
          viewportSessionId={persistViewport ? timelineScope : null}
          initialState={
            persistViewport
              ? getSessionTimelineViewport(timelineScope)
              : viewportByScopeRef.current.get(timelineScope)
          }
          onSaveState={(state, token) => {
            if (persistViewport) {
              // This cleanup still sees the old session DOM; ChatPanel's shared ref may already show the next one.
              saveSessionScrollTop(token, state.offset, state.atBottom ?? false);
              saveSessionTimelineViewport(token, state);
            } else {
              viewportByScopeRef.current.set(timelineScope, state);
            }
          }}
          canLoadOlderHistory={canLoadOlderHistory}
          onLoadOlderHistory={onLoadOlderHistory}
          historyRequestKey={`${timelineScope}:${historyPagerMeta?.loadedBatchSeq ?? 0}:${historyPagerMeta?.publishedBatchSeq ?? 0}:${historyPagerMeta?.hasMore ? 1 : 0}`}
          revealRequest={revealRequest}
          highlightKey={highlightKey}
          onRevealSettled={onRevealSettled}
        />
      </>
    );
  }
  return (
    <div
      className="chat-timeline"
      data-testid="chat-panel-timeline"
      data-share-image-render-state={
        incrementallyRenderItems ? (staticRenderComplete ? 'complete' : 'pending') : undefined
      }
    >
      {contentAfterMountOwner}
      {visibleRenderItems.map((item) => (
        <Fragment key={`${timelineScope}/${item.key}`}>{renderWithAvatar(item)}</Fragment>
      ))}
    </div>
  );
}

export function MessageList({
  messages,
  renderAfterMessage,
  canLoadOlderHistory,
  onLoadOlderHistory,
  teamLeaderIdentityOverride,
  teamGroupIdentityOverride,
  onForkFromMessage,
  revealRequest,
  highlightKey,
  onRevealSettled,
  virtualized,
  disableCollapse,
}: MessageListProps) {
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const conversationId = useOrganizationConversationKey(activeSessionId);
  const toolExecutions = useChatStore((s) => s.runtimes[conversationId]?.toolExecutions ?? new Map());
  const toolExecutionOrder = useChatStore((s) => s.runtimes[conversationId]?.toolExecutionOrder ?? []);
  const mode = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.mode ?? 'agent');
  const executions = useMemo(
    () => getExecutionList(toolExecutions, toolExecutionOrder),
    [toolExecutions, toolExecutionOrder],
  );

  return (
    <ChatTimelineList
      messages={messages}
      executions={executions}
      mode={mode}
      renderAfterMessage={renderAfterMessage}
      sessionId={activeSessionId}
      canLoadOlderHistory={canLoadOlderHistory}
      onLoadOlderHistory={onLoadOlderHistory}
      teamLeaderIdentityOverride={teamLeaderIdentityOverride}
      teamGroupIdentityOverride={teamGroupIdentityOverride}
      onForkFromMessage={onForkFromMessage}
      revealRequest={revealRequest}
      highlightKey={highlightKey}
      onRevealSettled={onRevealSettled}
      virtualized={virtualized}
      disableCollapse={disableCollapse}
    />
  );
}
