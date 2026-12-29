import type { TeamTask } from '../../stores/sessionStore';
import type { TaskColumnKey } from './shared';
import type { WorkflowRun, WorkflowStatus } from './workflowTypes';
import { isWorkflowRunEnded, workflowPhaseForTask } from './workflowTypes';

const phaseColumns = new Map<WorkflowStatus, TaskColumnKey>([
  ['completed', 'completed'],
  ['failed', 'failed'],
  ['stopped', 'cancelled'],
  ['running', 'running'],
  ['paused', 'running'],
  ['waiting_for_human', 'running'],
]);

function phaseColumn(status: WorkflowStatus | undefined, runStatus: WorkflowStatus): TaskColumnKey | undefined {
  if (!status) return undefined;
  if (status === 'planned' || status === 'pending') {
    return isWorkflowRunEnded(runStatus) ? 'cancelled' : 'waiting';
  }
  return phaseColumns.get(status);
}

const phaseTaskStatus: Record<TaskColumnKey, TeamTask['status']> = {
  waiting: 'pending',
  running: 'in_progress',
  completed: 'completed',
  failed: 'cancelled',
  cancelled: 'cancelled',
};

/** Workflow updates and team snapshots arrive independently. Keep inferred cards out of the store. */
export function withMissingWorkflowTasks(tasks: TeamTask[], runs: WorkflowRun[]): TeamTask[] {
  if (!runs.length) return tasks;
  const ids = new Set(tasks.map((task) => task.task_id));
  const missing: TeamTask[] = [];
  for (const run of runs) {
    for (const phase of run.phases ?? []) {
      const id = `${run.id}:${phase.id}`;
      if (!phase.id || ids.has(id)) continue;
      const column = phaseColumn(phase.status, run.status);
      if (!column) continue;
      ids.add(id);
      missing.push({
        task_id: id,
        workflow_run_id: run.id,
        title: phase.name || phase.id,
        status: phaseTaskStatus[column],
      });
    }
  }
  return missing.length ? [...tasks, ...missing] : tasks;
}

/** Resolve a board column from authoritative workflow phase or application failure metadata. */
export function resolveBoardTaskColumn(
  task: TeamTask,
  runs: WorkflowRun[],
  fallback: (task: TeamTask) => TaskColumnKey,
): TaskColumnKey {
  const matched = workflowPhaseForTask(task, runs);
  if (matched) return phaseColumn(matched.phase.status, matched.run.status) ?? fallback(task);
  if (task.task_id.startsWith('application:') && task.status === 'cancelled' && task.failure) {
    return 'failed';
  }
  return fallback(task);
}

/** Completed tasks out of all displayed tasks, including unsuccessful ones. */
export function getTaskProgressPercent(tasks: Pick<TeamTask, 'status'>[]): number {
  return tasks.length ? Math.floor(tasks.filter((task) => task.status === 'completed').length * 100 / tasks.length) : 0;
}

export const getCompletedTaskPercent = getTaskProgressPercent;

export function isRunningTaskStatus(status: TeamTask['status']): boolean {
  return status === 'planning' || status === 'in_progress' || status === 'in_review';
}

/** Runtime activity controls animation; stopping a member does not cancel its tasks. */
export function withMemberExecutionState(
  tasks: TeamTask[],
  members: { member_id: string; execution_status?: string | null }[],
): TeamTask[] {
  const inactive = new Set(members.filter(member =>
    ['idle', 'cancelled', 'completed', 'failed', 'interrupted', 'stopped', 'timed_out'].includes((member.execution_status ?? '').toLowerCase()),
  ).map(member => member.member_id));
  return tasks.map(task => !task.workflow_run_id && !task.task_id.startsWith('application:') &&
    (task.status === 'planning' || task.status === 'in_progress') && !task.progress_frozen && inactive.has(task.assignee ?? '')
    ? { ...task, progress_frozen: true } : task);
}

export function getTaskEstimateLimit(task: TeamTask): number {
  if (task.workflow_run_id) return 0;
  if (isRunningTaskStatus(task.status)) return 0.9;
  return task.status === 'pending' ? 0.1 : 0;
}

const ESTIMATE_STORAGE_PREFIX = 'jiuwenclaw_team_progress_estimates:';

/**
 * Restore estimates persisted by saveTaskProgressEstimates. Refresh drops the in-memory store, so the
 * board would otherwise show 0% until the tasks advance again (issue #7144).
 * Entries without a known limit are returned as-is: the board may not have restored their task yet,
 * and dropping them here would lose the estimate permanently.
 */
export function loadTaskProgressEstimates(
  conversationId: string,
  limits: Record<string, number>,
): Record<string, number> {
  try {
    // Reading the property itself throws when storage is blocked, so the probe must stay inside.
    if (typeof sessionStorage === 'undefined') return {};
    const stored = JSON.parse(sessionStorage.getItem(`${ESTIMATE_STORAGE_PREFIX}${conversationId}`) || 'null');
    if (!stored || typeof stored !== 'object' || Array.isArray(stored)) return {};
    const restored: Record<string, number> = {};
    for (const [taskId, value] of Object.entries(stored as Record<string, unknown>)) {
      if (typeof value !== 'number' || !Number.isFinite(value)) continue;
      const limit = limits[taskId];
      restored[taskId] = limit === undefined ? value : Math.min(limit, Math.max(0, value));
    }
    return restored;
  } catch {
    return {};
  }
}

/** Persist estimates for the current tab so an F5 keeps the frozen progress (issue #7144). */
export function saveTaskProgressEstimates(
  conversationId: string,
  estimates: Record<string, number>,
): void {
  try {
    if (typeof sessionStorage === 'undefined') return;
    const key = `${ESTIMATE_STORAGE_PREFIX}${conversationId}`;
    if (Object.keys(estimates).length) sessionStorage.setItem(key, JSON.stringify(estimates));
    else sessionStorage.removeItem(key);
  } catch {
    // Storage may be unavailable; the in-memory estimate still works.
  }
}

/**
 * Merge stored estimates into the live task list: keep entries whose task the board has not restored
 * yet, clamp candidates to their current limits, and drop live tasks that are no longer candidates
 * (completed/cancelled), so a stale entry cannot come back.
 */
export function mergeTaskProgressEstimates(
  liveIds: string[],
  limits: Record<string, number>,
  saved: Record<string, number>,
  persisted: Record<string, number>,
): Record<string, number> {
  const live = new Set(liveIds);
  return {
    ...Object.fromEntries(Object.entries(persisted).filter(([id]) => !live.has(id))),
    ...Object.fromEntries(Object.entries(limits).map(([id, limit]) => [
      id, Math.min(limit, Math.max(0, saved[id] ?? persisted[id] ?? 0)),
    ])),
  };
}

/** A workflow is one work item; its mirrored phase tasks must not be counted again. */
export function getExecutionProgress(
  tasks: TeamTask[],
  runs: WorkflowRun[],
  estimates: Record<string, number> = {},
): { percent: number; estimated: boolean } {
  const runIds = new Set(runs.map((run) => run.id));
  const ordinaryTasks = tasks.filter((task) => !task.workflow_run_id || !runIds.has(task.workflow_run_id));
  let ended = 0;
  let estimated = false;
  for (const task of ordinaryTasks) {
    if (task.status === 'completed') {
      ended += 1;
    } else {
      const fraction = Math.min(getTaskEstimateLimit(task), Math.max(0, estimates[task.task_id] ?? 0));
      ended += fraction;
      estimated ||= fraction > 0;
    }
  }
  for (const run of runs) {
    if (run.status === 'completed') {
      ended += 1;
      continue;
    }
    const counts = getWorkflowAgentCounts([run]);
    const phaseTasks = tasks.filter((task) => task.workflow_run_id === run.id);
    const fraction = counts && counts.total > 0
      ? counts.ended / counts.total
      : getCompletedTaskPercent(phaseTasks) / 100;
    // Ended nodes include failures. Only a completed run may contribute 100%.
    ended += Math.min(0.99, fraction);
  }
  const total = ordinaryTasks.length + runs.length;
  return { percent: total ? ended * 100 / total : 0, estimated };
}

export function hasRunningTask(tasks: TeamTask[], runs: WorkflowRun[], sessionActive: boolean): boolean {
  return tasks.some((task) => {
    if (!isRunningTaskStatus(task.status) || task.progress_frozen) return false;
    if (!task.workflow_run_id) return task.task_id.startsWith('application:') || sessionActive;
    const run = runs.find((item) => item.id === task.workflow_run_id);
    const phase = workflowPhaseForTask(task, runs)?.phase;
    return run?.status === 'running' && phase?.status === 'running';
  });
}

/** Run-level counters already include child phases; never sum phase counters here. */
export function getWorkflowAgentCounts(runs: WorkflowRun[]): { ended: number; total: number } | null {
  if (!runs.length || runs.some((run) =>
    run.agent_count == null || run.completed_agent_count == null ||
    !Number.isInteger(run.agent_count) || !Number.isInteger(run.completed_agent_count) ||
    run.agent_count < 0 || run.completed_agent_count < 0 || run.completed_agent_count > run.agent_count
  )) return null;
  return runs.reduce((counts, run) => ({
    total: counts.total + run.agent_count!,
    ended: counts.ended + run.completed_agent_count!,
  }), { total: 0, ended: 0 });
}
