import { create } from 'zustand';
import type { ContextCompressionProgress } from '../utils/contextCompression';

export interface ManualCompactRun {
  startedAt: number;
  operationId?: string;
  processor?: string;
  summary?: string;
  progress?: ContextCompressionProgress;
  beforeTokens?: number;
}

interface ManualCompactState {
  runs: ReadonlyMap<string, ManualCompactRun>;
  start: (sessionId: string, options?: { startedAt?: number; operationId?: string }) => void;
  updateProgress: (
    sessionId: string,
    patch: {
      startedAt?: number;
      operationId?: string;
      processor?: string;
      summary?: string;
      progress?: ContextCompressionProgress;
      beforeTokens?: number;
    },
    options?: { createIfMissing?: boolean },
  ) => void;
  finish: (sessionId: string) => void;
  clearAll: () => void;
}

function normalizeEpochMs(raw: number | undefined): number | undefined {
  if (typeof raw !== 'number' || !Number.isFinite(raw) || raw <= 0) return undefined;
  return raw < 1e12 ? Math.round(raw * 1000) : Math.round(raw);
}

/**
 * Per-session manual ``/compact`` run state shared across InputArea, WebSocket
 * progress pushes, Enterprise polling, history restore, and ContextUsageIndicator.
 */
export const useManualCompactStore = create<ManualCompactState>((set) => ({
  runs: new Map(),

  start: (sessionId, options) => {
    if (!sessionId) return;
    set((state) => {
      const existing = state.runs.get(sessionId);
      const startedAt = normalizeEpochMs(options?.startedAt) ?? existing?.startedAt ?? Date.now();
      const next = new Map(state.runs);
      next.set(sessionId, {
        ...existing,
        startedAt,
        ...(options?.operationId ? { operationId: options.operationId } : {}),
      });
      return { runs: next };
    });
  },

  updateProgress: (sessionId, patch, options) => {
    if (!sessionId) return;
    set((state) => {
      const existing = state.runs.get(sessionId);
      if (!existing && !options?.createIfMissing) {
        return state;
      }
      const nextProgress =
        patch.progress && existing?.progress
          ? {
              ...patch.progress,
              percent: Math.max(existing.progress.percent, patch.progress.percent),
              generatedChars: Math.max(
                existing.progress.generatedChars ?? 0,
                patch.progress.generatedChars ?? 0,
              ),
            }
          : patch.progress ?? existing?.progress;

      const normalizedStart = normalizeEpochMs(patch.startedAt);
      const startedAt =
        existing?.startedAt !== undefined && normalizedStart !== undefined
          ? Math.min(existing.startedAt, normalizedStart)
          : existing?.startedAt ?? normalizedStart ?? Date.now();

      const next = new Map(state.runs);
      next.set(sessionId, {
        startedAt,
        operationId: patch.operationId ?? existing?.operationId,
        processor: patch.processor ?? existing?.processor,
        summary: patch.summary ?? existing?.summary,
        progress: nextProgress,
        beforeTokens: patch.beforeTokens ?? existing?.beforeTokens,
      });
      return { runs: next };
    });
  },

  finish: (sessionId) => {
    if (!sessionId) return;
    set((state) => {
      if (!state.runs.has(sessionId)) return state;
      const next = new Map(state.runs);
      next.delete(sessionId);
      return { runs: next };
    });
  },

  clearAll: () => set({ runs: new Map() }),
}));
