import { isConversationDraft } from '../../services/serviceIdentity';
import {
  ensureSessionRuntimes,
  useChatStore,
  useGoalStore,
  useHarnessStore,
  usePlanStore,
  useSessionStore,
  useTodoStore,
} from '../../stores';
import { rememberTeamPermissionSelection } from '../../config/permissionProfiles';
import type { AgentMode, ModelSelection, Permission, Session } from '../../types';
import { toDisplaySessionTitle } from '../../utils/documentMessage';

export const NEW_CONVERSATION_ID = 'new';

export function moveConversationDraft(sourceId: string, targetId: string): boolean {
  const store = useChatStore.getState();
  const source = store.getRuntime(sourceId);
  if (sourceId === targetId || !source?.inputValue || !store.getRuntime(targetId)) return false;
  store.setInputValue(targetId, source.inputValue, source.inputSkillPositions);
  store.setInputValue(sourceId, '');
  return true;
}

interface ConversationRuntimeSettings {
  mode: AgentMode;
  selectedModelName: string | null;
  selectedModelSelection?: ModelSelection | null;
  projectDir?: string | null;
  persistSession?: boolean;
  selectedPermissionProfile?: Permission;
}

export type NewConversationEntrySettings = Pick<
  ConversationRuntimeSettings,
  'mode' | 'selectedModelName' | 'selectedModelSelection'
>;

export function resolveNewConversationEntrySettings(
  targetMode: AgentMode,
  defaultModelName: string | null,
  currentModelName: string | null,
  pendingSettings?: NewConversationEntrySettings | null,
): NewConversationEntrySettings {
  if (pendingSettings) return pendingSettings;
  return {
    mode: targetMode,
    selectedModelName: defaultModelName ?? currentModelName ?? null,
  };
}

const locallyCreatedConversations = new Map<string, Session>();

export function createConversationTitle(content: string): string {
  return toDisplaySessionTitle(content.replace(/\{\{skill:[^}]+\}\}/g, ''));
}

function applyRuntimeSettings(
  sessionId: string,
  { mode, selectedModelName, selectedModelSelection, projectDir, persistSession = false }: ConversationRuntimeSettings,
): void {
  ensureSessionRuntimes(sessionId);
  useSessionStore.getState().setMode(sessionId, mode);
  // 新会话的模型由 sessionStore 按“上次稳定选择 -> 自定义 -> 免费 -> 空”初始化；
  // 这里的旧名称只用于恢复已创建会话，避免再次覆盖稳定 ID 选择。
  if (selectedModelName && !isConversationDraft(sessionId)) {
    useSessionStore.getState().setSelectedModelName(sessionId, selectedModelName);
  }
  if (selectedModelSelection !== undefined) {
    useSessionStore.getState().setSelectedModelSelection(sessionId, selectedModelSelection);
  }
  if (projectDir) {
    useSessionStore.getState().setProjectDirectory(sessionId, projectDir);
  }
  useSessionStore.getState().setPersistSession(sessionId, persistSession);
}

export function resetNewConversationRuntime(settings: ConversationRuntimeSettings, draftId = NEW_CONVERSATION_ID): void {
  const preservedDraft = useChatStore.getState().getRuntime(draftId)?.inputValue ?? '';
  const preservedSkillPositions = useChatStore.getState().getRuntime(draftId)?.inputSkillPositions ?? [];
  // 草稿会话（'new'）的专家/专家团选择、技能选择与输入草稿一样只存在于内存 runtime
  // （sessionStore 对 'new' 刻意不落 localStorage），removeRuntime 重建会丢，
  // 表现为切到其他会话再回新建页时技能 tag / 专家 tag 消失而文字还在（#5771）。
  const previousRuntime = useSessionStore.getState().getRuntime(draftId);
  const preservedAgentSelection =
    previousRuntime?.agentSelectionIntent.kind === 'select' ? previousRuntime.agentSelectionIntent : null;
  const preservedAgentGroupSelection =
    previousRuntime?.agentGroupSelectionIntent.kind === 'select' ? previousRuntime.agentGroupSelectionIntent : null;
  const preservedTeamGroupIdentity = previousRuntime?.teamGroupIdentity ?? null;
  const preservedSelectedSkills = [...(previousRuntime?.selectedSkills ?? [])];
  useChatStore.getState().removeRuntime(draftId);
  useSessionStore.getState().removeRuntime(draftId);
  useTodoStore.getState().removeRuntime(draftId);
  useHarnessStore.getState().removeRuntime(draftId);
  useGoalStore.getState().removeRuntime(draftId);
  usePlanStore.getState().removeRuntime(draftId);
  applyRuntimeSettings(draftId, settings);
  if (preservedAgentSelection) {
    useSessionStore.getState().setAgentSelectionIntent(draftId, preservedAgentSelection);
  }
  if (preservedAgentGroupSelection) {
    useSessionStore.getState().setAgentGroupSelectionIntent(draftId, preservedAgentGroupSelection);
  }
  if (preservedTeamGroupIdentity) {
    useSessionStore.getState().setTeamGroupIdentity(draftId, preservedTeamGroupIdentity);
  }
  for (const skill of preservedSelectedSkills) {
    useSessionStore.getState().addSelectedSkill(draftId, skill);
  }
  useChatStore.getState().setInputValue(draftId, preservedDraft, preservedSkillPositions);
  useChatStore.getState().setActiveSessionId(draftId);
}

export function registerCreatedConversation(
  sessionId: string,
  settings: ConversationRuntimeSettings,
  createdAt = Date.now(),
  initialContent = '',
  workContext: Partial<Pick<Session, 'project_id' | 'project_dir' | 'work_mode' | 'persist_session'>> = {},
): Session {
  applyRuntimeSettings(sessionId, settings);
  if (settings.mode === 'team' && settings.selectedPermissionProfile) {
    rememberTeamPermissionSelection(sessionId, settings.selectedPermissionProfile);
  }
  useChatStore.getState().setProcessing(sessionId, true);

  const timestamp = new Date(createdAt).toISOString();
  const session: Session = {
    session_id: sessionId,
    title: createConversationTitle(initialContent),
    project_id: workContext.project_id || '',
    project_dir: workContext.project_dir || settings.projectDir || '',
    persist_session: workContext.persist_session === true,
    work_mode: workContext.work_mode,
    mode: settings.mode,
    model_selection: useSessionStore.getState().getRuntime(sessionId)?.selectedModelSelection ?? null,
    status: 'active',
    message_count: 0,
    created_at: timestamp,
    updated_at: timestamp,
    last_message_at: createdAt,
    last_user_message_at: createdAt,
    is_processing: true,
  };
  locallyCreatedConversations.set(sessionId, session);
  useSessionStore.getState().addSession(session);
  return session;
}

export function forgetCreatedConversation(sessionId: string): void {
  locallyCreatedConversations.delete(sessionId);
}

export function isConversationMissing(
  sessionId: string,
  initialDataLoaded: boolean,
  sessions: Session[],
): boolean {
  return initialDataLoaded
    && !locallyCreatedConversations.has(sessionId)
    && !sessions.some((session) => session.session_id === sessionId);
}
