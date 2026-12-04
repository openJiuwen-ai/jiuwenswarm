/** 这些 Tool 成功后名册会新增成员（成员此时还没被启动）。后端会补发
 * `team.member.registered`，但那一帧一旦丢掉，右侧团队栏会一直空着，直到
 * 有人 @ 起某个成员或整页刷新。所以成功后主动对齐一次名册。
 * 与后端 `team_helpers._ROSTER_MUTATING_TOOLS` 保持一致。 */
export const TEAM_ROSTER_TOOL_NAMES: ReadonlySet<string> = new Set([
  'build_team',
  'spawn_teammate',
  'spawn_human_agent',
  'spawn_bridge_agent',
  'spawn_expert',
]);

/** A leader on a third-party harness shows a team tool under its MCP namespace:
 * Claude Code `mcp__<server>__spawn_teammate`, Codex `mcp__<server>.spawn_teammate`.
 * Mirrors the backend `team_helpers._bare_tool_name`. */
export function bareToolName(toolName: string): string {
  if (!toolName.startsWith('mcp__')) return toolName;
  const afterServer = toolName.slice(toolName.lastIndexOf('__') + 2);
  return afterServer.slice(afterServer.lastIndexOf('.') + 1);
}

/** Whether a successful call to this tool may have added members to the roster. */
export function isTeamRosterToolName(toolName: string): boolean {
  return TEAM_ROSTER_TOOL_NAMES.has(bareToolName(toolName));
}
