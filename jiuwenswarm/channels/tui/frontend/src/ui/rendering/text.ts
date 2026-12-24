import {
  Markdown,
  truncateToWidth,
  visibleWidth,
  wrapTextWithAnsi,
  type DefaultTextStyle,
} from "@mariozechner/pi-tui";
import { getCurrentAccentColor, getCurrentThemeName, markdownTheme } from "../theme.js";

export function emptyLine(width: number): string {
  return " ".repeat(Math.max(0, width));
}

// Result cache: line content + width stay stable across animation frames,
// so a hit skips both truncateToWidth and visibleWidth per line.
const PAD_CACHE_SIZE = 8192;
const padCache = new Map<string, string>();

export function padToWidth(value: string, width: number): string {
  if (value.length > 1024) {
    const clipped = truncateToWidth(value, width, "");
    const padding = Math.max(0, width - visibleWidth(clipped));
    return clipped + " ".repeat(padding);
  }
  const key = `${width}\u0001${value}`;
  const cached = padCache.get(key);
  if (cached !== undefined) {
    // LRU refresh
    padCache.delete(key);
    padCache.set(key, cached);
    return cached;
  }
  const clipped = truncateToWidth(value, width, "");
  const padding = Math.max(0, width - visibleWidth(clipped));
  const result = clipped + " ".repeat(padding);
  if (padCache.size >= PAD_CACHE_SIZE) {
    padCache.delete(padCache.keys().next().value!);
  }
  padCache.set(key, result);
  return result;
}

export function summarize(value: unknown, max = 88): string {
  const raw = typeof value === "string" ? value : JSON.stringify(value);
  if (!raw) return "";
  return raw.length > max ? `${raw.slice(0, max - 3)}...` : raw;
}

export function prefixedLines(
  lines: string[],
  width: number,
  prefix: string,
  prefixFn: (value: string) => string,
  continuationPrefix?: string,
): string[] {
  const activeContinuationPrefix =
    continuationPrefix === undefined ? " ".repeat(prefix.length) : continuationPrefix;
  const bodyWidth = Math.max(1, width - Math.max(prefix.length, activeContinuationPrefix.length));
  return lines.map(
    (line, index) =>
      prefixFn(index === 0 ? prefix : activeContinuationPrefix) + padToWidth(line, bodyWidth),
  );
}

export function renderWrappedText(
  width: number,
  text: string,
  colorFn?: (value: string) => string,
): string[] {
  const lines = wrapTextWithAnsi(text || "", Math.max(1, width));
  return (lines.length > 0 ? lines : [""]).map((line) =>
    colorFn ? colorFn(padToWidth(line, width)) : padToWidth(line, width),
  );
}

// Reuse a single Markdown instance: Markdown.render has an internal cache
// keyed by (text, width), but constructing a new instance each call defeats it.
// Key must cover every rendering input: padding, style (color functions are
// closures so JSON.stringify drops them — use a WeakMap id instead), theme
// (Markdown instance caches already-colored lines) and text. Very long texts
// bypass the cache to bound memory per instance, mirroring padToWidth.
const markdownCache = new Map<string, Markdown>();

// Stable id per style function reference. Callers pass fresh style object
// literals each call, but the functions inside (palette.text.*) are module-level
// stable references, so keying on the function identity distinguishes styles.
const styleFnIds = new WeakMap<object, number>();
let nextStyleFnId = 0;

function styleKeyPart(style?: DefaultTextStyle): string {
  if (style === undefined) return "";
  const colorId = style.color === undefined ? "-" : getStyleFnId(style.color);
  const bgColorId = style.bgColor === undefined ? "-" : getStyleFnId(style.bgColor);
  const flags = `${style.bold ? 1 : 0}${style.italic ? 1 : 0}${style.strikethrough ? 1 : 0}${style.underline ? 1 : 0}`;
  return `${colorId}:${bgColorId}:${flags}`;
}

function getStyleFnId(fn: (text: string) => string): number {
  let id = styleFnIds.get(fn);
  if (id === undefined) {
    id = nextStyleFnId++;
    styleFnIds.set(fn, id);
  }
  return id;
}

const MARKDOWN_CACHE_MAX_TEXT = 4096;

function getMarkdown(text: string, paddingX: number, paddingY: number, style?: DefaultTextStyle): Markdown {
  if (text.length > MARKDOWN_CACHE_MAX_TEXT) {
    return style === undefined
      ? new Markdown(text, paddingX, paddingY, markdownTheme)
      : new Markdown(text, paddingX, paddingY, markdownTheme, style);
  }
  const themeKey = `${getCurrentThemeName()}@${getCurrentAccentColor()}`;
  const key = `${paddingX}\u0001${paddingY}\u0001${styleKeyPart(style)}\u0001${themeKey}\u0001${text}`;
  const cached = markdownCache.get(key);
  if (cached !== undefined) {
    // LRU refresh: without this the map evicts in insertion order, so a hot
    // entry that was inserted early gets dropped by later one-off texts.
    markdownCache.delete(key);
    markdownCache.set(key, cached);
    return cached;
  }
  const created = style === undefined
    ? new Markdown(text, paddingX, paddingY, markdownTheme)
    : new Markdown(text, paddingX, paddingY, markdownTheme, style);
  if (markdownCache.size >= 256) {
    markdownCache.delete(markdownCache.keys().next().value!);
  }
  markdownCache.set(key, created);
  return created;
}

export function renderMarkdownLines(
  width: number,
  text: string,
  paddingX = 0,
  paddingY = 0,
): string[] {
  const processedText = preprocessTaskList(text);
  const markdown = getMarkdown(processedText, paddingX, paddingY);
  const lines = markdown.render(width);
  const filtered = filterCodeBlockBorders(lines);
  return filtered.length > 0 ? filtered : [emptyLine(width)];
}

function preprocessTaskList(text: string): string {
  return text
    .replace(/^[-*]\s+\[x\]\s+/gm, (match) => match.replace("[x]", "☑").replace("[X]", "☑"))
    .replace(/^[-*]\s+\[\s\]\s+/gm, (match) => match.replace("[ ]", "☐"));
}

export function renderStyledMarkdownLines(
  width: number,
  text: string,
  style: DefaultTextStyle,
  paddingX = 0,
  paddingY = 0,
): string[] {
  const processedText = preprocessTaskList(text);
  const markdown = getMarkdown(processedText, paddingX, paddingY, style);
  const lines = markdown.render(width);
  const filtered = filterCodeBlockBorders(lines);
  return filtered.length > 0 ? filtered : [emptyLine(width)];
}

function filterCodeBlockBorders(lines: string[]): string[] {
  const result: string[] = [];
  for (const line of lines) {
    const stripped = line.replace(/\x1b\[[0-9;]*m/g, "");
    const trimmed = stripped.trim();
    if (trimmed === "```") continue;
    const langMatch = trimmed.match(/^```(\w+)\s*$/);
    if (langMatch) {
      result.push(langMatch[1]);
      continue;
    }
    result.push(line);
  }
  return result;
}

export function renderIndentedBlock(
  width: number,
  text: string,
  colorFn?: (value: string) => string,
  prefix = "  ",
): string[] {
  return renderWrappedText(width, `${prefix}${text}`, colorFn);
}
