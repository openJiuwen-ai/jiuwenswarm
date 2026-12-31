import type { DesignerExecutionRun, DesignerNodeState } from './executionGraphTypes';
import { DESIGNER_RUN_STATUS_FAILED } from './executionGraphTypes';

export const DESIGNER_ACTIVE_RUN_STATUSES = new Set(['running', 'paused']);
export const DESIGNER_TERMINAL_RUN_STATUSES = new Set(['completed', 'failed', 'cancelled']);

export function isActiveDesignerRun(status: string | undefined): boolean {
  return Boolean(status && DESIGNER_ACTIVE_RUN_STATUSES.has(status));
}

// Provider wordings: MiniMax "1026 content blocked by moderation", DashScope
// "DataInspectionFailed", ModelArk "*SensitiveContentDetected".
function flagsPrivacy(lower: string): boolean {
  return lower.includes('privacyinformation') || lower.includes('may contain real person')
    || lower.includes('may contain a real person');
}

export function isDesignerModerationError(message: string | null | undefined): boolean {
  const lower = String(message || '').toLowerCase();
  const code = lower.split('_').join('');
  return flagsPrivacy(lower) || lower.includes('content blocked') || lower.includes('moderation')
    || lower.includes('sensitive content') || code.includes('datainspectionfailed')
    || code.includes('sensitivecontentdetected');
}

function decimalIndex(value: string): string {
  return value && [...value].every(c => c >= '0' && c <= '9') ? value : '';
}

/** Expose only a local reference label, never a provider request or its IDs. */
export function designerModerationDetails(message: string | null | undefined) {
  const error = String(message || '').trimEnd();
  const privacy = flagsPrivacy(error.toLowerCase());
  const marker = 'Reference image ';
  const start = error.lastIndexOf(marker);
  if (start >= 0 && error.endsWith('.') && (!start || !error[start - 1].trim())) {
    const tail = error.slice(start + marker.length, -1);
    const separator = tail.indexOf(': ');
    const index = separator > 0 ? decimalIndex(tail.slice(0, separator)) : '';
    const label = tail.slice(separator + 2);
    if (index && label && label.length <= 160 && !label.includes('\n') && !label.includes('\r')) {
      return { privacy, index, label };
    }
  }
  const offset = error.indexOf('content[');
  const end = error.indexOf(']', offset);
  const index = offset >= 0 && end > offset ? decimalIndex(error.slice(offset + 'content['.length, end)) : '';
  return { privacy, index, label: '' };
}

/** Keep provider diagnostics out of both the canvas message and its tooltip. */
export function designerErrorMessage(message: string, language: string): string {
  if (!isDesignerModerationError(message)) return message;
  const { privacy, index, label } = designerModerationDetails(message);
  const zh = language.toLowerCase().startsWith('zh');
  if (!privacy) {
    return zh
      ? '模型的内容审核拦截了此次生成。请检查节点提示词与参考素材。'
      : 'The provider blocked this generation during content review. Check the prompt and references.';
  }
  const reason = zh
    ? '模型服务提示输入图片可能含有真人。请检查参考图并替换为符合要求的图片后重试。'
    : 'The provider flagged a possible real person in an input image. Check the reference and replace it with an eligible image before retrying.';
  if (!index) return reason;
  const reference = zh ? '参考图 ' : 'Reference image ';
  return reason + ' ' + reference + index + (label ? ' (' + label + ')' : '');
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
