import { readOutputOrder } from '../sessionOutput';
import type { McpAppResult, OutputOrder } from '../../types/message';
import { parseSkillTreePath, type SkillTreePath } from '../../types/skillTree';
import { parseBeamSearchProgress, type BeamSearchProgress } from '../../types/beamSearch';
import type { AutoReviewerMetadata } from '../../types';
import {
  effectiveReviewerStatus,
  normalizeReviewerMetadata,
  reviewerIndicatesFailure,
} from './reviewerMetadata';

type UnknownPayload = Record<string, unknown>;

const MERMAID_DIRECT_ID_PATTERN = /^[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*$/;
const UNICODE_CAPABILITY_ID_PATTERN = /^[\p{L}\p{M}\p{N}_-]+$/u;
const MERMAID_RESERVED_IDS = new Set([
  'acc_descr',
  'acc_descr_multiline',
  'acc_title',
  'alt',
  'and',
  'architecture-beta',
  'block-beta',
  'c4context',
  'class',
  'classdef',
  'click',
  'default',
  'direction',
  'else',
  'end',
  'flowchart',
  'gantt',
  'gitgraph',
  'graph',
  'journey',
  'linkstyle',
  'loop',
  'mindmap',
  'opt',
  'par',
  'participant',
  'pie',
  'rect',
  'requirementdiagram',
  'sankey-beta',
  'sequencediagram',
  'style',
  'state',
  'subgraph',
  'timeline',
  'xychart-beta',
]);
const PLANNED_GRAPH_NODE_RADIUS = 8;
const PLANNED_GRAPH_FONT_FAMILY = 'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Monaco, Consolas, monospace';
const PLANNED_GRAPH_FONT_SIZE = '11px';

function asRecord(value: unknown): UnknownPayload | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return null;
  }
  return value as UnknownPayload;
}

function parseArguments(raw: unknown): Record<string, unknown> {
  if (raw && typeof raw === 'object') {
    return raw as Record<string, unknown>;
  }
  if (typeof raw === 'string') {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object') {
        return parsed as Record<string, unknown>;
      }
    } catch {
      // ignore: 非 JSON 字符串时保持空对象
    }
  }
  return {};
}

function isPermissionFailureResult(result: string): boolean {
  const normalized = result.trim();
  return normalized.startsWith('[PERMISSION_DENIED]') || normalized.startsWith('[PERMISSION_REJECTED]') || normalized.startsWith('[PERMISSION_BLOCKED]');
}

function isErrorOnlyResult(value: unknown): boolean {
  const record = asRecord(value);
  return Boolean(record && Object.keys(record).length === 1 &&
    typeof record.error === 'string' && record.error.trim());
}

function isFailureStatus(status: string): boolean {
  return ['error', 'failed', 'failure', 'rejected', 'denied', 'blocked'].includes(status.trim().toLowerCase());
}

function resolveToolCallId(payload: UnknownPayload, fallback?: UnknownPayload): string | undefined {
  const candidates = [payload.id, payload.tool_call_id, payload.toolCallId, fallback?.tool_call_id, fallback?.toolCallId];
  for (const item of candidates) {
    if (typeof item === 'string' && item) {
      return item;
    }
  }
  return undefined;
}

function resolveMemberName(payload: UnknownPayload, fallback?: UnknownPayload): string | undefined {
  const candidates = [payload.member_name, fallback?.member_name];
  for (const item of candidates) {
    if (typeof item === 'string' && item.trim()) {
      return item.trim();
    }
  }

  let role = '';
  if (typeof payload.role === 'string') {
    role = payload.role;
  } else if (typeof fallback?.role === 'string') {
    role = fallback.role;
  }
  return role.trim().toLowerCase() === 'teammate' ? 'teammate' : undefined;
}

function isValidCapabilityId(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    UNICODE_CAPABILITY_ID_PATTERN.test(value) &&
    !MERMAID_RESERVED_IDS.has(value.toLowerCase())
  );
}

function isDirectMermaidId(value: string): boolean {
  const normalized = value.toLowerCase();
  return (
    MERMAID_DIRECT_ID_PATTERN.test(value) &&
    !Array.from(MERMAID_RESERVED_IDS).some((keyword) => normalized.startsWith(keyword))
  );
}

function mermaidNodeIds(nodeIds: string[]): Map<string, string> {
  const usedIds = new Set(nodeIds.filter(isDirectMermaidId));
  const renderedIds = new Map<string, string>();
  let aliasIndex = 0;

  for (const nodeId of nodeIds) {
    if (isDirectMermaidId(nodeId)) {
      renderedIds.set(nodeId, nodeId);
      continue;
    }

    let alias = `capability_${aliasIndex++}`;
    while (usedIds.has(alias)) {
      alias = `capability_${aliasIndex++}`;
    }
    usedIds.add(alias);
    renderedIds.set(nodeId, alias);
  }

  return renderedIds;
}

function compareStable(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function mermaidNodeLabel(label: string, nodeId: string): string {
  const text = label.replace(/[\p{Cc}\p{Zl}\p{Zp}]+/gu, ' ').trim() || nodeId;
  // A word joiner prevents Mermaid from treating \n or \N in a path as a line break.
  const escaped = text
    .replace(/\\(?=n)/gi, '\\\u2060')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/["\\`%#]/g, char => `\\u${char.charCodeAt(0).toString(16).padStart(4, '0')}`)
    // Mermaid scans the whole line for direction statements, even inside quotes.
    .replace(/direction\s/g, 'direction\\u0020');
  if (escaped === text) return `("${text}")`;

  // The flowchart lexer does not understand backslash escapes. YAML decodes them after tokenization.
  return `@{ shape: rounded, labelType: text, label: "${escaped}" }`;
}

/** 将合法的 planned_graph JGF 投影成 Mermaid，同一对节点之间的产物映射共用一条有向边。 */
export function plannedGraphToMermaid(rawOutput: unknown): string | undefined {
  const output = asRecord(rawOutput);
  const plannedGraph = asRecord(output?.planned_graph);
  const graph = asRecord(plannedGraph?.graph);
  const nodes = asRecord(graph?.nodes);
  const edges = graph?.edges;
  if (!graph || !nodes || !Array.isArray(edges)) {
    return undefined;
  }

  const nodeIds = Object.keys(nodes);
  if (
    nodeIds.length === 0 ||
    nodeIds.some((nodeId) => !isValidCapabilityId(nodeId) || !asRecord(nodes[nodeId]))
  ) {
    return undefined;
  }

  const nodeIdSet = new Set(nodeIds);
  const normalizedEdges: Array<{ source: string; target: string }> = [];
  for (const edge of edges) {
    const edgeRecord = asRecord(edge);
    const source = edgeRecord?.source;
    const target = edgeRecord?.target;
    if (
      !edgeRecord ||
      edgeRecord.relation !== 'can_feed' ||
      !isValidCapabilityId(source) ||
      !isValidCapabilityId(target) ||
      !nodeIdSet.has(source) ||
      !nodeIdSet.has(target)
    ) {
      return undefined;
    }
    normalizedEdges.push({ source, target });
  }

  normalizedEdges.sort((left, right) =>
    compareStable(left.source, right.source) || compareStable(left.target, right.target)
  );
  nodeIds.sort(compareStable);
  const renderedNodeIds = mermaidNodeIds(nodeIds);

  return [
    `%%{init: ${JSON.stringify({
      fontFamily: PLANNED_GRAPH_FONT_FAMILY,
      themeVariables: {
        fontSize: PLANNED_GRAPH_FONT_SIZE,
        radius: PLANNED_GRAPH_NODE_RADIUS,
      },
    })}}%%`,
    'flowchart LR',
    ...nodeIds.map(nodeId => {
      const label = String(asRecord(nodes[nodeId])?.label || '');
      return `${renderedNodeIds.get(nodeId)}${mermaidNodeLabel(label, nodeId)}`;
    }),
    ...new Set(normalizedEdges.map(
      ({ source, target }) => `${renderedNodeIds.get(source)} --> ${renderedNodeIds.get(target)}`,
    )),
  ].join('\n');
}

export interface NormalizedToolCall {
  outputOrder?: OutputOrder;
  id: string;
  name: string;
  arguments: Record<string, unknown>;
  description?: string;
  formatted_args?: string;
  /** 模型生成的自然语言目标，原样展示，不走 i18n。 */
  call_goal?: string;
  source_skill?: string;
  /** @deprecated 仅用于兼容旧事件，不参与标题渲染 */
  display_name?: string;
  memberName?: string;
  reviewer?: AutoReviewerMetadata;
}

export interface NormalizedToolResult {
  toolName: string;
  toolCallId?: string;
  result: string;
  success: boolean;
  /** status=pending 表示后台任务已接受，尚未进入终态。 */
  pending?: boolean;
  /** status=timeout / timed_out 时为 true，供 store 落成 timeout */
  timedOut?: boolean;
  summary?: string;
  skillTree?: SkillTreePath;
  beamSearch?: BeamSearchProgress;
  /** 仅 symphony_compose_graph 的合法 planned_graph 前端展示投影。 */
  mermaid?: string;
  reviewer?: AutoReviewerMetadata;
  mcpApp?: McpAppResult;
}

/** Project the backend's ``raw_output.mcp_app`` block (MCP Apps tool UI). */
export function parseMcpAppResult(value: unknown): McpAppResult | undefined {
  const record = asRecord(value);
  if (!record) return undefined;
  const { server, tool, resourceUri } = record;
  if (typeof server !== 'string' || !server) return undefined;
  if (typeof tool !== 'string' || !tool) return undefined;
  if (typeof resourceUri !== 'string' || !resourceUri.startsWith('ui://')) return undefined;
  const toolResult = asRecord(record.toolResult);
  return {
    server,
    tool,
    resourceUri,
    arguments: asRecord(record.arguments) ?? {},
    ...(toolResult ? { toolResult } : {}),
  };
}

export interface NormalizedToolUpdate {
  toolName: string;
  toolCallId?: string;
  beamSearch?: BeamSearchProgress;
  reviewer?: AutoReviewerMetadata;
}

export function normalizeToolCallPayload(payload: UnknownPayload): NormalizedToolCall {
  const toolCallPayload = asRecord(payload.tool_call) ?? payload;
  const id = resolveToolCallId(toolCallPayload, payload) || `tool-${Date.now()}`;
  const name = (typeof toolCallPayload.name === 'string' && toolCallPayload.name) || (typeof payload.tool_name === 'string' && payload.tool_name) || 'unknown';
  const description = typeof toolCallPayload.description === 'string' ? toolCallPayload.description : undefined;
  const formatted_args = typeof toolCallPayload.formatted_args === 'string' ? toolCallPayload.formatted_args : undefined;
  const callGoalRaw =
    typeof toolCallPayload.call_goal === 'string'
      ? toolCallPayload.call_goal
      : typeof toolCallPayload.callGoal === 'string'
        ? toolCallPayload.callGoal
        : '';
  const call_goal = callGoalRaw.trim() || undefined;
  const displayNameRaw =
    (typeof toolCallPayload.display_name === 'string' && toolCallPayload.display_name) ||
    (typeof toolCallPayload.displayName === 'string' && toolCallPayload.displayName) ||
    '';
  const display_name = displayNameRaw.trim() || undefined;
  const memberName = resolveMemberName(toolCallPayload, payload);

  return {
    outputOrder: readOutputOrder(payload),
    id,
    name,
    arguments: parseArguments(toolCallPayload.arguments),
    description,
    formatted_args,
    call_goal,
    source_skill: typeof toolCallPayload.source_skill === 'string'
      ? toolCallPayload.source_skill.trim() || undefined
      : undefined,
    display_name,
    memberName,
    reviewer: normalizeReviewerMetadata(payload),
  };
}

export function normalizeToolResultPayload(payload: UnknownPayload): NormalizedToolResult {
  const toolResultPayload = asRecord(payload.tool_result) ?? payload;
  const toolName =
    (typeof toolResultPayload.tool_name === 'string' && toolResultPayload.tool_name) ||
    (typeof toolResultPayload.name === 'string' && toolResultPayload.name) ||
    'unknown';
  const rawOutputRecord =
    asRecord(toolResultPayload.raw_output) ?? asRecord(toolResultPayload.rawOutput);
  const rawOutputData = asRecord(rawOutputRecord?.data);
  const rawOutputResult =
    typeof rawOutputRecord?.result === 'string'
      ? rawOutputRecord.result
      : undefined;
  const nestedDataResult =
    typeof rawOutputData?.result === 'string'
      ? rawOutputData.result
      : typeof rawOutputData?.message === 'string'
        ? rawOutputData.message
        : undefined;
  const directDataRecord = asRecord(toolResultPayload.data);
  const directDataResult =
    typeof directDataRecord?.result === 'string'
      ? directDataRecord.result
      : typeof directDataRecord?.message === 'string'
        ? directDataRecord.message
        : undefined;
  const rawOutputFallback =
    typeof rawOutputRecord?.output === 'string'
      ? rawOutputRecord.output
      : undefined;
  // `rendered_result` is the text the model read for the call. `result` is the
  // compatibility str() of the structured tool result; it is only a fallback
  // for events that predate `rendered_result` and is removed once the UI reads
  // structured data.
  const renderedResult =
    typeof toolResultPayload.rendered_result === 'string'
      ? toolResultPayload.rendered_result
      : undefined;
  const result =
    rawOutputResult ||
    nestedDataResult ||
    renderedResult ||
    (typeof toolResultPayload.result === 'string' &&
      toolResultPayload.result) ||
    directDataResult ||
    rawOutputFallback ||
    (typeof toolResultPayload.data === 'string' ? toolResultPayload.data : '') ||
    (typeof toolResultPayload.error === 'string'
      ? toolResultPayload.error
      : '');
  const status =
    typeof toolResultPayload.status === 'string'
      ? toolResultPayload.status.trim().toLowerCase()
      : typeof rawOutputRecord?.status === 'string'
        ? rawOutputRecord.status.trim().toLowerCase()
        : typeof rawOutputData?.status === 'string'
          ? rawOutputData.status.trim().toLowerCase()
          : '';
  // Video results describe the ingest job; a pending job does not keep the
  // submit/status call running. An explicit execution status still takes priority.
  const videoMemoryTool = toolName === 'agent_memory_video_submit' || toolName === 'agent_memory_video_status';
  const pending = status === 'pending' &&
    (!videoMemoryTool || typeof toolResultPayload.status === 'string');
  const timedOut = status === 'timeout' || status === 'timed_out';
  const statusFailed = !pending && (timedOut || ['error', 'failed', 'failure'].includes(status));
  const reviewer = normalizeReviewerMetadata(payload) ?? normalizeReviewerMetadata(toolResultPayload);
  const reviewerStatus = effectiveReviewerStatus(reviewer);
  const hasExplicitSuccess = typeof toolResultPayload.success === 'boolean';
  // Older tool events carry only the structured error envelope, with no verdict.
  const legacyErrorFailure = !hasExplicitSuccess && !status &&
    [payload, toolResultPayload, rawOutputRecord, rawOutputData].every(item => item?.pending !== true) &&
    isErrorOnlyResult(rawOutputRecord);
  const trustedApproval = reviewerStatus === 'approved' || reviewerStatus === 'deterministic_allow';
  // Old text-only failures have no approval identity; never infer a reviewer.
  const legacyMarkerFailure =
    !hasExplicitSuccess && !status && !trustedApproval &&
    [payload, toolResultPayload, rawOutputRecord, rawOutputData].every(item => item?.pending === undefined) &&
    isPermissionFailureResult(result);
  const permissionFailure = reviewerIndicatesFailure(reviewer);
  const effectivePending = pending && !permissionFailure;
  const baseSuccess = pending
    ? true
    : hasExplicitSuccess
      ? toolResultPayload.success === true && !timedOut
      : status ? !statusFailed : true;
  const success = baseSuccess && !permissionFailure && !legacyMarkerFailure && !legacyErrorFailure &&
    !(reviewerStatus && !pending && isFailureStatus(status));
  const toolCallId = resolveToolCallId(toolResultPayload, payload);
  const summary =
    typeof toolResultPayload.summary === 'string'
      ? toolResultPayload.summary
      : success ? undefined : '❌';
  const skillTree =
    parseSkillTreePath(toolResultPayload.raw_output) ??
    parseSkillTreePath(toolResultPayload.rawOutput);
  const beamSearch =
    parseBeamSearchProgress(rawOutputRecord?.beam_search);
  const mermaid =
    toolName === 'symphony_compose_graph' &&
    success &&
    !pending &&
    !timedOut
      ? plannedGraphToMermaid(rawOutputRecord)
      : undefined;
  const mcpApp = parseMcpAppResult(rawOutputRecord?.mcp_app);

  return {
    toolName,
    toolCallId,
    result,
    success,
    ...(effectivePending ? { pending: true } : {}),
    ...(timedOut ? { timedOut: true } : {}),
    summary,
    skillTree,
    beamSearch,
    ...(mermaid ? { mermaid } : {}),
    ...(mcpApp ? { mcpApp } : {}),
    reviewer,
  };
}

export function normalizeToolUpdatePayload(payload: UnknownPayload): NormalizedToolUpdate {
  const update = asRecord(payload.tool_update) ?? payload;
  return {
    toolName: (typeof update.tool_name === 'string' && update.tool_name) || 'unknown',
    toolCallId: resolveToolCallId(update, payload),
    beamSearch: parseBeamSearchProgress(update.beam_search_event),
    reviewer: normalizeReviewerMetadata(update) ?? normalizeReviewerMetadata(payload),
  };
}
