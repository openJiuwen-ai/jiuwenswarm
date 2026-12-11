// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import type { TeamMemberExecutionEvent } from '../stores/sessionStore';
import {
  mergeReviewerProgress,
  mergeToolResultProgress,
  resolveExecutionStatus,
  shouldDropToolResult,
} from '../stores/toolResultLifecycle';
import type { ToolCall, ToolResult } from '../types';
import type { NormalizedToolUpdate } from './tool-events/toolEventNormalizer';

type Payload = Record<string, unknown>;

export function memberToolRequestId(payload: Payload): string | undefined {
  const request = payload.request_id ?? payload.rid ?? payload.execution_id;
  return typeof request === 'string' && request ? request : undefined;
}

export function memberToolCallFields(payload: Payload, call: ToolCall) {
  return {
    tool_request_id: memberToolRequestId(payload),
    tool_arguments: call.arguments,
    tool_reviewer: call.reviewer,
    tool_update_only: false,
  };
}

export function memberToolResultFields(payload: Payload, result: ToolResult) {
  const { toolName, toolCallId, success, result: text, summary, pending, timedOut, reviewer } = result;
  return {
    tool_request_id: memberToolRequestId(payload),
    tool_result: { toolName, toolCallId, success, result: text, summary, pending, timedOut, reviewer },
  };
}

export function resolveMemberToolOwner(
  events: TeamMemberExecutionEvent[], payload: Payload, callId?: string,
): string | undefined {
  const role = String(payload.role ?? '').trim().toLowerCase();
  if (role && role !== 'teammate') return undefined;
  const explicit = [payload.member_name, payload.member_id, payload.source_member]
    .find((value): value is string => typeof value === 'string' && Boolean(value.trim()))?.trim();
  if (explicit && role === 'teammate') return explicit;
  if (!callId) return undefined;
  const request = memberToolRequestId(payload);
  const matches = events.filter((event) => event.tool_call_id === callId && (
    event.kind === 'tool_call' || event.kind === 'tool_result'
  ));
  const exact = request ? matches.filter((event) => event.tool_request_id === request) : matches;
  const candidates = exact.length ? exact : matches.filter((event) => !event.tool_request_id);
  const members = new Set(candidates.map((event) => event.member_id));
  if (explicit) return members.has(explicit) ? explicit : undefined;
  return members.size === 1 ? members.values().next().value : undefined;
}

export function memberToolUpdateEvent(
  events: TeamMemberExecutionEvent[], payload: Payload, update: NormalizedToolUpdate, timestamp: number,
): TeamMemberExecutionEvent | undefined {
  if (!update.toolCallId || !update.reviewer) return undefined;
  const member = resolveMemberToolOwner(events, payload, update.toolCallId);
  if (!member) return undefined;
  return {
    id: JSON.stringify(['member-tool-update', member, update.toolCallId]),
    member_id: member,
    kind: 'tool_call',
    timestamp,
    title: '',
    tool_call_id: update.toolCallId,
    tool_request_id: memberToolRequestId(payload),
    tool_reviewer: update.reviewer,
    tool_update_only: true,
  };
}

export function executionToolKey(event: TeamMemberExecutionEvent): string | null {
  if ((event.kind !== 'tool_call' && event.kind !== 'tool_result') || !event.tool_call_id) return null;
  return JSON.stringify([event.member_id, event.kind, event.tool_call_id]);
}

// Live, restored and buffered frames share the same member tool lifecycle.
export function mergeMemberToolEvent(
  existing: TeamMemberExecutionEvent, incoming: TeamMemberExecutionEvent,
): TeamMemberExecutionEvent {
  if (incoming.kind === 'tool_call') {
    const reviewer = incoming.tool_reviewer
      ? mergeReviewerProgress(existing.tool_reviewer, incoming.tool_reviewer)
      : existing.tool_reviewer;
    return {
      ...(incoming.tool_update_only ? existing : { ...existing, ...incoming }),
      tool_request_id: incoming.tool_request_id ?? existing.tool_request_id,
      tool_reviewer: reviewer,
    };
  }

  const previous = existing.tool_result;
  const next = incoming.tool_result;
  if (previous && !next) return existing;
  if (!next) return { ...existing, ...incoming };
  const result = mergeToolResultProgress(previous, next);
  if (previous && shouldDropToolResult(resolveExecutionStatus(previous), previous, result)) {
    // Keep execution data when a stale pending frame arrives, but accept newly
    // available approval information.
    return { ...existing, tool_result: mergeToolResultProgress(previous, { ...previous, reviewer: next.reviewer }) };
  }
  return { ...existing, ...incoming, tool_result: result };
}

export function memberToolReview(
  call?: TeamMemberExecutionEvent, result?: TeamMemberExecutionEvent,
) {
  const reviewer = result?.tool_result?.reviewer;
  return call?.tool_reviewer ? mergeReviewerProgress(reviewer, call.tool_reviewer) : reviewer;
}
