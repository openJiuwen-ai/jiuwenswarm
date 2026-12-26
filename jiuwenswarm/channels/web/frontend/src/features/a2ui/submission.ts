// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useSyncExternalStore } from 'react';

interface Turn {
  foregroundIsProcessing: boolean;
  turnRevision: number;
  isLoadingHistory: boolean;
  historyPagerMeta?: unknown;
}

interface Submission {
  key: string;
  phase: 'sending' | 'processing';
  revision?: number;
}

const submissions = new Map<string, Submission>();
const listeners = new Set<() => void>();
let activeSession: string | null = null;

function notify() {
  listeners.forEach(listener => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function useSubmissionPhase(key: string) {
  return useSyncExternalStore(subscribe, () => {
    const pending = activeSession ? submissions.get(activeSession) : undefined;
    return pending?.key === key ? pending.phase : null;
  }, () => null);
}

// Only persist the namespaced action identity. Turn revisions are local to the page.
function storageKey(sessionId: string) {
  return `a2ui.pending:${sessionId}`;
}

function update(sessionId: string, pending?: Submission) {
  if (pending) submissions.set(sessionId, pending);
  else submissions.delete(sessionId);
  try {
    if (pending) sessionStorage.setItem(storageKey(sessionId), pending.key);
    else sessionStorage.removeItem(storageKey(sessionId));
  } catch {
    // Private browsing may disallow storage; the in-memory guard still applies.
  }
  if (sessionId === activeSession) notify();
}

function reconcile(sessionId: string, turn?: Turn) {
  const pending = submissions.get(sessionId);
  if (!pending || pending.phase === 'sending' || turn?.isLoadingHistory) return;
  if (!turn?.foregroundIsProcessing ||
      (pending.revision !== undefined && pending.revision !== turn.turnRevision)) {
    update(sessionId);
  } else {
    pending.revision = turn.turnRevision;
  }
}

interface ChatState {
  activeSessionId: string | null;
  runtimes: Record<string, Turn>;
}

export function syncSubmissionTurns(state: ChatState, previous?: ChatState) {
  const sessionId = state.activeSessionId;
  if (sessionId !== activeSession || !previous) {
    activeSession = sessionId;
    if (sessionId && !submissions.has(sessionId)) {
      try {
        const key = sessionStorage.getItem(storageKey(sessionId));
        if (key) submissions.set(sessionId, { key, phase: 'processing' });
      } catch {
        // Storage is optional.
      }
    }
    notify();
  }
  for (const id of submissions.keys()) {
    const turn = state.runtimes[id];
    const prior = previous?.runtimes[id];
    if (!turn && !prior) continue;
    // Before initial history recovery, an empty runtime is not proof of completion.
    if (turn?.turnRevision === 0 && !turn.historyPagerMeta && !prior?.isLoadingHistory && !turn.foregroundIsProcessing) continue;
    reconcile(id, turn);
  }
}

export async function submitForTurn(
  sessionId: string,
  key: string,
  send: () => Promise<void>,
  readTurn: () => Turn | undefined,
) {
  if (submissions.get(sessionId)?.key === key) return;
  const pending: Submission = { key, phase: 'sending' };
  update(sessionId, pending);
  try {
    // The host starts the foreground turn synchronously, before awaiting chat.send.
    const receipt = send();
    pending.revision = readTurn()?.turnRevision;
    await receipt;
    if (submissions.get(sessionId) !== pending) return;
    pending.phase = 'processing';
    reconcile(sessionId, readTurn());
    notify();
  } catch (error) {
    if (submissions.get(sessionId) === pending) update(sessionId);
    throw error;
  }
}
