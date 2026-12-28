import type { ModelSelection } from '../../types';

/** PTC sessions use a concrete model. Other modes retain their existing group behavior. */
export function allowsConversationModelGroups(mode: string | undefined): boolean {
  return mode !== 'ptc' && !mode?.startsWith('ptc.');
}

/** Collaboration is available only to interactive single-agent Work and Code chats. */
export function supportsMultiModelCollaboration(mode: string | undefined, cronId?: string | null): boolean {
  return !cronId && (
    mode === 'agent' || Boolean(mode?.startsWith('agent.')) ||
    mode === 'code' || mode === 'code.normal' || mode === 'code.plan'
  );
}

export function isModelGroupMoaToggleVisible(settings: {
  mode?: string;
  selectedModelSelection?: ModelSelection | null;
  cronId?: string | null;
}): boolean {
  return supportsMultiModelCollaboration(settings.mode, settings.cronId)
    && settings.selectedModelSelection?.type === 'model_group'
    && Boolean(settings.selectedModelSelection.id);
}

export function buildConversationModelPayload(settings: {
  mode?: string;
  selectedModelName: string | null;
  selectedModelSelection?: ModelSelection | null;
  cronId?: string | null;
  moaModelEnabled?: boolean;
}): { model_name?: string; model_selection?: ModelSelection; moa_model_enabled?: boolean } {
  const selection = settings.selectedModelSelection?.type === 'model_group' && !allowsConversationModelGroups(settings.mode)
    ? null
    : settings.selectedModelSelection;
  const payload: { model_name?: string; model_selection?: ModelSelection; moa_model_enabled?: boolean } =
    selection?.id
      ? { model_selection: { ...selection } }
      : settings.selectedModelName
        ? { model_name: settings.selectedModelName }
        : {};
  if (
    typeof settings.moaModelEnabled === 'boolean'
    && isModelGroupMoaToggleVisible(settings)
  ) {
    payload.moa_model_enabled = settings.moaModelEnabled;
  }
  return payload;
}
