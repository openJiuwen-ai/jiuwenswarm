import { useCallback, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { useChatStore } from '../../stores/chatStore';
import { ownerTeamSnapshotId, useOrganizationConversationKey } from '../../features/teamOrganization/conversation';
import { parseConversationKey } from '../../stores/chatStore';
import { webRequest } from '../../services/webClient';
import { type ParsedTeamEvent } from '../ChatPanel/teamEventUtils';

export interface DeliveryState {
  message_id: string;
  is_read?: boolean;
  observation?: 'missing' | 'error';
  meta: {
    private_delivery_mode?: string;
    delivery_source?: 'system' | 'default';
    receiver_routed?: boolean;
    delivery_feedback?: Record<string, { mode?: string; handled?: boolean }>;
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function normalizeDeliveryMeta(raw: unknown): DeliveryState['meta'] {
  if (!isRecord(raw)) return {};
  const feedback: NonNullable<DeliveryState['meta']['delivery_feedback']> = Object.create(null);
  const entries = isRecord(raw.delivery_feedback) ? raw.delivery_feedback : {};
  for (const member of Object.keys(entries).sort()) {
    const entry = entries[member];
    if (!isRecord(entry)) continue;
    feedback[member] = {
      mode: typeof entry.mode === 'string' ? entry.mode : undefined,
      handled: typeof entry.handled === 'boolean' ? entry.handled : undefined,
    };
  }
  return {
    delivery_source: raw.template || raw.delivery_source === 'system' ? 'system'
      : raw.delivery_source === 'default' ? 'default' : undefined,
    private_delivery_mode: typeof raw.private_delivery_mode === 'string' ? raw.private_delivery_mode : undefined,
    receiver_routed: typeof raw.receiver_routed === 'boolean' ? raw.receiver_routed : undefined,
    delivery_feedback: feedback,
  };
}

// Visible cards share one bounded request per conversation, not one request per message.
type Watch = { ids: Map<string, number>; listeners: Set<() => void>; data: Map<string, DeliveryState>; cursor: number; timer?: ReturnType<typeof setTimeout> };
const watches = new Map<string, Watch>();
export function getDeliverySnapshot(sessionId: string, teamName: string | undefined, id: string) {
  return watches.get(JSON.stringify([sessionId, teamName]))?.data.get(id);
}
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
    let batch: string[] = [];
    try {
      if (document.visibilityState !== 'hidden') {
        const ids = [...current.ids.keys()];
        // Rotate through history, with at most one batch per refresh even in long chats.
        const offset = current.cursor % ids.length;
        batch = ids.slice(offset, offset + 100);
        current.cursor = offset + batch.length;
        const response = await webRequest<{ message_deliveries?: DeliveryState[] }>('team.snapshot', {
          session_id: sessionId, ...(teamName ? { team_name: teamName } : {}), message_ids: batch,
        }, { timeoutMs: 5000 });
        if (watches.get(key) !== current) return;
        let changed = false;
        const returned = new Set<string>();
        for (const row of response.message_deliveries ?? []) {
          returned.add(row.message_id);
          if (!current.ids.has(row.message_id)) continue;
          const state = {
            message_id: row.message_id,
            is_read: typeof row.is_read === 'boolean' ? row.is_read : undefined,
            meta: normalizeDeliveryMeta(row.meta),
          };
          if (JSON.stringify(current.data.get(row.message_id)) !== JSON.stringify(state)) {
            current.data.set(row.message_id, state);
            changed = true;
          }
        }
        for (const id of batch) {
          if (!current.ids.has(id) || returned.has(id)) continue;
          // Older cores and unavailable readers can omit rows even for known messages.
          const previous = current.data.get(id);
          if (previous?.observation === 'missing') continue;
          current.data.set(id, { ...(previous ?? { message_id: id, meta: {} }), observation: 'missing' });
          changed = true;
        }
        if (changed) current.listeners.forEach(notify => notify());
      }
    } catch {
      if (watches.get(key) !== current) return;
      let changed = false;
      for (const id of batch) {
        if (!current.ids.has(id) || current.data.get(id)?.observation === 'error') continue;
        // Retain confirmed values, but mark them as stale until a successful refresh.
        current.data.set(id, { ...(current.data.get(id) ?? { message_id: id, meta: {} }), observation: 'error' });
        changed = true;
      }
      if (changed) current.listeners.forEach(notify => notify());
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

function isAgentExchange(event: ParsedTeamEvent) {
  if (!event.fromMember || event.fromMember === 'user' || event.recipientIsHuman || event.isLeaderToUser
    || event.handoff || event.isDisplayProjection) return false;
  return event.type === 'team.message.broadcast'
    || (event.type === 'team.message.p2p' && !!event.toMember && event.toMember !== 'user'
      && event.fromMember !== event.toMember);
}

export function MessageDeliveryInfo({ event }: { event: ParsedTeamEvent }) {
  const activeId = useChatStore(s => s.activeSessionId);
  const conversation = useOrganizationConversationKey(activeId);
  const { sessionId, teamId } = parseConversationKey(conversation || '');
  const teamName = event.teamName || teamId || (sessionId ? ownerTeamSnapshotId(sessionId) : undefined);
  const id = isAgentExchange(event) ? event.messageId : '';
  const listen = useCallback((notify: () => void) => subscribeDelivery(sessionId, teamName, id, notify), [sessionId, teamName, id]);
  const snapshot = useCallback(() => getDeliverySnapshot(sessionId, teamName, id), [sessionId, teamName, id]);
  const state = useSyncExternalStore(listen, snapshot, () => undefined);
  if (!id) return null;
  return <MessageDeliveryDetails event={event} state={state} />;
}

export function MessageDeliveryDetails({ event, state }: { event: ParsedTeamEvent; state?: DeliveryState }) {
  const { t } = useTranslation();
  const meta = normalizeDeliveryMeta(state?.meta);
  if (!isAgentExchange(event) || meta.delivery_source === 'system') return null;
  const mode = meta.private_delivery_mode;
  const feedback = Object.entries(meta.delivery_feedback ?? {}).filter(([, entry]) =>
    ['steer', 'follow_up', 'drop', 'legacy'].includes(entry.mode ?? ''));
  if (event.isBroadcast ? !meta.receiver_routed || !feedback.length : !['steer', 'follow_up', 'abort'].includes(mode ?? '')) {
    return null;
  }
  const observationKey = state?.observation === 'error' ? 'refreshFailed' : 'missingRecord';
  return (
    <span className="my-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-text-muted" data-testid="team-message-delivery" title={t('team.delivery.evidenceTip')}>
      {!event.isBroadcast ? <>
        <span>{t('team.delivery.requested')}: {mode}</span>
        <span>{t('team.delivery.receipt')}: {state?.is_read === true ? t('team.delivery.handled') : state?.is_read === false ? t('team.delivery.pending') : t('team.delivery.unavailable')}</span>
      </> : <>
        <span>{t('team.delivery.receiverDecision')}:</span>
        {feedback.map(([member, entry]) => (
          <span key={member} title={t(`team.delivery.modes.${entry.mode}`, { defaultValue: entry.mode ?? '' })}>
            {member}: {entry.mode === 'legacy' ? t('team.delivery.modes.legacy') : entry.mode} · {t(entry.handled === true ? 'team.delivery.handled' : entry.handled === false ? 'team.delivery.pending' : 'team.delivery.unavailable')}
          </span>
        ))}
      </>}
      {state?.observation && <span role="status">{t(`team.delivery.${observationKey}`)}</span>}
    </span>
  );
}
