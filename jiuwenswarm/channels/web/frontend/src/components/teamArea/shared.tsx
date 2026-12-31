import { ChevronRight, Pause } from 'lucide-react';
import { conversationKey } from '../../stores/chatStore';
import { selectedExpertTeamId } from '../../features/teamOrganization/conversation';
import i18n from '../../i18n';
import { ParsedTeamEvent, parseTeamEventMessage, mergeUniqueMessages } from '../ChatPanel/teamEventUtils';
import type { Message, TodoItem } from '../../types';
import type { ReactNode } from 'react';
import { useChatStore } from '../../stores/chatStore';
import { useSessionStore } from '../../stores/sessionStore';
import type { TeamTask as SessionTeamTask, TeamMemberExecutionEvent, TeamTaskStatus } from '../../stores/sessionStore';
import { LoadingSpinner } from '../ui/LoadingSpinner/LoadingSpinner';
import FrameTimeIcon from '../../assets/work-mode/frame-time.svg?react';
import StatusSuccessIcon from '../../assets/work-mode/status-success.svg?react';
import WarningCircleIcon from '../../assets/work-mode/warning-circle.svg?react';
import CancelledIcon from '../../assets/work-mode/已取消.svg?react';

type Translate = (key: string, options?: Record<string, unknown>) => string;

export interface TeamMember {
  id: string;
  member_id: string;
  status: string;
  timestamp: number;
  name?: string;
  execution_status?: string | null;
  mode?: string;
  /** TeamRole 值：leader / teammate / human_agent / bridge_agent / worker */
  role?: string;
  /** 外部 CLI 后端名（claude / codex / ...），普通成员为空 */
  cli_agent?: string | null;
  /** 镜像的 swarmflow worker 带 run id；真实队友无此字段。 */
  workflow_run_id?: string;
  /** 专家节点引用的专家团成员名；普通 worker 与真实队友为空 */
  agent_template?: string | null;
  /** 专家的展示名（manifest i18n）；与 agent_template 一起作名册辅助行 */
  display_name?: string | null;
}

export interface TeamTaskEvent {
  id: string;
  type: string;
  team_id: string;
  task_id: string;
  status: string;
  timestamp: number;
  member_id?: string;
  assignee?: string;
  team_name?: string;
  title?: string;
  content?: string;
  // Truncation observability flags — kept aligned with TeamTaskEvent in
  // stores/sessionStore.ts and components/TeamTaskEvents.tsx so the event
  // panel can surface them if needed (currently passthrough/observability only).
  title_truncated?: boolean;
  title_original_size?: number;
  content_truncated?: boolean;
  content_original_size?: number;
  updated_at?: number | string | null;
}

export interface MemberTask {
  id: string;
  title: string;
  detail: string;
  status: TaskStatus;
  progressFrozen?: boolean;
  assignee?: string;
  updatedAt?: number | string | null;
  source: 'snapshot' | 'todo' | 'event';
  raw?: Record<string, unknown>;
}

export type ProcessDetailRow = [label: string, value: string];

export interface ProcessItem {
  id: string;
  type: 'execution' | 'message' | 'task';
  timestamp: number;
  title: string;
  subtitle?: string;
  status: TaskStatus | 'execution' | 'message';
  progressFrozen?: boolean;
  kind?: TeamMemberExecutionEvent['kind'];
  event?: ParsedTeamEvent;
  execution?: TeamMemberExecutionEvent;
  linkedResult?: TeamMemberExecutionEvent;
  raw?: TeamTaskEvent;
  detailRows?: ProcessDetailRow[];
}

interface BaseTeamAreaProps {
  members: TeamMember[];
  historyMessages?: Message[];
  reviewPanel?: ReactNode;
}

export type TeamAreaProps = BaseTeamAreaProps &
  (
    | {
      expanded?: false;
      onExpand?: (tab: TabType, memberId?: string) => void;
    }
    | {
      expanded: true;
      activeTab: TabType;
      activeDetailTab: TeamDetailTab;
      selectedMemberId?: string;
      selectedArtifactId?: string;
      onTabChange: (tab: TabType) => void;
      onDetailTabChange: (tab: TeamDetailTab) => void;
      onMemberSelect?: (memberId: string) => void;
      onArtifactSelect?: (artifactId: string) => void;
      onCollapse?: () => void;
      shouldFullscreen?: boolean;
    }
  );

export type TabType = 'planning' | 'team' | 'organization' | 'artifacts' | 'review' | 'browser';
export type TeamDetailTab = 'members' | 'group';
export type TaskStatus = 'pending' | 'in_progress' | 'completed' | 'cancelled' | 'error';
export type TaskColumnKey = 'waiting' | 'running' | 'completed' | 'failed' | 'cancelled';

const GENERIC_TASK_TITLES = new Set(['task', '任务', '任务 task']);

export const BOARD_COLUMNS: Array<{
  key: TaskColumnKey;
  labelKey: string;
  pillClassName: string;
  dotClassName: string;
}> = [
    {
      key: 'waiting',
      labelKey: 'team.planning.columns.waiting',
      pillClassName: 'bg-card text-[var(--color-team-status-waiting)]',
      dotClassName: 'bg-[var(--color-team-status-waiting)]',
    },
    {
      key: 'running',
      labelKey: 'team.planning.columns.running',
      pillClassName: 'bg-[var(--color-team-status-running-surface)] text-[var(--color-team-status-running)]',
      dotClassName: 'bg-[var(--color-team-status-running)]',
    },
    {
      key: 'completed',
      labelKey: 'team.planning.columns.completed',
      pillClassName: 'bg-[var(--color-status-success-surface)] text-[var(--color-team-status-completed)]',
      dotClassName: 'bg-[var(--color-team-status-completed)]',
    },
    {
      key: 'failed',
      labelKey: 'team.planning.columns.failed',
      pillClassName: 'bg-danger-subtle text-danger',
      dotClassName: 'bg-danger',
    },
    {
      key: 'cancelled',
      labelKey: 'team.planning.columns.cancelled',
      pillClassName: 'bg-[var(--color-source-selected-surface)] text-text-muted',
      dotClassName: 'bg-text-muted',
    },
  ];

const TASK_STATUS_TO_COLUMN: Record<TeamTaskStatus, TaskColumnKey> = {
  pending: 'waiting',
  blocked: 'waiting',
  // Both optional gates (planning / in_review) and the execution state fold
  // into the single "running" column per product decision.
  planning: 'running',
  in_progress: 'running',
  in_review: 'running',
  completed: 'completed',
  cancelled: 'cancelled',
};

/**
 * 成员展示名的唯一出口：一律显示 display name，撞名时才补 member_id 消歧。
 *
 * 调用方手上往往只有 member_id（任务 assignee、team.message 的 from/to、分组成员
 * 列表都是内部 slug），直接渲染 id 会和面板里的展示名对不上，看起来像两个人。
 * 这里统一按当前会话的成员名册把 id 解析成 display name，查不到才退回 id。
 *
 * display name 由 leader 起，同一队里完全可能重复（三个"通用协作专员"），光看名字
 * 分不出是谁。撞名时补成 `通用协作专员 (generalist-2)`——补的是 member_id 而不是
 * 序号，因为 @ 时用户要敲的正是它。不撞名的成员保持干净，不受影响。
 */
export const getMemberDisplayName = (member: TeamMember | string): string => {
  const { memberId, displayName } = resolveMemberIdentity(member);
  if (!displayName) return memberId;
  if (getAmbiguousDisplayNames(getSessionTeamRoster()).has(displayName.toLowerCase())) {
    return `${displayName} (${memberId})`;
  }
  return displayName;
};

/**
 * 纯展示名，不做撞名消歧。
 *
 * 只给"旁边已经单独显示了 member_id"的块状 UI 用（成员列表项的第二行就是 id），
 * 那种地方主行再补一次 `(id)` 是重复噪音。inline 场景（任务负责人、消息 from/to、
 * 标题句、分组成员名）没有放第二行的位置，一律用 getMemberDisplayName。
 */
export const getMemberPlainName = (member: TeamMember | string): string => {
  const { memberId, displayName } = resolveMemberIdentity(member);
  return displayName || memberId;
};

/**
 * 成员头像 key：镜像的 swarmflow worker 按 agent.name 哈希（与树视图同源），
 * 真实队友（无 workflow_run_id）保持 member_id，与旧行为一致。
 */
export const getMemberAvatarKey = (member: TeamMember): string => {
  return member.workflow_run_id ? member.name || member.member_id : member.member_id;
};

/**
 * 成员头像身份：镜像 worker 的 avatarKey 是名字而非 member_id，组件内的
 * 名册查找必然落空——CLI 身份（品牌头像）与人类身份必须在这里显式给出，
 * 否则树视图（传 identity）显示品牌脸、成员列表显示哈希插画，两边对不上。
 */
export const getMemberAvatarIdentity = (
  member: TeamMember,
): { cliAgent?: string; role?: string; mode?: string; agentTemplate?: string } => {
  const expertIdentity = member.agent_template ? { agentTemplate: member.agent_template } : {};
  if (member.cli_agent) return { cliAgent: member.cli_agent, ...expertIdentity };
  if (member.role === 'human_agent' || member.mode === 'human') return { role: 'human_agent' };
  return expertIdentity;
};

/** 名册辅助行：专家显示"展示名（成员名）"；普通成员无。 */
export const getMemberExpertHint = (member: TeamMember): string | null => {
  if (!member.agent_template) return null;
  const display = member.display_name?.trim();
  return display && display !== member.agent_template
    ? `${display}（${member.agent_template}）`
    : member.agent_template;
};

const resolveMemberIdentity = (member: TeamMember | string): { memberId: string; displayName: string } => {
  const memberId = (typeof member === 'string' ? member : member.member_id).trim();
  const known = typeof member === 'string' ? findSessionTeamMember(memberId) : member;
  return { memberId, displayName: known?.name?.trim() ?? '' };
};

const getSessionTeamRuntime = () => {
  const activeSessionId = useChatStore.getState().activeSessionId ?? '';
  const key = conversationKey(activeSessionId, selectedExpertTeamId(activeSessionId));
  return useSessionStore.getState().runtimes[key];
};

const getSessionTeamRoster = (): TeamMember[] => getSessionTeamRuntime()?.teamMembers ?? [];

/** 按 member_id 查成员身份：先查名册，查不到再查离队目录（离队成员做过的任务还在）。 */
const findSessionTeamMember = (memberId: string): TeamMember | undefined => {
  const runtime = getSessionTeamRuntime();
  return (
    runtime?.teamMembers.find(item => item.member_id === memberId) ??
    runtime?.teamDepartedMembers?.find(item => item.member_id === memberId)
  );
};

/**
 * 任务负责人是否是已知成员（在册或已离队）。离队成员的任务卡片仍显示其头像，
 * 不能退化成"未分配"。
 */
export const isKnownTaskAssignee = (assignee: string | undefined, members: TeamMember[]): boolean => {
  if (!assignee) return false;
  return members.some(member => member.member_id === assignee) || Boolean(findSessionTeamMember(assignee));
};

// 名册引用没变就复用上次的统计结果：本函数在成员列表里逐行调用，每次重扫是 O(N²)。
// zustand 在名册未变时返回同一个数组引用，用它当缓存键即可。
let ambiguousNamesRosterRef: TeamMember[] | null = null;
let ambiguousNamesCache: Set<string> = new Set();

/** 名册里被一个以上成员共用的展示名（小写归一后比较）。 */
const getAmbiguousDisplayNames = (roster: TeamMember[]): Set<string> => {
  if (ambiguousNamesRosterRef === roster) return ambiguousNamesCache;
  const seen = new Map<string, number>();
  roster.forEach(item => {
    const key = item.name?.trim().toLowerCase();
    if (!key) return;
    seen.set(key, (seen.get(key) ?? 0) + 1);
  });
  const ambiguous = new Set<string>();
  seen.forEach((count, key) => {
    if (count > 1) ambiguous.add(key);
  });
  ambiguousNamesRosterRef = roster;
  ambiguousNamesCache = ambiguous;
  return ambiguous;
};

export const normalizeTaskStatus = (status?: string, type?: string): TaskStatus => {
  const raw = `${status || ''} ${type || ''}`.toLowerCase();
  if (raw.includes('completed') || raw.includes('done') || raw.includes('success') || raw.includes('verified')) return 'completed';
  // Running family: the execution state plus the planning / in_review gates.
  // Matches on either the status value or the event type substring (e.g. the
  // "team.task.claimed" / "team.task.started" event types).
  if (
    raw.includes('claimed') ||
    raw.includes('progress') ||
    raw.includes('running') ||
    raw.includes('busy') ||
    raw.includes('planning') ||
    raw.includes('review') ||
    raw.includes('started')
  ) {
    return 'in_progress';
  }
  if (raw.includes('cancel')) return 'cancelled';
  if (raw.includes('error') || raw.includes('fail')) return 'error';
  return 'pending';
};

const normalizeTeamTaskStatus = (status?: string): TeamTaskStatus => {
  if (status === 'blocked' || status === 'planning' || status === 'in_progress' || status === 'in_review' || status === 'completed' || status === 'cancelled') {
    return status;
  }
  return 'pending';
};

export const getTaskColumnKey = (task: SessionTeamTask): TaskColumnKey => {
  return TASK_STATUS_TO_COLUMN[normalizeTeamTaskStatus(task.status)];
};

export const getBoardTaskTitle = (task: SessionTeamTask): string => {
  return task.title?.trim() || task.task_id;
};

export const getBoardTaskContent = (task: SessionTeamTask): string => {
  const content = task.content?.trim();
  if (!content) return '';
  // System-generated hints arrive as an i18n key prefixed with "i18n:"; translate
  // it per the current UI language. Plain user/agent text is never prefixed.
  if (content.startsWith('i18n:')) {
    return i18n.t(content.slice(5));
  }
  return content === getBoardTaskTitle(task) ? '' : content;
};

const normalizeMemberRuntimeState = (member: TeamMember): string => {
  return `${member.status || ''}`.toLowerCase();
};

export const getMemberStatusLabel = (member: TeamMember): string => {
  const key = getMemberStatusKey(member);
  if (key === 'unknown') return member.status || i18n.t('team.memberStatus.unknown');
  return i18n.t(`team.memberStatus.${key}`);
};

export const getMemberStatusKey = (member: TeamMember): string => {
  const status = normalizeMemberRuntimeState(member);
  if (status.includes('execut') || status.includes('running') || status.includes('busy') || status.includes('working')) return 'running';
  if (status.includes('ready') || status.includes('idle')) return 'idle';
  // PAUSED 是持久化团队两轮之间的 idle 态（后端 MemberStatus.PAUSED），归到 idle 避免落到 unknown。
  if (status.includes('paused')) return 'idle';
  if (status.includes('restart')) return 'restarting';
  // STARTING 是 UNSTARTED→READY 的过渡态（后端 MemberStatus.STARTING），RESTARTING 已被上面的 'restart' 匹配走。
  if (status.includes('starting')) return 'restarting';
  // 休眠成员已退场但仍在名册上，被点名即可唤醒，不能归到 shutdown。
  if (status.includes('dormant')) return 'dormant';
  // STOPPED 是外部 stop_team 拆掉 runtime 但 team 仍 live（后端 MemberStatus.STOPPED），与 SHUTDOWN 同属退场态。
  if (status.includes('stopped') || status.includes('shutdown') || status.includes('down')) return 'shutdown';
  if (status.includes('error') || status.includes('fail')) return 'error';
  if (status.includes('unstarted')) return 'unstarted';
  return 'unknown';
};

export const getMemberStatusDotClass = (member: TeamMember): string => {
  const key = getMemberStatusKey(member);
  if (key === 'running') return 'bg-accent';
  if (key === 'idle') return 'bg-ok';
  if (key === 'error') return 'bg-danger';
  if (key === 'restarting') return 'bg-warn';
  if (key === 'shutdown') return 'bg-text-disabled';
  if (key === 'dormant') return 'bg-team-dormant';
  return 'bg-border-strong';
};

export const getTaskStatusLabel = (status: TaskStatus): string => {
  return i18n.t(`team.taskStatus.${status}`);
};

const getTaskEventTitle = (event: TeamTaskEvent): string => {
  const type = event.type.toLowerCase();
  if (type.includes('completed')) return i18n.t('team.taskEvents.completed');
  if (type.includes('claimed')) return i18n.t('team.taskEvents.claimed');
  if (type.includes('created')) return i18n.t('team.taskEvents.created');
  if (type.includes('cancelled')) return i18n.t('team.taskEvents.cancelled');
  if (type.includes('unblocked')) return i18n.t('team.taskEvents.unblocked');
  if (type.includes('paused')) return i18n.t('team.taskEvents.paused');
  return i18n.t('team.taskEvents.updated');
};

export const formatTime = (timestamp: number): string => {
  if (!Number.isFinite(timestamp) || timestamp <= 0) return '';
  return new Date(timestamp).toLocaleTimeString(i18n.language.startsWith('zh') ? 'zh-CN' : 'en-US', {
    hour: '2-digit',
    minute: '2-digit',
  });
};

const truncate = (text: string, max = 72): string => {
  const normalized = text.replace(/\s+/g, ' ').trim();
  if (normalized.length <= max) return normalized;
  return `${normalized.slice(0, max)}...`;
};

/** 工具调用摘要优先取参数里的 description（如 bash 的意图说明），完整参数仍在展开详情里。 */
const getToolCallSummary = (content: string): string => {
  const trimmed = content.trim();
  if (!trimmed.startsWith('{')) return content;
  try {
    const args: unknown = JSON.parse(trimmed);
    if (args && typeof args === 'object' && !Array.isArray(args)) {
      const description = (args as Record<string, unknown>).description;
      if (typeof description === 'string' && description.trim()) {
        return description;
      }
    }
  } catch {
    // 非 JSON（formatted_args 等展示串）原样返回
  }
  return content;
};

const isGenericTaskTitle = (title: string): boolean => {
  return GENERIC_TASK_TITLES.has(title.trim().toLowerCase());
};

const buildTaskDetail = ({ title, content, fallback }: { title: string; content?: string; fallback?: string }): string => {
  const normalizedContent = (content || '').trim();
  if (normalizedContent && normalizedContent !== title) return normalizedContent;
  if (fallback) return i18n.t('team.taskDetail.sourcePrompt', { prompt: truncate(fallback, 96) });
  return i18n.t('team.taskDetail.noDetail');
};

/** 与 CompactTaskList / SubagentStatusIcon 共用同一套状态图标（frame-time / spinner / success / warning-circle）。 */
export function StatusIcon({ status, frozen = false }: { status: TaskStatus; frozen?: boolean }) {
  if (status === 'completed') {
    return <StatusSuccessIcon className="h-4 w-4 shrink-0 text-[var(--color-team-status-completed-icon)]" />;
  }
  if (status === 'in_progress') {
    if (frozen) {
      return (
        <span data-testid="team-area-task-status-icon" data-variant="paused" title={i18n.t('team.taskEvents.paused')}>
          <Pause className="h-4 w-4 shrink-0 text-text-meta" aria-hidden="true" />
        </span>
      );
    }
    return <LoadingSpinner />;
  }
  if (status === 'cancelled') {
    // 不传颜色，继承上下文文字色（设计稿 cancel_ignore 为中性色，不作状态着色）
    return <CancelledIcon className="h-4 w-4 shrink-0" />;
  }
  if (status === 'error') {
    return <WarningCircleIcon className="h-4 w-4 shrink-0 text-danger" />;
  }
  return <FrameTimeIcon className="h-4 w-4 shrink-0 text-text-meta" />;
}

export function Chevron({ expanded }: { expanded?: boolean }) {
  return <ChevronRight size={16} className={expanded ? 'rotate-90' : ''} />;
}

export function buildTaskMap(
  memberId: string,
  todos: TodoItem[],
  teamTaskEvents: TeamTaskEvent[],
  fallbackPrompt: string,
  teamTasks: SessionTeamTask[] = [],
): MemberTask[] {
  const taskMap = new Map<string, MemberTask>();
  const progressByTaskId = new Map(teamTasks.map(task => [task.task_id, task.progress_frozen]));

  todos.forEach(todo => {
    if (todo.claimedBy !== memberId) return;
    const rawTitle = todo.content || todo.activeForm || i18n.t('team.taskFallback', { id: todo.id.slice(-4) });
    const fallback = isGenericTaskTitle(rawTitle) ? fallbackPrompt : undefined;
    taskMap.set(todo.id, {
      id: todo.id,
      title: rawTitle,
      detail: buildTaskDetail({ title: rawTitle, content: todo.activeForm, fallback }),
      status: normalizeTaskStatus(todo.status),
      assignee: todo.claimedBy,
      updatedAt: todo.updatedAt,
      source: 'todo',
      raw: todo as unknown as Record<string, unknown>,
    });
  });

  teamTasks.forEach(task => {
    if (!task.task_id) return;
    if (task.assignee !== memberId) return;
    const rawTitle = task.title || task.task_id;
    const fallback = isGenericTaskTitle(rawTitle) ? fallbackPrompt : undefined;
    taskMap.set(task.task_id, {
      id: task.task_id,
      title: rawTitle,
      detail: buildTaskDetail({ title: rawTitle, content: task.content, fallback }),
      status: normalizeTaskStatus(task.status),
      assignee: task.assignee,
      updatedAt: task.timestamp,
      source: 'snapshot',
      raw: task as unknown as Record<string, unknown>,
    });
  });

  teamTaskEvents.forEach(event => {
    if (!event.task_id) return;
    const owner = event.assignee || event.member_id;
    const existing = taskMap.get(event.task_id);
    if (owner !== memberId && !existing) return;
    const rawTitle = event.title || existing?.title || event.task_id;
    const fallback = isGenericTaskTitle(rawTitle) ? fallbackPrompt : undefined;
    taskMap.set(event.task_id, {
      id: event.task_id,
      title: rawTitle,
      detail: buildTaskDetail({ title: rawTitle, content: event.content || existing?.detail, fallback }),
      status: normalizeTaskStatus(event.status, event.type),
      assignee: owner || existing?.assignee,
      updatedAt: event.updated_at ?? event.timestamp ?? existing?.updatedAt,
      source: event.type === 'team.task.snapshot' ? 'snapshot' : 'event',
      raw: event as unknown as Record<string, unknown>,
    });
  });

  // Events supply historical ownership/status; the current task owns its presentation freeze.
  return Array.from(taskMap.values()).map(task => ({
    ...task,
    progressFrozen: progressByTaskId.get(task.id),
  })).sort((a, b) => {
    const statusOrder: Record<TaskStatus, number> = {
      in_progress: 0,
      pending: 1,
      error: 2,
      cancelled: 3,
      completed: 4,
    };
    return statusOrder[a.status] - statusOrder[b.status] || a.title.localeCompare(b.title);
  });
}

export function buildProcessItems(
  memberId: string,
  memberTasks: MemberTask[],
  teamTaskEvents: TeamTaskEvent[],
  messages: Message[],
  executionEvents: TeamMemberExecutionEvent[] = [],
  t: Translate = i18n.t.bind(i18n),
): ProcessItem[] {
  const memberTaskIds = new Set(memberTasks.map(task => task.id));
  const taskItems = teamTaskEvents
    .filter(event => event.type !== 'team.task.snapshot')
    .filter(event => {
      const owner = event.assignee || event.member_id;
      return owner === memberId || (!!event.task_id && memberTaskIds.has(event.task_id));
    })
    .map((event): ProcessItem => {
      const relatedTask = memberTasks.find(task => task.id === event.task_id);
      const timestamp = typeof event.timestamp === 'number' ? event.timestamp : Date.now();
      return {
        id: `task-${event.id}-${event.task_id}`,
        type: 'task',
        timestamp,
        title: getTaskEventTitle(event),
        subtitle: relatedTask?.title || event.title || event.content || event.task_id,
        status: normalizeTaskStatus(event.status, event.type),
        progressFrozen: relatedTask?.progressFrozen,
        raw: event,
      };
    });

  const messageItems = mergeUniqueMessages(messages)
    .map((message): ProcessItem | null => {
      const event = parseTeamEventMessage(message);
      // Main-chat delivery copies are presentation only, not new team messages.
      if (!event || event.isDisplayProjection) return null;
      if (event.fromMember !== memberId && event.toMember !== memberId) return null;
      const timestamp = event.timestamp || Date.parse(message.timestamp) || Date.now();
      const target = event.isBroadcast
        ? t('team.process.broadcastMessage')
        : event.fromMember === memberId
          ? t('team.process.sentMessage')
          : t('team.process.receivedMessage');

      return {
        id: `message-${message.id}`,
        type: 'message',
        timestamp,
        title: target,
        subtitle: truncate(event.content || t('team.process.memberMessage')),
        status: 'message',
        event,
      };
    })
    .filter((item): item is ProcessItem => item !== null);

  // 将 tool_call 和 tool_result 配对合并
  const pairedExecutionItems: ProcessItem[] = [];
  const toolResultsByCallId = new Map<string, TeamMemberExecutionEvent>();

  // 先收集所有 tool_result，按 tool_call_id 分组
  executionEvents
    .filter(e => e.kind === 'tool_result' && e.member_id === memberId)
    .forEach(e => {
      if (e.tool_call_id) {
        toolResultsByCallId.set(e.tool_call_id, e);
      }
    });

  // 处理所有 execution 事件
  executionEvents
    .filter(event => event.member_id === memberId && event.kind !== 'final' && !event.tool_update_only)
    .forEach(event => {
      // 如果是 tool_call，尝试关联其 tool_result
      if (event.kind === 'tool_call' && event.tool_call_id) {
        const linkedResult = toolResultsByCallId.get(event.tool_call_id);
        pairedExecutionItems.push({
          id: `execution-${event.id}`,
          type: 'execution',
          timestamp: event.timestamp,
          title: getExecutionEventTitle(event, t),
          subtitle: truncate(getToolCallSummary(event.content || '')),
          status: 'execution',
          kind: event.kind,
          execution: event,
          linkedResult: linkedResult || undefined,
        });
        return;
      }

      // 其他类型（file 等）单独添加
      if (event.kind !== 'tool_result') {
        pairedExecutionItems.push({
          id: `execution-${event.id}`,
          type: 'execution',
          timestamp: event.timestamp,
          title: getExecutionEventTitle(event, t),
          subtitle: truncate(event.content || event.files?.map(file => file.name).join(', ') || ''),
          status: 'execution',
          kind: event.kind,
          execution: event,
        });
      }
    });

  return [...taskItems, ...messageItems, ...pairedExecutionItems].sort((a, b) => a.timestamp - b.timestamp).slice(0, 80);
}

function getExecutionEventTitle(event: TeamMemberExecutionEvent, t: Translate): string {
  if (event.kind === 'tool_call' && event.tool_name) {
    return t('team.process.execution.toolCallTitle', { tool: event.tool_name });
  }
  if (event.kind === 'tool_result' && event.tool_name) {
    return t('team.process.execution.toolResultTitle', { tool: event.tool_name });
  }
  if (event.kind === 'file') {
    return t('team.process.execution.sentFile');
  }
  if (event.kind === 'final') {
    return t('team.process.execution.final');
  }
  return event.title || t('team.process.execution.event');
}

export { mergeUniqueMessages } from '../ChatPanel/teamEventUtils';

export function latestUserPrompt(messages: Message[]): string {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const message = messages[i];
    if (message.role === 'user' && message.content.trim()) {
      return message.content.trim();
    }
  }
  return '';
}
