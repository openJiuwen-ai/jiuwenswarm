export type PtcActivityKind = 'run_status' | 'subcall_start' | 'subcall_end' | 'console_chunk';

export type PtcSubCallStatus = 'running' | 'succeeded' | 'failed' | 'rejected' | 'aborted';

export type PtcRunStatus =
  | 'initializing'
  | 'running'
  | 'waiting_approval'
  | 'yielded'
  | 'completed'
  | 'failed'
  | 'timed_out'
  | 'cancelled'
  | 'interrupted';

export interface PtcActivityPayload {
  run_id: string;
  parent_tool_call_id?: string;
  kind: PtcActivityKind;
  description?: string;
  status?: string;
  sub_call_id?: string;
  sub_call_index?: number;
  tool_name?: string;
  arguments_summary?: unknown;
  result_summary?: string;
  duration_ms?: number;
  chunk_text?: string;
}

export interface PtcSubCallRecord {
  subCallId: string;
  index: number;
  toolName: string;
  status: PtcSubCallStatus;
  argumentsSummary?: string;
  resultSummary?: string;
  durationMs?: number;
}

export interface PtcRunRecord {
  runId: string;
  anchorToolCallId: string;
  toolCallIds: string[];
  description: string;
  code: string;
  status: PtcRunStatus;
  durationMs?: number;
  subCalls: PtcSubCallRecord[];
  consoleChunks: string[];
  outerResultText?: string;
  spilledOutputPath?: string;
}

export interface PtcSessionState {
  runsById: Record<string, PtcRunRecord>;
  runIdByToolCallId: Record<string, string>;
  pendingCodeByToolCallId: Record<string, { code: string; description: string }>;
}

export function createEmptyPtcSessionState(): PtcSessionState {
  return {
    runsById: {},
    runIdByToolCallId: {},
    pendingCodeByToolCallId: {},
  };
}

const TERMINAL_RUN_STATUSES = new Set<PtcRunStatus>([
  'completed',
  'failed',
  'timed_out',
  'cancelled',
  'interrupted',
]);

export function isTerminalPtcStatus(status: PtcRunStatus): boolean {
  return TERMINAL_RUN_STATUSES.has(status);
}

function normalizeRunStatus(raw: unknown): PtcRunStatus {
  const value = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  switch (value) {
    case 'initializing':
    case 'running':
    case 'waiting_approval':
    case 'yielded':
    case 'completed':
    case 'failed':
    case 'timed_out':
    case 'cancelled':
    case 'interrupted':
      return value;
    default:
      return 'running';
  }
}

function normalizeSubCallStatus(raw: unknown): PtcSubCallStatus {
  const value = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  switch (value) {
    case 'succeeded':
    case 'failed':
    case 'rejected':
    case 'aborted':
    case 'running':
      return value;
    default:
      return 'succeeded';
  }
}

function formatSummary(value: unknown): string {
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function extractPtcActivityPayload(raw: unknown): PtcActivityPayload | null {
  if (!raw || typeof raw !== 'object') return null;
  const record = raw as Record<string, unknown>;
  const nested =
    record.ptc_activity && typeof record.ptc_activity === 'object'
      ? (record.ptc_activity as Record<string, unknown>)
      : record;
  const runId = typeof nested.run_id === 'string' ? nested.run_id.trim() : '';
  const kind = typeof nested.kind === 'string' ? nested.kind.trim() : '';
  if (
    !runId ||
    (kind !== 'run_status' &&
      kind !== 'subcall_start' &&
      kind !== 'subcall_end' &&
      kind !== 'console_chunk')
  ) {
    return null;
  }
  return {
    run_id: runId,
    parent_tool_call_id:
      typeof nested.parent_tool_call_id === 'string' ? nested.parent_tool_call_id : undefined,
    kind,
    description: typeof nested.description === 'string' ? nested.description : undefined,
    status: typeof nested.status === 'string' ? nested.status : undefined,
    sub_call_id: typeof nested.sub_call_id === 'string' ? nested.sub_call_id : undefined,
    sub_call_index: typeof nested.sub_call_index === 'number' ? nested.sub_call_index : undefined,
    tool_name: typeof nested.tool_name === 'string' ? nested.tool_name : undefined,
    arguments_summary: nested.arguments_summary,
    result_summary: typeof nested.result_summary === 'string' ? nested.result_summary : undefined,
    duration_ms: typeof nested.duration_ms === 'number' ? nested.duration_ms : undefined,
    chunk_text: typeof nested.chunk_text === 'string' ? nested.chunk_text : undefined,
  };
}

export function parseRunIdFromOuterText(text: string): string | null {
  const match = /run_id=(ptc_[a-zA-Z0-9_-]+)/.exec(text);
  return match ? match[1] : null;
}

export function parseSpilledPathFromOuterText(text: string): string | undefined {
  const match = /full output saved to ([^\]]+)\]/i.exec(text);
  return match ? match[1].trim() : undefined;
}

export function registerPtcToolCallInState(
  state: PtcSessionState,
  toolCallId: string,
  toolName: string,
  args: Record<string, unknown> | undefined,
): PtcSessionState {
  if (!toolCallId || (toolName !== 'run_code' && toolName !== 'wait_code')) {
    return state;
  }
  const code = typeof args?.code === 'string' ? args.code : '';
  const description = typeof args?.description === 'string' ? args.description : '';
  const argRunId = typeof args?.run_id === 'string' ? args.run_id.trim() : '';

  const nextPending = { ...state.pendingCodeByToolCallId };
  if (toolName === 'run_code') {
    nextPending[toolCallId] = { code, description };
  }

  const nextRunIdByToolCall = { ...state.runIdByToolCallId };
  const nextRuns = { ...state.runsById };

  const existingRunId = argRunId || nextRunIdByToolCall[toolCallId];
  if (existingRunId) {
    nextRunIdByToolCall[toolCallId] = existingRunId;
    const existing = nextRuns[existingRunId];
    if (existing) {
      const toolCallIds = existing.toolCallIds.includes(toolCallId)
        ? existing.toolCallIds
        : [...existing.toolCallIds, toolCallId];
      nextRuns[existingRunId] = {
        ...existing,
        toolCallIds,
        code: existing.code || code,
        description: existing.description || description,
      };
    } else if (toolName === 'run_code') {
      nextRuns[existingRunId] = {
        runId: existingRunId,
        anchorToolCallId: toolCallId,
        toolCallIds: [toolCallId],
        description,
        code,
        status: 'running',
        subCalls: [],
        consoleChunks: [],
      };
    }
  }

  return {
    runsById: nextRuns,
    runIdByToolCallId: nextRunIdByToolCall,
    pendingCodeByToolCallId: nextPending,
  };
}

export function applyPtcActivityToState(
  state: PtcSessionState,
  payload: PtcActivityPayload,
): PtcSessionState {
  const runId = payload.run_id;
  const parentToolCallId = payload.parent_tool_call_id || '';
  const pending = parentToolCallId ? state.pendingCodeByToolCallId[parentToolCallId] : undefined;

  const existing: PtcRunRecord = state.runsById[runId] ?? {
    runId,
    anchorToolCallId: parentToolCallId,
    toolCallIds: parentToolCallId ? [parentToolCallId] : [],
    description: payload.description || pending?.description || '',
    code: pending?.code || '',
    status: 'running',
    subCalls: [],
    consoleChunks: [],
  };

  // A stop acknowledgement can arrive before the last stream chunks.
  if (isTerminalPtcStatus(existing.status) && (
    payload.kind === 'subcall_start' ||
    (payload.kind === 'run_status' && (
      existing.status === 'cancelled' || existing.status === 'interrupted' ||
      !isTerminalPtcStatus(normalizeRunStatus(payload.status))
    ))
  )) return state;

  const toolCallIds =
    parentToolCallId && !existing.toolCallIds.includes(parentToolCallId)
      ? [...existing.toolCallIds, parentToolCallId]
      : existing.toolCallIds;

  let nextRun: PtcRunRecord = {
    ...existing,
    anchorToolCallId: existing.anchorToolCallId || parentToolCallId,
    toolCallIds,
    description: payload.description || existing.description || pending?.description || '',
    code: existing.code || pending?.code || '',
  };

  if (payload.kind === 'run_status') {
    const nextStatus = normalizeRunStatus(payload.status);
    let subCalls = nextRun.subCalls;
    if (isTerminalPtcStatus(nextStatus)) {
      subCalls = subCalls.map((item) =>
        item.status === 'running' ? { ...item, status: 'aborted' as const } : item,
      );
    }
    nextRun = {
      ...nextRun,
      status: nextStatus,
      durationMs: payload.duration_ms ?? nextRun.durationMs,
      subCalls,
    };
  } else if (payload.kind === 'subcall_start') {
    const subCallId = payload.sub_call_id || `sub_${nextRun.subCalls.length + 1}`;
    const existsIdx = nextRun.subCalls.findIndex((s) => s.subCallId === subCallId);
    const entry: PtcSubCallRecord = {
      subCallId,
      index: payload.sub_call_index ?? nextRun.subCalls.length + 1,
      toolName: payload.tool_name || 'tool',
      status: 'running',
      argumentsSummary: formatSummary(payload.arguments_summary),
    };
    const subCalls =
      existsIdx >= 0
        ? nextRun.subCalls.map((item, idx) => (idx === existsIdx ? { ...item, ...entry } : item))
        : [...nextRun.subCalls, entry];
    nextRun = { ...nextRun, subCalls };
  } else if (payload.kind === 'subcall_end') {
    const subCallId = payload.sub_call_id || `sub_${nextRun.subCalls.length}`;
    const existsIdx = nextRun.subCalls.findIndex((s) => s.subCallId === subCallId);
    const nextStatus = normalizeSubCallStatus(payload.status);
    if (existsIdx >= 0) {
      const subCalls = nextRun.subCalls.map((item, idx) =>
        idx === existsIdx
          ? {
              ...item,
              status: nextStatus,
              resultSummary: payload.result_summary ?? item.resultSummary,
              durationMs: payload.duration_ms ?? item.durationMs,
            }
          : item,
      );
      nextRun = { ...nextRun, subCalls };
    } else {
      nextRun = {
        ...nextRun,
        subCalls: [
          ...nextRun.subCalls,
          {
            subCallId,
            index: payload.sub_call_index ?? nextRun.subCalls.length + 1,
            toolName: payload.tool_name || 'tool',
            status: nextStatus,
            resultSummary: payload.result_summary,
            durationMs: payload.duration_ms,
          },
        ],
      };
    }
  } else if (payload.kind === 'console_chunk' && payload.chunk_text) {
    nextRun = {
      ...nextRun,
      consoleChunks: [...nextRun.consoleChunks, payload.chunk_text],
    };
  }

  const nextRunIdByToolCall = { ...state.runIdByToolCallId };
  if (parentToolCallId) {
    nextRunIdByToolCall[parentToolCallId] = runId;
  }

  return {
    runsById: { ...state.runsById, [runId]: nextRun },
    runIdByToolCallId: nextRunIdByToolCall,
    pendingCodeByToolCallId: state.pendingCodeByToolCallId,
  };
}

export function applyPtcToolResultToState(
  state: PtcSessionState,
  toolCallId: string,
  resultText: string,
): PtcSessionState {
  if (!toolCallId || !resultText) return state;
  const runId = state.runIdByToolCallId[toolCallId] || parseRunIdFromOuterText(resultText);
  if (!runId) return state;
  const pending = state.pendingCodeByToolCallId[toolCallId];
  const existing: PtcRunRecord = state.runsById[runId] ?? {
    runId,
    anchorToolCallId: toolCallId,
    toolCallIds: [toolCallId],
    description: pending?.description || '',
    code: pending?.code || '',
    status: 'completed',
    subCalls: [],
    consoleChunks: [],
  };
  const spilledPath = parseSpilledPathFromOuterText(resultText);
  const nextRun: PtcRunRecord = {
    ...existing,
    toolCallIds: existing.toolCallIds.includes(toolCallId)
      ? existing.toolCallIds
      : [...existing.toolCallIds, toolCallId],
    outerResultText: resultText,
    spilledOutputPath: spilledPath ?? existing.spilledOutputPath,
  };
  return {
    runsById: { ...state.runsById, [runId]: nextRun },
    runIdByToolCallId: { ...state.runIdByToolCallId, [toolCallId]: runId },
    pendingCodeByToolCallId: state.pendingCodeByToolCallId,
  };
}

export function settleNonTerminalPtcRuns(
  state: PtcSessionState,
  status: 'interrupted' | 'cancelled',
): PtcSessionState {
  let changed = false;
  const nextRuns: Record<string, PtcRunRecord> = {};
  for (const [runId, run] of Object.entries(state.runsById)) {
    if (!isTerminalPtcStatus(run.status)) {
      changed = true;
      nextRuns[runId] = {
        ...run,
        status,
        subCalls: run.subCalls.map((item) =>
          item.status === 'running' ? { ...item, status: 'aborted' as const } : item,
        ),
      };
    } else {
      nextRuns[runId] = run;
    }
  }
  return changed ? { ...state, runsById: nextRuns } : state;
}
