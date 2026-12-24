/**
 * Pure Mermaid `sequenceDiagram` generator for the Swarm Replay Stage.
 *
 * Strictly read-only, zero React/DOM dependencies, and D-05 privacy-safe:
 * only uses member labels, timestamps, interaction kinds, and task IDs at or
 * before `playheadMs` — never reads prompt, message body, or tool output text.
 */

import type { ReplayInteractionKind, ReplayTimeline } from './replayTimeline';

export interface ReplaySequenceLabels {
  /** Localized interaction kind labels keyed by `ReplayInteractionKind`. */
  interactionKind: Record<ReplayInteractionKind, string>;
  /** Label for a task completion milestone note, e.g. `"完成任务"`. */
  taskCompleted: string;
  /** Label for a team broadcast receiver, e.g. `"全员广播"`. */
  broadcastAll: string;
  /** Clock formatter matching the replay stage (`0:42`). */
  formatClock: (ms: number) => string;
}

export interface ReplaySequenceBuildResult {
  /** Valid Mermaid `sequenceDiagram` source code, or `null` when no events exist up to `playheadMs`. */
  code: string | null;
  /** Total events rendered in the diagram. */
  eventCount: number;
  /** True when events exceeded `maxEvents` and the most recent window was emitted. */
  truncated: boolean;
}

const DEFAULT_MAX_EVENTS = 80;

/** Escape characters that break Mermaid sequenceDiagram syntax without corrupting slugs like `task-x86`. */
export function sanitizeMermaidText(raw: string, allowColon = false): string {
  const withoutSyntax = raw
    .replace(/\r?\n+/g, ' ')
    .replace(/%%/g, ' ')
    .replace(/-->>|-->|->>|--x/g, ' ')
    .replace(/(^|\s)-x(?=\s|$)/g, ' ');
  const cleaned = allowColon
    ? withoutSyntax.replace(/[;#`<>"{}]/g, ' ')
    : withoutSyntax.replace(/[;:#`<>"{}]/g, ' ');
  return cleaned.replace(/\s+/g, ' ').trim();
}

interface SequenceEvent {
  timeMs: number;
  order: number;
  line: string;
}

/**
 * Build a Mermaid `sequenceDiagram` strictly as-of `playheadMs`.
 *
 * Deduplicates simultaneous team-wide broadcasts (same sender + recordId/timestamp)
 * into a single crisp note/arrow so multi-agent broadcasts read cleanly.
 */
export function buildReplaySequenceMermaid(
  timeline: ReplayTimeline,
  playheadMs: number,
  labels: ReplaySequenceLabels,
  maxEvents = DEFAULT_MAX_EVENTS,
): ReplaySequenceBuildResult {
  if (timeline.lanes.length === 0) {
    return { code: null, eventCount: 0, truncated: false };
  }

  const aliasBySubject = new Map<string, string>();
  const aliasByMemberKey = new Map<string, string>();
  const participants: Array<{ alias: string; label: string }> = [];

  timeline.lanes.forEach((lane, idx) => {
    const alias = `agent_${idx}`;
    const safeLabel = sanitizeMermaidText(lane.label) || `Agent ${idx + 1}`;
    aliasBySubject.set(lane.subjectId, alias);
    aliasByMemberKey.set(lane.memberKey, alias);
    participants.push({ alias, label: safeLabel });
  });

  const events: SequenceEvent[] = [];
  let seqOrder = 0;

  // Coalesce broadcasts that fan out from the same sender at the same timestamp/recordId.
  const seenBroadcasts = new Set<string>();
  for (const item of timeline.interactions ?? []) {
    if (item.timeMs > playheadMs) break;
    const fromAlias = aliasBySubject.get(item.fromSubjectId);
    const toAlias = aliasBySubject.get(item.toSubjectId);
    if (fromAlias === undefined) continue;

    const clock = sanitizeMermaidText(labels.formatClock(item.timeMs), true);
    const kindText = sanitizeMermaidText(labels.interactionKind[item.kind] ?? item.kind);

    if (item.kind === 'broadcast') {
      const bKey = `${item.fromSubjectId}\u0000${item.recordId ?? item.timeMs}`;
      if (seenBroadcasts.has(bKey)) continue;
      seenBroadcasts.add(bKey);
      const bText = sanitizeMermaidText(labels.broadcastAll);
      events.push({
        timeMs: item.timeMs,
        order: seqOrder++,
        line: `  Note over ${fromAlias}: ${clock} ${bText}`,
      });
      continue;
    }

    if (toAlias === undefined || fromAlias === toAlias) continue;
    const arrow = item.kind === 'review_reject'
      ? '-x'
      : item.kind === 'handoff'
        ? '-->>'
        : '->>';
    events.push({
      timeMs: item.timeMs,
      order: seqOrder++,
      line: `  ${fromAlias}${arrow}${toAlias}: ${clock} ${kindText}`,
    });
  }

  // Add completed task milestones as clean inline notes on the true assignee lane
  // (tracking latestAssignee across created -> claimed -> completed just like replayFrame.ts).
  for (const task of timeline.tasks) {
    let latestAssignee: string | undefined;
    for (const tr of task.transitions) {
      if (tr.timeMs > playheadMs) break;
      if (tr.assignee !== undefined && tr.assignee.trim().length > 0) {
        latestAssignee = tr.assignee;
      }
      if (tr.status !== 'completed') continue;
      const targetAlias = latestAssignee !== undefined
        ? (aliasByMemberKey.get(latestAssignee) ?? participants[0]?.alias)
        : participants[0]?.alias;
      if (targetAlias === undefined) continue;
      const clock = sanitizeMermaidText(labels.formatClock(tr.timeMs), true);
      const taskLabel = sanitizeMermaidText(task.taskId);
      const doneText = sanitizeMermaidText(labels.taskCompleted);
      events.push({
        timeMs: tr.timeMs,
        order: seqOrder++,
        line: `  Note right of ${targetAlias}: ${clock} ${doneText} ${taskLabel}`,
      });
    }
  }

  if (events.length === 0) {
    return { code: null, eventCount: 0, truncated: false };
  }

  events.sort((a, b) => (a.timeMs !== b.timeMs ? a.timeMs - b.timeMs : a.order - b.order));
  const truncated = events.length > maxEvents;
  const sliced = truncated ? events.slice(events.length - maxEvents) : events;

  const lines: string[] = [
    'sequenceDiagram',
    '  autonumber',
    ...participants.map(p => `  participant ${p.alias} as ${p.label}`),
    ...sliced.map(e => e.line),
  ];

  return {
    code: lines.join('\n'),
    eventCount: sliced.length,
    truncated,
  };
}
