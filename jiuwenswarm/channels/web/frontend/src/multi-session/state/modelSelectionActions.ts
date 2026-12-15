import { nativeConnections, webRequest } from '../../services/webClient';
import { useChatStore } from '../../stores/chatStore';
import { isModelSelectionAvailable, useSessionStore } from '../../stores/sessionStore';
import type { ModelSelection } from '../../types';
import { entityServiceId, isConversationDraft } from '../../services/serviceIdentity';
import { getWorkspaceContext } from '../../services/nativeWorkspaceStorage';
import { rememberWorkspaceChoice, workspaceChoice } from './workspaceModelChoice';

let nextPick = 0;
let lastAcceptedPick = 0;
const pending = new Map<string, { count: number; accepted: number }>();

export function selectConversationModelName(sessionId: string, name: string): void {
  const sources = nativeConnections.modelMenuSources(sessionId);
  if (sources.length) {
    const choice = workspaceChoice(entityServiceId(sessionId)!, sources, name);
    if (!choice || !useSessionStore.getState().getRuntime(sessionId)) return;
    lastAcceptedPick = ++nextPick;
    const request = pending.get(sessionId);
    if (request) request.accepted = lastAcceptedPick;
    rememberWorkspaceChoice(choice);
  }
  useSessionStore.getState().setSelectedModelName(sessionId, name);
}

/** Workbench and desktop forms use the same selection validation and persistence. */
export async function selectConversationModel(sessionId: string, selection: ModelSelection): Promise<void> {
  if (useChatStore.getState().getRuntime(sessionId)?.isProcessing) throw new Error('CONVERSATION_BUSY');
  const store = useSessionStore.getState();
  if (!store.runtimes[sessionId]) throw new Error('TARGET_INACTIVE');
  const service = nativeConnections.serviceFor(sessionId);
  const sources = nativeConnections.modelMenuSources(sessionId);
  const choice = workspaceChoice(entityServiceId(sessionId)!, sources, selection);
  const available = sources.length && selection.type === 'model' ? Boolean(choice)
    : isModelSelectionAvailable(selection, service?.models ?? store.chatAvailableModels, service?.modelGroups ?? store.availableModelGroups);
  if (!available) throw new Error('MODEL_UNAVAILABLE');
  const pick = ++nextPick;
  if (!isConversationDraft(sessionId)) {
    const workspace = getWorkspaceContext();
    const request = pending.get(sessionId) ?? { count: 0, accepted: 0 };
    pending.set(sessionId, request);
    request.count += 1;
    try {
      await webRequest('session.selection.set', { session_id: sessionId, model_selection: selection });
      if (workspace !== getWorkspaceContext() || request.accepted > pick || !store.getRuntime(sessionId)) return;
      request.accepted = pick;
    } finally {
      request.count -= 1;
      if (!request.count) pending.delete(sessionId);
    }
  }
  if (choice && pick > lastAcceptedPick) {
    lastAcceptedPick = pick;
    rememberWorkspaceChoice(choice);
    const active = useChatStore.getState().activeSessionId;
    if (active && active !== sessionId && isConversationDraft(active)) store.refreshDraftModels(active, [], []);
  }
  store.setSelectedModelSelection(sessionId, selection);
}
