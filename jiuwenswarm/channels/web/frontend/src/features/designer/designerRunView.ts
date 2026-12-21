import type { DesignerExecutionRun, DesignerNodeState } from './executionGraphTypes';
import { DESIGNER_RUN_STATUS_FAILED } from './executionGraphTypes';

export const DESIGNER_ACTIVE_RUN_STATUSES = new Set(['running', 'paused']);
export const DESIGNER_TERMINAL_RUN_STATUSES = new Set(['completed', 'failed', 'cancelled']);

export function isActiveDesignerRun(status: string | undefined): boolean {
  return Boolean(status && DESIGNER_ACTIVE_RUN_STATUSES.has(status));
}

// Provider wordings: MiniMax "1026 content blocked by moderation", DashScope
// "DataInspectionFailed", ModelArk "*SensitiveContentDetected".
const MODERATION_ERROR_PATTERN =
  /content blocked|moderation|data_?inspection_?failed|sensitive_?content_?detected|sensitive content/i;

export function isDesignerModerationError(message: string | null | undefined): boolean {
  return MODERATION_ERROR_PATTERN.test(String(message || ''));
}

/** Expose only a local reference label, never a provider request or its IDs. */
export function designerModerationDetails(message: string | null | undefined) {
  const error = String(message || '');
  const privacy = /PrivacyInformation|may contain (?:a )?real person/i.test(error);
  const slot = error.match(/\bReference image (\d+): ([^\r\n]{1,160})\.\s*$/);
  return {
    privacy,
    index: slot?.[1] ?? error.match(/\bcontent\[(\d+)\]/)?.[1] ?? '',
    label: slot?.[2] ?? '',
  };
}

/** Prefer run-level error; fall back to the first failed node error. */
export function designerRunFailureMessage(
  run: DesignerExecutionRun | null | undefined,
): string | null {
  if (!run || run.status !== DESIGNER_RUN_STATUS_FAILED) {
    return null;
  }
  const top = String(run.error || '').trim();
  if (top) return top;
  for (const state of Object.values(run.node_states || {})) {
    const message = String(state?.error || '').trim();
    if (message) return message;
  }
  return null;
}

/**
 * A non-fatal fallback the run recorded (BGM backend failed and a silent track
 * stood in). A failed run already reports through designerRunFailureMessage, so
 * the warning is only surfaced while the run itself did not fail (#8142).
 */
export function designerRunWarningMessage(
  run: DesignerExecutionRun | null | undefined,
): string | null {
  if (!run || run.status === DESIGNER_RUN_STATUS_FAILED) {
    return null;
  }
  const top = String(run.warning || '').trim();
  if (top) return top;
  for (const item of run.warnings || []) {
    const message = String(item || '').trim();
    if (message) return message;
  }
  return null;
}

/**
 * Which warning the canvas should hold after a run snapshot arrives. A failed
 * run reports through runError instead; a new run id means the previous
 * trigger's fallback is over; the same run keeps what it already shows (that
 * slot is shared with the ComfyUI import toast, which clears itself on a timer).
 */
export function nextRunWarning(args: {
  runId: string | undefined;
  priorRunId: string | undefined;
  failureMessage: string | null;
  warningMessage: string | null;
  current: string | null;
}): string | null {
  if (args.failureMessage != null) return null;
  if (args.warningMessage != null) return args.warningMessage;
  if (args.runId && args.priorRunId && args.runId !== args.priorRunId) return null;
  return args.current;
}

export function nodeStatusFromRun(
  run: DesignerExecutionRun | null | undefined,
  nodeId: string,
): string {
  const state = run?.node_states?.[nodeId] as DesignerNodeState | undefined;
  return state?.status || 'pending';
}

export function mergeRunStatesIntoNodes<
  T extends {
    id: string;
    data: {
      status?: string;
      outputRef?: unknown;
      outputRefs?: unknown;
      error?: string | null;
    };
  },
>(nodes: T[], run: DesignerExecutionRun | null | undefined): T[] {
  return nodes.map((node) => {
    const state = run?.node_states?.[node.id];
    return {
      ...node,
      data: {
        ...node.data,
        status: state?.status || node.data.status || 'pending',
        outputRef: state?.output_ref ?? node.data.outputRef,
        outputRefs: state?.output_refs ?? node.data.outputRefs,
        error: state?.error ?? node.data.error ?? null,
      },
    };
  });
}
