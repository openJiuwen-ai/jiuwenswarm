import { useEffect, useState } from 'react';
import { supportsMultiModelCollaboration } from '../../multi-session/state/conversationModelSelection';
import { useTranslation } from 'react-i18next';
import { requestSettingsModule } from '../../features/settings/settingsNavigation';
import { selectionFromModel } from '../../features/settings/modules/models/modelGroupAdapters';
import { isConversationDraft, isNativeModelSelection } from '../../services/serviceIdentity';
import { nativeConnections, webRequest } from '../../services/webClient';
import { useChatStore } from '../../stores/chatStore';
import {
  isModelCatalogPending,
  isModelSelectionAvailable,
  resolveAvailableModelSelection,
  resolveChatModelSelection,
  useSessionStore,
} from '../../stores/sessionStore';
import type { ModelSelection } from '../../types';
import ModelPicker, { type ModelPickerPresentation } from '../ModelPicker';
import { isEnterprise } from '../../edition';
import { useTeamSelectorStore } from '../../stores/teamSelectorStore';
import { useTeamOrganizationUiEnabled } from '../../features/teamOrganization/featureConfig';
import { selectConversationModel, selectConversationModelName } from '../../multi-session/state/modelSelectionActions';

function openModelSettings(): void {
  requestSettingsModule('models');
}

function sameModelSelection(left: ModelSelection | null, right: ModelSelection | null): boolean {
  if (!left || !right) return left === right;
  return left.type === right.type
    && left.id === right.id
    && (left.type !== 'model_group' || left.route_id === right.route_id);
}

export default function ChatModelSelector({
  disabled: disabledByParent = false,
  locked = false,
  lockedTitle,
  sessionId,
  includeModelGroups: modelGroupsOverride,
  testIdPrefix = 'chat-panel-model-selector',
  allowModelGroups = true,
  pickerPresentation,
  showWhenEmpty = false,
}: {
  disabled?: boolean;
  /** Blocks picking another model while keeping the deleted-model fallback
   * running. Lifted while the current selection is unavailable so the user can
   * pick a working model again. */
  locked?: boolean;
  /** Tooltip shown while the selector is locked. */
  lockedTitle?: string;
  /** Session this selector edits. Surfaces that own a session (the design
   * canvas) pass it explicitly: `activeSessionId` follows the app route and can
   * point at another conversation while the surface stays mounted (#5394). */
  sessionId?: string;
  allowModelGroups?: boolean;
  includeModelGroups?: boolean;
  testIdPrefix?: string;
  pickerPresentation?: ModelPickerPresentation;
  showWhenEmpty?: boolean;
}): JSX.Element | null {
  const disabled = disabledByParent || isEnterprise();
  const { t } = useTranslation();
  const activeSessionId = useChatStore((state) => state.activeSessionId);
  const boundSessionId = sessionId || activeSessionId;
  const service = nativeConnections.serviceFor(boundSessionId);
  const menuSources = nativeConnections.modelMenuSources(boundSessionId);
  const workspaceDraft = menuSources.length > 0 && isConversationDraft(boundSessionId);
  const showLocalEntries = !service || service.transport === 'local' || menuSources.length > 0;
  const models = useSessionStore((state) => service?.models ?? state.chatAvailableModels);
  const modelGroups = useSessionStore((state) => service?.modelGroups ?? state.availableModelGroups);
  const organizationEnabled = useTeamOrganizationUiEnabled();
  const selectedChildTeam = useTeamSelectorStore((state) => {
    if (!organizationEnabled) return undefined;
    const runtime = state.runtimes[boundSessionId ?? ''];
    return runtime?.teams.find((team) =>
      team.team_id === runtime.selectedTeamId && team.organization_id && !team.is_owner,
    );
  });
  const selectedModelName = useSessionStore(
    (state) => state.runtimes[boundSessionId ?? '']?.selectedModelName ?? null,
  );
  const selectedModelSelection = useSessionStore(
    (state) => state.runtimes[boundSessionId ?? '']?.selectedModelSelection ?? null,
  );
  const defaultModelName = useSessionStore((state) => service ? service.defaultModel : state.defaultModelName);
  const setSelectedModelSelection = useSessionStore((state) => state.setSelectedModelSelection);
  const [selectionError, setSelectionError] = useState('');
  const mode = useSessionStore((state) =>
    state.runtimes[boundSessionId ?? '']?.mode ?? (isConversationDraft(boundSessionId) ? 'agent' : undefined),
  );
  const cronId = useSessionStore((state) =>
    state.currentSession?.session_id === boundSessionId
      ? state.currentSession.cron_id
      : state.sessions.find((session) => session.session_id === boundSessionId)?.cron_id,
  );
  const singleAgent = supportsMultiModelCollaboration(mode, cronId);
  const groupsAllowed = allowModelGroups && modelGroupsOverride !== false && !cronId;
  const includeModelGroups = groupsAllowed;
  const selectableGroups = groupsAllowed ? modelGroups : [];

  // Deleted/disabled model groups must fall back and be written back (#5424).
  useEffect(() => {
    if (selectedChildTeam) return;
    if (!boundSessionId || disabled) return;
    if (workspaceDraft) return;
    if (!selectedModelSelection || isNativeModelSelection(selectedModelSelection)) return;
    // Empty catalog means models.list has not arrived yet — not that the selection
    // was deleted. Clearing here races metadata restore on refresh (#5860).
    if (isModelCatalogPending(models, modelGroups)) return;
    if (isModelSelectionAvailable(selectedModelSelection, models, selectableGroups)) return;
    if (useChatStore.getState().getRuntime(boundSessionId)?.isProcessing) return;
    const next = resolveAvailableModelSelection(selectedModelSelection, models, selectableGroups);
    if (sameModelSelection(next, selectedModelSelection)) return;
    setSelectionError('');
    if (!next) {
      setSelectedModelSelection(boundSessionId, null);
      return;
    }
    setSelectedModelSelection(boundSessionId, next);
    if (isConversationDraft(boundSessionId)) return;
    void webRequest('session.selection.set', {
      session_id: boundSessionId,
      model_selection: next,
    }).catch((error: unknown) => {
      setSelectionError(
        error instanceof Error && error.message ? error.message : t('chat.modelSelector.selectionFailed'),
      );
    });
  }, [
    boundSessionId,
    workspaceDraft,
    groupsAllowed,
    disabled,
    selectedModelSelection,
    selectedChildTeam,
    models,
    selectableGroups,
    setSelectedModelSelection,
    t,
  ]);

  // Preserve the saved stable choice until the catalog is available.
  const selected = workspaceDraft || (menuSources.length && selectedModelName)
    ? null : resolveChatModelSelection(models, selectedModelName, defaultModelName);
  const inferredSelection =
    selectedModelSelection
    ?? selectionFromModel(selected)
    ?? null;
  const catalogPending = isModelCatalogPending(models, modelGroups);
  const nativeSelection = selectedModelSelection && isNativeModelSelection(selectedModelSelection);
  const selectionUnavailable = nativeSelection
    ? !nativeConnections.localInferenceModel(boundSessionId, selectedModelSelection.id)
    : Boolean(selectedModelSelection) && !catalogPending
      && !isModelSelectionAvailable(selectedModelSelection, models, selectableGroups);
  const healedSelection = selectedModelSelection && !workspaceDraft && !nativeSelection && selectionUnavailable
    ? resolveAvailableModelSelection(selectedModelSelection, models, selectableGroups)
    : inferredSelection;
  const pickLocked = locked && !selectionUnavailable;
  const pickerSelection =
    singleAgent && healedSelection?.type === 'model_group'
      ? { type: 'model_group' as const, id: healedSelection.id }
      : healedSelection;
  const hasSelectableGroup =
    includeModelGroups && selectableGroups.some((group) => group.enabled !== false && Boolean(group.model_group_id));
  if (!showWhenEmpty && !selected && !pickerSelection && !models.length && !menuSources.length
    && !hasSelectableGroup && !singleAgent) return null;

  const persistSelection = async (next: ModelSelection) => {
    if (selectedChildTeam) return;
    if (!boundSessionId || disabled || pickLocked || useChatStore.getState().getRuntime(boundSessionId)?.isProcessing) return;
    setSelectionError('');
    try {
      await selectConversationModel(boundSessionId, next);
    } catch (error) {
      const code = error instanceof Error ? error.message : '';
      setSelectionError(['CONVERSATION_BUSY', 'MODEL_UNAVAILABLE', 'TARGET_INACTIVE'].includes(code)
        ? t(`chat.modelSelector.errors.${code}`) : code || t('chat.modelSelector.selectionFailed'));
    }
  };

  return (
    <div className="chat-model-selector" data-testid={`${testIdPrefix}-wrap`}
      title={pickLocked ? lockedTitle : undefined} data-locked={pickLocked || undefined}>
      <ModelPicker
        {...pickerPresentation}
        catalog={service}
        menuSources={menuSources}
        onRetryCatalog={(id) => {
          // loadModels publishes the error on the affected source.
          void nativeConnections.loadModels(id).catch(() => undefined);
        }}
        hideAddModel={!showLocalEntries || pickerPresentation?.hideAddModel}
        testIdPrefix={testIdPrefix}
        value={selectedChildTeam?.execution_model_name ?? selected?.model_name ?? selectedModelName}
        selection={selectedChildTeam?.execution_model_selection ?? pickerSelection}
        includeModelGroups={includeModelGroups}
        unavailableSelectionLabel={nativeSelection && selectionUnavailable
          ? t('chat.modelSelector.remoteUnavailableLabel')
          : undefined}
        onChange={(modelName) => {
          if (selectedChildTeam) return;
          if (!boundSessionId || disabled || pickLocked || useChatStore.getState().getRuntime(boundSessionId)?.isProcessing) return;
          setSelectionError('');
          selectConversationModelName(boundSessionId, modelName);
        }}
        onSelectionChange={(next) => {
          void persistSelection(next);
        }}
        disabled={disabled || pickLocked || Boolean(selectedChildTeam)}
        onAddModel={disabled || pickLocked || !showLocalEntries ? undefined : openModelSettings}
      />
      {selectionError ? (
        <div className="chat-model-selector__error" role="alert" data-testid={`${testIdPrefix}-error`}>
          {selectionError}
        </div>
      ) : null}
    </div>
  );
}
