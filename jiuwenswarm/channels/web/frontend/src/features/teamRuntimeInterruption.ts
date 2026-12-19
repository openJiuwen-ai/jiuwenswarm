import { useSessionStore } from '../stores/sessionStore';
import { captureTeamConnectionPresentation } from './teamConnectionPresentation';

/** Freeze presentation without rewriting persisted task/member history. */
export function freezeTeamExecutionPresentation(sessionId: string, reason?: 'runtime_unavailable'): void {
  const store = useSessionStore.getState();
  const runtime = store.getRuntime(sessionId);
  store.freezeRunningTeamTasks(sessionId, undefined, reason);
  if (runtime?.mode !== 'team') return;
  const captured = captureTeamConnectionPresentation(runtime.mode, runtime.teamMembers);
  store.setTeamConnectionPresentation(sessionId, captured ? { ...captured, ...(reason ? { reason } : {}) } : null);
}
