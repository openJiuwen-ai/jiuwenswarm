// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import assert from 'node:assert/strict';
import test from 'node:test';

import {
  alignPrepSpansBeforeModel,
  deriveTrajectoryTimeline,
  panTrajectoryTimelineViewport,
  resolveTimelineMode,
  trajectoryAffinityLaneVisibility,
  trajectoryTimelineFocusIndexes,
  withSharedWallClockDomain,
  zoomTrajectoryTimelineViewport,
} from '../node_modules/.cache/trajectory-timeline/timeline.mjs';

function cell(index, kind, extra = {}) {
  return { index, kind, text: `${kind}-${index}`, timeSeconds: null, ...extra };
}

function turn(number, cells) {
  return { turn: number, groups: [{ cells }] };
}

function tokenTimeline(turns) {
  return deriveTrajectoryTimeline(turns, 'tokens');
}

test('provider dispatch and KVC lifecycle records use dedicated lanes', () => {
  const model = deriveTrajectoryTimeline([
    turn(1, [
      cell(0, 'user'),
      cell(1, 'message'),
      cell(2, 'tool'),
      cell(3, 'agent_hint', { agentHintManagement: false }),
    ]),
    turn(null, [
      cell(4, 'agent_hint', { agentHintManagement: true }),
    ]),
  ]);

  assert.deepEqual(model.spans.map(span => span.lane), [0, 1, 2, 3, 4]);
});

test('affinity lane visibility follows loaded historical records', () => {
  assert.deepEqual(
    trajectoryAffinityLaneVisibility([turn(1, [cell(0, 'message')])]),
    { providerDispatch: false, kvcLifecycle: false },
  );
  assert.deepEqual(
    trajectoryAffinityLaneVisibility([
      turn(1, [cell(0, 'agent_hint', { agentHintManagement: false })]),
    ]),
    { providerDispatch: true, kvcLifecycle: false },
  );
  assert.deepEqual(
    trajectoryAffinityLaneVisibility([
      turn(null, [cell(0, 'agent_hint', { agentHintManagement: true })]),
    ]),
    { providerDispatch: false, kvcLifecycle: true },
  );
});

test('a KVC-only history uses the next visible lane without a provider gap', () => {
  const model = deriveTrajectoryTimeline([
    turn(1, [cell(0, 'user'), cell(1, 'message'), cell(2, 'tool')]),
    turn(null, [cell(3, 'agent_hint', { agentHintManagement: true })]),
  ]);

  assert.deepEqual(model.spans.map(span => span.lane), [0, 1, 2, 3]);
});

test('token blocks lay input and output head to tail across the full spend', () => {
  const model = tokenTimeline([
    turn(1, [
      cell(0, 'user'),
      cell(1, 'message', { input: 1_000, cacheRead: 400, output: 200 }),
      cell(2, 'tool'),
      cell(3, 'message', { input: 2_000, cacheRead: 1_500, output: 100 }),
    ]),
  ]);

  assert.deepEqual(
    model.spans.map(span => [span.segment, span.lane, span.start, span.end]),
    [
      ['input', 0, 0, 600],
      ['output', 1, 600, 800],
      ['input', 0, 800, 1_300],
      ['output', 1, 1_300, 1_400],
    ],
  );
  assert.equal(model.start, 0);
  assert.equal(model.end, 1_400);
});

test('input blocks measure cache-missed input and keep cache writes billed', () => {
  const model = tokenTimeline([
    turn(1, [cell(0, 'message', { input: 900, cacheRead: 300, cacheWrite: 200, output: 50 })]),
  ]);

  const input = model.spans.find(span => span.segment === 'input');
  assert.equal(input.end - input.start, 600);
});

test('input blocks split on the share written into the cache', () => {
  const model = tokenTimeline([
    turn(1, [
      cell(0, 'message', { input: 900, cacheRead: 300, cacheWrite: 150, output: 10 }),
      cell(1, 'message', { input: 900, cacheRead: 300, output: 10 }),
      // Everything new went into the cache, so the provider reports no plain miss.
      cell(2, 'message', { input: 900, cacheRead: 300, cacheWrite: 600, output: 10 }),
    ]),
  ]);

  assert.deepEqual(
    model.spans.filter(span => span.segment === 'input').map(span => span.splitFraction),
    [0.25, undefined, 1],
  );
});

test('an input block covers the records its request consumed, not the request row', () => {
  const model = tokenTimeline([
    turn(1, [
      cell(0, 'system'),
      cell(1, 'user'),
      cell(2, 'message', { input: 500, output: 40 }),
      cell(3, 'tool'),
      cell(4, 'subtool'),
      cell(5, 'message', { input: 800, output: 60 }),
    ]),
  ]);

  const inputs = model.spans.filter(span => span.segment === 'input');
  assert.deepEqual(inputs.map(span => span.coveredIndexes), [[0, 1], [3, 4]]);
  assert.deepEqual(inputs.map(span => span.index), [2, 5]);
  const outputs = model.spans.filter(span => span.segment === 'output');
  assert.deepEqual(outputs.map(span => span.coveredIndexes), [[2], [5]]);
});

test('an input block without preceding records falls back to its own request', () => {
  const model = tokenTimeline([
    turn(1, [cell(0, 'message', { input: 400, output: 10 })]),
  ]);

  assert.deepEqual(model.spans[0].coveredIndexes, [0]);
});

test('requests without usage take no room and hand their records to the next request', () => {
  const model = tokenTimeline([
    turn(1, [
      cell(0, 'user'),
      cell(1, 'message'),
      cell(2, 'tool'),
      cell(3, 'message', { input: 300, output: 20 }),
    ]),
  ]);

  assert.equal(model.spans.length, 2);
  assert.deepEqual(model.spans[0].coveredIndexes, [2]);
});

test('request-only records and trailing tool results never own a block', () => {
  const model = tokenTimeline([
    turn(1, [
      cell(0, 'context', { requestOnly: true }),
      cell(1, 'message', { input: 100, output: 10 }),
      cell(2, 'tool'),
    ]),
  ]);

  assert.deepEqual(model.spans.map(span => span.coveredIndexes), [[1], [1]]);
  assert.equal(model.end, 110);
});

test('the token projection is empty without reported usage', () => {
  assert.equal(
    tokenTimeline([turn(1, [cell(0, 'user'), cell(1, 'message'), cell(2, 'tool')])]),
    null,
  );
});

test('output blocks split on the reasoning share, up to an all-reasoning block', () => {
  const model = tokenTimeline([
    turn(1, [
      cell(0, 'message', { input: 10, output: 400, think: 100 }),
      cell(1, 'message', { input: 10, output: 400, think: 0 }),
      cell(2, 'message', { input: 10, output: 400, think: 400 }),
    ]),
  ]);

  assert.deepEqual(
    model.spans.filter(span => span.segment === 'output').map(span => span.splitFraction),
    [0.25, undefined, 1],
  );
});

test('turn boundaries land on the cumulative spend where each turn opens', () => {
  const model = tokenTimeline([
    turn(1, [cell(0, 'message', { input: 500, output: 100 })]),
    turn(2, [cell(1, 'message', { input: 200, output: 50 })]),
    turn(3, [cell(2, 'user')]),
  ]);

  assert.deepEqual(model.turnBoundaries, [
    { turn: 1, start: 0, end: 600 },
    { turn: 2, start: 600, end: 850 },
  ]);
});

test('focusing an input block selects every record that request consumed', () => {
  const turns = [
    turn(1, [
      cell(0, 'user'),
      cell(1, 'message', { input: 500, output: 100 }),
      cell(2, 'tool'),
      cell(3, 'message', { input: 200, output: 50 }),
    ]),
  ];

  assert.deepEqual(
    [...trajectoryTimelineFocusIndexes(turns, { start: 10, end: 490 }, 'tokens')],
    [0],
  );
  assert.deepEqual(
    [...trajectoryTimelineFocusIndexes(turns, { start: 520, end: 580 }, 'tokens')],
    [1],
  );
  assert.deepEqual(
    [...trajectoryTimelineFocusIndexes(turns, { start: 610, end: 790 }, 'tokens')],
    [2],
  );
});

test('token cost wins over the recorded-duration and complete-time switches', () => {
  assert.equal(
    resolveTimelineMode({ tokenView: true, actualDuration: true, actualTime: true }),
    'tokens',
  );
  assert.equal(
    resolveTimelineMode({ tokenView: false, actualDuration: false, actualTime: false }),
    'sequence',
  );
  assert.equal(
    resolveTimelineMode({ tokenView: false, actualDuration: true, actualTime: false }),
    'duration',
  );
  assert.equal(
    resolveTimelineMode({ tokenView: false, actualDuration: true, actualTime: true }),
    'actual',
  );
  assert.equal(
    resolveTimelineMode({ tokenView: false, actualDuration: false, actualTime: true }),
    'time',
  );
});

test('complete-time projections keep the idle gap that duration projection compresses', () => {
  const turns = [turn(1, [
    cell(0, 'message', { startedAt: 0, timeSeconds: 1 }),
    cell(1, 'tool', { startedAt: 10_000, timeSeconds: 1 }),
  ])];
  const ranges = mode => deriveTrajectoryTimeline(turns, mode).spans
    .map(span => [span.start, span.end]);

  assert.deepEqual(ranges('duration'), [[0, 1_000], [1_000, 2_000]]);
  assert.deepEqual(ranges('actual'), [[0, 1_000], [10_000, 11_000]]);
  assert.deepEqual(ranges('time'), [[0, 0], [10_000, 10_000]]);
});

test('duration projection slides late context between on-time user and the model reply', () => {
  const requestRecordId = 'req-1';
  const turns = [turn(1, [
    cell(0, 'user', { startedAt: 1_000, timeSeconds: null, requestRecordId }),
    cell(1, 'message', { startedAt: 5_000, timeSeconds: 4, requestRecordId }),
    cell(2, 'context', { startedAt: 7_000, timeSeconds: null, requestRecordId }),
  ])];

  const model = deriveTrajectoryTimeline(turns, 'duration');
  const byKind = Object.fromEntries(model.spans.map(span => [span.kind, span]));
  assert.equal(byKind.user.start, 1_000);
  // Idle between user and message is removed, so the reply opens at 1_000.
  assert.equal(byKind.message.start, 1_000);
  assert.equal(byKind.message.end, 5_000);
  // With no open interval before the reply, late prep parks on the reply edge.
  assert.equal(byKind.context.start, 1_000);
  assert.equal(byKind.context.end, 1_000);
});

test('wall-clock projections keep late prep at its recorded time until display align', () => {
  const requestRecordId = 'req-1';
  const turns = [turn(1, [
    cell(0, 'user', { startedAt: 1_000, timeSeconds: null, requestRecordId }),
    cell(1, 'message', { startedAt: 5_000, timeSeconds: 4, requestRecordId }),
    cell(2, 'context', { startedAt: 7_000, timeSeconds: null, requestRecordId }),
  ])];

  const actual = deriveTrajectoryTimeline(turns, 'actual');
  assert.equal(actual.spans.find(span => span.kind === 'context').start, 7_000);

  const aligned = alignPrepSpansBeforeModel(actual, turns);
  const byKind = Object.fromEntries(aligned.spans.map(span => [span.kind, span]));
  assert.ok(byKind.context.start > byKind.user.start);
  assert.ok(byKind.context.start < byKind.message.start);
  assert.equal(byKind.context.end, byKind.context.start);
});

test('late prep without an earlier user parks at the model reply start', () => {
  const requestRecordId = 'req-2';
  const turns = [turn(1, [
    cell(0, 'message', { startedAt: 5_000, timeSeconds: 2, requestRecordId }),
    cell(1, 'context', { startedAt: 6_000, timeSeconds: null, requestRecordId }),
  ])];

  const aligned = alignPrepSpansBeforeModel(deriveTrajectoryTimeline(turns, 'actual'), turns);
  const context = aligned.spans.find(span => span.kind === 'context');
  assert.equal(context.start, 5_000);
  assert.equal(context.end, 5_000);
});

test('prep without a shared request keeps its recorded wall-clock time', () => {
  const turns = [turn(1, [
    cell(0, 'user', { startedAt: 1_000, timeSeconds: null, requestRecordId: 'req-a' }),
    cell(1, 'message', { startedAt: 2_000, timeSeconds: 1, requestRecordId: 'req-a' }),
    cell(2, 'context', { startedAt: 8_000, timeSeconds: null }),
  ])];

  const aligned = alignPrepSpansBeforeModel(deriveTrajectoryTimeline(turns, 'actual'), turns);
  const context = aligned.spans.find(span => span.kind === 'context');
  assert.equal(context.start, 8_000);
});

test('alignPrepSpansBeforeModel keeps segment, splitFraction, and coveredIndexes', () => {
  const turns = [turn(1, [
    cell(0, 'message', { startedAt: 0, timeSeconds: 1, requestRecordId: 'req-seg' }),
  ])];
  const model = deriveTrajectoryTimeline(turns, 'actual');
  const decorated = {
    ...model,
    spans: model.spans.map(span => ({
      ...span,
      segment: 'input',
      splitFraction: 0.25,
      coveredIndexes: [0, 1],
    })),
  };

  const aligned = alignPrepSpansBeforeModel(decorated, turns);
  assert.equal(aligned.spans[0].segment, 'input');
  assert.equal(aligned.spans[0].splitFraction, 0.25);
  assert.deepEqual(aligned.spans[0].coveredIndexes, [0, 1]);
  assert.equal('groupKey' in aligned.spans[0], false);
  assert.equal('behaviorOrder' in aligned.spans[0], false);
});

test('zoom keeps the pointed timeline time anchored and respects the minimum width', () => {
  const next = zoomTrajectoryTimelineViewport(
    { start: 0, end: 1_000 },
    null,
    0.75,
    -500,
    100,
  );

  assert.ok(next !== null);
  assert.ok(next.end - next.start >= 100);
  assert.ok(Math.abs(next.start + 0.75 * (next.end - next.start) - 750) < 0.000_001);
});

test('zooming back to the complete domain clears the viewport', () => {
  assert.equal(
    zoomTrajectoryTimelineViewport(
      { start: 0, end: 1_000 },
      { start: 250, end: 750 },
      0.5,
      10_000,
      100,
    ),
    null,
  );
});

test('withSharedWallClockDomain keeps span times and widens the domain', () => {
  const model = deriveTrajectoryTimeline([
    turn(1, [cell(0, 'message', { startedAt: 5_000, timeSeconds: 2 })]),
  ], 'actual');
  const shared = withSharedWallClockDomain(model, { start: 1_000, end: 20_000 });
  assert.equal(shared.start, 1_000);
  assert.equal(shared.end, 20_000);
  assert.equal(shared.spans[0].start, 5_000);
  assert.equal(shared.spans[0].end, 7_000);
  assert.equal(withSharedWallClockDomain(model, null), model);
  assert.equal(withSharedWallClockDomain(null, { start: 0, end: 1 }), null);
  const mapped = withSharedWallClockDomain(model, { start: 0, end: 2_000 }, time => time - 5_000);
  assert.equal(mapped.spans[0].start, 0);
  assert.equal(mapped.spans[0].end, 2_000);
  assert.equal(mapped.start, 0);
  assert.equal(mapped.end, 2_000);
});

test('horizontal scrolling pans a zoomed viewport and clamps both edges', () => {
  const fullRange = { start: 0, end: 1_000 };

  assert.deepEqual(
    panTrajectoryTimelineViewport(fullRange, { start: 200, end: 600 }, 0.25),
    { start: 300, end: 700 },
  );
  assert.deepEqual(
    panTrajectoryTimelineViewport(fullRange, { start: 200, end: 600 }, -10),
    { start: 0, end: 400 },
  );
  assert.deepEqual(
    panTrajectoryTimelineViewport(fullRange, { start: 200, end: 600 }, 10),
    { start: 600, end: 1_000 },
  );
  assert.equal(panTrajectoryTimelineViewport(fullRange, null, 0.25), null);
});
