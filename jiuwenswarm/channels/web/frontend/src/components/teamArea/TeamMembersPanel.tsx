import { MessageDeliveryInfo } from './MessageDeliveryInfo';
import { useOrganizationConversationKey } from '../../features/teamOrganization/conversation';
import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { webRequest } from '../../services/webClient';
import { TEAM_QUOTA_INT32_MAX } from '../../services/teamApi';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { useChatStore, useSessionStore, useTodoStore } from '../../stores';
import type { Message, TeamMemberContextCompressionState } from '../../types';
import type { TeamMemberExecutionEvent, TeamTask as SessionTeamTask } from '../../stores/sessionStore';
import {
  isTeamMemberPresentedRunning,
  shouldPresentTeamMemberIdle,
  type TeamConnectionPresentation,
} from '../../features/teamConnectionPresentation';
import { MarkdownMessageBody } from '../ChatPanel/MessageItem';
import { parseTeamEventMessage, type ParsedTeamEvent } from '../ChatPanel/teamEventUtils';
import { TeamMemberAvatar } from '../TeamMemberAvatar';
import { isTeamLeaderMember, isUserMember } from '../../utils/teamMemberAvatar';
import {
  contextCompressionElapsedText,
  contextCompressionStageText,
  contextCompressionTeamTitle,
  contextCompressionTerminalText,
  formatCompressionResultMetric,
} from '../../utils/contextCompression';
import {
  useContextCompressionElapsed,
  useMonotonicCompressionPercent,
} from '../../hooks/useCompressionElapsed';
import { getSkillAvatar } from '../../utils/skillAvatar';
import teamIcon from '../../assets/team.svg';
import FrameTimeIcon from '../../assets/work-mode/frame-time.svg?react';
import { LoadingSpinner } from '../ui/LoadingSpinner/LoadingSpinner';

import BackIcon from '../../assets/back.svg?react';
import { MemberListItem } from './MemberListItem';
import { MemberOverviewCard } from './MemberOverviewCard';
import { ProcessListCard } from './ProcessListCard';
import { MemberTaskListBar, MemberTaskListPanel } from './MemberTaskList';
import {
  buildProcessItems,
  buildTaskMap,
  getMemberAvatarIdentity,
  getMemberAvatarKey,
  getMemberDisplayName,
  getMemberExpertHint,
  getMemberStatusKey,
  latestUserPrompt,
  mergeUniqueMessages,
  type TeamDetailTab,
  type TeamMember,
} from './shared';
import {
  AlertTriangle,
  CheckCircle2,
  CircleAlert,
  ClipboardList,
  Hand,
  List as ListIcon,
  MessagesSquare,
  LoaderCircle,
  RotateCcw,
  Send,
  Undo2,
  X,
  XCircle,
  type LucideIcon,
} from 'lucide-react';
import {
  buildGroupChatItems,
  collectTimelineTitles,
  inferLegacyHandoff,
  type GroupChatItem,
  type TeamHandoff,
  type TeamTaskTimelineEntry,
} from './groupChatTimeline';
import { groupByWorkflowRun, type WorkflowRunGroup } from './runGrouping';
import { isWorkflowRunEnded, type WorkflowStatus } from './workflowTypes';
import { RunGroupHeader } from './RunGroupHeader';
import { ChatTimelineList } from '../ChatPanel/MessageList';
import { MemberChatComposer } from './MemberChatComposer';
import { buildMemberConversationItems, escapeInlineMentions, type PendingMemberChatMessage } from './memberConversation';
import { readMemberDetailViewMode, writeMemberDetailViewMode, type MemberDetailViewMode } from './memberDetailViewMode';
import { isReachableTeamMemberStatus } from '../../features/teamMemberDeparture';
import { selectMemberExecutionEvents } from '../../features/teamMemberExecutionMerge';
import { generateUuidV4 } from '../../utils/uuid';

type TeamMembersPanelProps = {
  variant: 'compact' | 'expanded';
  members: TeamMember[];
  tasks?: SessionTeamTask[];
  connectionPresentation?: TeamConnectionPresentation | null;
  selectedMemberId?: string;
  selectedMember?: TeamMember | null;
  activeDetailTab?: TeamDetailTab;
  historyMessages?: Message[];
  onSelectMember?: (memberId: string) => void;
  onMemberClick?: (memberId: string) => void;
  onDetailTabChange?: (tab: TeamDetailTab) => void;
  onExpand?: () => void;
  /** 成员对话模式输入栏的发送通道；未提供时对话模式只读。 */
  onSendMemberMessage?: (memberId: string, text: string) => Promise<boolean>;
};

type GroupMessageItem = { message: Message; event: ParsedTeamEvent };

const EMPTY_TIMELINE: TeamTaskTimelineEntry[] = [];
const EMPTY_MESSAGES: Message[] = [];
const EMPTY_PENDING: PendingMemberChatMessage[] = [];

type TeamQuotaSnapshot = {
  teams?: { used?: number; limit?: number };
  org?: { used?: number; limit?: number };
};

function useTeamQuotaLabel(): string {
  const { t } = useTranslation();
  const [label, setLabel] = useState('');
  useEffect(() => {
    let cancelled = false;
    void webRequest<TeamQuotaSnapshot>('team.quota.get', {})
      .then((quota) => {
        if (cancelled || !quota?.teams) return;
        const teams = t('team.quotaUsage', {
          used: quota.teams.used ?? 0,
          // INT32_MAX = 不限制：用户面显示文案而非数字（D-20261225-1743）。
          limit:
            quota.teams.limit === TEAM_QUOTA_INT32_MAX
              ? t('team.unlimited')
              : quota.teams.limit ?? 0,
        });
        setLabel(teams);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [t]);
  return label;
}

function getGroupMemberIds(members: TeamMember[]): string[] {
  return members.map((member) => member.member_id).filter((memberId) => !isTeamLeaderMember(memberId));
}

function isGroupMessageItem(item: { message: Message; event: ParsedTeamEvent | null }): item is GroupMessageItem {
  // P2P-to-user stays visible here. Plain Leader output is shown in this Team's chat instead.
  return item.event !== null && !item.event.isLeaderToUser;
}

function getGroupMessageTime(item: GroupMessageItem): number {
  return item.event.timestamp || Date.parse(item.message.timestamp) || 0;
}

function buildGroupMessageItems(historyMessages: Message[], messages: Message[]): GroupMessageItem[] {
  return mergeUniqueMessages(historyMessages.concat(messages))
    .map((message) => ({ message, event: parseTeamEventMessage(message) }))
    .filter(isGroupMessageItem)
    .sort((a, b) => getGroupMessageTime(a) - getGroupMessageTime(b));
}

function normalizeMemberKey(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[\s_-]+/g, '');
}

function isLeaderMember(member: TeamMember, leaderIds: string[]): boolean {
  const memberKeys = [member.member_id, member.name || ''].map(normalizeMemberKey);
  return (
    isTeamLeaderMember(member.member_id) ||
    member.mode === 'leader' ||
    member.mode === 'team_leader' ||
    leaderIds.some((leaderId) => memberKeys.includes(normalizeMemberKey(leaderId)))
  );
}

function normalizeFinalEventContent(content?: string): string {
  return (content || '').replace(/\s+/g, ' ').trim();
}

function dedupeFinalEvents(events: TeamMemberExecutionEvent[]): TeamMemberExecutionEvent[] {
  const deduped: TeamMemberExecutionEvent[] = [];
  for (const event of events) {
    const normalizedContent = normalizeFinalEventContent(event.content);
    const duplicate = deduped.some(
      (item) =>
        item.member_id === event.member_id &&
        normalizeFinalEventContent(item.content) === normalizedContent &&
        Math.abs((item.timestamp || 0) - (event.timestamp || 0)) <= 60_000,
    );
    if (!duplicate) {
      deduped.push(event);
    }
  }
  return deduped;
}

export function TeamMembersPanel({
  variant,
  members,
  tasks = [],
  connectionPresentation = null,
  selectedMemberId = '',
  selectedMember = null,
  activeDetailTab = 'members',
  historyMessages = [],
  onSelectMember,
  onMemberClick,
  onDetailTabChange,
  onSendMemberMessage,
}: TeamMembersPanelProps) {
  const { t } = useTranslation();
  const quotaLabel = useTeamQuotaLabel();
  const activeSessionId = useOrganizationConversationKey(useChatStore((s) => s.activeSessionId));
  const messages = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.messages ?? []);
  const teamLeaderMemberIds = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamLeaderMemberIds ?? []);
  const teamTaskTimeline = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamTaskTimeline ?? EMPTY_TIMELINE);
  const taskTitles = useMemo(() => {
    const titles = collectTimelineTitles(teamTaskTimeline);
    tasks.forEach((task) => {
      if (task.title) titles.set(task.task_id, task.title);
    });
    return titles;
  }, [tasks, teamTaskTimeline]);
  const groupItems = useMemo(
    () =>
      buildGroupChatItems(
        buildGroupMessageItems(historyMessages, messages).map((item) => {
          const timestamp = getGroupMessageTime(item);
          const { event } = item;
          // 老历史的模板交接没有 handoff 字段，按同成员 task.started 推断交接的是哪个任务。
          const needsInference = !event.handoff && !event.content.trim() && event.isP2P;
          const handoff = needsInference ? inferLegacyHandoff(event.toMember, timestamp, teamTaskTimeline) : undefined;
          return { message: handoff ? { ...item, event: { ...event, handoff } } : item, timestamp };
        }),
        teamTaskTimeline,
      ),
    [historyMessages, messages, teamTaskTimeline],
  );
  const groupMemberNames = [t('team.leader'), ...getGroupMemberIds(members).map(getMemberDisplayName)].join(
    t('team.memberSeparator'),
  );
  // 群聊头像：文字取本地化群聊名的首字符（getSkillAvatar 的配色也按同一名字哈希），随语言切换
  const groupAvatar = getSkillAvatar(t('team.groupChat'));
  const visibleMembers = useMemo(
    () => members.filter((member) => !isLeaderMember(member, teamLeaderMemberIds)),
    [members, teamLeaderMemberIds],
  );
  const visibleSelectedMember = useMemo(() => {
    const id = selectedMember?.member_id || selectedMemberId;
    if (!id) return null;
    return visibleMembers.find((member) => member.member_id === id) || null;
  }, [selectedMember?.member_id, selectedMemberId, visibleMembers]);
  const memberTaskProgress = useMemo(() => {
    const progress: Record<string, { completed: number; total: number }> = {};
    visibleMembers.forEach((member) => {
      const memberTasks = tasks.filter((task) => task.assignee === member.member_id);
      const completed = memberTasks.filter((task) => task.status === 'completed').length;
      progress[member.member_id] = { completed, total: memberTasks.length };
    });
    return progress;
  }, [tasks, visibleMembers]);
  // 镜像的 swarmflow worker 按 run 分组展示；真实队友（无 workflow_run_id）平铺。
  const workflowRuns = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.workflowRuns ?? []);
  const memberRunGroups = useMemo(
    () => groupByWorkflowRun(visibleMembers, workflowRuns),
    [visibleMembers, workflowRuns],
  );

  if (variant === 'compact') {
    return (
      <div
        className="flex flex-1 flex-col overflow-hidden rounded-b-lg bg-card min-h-0 px-3"
        data-testid="team-area-members-panel"
        data-variant="compact"
      >
        <div
          className="flex w-full shrink-0 items-center justify-between bg-card px-4 py-3 border-border"
          data-testid="team-area-members-header"
        >
          <div className="flex items-center gap-2">
            <img src={teamIcon} alt="" className="h-4 w-4 text-text-muted" />
            <span className="text-sm font-medium text-text" data-testid="team-area-members-count">
              {t('team.members')} ({visibleMembers.length})
            </span>
            {quotaLabel ? (
              <span className="text-xs text-text-muted" data-testid="team-area-quota">
                {quotaLabel}
              </span>
            ) : null}
          </div>
        </div>
        <div className="flex-1 space-y-2 overflow-y-auto px-4 py-3" data-testid="team-area-members-list">
          {visibleMembers.length === 0 ? (
            <div className="py-8 text-center text-xs text-text-muted" data-testid="team-area-members-empty">
              {t('team.noMemberData')}
            </div>
          ) : (
            <MemberRunGroupedList
              ungrouped={memberRunGroups.ungrouped}
              groups={memberRunGroups.groups}
              renderRow={(member) => (
                <MemberListItem
                  key={member.member_id}
                  member={member}
                  compact
                  showIdleStatus={shouldPresentTeamMemberIdle(member.member_id, member.status, connectionPresentation)}
                  taskProgress={memberTaskProgress[member.member_id]}
                  onClick={() => onMemberClick?.(member.member_id)}
                />
              )}
            />
          )}
        </div>
      </div>
    );
  }

  return (
    <div
      className="flex min-w-0 flex-1 overflow-x-auto overflow-y-hidden"
      data-testid="team-area-members-panel"
      data-variant="expanded"
    >
      <aside
        className="w-[clamp(144px,38%,240px)] shrink-0 overflow-y-auto border-r border-border bg-card"
        data-testid="team-area-members-sidebar"
      >
        <div className="px-[24px] pt-[24px]">
          <DetailTabSwitch activeTab={activeDetailTab} onChange={onDetailTabChange} />
        </div>

        <div className="space-y-3 px-[24px] py-4" data-testid="team-area-members-sidebar-list">
          {activeDetailTab === 'group' ? (
            <div
              className="flex w-full items-center gap-3 rounded-md border border-transparent bg-[var(--color-tool-tab-active-bg)] px-[8px] py-[9px] text-left"
              data-testid="team-area-member-item"
              data-variant="group-chat"
            >
              <div className="relative shrink-0" data-testid="team-area-member-item-avatar">
                <span
                  className="flex h-8 w-8 items-center justify-center overflow-hidden rounded-full text-sm font-semibold"
                  style={groupAvatar.style}
                >
                  {groupAvatar.firstChar}
                </span>
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate text-sm font-semibold text-text" data-testid="team-area-member-item-name">
                    {t('team.groupChat')}
                  </span>
                </div>
                <div
                  className="mt-0.5 truncate text-xs text-[var(--color-text-secondary-on-muted)]"
                  data-testid="team-area-member-item-id"
                >
                  {groupMemberNames}
                </div>
              </div>
            </div>
          ) : visibleMembers.length === 0 ? (
            <div className="py-10 text-center text-sm text-text-muted" data-testid="team-area-members-sidebar-empty">
              {t('team.noMemberData')}
            </div>
          ) : (
            <MemberRunGroupedList
              ungrouped={memberRunGroups.ungrouped}
              groups={memberRunGroups.groups}
              renderRow={(member) => (
                <MemberListItem
                  key={member.member_id}
                  member={member}
                  selected={visibleSelectedMember?.member_id === member.member_id}
                  showIdleStatus={shouldPresentTeamMemberIdle(member.member_id, member.status, connectionPresentation)}
                  onClick={() => onSelectMember?.(member.member_id)}
                />
              )}
            />
          )}
        </div>
      </aside>

      {activeDetailTab === 'group' ? (
        <GroupChatDetail items={groupItems} taskTitles={taskTitles} />
      ) : visibleSelectedMember ? (
        <MemberTaskDetail
          member={visibleSelectedMember}
          tasks={tasks}
          connectionPresentation={connectionPresentation}
          historyMessages={historyMessages}
          onBack={() => onSelectMember?.('')}
          onSendMessage={onSendMemberMessage}
        />
      ) : (
        <MemberOverviewPanel
          members={visibleMembers}
          tasks={tasks}
          connectionPresentation={connectionPresentation}
          historyMessages={historyMessages}
          onMemberClick={(memberId) => onSelectMember?.(memberId)}
        />
      )}
    </div>
  );
}

function DetailTabSwitch({
  activeTab,
  onChange,
}: {
  activeTab: TeamDetailTab;
  onChange?: (tab: TeamDetailTab) => void;
}) {
  const { t } = useTranslation();

  return (
    <div
      className="grid grid-cols-2 rounded-md bg-[var(--color-tag-neutral-surface)] p-1 text-sm"
      data-testid="team-area-detail-tab-switch"
    >
      <button
        type="button"
        data-testid="team-area-detail-tab-members"
        className={`h-8 rounded text-center  ${activeTab === 'members' ? 'bg-card font-semibold text-text shadow-sm' : 'font-semibold text-[var(--color-text-secondary)] hover:text-text'}`}
        onClick={() => onChange?.('members')}
      >
        {t('team.detailTabs.members')}
      </button>
      <button
        type="button"
        data-testid="team-area-detail-tab-group"
        className={`h-8 rounded text-center  ${activeTab === 'group' ? 'bg-card font-semibold text-text shadow-sm' : 'font-semibold text-[var(--color-text-secondary)] hover:text-text'}`}
        onClick={() => onChange?.('group')}
      >
        {t('team.detailTabs.group')}
      </button>
    </div>
  );
}

function GroupChatDetail({ items, taskTitles }: { items: GroupChatItem<GroupMessageItem>[]; taskTitles: Map<string, string> }) {
  const { t } = useTranslation();
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const userScrolledUpRef = useRef(false);

  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el || userScrolledUpRef.current) {
      return;
    }
    el.scrollTop = el.scrollHeight;
  }, [items.length]);

  const handleScroll = () => {
    const el = scrollContainerRef.current;
    if (!el) return;
    userScrolledUpRef.current = el.scrollHeight - el.scrollTop - el.clientHeight >= 40;
  };

  return (
    <section className="flex min-w-0 flex-1 flex-col bg-card" data-testid="team-area-group-chat">
      <div
        ref={scrollContainerRef}
        className="team-group-chat-message-list min-h-0 flex-1 overflow-y-auto px-7 py-6"
        onScroll={handleScroll}
        data-testid="team-area-group-chat-message-list"
      >
        {items.length === 0 ? (
          <div
            className="flex h-full items-center justify-center text-sm text-text-muted"
            data-testid="team-area-group-chat-empty"
          >
            {t('team.noGroupMessages')}
          </div>
        ) : (
          <div className="mx-auto max-w-[820px] space-y-5">
            {items.map((item, index) =>
              item.kind === 'message' ? (
                <GroupChatMessage
                  key={`${item.message.message.id}-${item.message.event.timestamp ?? index}`}
                  event={item.message.event}
                  taskTitles={taskTitles}
                />
              ) : (
                <GroupChatTaskEventRow key={item.entries[0].id} type={item.type} entries={item.entries} taskTitles={taskTitles} />
              ),
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function GroupChatMessage({ event, taskTitles }: { event: ParsedTeamEvent; taskTitles: Map<string, string> }) {
  const { t } = useTranslation();
  const displayName = getMemberDisplayName(event.fromMember);
  const isUser = isUserMember(event.fromMember);

  // 模板交接消息正文为空；老历史里的这类消息没有 handoff 字段，退化为通用调度行，
  // 也比一个只有 @ 的空白气泡强。
  if (!event.content.trim() && (event.handoff || event.isP2P || event.isBroadcast)) {
    return <GroupChatHandoffRow event={event} handoff={event.handoff ?? { kind: 'other' }} taskTitles={taskTitles} />;
  }

  return (
    <div className={`flex items-start gap-3 ${isUser ? 'justify-end' : ''}`}>
      {!isUser && <TeamMemberAvatar member={event.fromMember} className="h-8 w-8" />}
      <div className={`min-w-0 ${isUser ? 'max-w-[72%] text-right' : 'flex-1'}`}>
        <div
          className="pb-2 text-base font-semibold leading-7 text-text"
          data-testid="team-area-group-chat-message-sender"
        >
          {displayName}
        </div>
        <div
          className={`text-sm leading-6 text-text ${isUser ? 'inline-block rounded-lg bg-accent-subtle px-3 py-2 text-left' : ''}`}
        >
          {event.isP2P && event.toMember && (
            <span
              className="team-event-group-chip team-event-group-chip--p2p"
              data-testid="team-area-group-chat-message-p2p-chip"
            >
              @{getMemberDisplayName(event.toMember)}
            </span>
          )}
          {event.isBroadcast && (
            <span
              className="team-event-group-chip team-event-group-chip--broadcast"
              data-testid="team-area-group-chat-message-broadcast-chip"
            >
              @{t('team.allMembers')}
            </span>
          )}
          <MessageDeliveryInfo event={event} />
          <MarkdownMessageBody
            content={event.content}
            className="team-message-markdown team-message-markdown--inline"
          />
        </div>
      </div>
      {isUser && <TeamMemberAvatar member={event.fromMember} className="h-8 w-8" />}
    </div>
  );
}

function resolveTaskTitle(taskId: string | undefined, taskTitles: Map<string, string>, fallback?: string): string {
  if (!taskId) return fallback || '';
  return taskTitles.get(taskId) || fallback || '';
}

function GroupChatTaskRef({ taskId, title }: { taskId?: string; title?: string }) {
  const { t } = useTranslation();
  if (!taskId && !title) return null;
  return (
    <span className="min-w-0 truncate text-text" title={taskId} data-testid="team-area-group-chat-task-ref">
      「{title || t('team.groupChatTimeline.taskFallback', { id: taskId })}」
    </span>
  );
}

/** 系统行外框：与消息正文列左对齐（头像 32px + 间距 12px），弱化为辅助信息。 */
function GroupChatSystemRow({
  icon: Icon,
  testId,
  variant,
  children,
}: {
  icon: LucideIcon;
  testId: string;
  variant: string;
  children: ReactNode;
}) {
  return (
    <div
      className="flex min-w-0 items-center gap-1.5 pl-11 text-xs leading-5 text-text-muted"
      data-testid={testId}
      data-variant={variant}
    >
      <Icon size={13} className="shrink-0" aria-hidden="true" />
      {children}
    </div>
  );
}

function handoffLabel(t: TFunction, handoff: TeamHandoff): string {
  if (handoff.kind === 'rework' && handoff.max_rounds) {
    return t('team.groupChatTimeline.handoff.rework_with_limit', { max: handoff.max_rounds });
  }
  return t(`team.groupChatTimeline.handoff.${handoff.kind}`, {
    defaultValue: t('team.groupChatTimeline.handoff.other'),
  });
}

/**
 * 调度器以 leader 身份投递的模板交接消息（content 为空，正文在收件人投递时才渲染），
 * 在群聊里渲染成一行调度系统消息，而不是 leader 的空白聊天气泡。
 */
function GroupChatHandoffRow({
  event,
  handoff,
  taskTitles,
}: {
  event: ParsedTeamEvent;
  handoff: TeamHandoff;
  taskTitles: Map<string, string>;
}) {
  const { t } = useTranslation();
  const target = event.isBroadcast ? t('team.allMembers') : event.toMember ? getMemberDisplayName(event.toMember) : '';

  return (
    <GroupChatSystemRow icon={Send} testId="team-area-group-chat-handoff" variant={handoff.kind}>
      <span className="shrink-0">{t('team.groupChatTimeline.scheduler')}</span>
      {target && (
        <span className="team-event-group-chip team-event-group-chip--p2p shrink-0 !mr-0">@{target}</span>
      )}
      <span className="shrink-0 font-medium text-text">{handoffLabel(t, handoff)}</span>
      <GroupChatTaskRef
        taskId={handoff.task_id}
        title={resolveTaskTitle(handoff.task_id, taskTitles, handoff.task_title)}
      />
    </GroupChatSystemRow>
  );
}

const TASK_EVENT_ICONS: Record<string, LucideIcon> = {
  'team.task.created': ClipboardList,
  'team.task.claimed': Hand,
  'team.task.submitted_for_review': Send,
  'team.task.verified': CheckCircle2,
  'team.task.revision_requested': RotateCcw,
  'team.task.completed': CheckCircle2,
  'team.task.cancelled': XCircle,
  'team.task.released': Undo2,
  'team.task.revoked': Undo2,
};

/** 有执行者的事件：有成员时写「成员 + 动作」，没有时退回被动句。 */
const ACTOR_TASK_EVENTS = new Set(['team.task.claimed', 'team.task.submitted_for_review', 'team.task.completed']);

function GroupChatTaskEventRow({
  type,
  entries,
  taskTitles,
}: {
  type: string;
  entries: TeamTaskTimelineEntry[];
  taskTitles: Map<string, string>;
}) {
  const { t } = useTranslation();
  const action = type.replace(/^team\.task\./, '');
  const icon = TASK_EVENT_ICONS[type] ?? ClipboardList;

  if (type === 'team.task.created') {
    const titles = entries.map((entry) => resolveTaskTitle(entry.task_id, taskTitles, entry.title) || entry.task_id);
    return (
      <GroupChatSystemRow icon={icon} testId="team-area-group-chat-task-event" variant={action}>
        <span className="shrink-0">{t('team.leader')}</span>
        <span className="shrink-0">
          {entries.length > 1
            ? t('team.groupChatTimeline.taskEvents.createdMany', { count: entries.length })
            : t('team.groupChatTimeline.taskEvents.created')}
        </span>
        <span className="min-w-0 truncate text-text" title={titles.join('\n')}>
          {titles.map((title) => `「${title}」`).join('')}
        </span>
      </GroupChatSystemRow>
    );
  }

  const entry = entries[0];
  const member = entry.member_id ? getMemberDisplayName(entry.member_id) : '';
  const hasActor = ACTOR_TASK_EVENTS.has(type) && Boolean(member);
  let text: string;
  if (hasActor) {
    text = t(`team.groupChatTimeline.taskEvents.${action}`);
  } else if (ACTOR_TASK_EVENTS.has(type)) {
    text = t(`team.groupChatTimeline.taskEvents.${action}Passive`);
  } else {
    text = t(`team.groupChatTimeline.taskEvents.${action}`);
  }

  return (
    <GroupChatSystemRow icon={icon} testId="team-area-group-chat-task-event" variant={action}>
      {hasActor && <span className="shrink-0">{member}</span>}
      <span className="shrink-0">{text}</span>
      <GroupChatTaskRef taskId={entry.task_id} title={resolveTaskTitle(entry.task_id, taskTitles, entry.title)} />
    </GroupChatSystemRow>
  );
}

function MemberOverviewPanel({
  members,
  tasks,
  connectionPresentation,
  historyMessages,
  onMemberClick,
}: {
  members: TeamMember[];
  tasks: SessionTeamTask[];
  connectionPresentation: TeamConnectionPresentation | null;
  historyMessages?: Message[];
  onMemberClick: (memberId: string) => void;
}) {
  const { t } = useTranslation();

  return (
    <section className="flex min-w-0 flex-1 flex-col bg-card" data-testid="team-area-member-overview">
      <div
        className="min-h-0 flex-1 overflow-y-auto px-6 pt-6 pb-[48px] [scrollbar-gutter:stable]"
        data-testid="team-area-member-overview-body"
      >
        {members.length === 0 ? (
          <div className="py-12 text-center text-sm text-text-muted" data-testid="team-area-member-overview-empty">
            {t('team.noMemberData')}
          </div>
        ) : (
          <div className="flex flex-col gap-4" data-testid="team-area-member-overview-grid">
            {members.map((member, index) => (
              <TeamMemberOverviewCard
                key={member.member_id}
                member={member}
                sequence={index + 1}
                tasks={tasks}
                connectionPresentation={connectionPresentation}
                historyMessages={historyMessages}
                onClick={() => onMemberClick(member.member_id)}
              />
            ))}
          </div>
        )}
      </div>
    </section>
  );
}

const TeamMemberOverviewCard = memo(function TeamMemberOverviewCard({
  member,
  sequence,
  tasks,
  connectionPresentation,
  historyMessages = [],
  onClick,
}: {
  member: TeamMember;
  sequence: number;
  tasks?: SessionTeamTask[];
  connectionPresentation: TeamConnectionPresentation | null;
  historyMessages?: Message[];
  onClick?: () => void;
}) {
  const { t } = useTranslation();
  const activeSessionId = useOrganizationConversationKey(useChatStore((s) => s.activeSessionId));
  const todos = useTodoStore((s) => s.runtimes[activeSessionId ?? '']?.todos ?? []);
  const teamTaskEvents = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamTaskEvents ?? []);
  const teamMemberExecutionEvents = useSessionStore(
    (s) => selectMemberExecutionEvents(s.runtimes[activeSessionId ?? '']?.teamMemberExecutionStore, member.member_id),
  );
  const messages = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.messages ?? []);

  const processMessages = useMemo(
    () => mergeUniqueMessages([...historyMessages, ...messages]),
    [historyMessages, messages],
  );
  const prompt = useMemo(() => latestUserPrompt(messages), [messages]);
  const memberTasks = useMemo(
    () => buildTaskMap(member.member_id, todos, teamTaskEvents, prompt, tasks ?? []),
    [member.member_id, prompt, tasks, teamTaskEvents, todos],
  );
  const processItems = useMemo(
    () =>
      buildProcessItems(member.member_id, memberTasks, teamTaskEvents, processMessages, teamMemberExecutionEvents, t),
    [member.member_id, memberTasks, processMessages, t, teamMemberExecutionEvents, teamTaskEvents],
  );

  const displayName = getMemberDisplayName(member);
  const statusKey = getMemberStatusKey(member);
  const isRunning = statusKey === 'running';
  const showIdleStatus = shouldPresentTeamMemberIdle(member.member_id, member.status, connectionPresentation);
  const statusIcon = isRunning && !showIdleStatus ? (
    <LoadingSpinner />
  ) : (
    <FrameTimeIcon className="w-4 h-4 shrink-0 text-text-meta" />
  );

  return (
    <MemberOverviewCard
      memberId={member.member_id}
      avatarKey={getMemberAvatarKey(member)}
      avatarIdentity={getMemberAvatarIdentity(member)}
      displayName={displayName}
      expertHint={getMemberExpertHint(member)}
      sequence={sequence}
      statusIcon={statusIcon}
      onClick={onClick}
      items={processItems}
    />
  );
});

function MemberTaskDetail({
  member,
  tasks = [],
  connectionPresentation = null,
  historyMessages = [],
  onBack,
  onSendMessage,
}: {
  member: TeamMember;
  tasks?: SessionTeamTask[];
  connectionPresentation?: TeamConnectionPresentation | null;
  historyMessages?: Message[];
  onBack?: () => void;
  onSendMessage?: (memberId: string, text: string) => Promise<boolean>;
}) {
  const { t } = useTranslation();
  const [viewMode, setViewMode] = useState<MemberDetailViewMode>(() => readMemberDetailViewMode());
  const toggleViewMode = () => {
    setViewMode((current) => {
      const next: MemberDetailViewMode = current === 'chat' ? 'list' : 'chat';
      writeMemberDetailViewMode(next);
      return next;
    });
  };
  const [taskListExpanded, setTaskListExpanded] = useState(false);
  const [expandedProcessIds, setExpandedProcessIds] = useState<Set<string>>(new Set());
  const footerRef = useRef<HTMLDivElement>(null);
  // 任务列表卡片（popup）展开时：点击外部收起
  useEffect(() => {
    if (!taskListExpanded) return;
    const handlePointerDown = (event: MouseEvent) => {
      if (!footerRef.current?.contains(event.target as Node)) setTaskListExpanded(false);
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
    };
  }, [taskListExpanded]);
  const activeSessionId = useOrganizationConversationKey(useChatStore((s) => s.activeSessionId));
  const todos = useTodoStore((s) => s.runtimes[activeSessionId ?? '']?.todos ?? []);
  const teamTaskEvents = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamTaskEvents ?? []);
  const teamMemberExecutionEvents = useSessionStore(
    (s) => selectMemberExecutionEvents(s.runtimes[activeSessionId ?? '']?.teamMemberExecutionStore, member.member_id),
  );
  const teamMemberContextCompression = useSessionStore(
    (s) => s.runtimes[activeSessionId ?? '']?.teamMemberContextCompression ?? {},
  );
  const clearTeamMemberContextCompressionStatus = useSessionStore((s) => s.clearTeamMemberContextCompressionStatus);
  const messages = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.messages ?? []);
  const processMessages = useMemo(
    () => mergeUniqueMessages([...historyMessages, ...messages]),
    [historyMessages, messages],
  );
  const prompt = useMemo(() => latestUserPrompt(messages), [messages]);
  const memberTasks = useMemo(
    () => buildTaskMap(member.member_id, todos, teamTaskEvents, prompt, tasks),
    [member.member_id, prompt, tasks, teamTaskEvents, todos],
  );
  const processItems = useMemo(
    () =>
      buildProcessItems(member.member_id, memberTasks, teamTaskEvents, processMessages, teamMemberExecutionEvents, t),
    [member.member_id, memberTasks, processMessages, t, teamMemberExecutionEvents, teamTaskEvents],
  );
  const finalEvents = useMemo(
    () =>
      dedupeFinalEvents(
        teamMemberExecutionEvents.filter(
          (event) => event.member_id === member.member_id && event.kind === 'final' && event.title !== '成员回复',
        ),
      ).sort((a, b) => a.timestamp - b.timestamp),
    [member.member_id, teamMemberExecutionEvents],
  );
  const displayName = getMemberDisplayName(member);
  const contextCompressionState = teamMemberContextCompression[member.member_id];

  useEffect(() => {
    setTaskListExpanded(false);
    setExpandedProcessIds(new Set());
  }, [member.member_id]);

  const toggleProcess = (itemId: string) => {
    setExpandedProcessIds((prev) => {
      const next = new Set(prev);
      if (next.has(itemId)) next.delete(itemId);
      else next.add(itemId);
      return next;
    });
  };

  const footer = (
    <div ref={footerRef} className="relative shrink-0 border-t border-border bg-card">
      <TeamMemberContextCompressionBar
        state={contextCompressionState}
        onClose={() => {
          if (activeSessionId) {
            clearTeamMemberContextCompressionStatus(activeSessionId, member.member_id);
          }
        }}
      />
      {memberTasks.length > 0 ? (
        <div data-testid="team-area-member-detail-footer">
          <MemberTaskListBar
            tasks={memberTasks}
            expanded={taskListExpanded}
            onToggle={() => setTaskListExpanded((expanded) => !expanded)}
          />
          {taskListExpanded && <MemberTaskListPanel tasks={memberTasks} />}
        </div>
      ) : null}
    </div>
  );

  return (
    <section className="flex min-w-0 flex-1 flex-col bg-card" data-testid="team-area-member-task-detail">
      <div className="flex shrink-0 items-center gap-2 bg-card pl-4 pt-6" data-testid="team-area-member-detail-section">
        {onBack && (
          <button
            type="button"
            onClick={onBack}
            className="flex items-center text-sm text-text-muted hover:text-text"
            data-testid="team-area-member-detail-back"
          >
            <BackIcon className="text-text" />
          </button>
        )}
        <div className="min-w-0 flex-1 truncate text-sm font-semibold text-text" data-testid="team-area-member-detail-title">
          {viewMode === 'chat'
            ? t('team.memberChat.title', { member: displayName })
            : t('team.memberTasksTitle', { member: displayName })}
        </div>
        <button
          type="button"
          onClick={toggleViewMode}
          className="mr-4 flex h-7 shrink-0 items-center gap-1 rounded-md px-2 text-xs text-text-muted hover:bg-[var(--color-tag-neutral-surface)] hover:text-text"
          title={viewMode === 'chat' ? t('team.memberChat.switchToList') : t('team.memberChat.switchToChat')}
          aria-label={viewMode === 'chat' ? t('team.memberChat.switchToList') : t('team.memberChat.switchToChat')}
          aria-pressed={viewMode === 'chat'}
          data-testid="team-area-member-detail-view-toggle"
          data-variant={viewMode}
        >
          {viewMode === 'chat' ? <ListIcon size={14} /> : <MessagesSquare size={14} />}
          <span>{viewMode === 'chat' ? t('team.memberChat.listMode') : t('team.memberChat.chatMode')}</span>
        </button>
      </div>

      {viewMode === 'chat' ? (
        <MemberConversation
          member={member}
          connectionPresentation={connectionPresentation}
          sessionKey={activeSessionId ?? ''}
          messages={processMessages}
          executionEvents={teamMemberExecutionEvents}
          onSendMessage={onSendMessage}
          footer={footer}
        />
      ) : (
        <div
          className="member-detail-body min-h-0 flex-1 overflow-y-auto px-12 pt-[26px] pb-7"
          data-testid="team-area-member-detail-body"
        >
          <ProcessListCard items={processItems} expandedIds={expandedProcessIds} onToggle={toggleProcess} />
          <FinalSummaryList events={finalEvents} />
        </div>
      )}

      {viewMode === 'chat' ? null : footer}
    </section>
  );
}

/**
 * 成员对话模式：复用主对话时间线（ChatTimelineList + MessageItem + 工具组卡片）渲染
 * 该成员收发的消息、工具调用与最终回复；底部输入栏以 user 身份 @ 该成员。
 */
function MemberConversation({
  member,
  connectionPresentation = null,
  sessionKey,
  messages,
  executionEvents,
  onSendMessage,
  footer,
}: {
  member: TeamMember;
  connectionPresentation?: TeamConnectionPresentation | null;
  sessionKey: string;
  messages: Message[];
  executionEvents: TeamMemberExecutionEvent[];
  onSendMessage?: (memberId: string, text: string) => Promise<boolean>;
  /** 上下文压缩状态与任务列表条，放在消息区和输入栏之间。 */
  footer?: ReactNode;
}) {
  const { t } = useTranslation();
  const memberId = member.member_id;
  const [pendingByMember, setPendingByMember] = useState<Record<string, PendingMemberChatMessage[]>>({});
  const pending = pendingByMember[memberId] ?? EMPTY_PENDING;
  // 断连或运行时不可用时，成员卡片已按空闲展示，对话里的无结果工具调用也不能继续显示执行中。
  const memberRunning = isTeamMemberPresentedRunning(
    getMemberStatusKey(member) === 'running',
    member.member_id,
    member.status,
    connectionPresentation,
  );
  const items = useMemo(
    () => buildMemberConversationItems({ memberId, messages, executionEvents, pending, memberRunning, t }),
    [executionEvents, memberId, memberRunning, messages, pending, t],
  );
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const userScrolledUpRef = useRef(false);

  useEffect(() => {
    userScrolledUpRef.current = false;
  }, [memberId]);

  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el || userScrolledUpRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [items, memberId]);

  const handleScroll = () => {
    const el = scrollContainerRef.current;
    if (!el) return;
    userScrolledUpRef.current = el.scrollHeight - el.scrollTop - el.clientHeight >= 40;
  };

  const reachable = isReachableTeamMemberStatus(member.status);
  const displayName = getMemberDisplayName(member);
  const send = async (text: string): Promise<boolean> => {
    if (!onSendMessage) return false;
    const entry: PendingMemberChatMessage = { id: generateUuidV4(), content: escapeInlineMentions(text.trim()), sentAt: Date.now() };
    userScrolledUpRef.current = false;
    setPendingByMember((prev) => ({ ...prev, [memberId]: [...(prev[memberId] ?? []), entry] }));
    const sent = await onSendMessage(memberId, text);
    if (!sent) {
      setPendingByMember((prev) => ({
        ...prev,
        [memberId]: (prev[memberId] ?? []).filter((item) => item.id !== entry.id),
      }));
    }
    return sent;
  };

  return (
    <>
      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className="member-chat-body min-h-0 flex-1 overflow-y-auto px-8 pt-5 pb-4"
        data-testid="team-area-member-chat-body"
      >
        {items.length === 0 ? (
          <div className="flex h-full items-center justify-center text-sm text-text-muted" data-testid="team-area-member-chat-empty">
            {t('team.memberChat.empty', { member: displayName })}
          </div>
        ) : (
          <div className="mx-auto max-w-[860px]">
            <ChatTimelineList
              messages={EMPTY_MESSAGES}
              workItems={items}
              sessionId={`team-member-chat:${sessionKey}:${memberId}`}
              virtualized={false}
              mode="team"
            />
          </div>
        )}
      </div>
      {footer}
      {onSendMessage ? (
        <MemberChatComposer
          memberName={displayName}
          disabled={!reachable}
          disabledReason={t('team.memberChat.unreachable', { member: displayName })}
          onSend={send}
        />
      ) : null}
    </>
  );
}

function TeamMemberContextCompressionBar({
  state,
  onClose,
}: {
  state?: TeamMemberContextCompressionState;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const runtime = state?.runtime;
  const summary = state?.summary;
  const runningElapsedSeconds = useContextCompressionElapsed(runtime);
  const progressPercent = useMonotonicCompressionPercent({
    runKey: runtime?.operationId || runtime?.startedAt,
    status: runtime?.status,
    progress: runtime?.progress,
    processor: runtime?.processor,
    elapsedSeconds: runningElapsedSeconds,
    beforeTokens: runtime?.beforeTokens ?? runtime?.progress?.targetTokens,
  });
  const summaryItems = (summary?.summaries ?? []).filter(Boolean);
  const showSummaryDetails = summaryItems.length > 0;

  if (!runtime?.summary && !showSummaryDetails) {
    return null;
  }

  const status = runtime?.status;
  const isRunning = status === 'running';
  const isCompleted = status === 'completed';
  const isFailed = status === 'failed';
  const isBusy =
    status === 'unchanged' &&
    (runtime?.reason?.trim().toLowerCase() ?? '') === 'busy';
  // 用户暂停/取消、busy 跳过均按中性终态呈现（可关闭、不红色、无转圈），标题与正文状态保持一致。
  const statusTitle = contextCompressionTeamTitle(
    t,
    runtime?.status,
    runtime?.reason,
    summary?.count,
  );
  const detailsTitle = showSummaryDetails
    ? summaryItems.map((item, index) => `${index + 1}. ${item}`).join('\n')
    : undefined;

  let stateClass = 'is-complete';
  if (isFailed) {
    stateClass = 'is-failed';
  } else if (isRunning) {
    stateClass = 'is-running';
  }
  const statusIcon = isFailed ? <AlertTriangle size={14} /> : <CircleAlert size={14} />;
  const statusIconTitle = showSummaryDetails && !isRunning ? detailsTitle : undefined;
  const activityClassName = isRunning
    ? 'team-event-group-summary__activity context-compression-running-text'
    : 'team-event-group-summary__activity';
  const terminalText = !isRunning
    ? contextCompressionTerminalText(t, runtime?.status, runtime?.reason)
    : null;
  const completedMetric = isCompleted
    ? formatCompressionResultMetric(runtime?.beforeTokens, runtime?.afterTokens, runtime?.savedPercent)
    : null;
  const activityText = isRunning
    ? contextCompressionStageText(t, {
        stage: runtime?.progress?.stage,
        processor: runtime?.processor,
        fallback: runtime?.summary ?? '',
      })
    : (isFailed || isBusy)
      ? (terminalText ?? runtime?.summary ?? null)
      : completedMetric;

  return (
    <div
      className="team-event-group team-event-group--context-compression w-[auto]"
      data-testid="team-area-context-compression"
    >
      <div
        className={`team-event-group-summary team-event-group-summary--context-compression ${stateClass}`}
        data-testid="team-area-context-compression-summary"
        data-variant={stateClass}
      >
        <span className="team-event-group-summary__main">
          <span
            className="team-event-group-summary__icon team-event-group-summary__icon--status"
            title={statusIconTitle}
            aria-hidden="true"
          >
            {statusIcon}
          </span>
          <span className="team-event-group-summary__title" data-testid="team-area-context-compression-status-title">
            {statusTitle}
          </span>
          {isRunning && (
            <span className="team-event-group-summary__icon team-event-group-summary__icon--status" aria-hidden="true">
              <LoaderCircle size={14} className="animate-spin" />
            </span>
          )}
        </span>
        {activityText && (
          <span className={activityClassName} data-testid="team-area-context-compression-activity">
            {activityText}
          </span>
        )}
        {isRunning && (
          <span
            className="team-event-group-summary__activity context-compression-elapsed"
            data-testid="team-area-context-compression-percent"
          >
            {progressPercent}%
          </span>
        )}
        {isRunning && runningElapsedSeconds !== undefined && (
          <span
            className="team-event-group-summary__activity context-compression-elapsed"
            data-testid="team-area-context-compression-elapsed"
          >
            {contextCompressionElapsedText(t, runningElapsedSeconds)}
          </span>
        )}
        {!isRunning && (
          <button
            type="button"
            className="team-event-group-summary__icon team-event-group-summary__icon--close"
            onClick={onClose}
            data-testid="team-area-context-compression-close-button"
            title={t('team.contextCompression.close')}
            aria-label={t('team.contextCompression.close')}
          >
            <X size={14} />
          </button>
        )}
      </div>
      {(isRunning || isCompleted) && (
        <div
          className={`context-compression-progress context-compression-progress--compact context-compression-progress--${isRunning ? 'running' : 'completed'} px-[18px] pb-1.5`}
        >
          <div
            className="context-compression-progress__track"
            role="progressbar"
            aria-label={statusTitle}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={progressPercent}
            data-testid="team-area-context-compression-progress-track"
          >
            <div
              className="context-compression-progress__fill"
              data-testid="team-area-context-compression-progress-fill"
              style={{ width: `${progressPercent}%` }}
            />
          </div>
        </div>
      )}
    </div>
  );
}

function FinalSummaryList({ events }: { events: TeamMemberExecutionEvent[] }) {
  if (events.length === 0) {
    return null;
  }

  return (
    <div className="mt-5 border-t border-[var(--color-border-default)] pt-4" data-testid="team-area-final-summary">
      <div className="mt-4">
        {events.map((event) => (
          <section
            key={event.id}
            className="my-4 space-y-3"
            data-testid="team-area-final-summary-item"
            data-variant={event.id}
          >
            <div
              className="whitespace-pre-wrap break-words text-sm leading-7 text-text"
              data-testid="team-area-final-summary-content"
            >
              {event.content || '-'}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}

/**
 * 成员列表的运行分组渲染：无 run 的成员平铺，镜像 worker 按 run 分组，
 * 每组前插共享 RunGroupHeader。行内容（MemberListItem 的具体 props）由调用方决定。
 */
function MemberRunGroupedList({
  ungrouped,
  groups,
  renderRow,
}: {
  ungrouped: TeamMember[];
  groups: WorkflowRunGroup<TeamMember>[];
  renderRow: (member: TeamMember) => ReactNode;
}) {
  // 一个会话能攒好几个 run、每个 run 十几二十个 worker，全部平铺太长：
  // 每个组头给一个展开/收起，默认展开还在跑的、收起已结束的。
  const [collapsedRuns, setCollapsedRuns] = useState<Record<string, boolean>>({});
  return (
    <>
      {ungrouped.map(renderRow)}
      {groups.map((group) => {
        const collapsed = collapsedRuns[group.runId] ?? isWorkflowRunEnded(group.status as WorkflowStatus);
        return (
          <div key={group.runId}>
            <RunGroupHeader
              name={group.name}
              shortId={group.shortId}
              status={group.status}
              runId={group.runId}
              executor={group.executor}
              collapsed={collapsed}
              onToggle={() =>
                setCollapsedRuns((prev) => ({ ...prev, [group.runId]: !collapsed }))
              }
            />
            {!collapsed && group.items.map(renderRow)}
          </div>
        );
      })}
    </>
  );
}
