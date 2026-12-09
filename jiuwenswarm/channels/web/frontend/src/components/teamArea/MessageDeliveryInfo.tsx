import { useCallback, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { useChatStore } from '../../stores/chatStore';
import { ownerTeamSnapshotId, useOrganizationConversationKey } from '../../features/teamOrganization/conversation';
import { parseConversationKey } from '../../stores/chatStore';
import { webRequest } from '../../services/webClient';
import type { ParsedTeamEvent } from '../ChatPanel/teamEventUtils';

export interface DeliveryState {
  message_id: string;
  is_read?: boolean;
  meta: {
    private_delivery_mode?: string;
    receiver_routed?: boolean;
    delivery_feedback?: Record<string, { mode?: string; handled?: boolean }>;
  };
}

// Visible cards share one bounded request per conversation, not one request per message.
type Watch = { ids: Map<string, number>; listeners: Set<() => void>; data: Map<string, DeliveryState>; cursor: number; timer?: ReturnType<typeof setTimeout> };
const watches = new Map<string, Watch>();
export function subscribeDelivery(sessionId: string, teamName: string | undefined, id: string, listener: () => void) {
  if (!sessionId || !id) return () => {};
  const key = JSON.stringify([sessionId, teamName]);
  let watch = watches.get(key);
  if (!watch) {
    watch = { ids: new Map(), listeners: new Set(), data: new Map(), cursor: 0 };
    watches.set(key, watch);
  }
  const current = watch;
  current.ids.set(id, (current.ids.get(id) ?? 0) + 1);
  current.listeners.add(listener);
  async function refresh() {
    if (watches.get(key) !== current) return;
    try {
      if (document.visibilityState !== 'hidden') {
        const ids = [...current.ids.keys()];
        // Rotate through history, with at most one batch per refresh even in long chats.
        const offset = current.cursor % ids.length;
        const batch = ids.slice(offset, offset + 100);
        current.cursor = offset + batch.length;
        const response = await webRequest<{ message_deliveries?: DeliveryState[] }>('team.snapshot', {
          session_id: sessionId, ...(teamName ? { team_name: teamName } : {}), message_ids: batch,
        }, { timeoutMs: 5000 });
        if (watches.get(key) !== current) return;
        let changed = false;
        for (const row of response.message_deliveries ?? []) {
          if (!current.ids.has(row.message_id)) continue;
          if (JSON.stringify(current.data.get(row.message_id)) !== JSON.stringify(row)) {
            current.data.set(row.message_id, row);
            changed = true;
          }
        }
        if (changed) current.listeners.forEach(notify => notify());
      }
    } catch {
      // Keep the last confirmed observation; a failed query is not proof of delivery.
    } finally {
      if (watches.get(key) === current) current.timer = setTimeout(refresh, 3000);
    }
  }
  if (!current.timer) current.timer = setTimeout(refresh, 50);
  return () => {
    current.listeners.delete(listener);
    const remaining = (current.ids.get(id) ?? 1) - 1;
    if (remaining > 0) current.ids.set(id, remaining);
    else {
      current.ids.delete(id);
      current.data.delete(id);
    }
    if (!current.listeners.size) {
      clearTimeout(current.timer);
      watches.delete(key);
    }
  };
}

export function MessageDeliveryInfo({ event }: { event: ParsedTeamEvent }) {
  const activeId = useChatStore(s => s.activeSessionId);
  const conversation = useOrganizationConversationKey(activeId);
  const { sessionId, teamId } = parseConversationKey(conversation || '');
  const teamName = event.teamName || teamId || (sessionId ? ownerTeamSnapshotId(sessionId) : undefined);
  const id = event.handoff || event.isDisplayProjection ? '' : event.messageId;
  const listen = useCallback((notify: () => void) => subscribeDelivery(sessionId, teamName, id, notify), [sessionId, teamName, id]);
  const snapshot = useCallback(() => watches.get(JSON.stringify([sessionId, teamName]))?.data.get(id), [sessionId, teamName, id]);
  const state = useSyncExternalStore(listen, snapshot, () => undefined);
  if (!id) return null;
  return <MessageDeliveryDetails event={event} state={state} />;
}

export function MessageDeliveryDetails({ event, state }: { event: ParsedTeamEvent; state?: DeliveryState }) {
  const { t } = useTranslation();
  const mode = state?.meta.private_delivery_mode;
  const feedback = Object.entries(state?.meta.delivery_feedback ?? {});
  return (
    <span className="my-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-text-muted" data-testid="team-message-delivery" title={t('team.delivery.evidenceTip')}>
      {!event.isBroadcast ? <>
        <span>{t('team.delivery.requested')}: {mode || t('team.delivery.unrecorded')}</span>
        <span>{t('team.delivery.receipt')}: {state ? t(state.is_read ? 'team.delivery.handled' : 'team.delivery.pending') : t('team.delivery.unavailable')}</span>
      </> : <>
        <span>{t('team.delivery.receiverDecision')}:</span>
        {feedback.length ? feedback.map(([member, entry]) => (
          <span key={member} title={entry.mode ? t(`team.delivery.modes.${entry.mode}`, { defaultValue: entry.mode }) : t('team.delivery.unrecorded')}>
            {member}: {entry.mode || t('team.delivery.unrecorded')} · {t(entry.handled ? 'team.delivery.handled' : 'team.delivery.pending')}
          </span>
        )) : <span>{t(state ? 'team.delivery.unrecorded' : 'team.delivery.unavailable')}</span>}
      </>}
    </span>
  );
}
