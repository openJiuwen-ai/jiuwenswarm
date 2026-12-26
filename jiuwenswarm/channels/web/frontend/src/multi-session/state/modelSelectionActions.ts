import { webRequest } from '../../services/webClient';
import { useChatStore } from '../../stores/chatStore';
import { isModelSelectionAvailable, useSessionStore } from '../../stores/sessionStore';
import type { ModelSelection } from '../../types';
import { NEW_CONVERSATION_ID } from './newConversationLifecycle';

/** Workbench and desktop forms use the same selection validation and persistence. */
export async function selectConversationModel(
  sessionId: string,
  selection: ModelSelection,
  options?: { moaModelEnabled?: boolean },
): Promise<void> {
  if (useChatStore.getState().getRuntime(sessionId)?.isProcessing) throw new Error('CONVERSATION_BUSY');
  const store = useSessionStore.getState();
  if (!store.runtimes[sessionId]) throw new Error('TARGET_INACTIVE');
  if (!isModelSelectionAvailable(selection, store.chatAvailableModels, store.availableModelGroups)) {
    throw new Error('MODEL_UNAVAILABLE');
  }
  store.setSelectedModelSelection(sessionId, selection);
  if (typeof options?.moaModelEnabled === 'boolean') {
    store.setMoaModelEnabled(sessionId, options.moaModelEnabled);
  }
  if (sessionId !== NEW_CONVERSATION_ID) {
    await webRequest('session.selection.set', {
      session_id: sessionId,
      model_selection: selection,
      ...(typeof options?.moaModelEnabled === 'boolean'
        ? { moa_model_enabled: options.moaModelEnabled }
        : {}),
    });
  }
}

export async function setConversationMoaModelEnabled(
  sessionId: string,
  selection: ModelSelection,
  enabled: boolean,
): Promise<void> {
  if (selection.type !== 'model_group' || !selection.id) throw new Error('MODEL_GROUP_REQUIRED');
  if (useChatStore.getState().getRuntime(sessionId)?.isProcessing) throw new Error('CONVERSATION_BUSY');
  const store = useSessionStore.getState();
  if (!store.runtimes[sessionId]) throw new Error('TARGET_INACTIVE');
  if (!isModelSelectionAvailable(selection, store.chatAvailableModels, store.availableModelGroups)) {
    throw new Error('MODEL_UNAVAILABLE');
  }
  store.setMoaModelEnabled(sessionId, enabled);
  if (sessionId !== NEW_CONVERSATION_ID) {
    try {
      await webRequest('session.selection.set', {
        session_id: sessionId,
        model_selection: selection,
        moa_model_enabled: enabled,
      });
    } catch (error) {
      useSessionStore.getState().setMoaModelEnabled(sessionId, !enabled);
      throw error;
    }
  }
}
