/**
 * TeamPanel data sources are independent: `session.list` supplies session
 * titles, `team.list` supplies the enterprise control-plane records. A failure
 * in one source must not discard the teams returned by the other one, and a
 * refresh failure must not clear an already rendered list.
 */

export type TeamPanelLoadStatus = 'ok' | 'partial' | 'failed';

export type TeamPanelLoadSource = 'sessions' | 'control';

export interface TeamPanelLoadOutcome {
  status: TeamPanelLoadStatus;
  failedSources: TeamPanelLoadSource[];
}

export async function loadTeamPanelSources<TSession, TControl>(
  loadSessions: () => Promise<TSession[]>,
  loadControlTeams: () => Promise<TControl[]>,
): Promise<{
  sessionRows: TSession[] | null;
  controlTeams: TControl[] | null;
  outcome: TeamPanelLoadOutcome;
}> {
  const [sessionResult, controlResult] = await Promise.allSettled([
    loadSessions(),
    loadControlTeams(),
  ]);
  const failedSources: TeamPanelLoadSource[] = [];
  const sessionRows = sessionResult.status === 'fulfilled' ? sessionResult.value : null;
  const controlTeams = controlResult.status === 'fulfilled' ? controlResult.value : null;
  if (sessionResult.status === 'rejected') failedSources.push('sessions');
  if (controlResult.status === 'rejected') failedSources.push('control');
  const status: TeamPanelLoadStatus =
    failedSources.length === 0 ? 'ok' : failedSources.length === 2 ? 'failed' : 'partial';
  return { sessionRows, controlTeams, outcome: { status, failedSources } };
}

/** A failed refresh keeps the last rendered teams instead of blanking the page. */
export function teamsAfterLoad<T>(previous: T[], next: T[], status: TeamPanelLoadStatus): T[] {
  return status === 'failed' ? previous : next;
}

export interface ControlPlaneTeamFields {
  name: string;
  sessionCount?: number;
  teamId?: string;
  status?: unknown;
  memberCount?: number;
}

/**
 * `team.list` 失败时，base 只由 session.list 重建，会丢掉控制面下发的运行
 * 状态与停止按钮。按团队名把上一次成功取得的控制面字段补回去，并保留仅存在
 * 于控制面、当前没有会话行的团队。
 */
export function keepControlPlaneOnPartial<T extends ControlPlaneTeamFields>(
  base: T[],
  previous: T[],
  controlFailed: boolean,
  invalidatedNames: ReadonlySet<string> = new Set(),
): T[] {
  if (!controlFailed || previous.length === 0) {
    return base;
  }
  const previousByName = new Map<string, T>();
  for (const team of previous) {
    if (team.teamId && !invalidatedNames.has(team.name)) previousByName.set(team.name, team);
  }
  const baseNames = new Set(base.map((team) => team.name));
  const merged = base.map((team) => {
    const previousTeam = previousByName.get(team.name);
    if (!previousTeam) return team;
    // sessionCount 来自本轮 session.list 的聚合，必须用本轮值；只回填控制面字段。
    return {
      ...team,
      teamId: previousTeam.teamId,
      status: previousTeam.status,
      memberCount: previousTeam.memberCount,
    } as T;
  });
  for (const team of previous) {
    if (team.teamId && !baseNames.has(team.name) && !invalidatedNames.has(team.name)) {
      merged.push(team);
    }
  }
  return merged;
}
