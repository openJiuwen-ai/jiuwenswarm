import type { TeamHistoryPanelState } from './teamHistoryPanelRestore';
import type { SessionRuntime, TeamMember } from '../stores/sessionStore';

function isEmptyValue(value: unknown): boolean {
  return value === undefined || value === null || value === '';
}

function mergeFields<T extends object>(previous: T, incoming: T): T {
  const merged = { ...previous };
  for (const key of Object.keys(incoming) as (keyof T)[]) {
    if (!isEmptyValue(incoming[key]) || isEmptyValue(previous[key])) merged[key] = incoming[key];
  }
  return merged;
}

export function mergeById<T extends object>(history: T[], current: T[], getId: (item: T) => string): T[] {
  const byId = new Map(history.map(item => [getId(item), item]));
  for (const item of current) {
    const id = getId(item);
    const existing = byId.get(id);
    byId.set(id, existing ? mergeFields(existing, item) : item);
  }
  return [...byId.values()];
}

function rosterById(members: TeamMember[] = [], departedMembers: TeamMember[] = []) {
  const entries = new Map<string, { member: TeamMember; departed: boolean }>();
  for (const member of departedMembers) entries.set(member.member_id, { member, departed: true });
  // A restarted member can still have an identity in the old departed directory.
  for (const member of members) entries.set(member.member_id, { member, departed: false });
  return entries;
}

type CachedRoster = Pick<SessionRuntime, 'teamMembers' | 'teamDepartedMembers'>;
type RestoredRoster = Pick<TeamHistoryPanelState,
  'members' | 'departedMembers' | 'rosterSnapshotSource' | 'memberRegisteredAt' | 'snapshotDepartedIds'
>;

export function mergeRestoredTeamRoster(
  restored: RestoredRoster,
  initial: CachedRoster | undefined,
  current: CachedRoster | undefined,
) {
  const result = rosterById(restored.members, restored.departedMembers);
  const before = rosterById(initial?.teamMembers, initial?.teamDepartedMembers);
  const after = rosterById(current?.teamMembers, current?.teamDepartedMembers);
  const explicitDepartures = new Set(restored.snapshotDepartedIds);
  for (const id of before.keys()) {
    if (!after.has(id)) result.delete(id);
  }
  for (const [id, entry] of after) {
    const previous = before.get(id);
    const loaded = result.get(id);
    // Requests can finish after a live registration, status change or shutdown.
    const unchanged = previous?.member === entry.member && previous.departed === entry.departed;
    const authoritative = restored.rosterSnapshotSource === 'live';
    if (unchanged && !loaded && authoritative && !entry.departed && !entry.member.workflow_run_id) continue;
    if (unchanged && loaded) {
      const transitionTime = loaded.departed ? loaded.member.timestamp : restored.memberRegisteredAt?.[id];
      const newerTransition = entry.departed !== loaded.departed && transitionTime && transitionTime > entry.member.timestamp;
      if (authoritative || explicitDepartures.has(id) || newerTransition) {
        // Sparse lifecycle events can omit names and avatars. Execution belongs to the restored lifecycle.
        const { execution_status: _previousExecution, ...known } = entry.member;
        result.set(id, { ...loaded, member: mergeFields<TeamMember>(known, loaded.member) });
        continue;
      }
      if (restored.rosterSnapshotSource === 'db') {
        // Persisted fields may enrich an identity without changing its last known activity.
        const member = {
          ...mergeFields(entry.member, loaded.member),
          status: entry.member.status,
          execution_status: entry.member.execution_status,
          timestamp: entry.member.timestamp,
        };
        result.set(id, { member, departed: entry.departed });
        continue;
      }
    }
    result.set(id, {
      departed: entry.departed,
      member: loaded ? mergeFields(loaded.member, entry.member) : entry.member,
    });
  }
  const members: TeamMember[] = [];
  const departedMembers: TeamMember[] = [];
  for (const { member, departed } of result.values()) {
    (departed ? departedMembers : members).push(member);
  }
  return { members, departedMembers };
}
