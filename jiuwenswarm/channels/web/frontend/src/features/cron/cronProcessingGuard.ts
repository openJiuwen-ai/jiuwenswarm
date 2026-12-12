/** Identify scheduled-run sessions for the live transport subscription. */
export function isCronExecutionSession(sessionId: string): boolean {
  return sessionId.startsWith('cron_') || sessionId.startsWith('__cron__');
}
