import { create } from 'zustand';
import {
  applyPtcActivityToState,
  applyPtcToolResultToState,
  createEmptyPtcSessionState,
  extractPtcActivityPayload,
  settleNonTerminalPtcRuns,
  parseRunIdFromOuterText,
  parseSpilledPathFromOuterText,
  registerPtcToolCallInState,
  type PtcActivityKind,
  type PtcActivityPayload,
  type PtcRunRecord,
  type PtcRunStatus,
  type PtcSessionState,
  type PtcSubCallRecord,
  type PtcSubCallStatus,
} from './ptcState';

export {
  applyPtcActivityToState,
  applyPtcToolResultToState,
  createEmptyPtcSessionState,
  extractPtcActivityPayload,
  settleNonTerminalPtcRuns,
  parseRunIdFromOuterText,
  parseSpilledPathFromOuterText,
  registerPtcToolCallInState,
};

export type {
  PtcActivityKind,
  PtcActivityPayload,
  PtcRunRecord,
  PtcRunStatus,
  PtcSessionState,
  PtcSubCallRecord,
  PtcSubCallStatus,
};

interface PtcStore {
  bySession: Record<string, PtcSessionState>;
  registerToolCall: (
    sessionId: string,
    toolCallId: string,
    toolName: string,
    args?: Record<string, unknown>,
  ) => void;
  applyActivity: (sessionId: string, rawPayload: unknown) => void;
  applyToolResult: (sessionId: string, toolCallId: string, resultText: string) => void;
  replaceSessionState: (sessionId: string, nextState: PtcSessionState) => void;
  settleActiveRuns: (sessionId: string, status: 'interrupted' | 'cancelled') => void;
  clearSession: (sessionId: string) => void;
}

export const usePtcStore = create<PtcStore>((set) => ({
  bySession: {},
  registerToolCall: (sessionId, toolCallId, toolName, args) => {
    if (!sessionId) return;
    set((store) => {
      const current = store.bySession[sessionId] ?? createEmptyPtcSessionState();
      const next = registerPtcToolCallInState(current, toolCallId, toolName, args);
      if (next === current) return store;
      return { bySession: { ...store.bySession, [sessionId]: next } };
    });
  },
  applyActivity: (sessionId, rawPayload) => {
    if (!sessionId) return;
    const payload = extractPtcActivityPayload(rawPayload);
    if (!payload) return;
    set((store) => {
      const current = store.bySession[sessionId] ?? createEmptyPtcSessionState();
      const next = applyPtcActivityToState(current, payload);
      return { bySession: { ...store.bySession, [sessionId]: next } };
    });
  },
  applyToolResult: (sessionId, toolCallId, resultText) => {
    if (!sessionId) return;
    set((store) => {
      const current = store.bySession[sessionId] ?? createEmptyPtcSessionState();
      const next = applyPtcToolResultToState(current, toolCallId, resultText);
      if (next === current) return store;
      return { bySession: { ...store.bySession, [sessionId]: next } };
    });
  },
  replaceSessionState: (sessionId, nextState) => {
    if (!sessionId) return;
    set((store) => ({ bySession: { ...store.bySession, [sessionId]: nextState } }));
  },
  settleActiveRuns: (sessionId, status) => {
    set((store) => {
      const current = store.bySession[sessionId];
      if (!current) return store;
      const next = settleNonTerminalPtcRuns(current, status);
      if (next === current) return store;
      return { bySession: { ...store.bySession, [sessionId]: next } };
    });
  },
  clearSession: (sessionId) => {
    if (!sessionId) return;
    set((store) => {
      if (!(sessionId in store.bySession)) return store;
      const next = { ...store.bySession };
      delete next[sessionId];
      return { bySession: next };
    });
  },
}));
