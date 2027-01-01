// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { conversationKey, useChatStore, useTeamSelectorStore, type RuntimeTeamInfo } from '../../stores';
import { isTeamOrganizationUiEnabled, useTeamOrganizationUiEnabled } from './featureConfig';
import { generateUuidV4 } from '../../utils/uuid';
import type { MediaItem } from '../../types';
import { finishExpertRequest, isOrganizationProcessing, startExpertRequest } from './processing';

import { ownerTeamId } from './ownerIdentity';
export { ownerTeamId } from './ownerIdentity';

export function ownerTeamSnapshotId(sessionId: string): string | undefined {
  const teams = useTeamSelectorStore.getState().runtimes[sessionId]?.teams;
  return teams?.find(team => team.is_owner)?.team_id || ownerTeamId(sessionId);
}

export function expertTeamId(payload: Record<string, unknown>, sessionId: string): string | null {
  const event = (payload.event ?? (payload.payload as Record<string, unknown> | undefined)?.event) as Record<string, unknown> | undefined;
  const teamId = String(payload.team_id || payload.team_name || event?.team_id || event?.team_name || '').trim();
  if (!teamId || teamId === ownerTeamId(sessionId)) return null;
  // Swarm group chat runs the prompt on the organization owner instance.
  // That instance is not the outer group team, but its reply belongs in the
  // main conversation the user is reading.
  if (payload.swarm_group_owner === true) return null;
  const source = String(payload.source ?? '');
  // Root follow-up events can originate from any Team. Preserve legacy
  // routing when disabled; when enabled, Team identity determines the owner.
  if (source.startsWith('org_root_') && !isTeamOrganizationUiEnabled()) return null;
  const teams = useTeamSelectorStore.getState().runtimes[sessionId]?.teams ?? [];
  if (teams.find((team) => team.team_id === teamId)?.is_owner) return null;
  return source.startsWith('org_') || teams.some((team) => team.team_id === teamId) ? teamId : null;
}

export function selectedExpertTeamId(sessionId: string): string | null {
  if (!isTeamOrganizationUiEnabled()) return null;
  const runtime = useTeamSelectorStore.getState().runtimes[sessionId];
  const selected = runtime?.teams.find((team) => team.team_id === runtime.selectedTeamId);
  return selected && !selected.is_owner && selected.team_id !== ownerTeamId(sessionId) ? selected.team_id : null;
}

// The owner reads the expert's queue directly. Never duplicate a question in the owner history.
function ownerQuestionTeam(
  sessionId: string,
  teams: RuntimeTeamInfo[] | undefined,
  chat: ReturnType<typeof useChatStore.getState>,
) {
  if (chat.runtimes[sessionId]?.pendingQuestions.length) return;
  return teams?.find((team) => {
    if (team.is_owner) return false;
    const pending = chat.runtimes[conversationKey(sessionId, team.team_id)]?.pendingQuestions[0];
    return pending?.source === 'ask_user_interrupt' && !pending.planApprovalKind;
  });
}

export function useQuestionConversation(sessionId: string | null, conversationId: string) {
  const enabled = useTeamOrganizationUiEnabled();
  const teams = useTeamSelectorStore((s) => sessionId ? s.runtimes[sessionId]?.teams : undefined);
  const origin = useChatStore((chat) => enabled && sessionId && conversationId === sessionId
    ? ownerQuestionTeam(sessionId, teams, chat) : undefined);
  const key = origin ? conversationKey(conversationId, origin.team_id) : conversationId;
  const pending = useChatStore((s) => s.runtimes[key]?.pendingQuestions[0] ?? null);
  return { key, pending, origin };
}

export function questionExpertTeamId(sessionId: string): string | null {
  const selected = selectedExpertTeamId(sessionId);
  if (selected || !isTeamOrganizationUiEnabled()) return selected;
  const teams = useTeamSelectorStore.getState().runtimes[sessionId]?.teams;
  return ownerQuestionTeam(sessionId, teams, useChatStore.getState())?.team_id ?? null;
}

export function organizationOwnerStopTarget(sessionId: string): string | null {
  if (!isTeamOrganizationUiEnabled()) return null;
  const runtime = useTeamSelectorStore.getState().runtimes[sessionId];
  const owner = runtime?.teams.find((team) => team.is_owner);
  const ownerId = owner?.team_id || ownerTeamId(sessionId);
  const hasOrganization = Boolean(owner?.organization_id) || isOrganizationProcessing(sessionId);
  const isProcessing = Boolean(useChatStore.getState().getRuntime(sessionId)?.isProcessing);
  if (!ownerId || !hasOrganization || !isProcessing) return null;
  return !runtime?.selectedTeamId || runtime.selectedTeamId === ownerId ? ownerId : null;
}

function resolveOrganizationConversationKey(
  sessionId: string | null,
  enabled: boolean,
  teams: ReturnType<typeof useTeamSelectorStore.getState>['runtimes'][string]['teams'] | undefined,
  selectedId: string | null | undefined,
): string {
  const team = teams?.find((item) => item.team_id === selectedId);
  return conversationKey(sessionId ?? '', enabled && team && !team.is_owner ? team.team_id : null);
}

export function useOrganizationConversationKey(sessionId: string | null): string {
  const enabled = useTeamOrganizationUiEnabled();
  const selectedId = useTeamSelectorStore((state) => (sessionId ? state.runtimes[sessionId]?.selectedTeamId : null));
  const teams = useTeamSelectorStore((state) => (sessionId ? state.runtimes[sessionId]?.teams : undefined));
  return resolveOrganizationConversationKey(sessionId, enabled, teams, selectedId);
}

/** The conversation a session shows, read outside a render; the same rule as the hook above. */
export function organizationConversationKey(sessionId: string): string {
  const runtime = useTeamSelectorStore.getState().runtimes[sessionId];
  return resolveOrganizationConversationKey(
    sessionId,
    isTeamOrganizationUiEnabled(),
    runtime?.teams,
    runtime?.selectedTeamId,
  );
}

export async function sendExpertMessage(
  content: string,
  sessionId: string,
  mediaItems: MediaItem[] = [],
  attachments: Record<string, unknown> = {},
): Promise<boolean | null> {
  const teamId = selectedExpertTeamId(sessionId);
  if (!teamId) return null;
  const { webClient } = await import('../../services/webClient');
  const key = conversationKey(sessionId, teamId);
  const chat = useChatStore.getState();
  chat.ensureTeamRuntime(sessionId, teamId);
  chat.addMessage(key, {
    id: generateUuidV4(),
    role: 'user',
    content,
    mediaItems,
    timestamp: new Date().toISOString(),
    teamId,
  });
  let requestId = generateUuidV4();
  startExpertRequest(key, requestId);
  try {
    await webClient.request(
      'chat.send',
      {
        ...attachments,
        session_id: sessionId,
        mode: 'team',
        content,
        target_team_id: teamId,
      },
      {
        onRequestId: (id) => {
          startExpertRequest(key, id);
          finishExpertRequest(key, requestId);
          requestId = id;
        },
      },
    );
    return true;
  } catch (error) {
    finishExpertRequest(key, requestId);
    throw error;
  }
}
