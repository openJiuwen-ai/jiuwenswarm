/**
 * Whether any agent of a team is executing.
 *
 * The model selector of a team session stays disabled while an agent is
 * executing. `isProcessing` alone cannot tell: the backend reports that
 * processing finished as soon as the leader gives up retrying, even while a
 * member is still executing.
 */

/** State of one agent as the backend reports it. */
export interface TeamAgentState {
  member_id?: string;
  /** Lifecycle state of the agent, such as `ready`, `busy`, `paused` or `starting`. */
  status?: string | null;
  /** State of the agent's current round, such as `idle`, `running` or `starting`. */
  execution_status?: string | null;
}

/** Round states in which an agent is running a round or moving between rounds. */
const EXECUTING_EXECUTION_STATUSES: ReadonlySet<string> = new Set([
  'starting',
  'running',
  'cancel_requested',
  'cancelling',
  'completing',
]);

/**
 * Lifecycle states in which an agent is being brought up to run a round.
 *
 * `busy` is deliberately left out: it stays on a leader after the team was
 * paused, when nothing is executing any more.
 */
const EXECUTING_MEMBER_STATUSES: ReadonlySet<string> = new Set(['starting', 'restarting']);

function normalize(value: string | null | undefined): string {
  return typeof value === 'string' ? value.trim() : '';
}

/** Return whether one agent is executing. An unknown state counts as not executing. */
export function isAgentExecuting(agent: TeamAgentState | null | undefined): boolean {
  if (!agent) return false;
  return (
    EXECUTING_EXECUTION_STATUSES.has(normalize(agent.execution_status))
    || EXECUTING_MEMBER_STATUSES.has(normalize(agent.status))
  );
}

/** Return whether a team session with history can switch its single model while idle. */
export function isTeamModelSwitchable(params: {
  isTeamMode: boolean;
  hasHistory: boolean;
  organizationTeam?: { is_owner?: boolean } | null;
}): boolean {
  // Scheduled-task (cron) team sessions are allowed to switch single models once idle;
  // model groups remain blocked by ChatModelSelector and backend session.selection.set.
  return Boolean(
    params.isTeamMode
    && params.hasHistory
    && (!params.organizationTeam || params.organizationTeam.is_owner),
  );
}

/** Return whether the leader or any member of the team is executing. */
export function isTeamExecuting(
  leader: TeamAgentState | null | undefined,
  members: readonly TeamAgentState[],
): boolean {
  return isAgentExecuting(leader) || members.some(isAgentExecuting);
}

/** Read the leader's state out of a team snapshot. */
export function readSnapshotLeader(snapshot: { leader?: unknown } | null | undefined): TeamAgentState | null {
  const leader = snapshot?.leader;
  if (!leader || typeof leader !== 'object') return null;
  const row = leader as Record<string, unknown>;
  const memberId = typeof row.member_id === 'string' ? row.member_id.trim() : '';
  return memberId
    ? {
        member_id: memberId,
        status: typeof row.status === 'string' ? row.status : null,
        execution_status: typeof row.execution_status === 'string' ? row.execution_status : null,
      }
    : null;
}

/** Apply one status notification to an agent's stored state; return the same object when nothing changed. */
export function applyAgentStateEvent(
  agent: TeamAgentState | null | undefined,
  event: { type?: string; member_id?: string; new_status?: string; status?: string; execution_status?: string | null },
): TeamAgentState | null {
  if (!agent || !event.type?.startsWith('team.member.')) return agent ?? null;
  // A notification of another member says nothing about this agent.
  if (event.member_id !== undefined && event.member_id !== agent.member_id) return agent;
  if (event.type === 'team.member.execution_changed') {
    const next = event.execution_status ?? event.new_status;
    if (typeof next !== 'string' || next === agent.execution_status) return agent;
    return { ...agent, execution_status: next };
  }
  if (event.type === 'team.member.status_changed') {
    if (typeof event.new_status !== 'string' || event.new_status === agent.status) return agent;
    return { ...agent, status: event.new_status };
  }
  return agent;
}
