import { clearPreviewableArtifacts } from '../../components/ArtifactsPanel/artifactPreviewRegistry';
import { parseConversationKey } from '../../stores/chatStore';
import { attachmentDraftsBySession, clearAttachmentDrafts } from '../sessionAssets/attachmentDraftRegistry';
import { entityServiceId, type NativeWorkspaceOwner } from '../../services/serviceIdentity';
import { clearWorkspaceStorage, setWorkspaceContext } from '../../services/nativeWorkspaceStorage';
import { restoreWorkspaceRoute, releaseWorkspaceRoute } from '../../multi-session/routing/useChatRoute';
import { restoreWorkspaceGoals } from '../../stores/goalStore';
import {
  PROJECT_SESSION_PAGE_SIZE, useChatStore, useGoalStore, useHarnessStore, usePlanStore, useSessionStore,
  useTodoStore, useWorkspaceStore,
} from '../../stores';
import { useSubagentStore } from '../../stores/subagentStore';
import { useTeamSelectorStore } from '../../stores/teamSelectorStore';

function clearModelCatalog(): void {
  useSessionStore.setState({
    modelsLoaded: false, availableModels: [], chatAvailableModels: [], availableModelGroups: [], defaultModelName: null,
  });
}

export function activateNativeWorkspace(owner: NativeWorkspaceOwner, defaultConnection: string): void {
  clearModelCatalog();
  setWorkspaceContext({ owner, defaultConnection });
  restoreWorkspaceRoute();
  restoreWorkspaceGoals();
}

export function releaseNativeWorkspace(owner: NativeWorkspaceOwner): void {
  const services = new Set(owner.services.map(({ id }) => id));
  const owned = (key: string | null | undefined) => !!key && services.has(entityServiceId(parseConversationKey(key).sessionId)!);
  const chat = useChatStore.getState();
  const sessions = useSessionStore.getState();
  const stores = [chat, sessions, useGoalStore.getState(), useHarnessStore.getState(), usePlanStore.getState(),
    useTodoStore.getState(), useSubagentStore.getState(), useTeamSelectorStore.getState()];
  for (const store of stores) {
    for (const key of Object.keys(store.runtimes)) if (owned(key)) store.removeRuntime(key);
  }
  for (const key of attachmentDraftsBySession.keys()) if (owned(key)) clearAttachmentDrafts(key);
  if (owned(chat.activeSessionId)) chat.setActiveSessionId(null);
  useSessionStore.setState((state) => ({
    currentSession: owned(state.currentSession?.session_id) ? null : state.currentSession,
    sessions: state.sessions.filter((item) => !owned(item.session_id)),
  }));
  clearModelCatalog();
  const keep = <T>(rows: Record<string, T>) => Object.fromEntries(Object.entries(rows).filter(([key]) => !owned(key)));
  useWorkspaceStore.setState((state) => ({
    conversationLimit: PROJECT_SESSION_PAGE_SIZE,
    projects: state.projects.filter((item) => !owned(item.project_id)),
    pinnedSessions: state.pinnedSessions.filter((item) => !owned(item.session_id)),
    projectSessions: keep(state.projectSessions),
    projectSessionTotals: keep(state.projectSessionTotals),
    sessionVisibility: keep(state.sessionVisibility),
    expandedProjectIds: keep(state.expandedProjectIds),
    selectedProject: owned(state.selectedProject?.project_id) ? null : state.selectedProject,
    serviceErrors: {},
    isLoadingProjects: false,
    error: null,
  }));
  clearPreviewableArtifacts();
  clearWorkspaceStorage(owner);
  setWorkspaceContext();
  restoreWorkspaceGoals();
  releaseWorkspaceRoute();
}
