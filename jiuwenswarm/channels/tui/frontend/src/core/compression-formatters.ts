import type {
  ActiveContextCompression,
  ActiveContextCompressionStage,
} from "./types.js";

function readNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

const VALID_TUI_STAGES = new Set<ActiveContextCompressionStage>([
  "preparing",
  "offloading",
  "summarizing",
  "committing",
]);

export function parseTuiCompressionProgress(
  raw: unknown,
  processor?: string,
): {
  stage: ActiveContextCompressionStage;
  percent: number;
  generatedChars?: number;
  expectedChars?: number;
} {
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    const rec = raw as Record<string, unknown>;
    const rawStage = typeof rec.stage === "string" ? rec.stage.trim().toLowerCase() : "";
    const stage: ActiveContextCompressionStage = VALID_TUI_STAGES.has(
      rawStage as ActiveContextCompressionStage,
    )
      ? (rawStage as ActiveContextCompressionStage)
      : processor === "MessageSummaryOffloader"
        ? "offloading"
        : "summarizing";
    const rawPercent = readNumber(rec.percent);
    const percent =
      rawPercent !== null
        ? Math.max(0, Math.min(98, Math.round(rawPercent)))
        : stage === "preparing"
          ? 5
          : stage === "offloading"
            ? 12
            : stage === "committing"
              ? 96
              : 15;
    const generatedChars = readNumber(rec.generated_chars ?? rec.generatedChars);
    const expectedChars = readNumber(rec.expected_chars ?? rec.expectedChars);
    return {
      stage,
      percent,
      ...(generatedChars !== null && generatedChars >= 0
        ? { generatedChars: Math.round(generatedChars) }
        : {}),
      ...(expectedChars !== null && expectedChars > 0
        ? { expectedChars: Math.round(expectedChars) }
        : {}),
    };
  }
  const fallbackStage: ActiveContextCompressionStage =
    processor === "MessageSummaryOffloader" ? "offloading" : "summarizing";
  return {
    stage: fallbackStage,
    percent: fallbackStage === "offloading" ? 12 : 15,
  };
}

export function formatTuiCompressionProgressBar(
  active: ActiveContextCompression,
  nowMs = Date.now(),
  barWidth = 10,
): string {
  const clampedPercent = Math.max(0, Math.min(100, Math.round(active.percent)));
  const safeBarWidth = Math.max(4, Math.round(barWidth));
  const filled = Math.round((clampedPercent / 100) * safeBarWidth);
  const bar = `${"█".repeat(filled)}${"░".repeat(Math.max(0, safeBarWidth - filled))}`;
  const elapsedSeconds = Math.max(0, Math.floor((nowMs - active.startedAt) / 1000));
  const minutes = Math.floor(elapsedSeconds / 60);
  const seconds = elapsedSeconds % 60;
  const elapsed = minutes > 0 ? `${minutes}m ${seconds}s` : `${seconds}s`;
  const parts = [`[${bar}] ${clampedPercent}%`, active.stage, elapsed];
  return `Compressing ${parts.join(" · ")}`;
}

function formatNumber(value: unknown): string {
  const n = readNumber(value);
  return n == null ? "-" : Math.round(n).toLocaleString("en-US");
}

function formatPercent(value: unknown): string {
  const n = readNumber(value);
  return n == null ? "-" : `${Math.round(n)}%`;
}

export function formatCompressionUsage(usage: Record<string, unknown>): string {
  const parts = [
    `input ${formatNumber(usage.input_tokens)}`,
    `output ${formatNumber(usage.output_tokens)}`,
    `total ${formatNumber(usage.total_tokens)}`,
    `calls ${formatNumber(usage.calls)}`,
  ].filter((part) => !part.endsWith("-"));
  return parts.length ? parts.join(" | ") : "-";
}

const COMPRESSION_STARTED_LABELS: Record<string, string> = {
  DialogueCompressor: "Compressing past-round messages",
  CurrentRoundCompressor: "Compressing current round",
  RoundLevelCompressor: "Full compression",
};

export function formatCompressionStartedLine(
  processor: string,
  phase: string,
  before: Record<string, unknown>,
): string {
  const tokens = formatNumber(before.tokens);
  const messages = formatNumber(before.messages);
  const context = formatPercent(before.context_percent);
  const details = [
    processor || "unknown",
    phase || "unknown",
    tokens !== "-" ? `${tokens} tokens` : "",
    messages !== "-" ? `${messages} messages` : "",
    context !== "-" ? context : "",
  ].filter(Boolean);
  const label = COMPRESSION_STARTED_LABELS[processor] ?? "Context compression started";
  return `${label}${details.length ? ` (${details.join(" | ")})` : ""}`;
}
