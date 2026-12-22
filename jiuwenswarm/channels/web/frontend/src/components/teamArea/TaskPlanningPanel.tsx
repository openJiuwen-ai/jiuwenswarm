import { ApplicationFailureNotice } from '../../applicationPlugins/ApplicationFailureNotice';
import { sortTasksNewestFirst } from '../../features/teamTaskOrder';
import { useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { File, GitBranch, Maximize2, Puzzle } from 'lucide-react';
import { TeamMemberAvatar } from '../TeamMemberAvatar';
import { useChatStore, useSessionStore } from '../../stores';
import type { TeamTask as SessionTeamTask } from '../../stores/sessionStore';
import recentTasksIcon from '../../assets/work-mode/recent-tasks.svg';
import ListViewIcon from '../../assets/work-mode/view-list.svg?react';
import BoardViewIcon from '../../assets/work-mode/view-board.svg?react';
import {
  BOARD_COLUMNS,
  getBoardTaskContent,
  getBoardTaskTitle,
  getMemberDisplayName,
  getTaskColumnKey,
  isKnownTaskAssignee,
  type TaskColumnKey,
  type TeamMember,
} from './shared';
import { CompactTaskList } from './CompactTaskList';
import { UnassignedTeamAvatar } from './UnassignedTeamAvatar';
import { getWorkflowAgentCounts, hasRunningTask, resolveBoardTaskColumn } from './taskProgress';
import { useOrganizationConversationKey } from '../../features/teamOrganization/conversation';
import { useExecutionProgress } from './useExecutionProgress';
import { useAdaptiveTooltip } from '../../hooks/useAdaptiveTooltip';
import { SwarmflowTreeView } from './SwarmflowTreeView';
import { SwarmflowGraphView } from './SwarmflowGraphView';
import type { WorkflowAgent, WorkflowRun } from './workflowTypes';
import { workflowAgentAvatarName, workflowAgentDisplayName, workflowAgentIdentity, workflowPhaseWorkers } from './workflowTypes';
import { useEnsurePhaseAgents } from './useEnsurePhaseAgents';
import { clusterByWorkflowRun, groupByWorkflowRun } from './runGrouping';
import { RunGroupHeader } from './RunGroupHeader';

type TaskPlanningPanelProps = {
  variant: 'compact' | 'expanded';
  tasks: SessionTeamTask[];
  metricTasks?: SessionTeamTask[];
  members: TeamMember[];
  totalTasks: number;
  completedTasks: number;
  onExpand?: () => void;
  /** 紧凑态下隐藏右上角展开按钮（用于非集群模式复用本面板时） */
  hideExpandButton?: boolean;
  /** 紧凑态下隐藏任务行负责人头像（用于非集群模式复用本面板时） */
  hideAssignee?: boolean;
  /** 紧凑态下隐藏底部边框（用于非集群模式复用本面板时） */
  hideBorder?: boolean;
  /** 紧凑态下隐藏头部（用于外层 CollapsibleSection 提供头部时） */
  hideHeader?: boolean;
  /** 紧凑态下把任务行状态图标放到行尾（默认在行首） */
  statusIconAtEnd?: boolean;
  /** 自定义标题（不传则默认用 team.taskOverview） */
  title?: string;
  /** 耗时文本（紧凑态进度区右侧显示） */
  duration?: string;
  /** 自定义任务行中状态图标与标题之间的内容（如人物图标） */
  renderTaskIcon?: (task: SessionTeamTask) => ReactNode;
  /** 折叠态最大显示任务数（透传给 CompactTaskList） */
  maxCollapsedCount?: number;
  /** 是否已展开全部（透传给 CompactTaskList） */
  expanded?: boolean;
  /** 空列表时显示的插图 URL（透传给 CompactTaskList） */
  emptyIllustration?: string;
};

const COLUMN_STATS: Array<{ key: TaskColumnKey | 'progress'; labelKey: string }> = [
  { key: 'progress', labelKey: 'team.planning.executionProgress' },
  { key: 'completed', labelKey: 'team.planning.columns.completed' },
  { key: 'running', labelKey: 'team.planning.columns.running' },
  { key: 'waiting', labelKey: 'team.planning.columns.waiting' },
  { key: 'failed', labelKey: 'team.planning.columns.failed' },
  { key: 'cancelled', labelKey: 'team.planning.columns.cancelled' },
];

function groupTasksByColumn(
  tasks: SessionTeamTask[],
  workflowRuns: WorkflowRun[],
): Record<TaskColumnKey, SessionTeamTask[]> {
  const groups: Record<TaskColumnKey, SessionTeamTask[]> = {
    waiting: [],
    running: [],
    completed: [],
    failed: [],
    cancelled: [],
  };
  tasks.forEach((task) => groups[resolveBoardTaskColumn(task, workflowRuns, getTaskColumnKey)].push(task));
  return groups;
}

export function ProgressBar({
  metricTasks,
  groupedTasks,
  workflowRuns,
  teamMetrics = false,
  sessionActive = false,
  sessionPaused = false,
  allTaskCounts = false,
}: {
  metricTasks: SessionTeamTask[];
  groupedTasks: Record<TaskColumnKey, SessionTeamTask[]>;
  workflowRuns?: WorkflowRun[];
  teamMetrics?: boolean;
  sessionActive?: boolean;
  sessionPaused?: boolean;
  allTaskCounts?: boolean;
}) {
  const { t } = useTranslation();
  const progress = useExecutionProgress(metricTasks, workflowRuns ?? [], sessionActive, sessionPaused);
  const displayedPercent = progress.percent;
  return (
    <>
      <div
        className="flex flex-wrap items-baseline gap-x-8 gap-y-2 mb-2"
        data-testid="team-area-task-planning-progress"
      >
        <div className="flex flex-wrap gap-x-[22px] gap-y-2">
          {COLUMN_STATS.map((column) => (
            <div
              key={column.key}
              data-testid="team-area-task-planning-column-stat"
              data-variant={column.key}
              className="flex items-center gap-2.5"
            >
              <span
                className="text-xs"
                style={{ color: 'var(--color-task-column-label)' }}
                data-testid="team-area-task-planning-column-label"
              >
                {t(column.key === 'progress' && progress.estimated ? 'team.planning.estimatedProgress' : column.labelKey)}
              </span>
              <span
                className="text-sm font-semibold text-text-strong"
                data-testid="team-area-task-planning-column-count"
              >
                {column.key === 'progress' ? `${Math.floor(displayedPercent)}%` : groupedTasks[column.key].length}
              </span>
            </div>
          ))}
        </div>
      </div>
      {teamMetrics && (
        <div className="mb-2 text-xs text-text-muted" data-testid="team-area-task-planning-metric-scope">
          {t(allTaskCounts ? 'team.planning.teamBoardMetricScope' : 'team.planning.teamMetricScope')}
        </div>
      )}
      <WorkflowAgentProgress runs={workflowRuns} />
      <div
        className={`h-1 rounded-full overflow-hidden mb-4 ${!sessionPaused && hasRunningTask(metricTasks, workflowRuns ?? [], sessionActive) ? 'animate-pulse motion-reduce:animate-none' : ''}`}
        style={{ backgroundColor: 'var(--color-task-progress-track)' }}
        data-testid="team-area-task-planning-progress-track"
      >
        {/* Width is tweened in JS so the bar eases between status changes
            instead of snapping; a CSS transition would double-animate it. */}
        <div
          className="h-full rounded-full"
          style={{ width: `${displayedPercent}%`, backgroundColor: 'var(--color-task-progress)' }}
          data-testid="team-area-task-planning-progress-fill"
        />
      </div>
    </>
  );
}

function WorkflowAgentProgress({ runs }: { runs?: WorkflowRun[] }) {
  const { t } = useTranslation();
  if (!runs?.length) return null;
  const counts = getWorkflowAgentCounts(runs);
  return (
    <div className="mb-2 text-xs text-text-muted" data-testid="team-area-workflow-agent-progress">
      {counts ? t('team.planning.agentProgress', counts) : t('team.planning.agentProgressUnavailable')}
    </div>
  );
}

function CountProgressTrack({ tasks, runs, sessionActive, sessionPaused }: {
  tasks: SessionTeamTask[];
  runs: WorkflowRun[];
  sessionActive: boolean;
  sessionPaused: boolean;
}) {
  const { t } = useTranslation();
  const progress = useExecutionProgress(tasks, runs, sessionActive, sessionPaused);
  const running = !sessionPaused && hasRunningTask(tasks, runs, sessionActive);
  return (
    <>
      <div className="mb-2 text-xs text-text-muted" data-testid="team-area-task-planning-execution-progress">
        {t(progress.estimated ? 'team.planning.estimatedProgress' : 'team.planning.executionProgress')}: {Math.floor(progress.percent)}%
      </div>
      <div
        className={`h-1 rounded-full overflow-hidden ${running ? 'animate-pulse motion-reduce:animate-none' : ''}`}
        style={{ backgroundColor: 'var(--color-task-progress-track)' }}
        data-testid="team-area-task-planning-progress-track"
      >
        <div
          className="h-full rounded-full"
          style={{ width: `${progress.percent}%`, backgroundColor: 'var(--color-task-progress)' }}
          data-testid="team-area-task-planning-progress-fill"
        />
      </div>
    </>
  );
}

export function ProgressSection({
  tasks,
  groupedTasks,
  completedTasks,
  totalTasks,
  displayMode = 'percent',
  members,
  hideAssignee,
  statusIconAtEnd,
  renderTaskIcon,
  maxCollapsedCount,
  expanded,
  emptyIllustration,
  workflowRuns,
  metricTasks = tasks,
  teamMetrics = false,
  // 保守默认：未显式传值时不旋转（与 CompactTaskList 的默认 true 方向相反，
  // 前者面向面板内部调用，后者面向未透传的既有调用方，均为有意设计）。
  sessionActive = false,
  sessionPaused = false,
}: {
  tasks: SessionTeamTask[];
  metricTasks?: SessionTeamTask[];
  teamMetrics?: boolean;
  sessionActive?: boolean;
  sessionPaused?: boolean;
  groupedTasks: Record<TaskColumnKey, SessionTeamTask[]>;
  completedTasks: number;
  totalTasks: number;
  displayMode?: 'count' | 'percent';
  members: TeamMember[];
  hideAssignee?: boolean;
  statusIconAtEnd?: boolean;
  renderTaskIcon?: (task: SessionTeamTask) => ReactNode;
  maxCollapsedCount?: number;
  expanded?: boolean;
  emptyIllustration?: string;
  workflowRuns?: WorkflowRun[];
}) {
  const { t } = useTranslation();
  const emptyIllustrationSize = displayMode === 'count' ? 48 : 72;
  useEnsurePhaseAgents(tasks, workflowRuns);

  if (tasks.length === 0 && !workflowRuns?.length) {
    return (
      <div
        className="flex flex-col items-center justify-center gap-2 text-center text-sm text-text-muted"
        style={{ height: 120 }}
        data-testid="team-area-task-planning-empty"
      >
        {emptyIllustration && (
          <img
            src={emptyIllustration}
            alt=""
            width={emptyIllustrationSize}
            height={emptyIllustrationSize}
            className="shrink-0"
          />
        )}
        <span>{t('team.noTasks')}</span>
      </div>
    );
  }

  if (displayMode === 'count') {
    // 镜像 worker 的任务卡按 run 分组展示，组头用共享 RunGroupHeader；
    // 无 workflow_run_id 的普通任务保持平铺（旧实现会在有 workflow 时把它们整个丢掉）。
    const { ungrouped, groups } = groupByWorkflowRun(tasks, workflowRuns ?? []);
    const maxPerRun = 4;
    return (
      <div className="flex flex-col flex-1 min-h-0" data-testid="team-area-task-planning-progress-section">
        <div className="shrink-0" data-testid="team-area-task-planning-progress">
          <div className="mb-4">
            <div className="flex items-center justify-between mb-2">
              <div className="flex items-end gap-1 text-text-strong">
                <span className="text-xs text-text-muted mr-1" data-testid="team-area-task-planning-completion-label">{t('team.planning.taskCompletion')}</span>
                <span
                  className="text-2xl font-semibold leading-none"
                  data-testid="team-area-task-planning-completed-count"
                >
                  {completedTasks}
                </span>
                <span className="text-sm leading-none pb-0.5" data-testid="team-area-task-planning-total-count">
                  / {totalTasks}
                </span>
              </div>
            </div>
            {teamMetrics && <div className="mb-2 text-xs text-text-muted" data-testid="team-area-task-planning-metric-scope">{t('team.planning.teamMetricScope')}</div>}
            <WorkflowAgentProgress runs={workflowRuns} />
            <CountProgressTrack
              tasks={metricTasks}
              runs={workflowRuns ?? []}
              sessionActive={sessionActive}
              sessionPaused={sessionPaused}
            />
          </div>
        </div>
        <div className="flex-1 overflow-y-auto">
          {ungrouped.length > 0 && (
            <CompactTaskList
              tasks={ungrouped}
              members={members}
              hideAssignee={hideAssignee ?? false}
              statusIconAtEnd={statusIconAtEnd}
              renderTaskIcon={renderTaskIcon}
              maxCollapsedCount={maxCollapsedCount}
              expanded={expanded}
              emptyText={t('team.noTasks')}
              emptyIllustration={emptyIllustration}
              workflowRuns={workflowRuns}
              sessionActive={sessionActive}
            />
          )}
          {groups.map((group) => {
            const visible = expanded ? group.items : group.items.slice(0, maxPerRun);
            const remaining = expanded ? 0 : group.items.length - visible.length;
            return (
              <div key={group.runId} className="border-b border-border last:border-b-0">
                <RunGroupHeader name={group.name} shortId={group.shortId} status={group.status} runId={group.runId} executor={group.executor} />
                <CompactTaskList
                  tasks={visible}
                  members={members}
                  hideAssignee={hideAssignee ?? false}
                  statusIconAtEnd={statusIconAtEnd}
                  renderTaskIcon={renderTaskIcon}
                  maxCollapsedCount={maxCollapsedCount}
                  expanded={expanded}
                  emptyText={t('team.noTasks')}
                  emptyIllustration={emptyIllustration}
                  workflowRuns={workflowRuns}
                  sessionActive={sessionActive}
                />
                {remaining > 0 && (
                  <div className="px-2 py-1 text-xs text-text-muted">{t('team.moreTasks', { count: remaining })}</div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col flex-1 min-h-0" data-testid="team-area-task-planning-progress-section">
      <ProgressBar metricTasks={metricTasks} groupedTasks={groupedTasks} workflowRuns={workflowRuns} teamMetrics={teamMetrics} sessionActive={sessionActive} sessionPaused={sessionPaused} />
      <div className="flex-1 overflow-y-auto" data-testid="team-area-task-planning-task-list">
        <CompactTaskList
          tasks={tasks}
          members={members}
          hideAssignee={hideAssignee ?? false}
          statusIconAtEnd={statusIconAtEnd}
          renderTaskIcon={renderTaskIcon}
          maxCollapsedCount={maxCollapsedCount}
          expanded={expanded}
          emptyText={t('team.noTasks')}
          emptyIllustration={emptyIllustration}
          workflowRuns={workflowRuns}
          sessionActive={sessionActive}
        />
      </div>
    </div>
  );
}

export function ViewSwitcher({
  view,
  onViewChange,
  showWorkflow = false,
}: {
  view: 'board' | 'list' | 'workflow';
  onViewChange: (view: 'board' | 'list' | 'workflow') => void;
  showWorkflow?: boolean;
}) {
  const { t } = useTranslation();
  const { tooltip, handlers: tooltipHandlers } = useAdaptiveTooltip();
  return (
    <div
      className="flex items-center gap-1 rounded-[4px] bg-secondary p-1"
      role="group"
      aria-label={t('team.planning.progressTitle')}
      data-testid="team-area-task-planning-view-switcher"
    >
      <button
        type="button"
        onClick={() => onViewChange('list')}
        data-testid="team-area-task-planning-view-list-button"
        className={`flex h-6 w-6 items-center justify-center rounded-[4px] transition-colors ${view === 'list' ? 'bg-card text-text shadow-sm' : 'text-text-muted hover:text-text'}`}
        aria-label={t('team.planning.views.list')}
        data-tooltip={t('team.planning.views.list')}
        aria-pressed={view === 'list'}
        {...tooltipHandlers}
      >
        <ListViewIcon className="h-4 w-4 shrink-0" aria-hidden="true" />
      </button>
      <button
        type="button"
        onClick={() => onViewChange('board')}
        data-testid="team-area-task-planning-view-board-button"
        className={`flex h-6 w-6 items-center justify-center rounded-[4px] transition-colors ${view === 'board' ? 'bg-card text-text shadow-sm' : 'text-text-muted hover:text-text'}`}
        aria-label={t('team.planning.views.board')}
        data-tooltip={t('team.planning.views.board')}
        aria-pressed={view === 'board'}
        {...tooltipHandlers}
      >
        <BoardViewIcon className="h-4 w-4 shrink-0" aria-hidden="true" />
      </button>
      {tooltip}
      {showWorkflow && (
        <button
          type="button"
          onClick={() => onViewChange('workflow')}
          data-testid="team-area-task-planning-view-workflow-button"
          className={`flex h-6 w-6 items-center justify-center rounded-[4px] transition-colors ${view === 'workflow' ? 'bg-card text-text shadow-sm' : 'text-text-muted hover:text-text'}`}
          aria-label={t('team.planning.views.workflow')}
          title={t('team.planning.views.workflow')}
          aria-pressed={view === 'workflow'}
        >
          <GitBranch className="h-4 w-4 shrink-0" aria-hidden="true" />
        </button>
      )}
    </div>
  );
}

export function TaskPlanningPanel({
  variant,
  tasks: unorderedTasks,
  metricTasks: suppliedMetricTasks,
  members,
  totalTasks,
  completedTasks,
  onExpand,
  hideExpandButton = false,
  hideAssignee = false,
  hideBorder = false,
  hideHeader = false,
  statusIconAtEnd = false,
  title,
  renderTaskIcon,
  maxCollapsedCount,
  expanded,
  emptyIllustration,
}: TaskPlanningPanelProps) {
  const { t } = useTranslation();
  const tasks = useMemo(() => sortTasksNewestFirst(unorderedTasks), [unorderedTasks]);
  const metricTasks = suppliedMetricTasks ?? tasks;
  const teamMetrics = suppliedMetricTasks !== undefined;
  const [selectedView, setView] = useState<'board' | 'list' | 'workflow'>('list');
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const conversationId = useOrganizationConversationKey(activeSessionId);
  const isProcessing = useChatStore((s) => s.runtimes[conversationId]?.isProcessing ?? false);
  const isPaused = useChatStore((s) => s.runtimes[conversationId]?.isPaused ?? false);
  const sessionActive = isProcessing && !isPaused;
  // Workflow events and history restoration belong to the base session.
  // Expert projections stay empty; RPCs below must keep the backend session ID.
  const workflowRuns = useSessionStore((s) => s.runtimes[conversationId]?.workflowRuns ?? []);
  const groupedTasks = useMemo(() => groupTasksByColumn(metricTasks, workflowRuns), [metricTasks, workflowRuns]);
  const boardTasks = useMemo(() => groupTasksByColumn(tasks, workflowRuns), [tasks, workflowRuns]);
  const visibleBoardColumns = useMemo(
    () => BOARD_COLUMNS.filter((column) => column.key !== 'failed' || boardTasks.failed.length > 0),
    [boardTasks.failed.length],
  );
  const view = selectedView === 'workflow' && workflowRuns.length === 0 ? 'list' : selectedView;

  // 普通任务 = 没有 run 归属的成员任务；镜像出来的 swarmflow 任务由树视图展示。
  const ordinaryTasks = useMemo(
    () => tasks.filter((task) => !task.workflow_run_id),
    [tasks],
  );

  if (variant === 'compact') {
    const allTasks = tasks;

    return (
      <div
        className={`flex flex-[2] flex-col overflow-hidden min-h-0 ${hideBorder ? '' : ' border-b border-border'}`}
        data-testid="team-area-task-planning-panel"
        data-variant="compact"
      >
        {hideHeader ? null : (
          <div
            className="flex w-full shrink-0 items-center justify-between bg-card px-4 py-3"
            data-testid="team-area-task-planning-header"
          >
            <div className="flex items-center gap-2">
              <img src={recentTasksIcon} width={16} height={16} aria-hidden="true" />
              <span className="text-sm font-medium text-text" data-testid="team-area-task-planning-title">
                {title ?? t('team.taskOverview')}
              </span>
            </div>
            {hideExpandButton ? null : (
              <button
                onClick={onExpand}
                data-testid="team-area-task-planning-expand-button"
                className="rounded p-2 text-text-muted  hover:bg-secondary hover:text-text"
                title={t('team.expand')}
              >
                <Maximize2 size={12} aria-hidden="true" />
              </button>
            )}
          </div>
        )}
        <ProgressSection
          key={conversationId}
          tasks={allTasks}
          metricTasks={metricTasks}
          teamMetrics={teamMetrics}
          sessionActive={sessionActive}
          sessionPaused={isPaused}
          groupedTasks={groupedTasks}
          completedTasks={completedTasks}
          totalTasks={totalTasks}
          displayMode="count"
          members={members}
          hideAssignee={hideAssignee}
          statusIconAtEnd={statusIconAtEnd}
          renderTaskIcon={renderTaskIcon}
          maxCollapsedCount={maxCollapsedCount}
          expanded={expanded}
          emptyIllustration={emptyIllustration}
          workflowRuns={workflowRuns}
        />
      </div>
    );
  }

  const viewSwitcher = <ViewSwitcher view={view} onViewChange={setView} showWorkflow={workflowRuns.length > 0} />;

  const header = (
    <div className="flex h-8 items-center justify-between gap-3 my-6">
      <h2 className="text-sm font-semibold leading-5 text-text-strong" data-testid="team-area-task-planning-view-title">
        {t('team.planning.progressTitle')}
      </h2>
      {viewSwitcher}
    </div>
  );

  return (
    <div className="flex-1 overflow-hidden bg-card" data-testid="team-area-task-planning-panel" data-variant="expanded">
      {view === 'list' ? (
        <div className="flex h-full min-h-0 flex-col px-6 pb-6" data-testid="team-area-task-planning-list-view">
          {header}
          {workflowRuns.length > 0 && activeSessionId ? (
            <>
              <ProgressBar key={conversationId} metricTasks={metricTasks} groupedTasks={groupedTasks} workflowRuns={workflowRuns} teamMetrics={teamMetrics} sessionActive={sessionActive} sessionPaused={isPaused} />
              {/* 普通任务（无 workflow_run_id）照常展示在 swarmflow 树上方：
                  以前只要会话里有 run 就把普通任务整段替换掉，teammate 同时跑
                  普通任务 + swarmflow 时普通任务会凭空消失。 */}
              {ordinaryTasks.length > 0 && (
                <div className="shrink-0" data-testid="team-area-task-planning-ordinary-tasks">
                  <CompactTaskList
                    tasks={ordinaryTasks}
                    members={members}
                    hideAssignee={hideAssignee ?? false}
                    statusIconAtEnd={statusIconAtEnd}
                    renderTaskIcon={renderTaskIcon}
                    maxCollapsedCount={maxCollapsedCount}
                    expanded={expanded}
                    emptyText={t('team.noTasks')}
                    emptyIllustration={emptyIllustration}
                    workflowRuns={workflowRuns}
                    sessionActive={sessionActive}
                  />
                </div>
              )}
              <SwarmflowTreeView runs={workflowRuns} sessionId={activeSessionId} />
            </>
          ) : (
            <ProgressSection
              key={conversationId}
              tasks={tasks}
              metricTasks={metricTasks}
              teamMetrics={teamMetrics}
              sessionActive={sessionActive}
              sessionPaused={isPaused}
              groupedTasks={groupedTasks}
              completedTasks={completedTasks}
              totalTasks={totalTasks}
              displayMode="percent"
              members={members}
              hideAssignee={hideAssignee}
              statusIconAtEnd={statusIconAtEnd}
              emptyIllustration={emptyIllustration}
            />
          )}
        </div>
      ) : view === 'workflow' ? (
        <div className="flex h-full flex-col px-6 pb-6" data-testid="team-area-task-planning-workflow-view">
          {header}
          <ProgressBar key={conversationId} metricTasks={metricTasks} groupedTasks={groupedTasks} workflowRuns={workflowRuns} teamMetrics={teamMetrics} sessionActive={sessionActive} sessionPaused={isPaused} />
          {workflowRuns.length > 0 && activeSessionId ? (
            <SwarmflowGraphView runs={workflowRuns} sessionId={activeSessionId} />
          ) : null}
        </div>
      ) : (
        <div className="flex h-full flex-col px-6 pb-6">
          {header}
          <ProgressBar
            key={conversationId}
            metricTasks={metricTasks}
            groupedTasks={boardTasks}
            workflowRuns={workflowRuns}
            teamMetrics={teamMetrics}
            allTaskCounts
            sessionActive={sessionActive}
            sessionPaused={isPaused}
          />

          <div
            className="min-h-0 flex-1 overflow-auto rounded-lg bg-secondary p-6"
            data-testid="team-area-task-planning-board"
          >
            <div
              className="grid min-w-[940px] gap-5"
              style={{ gridTemplateColumns: `repeat(${visibleBoardColumns.length}, minmax(220px, 1fr))` }}
              data-testid="team-area-task-planning-board-columns"
            >
              {visibleBoardColumns.map((column) => (
                <BoardColumn
                  key={column.key}
                  column={column}
                  tasks={boardTasks[column.key]}
                  members={members}
                  hideAssignee={hideAssignee}
                  workflowRuns={workflowRuns}
                />
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function BoardColumn({
  column,
  tasks,
  members,
  hideAssignee,
  workflowRuns,
}: {
  column: (typeof BOARD_COLUMNS)[number];
  tasks: SessionTeamTask[];
  members: TeamMember[];
  hideAssignee: boolean;
  workflowRuns: WorkflowRun[];
}) {
  const { t } = useTranslation();
  // Board columns bucket tasks by status and carry no group headers; same-run
  // mirrored task cards are clustered instead (run first-appearance order) so
  // they stay adjacent when multiple runs coexist.
  const clusteredTasks = clusterByWorkflowRun(tasks);

  return (
    <section className="min-w-0" data-testid="team-area-task-planning-board-column" data-variant={column.key}>
      <div
        className={`mb-3 inline-flex h-7 items-center rounded-full px-4 text-sm font-medium shadow-[var(--effect-task-column-pill-shadow)] ${column.pillClassName}`}
        data-testid="team-area-task-planning-board-column-title"
      >
        <span className={`mr-2 h-1.5 w-1.5 rounded-full ${column.dotClassName}`} />
        {t(column.labelKey)} {tasks.length}
      </div>
      <div className="space-y-3" data-testid="team-area-task-planning-board-column-task-list">
        {clusteredTasks.map((task) => {
          return <BoardTaskCard key={task.task_id} task={task} members={members} hideAssignee={hideAssignee} workflowRuns={workflowRuns} />;
        })}
      </div>
    </section>
  );
}

function BoardTaskCard({
  task,
  members,
  hideAssignee,
  workflowRuns,
}: {
  task: SessionTeamTask;
  members: TeamMember[];
  hideAssignee: boolean;
  workflowRuns: WorkflowRun[];
}) {
  const assigneeExists = isKnownTaskAssignee(task.assignee, members);
  const assigneeName = getMemberDisplayName(task.assignee || '');
  const title = getBoardTaskTitle(task);
  const content = getBoardTaskContent(task);
  // 镜像的 workflow phase 任务无 assignee：按 run 的 phase agents 渲染色块头像栈。
  const workers = task.workflow_run_id ? workflowPhaseWorkers(task, workflowRuns) : [];

  return (
    <article
      className="rounded-2xl border border-border bg-[var(--color-task-card-surface)] p-1 shadow-sm"
      data-testid="team-area-task-planning-board-task-card"
      data-variant={task.task_id}
    >
      <div className="rounded-2xl border border-border bg-card px-4 py-4">
        <h3
          className="truncate text-base font-medium leading-[18px] text-text-strong"
          title={title}
          data-testid="team-area-task-planning-board-task-title"
        >
          {title}
        </h3>
        {task.failure ? <ApplicationFailureNotice failure={task.failure} /> : content ? (
          <p
            className="mt-2 line-clamp-2 text-sm leading-5 text-text-muted"
            title={content}
            data-testid="team-area-task-planning-board-task-content"
          >
            {content}
          </p>
        ) : null}
        <TaskResourcePanel skills={task.skills} files={task.files} />
      </div>
      <div
        className="mt-3 flex h-8 items-center bg-[var(--color-task-card-surface)] px-1 pb-1"
        data-testid="team-area-task-planning-board-task-footer"
      >
        {!hideAssignee &&
          (workers.length > 0 ? (
            <WorkflowWorkerAvatarStack workers={workers} />
          ) : assigneeExists ? (
            <div title={assigneeName}>
              <TeamMemberAvatar
                member={task.assignee}
                alt={assigneeName}
                className="h-8 w-8 rounded-full"
                imageClassName="rounded-full"
              />
            </div>
          ) : (
            <UnassignedTeamAvatar className="h-8 w-8 rounded-full" />
          ))}
      </div>
    </article>
  );
}

/**
 * 一叠重叠头像（最多 3 个 + "+N" 芯片），与 workflow 树视图同一套身份映射：
 * 三方节点认 CLI 品牌脸、人类节点认人类脸、native 按名字哈希取插画。
 * 整个栈的 title 列出全部 worker 名（含被 +N 折叠的）。
 */
function WorkflowWorkerAvatarStack({ workers }: { workers: WorkflowAgent[] }) {
  const visible = workers.slice(0, 3);
  const extra = workers.length - visible.length;
  const names = workers.map((worker) => workflowAgentDisplayName(worker)).join(', ');
  return (
    <div
      className="flex items-center"
      title={names}
      data-testid="team-area-task-planning-board-worker-stack"
    >
      {visible.map((worker, index) => (
        <div key={worker.id} className={index > 0 ? '-ml-2 rounded-full ring-2 ring-[var(--color-task-card-surface)]' : 'rounded-full'}>
          <TeamMemberAvatar
            member={workflowAgentAvatarName(worker)}
            identity={workflowAgentIdentity(worker)}
            alt={workflowAgentAvatarName(worker)}
            className="h-8 w-8 rounded-full"
            imageClassName="rounded-full"
          />
        </div>
      ))}
      {extra > 0 && (
        <span className="-ml-2 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-secondary text-xs text-text-muted ring-2 ring-[var(--color-task-card-surface)]">
          +{extra}
        </span>
      )}
    </div>
  );
}

function TaskResourcePanel({ skills, files }: { skills?: string[]; files?: string[] }) {
  const { t } = useTranslation();
  const skillCount = skills?.length ?? 0;
  const fileCount = files?.length ?? 0;
  const hasSkills = skillCount > 0;
  const hasFiles = fileCount > 0;
  const [activeTab, setActiveTab] = useState<'skills' | 'files'>('skills');

  if (!hasSkills && !hasFiles) {
    return null;
  }

  let resolvedActiveTab: 'skills' | 'files' = 'files';
  if (activeTab === 'files' && hasFiles) {
    resolvedActiveTab = 'files';
  } else if (hasSkills) {
    resolvedActiveTab = 'skills';
  }
  const activeItems = resolvedActiveTab === 'skills' ? skills : files;

  return (
    <div className="mt-4 rounded-lg bg-secondary px-3 py-3" data-testid="team-area-task-planning-board-task-resources">
      <div
        className="flex h-6 items-center gap-4 border-b border-border"
        role="tablist"
        aria-label={t('team.planning.resources')}
        data-testid="team-area-task-planning-resources-tabs"
      >
        {hasSkills && (
          <ResourceTab
            label={t('team.planning.skills')}
            count={skillCount}
            active={resolvedActiveTab === 'skills'}
            onClick={() => setActiveTab('skills')}
          />
        )}
        {hasFiles && (
          <ResourceTab
            label={t('team.planning.files')}
            count={fileCount}
            active={resolvedActiveTab === 'files'}
            onClick={() => setActiveTab('files')}
          />
        )}
      </div>
      <div className="min-h-[44px] pt-3">
        {activeItems?.map((item) => (
          <ResourceLine
            key={`${resolvedActiveTab}-${item}`}
            icon={
              resolvedActiveTab === 'skills' ? (
                <Puzzle className="h-4 w-4 shrink-0 text-muted" aria-hidden="true" />
              ) : (
                <File className="h-4 w-4 shrink-0 text-muted" aria-hidden="true" />
              )
            }
            label={item}
          />
        ))}
      </div>
    </div>
  );
}

function ResourceTab({
  label,
  count,
  active = false,
  onClick,
}: {
  label: string;
  count: number;
  active?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      className="relative flex h-6 items-start gap-1 text-xs focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
      onClick={onClick}
      role="tab"
      aria-selected={active}
    >
      <span className={active ? 'font-medium text-text-strong' : 'text-text'}>{label}</span>
      <span className="flex h-4 min-w-4 items-center justify-center rounded-full bg-secondary px-1 text-[10px] leading-4 text-text-strong">
        {count}
      </span>
      {active && <span className="absolute -bottom-px left-0 h-0.5 w-6 bg-text-strong" />}
    </button>
  );
}

function ResourceLine({ icon, label }: { icon: ReactNode; label: string }) {
  return (
    <div className="mb-2 flex items-center gap-1 text-xs text-text last:mb-0">
      {icon}
      <span className="truncate">{label}</span>
    </div>
  );
}
