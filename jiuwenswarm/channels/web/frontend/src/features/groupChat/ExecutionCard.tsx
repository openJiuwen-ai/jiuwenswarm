import { useEffect, useRef, useState, type ReactNode } from 'react';
import { CheckCircle2, Circle, CircleAlert, CirclePause, Network, Pause, Play, RotateCcw, Users } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { FEATURE_GROUP_CHAT_TASK_CONTROLS_UI } from '../../featureFlags';
import type { GroupExecution, GroupExpertTask, GroupMessage, GroupTaskControlAction } from './client';
import { executionTaskAction, shortTaskName, taskCounts } from './state';

const RUNNING = ['running', 'in_progress', 'planning', 'in_review'];
const FAILED = ['failed', 'timed_out'];
const STOPPED = ['cancelled', 'stopped', 'interrupted', 'paused', 'pausing'];

type RenderAvatar = (member: string) => ReactNode;

/** Circular progress ring; without a known percentage it spins as an indeterminate indicator. */
function TaskStatus({ status, percent, testId, labelOverride }: {
  status: string; percent?: number; testId: string; labelOverride?: string;
}) {
  const { t } = useTranslation();
  const label = labelOverride ?? t(`groupChat.status.${status}`, { defaultValue: status });
  const known = typeof percent === 'number' && Number.isFinite(percent);
  if (RUNNING.includes(status) && known) {
    const value = Math.min(100, Math.max(0, Math.round(percent)));
    const radius = 18;
    const circumference = 2 * Math.PI * radius;
    return <span className="group-chat-subtask-status is-running" data-testid={testId} data-variant={status}
      title={label} aria-label={label} role="status">
      <svg viewBox="0 0 44 44" className="group-chat-ring" aria-hidden>
        <circle className="group-chat-ring-track" cx="22" cy="22" r={radius} />
        <circle className="group-chat-ring-value" cx="22" cy="22" r={radius}
          strokeDasharray={circumference} strokeDashoffset={circumference * (1 - value / 100)} />
      </svg>
      <b data-testid="group-chat-progress-percent">{value}<small>%</small></b>
    </span>;
  }
  if (RUNNING.includes(status)) {
    // Streaming events carry no progress, so show an icon-sized spinner next to the label.
    return <span className="group-chat-subtask-status" data-testid={testId} data-variant={status} role="status">
      <svg viewBox="0 0 16 16" width={16} height={16} className="group-chat-mini-ring group-chat-spinning" aria-hidden>
        <circle className="group-chat-ring-track" cx="8" cy="8" r="6.5" />
        <circle className="group-chat-ring-value" cx="8" cy="8" r="6.5" strokeDasharray="10.2 40.8" />
      </svg>
      {label}
    </span>;
  }
  const Icon = status === 'completed' ? CheckCircle2 : FAILED.includes(status) ? CircleAlert
    : STOPPED.includes(status) ? CirclePause : Circle;
  return <span className="group-chat-subtask-status" data-testid={testId} data-variant={status} role="status">
    <Icon size={16} aria-hidden />{label}
  </span>;
}

function Assignee({ member, name, renderAvatar, testId }: {
  member: string; name: string; renderAvatar?: RenderAvatar; testId?: string;
}) {
  return <small data-testid={testId}>
    {renderAvatar ? renderAvatar(member) : <Users size={13} aria-hidden />}{name}
  </small>;
}

function ExpertTasks({ tasks, unavailable }: { tasks: GroupExpertTask[]; unavailable?: boolean }) {
  const { t } = useTranslation();
  const completed = tasks.filter((task) => task.status === 'completed').length;
  return <details className="group-chat-expert-tasks" data-testid="group-chat-expert-tasks">
    <summary data-testid="group-chat-expert-tasks-toggle">
      {t('groupChat.expertTasks')} <span data-testid="group-chat-expert-tasks-count">
        {t('groupChat.expertTasksProgress', { completed, total: tasks.length })}
      </span>
    </summary>
    {unavailable && <p data-testid="group-chat-expert-tasks-unavailable">{t('groupChat.expertTasksUnavailable')}</p>}
    {!unavailable && !tasks.length && <p data-testid="group-chat-expert-tasks-empty">{t('groupChat.noSubtasks')}</p>}
    <div data-testid="group-chat-expert-task-list">
      {tasks.map((task) => <div className="group-chat-expert-task" key={task.task_id}
        data-testid="group-chat-expert-task" data-variant={task.task_id}>
        <div className="group-chat-subtask-info">
          <strong title={task.title} data-testid="group-chat-expert-task-title">{shortTaskName(task.title, t('groupChat.unnamedTask'))}</strong>
          <small data-testid="group-chat-expert-task-assignee">{task.assignee || t('groupChat.expertTaskUnassigned')}</small>
        </div>
        <TaskStatus status={task.status} testId="group-chat-expert-task-status" />
      </div>)}
    </div>
  </details>;
}

function TaskActionButton({
  action,
  pending,
  labelOverride,
  onClick,
}: {
  action: GroupTaskControlAction;
  pending: boolean;
  labelOverride?: string;
  onClick: () => void;
}) {
  const { t } = useTranslation();
  const Icon = action === 'stop' ? Pause : action === 'resume' ? Play : RotateCcw;
  const label = labelOverride ?? t(`groupChat.taskActions.${action}`);
  const title = t(`groupChat.taskActions.${action}Title`);
  return <button
    type="button"
    className={`group-chat-task-action is-${action}`}
    disabled={pending}
    title={title}
    aria-label={label}
    data-testid="group-chat-task-action"
    data-action={action}
    onClick={onClick}
  >
    <Icon size={12} aria-hidden />
    <span>{label}</span>
  </button>;
}

export function ExecutionCard({ execution, result, renderAvatar, onControlTask, pendingControls }: {
  execution: GroupExecution;
  result?: GroupMessage;
  renderAvatar?: RenderAvatar;
  onControlTask?: (executionId: string, action: GroupTaskControlAction) => void;
  pendingControls?: Map<string, GroupTaskControlAction>;
}) {
  const { t } = useTranslation();
  const titleRef = useRef<HTMLSpanElement>(null);
  const [titleOverflow, setTitleOverflow] = useState(false);
  const singleAgent = execution.execution_kind === 'agent';
  const cardControllable = execution.execution_kind !== 'organization' && execution.controllable !== false && Boolean(onControlTask);
  const pendingAction = pendingControls?.get(execution.execution_id);
  const isPausing = execution.status === 'pausing';
  const cardAction: GroupTaskControlAction | null = isPausing
    ? (cardControllable ? 'stop' : null)
    : (pendingAction ?? executionTaskAction(execution.status, cardControllable));
  const cardActionPending = isPausing || Boolean(pendingAction);
  const pendingLabelKey = isPausing || pendingAction === 'stop'
    ? 'stopping'
    : pendingAction === 'resume'
      ? 'resuming'
      : pendingAction === 'retry'
        ? 'retrying'
        : undefined;
  const cardActionLabel = pendingLabelKey ? t(`groupChat.taskActions.${pendingLabelKey}`) : undefined;
  const organizationStage = execution.execution_kind === 'organization'
    && execution.status === 'running'
    && ['starting', 'processing', 'executing', 'summarizing'].includes(execution.organization_stage ?? '')
    ? t(`groupChat.organizationStage.${execution.organization_stage}`) : undefined;
  const counts = taskCounts(execution.tasks ?? {});
  // A team that has not split its work into subtasks reads like one expert at work, so it uses the
  // single-row layout until its first subtask arrives. Organization cards keep their stage empty state.
  const compact = singleAgent || (!counts.total && execution.execution_kind !== 'organization');
  const fullTitle = shortTaskName(execution.title || execution.task, t('groupChat.taskTitle'), Infinity);
  // A team's task text is the proxy's delegation brief, so only its first sentence is shown on hover.
  const summaryHover = singleAgent ? execution.title || execution.task : fullTitle;
  const owner = execution.member_name || execution.owner_member || execution.display_name;
  const ownerName = execution.display_name || execution.member_name || '';
  const progress = execution.progress && execution.progress.total > 0
    ? (execution.progress.completed / execution.progress.total) * 100 : undefined;
  // 标题超宽时跑马灯：span 始终渲染完整标题，默认由 CSS 省略号截断；
  // 用完整文本测溢出（span.scrollWidth > strong.clientWidth），溢出后启用横向滚动。
  const headingRef = useRef<HTMLElement>(null);
  useEffect(() => {
    const strong = headingRef.current?.querySelector('strong');
    const span = titleRef.current;
    setTitleOverflow(Boolean(strong && span && span.scrollWidth > strong.clientWidth));
  }, [fullTitle]);
  return <article className="group-chat-execution" data-testid="group-chat-execution" data-variant={execution.execution_id}>
    <header className="group-chat-execution-heading" ref={headingRef}>
      <Network size={16} aria-hidden />
      <strong data-testid="group-chat-execution-title" title={fullTitle}
        className={titleOverflow ? 'is-marquee' : undefined}>
        <span ref={titleRef}>{fullTitle}</span>
      </strong>
      {!compact && <div className="group-chat-task-counts" data-testid="group-chat-task-counts">
        {(['total', 'running', 'completed', 'stopped', 'failed'] as const).map((key) => <span key={key}
          data-testid="group-chat-task-count" data-variant={key}>
          {t(`groupChat.counts.${key}`)} <b>{counts[key]}</b>
        </span>)}
      </div>}
      {FEATURE_GROUP_CHAT_TASK_CONTROLS_UI && cardAction && onControlTask && <TaskActionButton
        action={cardAction}
        pending={cardActionPending}
        labelOverride={cardActionLabel}
        onClick={() => onControlTask(execution.execution_id, cardAction)}
      />}
    </header>
    <div className={`group-chat-subtasks${execution.execution_kind === 'organization' ? ' is-organization' : ''}`} data-testid="group-chat-subtasks">
      {!compact && Object.entries(execution.tasks ?? {}).map(([id, status]) => {
        const detail = execution.task_details?.[id];
        const member = detail?.member_id || owner;
        const teammate = detail?.member_id && detail.member_id !== owner ? detail.member_id : '';
        const assigneeName = teammate ? `${ownerName}｜${teammate}` : ownerName;
        const row = <div className="group-chat-subtask" key={id} data-testid="group-chat-subtask" data-variant={id}>
          <div className="group-chat-subtask-info">
            <strong data-testid="group-chat-subtask-title" title={detail?.title}>
              {shortTaskName(detail?.title, t('groupChat.unnamedTask'))}
            </strong>
            <Assignee member={member} name={assigneeName} renderAvatar={renderAvatar}
              testId="group-chat-subtask-assignee" />
          </div>
          <TaskStatus status={status} testId="group-chat-subtask-status" />
        </div>;
        if (execution.execution_kind !== 'organization' || !detail?.expert_tasks) return row;
        return <div key={id} className="group-chat-organization-task" data-testid="group-chat-organization-task" data-variant={id}>
          {row}
          <ExpertTasks tasks={detail.expert_tasks} unavailable={detail.expert_tasks_unavailable} />
        </div>;
      })}
      {compact && <div className="group-chat-subtask" data-testid="group-chat-execution-summary">
        <div className="group-chat-subtask-info">
          <strong data-testid="group-chat-execution-task" title={summaryHover}>
            {shortTaskName(execution.title || execution.task, t('groupChat.taskTitle'))}
          </strong>
          <Assignee member={owner} name={ownerName} renderAvatar={renderAvatar}
            testId="group-chat-execution-member" />
        </div>
        <TaskStatus status={execution.status} percent={progress} testId="group-chat-execution-status" />
      </div>}
    </div>
    {!compact && !counts.total && <div className="group-chat-no-subtasks" data-testid="group-chat-no-subtasks">
      <span>{t('groupChat.noSubtasks')}</span>
      <TaskStatus status={execution.status} percent={progress} testId="group-chat-execution-status"
        labelOverride={organizationStage ?? (RUNNING.includes(execution.status) ? t('groupChat.generatingTasks') : undefined)} />
    </div>}
    {execution.execution_kind === 'organization' && execution.error_code === 'ORGANIZATION_RUNTIME_LOST'
      && execution.status === 'interrupted' && <p data-testid="group-chat-organization-interrupted">
        {t('groupChat.organizationInterrupted')}
      </p>}
    {result && <a className="group-chat-text-button" href={`#group-chat-message-${result.message_id}`}
      data-testid="group-chat-execution-result">{t('groupChat.viewResult')}</a>}
  </article>;
}
