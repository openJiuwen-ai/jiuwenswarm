// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useEffect } from 'react';
import { conversationKey, useChatStore, useTeamSelectorStore } from '../../stores';
import { nativeConnections, webClient, webRequest } from '../../services/webClient';
import { entityServiceId } from '../../services/serviceIdentity';
import { getWorkspaceContext } from '../../services/nativeWorkspaceStorage';
import { normalizeToolCallPayload, normalizeToolResultPayload, normalizeToolUpdatePayload } from '../tool-events/toolEventNormalizer';
import { expertTeamId, ownerTeamId } from './conversation';
import { useTeamOrganizationUiEnabled } from './featureConfig';
import { generateUuidV4 } from '../../utils/uuid';
import { MemberToolEventProjector } from './memberToolEvents';
import { useSessionStore } from '../../stores/sessionStore';
import { toTaskTimelineEntry } from '../../components/teamArea/groupChatTimeline';
import { normalizeTaskEvent } from '../../stores/teamTaskNormalize';
import { toOwnerTeamMessage } from '../../components/ChatPanel/teamEventUtils';
import type { Message } from '../../types';
import { clearOrganizationRequests, setOrganizationOwnerStopped } from './processing';
import { expertProcessingSnapshot, finishExpertRequest, organizationProcessingRevision, reconcileOrganizationRequests, replaceExpertRequests, startExpertRequest, type OrganizationRequest } from './processing';

interface OrganizationRequestSnapshot {
  organization_owner_stopped?: boolean;
  expert_requests?: { team_id: string; request_id: string }[];
  organization_requests?: OrganizationRequest[];
  teams?: { team_id: string; is_owner?: boolean }[];
}

/** Organization streams are isolated from the existing foreground Session lifecycle. */
export function useOrganizationEvents(): void {
  const enabled = useTeamOrganizationUiEnabled();
  useEffect(() => {
    if (!enabled) return;
    const streams = new Map<string, string>();
    const memberTools = new MemberToolEventProjector();
    const pendingKeys = new Set<string>();
    let disposed = false;
    let syncing = false;
    const ready = (sessionId: string) => {
      const service = nativeConnections.serviceFor(sessionId);
      return service ? service.state === 'ready'
        : entityServiceId(sessionId) === 'local' && nativeConnections.isCurrent(sessionId) && webClient.getState() === 'ready';
    };
    const unsubscribeModel = nativeConnections.on('team.model_changed', ({ payload }) => {
      const sessionId = String(payload.session_id ?? payload.product_session_id ?? '');
      if (sessionId) void useTeamSelectorStore.getState().fetchTeams(sessionId);
    });
    const synchronize = async () => {
      if (syncing) return;
      const workspace = getWorkspaceContext();
      const snapshot = expertProcessingSnapshot();
      const keys = new Set([...pendingKeys, ...snapshot.keys]);
      const sessions = [...new Set([...keys].map((key) => key.split('::')[0]))].filter(ready);
      if (!sessions.length) return;
      syncing = true;
      try {
        const results = await Promise.all(sessions.map(async (sessionId) => ({
          sessionId,
          result: await webRequest<OrganizationRequestSnapshot>(
            'team.list', { session_id: sessionId },
          ).catch(() => undefined),
        })));
        // A new send or terminal received while querying wins over an older snapshot.
        if (disposed || workspace !== getWorkspaceContext() || expertProcessingSnapshot().revision !== snapshot.revision) return;
        for (const { sessionId, result } of results) {
          if (!result || !ready(sessionId)) continue;
          if (Array.isArray(result.organization_requests)) {
            reconcileOrganizationRequests(
              sessionId, result.teams?.find((team) => team.is_owner)?.team_id || ownerTeamId(sessionId),
              result.organization_requests, organizationProcessingRevision(), result.expert_requests,
              result.organization_owner_stopped,
            );
            for (const key of keys) if (key === sessionId || key.startsWith(`${sessionId}::`)) pendingKeys.delete(key);
            continue;
          }
          if (!Array.isArray(result.expert_requests)) continue;
          for (const key of keys) {
            if (key.split('::')[0] !== sessionId) continue;
            const teamId = key.slice(sessionId.length + 2);
            replaceExpertRequests(key, result.expert_requests
              .filter((item) => item.team_id === teamId && typeof item.request_id === 'string')
              .map((item) => item.request_id));
            pendingKeys.delete(key);
          }
        }
      } catch {
        // Retry the authoritative query; never resend a previously accepted input.
      } finally {
        syncing = false;
      }
    };
    const connectionChanged = () => {
      for (const key of expertProcessingSnapshot().keys) {
        if (!ready(key.split('::')[0])) {
          pendingKeys.add(key);
          replaceExpertRequests(key, []);
        }
      }
      if (pendingKeys.size) void synchronize();
    };
    const unsubscribeState = webClient.onStateChange(connectionChanged);
    const unsubscribeServices = nativeConnections.subscribe(connectionChanged);
    const timer = window.setInterval(() => { void synchronize(); }, 10000);
    const lifecycleUnsubs = ['session.deleted', 'session.archived'].map((event) => nativeConnections.on(event, ({ payload }) => {
      const sessionId = String(payload.session_id ?? payload.product_session_id ?? '');
      if (!sessionId) return;
      clearOrganizationRequests(sessionId);
      const prefix = `${sessionId}::`;
      for (const key of new Set([...pendingKeys, ...expertProcessingSnapshot().keys])) {
        if (key === sessionId || key.startsWith(prefix)) {
          pendingKeys.delete(key);
          replaceExpertRequests(key, []);
        }
      }
    }));
    const events = [
      'chat.delta',
      'chat.reasoning',
      'chat.final',
      'chat.error',
      'chat.processing_status',
      'chat.interrupt_result',
      'org.turn_completed',
      'chat.tool_call',
      'chat.tool_update',
      'chat.tool_result',
      'team.task',
      'team.member',
      'team.message',
    ];
    const unsubs = events.map((event) =>
      nativeConnections.on(event, ({ payload }) => {
        const sessionId = String(payload.session_id ?? payload.product_session_id ?? '');
        if (!sessionId) return;
        const source = String(payload.source ?? '');
        const teamId = expertTeamId(payload, sessionId);
        const isOwner = !teamId && source.startsWith('org_') && Boolean(payload.team_id);
        if (!teamId && !isOwner) return;
        const key = conversationKey(sessionId, teamId);
        const requestId = String(payload.request_id ?? payload.rid ?? '');
        if (event === 'chat.interrupt_result') {
          if (payload.success === true) {
            if (source === 'org_owner_stop') {
              useChatStore.getState().setProcessing(sessionId, false);
              setOrganizationOwnerStopped(sessionId, true);
              return;
            }
            if (source === 'org_stop' && Array.isArray(payload.cancelled_requests)) {
              for (const item of payload.cancelled_requests) {
                const target = String(item.team_id ?? '').trim();
                if (!target) continue;
                const owner = ownerTeamId(sessionId) || String(payload.team_id ?? '').trim();
                finishExpertRequest(conversationKey(sessionId, target === owner ? null : target), String(item.request_id ?? ''));
              }
            } else if (Array.isArray(payload.cancelled_request_ids)) {
              for (const id of payload.cancelled_request_ids) {
                if (typeof id === 'string') finishExpertRequest(key, id);
              }
            }
          }
          return;
        }
        const terminalError = event === 'chat.error' && source.startsWith('org_') &&
          (!payload.role || payload.role === 'leader');
        if (isOwner) {
          if (event === 'chat.processing_status' && payload.is_processing === true) {
            startExpertRequest(key, requestId, source);
          } else if (event === 'org.turn_completed' || terminalError ||
            (event === 'chat.processing_status' && payload.is_processing === false)) {
            finishExpertRequest(key, requestId);
          }
          return;
        }
        if (!teamId) return;
        const chat = useChatStore.getState();
        chat.ensureTeamRuntime(sessionId, teamId);
        if (event === 'team.message') {
          const inner = (payload.event ?? (payload.payload as Record<string, unknown> | undefined)?.event) as Record<string, unknown> | undefined;
          if (!inner || typeof inner !== 'object') return;
          const id = typeof inner.message_id === 'string' && inner.message_id
            ? `team-message-${teamId}-${inner.message_id}` : `team-message-${generateUuidV4()}`;
          const message: Message = {
            id, role: 'system', content: `team.event:${JSON.stringify(payload)}`,
            timestamp: new Date().toISOString(), teamId,
          };
          if (!chat.getRuntime(key)?.messages.some((item) => item.id === id)) chat.addMessage(key, message);
          const ownerMessage = toOwnerTeamMessage(message);
          if (ownerMessage) {
            chat.ensureRuntime(sessionId);
            if (!chat.getRuntime(sessionId)?.messages.some((item) => item.id === ownerMessage.id)) {
              chat.addMessage(sessionId, ownerMessage);
            }
          }
          return;
        }
        if (event === 'team.task' || event === 'team.member') {
          if (event === 'team.task') {
            const inner = (payload.event ?? (payload.payload as Record<string, unknown> | undefined)?.event) as Record<string, unknown> | undefined;
            if (inner && typeof inner === 'object') {
              const store = useSessionStore.getState();
              store.ensureRuntime(key);
              const timestamp = typeof inner.timestamp === 'number' ? inner.timestamp : Date.now();
              const entry = toTaskTimelineEntry(inner, timestamp);
              if (entry) store.appendTeamTaskTimeline(key, [entry]);
              const task = normalizeTaskEvent(inner);
              if (task) store.upsertTeamTask(key, task);
            }
          }
          if (useTeamSelectorStore.getState().runtimes[sessionId]?.selectedTeamId === teamId) {
            void useTeamSelectorStore.getState().selectTeam(sessionId, teamId);
          }
          return;
        }
        const member = String(payload.member_name ?? 'team_leader');
        const streamKey = `${key}:${member}:${payload.request_id ?? payload.rid ?? ''}`;
        let id = streams.get(streamKey);
        const content = String(payload.content ?? '');
        if (event === 'org.turn_completed' || event === 'chat.error') {
          const roundId = String(payload.request_id ?? payload.rid ?? '');
          for (const [pendingKey, messageId] of streams) {
            if (pendingKey.startsWith(`${key}:`) && pendingKey.endsWith(`:${roundId}`)) {
              chat.updateMessage(key, messageId, { isStreaming: false });
              streams.delete(pendingKey);
            }
          }
          const requestFinished = finishExpertRequest(key, roundId);
          if ((event === 'org.turn_completed' || terminalError) && requestFinished) {
            chat.closeReasoning(key);
            chat.setThinking(key, false);
          }
          if (event === 'org.turn_completed') return;
        }
        if ((event === 'chat.delta' || event === 'chat.final') && content) {
          chat.closeReasoning(key);
          if (!id) {
            id = `${payload.role === 'leader' || member === 'team_leader' ? 'team-leader-' : `team-member-${member}@`}${generateUuidV4()}`;
            streams.set(streamKey, id);
            chat.addMessage(key, { id, role: 'system', content: '', timestamp: new Date().toISOString(), teamId });
          }
          const previous = chat.getRuntime(key)?.messages.find((message) => message.id === id)?.content ?? '';
          chat.updateMessage(key, id, {
            content: event === 'chat.final' ? content : previous + content,
            isStreaming: event !== 'chat.final',
          });
        }
        if (event === 'chat.final') {
          memberTools.final(key, payload);
          if (id) chat.updateMessage(key, id, { isStreaming: false });
          streams.delete(streamKey);
          chat.closeReasoning(key);
          chat.setThinking(key, false);
        } else if (event === 'chat.reasoning') {
          chat.appendReasoning(key, content);
        } else if (event === 'chat.tool_call') {
          chat.closeReasoning(key);
          const call = normalizeToolCallPayload(payload);
          chat.addToolCall(key, call);
          memberTools.toolCall(key, payload, call);
        } else if (event === 'chat.tool_update') {
          memberTools.toolUpdate(key, payload, normalizeToolUpdatePayload(payload));
        } else if (event === 'chat.tool_result') {
          const result = normalizeToolResultPayload(payload);
          chat.addToolResult(key, result);
          memberTools.toolResult(key, payload, result);
        } else if (event === 'chat.processing_status' && source.startsWith('org_')) {
          const requestId = String(payload.request_id ?? payload.rid ?? '');
          if (payload.is_processing === true) {
            startExpertRequest(key, requestId, source);
          } else {
            for (const [pendingKey, messageId] of streams) {
              if (pendingKey.startsWith(`${key}:`) && pendingKey.endsWith(`:${requestId}`)) {
                chat.updateMessage(key, messageId, { isStreaming: false });
                streams.delete(pendingKey);
              }
            }
            if (finishExpertRequest(key, requestId)) {
              chat.closeReasoning(key);
              chat.setThinking(key, false);
            }
          }
        } else if (event === 'chat.error') {
          chat.addMessage(key, {
            id: generateUuidV4(),
            role: 'system',
            content: String(payload.error ?? ''),
            timestamp: new Date().toISOString(),
            teamId,
          });
          // Request bookkeeping above owns busy state; a stale error must not
          // clear another active request for the same expert.
        }
      }),
    );
    void synchronize();
    return () => {
      disposed = true;
      window.clearInterval(timer);
      unsubscribeState();
      unsubscribeServices();
      unsubscribeModel();
      [...unsubs, ...lifecycleUnsubs].forEach((unsubscribe) => unsubscribe());
      for (const key of expertProcessingSnapshot().keys) replaceExpertRequests(key, []);
    };
  }, [enabled]);
}
