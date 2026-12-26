import { useChatStore, useSessionStore, useTeamSelectorStore } from '../../stores';

/** Release sessions blocked by AGENT_GROUP_NOT_INSTALLED after a reinstall.
 *
 * Installing happens on the management page, where ChatPanel is unmounted. The
 * install action therefore clears the store directly; a window event alone
 * would be missed and the conversation would stay locked until a refresh.
 */
export function clearAgentGroupUnavailable(groupId: string): void {
  const changed = groupId.trim();
  if (!changed) return;

  const chatStore = useChatStore.getState();
  const sessionStore = useSessionStore.getState();
  const activeSessionId = chatStore.activeSessionId;
  let cleared = false;

  for (const [sessionId, runtime] of Object.entries(sessionStore.runtimes)) {
    if (runtime?.agentGroupBinding === changed) {
      chatStore.setAgentGroupUnavailable(sessionId, false);
      cleared = true;
    }
  }

  // The active session may not have its binding in the runtime map yet; keep
  // the previous ChatPanel fallback for that window.
  if (activeSessionId && !sessionStore.runtimes[activeSessionId]?.agentGroupBinding) {
    chatStore.setAgentGroupUnavailable(activeSessionId, false);
    cleared = true;
  }

  if (cleared && activeSessionId) {
    void useTeamSelectorStore.getState().fetchTeams(activeSessionId);
  }
}
