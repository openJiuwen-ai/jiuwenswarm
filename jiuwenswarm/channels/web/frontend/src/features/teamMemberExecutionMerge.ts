// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * 成员执行事件（teamMemberExecutionEvents）的去重与合并规则。
 *
 * 同一次成员输出会从三条路径进入 store：实时帧、重连/刷新后 worker 重放的缓冲帧
 * （runtime_event.replayed）、以及 team.history.get 恢复的历史记录。三者的 id 各不相同，
 * 而重放帧里成员 final / tool_call 往往没有 timestamp（带 output_phase_id 的帧由后端改写为
 * completed_at），前端只能退回到达时刻。若只按 id 合并，刷新后就会出现一份时间等于刷新时刻
 * 的重复 final，工具调用也会被重放副本改写成刷新时刻，排序错乱。
 *
 * 规则：
 * - 工具调用 / 结果按 (member, kind, tool_call_id) 视为同一事件，保留最早的时间和最先的 id；
 * - final 在 60s 窗口内内容相同视为重复；重放来的 final 与已有 final 内容相同时不看时间窗口；
 * - 历史恢复与内存中的实时事件合并时，同样按上面两条处理，历史时间优先。
 */

import type { TeamMemberExecutionEvent } from '../stores/sessionStore';
import {
  mergeReviewerProgress,
  mergeToolResultProgress,
  resolveExecutionStatus,
  shouldDropToolResult,
} from '../stores/toolResultLifecycle';
import type { ToolCall, ToolResult } from '../types';
import type { NormalizedToolUpdate } from './tool-events/toolEventNormalizer';



export const FINAL_EVENT_DUPLICATE_WINDOW_MS = 60_000;

export function normalizeExecutionContent(content?: string): string {
  return (content || '').replace(/\s+/g, ' ').trim();
}

export function isDuplicateFinalExecutionEvent(
  existing: TeamMemberExecutionEvent,
  next: TeamMemberExecutionEvent,
): boolean {
  if (existing.kind !== 'final' || next.kind !== 'final') return false;
  if (existing.member_id !== next.member_id) return false;
  // 同一 id 是同一条流式输出的增量，不是重复。
  if (existing.id === next.id) return false;
  const content = normalizeExecutionContent(existing.content);
  if (!content || content !== normalizeExecutionContent(next.content)) return false;
  if (next.replayed || existing.replayed) return true;
  return Math.abs((existing.timestamp || 0) - (next.timestamp || 0)) <= FINAL_EVENT_DUPLICATE_WINDOW_MS;
}

function earlier(a: number | undefined, b: number | undefined): number {
  const values = [a, b].filter((value): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0);
  return values.length ? Math.min(...values) : (a ?? b ?? 0);
}

function withoutUndefined(event: TeamMemberExecutionEvent): TeamMemberExecutionEvent {
  return Object.fromEntries(
    Object.entries(event).filter(([, value]) => value !== undefined),
  ) as TeamMemberExecutionEvent;
}

/**
 * 把一条新事件并入列表（新事件在前，最多保留 limit 条）。
 *
 * 返回新数组；输入不变。
 */
export function upsertTeamMemberExecutionEvent(
  events: TeamMemberExecutionEvent[],
  incoming: TeamMemberExecutionEvent,
  limit = 300,
): TeamMemberExecutionEvent[] {
  const patch = withoutUndefined(incoming);

  const duplicateIndex = events.findIndex((item) => isDuplicateFinalExecutionEvent(item, patch));
  if (duplicateIndex >= 0) {
    const kept = events[duplicateIndex];
    const merged = {
      ...kept,
      ...patch,
      id: kept.id,
      timestamp: earlier(kept.timestamp, patch.timestamp),
      // 先到的副本若是历史/实时，就不因重放副本而带上 replayed 标记。
      replayed: kept.replayed && patch.replayed ? true : undefined,
    };
    // 重放的增量可能已经用自己的 id 建过一条半截 final，收尾时一并移除。
    return events
      .filter((item, index) => index === duplicateIndex || item.id !== patch.id)
      .map((item, index, list) => (list[index] === kept ? withoutUndefined(merged) : item));
  }

  const toolKey = executionToolKey(patch);
  const existingIndex = events.findIndex(
    (item) => item.id === patch.id || (toolKey !== null && executionToolKey(item) === toolKey),
  );
  if (existingIndex >= 0) {
    const existing = events[existingIndex];
    const updated = [...events];
    updated[existingIndex] = withoutUndefined({
      ...(toolKey ? mergeMemberToolEvent(existing, patch) : { ...existing, ...patch }),
      id: existing.id,
      timestamp: patch.tool_update_only ? existing.timestamp
        : existing.tool_update_only ? patch.timestamp
          : toolKey !== null ? earlier(existing.timestamp, patch.timestamp) : patch.timestamp ?? existing.timestamp,
      replayed: existing.replayed && patch.replayed ? true : undefined,
    });
    return updated;
  }

  return [patch, ...events].slice(0, limit);
}

/**
 * 历史恢复结果与内存中的实时事件合并：历史是时间的权威来源。
 *
 * 同一工具事件取历史的 id 与时间、实时的补充字段；与历史 final 重复的实时 final 丢弃。
 */
export function mergeRestoredExecutionEvents(
  history: TeamMemberExecutionEvent[],
  live: TeamMemberExecutionEvent[],
): TeamMemberExecutionEvent[] {
  // Slots preserve insertion order while indexes avoid rescanning all tool events.
  const slots: Array<TeamMemberExecutionEvent | undefined> = [];
  const ids = new Map<string, number>();
  const tools = new Map<string, number>();
  const finals = new Map<string, number[]>();
  const finalKeys = new Map<number, string>();
  for (const event of [...history].reverse().concat([...live].reverse())) {
    const patch = withoutUndefined(event);
    const finalKey = patch.kind === 'final'
      ? JSON.stringify([patch.member_id, normalizeExecutionContent(patch.content)]) : null;
    const duplicate = finalKey === null ? undefined : (finals.get(finalKey) ?? []).find((index) => {
      const candidate = slots[index];
      return candidate !== undefined && isDuplicateFinalExecutionEvent(candidate, patch);
    });
    const toolKey = executionToolKey(patch);
    const byId = ids.get(patch.id);
    const byTool = toolKey === null ? undefined : tools.get(toolKey);
    const index = duplicate ?? Math.max(byId ?? -1, byTool ?? -1);
    const existing = index < 0 ? undefined : slots[index];
    if (existing) {
      // Reuse the live merge for reviewer, result, timestamp and final semantics.
      slots[index] = upsertTeamMemberExecutionEvent([existing], patch, Number.MAX_SAFE_INTEGER)[0];
      if (duplicate !== undefined && byId !== undefined && byId !== index) slots[byId] = undefined;
    } else {
      slots.push(patch);
    }
    const keptIndex = existing ? index : slots.length - 1;
    const kept = slots[keptIndex]!;
    ids.set(kept.id, keptIndex);
    ids.set(patch.id, keptIndex);
    if (toolKey !== null) tools.set(toolKey, keptIndex);
    if (finalKey !== null && finalKeys.get(keptIndex) !== finalKey) {
      finalKeys.set(keptIndex, finalKey);
      const candidates = finals.get(finalKey) ?? [];
      candidates.unshift(keptIndex);
      finals.set(finalKey, candidates);
    }
  }
  return slots.filter((event): event is TeamMemberExecutionEvent => event !== undefined).reverse();
}

type Payload = Record<string, unknown>;

export function memberToolRequestId(payload: Payload): string | undefined {
  const request = payload.request_id;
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
  const request = memberToolRequestId(payload);
  if (!callId || (!role && !explicit && !request)) return undefined;
  const matches = events.filter((event) => event.tool_call_id === callId && (
    event.kind === 'tool_call' || event.kind === 'tool_result'
  ));
  const candidates = request ? matches.filter((event) => event.tool_request_id === request) : matches;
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
