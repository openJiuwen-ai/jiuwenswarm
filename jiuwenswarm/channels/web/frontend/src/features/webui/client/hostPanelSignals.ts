/**
 * Live host-stage signal bus for right-panel plugin activation and refresh.
 *
 * Signals are emitted exclusively from live WebSocket handlers (never from HTTP history loads)
 * so opening an existing conversation never falsely pops open plugin tabs, while new-session
 * promotion (`new` -> real sessionId) retains signals that arrived before initial `ui.ready`.
 */

export type HostPanelSignalInput =
  | { readonly kind: 'file' }
  | { readonly kind: 'mode'; readonly mode: string }
  | { readonly kind: 'tool.call' | 'tool.done' | 'subagent'; readonly candidates: readonly string[] };

export interface HostPanelSignalEvent {
  readonly seq: number;
  readonly sessionId: string;
  readonly needsRefresh: boolean;
  readonly signal: HostPanelSignalInput;
}

const MAX_TRACKED_SESSIONS = 64;
const MAX_SIGNALS_PER_SESSION = 128;
const EMPTY_SIGNALS: readonly HostPanelSignalEvent[] = Object.freeze([]);

let signalSeq = 0;
const sessionSignals = new Map<string, readonly HostPanelSignalEvent[]>();
const listeners = new Set<() => void>();

function notifySignalListeners(): void {
  for (const listener of [...listeners]) {
    listener();
  }
}

/**
 * Derive candidate identifiers from a raw tool or subagent name so plugins can match either the
 * qualified name (`mcp__fs__write_file`) or the normalized base name (`write_file`).
 */
export function normalizeSignalCandidates(rawName: string): readonly string[] {
  const trimmed = rawName.trim();
  if (!trimmed) return Object.freeze([]);
  const seen = new Set<string>();
  const add = (value: string) => {
    const clean = value.trim();
    if (!clean) return;
    seen.add(clean);
    seen.add(clean.toLowerCase().replace(/[\s-]+/g, '_'));
  };
  add(trimmed);
  const doubleUnderscoreParts = trimmed.split('__').filter(Boolean);
  if (doubleUnderscoreParts.length > 1) {
    add(doubleUnderscoreParts[doubleUnderscoreParts.length - 1]);
  }
  const delimiterParts = trimmed.split(/[.:/]/).filter(Boolean);
  if (delimiterParts.length > 1) {
    add(delimiterParts[delimiterParts.length - 1]);
  }
  return Object.freeze([...seen]);
}

/** Match one validated `open_when` token against a normalized host signal. */
export function matchesOpenWhenToken(token: string, signal: HostPanelSignalInput): boolean {
  const cleanToken = token.trim();
  if (!cleanToken) return false;
  if (signal.kind === 'file') {
    return cleanToken === 'file';
  }
  if (signal.kind === 'mode') {
    return cleanToken.toLowerCase() === `mode:${signal.mode.trim().toLowerCase()}`;
  }
  const prefix = `${signal.kind}:`;
  if (!cleanToken.startsWith(prefix)) return false;
  const pattern = cleanToken.slice(prefix.length);
  if (!pattern || signal.candidates.length === 0) return false;
  if (pattern === '*') return true;
  if (pattern.endsWith('*')) {
    const stem = pattern.slice(0, -1).toLowerCase();
    return signal.candidates.some((candidate) => candidate.toLowerCase().startsWith(stem));
  }
  const target = pattern.toLowerCase();
  return signal.candidates.some((candidate) => candidate.toLowerCase() === target);
}

export function emitHostPanelSignal(sessionId: string, signal: HostPanelSignalInput): void {
  const cleanSessionId = sessionId.trim();
  if (!cleanSessionId || cleanSessionId === 'new') return;
  if (
    (signal.kind === 'tool.call' || signal.kind === 'tool.done' || signal.kind === 'subagent') &&
    signal.candidates.length === 0
  ) {
    return;
  }
  if (signal.kind === 'mode' && !signal.mode.trim()) {
    return;
  }
  const event: HostPanelSignalEvent = Object.freeze({
    seq: ++signalSeq,
    sessionId: cleanSessionId,
    needsRefresh: signal.kind === 'tool.done' || signal.kind === 'file',
    signal,
  });
  const previous = sessionSignals.get(cleanSessionId) ?? EMPTY_SIGNALS;
  const next =
    previous.length >= MAX_SIGNALS_PER_SESSION
      ? Object.freeze([...previous.slice(previous.length - MAX_SIGNALS_PER_SESSION + 1), event])
      : Object.freeze([...previous, event]);
  // Refresh insertion order for LRU bounding across conversations.
  sessionSignals.delete(cleanSessionId);
  sessionSignals.set(cleanSessionId, next);
  while (sessionSignals.size > MAX_TRACKED_SESSIONS) {
    const oldestKey = sessionSignals.keys().next().value;
    if (oldestKey === undefined) break;
    sessionSignals.delete(oldestKey);
  }
  notifySignalListeners();
}

export function emitToolCallSignal(sessionId: string, toolName: string): void {
  emitHostPanelSignal(sessionId, {
    kind: 'tool.call',
    candidates: normalizeSignalCandidates(toolName),
  });
}

export function emitToolDoneSignal(sessionId: string, toolName: string): void {
  emitHostPanelSignal(sessionId, {
    kind: 'tool.done',
    candidates: normalizeSignalCandidates(toolName),
  });
}

export function emitFileSignal(sessionId: string): void {
  emitHostPanelSignal(sessionId, { kind: 'file' });
}

export function emitSubagentSignal(sessionId: string, subagentType: string): void {
  emitHostPanelSignal(sessionId, {
    kind: 'subagent',
    candidates: normalizeSignalCandidates(subagentType),
  });
}

export function emitModeSignal(sessionId: string, previousMode: string | undefined, nextMode: string): void {
  if (previousMode === undefined || previousMode === nextMode) return;
  const cleanMode = nextMode.trim();
  if (!cleanMode) return;
  emitHostPanelSignal(sessionId, { kind: 'mode', mode: cleanMode });
}

export function subscribeHostPanelSignals(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getSessionHostPanelSignals(sessionId: string | null | undefined): readonly HostPanelSignalEvent[] {
  if (!sessionId || sessionId === 'new') return EMPTY_SIGNALS;
  return sessionSignals.get(sessionId) ?? EMPTY_SIGNALS;
}

export function resetHostPanelSignals(sessionId?: string): void {
  if (sessionId !== undefined) {
    if (sessionSignals.delete(sessionId)) {
      notifySignalListeners();
    }
    return;
  }
  if (sessionSignals.size > 0) {
    sessionSignals.clear();
    notifySignalListeners();
  }
}
