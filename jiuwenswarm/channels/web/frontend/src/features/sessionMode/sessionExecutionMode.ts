/**
 * The execution mode the server last reported for a Session.
 *
 * The Session runtime keeps only the Agent/Team base mode, so the work/code
 * profile is lost. A `mode.set` names the full route it expects to replace;
 * rebuilding that route from the base mode and the project's work mode can
 * name a route the Session never had. A legacy `mode=agent` Session in a code
 * project normalizes to `agent.work.normal` on the server, so merging the base
 * with `work_mode=code` produces `agent.code.normal` and the CAS conflicts on
 * every attempt. Keep the server's canonical mode for the next expectation;
 * the target mode still follows the project.
 *
 * This is a cache, not authoritative state: it is seeded whenever a Session is
 * restored or the server reports a mode change, and cleared when the Session is
 * deleted.
 */

const executionModes = new Map<string, string>();

/**
 * Whether `mode` is a switchable execution route (e.g. `agent.code.normal`).
 * Base `agent` / `team` names carry no profile, and `team.design` is a work
 * mode that cannot be committed through `mode.set`.
 */
function isCanonicalExecutionMode(mode: string | null | undefined): mode is string {
  if (typeof mode !== 'string') return false;
  const trimmed = mode.trim();
  if (!trimmed.includes('.') || trimmed === 'team.design') return false;
  const base = trimmed.split('.', 1)[0];
  return base === 'agent' || base === 'team';
}

/** Record the mode the server returned (mode.set / mode.get / Session metadata). */
export function rememberSessionExecutionMode(
  sessionId: string | null | undefined,
  mode: string | null | undefined,
): void {
  if (!sessionId || !isCanonicalExecutionMode(mode)) return;
  executionModes.set(sessionId, mode.trim());
}

/** The canonical mode to use as the next `mode.set` expectation, if known. */
export function sessionExecutionMode(sessionId: string | null | undefined): string | undefined {
  return sessionId ? executionModes.get(sessionId) : undefined;
}

/** Drop the cached mode when its Session leaves this view. */
export function forgetSessionExecutionMode(sessionId: string | null | undefined): void {
  if (sessionId) executionModes.delete(sessionId);
}
