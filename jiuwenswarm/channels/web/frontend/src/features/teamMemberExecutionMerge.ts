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
import { executionToolKey, mergeMemberToolEvent } from './teamMemberToolEvents';

export { executionToolKey } from './teamMemberToolEvents';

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
  let merged: TeamMemberExecutionEvent[] = [];
  for (const event of [...history].reverse()) {
    merged = upsertTeamMemberExecutionEvent(merged, event, Number.MAX_SAFE_INTEGER);
  }
  // live 新事件在前；按时间正序并入，让 upsert 的“新事件在前”语义保持一致。
  const ordered = [...live].reverse();
  for (const event of ordered) {
    merged = upsertTeamMemberExecutionEvent(merged, event, Number.MAX_SAFE_INTEGER);
  }
  return merged;
}
