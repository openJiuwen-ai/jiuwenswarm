import type { ModelSelection } from '../../types';

/** Collaboration is available only to interactive single-agent Work and Code chats. */
export function supportsMultiModelCollaboration(mode: string | undefined, cronId?: string | null): boolean {
  return !cronId && (
    mode === 'agent' || Boolean(mode?.startsWith('agent.')) ||
    mode === 'code' || mode === 'code.normal' || mode === 'code.plan'
  );
}

export function supportsConversationModelGroups(mode: string | undefined, cronId?: string | null): boolean {
  return !cronId && (
    supportsMultiModelCollaboration(mode) ||
    mode === 'team' || mode?.startsWith('team.work.') === true || mode?.startsWith('team.code.') === true
  );
}

export function buildConversationModelPayload(settings: {
  mode?: string;
  selectedModelName: string | null;
  selectedModelSelection?: ModelSelection | null;
  cronId?: string | null;
}): { model_name?: string; model_selection?: ModelSelection } {
  return settings.selectedModelSelection?.id
    ? { model_selection: { ...settings.selectedModelSelection } }
    : settings.selectedModelName
      ? { model_name: settings.selectedModelName }
      : {};
}
