import { useChatStore } from '../stores/chatStore';
import { useSessionStore } from '../stores/sessionStore';
import { captureTeamConnectionPresentation } from './teamConnectionPresentation';

/** Freeze presentation without rewriting persisted task/member history. */
export function freezeTeamExecutionPresentation(sessionId: string): void {
  const store = useSessionStore.getState();
  const runtime = store.getRuntime(sessionId);
  if (runtime?.mode !== 'team') return;
  store.freezeRunningTeamTasks(sessionId);
  store.setTeamConnectionPresentation(
    sessionId,
    captureTeamConnectionPresentation(runtime.mode, runtime.teamMembers),
  );
}

/** A confirmed missing Worker/Team cannot finish its old foreground stream. */
export function settleUnavailableTeamRuntime(sessionId: string, expectedTurnRevision?: number): boolean {
  const chat = useChatStore.getState();
  const runtime = chat.getRuntime(sessionId);
  if (useSessionStore.getState().getRuntime(sessionId)?.mode !== 'team') return false;
  if (expectedTurnRevision !== undefined && runtime?.turnRevision !== expectedTurnRevision) return false;
  chat.markInterruptSettled(sessionId);
  chat.setProcessing(sessionId, false);
  chat.setThinking(sessionId, false);
  chat.setPaused(sessionId, false);
  chat.closeReasoning(sessionId);
  chat.stopStreaming(sessionId);
  for (const message of chat.getRuntime(sessionId)?.messages ?? []) {
    if (message.isStreaming && message.id.startsWith('team-leader-')) {
      chat.updateMessage(sessionId, message.id, { isStreaming: false });
    }
  }
  freezeTeamExecutionPresentation(sessionId);
  return true;
}
