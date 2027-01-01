import assert from "node:assert/strict";
import test from "node:test";

import { createCompactCommand } from "../dist/core/commands/builtins/compact.js";
import {
  formatTuiCompressionProgressBar,
  parseTuiCompressionProgress,
} from "../dist/core/compression-formatters.js";
import { handleIncomingFrame } from "../dist/core/event-handlers.js";

for (const [name, stats] of [
  ["no statistics", null],
  ["missing pre-compression count", { total_tokens: 300 }],
  ["missing post-compression count", { raw_total_tokens: 1000 }],
]) {
  test(`reports compaction success with ${name}`, async () => {
    const items = [];
    await createCompactCommand().action({
      sessionId: "test-session",
      mode: "agent",
      request: async () => ({ result: "compressed", stats }),
      addItem: (item) => items.push(item),
    });

    assert.deepEqual(items.map((item) => item.content), ["✓ Context compacted"]);
  });
}

test("formats TUI compression progress bar and parses streaming progress payload", () => {
  const parsed = parseTuiCompressionProgress(
    {
      stage: "summarizing",
      percent: 62,
      generated_chars: 1850,
      expected_chars: 3000,
    },
    "RoundLevelCompressor",
  );
  assert.equal(parsed.stage, "summarizing");
  assert.equal(parsed.percent, 62);
  assert.equal(parsed.generatedChars, 1850);

  const line = formatTuiCompressionProgressBar(
    {
      operationId: "op-1",
      stage: "summarizing",
      percent: 60,
      startedAt: 100_000,
    },
    112_000,
    10,
  );
  assert.equal(line, "Compressing [██████░░░░] 60% · summarizing · 12s");
});

test("streaming running compression updates active progress without duplicating transcript entries and clears on completion", () => {
  const entries = [];
  const activeStates = [];
  const delegate = {
    getSessionId: () => "sess-1",
    getEntries: () => entries,
    setEntries: (next) => {
      entries.splice(0, entries.length, ...next);
    },
    setActiveContextCompression: (active) => {
      activeStates.push(active);
    },
    setContextCompression: () => {},
  };

  handleIncomingFrame(delegate, {
    type: "event",
    event: "context.compression_state",
    payload: {
      event_type: "context.compression_state",
      session_id: "sess-1",
      operation_id: "op-tui-1",
      status: "started",
      phase: "get_context_window",
      processor: "RoundLevelCompressor",
      before: { messages: 40, tokens: 120000, context_percent: 82 },
      progress: { stage: "summarizing", percent: 15, generated_chars: 0, expected_chars: 3000 },
    },
  });
  const countAfterStarted = entries.length;
  assert.equal(activeStates.at(-1)?.percent, 15);

  handleIncomingFrame(delegate, {
    type: "event",
    event: "context.compression_state",
    payload: {
      event_type: "context.compression_state",
      session_id: "sess-1",
      operation_id: "op-tui-1",
      status: "running",
      phase: "get_context_window",
      processor: "RoundLevelCompressor",
      progress: { stage: "summarizing", percent: 68, generated_chars: 2100, expected_chars: 3000 },
    },
  });
  // Running tick updates status bar without spamming transcript entries.
  assert.equal(entries.length, countAfterStarted);
  assert.equal(activeStates.at(-1)?.percent, 68);
  assert.equal(activeStates.at(-1)?.generatedChars, 2100);

  handleIncomingFrame(delegate, {
    type: "event",
    event: "context.compression_state",
    payload: {
      event_type: "context.compression_state",
      session_id: "sess-1",
      operation_id: "op-tui-1",
      status: "completed",
      phase: "get_context_window",
      processor: "RoundLevelCompressor",
      before: { messages: 40, tokens: 120000, context_percent: 82 },
      after: { messages: 10, tokens: 24000, context_percent: 16 },
      saved: { messages: 30, tokens: 96000, percent: 80 },
      compact_summary: "Summary block",
    },
  });
  assert.equal(activeStates.at(-1), null);
});
