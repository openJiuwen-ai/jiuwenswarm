/**
 * Pure opt-in lookup of text behind replay activities (inline excerpt + member I/O inspector).
 *
 * The replay timeline/frame read models never carry content. Only the stage, and only after
 * the viewer explicitly enables details or expands the member I/O drawer, queries this module.
 * All lookups are strictly as-of `playheadMs` so future inputs/outputs are never leaked.
 */

import type { ReplayActivity, ReplayActivityKind, ReplayLane } from './replayTimeline';
import type { TrajectorySnapshot } from './trajectory/model';
import { trajectoryRecordId, type TrajectoryCell } from './trajectory/record';

export const REPLAY_DETAIL_LIMIT = 240;
export const REPLAY_IO_LIMIT = 1200;

export interface ReplayIOEntry {
  recordId: string;
  timeMs: number;
  kind: ReplayActivityKind;
  toolName?: string;
  /** True when the activity is still running at `playheadMs` and its output is not settled yet. */
  pending: boolean;
  input?: string;
  thinking?: string;
  output?: string;
}

export interface ReplayMemberIO {
  /** Most recent incoming message/prompt received by this member at or before `playheadMs`. */
  latestInput: ReplayIOEntry | null;
  /** Active or focused (or latest) thinking/tool step at or before `playheadMs`. */
  latestStep: ReplayIOEntry | null;
  /** Settled output for the current/focused step (`null` while the active step is still pending). */
  latestOutput: ReplayIOEntry | null;
  /** Most recent settled output at or before `playheadMs` (preserved while a newer step is running so output never flashes away). */
  lastSettledOutput: ReplayIOEntry | null;
}

const cellIndexCache = new WeakMap<TrajectorySnapshot, Map<string, TrajectoryCell>>();

function cellIndexOf(snapshot: TrajectorySnapshot): Map<string, TrajectoryCell> {
  const cached = cellIndexCache.get(snapshot);
  if (cached !== undefined) return cached;
  const index = new Map<string, TrajectoryCell>();
  for (const turn of snapshot.turns) {
    for (const group of turn.groups) {
      for (const cell of group.cells) {
        if (cell.kind === 'message' && cell.requestRecordId !== undefined && !index.has(cell.requestRecordId)) {
          index.set(cell.requestRecordId, cell);
        }
        if (cell.recordId !== undefined && !index.has(cell.recordId)) {
          index.set(cell.recordId, cell);
        }
        const canonicalId = trajectoryRecordId(cell);
        if (!index.has(canonicalId)) index.set(canonicalId, cell);
        const fallbackKey = `${cell.kind}\u0000index\u0000${cell.index}`;
        if (!index.has(fallbackKey)) index.set(fallbackKey, cell);
      }
    }
  }
  cellIndexCache.set(snapshot, index);
  return index;
}

function clipSingleLine(text: string): string {
  const collapsed = text.replace(/\s+/g, ' ').trim();
  return collapsed.length <= REPLAY_DETAIL_LIMIT ? collapsed : `${collapsed.slice(0, REPLAY_DETAIL_LIMIT)}\u2026`;
}

function clipBlock(text: string | undefined, limit = REPLAY_IO_LIMIT): string | undefined {
  if (text === undefined) return undefined;
  const trimmed = text.trim();
  if (trimmed.length === 0) return undefined;
  return trimmed.length <= limit ? trimmed : `${trimmed.slice(0, limit)}\u2026`;
}

function unescapeXmlEntities(text: string): string {
  return text
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&amp;/g, '&');
}

function formatReadableInput(raw: string | undefined): string | undefined {
  if (raw === undefined) return undefined;
  const trimmed = raw.trim();
  if (trimmed.length === 0) return undefined;
  if (!/<team-(clock|inbound|note|event)\b/i.test(trimmed)) {
    return clipBlock(trimmed);
  }
  // Strip noisy internal clock/note XML wrappers (self-closing or paired) so opt-in member inputs read cleanly.
  let cleaned = trimmed
    .replace(/<team-clock\b[^>]*\/>\s*/gi, '')
    .replace(/<team-clock\b[^>]*>[\s\S]*?<\/team-clock>\s*/gi, '')
    .replace(/<team-note\b[^>]*\/>\s*/gi, '')
    .replace(/<team-note\b[^>]*>[\s\S]*?<\/team-note>\s*/gi, '');

  // Unwrap <team-inbound from="..." type="...">...</team-inbound> (both quote styles + OTLP-truncated tail).
  const formatInbound = (attrs: string, inner: string): string => {
    const fromMatch = /\bfrom=["']([^"']+)["']/i.exec(attrs);
    const typeMatch = /\btype=["']([^"']+)["']/i.exec(attrs);
    const headerParts = [fromMatch?.[1], typeMatch?.[1]].filter((s): s is string => s !== undefined && s.length > 0);
    const body = unescapeXmlEntities(inner.trim());
    if (headerParts.length === 0) return body;
    return `**[${headerParts.join(' · ')}]**\n\n${body}`;
  };
  cleaned = cleaned.replace(
    /<team-inbound\b([^>]*)>([\s\S]*?)<\/team-inbound>/gi,
    (_full, attrs: string, inner: string) => formatInbound(attrs, inner),
  );
  cleaned = cleaned.replace(
    /<team-inbound\b([^>]*)>([\s\S]*)$/gi,
    (_full, attrs: string, inner: string) => formatInbound(attrs, inner),
  );

  // Unwrap <team-event kind="...">...</team-event> (including truncated tail).
  const formatEvent = (attrs: string, inner: string): string => {
    const kindMatch = /\bkind=["']([^"']+)["']/i.exec(attrs);
    const body = unescapeXmlEntities(inner.trim());
    if (kindMatch?.[1] === undefined) return body;
    return `**[${kindMatch[1]}]**\n\n${body}`;
  };
  cleaned = cleaned.replace(
    /<team-event\b([^>]*)>([\s\S]*?)<\/team-event>/gi,
    (_full, attrs: string, inner: string) => formatEvent(attrs, inner),
  );
  cleaned = cleaned.replace(
    /<team-event\b([^>]*)>([\s\S]*)$/gi,
    (_full, attrs: string, inner: string) => formatEvent(attrs, inner),
  );

  // Never leak raw XML back when the payload contained only internal clock/note envelopes.
  return clipBlock(cleaned.trim());
}

function toolArgumentsText(cell: TrajectoryCell): string | undefined {
  let raw: string | undefined;
  if (cell.inputDetail !== undefined && cell.inputDetail.trim().length > 0) {
    raw = cell.inputDetail.trim();
  } else {
    const sep = ' \u00b7 ';
    const idx = cell.text.indexOf(sep);
    raw = idx >= 0 ? cell.text.slice(idx + sep.length).trim() : cell.text.trim();
  }
  if (raw === undefined || raw.length === 0) return undefined;
  // Pretty-format peer messaging JSON into readable Markdown paragraphs instead of raw escaped JSON.
  if (raw.startsWith('{') && raw.endsWith('}')) {
    try {
      const parsed = JSON.parse(raw) as unknown;
      if (parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)) {
        const rec = parsed as Record<string, unknown>;
        const content = typeof rec.content === 'string' && rec.content.trim().length > 0 ? rec.content.trim() : undefined;
        const summary = typeof rec.summary === 'string' && rec.summary.trim().length > 0 ? rec.summary.trim() : undefined;
        const to = typeof rec.to === 'string' && rec.to.trim().length > 0 ? rec.to.trim() : undefined;
        if (content !== undefined || summary !== undefined) {
          const blocks: string[] = [];
          if (to !== undefined) blocks.push(`**to:** \`${to}\``);
          if (summary !== undefined && summary !== content) blocks.push(`**${summary}**`);
          if (content !== undefined) blocks.push(content);
          return clipBlock(blocks.join('\n\n'));
        }
      }
    } catch {
      // Keep original text when JSON is truncated or non-object.
    }
  }
  return clipBlock(raw);
}

function isSettledAt(activity: ReplayActivity, playheadMs: number): boolean {
  if (activity.instant) return activity.startMs <= playheadMs;
  return activity.endMs !== null && activity.endMs <= playheadMs;
}

const PROJECTOR_OUTPUT_SENTINELS = new Set([
  'Tool call only',
  'No output content',
  'Waiting for model response\u2026',
  'Waiting for model response...',
  'Output content is no longer stored',
  'Output not observed (request logs did not arrive)',
]);

function firstNonEmpty(...values: Array<string | undefined>): string | undefined {
  for (const value of values) {
    if (value !== undefined && value.trim().length > 0) return value;
  }
  return undefined;
}

function settledModelOutputOf(cell: TrajectoryCell): string | undefined {
  if (cell.outputDetail !== undefined && cell.outputDetail.trim().length > 0) {
    return clipBlock(cell.outputDetail);
  }
  if (cell.isError === true && cell.result !== undefined && cell.result.trim().length > 0) {
    return clipBlock(cell.result);
  }
  const rawText = cell.text.trim();
  if (rawText.length === 0 || PROJECTOR_OUTPUT_SENTINELS.has(rawText)) return undefined;
  if (cell.thinkingDetail !== undefined && rawText === cell.thinkingDetail.trim()) return undefined;
  return clipBlock(rawText);
}

function entryForActivity(
  index: Map<string, TrajectoryCell>,
  activity: ReplayActivity,
  playheadMs: number,
): ReplayIOEntry | null {
  const cell = index.get(activity.recordId);
  if (cell === undefined) return null;

  const settled = isSettledAt(activity, playheadMs);
  const pending = !settled;

  if (activity.kind === 'message') {
    const input = formatReadableInput(firstNonEmpty(cell.inputDetail, cell.text));
    if (input === undefined) return null;
    return {
      recordId: activity.recordId,
      timeMs: activity.startMs,
      kind: 'message',
      pending: false,
      input,
    };
  }

  if (activity.kind === 'tool') {
    const input = toolArgumentsText(cell);
    const output = settled
      ? (clipBlock(cell.outputDetail) ?? clipBlock(cell.rawOutputDetail) ?? clipBlock(cell.result))
      : undefined;
    if (input === undefined && output === undefined && !pending) return null;
    return {
      recordId: activity.recordId,
      timeMs: activity.startMs,
      kind: 'tool',
      ...(activity.toolName === undefined ? {} : { toolName: activity.toolName }),
      pending,
      ...(input === undefined ? {} : { input }),
      ...(output === undefined ? {} : { output }),
    };
  }

  // Model thinking / assistant reply step.
  const thinking = clipBlock(cell.thinkingDetail);
  const output = settled ? settledModelOutputOf(cell) : undefined;
  if (thinking === undefined && output === undefined && !pending) return null;
  return {
    recordId: activity.recordId,
    timeMs: activity.startMs,
    kind: activity.kind,
    pending,
    ...(thinking === undefined ? {} : { thinking }),
    ...(output === undefined ? {} : { output }),
  };
}

/**
 * A short single-line excerpt of the model reasoning, reply or tool call behind `recordId`, or `null`.
 * When `settled` is `false`, an unfinished model message exposes only `thinkingDetail` so its final
 * reply is not leaked ahead of the playhead.
 */
export function replayDetailText(
  snapshot: TrajectorySnapshot | undefined,
  recordId: string,
  settled = true,
): string | null {
  if (snapshot === undefined) return null;
  const cell = cellIndexOf(snapshot).get(recordId);
  if (cell === undefined) return null;
  const text = cell.kind === 'message'
    ? (settled ? firstNonEmpty(cell.thinkingDetail, cell.outputDetail, cell.text, cell.result) : firstNonEmpty(cell.thinkingDetail))
    : (settled ? firstNonEmpty(cell.text, cell.result) : firstNonEmpty(cell.text));
  const excerpt = clipSingleLine(text ?? '');
  return excerpt.length === 0 ? null : excerpt;
}

export interface ReplayInteractionDetail {
  /** Short message summary / subject when supplied by `send_message` or `verify_task`. */
  summary?: string;
  /** Main message content or review feedback body, clipped for readability. */
  body?: string;
  /** Tool execution output once settled (withheld while pending). */
  result?: string;
}

/**
 * Opt-in read-only extractor for an individual interaction's formatted message or review content.
 *
 * Only invoked when the user explicitly opens/expands an item in the Edge Conversation Thread;
 * never called during timeline or frame construction (D-05 privacy boundary).
 */
export function replayInteractionDetail(
  snapshot: TrajectorySnapshot | undefined,
  recordId: string | undefined,
  settled = true,
): ReplayInteractionDetail | null {
  if (snapshot === undefined || recordId === undefined) return null;
  const cell = cellIndexOf(snapshot).get(recordId);
  if (cell === undefined) return null;

  const rawArgs = firstNonEmpty(cell.inputDetail, (() => {
    const sep = cell.text.indexOf(' \u00b7 ');
    return sep >= 0 ? cell.text.slice(sep + 3).trim() : undefined;
  })());
  const result = settled ? clipBlock(firstNonEmpty(cell.outputDetail, cell.rawOutputDetail, cell.result), 320) : undefined;
  let summary: string | undefined;
  let body: string | undefined;
  let parsedAsJsonObject = false;

  if (rawArgs !== undefined) {
    try {
      const parsed: unknown = JSON.parse(rawArgs);
      if (parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)) {
        parsedAsJsonObject = true;
        const obj = parsed as Record<string, unknown>;
        const readStr = (...keys: string[]): string | undefined => {
          for (const k of keys) {
            const v = obj[k];
            if (typeof v === 'string' && v.trim().length > 0) return v.trim();
          }
          return undefined;
        };
        summary = clipBlock(readStr('summary', 'subject', 'title'), 180);
        body = clipBlock(readStr('content', 'message', 'feedback', 'body', 'reason', 'text'), REPLAY_IO_LIMIT);
      }
    } catch {
      // Fall back to clipped raw arguments when payload was truncated.
      body = clipBlock(rawArgs, REPLAY_IO_LIMIT);
    }
  }
  // Never fall back to bare tool name (`cell.text` without ` · ` args), and let `result` shine when JSON only had routing keys.
  if (summary === undefined && body === undefined && result === undefined && rawArgs !== undefined && !parsedAsJsonObject) {
    body = clipBlock(rawArgs, REPLAY_IO_LIMIT);
  }
  if (summary === undefined && body === undefined && result === undefined) return null;
  return {
    ...(summary === undefined ? {} : { summary }),
    ...(body === undefined ? {} : { body }),
    ...(result === undefined ? {} : { result }),
  };
}

/**
 * Look up a member's read-only input, thinking, and output as of `playheadMs`.
 *
 * Only inspects activities started at or before `playheadMs`, and withholds outputs of
 * still-running steps until `playheadMs` reaches their end time. When a step is focused
 * explicitly or currently pending, unrelated historical outputs are never paired onto it.
 */
export function replayMemberIO(
  snapshot: TrajectorySnapshot | undefined,
  lane: ReplayLane | undefined,
  playheadMs: number,
  focusedRecordId?: string | null,
): ReplayMemberIO {
  if (snapshot === undefined || lane === undefined || lane.activities.length === 0) {
    return { latestInput: null, latestStep: null, latestOutput: null, lastSettledOutput: null };
  }

  const index = cellIndexOf(snapshot);
  let latestInput: ReplayIOEntry | null = null;
  let latestStep: ReplayIOEntry | null = null;
  let latestOutput: ReplayIOEntry | null = null;
  let focusedStep: ReplayIOEntry | null = null;

  for (const activity of lane.activities) {
    if (activity.startMs > playheadMs) break;
    const entry = entryForActivity(index, activity, playheadMs);
    if (entry === null) continue;

    if (focusedRecordId !== undefined && focusedRecordId !== null && activity.recordId === focusedRecordId) {
      focusedStep = entry;
    }

    if (activity.kind === 'message' && entry.input !== undefined) {
      latestInput = entry;
    } else {
      latestStep = entry;
      if (entry.output !== undefined) {
        latestOutput = entry;
      }
    }
  }

  const chosenStep = focusedStep ?? latestStep;
  // Never pair a prior step's historical output onto a currently-running step or an explicitly focused step.
  let chosenOutput: ReplayIOEntry | null;
  if (focusedStep !== null) {
    chosenOutput = focusedStep.output !== undefined ? focusedStep : null;
  } else if (chosenStep?.pending === true) {
    chosenOutput = null;
  } else {
    chosenOutput = latestOutput;
  }

  return {
    latestInput,
    latestStep: chosenStep,
    latestOutput: chosenOutput,
    lastSettledOutput: focusedStep !== null ? chosenOutput : latestOutput,
  };
}
