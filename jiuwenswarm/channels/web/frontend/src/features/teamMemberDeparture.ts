/**
 * 成员离队口径（前端唯一出口）。
 *
 * - 离队（shut_down）：永久离开名册。快照对账、@ 候选都不能把它带回来，否则用户能
 *   @ 到一个后端无法唤醒的成员；但它做过的任务还在，名字 / 头像要从离队目录里查。
 * - 退役中（shutdown_requested）：还在名册上（最后可能落到 dormant），但已不接新消息，
 *   不能出现在 @ 候选里。
 * - 休眠（dormant）不算离队——它仍在名册上，被点名即可唤醒。
 */

import type { TeamMember } from '../stores/sessionStore';

interface RosterMember {
  member_id: string;
  status?: string;
  workflow_run_id?: string;
}

function normalizedStatus(status: unknown): string {
  return typeof status === 'string' ? status.trim().toLowerCase() : '';
}

export function isDepartedTeamMemberStatus(status: unknown): boolean {
  return normalizedStatus(status) === 'shut_down';
}

export function isRetiringTeamMemberStatus(status: unknown): boolean {
  return normalizedStatus(status) === 'shutdown_requested';
}

/** 还能接到消息（可作为 @ 候选、算作活跃成员）：离队和退役中的成员都不行。 */
export function isReachableTeamMemberStatus(status: unknown): boolean {
  return !isDepartedTeamMemberStatus(status) && !isRetiringTeamMemberStatus(status);
}

export interface TeamRosterSnapshot {
  members?: unknown;
  departed_members?: unknown;
  members_source?: string;
  members_live?: boolean;
  /** The leader's own state; the roster never lists the leader. */
  leader?: unknown;
}

export function readSnapshotRoster(
  snapshot: TeamRosterSnapshot,
  currentMembers: TeamMember[],
  departedMembers: TeamMember[],
): {
  members: TeamMember[];
  departedMembers: TeamMember[];
  reportedDepartedIds: string[];
  source: 'live' | 'db';
} | null {
  const source = typeof snapshot.members_source === 'string' ? snapshot.members_source.trim() : '';
  if (!source || source === 'empty') return null;
  const departedRows = snapshot.departed_members ?? [];
  if (!Array.isArray(snapshot.members) || !Array.isArray(departedRows)) return null;

  const readId = (row: { member_id?: unknown } | null) =>
    typeof row?.member_id === 'string' ? row.member_id.trim() : '';
  // If an identity cannot be read, absence from the remaining rows cannot prove departure.
  const live = (source === 'live' || source === 'live-scoped') && snapshot.members_live !== false
    && snapshot.members.every(readId) && departedRows.every(readId);
  const knownById = new Map([...departedMembers, ...currentMembers].map(member => [member.member_id, member]));
  const timestamp = Date.now();
  const members = new Map<string, TeamMember>();
  const departed = new Map<string, TeamMember>();
  const reportedDepartedIds = new Set<string>();
  for (const [rows, isDeparted] of [[snapshot.members, false], [departedRows, true]] as const) {
    for (const row of rows) {
      const memberId = readId(row);
      if (!memberId) continue;
      const known = departed.get(memberId) ?? members.get(memberId) ?? knownById.get(memberId);
      const status = isDeparted ? 'shut_down' : (typeof row.status === 'string' ? row.status.trim() : '');
      // Persisted rows can predate the local member's latest lifecycle event.
      const explicitDeparture = isDepartedTeamMemberStatus(status);
      if (!explicitDeparture && reportedDepartedIds.has(memberId)) continue;
      if (explicitDeparture) reportedDepartedIds.add(memberId);
      const keepLocalStatus = known && !explicitDeparture && (!live || !status);
      const member: TeamMember = {
        ...known,
        id: known?.id ?? `team-snapshot-${memberId}`,
        member_id: memberId,
        status: keepLocalStatus ? known.status : status,
        timestamp: keepLocalStatus ? known.timestamp : timestamp,
      };
      for (const key of ['name', 'mode', 'role', 'workflow_run_id', 'agent_template', 'display_name'] as const) {
        if (typeof row[key] === 'string' && row[key]) member[key] = row[key];
      }
      if ((live || !keepLocalStatus) && (row.execution_status === null || typeof row.execution_status === 'string')) {
        member.execution_status = row.execution_status;
      }
      if (row.cli_agent === null || typeof row.cli_agent === 'string') member.cli_agent = row.cli_agent;
      if (isDepartedTeamMemberStatus(member.status)) {
        departed.set(memberId, member);
        members.delete(memberId);
      } else {
        members.set(memberId, member);
      }
    }
  }
  if (!members.size && !departed.size) return null;
  return {
    members: [...members.values()],
    departedMembers: [...departed.values()],
    reportedDepartedIds: [...reportedDepartedIds],
    source: live ? 'live' : 'db',
  };
}

/**
 * 用 team.snapshot 对账名册。
 *
 * - snapshotMembers 是快照里的在册成员；旧后端还会把离队成员混在里面，这里一并剔除。
 * - departedIds 是快照显式列出的离队成员：断线期间漏掉的 shutdown 事件靠它收敛。
 * - changedIds 是对账请求期间收到过实时事件的成员，以实时状态为准，快照不覆盖。
 * - 例外是镜像出来的 swarmflow worker（带 workflow_run_id）：它们只存在于前端、
 *   不会出现在 team.db 名册里，快照缺席不代表已被移除，原样保留（删掉会把 run
 *   的 worker 连同分组一起抹掉）。
 * - 非实时快照（db / live+db）只补不删：它可能读到不完整的名册，
 *   缺席不代表成员已离队，因此未出现在快照里的现有成员原样保留。
 *
 * 返回 null 表示快照里没有任何可对账的成员，调用方应保持现状。
 */
export function reconcileSnapshotRoster<T extends RosterMember>(
  snapshotMembers: T[],
  departedIds: ReadonlySet<string>,
  currentMembers: T[],
  changedIds: ReadonlySet<string>,
  options: { authoritative?: boolean } = {},
): { members: T[]; reconciledMemberIds: string[] } | null {
  const authoritative = options.authoritative !== false;
  const reconciledMemberIds = [
    ...snapshotMembers.map((member) => member.member_id),
    ...departedIds,
  ].filter((memberId) => !changedIds.has(memberId));
  if (reconciledMemberIds.length === 0) return null;

  const snapshotMemberIds = new Set(snapshotMembers.map((member) => member.member_id));
  const members = snapshotMembers.flatMap((member) => {
    if (!changedIds.has(member.member_id)) {
      return departedIds.has(member.member_id) || isDepartedTeamMemberStatus(member.status) ? [] : [member];
    }
    const currentMember = currentMembers.find((candidate) => candidate.member_id === member.member_id);
    return currentMember ? [currentMember] : [];
  });
  for (const member of currentMembers) {
    if (snapshotMemberIds.has(member.member_id)) continue;
    if (changedIds.has(member.member_id) || (!departedIds.has(member.member_id) && (!authoritative || member.workflow_run_id))) {
      members.push(member);
    }
  }
  return { members, reconciledMemberIds: [...new Set(reconciledMemberIds)] };
}
