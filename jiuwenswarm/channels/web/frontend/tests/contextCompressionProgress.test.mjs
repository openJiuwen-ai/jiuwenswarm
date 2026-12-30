import assert from 'node:assert/strict';
import test from 'node:test';

import {
  computeCompressionDisplayPercent,
  contextCompressionStageText,
  formatCompressionResultMetric,
  formatCompressionTokenCount,
  parseContextCompressionMetrics,
  parseContextCompressionProgress,
} from '../node_modules/.cache/context-compression-progress/contextCompression.mjs';

test('parseContextCompressionProgress parses snake_case and camelCase payloads', () => {
  const snake = parseContextCompressionProgress({
    stage: 'summarizing',
    step_index: 3,
    total_steps: 4,
    percent: 58.4,
    generated_chars: 1680,
    expected_chars: 3000,
    estimated: false,
    target_tokens: 182400,
    target_messages: 64,
  });
  assert.deepEqual(snake, {
    stage: 'summarizing',
    stepIndex: 3,
    totalSteps: 4,
    percent: 58,
    generatedChars: 1680,
    expectedChars: 3000,
    estimated: false,
    targetTokens: 182400,
    targetMessages: 64,
  });

  const camel = parseContextCompressionProgress({
    stage: 'committing',
    stepIndex: 4,
    totalSteps: 4,
    percent: 105,
    generatedChars: 3100,
    expectedChars: 3000,
    estimated: false,
  });
  assert.equal(camel?.stage, 'committing');
  assert.equal(camel?.percent, 100);
  assert.equal(camel?.generatedChars, 3100);

  assert.equal(parseContextCompressionProgress(null), undefined);
  assert.equal(parseContextCompressionProgress({ stage: 'summarizing' }), undefined);
});

test('parseContextCompressionMetrics and formatters render compact token reductions', () => {
  const metrics = parseContextCompressionMetrics({
    before: { tokens: 182400, messages: 64 },
    after: { tokens: 34100, messages: 12 },
    saved: { percent: 81.34 },
  });
  assert.deepEqual(metrics, {
    beforeTokens: 182400,
    afterTokens: 34100,
    savedPercent: 81.3,
  });
  assert.equal(formatCompressionTokenCount(850), '850');
  assert.equal(formatCompressionTokenCount(182400), '182.4k');
  assert.equal(formatCompressionTokenCount(1_250_000), '1.3M');
  assert.equal(
    formatCompressionResultMetric(metrics.beforeTokens, metrics.afterTokens, metrics.savedPercent),
    '182.4k → 34.1k (-81.3%)',
  );
  assert.equal(formatCompressionResultMetric(undefined, 1000, 50), null);
});

test('computeCompressionDisplayPercent advances monotonically with streamed chars and never exceeds cap while running', () => {
  const prep = computeCompressionDisplayPercent({
    status: 'running',
    progress: { stage: 'preparing', percent: 5, estimated: true },
  });
  assert.equal(prep, 5);

  const offload = computeCompressionDisplayPercent({
    status: 'running',
    progress: { stage: 'offloading', percent: 12, estimated: true },
    previousPercent: prep,
  });
  assert.equal(offload, 12);

  // Waiting on TTFT without streamed chars yet: gentle bounded creep.
  const waiting1 = computeCompressionDisplayPercent({
    status: 'running',
    progress: { stage: 'summarizing', percent: 15, generatedChars: 0, expectedChars: 3000, estimated: true },
    elapsedSeconds: 10,
    beforeTokens: 80_000,
    previousPercent: offload,
  });
  assert.ok(waiting1 >= 15 && waiting1 <= 35);

  // Real streamed chunks hand off monotonically without regressing.
  const stream1 = computeCompressionDisplayPercent({
    status: 'running',
    progress: { stage: 'summarizing', percent: 28, generatedChars: 500, expectedChars: 3000, estimated: false },
    elapsedSeconds: 12,
    previousPercent: waiting1,
  });
  assert.ok(stream1 >= waiting1);

  const stream2 = computeCompressionDisplayPercent({
    status: 'running',
    progress: { stage: 'summarizing', percent: 94, generatedChars: 4200, expectedChars: 3000, estimated: false },
    elapsedSeconds: 30,
    previousPercent: stream1,
  });
  assert.equal(stream2, 94);

  // Never regress even if an older or retry event reports lower percent.
  const retry = computeCompressionDisplayPercent({
    status: 'running',
    progress: { stage: 'summarizing', percent: 20, generatedChars: 200, expectedChars: 3000, estimated: false },
    elapsedSeconds: 32,
    previousPercent: stream2,
  });
  assert.equal(retry, 94);

  const committing = computeCompressionDisplayPercent({
    status: 'running',
    progress: { stage: 'committing', percent: 96, estimated: true },
    previousPercent: retry,
  });
  assert.equal(committing, 96);

  const done = computeCompressionDisplayPercent({
    status: 'completed',
    progress: { stage: 'completed', percent: 100, estimated: false },
    previousPercent: committing,
  });
  assert.equal(done, 100);
});

test('contextCompressionStageText resolves stage labels and falls back to processor copy', () => {
  const t = (key) => `i18n:${key}`;
  assert.equal(
    contextCompressionStageText(t, { stage: 'preparing' }),
    'i18n:chat.contextCompressionStage.preparing',
  );
  assert.equal(
    contextCompressionStageText(t, { stage: 'offloading', processor: 'MessageSummaryOffloader' }),
    'i18n:chat.contextCompressionStage.offloading',
  );
  assert.equal(
    contextCompressionStageText(t, { stage: 'committing' }),
    'i18n:chat.contextCompressionStage.committing',
  );
  assert.equal(
    contextCompressionStageText(t, { stage: 'summarizing', processor: 'RoundLevelCompressor' }),
    'i18n:chat.contextCompressionStarted.roundLevel',
  );
  assert.equal(
    contextCompressionStageText(t, { stage: 'summarizing', processor: 'UnknownCompressor' }),
    'i18n:chat.contextCompressionStage.summarizing',
  );
});
