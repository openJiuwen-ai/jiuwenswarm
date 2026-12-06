import type { HistoryItem, DiffMeta } from "../types.js";

function now(): string {
  return new Date().toISOString();
}

export function makeItem(
  sessionId: string,
  kind: HistoryItem["kind"],
  content: string,
  icon?: string,
  meta?: Extract<HistoryItem, { kind: "info" }>["meta"],
): HistoryItem {
  const id = `${kind}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
  if (kind === "info") return { kind, id, sessionId, content, icon, meta, at: now() };
  if (kind === "error") return { kind, id, sessionId, content, at: now() };
  if (kind === "command_echo") return { kind, id, sessionId, content, at: now() };
  return { kind: "system", id, sessionId, content, at: now() };
}

export function addInfo(
  sessionId: string,
  content: string,
  icon?: string,
  meta?: Extract<HistoryItem, { kind: "info" }>["meta"],
): HistoryItem {
  return makeItem(sessionId, "info", content, icon, meta);
}

export function addError(sessionId: string, content: string): HistoryItem {
  return makeItem(sessionId, "error", content);
}

export function addCommandEcho(sessionId: string, content: string): HistoryItem {
  return makeItem(sessionId, "command_echo", content);
}

export function addDiff(
  sessionId: string,
  content: string,
  meta: DiffMeta,
): HistoryItem {
  const id = `diff-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
  return { kind: "diff", id, sessionId, content, meta, at: now() };
}

export function parseArgs(raw: string): string[] {
  return raw.trim().split(/\s+/).filter(Boolean);
}

/**
 * Parse `key=value` arguments while honoring double-quoted values.
 *
 * Only assignments outside quotes are treated as arguments: text such as
 * `status=done` inside description="…" stays part of the value instead of
 * being extracted as another parameter. Backslashes are kept literally, so
 * description="C:\logs\" keeps the trailing backslash.
 */
export function parseKeyValueArgs(raw: string): Record<string, string> {
  const result: Record<string, string> = {};
  let i = 0;

  while (i < raw.length) {
    while (i < raw.length && /\s/.test(raw[i])) i++;
    if (i >= raw.length) break;

    const keyStart = i;
    while (i < raw.length && /\w/.test(raw[i])) i++;
    const key = raw.slice(keyStart, i);

    if (!key || raw[i] !== "=") {
      // Not an assignment: skip the whole token, quoted spans included.
      i = skipToken(raw, keyStart);
      continue;
    }
    i++;

    if (raw[i] === '"') {
      const quoted = readQuoted(raw, i);
      if (quoted) {
        // A quoted value always wins, matching the previous
        // quoted-before-unquoted parsing order.
        result[key] = quoted.value;
        i = quoted.end;
        continue;
      }
      // Unterminated quote: drop the opening quote and take the rest of the
      // token, so trailing arguments are not swallowed and no stray quote
      // character is written into the value.
      const tail = readUnquoted(raw, i + 1);
      i += 1 + tail.length;
      if (!(key in result)) result[key] = tail;
      continue;
    }

    const value = readUnquoted(raw, i);
    i += value.length;
    if (!(key in result)) result[key] = value;
  }

  return result;
}

function readQuoted(raw: string, start: number): { value: string; end: number } | null {
  const close = raw.indexOf('"', start + 1);
  if (close === -1) return null;
  return { value: raw.slice(start + 1, close), end: close + 1 };
}

function readUnquoted(raw: string, start: number): string {
  let end = start;
  while (end < raw.length && !/\s/.test(raw[end])) end++;
  return raw.slice(start, end);
}

function skipToken(raw: string, start: number): number {
  let i = start;
  while (i < raw.length && !/\s/.test(raw[i])) {
    if (raw[i] === '"') {
      const quoted = readQuoted(raw, i);
      if (quoted) {
        i = quoted.end;
        continue;
      }
    }
    i++;
  }
  return i;
}

export function formatValue(value: unknown): string {
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function flattenArrayPayload(payload: unknown): unknown[] {
  if (Array.isArray(payload)) return payload;
  if (payload && typeof payload === "object") {
    const obj = payload as Record<string, unknown>;
    for (const key of ["items", "sessions", "skills", "data"]) {
      if (Array.isArray(obj[key])) return obj[key] as unknown[];
    }
  }
  return [];
}

export function extractObject(payload: unknown): Record<string, unknown> | null {
  return payload && typeof payload === "object" && !Array.isArray(payload)
    ? (payload as Record<string, unknown>)
    : null;
}
