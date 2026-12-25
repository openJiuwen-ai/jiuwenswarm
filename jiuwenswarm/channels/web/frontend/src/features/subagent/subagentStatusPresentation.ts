import type { Subagent, SubagentClosedReason, SubagentStatus, SubagentTurnOutcome } from '../../types/subagent';

export type SubagentStatusTone = 'running' | 'waiting' | 'success' | 'danger' | 'neutral';

export function getSubagentStatusTone(
  status: SubagentStatus,
  closedReason?: SubagentClosedReason | null,
  turnOutcome?: SubagentTurnOutcome | null,
): SubagentStatusTone {
  if (status === 'running') return 'running';
  if (status === 'idle') {
    if (turnOutcome === 'failed') return 'danger';
    return turnOutcome === 'cancelled' ? 'neutral' : 'waiting';
  }
  if (closedReason === 'failed' || closedReason === 'evicted' || turnOutcome === 'failed') return 'danger';
  return 'success';
}

export function getSubagentStatusLabelKey(
  status: SubagentStatus,
  closedReason?: SubagentClosedReason | null,
  turnOutcome?: SubagentTurnOutcome | null,
): string {
  if (status === 'running') return 'subagent.running';
  if (status === 'idle') {
    if (turnOutcome === 'failed') return 'subagent.failed';
    if (turnOutcome === 'cancelled') return 'subagent.cancelled';
    return 'subagent.idle';
  }
  if (closedReason === 'failed' || closedReason === 'evicted' || turnOutcome === 'failed') return 'subagent.failed';
  return 'subagent.closed';
}

type AvatarStatus = Pick<Subagent, 'status' | 'closed_reason' | 'turn_outcome'>;

function outcomeAvatarState(agent: AvatarStatus) {
  if (agent.closed_reason === 'failed' || agent.turn_outcome === 'failed' || agent.closed_reason === 'evicted')
    return 'error';
  if (agent.closed_reason === 'cancelled' || agent.turn_outcome === 'cancelled') return 'cancelled';
  return agent.closed_reason === 'completed' || agent.turn_outcome === 'completed' ? 'done' : 'default';
}

/** The portrait keeps the outcome of the latest turn until the next one starts. */
export function subagentAvatarState(agent: AvatarStatus) {
  if (agent.status === 'running') return 'running';
  return outcomeAvatarState(agent);
}

/** Roster state describes the latest turn only. Returning to idle does not erase that turn's outcome. */
export function subagentTurnAvatarState(agent: AvatarStatus, latest: boolean, hasResult: boolean) {
  if (latest) {
    if (agent.status === 'running') return 'running';
    const outcome = outcomeAvatarState(agent);
    if (outcome !== 'default') return outcome;
  }
  return hasResult ? 'done' : 'default';
}
