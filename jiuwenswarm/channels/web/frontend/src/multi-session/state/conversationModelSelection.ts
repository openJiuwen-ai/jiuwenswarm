import type { ModelSelection } from '../../types';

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
  const payload: { model_name?: string; model_selection?: ModelSelection; moa_model_enabled?: boolean } =
    settings.selectedModelSelection?.id
      ? { model_selection: { ...settings.selectedModelSelection } }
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
