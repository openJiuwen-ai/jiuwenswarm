import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

import {
  advancePlayhead,
  INITIAL_REPLAY_CLOCK,
  normalizeReplaySpeed,
  pauseReplay,
  playReplay,
  REPLAY_SPEEDS,
  seekPlayhead,
  setReplaySkipIdle,
  setReplaySpeed,
  skippableIdleGaps,
} from '../node_modules/.cache/trajectory-replay/replayClock.mjs';
import {
  clampPlayhead,
  deriveReplayFrame,
  REPLAY_FEED_LIMIT,
} from '../node_modules/.cache/trajectory-replay/replayFrame.mjs';
import {
  REPLAY_DETAIL_LIMIT,
  REPLAY_IO_LIMIT,
  replayDetailText,
  replayMemberIO,
} from '../node_modules/.cache/trajectory-replay/replayDetail.mjs';
import {
  activityProgress,
  computeCollaborationWindow,
  deriveReplayMilestones,
  sampleConcurrencyCurve,
  stepMilestone,
  summarizeLaneTelemetry,
  summarizeReplayFrame,
} from '../node_modules/.cache/trajectory-replay/replayInsights.mjs';
import {
  buildReplayTimeline,
  hasReplayTiming,
  subjectMemberKey,
  unixNanoToMs,
} from '../node_modules/.cache/trajectory-replay/replayTimeline.mjs';
import { projectOtelTrajectory } from '../node_modules/.cache/trajectory-replay/projector/otel-trajectory-projector.mjs';

const BASE = 1_000_000;

function group(id, label, kind = 'team_member', records = []) {
  return {
    subject: { id, displayName: label, kind, parentId: null, sessionId: null },
    records,
    rawRecords: [],
    lifecycleByRecordId: new Map(),
    traceCount: records.length,
    firstObservedTimeUnixNano: null,
    label,
  };
}

function request(recordId, startOffset, endOffset, total) {
  return {
    recordId,
    group: 'g',
    number: 1,
    turn: 1,
    step: 1,
    startedAt: BASE + startOffset,
    completedAt: endOffset === null ? null : BASE + endOffset,
    status: endOffset === null ? 'running' : 'complete',
    ...(total === undefined ? {} : { usage: { total } }),
  };
}

function toolCell(index, startOffset, seconds, text, isError = false) {
  return {
    index,
    recordId: `tool-${index}`,
    kind: 'tool',
    text,
    timeSeconds: seconds,
    startedAt: BASE + startOffset,
    status: isError ? 'error' : 'complete',
    isError,
  };
}

function userCell(index, startOffset) {
  return {
    index,
    recordId: `user-${index}`,
    kind: 'user',
    text: 'secret prompt text',
    timeSeconds: null,
    startedAt: BASE + startOffset,
  };
}

function snapshot(requests, cells) {
  return { turns: [{ turn: 1, groups: [{ title: 'Step 1', cells }] }], requests };
}

function spanRecord(name, timeMs, attrs) {
  return {
    resourceSpans: [
      {
        scopeSpans: [
          {
            spans: [
              {
                traceId: 't',
                spanId: `s-${name}-${timeMs}`,
                name,
                startTimeUnixNano: `${BigInt(Math.round(timeMs)) * 1_000_000n}`,
                attributes: Object.entries(attrs).map(([key, value]) => ({ key, value: { stringValue: value } })),
              },
            ],
          },
        ],
      },
    ],
  };
}

/** Three members with known times; C starts after a long idle gap. */
function threeMembers() {
  const groups = [
    group('team:leader', 'Leader', 'team_leader'),
    group('team:member-b', 'Member B'),
    group('team:member-c', 'Member C'),
  ];
  const snapshots = new Map([
    [
      'team:leader',
      snapshot(
        [request('r-leader', 0, 2000, 100)],
        [userCell(1, 0), toolCell(2, 2000, 1, 'spawn_teammate \u00b7 { "secret": "argument" }')],
      ),
    ],
    [
      'team:member-b',
      snapshot([request('r-b', 3000, 5000, 50)], [toolCell(3, 5000, 0.5, 'bash \u00b7 { "command": "x" }', true)]),
    ],
    ['team:member-c', snapshot([request('r-c', 60_000, 62_000, 20)], [])],
  ]);
  return { groups, snapshots };
}

test('SRS-V-01 timeline carries each member interval and marks timeless events as instants', () => {
  const { groups, snapshots } = threeMembers();
  const timeline = buildReplayTimeline(groups, snapshots);
  assert.equal(timeline.hasTiming, true);
  assert.equal(timeline.originMs, BASE);
  assert.equal(timeline.totalMs, 62_000);
  assert.deepEqual(timeline.lanes.map(lane => lane.subjectId), ['team:leader', 'team:member-b', 'team:member-c']);

  const [leader, memberB, memberC] = timeline.lanes;
  assert.deepEqual(
    leader.activities.map(({ kind, startMs, endMs, instant }) => ({ kind, startMs, endMs, instant })),
    [
      { kind: 'thinking', startMs: 0, endMs: 2000, instant: false },
      { kind: 'message', startMs: 0, endMs: null, instant: true },
      { kind: 'tool', startMs: 2000, endMs: 3000, instant: false },
    ],
  );
  assert.equal(memberB.activities.find(activity => activity.kind === 'tool')?.status, 'error');
  assert.deepEqual(memberC.activities.map(activity => [activity.startMs, activity.endMs, activity.tokens]), [
    [60_000, 62_000, 20],
  ]);
  assert.deepEqual(timeline.busyRanges, [
    { startMs: 0, endMs: 5500 },
    { startMs: 60_000, endMs: 62_000 },
  ]);
});

test('SRS-V-01 read model keeps tool names but never prompt or argument text', () => {
  const { groups, snapshots } = threeMembers();
  const timeline = buildReplayTimeline(groups, snapshots);
  const serialized = JSON.stringify(timeline);
  assert.equal(timeline.lanes[0].activities.find(activity => activity.kind === 'tool')?.toolName, 'spawn_teammate');
  assert.ok(!serialized.includes('secret'));
  assert.ok(!serialized.includes('argument'));
});

test('SRS-V-01 build does not mutate its input and ignores untimed records', () => {
  const { groups, snapshots } = threeMembers();
  const before = JSON.stringify([...snapshots]);
  buildReplayTimeline(groups, snapshots);
  assert.equal(JSON.stringify([...snapshots]), before);

  const untimed = new Map([['team:leader', snapshot([{ ...request('r', 0, 1, 1), startedAt: undefined }], [])]]);
  const timeline = buildReplayTimeline([group('team:leader', 'Leader', 'team_leader')], untimed);
  assert.equal(timeline.hasTiming, false);
  assert.equal(timeline.totalMs, 0);
  assert.equal(timeline.lanes.length, 1);
  assert.deepEqual(deriveReplayFrame(timeline, 5).lanes.map(lane => lane.state), ['idle']);
});

test('SRS-V-01 Team lifecycle spans give lanes creation time and live task board transitions', () => {
  const events = [
    spanRecord('member.member-d.spawned', BASE + 1500, {
      'agentteam.event_type': 'member_spawned',
      'agentteam.member.name': 'member-d',
    }),
    spanRecord('task.task-1.created', BASE + 1000, {
      'agentteam.event_type': 'task_created',
      'agentteam.task.id': 'task-1',
    }),
    spanRecord('task.task-1.claimed', BASE + 3200, {
      'agentteam.event_type': 'task_claimed',
      'agentteam.task.id': 'task-1',
      'agentteam.task.assignee': 'member-b',
    }),
    spanRecord('task.task-1.completed', BASE + 5500, {
      'agentteam.event_type': 'task_completed',
      'agentteam.task.id': 'task-1',
    }),
  ];
  const { groups, snapshots } = threeMembers();
  const timeline = buildReplayTimeline(groups, snapshots, { eventRecords: events });
  const lane = timeline.lanes.find(candidate => candidate.label === 'member-d');
  assert.equal(lane.spawnedMs, 1500);
  assert.deepEqual(lane.activities, []);
  assert.equal(timeline.lanes.length, 4);
  assert.equal(buildReplayTimeline(groups, snapshots).lanes.length, 3);

  const before = deriveReplayFrame(timeline, 1000);
  assert.deepEqual(
    before.tasks.map(({ taskId, status, assignee }) => ({ taskId, status, assignee })),
    [{ taskId: 'task-1', status: 'created', assignee: undefined }],
  );
  const memberDBefore = before.lanes.find(candidate => candidate.label === 'member-d');
  assert.deepEqual([memberDBefore.spawned, memberDBefore.state, memberDBefore.justSpawned], [false, 'idle', false]);

  const atSpawn = deriveReplayFrame(timeline, 2000).lanes.find(candidate => candidate.label === 'member-d');
  assert.deepEqual([atSpawn.spawned, atSpawn.state, atSpawn.justSpawned, atSpawn.linkActive], [true, 'idle', true, true]);

  const claimed = deriveReplayFrame(timeline, 3500);
  assert.deepEqual(
    claimed.tasks.map(({ taskId, status, assignee, justChanged }) => ({ taskId, status, assignee, justChanged })),
    [{ taskId: 'task-1', status: 'claimed', assignee: 'member-b', justChanged: true }],
  );

  const completed = deriveReplayFrame(timeline, 10_000);
  assert.deepEqual(
    completed.tasks.map(({ taskId, status, assignee, justChanged }) => ({ taskId, status, assignee, justChanged })),
    [{ taskId: 'task-1', status: 'completed', assignee: 'member-b', justChanged: false }],
  );
});

test('SRS-V-01 64-bit nanosecond conversion and exact member key matching avoid precision/suffix bugs', () => {
  assert.equal(unixNanoToMs('1796013986502214300'), 1796013986502.2144);
  assert.equal(unixNanoToMs(undefined), null);
  assert.equal(subjectMemberKey('team-member:s:t:member-a'), 'member-a');
  assert.equal(subjectMemberKey('main'), 'main');

  // Spawn earlier than first activity clamps spawnedMs to 0 rather than negative.
  const earlySpawn = spanRecord('member.leader.spawned', BASE - 500, {
    'agentteam.event_type': 'member_spawned',
    'agentteam.member.name': 'leader',
  });
  const { groups, snapshots } = threeMembers();
  const timeline = buildReplayTimeline(groups, snapshots, { eventRecords: [earlySpawn] });
  assert.equal(timeline.lanes[0].spawnedMs, 0);
});

test('SRS-V-02 frame is idle before, active in the middle, and settled after the recording', () => {
  const { groups, snapshots } = threeMembers();
  const timeline = buildReplayTimeline(groups, snapshots);
  const states = frame => Object.fromEntries(frame.lanes.map(lane => [lane.subjectId, lane.state]));

  const midLeader = deriveReplayFrame(timeline, 1000);
  assert.deepEqual(states(midLeader), { 'team:leader': 'running', 'team:member-b': 'idle', 'team:member-c': 'idle' });
  assert.equal(midLeader.lanes[0].current?.kind, 'thinking');
  assert.equal(midLeader.tokensKnown, false);

  const midTool = deriveReplayFrame(timeline, 2500);
  assert.equal(midTool.lanes[0].current?.kind, 'tool');
  assert.equal(midTool.lanes[0].current?.toolName, 'spawn_teammate');
  assert.equal(midTool.totalTokens, 100);
  assert.equal(midTool.tokensKnown, true);

  const withB = deriveReplayFrame(timeline, 4000);
  assert.equal(withB.lanes[1].state, 'running');
  assert.equal(withB.activeLaneCount, 1);
  assert.equal(withB.lanes[1].current?.kind, 'thinking');

  const end = deriveReplayFrame(timeline, 62_000);
  assert.deepEqual(states(end), { 'team:leader': 'completed', 'team:member-b': 'error', 'team:member-c': 'completed' });
  assert.equal(end.totalTokens, 170);
  assert.equal(end.lanes.every(lane => lane.current === null), true);
});

test('SRS-V-02 regression: idle gaps between activities report idle, open-ended stays running, long overlap not missed', () => {
  // Member A works 0..2s, sits completely idle 2..40s, then works 40..42s.
  // Member B has an open-ended request (completedAt: null) starting at 10s.
  // Member C has a 0..20s thinking request with 12 instant user events nested inside it.
  const groups = [
    group('team:a', 'A'),
    group('team:b', 'B'),
    group('team:c', 'C'),
  ];
  const nestedInstants = Array.from({ length: 12 }, (_, idx) => userCell(idx + 1, 1000 + idx * 500));
  const snapshots = new Map([
    ['team:a', snapshot([request('a-1', 0, 2000, 10), request('a-2', 40_000, 42_000, 10)], [])],
    ['team:b', snapshot([request('b-open', 10_000, null)], [])],
    ['team:c', snapshot([request('c-long', 0, 20_000, 50)], nestedInstants)],
  ]);
  const timeline = buildReplayTimeline(groups, snapshots);

  // At t=15s: A is in an idle gap (must be 'idle', NOT 'running'); C must still find its 0..20s thinking activity despite 12 nested instants.
  const mid = deriveReplayFrame(timeline, 15_000);
  const laneA = mid.lanes.find(lane => lane.subjectId === 'team:a');
  const laneB = mid.lanes.find(lane => lane.subjectId === 'team:b');
  const laneC = mid.lanes.find(lane => lane.subjectId === 'team:c');
  assert.equal(laneA.state, 'idle');
  assert.equal(laneA.hasWorked, true);
  assert.equal(laneA.current, null);
  assert.equal(laneB.state, 'running');
  assert.equal(laneC.state, 'running');
  assert.equal(laneC.current?.recordId, 'c-long');
  assert.equal(mid.activeLaneCount, 2);

  // At t=totalMs (42s): A and C are completed, B (open-ended) must remain 'running', NOT 'completed'.
  const end = deriveReplayFrame(timeline, timeline.totalMs);
  assert.equal(end.lanes.find(lane => lane.subjectId === 'team:a').state, 'completed');
  assert.equal(end.lanes.find(lane => lane.subjectId === 'team:b').state, 'running');
  assert.equal(end.lanes.find(lane => lane.subjectId === 'team:c').state, 'completed');
});

test('SRS-V-02 an errored member stays in error for every later playhead (INV-3)', () => {
  const { groups, snapshots } = threeMembers();
  const timeline = buildReplayTimeline(groups, snapshots);
  const stateOfB = playhead => deriveReplayFrame(timeline, playhead).lanes[1].state;
  assert.notEqual(stateOfB(4999), 'error');
  for (const playhead of [5000, 5400, 5600, 30_000, 62_000]) assert.equal(stateOfB(playhead), 'error');
});

test('SRS-V-03 seeking forward then backward gives the same frame, and out-of-range heads clamp', () => {
  const { groups, snapshots } = threeMembers();
  const timeline = buildReplayTimeline(groups, snapshots);
  const first = deriveReplayFrame(timeline, 4000);
  deriveReplayFrame(timeline, 62_000);
  const second = deriveReplayFrame(timeline, 4000);
  assert.deepEqual(second, first);

  assert.equal(deriveReplayFrame(timeline, -50).playheadMs, 0);
  assert.equal(deriveReplayFrame(timeline, 10_000_000).playheadMs, 62_000);
  assert.equal(deriveReplayFrame(timeline, Number.NaN).playheadMs, 0);
  assert.equal(clampPlayhead(Number.POSITIVE_INFINITY, 10), 10);
  assert.deepEqual(
    deriveReplayFrame({ totalMs: 0, originMs: 0, hasTiming: false, lanes: [], tasks: [], busyRanges: [] }, 5).lanes,
    [],
  );
});

test('SRS-V-03 the activity feed is bounded, newest first, and holds no content', () => {
  const requests = Array.from({ length: 30 }, (_, index) => request(`r-${index}`, index * 100, index * 100 + 50, 1));
  const timeline = buildReplayTimeline(
    [group('team:leader', 'Leader', 'team_leader')],
    new Map([['team:leader', snapshot(requests, [])]]),
  );
  const frame = deriveReplayFrame(timeline, 2950);
  assert.equal(frame.feed.length, REPLAY_FEED_LIMIT);
  assert.deepEqual(frame.feed.map(item => item.startMs), [...frame.feed.map(item => item.startMs)].sort((a, b) => b - a));
  assert.equal(frame.feed[0].recordId, 'r-29');
  assert.deepEqual(Object.keys(frame.feed[0]).sort(), ['endMs', 'kind', 'label', 'recordId', 'startMs', 'status', 'subjectId']);
});

test('SRS-V-04 advance moves the playhead by delta times speed for every preset', () => {
  const timeline = { totalMs: 62_000, busyRanges: [{ startMs: 0, endMs: 62_000 }] };
  for (const speed of REPLAY_SPEEDS) {
    const next = advancePlayhead({ ...INITIAL_REPLAY_CLOCK, playing: true, speed }, 1000, timeline);
    assert.equal(next.playheadMs, 1000 * speed);
    assert.equal(next.playing, true);
  }
  const paused = advancePlayhead({ ...INITIAL_REPLAY_CLOCK, speed: 5 }, 1000, timeline);
  assert.equal(paused.playheadMs, 0);
  const negative = advancePlayhead({ ...INITIAL_REPLAY_CLOCK, playing: true }, -300, timeline);
  assert.equal(negative.playheadMs, 0);
  assert.equal(normalizeReplaySpeed(3), 1);
  assert.equal(setReplaySpeed(INITIAL_REPLAY_CLOCK, 10).speed, 10);
});

test('SRS-V-04 skipping idle crosses a long gap and skippableIdleGaps reports it accurately', () => {
  const { groups, snapshots } = threeMembers();
  const timeline = buildReplayTimeline(groups, snapshots);
  assert.deepEqual(skippableIdleGaps(timeline), [{ startMs: 5500, endMs: 60_000 }]);

  const start = { ...INITIAL_REPLAY_CLOCK, playing: true, playheadMs: 5000 };
  const plain = advancePlayhead(start, 1000, timeline);
  assert.equal(plain.playheadMs, 6000);

  const skipped = advancePlayhead(setReplaySkipIdle(start, true), 1000, timeline);
  assert.equal(skipped.playheadMs, 60_500);

  const shortGap = { totalMs: 4000, busyRanges: [{ startMs: 0, endMs: 1000 }, { startMs: 3000, endMs: 4000 }] };
  assert.deepEqual(skippableIdleGaps(shortGap), []);
  const through = advancePlayhead(setReplaySkipIdle({ ...INITIAL_REPLAY_CLOCK, playing: true, playheadMs: 900 }, true), 1000, shortGap);
  assert.equal(through.playheadMs, 1900);
});

test('SRS-V-04 reaching the end pauses, and play restarts from zero at the end', () => {
  const timeline = { totalMs: 62_000, busyRanges: [{ startMs: 0, endMs: 62_000 }] };
  const ended = advancePlayhead({ ...INITIAL_REPLAY_CLOCK, playing: true, playheadMs: 61_500, speed: 2 }, 1000, timeline);
  assert.equal(ended.playheadMs, 62_000);
  assert.equal(ended.playing, false);
  const restarted = playReplay(ended, 62_000);
  assert.deepEqual([restarted.playheadMs, restarted.playing], [0, true]);
  assert.equal(pauseReplay(restarted).playing, false);
  assert.equal(playReplay(INITIAL_REPLAY_CLOCK, 0).playing, false);
});

test('SRS-V-04 seeking clamps and keeps play or pause state', () => {
  const playing = { ...INITIAL_REPLAY_CLOCK, playing: true };
  assert.deepEqual(seekPlayhead(playing, 9_999_999, 62_000), { ...playing, playheadMs: 62_000 });
  assert.deepEqual(seekPlayhead(INITIAL_REPLAY_CLOCK, -5, 62_000), INITIAL_REPLAY_CLOCK);
  assert.equal(seekPlayhead(playing, 12_345, 62_000).playing, true);
});

test('SRS-V-05 a projected fixture builds the same timeline however it was loaded', async () => {
  const records = JSON.parse(
    await readFile(new URL('../src/features/trajectory/fixtures/standard-records.json', import.meta.url), 'utf8'),
  );
  const projected = projectOtelTrajectory(records);
  const groups = [group('main', 'Main', 'main_agent', records)];
  const live = buildReplayTimeline(groups, new Map([['main', projected]]));
  const archived = buildReplayTimeline(
    [group('main', 'Main', 'main_agent', structuredClone(records))],
    new Map([['main', projectOtelTrajectory(structuredClone(records))]]),
  );
  assert.deepEqual(archived, live);
  assert.equal(live.hasTiming, true);
  assert.ok(live.totalMs > 0);
  const kinds = live.lanes[0].activities.map(activity => activity.kind);
  assert.ok(kinds.includes('thinking'));
  assert.ok(kinds.includes('tool'));
  assert.equal(deriveReplayFrame(live, live.totalMs).tokensKnown, true);
});

test('SRS-V-06 detail text is looked up only on request, clipped, and absent for unknown records', () => {
  const long = 'x'.repeat(REPLAY_DETAIL_LIMIT * 3);
  const snap = snapshot([], [
    { index: 1, recordId: 'm1', requestRecordId: 'req-1', kind: 'message', text: 'reply', thinkingDetail: `reasoning ${long}`, timeSeconds: 1, startedAt: BASE },
    toolCell(2, 10, 1, 'bash \u00b7 { "command": "ls" }'),
  ]);
  const thinking = replayDetailText(snap, 'req-1');
  assert.ok(thinking.startsWith('reasoning x'));
  assert.equal(thinking.length, REPLAY_DETAIL_LIMIT + 1);
  assert.ok(thinking.endsWith('\u2026'));
  assert.equal(replayDetailText(snap, 'tool-2'), 'bash \u00b7 { "command": "ls" }');
  assert.equal(replayDetailText(snap, 'missing'), null);
  assert.equal(replayDetailText(undefined, 'req-1'), null);
  const timeline = buildReplayTimeline([group('team:leader', 'Leader', 'team_leader')], new Map([['team:leader', snapshot([request('req-1', 0, 5, 1)], [])]]));
  assert.ok(!JSON.stringify(deriveReplayFrame(timeline, 2)).includes('reasoning'));

  // Member I/O lookup is strictly as-of playheadMs and never leaks future outputs.
  const ioSnap = snapshot(
    [request('req-io-1', 1000, 4000, 120)],
    [
      { index: 1, recordId: 'u-1', kind: 'user', text: 'Analyze async IO', inputDetail: 'Task: analyze async IO', startedAt: BASE + 500 },
      { index: 2, recordId: 'm-1', requestRecordId: 'req-io-1', kind: 'message', text: 'Final summary', thinkingDetail: 'Plan step A', outputDetail: 'Final summary body', startedAt: BASE + 1000 },
      { index: 3, recordId: 't-1', kind: 'tool', text: 'bash \u00b7 {"cmd":"ls"}', inputDetail: '{"cmd":"ls"}', outputDetail: 'file1.md\nfile2.md', timeSeconds: 2, startedAt: BASE + 5000 },
      { index: 4, recordId: 'u-2', kind: 'user', text: 'Future prompt', inputDetail: 'Future secret', startedAt: BASE + 9000 },
    ],
  );
  const ioTimeline = buildReplayTimeline([group('team:member-a', 'Member A')], new Map([['team:member-a', ioSnap]]));
  const ioLane = ioTimeline.lanes[0];

  // During req-io-1 (at t=2000ms relative to BASE+500 -> playhead=1500ms): input visible, thinking visible, output still pending!
  const midIO = replayMemberIO(ioSnap, ioLane, 1500);
  assert.equal(midIO.latestInput?.input, 'Task: analyze async IO');
  assert.equal(midIO.latestStep?.pending, true);
  assert.equal(midIO.latestStep?.thinking, 'Plan step A');
  assert.equal(midIO.latestStep?.output, undefined);
  assert.equal(midIO.latestOutput, null);

  // After req-io-1 settles and tool finishes (t=7000ms -> playhead=6500ms): tool input & output visible, future prompt hidden!
  const afterToolIO = replayMemberIO(ioSnap, ioLane, 6500);
  assert.equal(afterToolIO.latestInput?.input, 'Task: analyze async IO');
  assert.equal(afterToolIO.latestStep?.toolName, 'bash');
  assert.equal(afterToolIO.latestStep?.input, '{"cmd":"ls"}');
  assert.equal(afterToolIO.latestOutput?.output, 'file1.md\nfile2.md');
  assert.ok(REPLAY_IO_LIMIT >= 500);
});

test('insights derive milestones, step prev/next, concurrency curve, progress, and narrative', () => {
  const groups = [
    group('team:leader', 'Leader', 'team_leader'),
    group('team:member-a', 'Member A'),
    group('team:member-b', 'Member B'),
  ];
  const snapshots = new Map([
    ['team:leader', snapshot([request('r-l', 0, 10_000, 100)], [])],
    ['team:member-a', snapshot([request('r-a', 4000, 9000, 50)], [toolCell(1, 5000, 1, 'bash \u00b7 {}', true)])],
    ['team:member-b', snapshot([request('r-b', 4000, 8000, 50)], [])],
  ]);
  const events = [
    spanRecord('member.member-a.spawned', BASE + 3000, {
      'agentteam.event_type': 'member_spawned',
      'agentteam.member.name': 'member-a',
    }),
    spanRecord('task.t1.claimed', BASE + 4200, {
      'agentteam.event_type': 'task_claimed',
      'agentteam.task.id': 't1',
      'agentteam.task.assignee': 'member-a',
    }),
  ];
  const timeline = buildReplayTimeline(groups, snapshots, { eventRecords: events });

  const curve = sampleConcurrencyCurve(timeline, 11);
  assert.equal(curve.length, 11);
  // At t=5000ms (index 5), all 3 lanes are active concurrently.
  assert.equal(curve[5].activeCount, 3);
  assert.equal(curve[0].activeCount, 1);

  const milestones = deriveReplayMilestones(timeline);
  assert.ok(milestones.some(m => m.kind === 'spawn'));
  assert.ok(milestones.some(m => m.kind === 'task'));
  assert.ok(milestones.some(m => m.kind === 'error'));
  assert.ok(milestones.some(m => m.kind === 'parallel'));
  assert.equal(stepMilestone(milestones, 0, 'next'), milestones[0].timeMs);
  assert.equal(stepMilestone(milestones, 0, 'prev'), null);
  assert.ok(stepMilestone(milestones, 10_000, 'prev') !== null);

  const midFrame = deriveReplayFrame(timeline, 4500);
  const summary = summarizeReplayFrame(midFrame);
  assert.equal(summary.kind, 'parallel');
  assert.equal(summary.activeCount, 3);
  assert.equal(activityProgress(midFrame.lanes[0].current, 4500), 0.45);
  assert.equal(activityProgress(null, 4500), null);
  assert.equal(midFrame.tasks[0].lastChangeMs, 4200);

  const endFrame = deriveReplayFrame(timeline, 10_000);
  const telemetry = summarizeLaneTelemetry(timeline, endFrame, 'team:member-a');
  assert.ok(telemetry !== null);
  assert.equal(telemetry.thinkingCount, 1);
  assert.equal(telemetry.toolCount, 1);
  assert.equal(telemetry.errorCount, 1);
  assert.deepEqual(telemetry.recentTools, ['bash']);
  assert.equal(telemetry.activeDurationMs, 5000);
  assert.equal(telemetry.tokenShare, 0.25);
  assert.equal(telemetry.spawnedMs, 3000);
  assert.equal(summarizeLaneTelemetry(timeline, endFrame, 'missing'), null);

  const lateGroups = [
    group('team:leader', 'Leader', 'team_leader'),
    group('team:member-a', 'Member A'),
  ];
  const lateSnapshots = new Map([
    ['team:leader', snapshot([request('r-l', 0, 100_000, 100)], [])],
    ['team:member-a', snapshot([request('r-a', 80_000, 95_000, 50)], [])],
  ]);
  const lateTimeline = buildReplayTimeline(lateGroups, lateSnapshots);
  const collabWin = computeCollaborationWindow(lateTimeline);
  assert.equal(collabWin.isWorthFocusing, true);
  assert.equal(collabWin.startMs, 76_000);
  assert.equal(collabWin.endMs, 100_000);
  assert.equal(computeCollaborationWindow(timeline).isWorthFocusing, false);
});

test('R1 regressions: totalMs includes late task completion, I/O never leaks or mismatches pending steps, insights edge cases', () => {
  // 1. Late task_completed after last activity extends totalMs so completed task state is reachable.
  const groups = [group('team:leader', 'Leader', 'team_leader'), group('team:member-a', 'Member A')];
  const snapshots = new Map([
    ['team:leader', snapshot([request('r-l', 0, 5000, 50)], [])],
    ['team:member-a', snapshot(
      [request('r-a1', 1000, 3000, 20), request('r-a2', 4000, 8000, 20)],
      [
        { index: 1, recordId: 'm-1', requestRecordId: 'r-a1', kind: 'message', text: 'Reply 1', outputDetail: 'Reply 1 body', startedAt: BASE + 1000 },
        { index: 2, recordId: 'm-2', requestRecordId: 'r-a2', kind: 'message', text: 'Reply 2', outputDetail: 'Secret future reply', startedAt: BASE + 4000 },
        { index: 3, recordId: 't-run', kind: 'tool', text: 'bash \u00b7 {"cmd":"pwd"}', inputDetail: '{"cmd":"pwd"}', outputDetail: '/work', timeSeconds: 4, startedAt: BASE + 4500 },
      ],
    )],
  ]);
  const events = [
    spanRecord('task.t1.claimed', BASE + 1500, {
      'agentteam.event_type': 'task_claimed',
      'agentteam.task.id': 't1',
      'agentteam.task.assignee': 'member-a',
    }),
    spanRecord('task.t1.completed', BASE + 12_000, {
      'agentteam.event_type': 'task_completed',
      'agentteam.task.id': 't1',
      'agentteam.task.assignee': 'member-a',
    }),
  ];
  const tl = buildReplayTimeline(groups, snapshots, { eventRecords: events });
  assert.equal(tl.totalMs, 12_000);
  assert.equal(deriveReplayFrame(tl, tl.totalMs).tasks[0].status, 'completed');

  // 2. replayDetailText with settled=false withholds final reply when thinkingDetail is absent.
  const memberSnap = snapshots.get('team:member-a');
  assert.equal(replayDetailText(memberSnap, 'r-a2', false), null);
  assert.equal(replayDetailText(memberSnap, 'r-a2', true), 'Reply 2 body'.replace('Reply 2 body', 'Secret future reply'));

  // 3. replayMemberIO does not pair Step 1 output onto pending bash tool at t=6000ms.
  const memberLane = tl.lanes[1];
  const duringTool = replayMemberIO(memberSnap, memberLane, 6000);
  assert.equal(duringTool.latestStep?.toolName, 'bash');
  assert.equal(duringTool.latestStep?.pending, true);
  assert.equal(duringTool.latestOutput, null);

  // Explicit focus on unfinished step at its startMs also does not pull older output.
  const focusedPending = replayMemberIO(memberSnap, memberLane, 4500, 't-run');
  assert.equal(focusedPending.latestStep?.recordId, 't-run');
  assert.equal(focusedPending.latestOutput, null);

  // 4. summarizeReplayFrame does not report 'completed' mid-recording when playheadMs < totalMs.
  const midIdleFrame = deriveReplayFrame(tl, 9500);
  assert.equal(summarizeReplayFrame(midIdleFrame).kind, 'idle');
  assert.equal(summarizeReplayFrame(deriveReplayFrame(tl, 12_000)).kind, 'completed');

  // 5. stepMilestone('next') does not skip milestones within 250ms of playheadMs.
  const tightMilestones = [
    { id: 'm1', timeMs: 100, kind: 'spawn', subject: 'A' },
    { id: 'm2', timeMs: 220, kind: 'task', subject: 't1' },
  ];
  assert.equal(stepMilestone(tightMilestones, 0, 'next'), 100);
  assert.equal(stepMilestone(tightMilestones, 100, 'next'), 220);

  // 6. sampleConcurrencyCurve supports focused sub-window resampling.
  const subCurve = sampleConcurrencyCurve(tl, 5, { startMs: 4000, endMs: 8000 });
  assert.equal(subCurve.length, 5);
  assert.equal(subCurve[0].timeMs, 4000);
  assert.equal(subCurve[4].timeMs, 8000);
  assert.equal(subCurve[0].activeCount, 2);
});

test('R2 regressions: thinking-only step never duplicates as output, same-ms task sorting, synthetic failed turn error', () => {
  // 1. Thinking-only ReAct step (cell.text === cell.thinkingDetail, no outputDetail) and sentinel text
  //    must not appear as model output or overwrite a real earlier output.
  const snap = snapshot(
    [request('r-1', 0, 1000, 10), request('r-2', 2000, 3000, 10), request('r-3', 4000, 5000, 10)],
    [
      { index: 1, recordId: 'm-1', requestRecordId: 'r-1', kind: 'message', text: 'Real answer', outputDetail: 'Real answer', startedAt: BASE },
      { index: 2, recordId: 'm-2', requestRecordId: 'r-2', kind: 'message', text: 'Internal chain of thought', thinkingDetail: 'Internal chain of thought', startedAt: BASE + 2000 },
      { index: 3, recordId: 'm-3', requestRecordId: 'r-3', kind: 'message', text: 'No output content', startedAt: BASE + 4000 },
    ],
  );
  const tl = buildReplayTimeline([group('team:a', 'A')], new Map([['team:a', snap]]));
  const ioAt2 = replayMemberIO(snap, tl.lanes[0], 3500);
  assert.equal(ioAt2.latestStep?.thinking, 'Internal chain of thought');
  assert.equal(ioAt2.latestStep?.output, undefined);
  assert.equal(ioAt2.latestOutput?.output, 'Real answer');

  const ioAt3 = replayMemberIO(snap, tl.lanes[0], 5500);
  assert.equal(ioAt3.latestOutput?.output, 'Real answer');

  // 2. Out-of-order same-ms & pre-origin task events still follow created -> claimed -> completed.
  const events = [
    spanRecord('task.t1.completed', BASE - 100, { 'agentteam.event_type': 'task_completed', 'agentteam.task.id': 't1', 'agentteam.task.assignee': 'a' }),
    spanRecord('task.t1.claimed', BASE - 100, { 'agentteam.event_type': 'task_claimed', 'agentteam.task.id': 't1', 'agentteam.task.assignee': 'a' }),
    spanRecord('task.t1.created', BASE - 100, { 'agentteam.event_type': 'task_created', 'agentteam.task.id': 't1' }),
  ];
  const taskTl = buildReplayTimeline([group('team:a', 'A')], new Map([['team:a', snap]]), { eventRecords: events });
  assert.deepEqual(taskTl.tasks[0].transitions.map(t => t.status), ['created', 'claimed', 'completed']);
  assert.equal(deriveReplayFrame(taskTl, 0).tasks[0].status, 'completed');

  // 3. Synthetic failedTurnCells error message without a TrajectoryRequest still marks lane error.
  const failedSnap = snapshot([], [
    { index: 1, recordId: 'err-turn', kind: 'message', text: 'Rate limited', status: 'error', isError: true, result: 'HTTP 429', startedAt: BASE + 1000 },
  ]);
  const failedGroups = [group('team:cli', 'CLI Agent')];
  const failedMap = new Map([['team:cli', failedSnap]]);
  assert.equal(hasReplayTiming(failedGroups, failedMap), true);
  const failedTl = buildReplayTimeline(failedGroups, failedMap);
  assert.equal(failedTl.hasTiming, true);
  const failedFrame = deriveReplayFrame(failedTl, 0);
  assert.equal(failedFrame.lanes[0].state, 'error');
  assert.equal(failedFrame.lanes[0].current?.instant, true);
  assert.equal(replayDetailText(failedSnap, 'err-turn', true), 'Rate limited');
});

test('R3 regressions: empty-string fallbacks, O(log A) telemetry activeDuration mid-span, clock-skew spawnedMs', () => {
  // 1. Empty string outputDetail / inputDetail must not short-circuit fallback to result / text.
  const snap = snapshot(
    [request('r-1', 0, 4000, 30), request('r-2', 2000, 6000, 30)],
    [
      { index: 1, recordId: 'u-1', kind: 'user', text: 'Real prompt', inputDetail: '   ', startedAt: BASE },
      { index: 2, recordId: 't-1', kind: 'tool', text: 'bash \u00b7 {"cmd":"x"}', outputDetail: '', rawOutputDetail: '', result: 'TimeoutError: 30s', isError: true, timeSeconds: 1, startedAt: BASE + 1000 },
      { index: 3, recordId: 't-2', kind: 'tool', text: 'read_file \u00b7 {}', timeSeconds: 1, startedAt: BASE + 8000 },
    ],
  );
  const events = [
    // Simulate clock skew where spawnedMs is slightly after firstStartMs.
    spanRecord('member.skew.spawned', BASE + 500, { 'agentteam.event_type': 'member_spawned', 'agentteam.member.name': 'skew' }),
  ];
  const tl = buildReplayTimeline([group('team:skew', 'Skew')], new Map([['team:skew', snap]]), { eventRecords: events });

  const frameAt0 = deriveReplayFrame(tl, 0);
  assert.equal(frameAt0.lanes[0].spawned, true);

  const ioAt2500 = replayMemberIO(snap, tl.lanes[0], 2500);
  assert.equal(ioAt2500.latestInput?.input, 'Real prompt');
  assert.equal(ioAt2500.latestOutput?.output, 'TimeoutError: 30s');

  // 2. O(log A) telemetry: overlapping [0,4000] & [2000,6000] merge to [0,6000], disjoint [8000,9000].
  const midTel = summarizeLaneTelemetry(tl, deriveReplayFrame(tl, 5000), 'team:skew');
  assert.equal(midTel?.activeDurationMs, 5000);
  assert.deepEqual(midTel?.recentTools, ['bash']);

  const lateTel = summarizeLaneTelemetry(tl, deriveReplayFrame(tl, 8500), 'team:skew');
  assert.equal(lateTel?.activeDurationMs, 6500);
  assert.deepEqual(lateTel?.recentTools, ['read_file', 'bash']);
});

test('peer-to-peer interactions: DM, multicast, broadcast, task handoff, verify pass/reject, zero body leak', () => {
  const groups = [
    group('team:leader', '团队领导', 'team_leader'),
    group('team:arch', '架构师'),
    group('team:sec', '安全专家'),
    group('team:rev', '评审专家'),
  ];
  const snapshots = new Map([
    ['team:leader', snapshot(
      [request('rl', 0, 2000, 100)],
      [
        toolCell(1, 500, 0.5, 'create_task \u00b7 {"task_id":"t-design","assignee":"arch"}'),
        toolCell(2, 800, 0.5, 'create_task \u00b7 {"task_id":"t-audit","assignee":"sec","depends_on":["t-design"]}'),
      ],
    )],
    ['team:arch', snapshot(
      [request('ra', 2000, 6000, 80)],
      [
        toolCell(1, 2500, 0.5, 'send_message \u00b7 {"to":"安全专家","content":"TOP_SECRET_DM_BODY"}'),
        toolCell(2, 4000, 0.5, 'send_message \u00b7 {"targets":["sec","rev"],"content":"TOP_SECRET_MULTI"}'),
      ],
    )],
    ['team:sec', snapshot(
      [request('rs', 5000, 9000, 60)],
      [
        toolCell(1, 6500, 0.5, 'send_message \u00b7 {"to":"*","content":"TOP_SECRET_BROADCAST"}'),
      ],
    )],
    ['team:rev', snapshot(
      [request('rr', 9000, 15_000, 60)],
      [
        toolCell(1, 10_000, 0.5, 'verify_task \u00b7 {"task_id":"t-design","decision":"fail","feedback":"TOP_SECRET_FEEDBACK"}'),
        toolCell(2, 14_000, 0.5, 'verify_task \u00b7 {"task_id":"t-design","decision":"pass","feedback":"LGTM"}'),
      ],
    )],
  ]);
  const events = [
    spanRecord('task.t-design.completed', BASE + 5500, {
      'agentteam.event_type': 'task_completed',
      'agentteam.task.id': 't-design',
      'agentteam.task.assignee': 'arch',
    }),
  ];

  const tl = buildReplayTimeline(groups, snapshots, { eventRecords: events });
  assert.equal(tl.hasPeerInteractions, true);
  // Privacy invariant D-05: no message/feedback text may ever leak into timeline or frame.
  const serializedTl = JSON.stringify(tl);
  assert.ok(!serializedTl.includes('TOP_SECRET_'));

  // Expect: DM arch->sec (2500), multicast arch->sec & arch->rev (4000), handoff arch->sec (5500),
  // broadcast sec->leader/arch/rev (6500), review_reject rev->arch (10000), review_pass rev->arch (14000).
  const archToSecAt5600 = deriveReplayFrame(tl, 5600).interactions.find(
    e => e.fromSubjectId === 'team:arch' && e.toSubjectId === 'team:sec',
  );
  assert.equal(archToSecAt5600?.count, 3);
  assert.equal(archToSecAt5600?.latestKind, 'handoff');
  assert.equal(archToSecAt5600?.latestRecordId, undefined);
  assert.equal(archToSecAt5600?.hasDirectInteraction, true);
  assert.equal(archToSecAt5600?.active, true);

  // At t=10500ms, review_reject rev->arch is pulsing and drives narrative headline.
  const rejectFrame = deriveReplayFrame(tl, 10_500);
  assert.equal(rejectFrame.activeInteraction?.kind, 'review_reject');
  assert.equal(rejectFrame.activeInteraction?.fromSubjectId, 'team:rev');
  assert.equal(rejectFrame.activeInteraction?.toSubjectId, 'team:arch');
  const rejectNarrative = summarizeReplayFrame(rejectFrame);
  assert.equal(rejectNarrative.kind, 'interaction');
  assert.equal(rejectNarrative.interactionKind, 'review_reject');

  // At t=14500ms, review_pass supersedes review_reject on rev->arch edge.
  const passFrame = deriveReplayFrame(tl, 14_500);
  const revToArch = passFrame.interactions.find(
    e => e.fromSubjectId === 'team:rev' && e.toSubjectId === 'team:arch',
  );
  assert.equal(revToArch?.count, 2);
  assert.equal(revToArch?.latestKind, 'review_pass');

  // Milestones include peer interactions, review pass, and dedicated review_reject (not error).
  const ms = deriveReplayMilestones(tl);
  assert.ok(ms.some(m => m.kind === 'interaction'));
  assert.ok(ms.some(m => m.kind === 'review'));
  assert.ok(ms.some(m => m.kind === 'review_reject'));
  assert.ok(!ms.some(m => m.kind === 'error'));
});

test('Mesh R1 regressions: failed tools ignored, chronological task attribution, inline member, broadcast preserves direct edge & priority, ambiguous label rejected', () => {
  const groups = [
    group('main:root', '主代理', 'main_agent'),
    group('team:dev-fe', 'Dev · Frontend', 'team_member'),
    group('team:dev-be', 'Dev · Backend', 'team_member'),
  ];
  const toolCell = (idx, startOffsetMs, sec, text, extra = {}) => ({
    index: idx,
    recordId: `r1-tool-${idx}`,
    kind: 'tool',
    text,
    startedAt: BASE + startOffsetMs,
    timeSeconds: sec,
    ...extra,
  });

  // Note: dev-fe precedes dev-be in lanes, yet dev-be claims t-api LATER (t=5000 vs t=2000).
  const snapshots = new Map([
    ['main:root', snapshot(
      [request('m1', 0, 20_000, 100)],
      [
        // Scheduled create_task using inline member object + depends_on
        toolCell(1, 500, 0.2, 'create_task_scheduled \u00b7 {"tasks":[{"task_id":"t-spec","member":{"member_name":"dev-fe"}},{"task_id":"t-api","member":{"member_name":"dev-be"},"depends_on":["t-spec"]}]}'),
        // Ambiguous target "Dev" matches both "Dev · Frontend" and "Dev · Backend" -> must NOT resolve!
        toolCell(2, 1000, 0.2, 'send_message \u00b7 {"to":"Dev","content":"ambiguous"}'),
      ],
    )],
    ['team:dev-fe', snapshot(
      [request('f1', 1500, 18_000, 80)],
      [
        // Failed send_message must NOT emit an arc or flip hasPeerInteractions
        toolCell(3, 1800, 0.2, 'send_message \u00b7 {"to":"dev-be","content":"rejected"}', { isError: true, status: 'error' }),
        // Earlier claim on t-api at 2000ms (later reassigned to dev-be at 5000ms)
        toolCell(4, 2000, 0.2, 'claim_task \u00b7 {"task_id":"t-api","status":"claimed"}'),
        // Complete t-spec at 4000ms via claim_task(status=completed) -> handoff dev-fe -> dev-be
        toolCell(5, 4000, 0.2, 'claim_task \u00b7 {"task_id":"t-spec","status":"completed"}'),
        // Send to "leader" resolves to main_agent when no team_leader exists
        toolCell(6, 6000, 0.2, 'send_message \u00b7 {"to":"leader","content":"status"}'),
        // Review reject on t-api (owned by dev-be, NOT dev-fe!) at 10000ms
        toolCell(7, 10_000, 0.3, 'verify_task \u00b7 {"task_id":"t-api","decision":"fail"}'),
        // Followed by team broadcast at 10300ms
        toolCell(8, 10_300, 0.3, 'send_message \u00b7 {"to":"*","content":"sync"}'),
      ],
    )],
    ['team:dev-be', snapshot(
      [request('b1', 4500, 19_000, 80)],
      [
        // Later claim on t-api at 5000ms must win over dev-fe's 2000ms claim regardless of lane order
        toolCell(9, 5000, 0.2, 'claim_task \u00b7 {"task_id":"t-api","status":"claimed"}'),
        // Failed claim_task on t-spec must NOT overwrite dev-fe's ownership
        toolCell(10, 5200, 0.2, 'claim_task \u00b7 {"task_id":"t-spec","status":"claimed"}', { isError: true }),
      ],
    )],
  ]);

  const tl = buildReplayTimeline(groups, snapshots);
  // Ambiguous "Dev" and errored send_message must produce zero edges for those calls.
  assert.ok(!tl.interactions.some(i => i.recordId === 'r1-tool-2'));
  assert.ok(!tl.interactions.some(i => i.recordId === 'r1-tool-3'));
  // "leader" resolves to main_agent
  assert.ok(tl.interactions.some(i => i.recordId === 'r1-tool-6' && i.toSubjectId === 'main:root'));
  // Handoff t-spec (dev-fe) -> t-api (dev-be) fires at 4000ms
  assert.ok(tl.interactions.some(i => i.kind === 'handoff' && i.fromSubjectId === 'team:dev-fe' && i.toSubjectId === 'team:dev-be' && i.timeMs === 4000));
  // Verify reject routes dev-fe -> dev-be (proving dev-be's later claim won over dev-fe's earlier claim)
  assert.ok(tl.interactions.some(i => i.kind === 'review_reject' && i.fromSubjectId === 'team:dev-fe' && i.toSubjectId === 'team:dev-be'));

  // At t=13000ms (broadcast at 10300ms is past 2400ms freshPulse, while review_reject at 10000ms is still within 4500ms pulse):
  // activeInteraction AND the dev-fe -> dev-be edge MUST both remain review_reject (never clobbered by lower-prio broadcast)!
  const midFrame = deriveReplayFrame(tl, 13_000);
  assert.equal(midFrame.activeInteraction?.kind, 'review_reject');
  const midEdge = midFrame.interactions.find(
    e => e.fromSubjectId === 'team:dev-fe' && e.toSubjectId === 'team:dev-be',
  );
  assert.equal(midEdge?.latestKind, 'review_reject');
  assert.equal(midEdge?.latestTaskId, 't-api');
  assert.equal(midEdge?.latestRecordId, 'r1-tool-7');
  assert.equal(summarizeReplayFrame(midFrame).kind, 'interaction');
  assert.equal(summarizeReplayFrame(midFrame).interactionKind, 'review_reject');

  // At t=16000ms (after broadcast settles), dev-fe -> dev-be MUST preserve direct review_reject styling & hasDirectInteraction!
  const settledEdge = deriveReplayFrame(tl, 16_000).interactions.find(
    e => e.fromSubjectId === 'team:dev-fe' && e.toSubjectId === 'team:dev-be',
  );
  assert.equal(settledEdge?.hasDirectInteraction, true);
  assert.equal(settledEdge?.latestKind, 'review_reject');
  assert.equal(settledEdge?.latestRecordId, 'r1-tool-7');
  assert.equal(settledEdge?.latestTaskId, 't-api');

  // Unknown lane fallback in summarizeReplayFrame never omits labels
  const orphanNarrative = summarizeReplayFrame({
    ...midFrame,
    lanes: [],
  });
  assert.equal(orphanNarrative.primaryLabel, 'team:dev-fe');
  assert.equal(orphanNarrative.secondaryLabel, 'team:dev-be');
});

test('Mesh R2 regressions: as-of task ownership across reassignment/takeover, reopened handoff causality, callId focus lookup, numeric seq ordering', () => {
  const groups = [
    group('team:lead', '团队领导', 'team_leader'),
    group('team:dev-a', 'Dev A', 'team_member'),
    group('team:rev', 'Reviewer', 'team_member'),
  ];
  const toolCell = (idx, startOffsetMs, sec, text, extra = {}) => ({
    index: idx,
    recordId: `r2-tool-${idx}`,
    kind: 'tool',
    text,
    startedAt: BASE + startOffsetMs,
    timeSeconds: sec,
    ...extra,
  });

  const snapshots = new Map([
    ['team:lead', snapshot(
      [request('l1', 0, 12_000, 100)],
      [
        toolCell(1, 500, 0.2, 'create_task \u00b7 {"tasks":[{"task_id":"t-up","assignee":"dev-a"},{"task_id":"t-down","assignee":"rev","depends_on":["t-up"]}]}'),
      ],
    )],
    ['team:dev-a', snapshot(
      [request('a1', 1000, 12_000, 80)],
      [
        toolCell(2, 2000, 0.2, 'claim_task \u00b7 {"task_id":"t-up","status":"claimed"}'),
        toolCell(3, 4000, 0.2, 'claim_task \u00b7 {"task_id":"t-up","status":"completed"}'),
        // Tool cell without recordId (uses callId only) -> must match replayMemberIO focusedRecordId!
        {
          index: 4,
          callId: 'call-dm-42',
          kind: 'tool',
          text: 'send_message \u00b7 {"to":"rev","content":"check t-up"}',
          inputDetail: '{"to":"rev","content":"check t-up"}',
          outputDetail: 'delivered',
          startedAt: BASE + 4500,
          timeSeconds: 0.2,
        },
        // Reopened and re-completed much later at 9000ms
        toolCell(5, 9000, 0.2, 'claim_task \u00b7 {"task_id":"t-up","status":"completed"}'),
      ],
    )],
    ['team:rev', snapshot(
      [request('r1', 3500, 12_000, 80)],
      [
        toolCell(6, 4100, 0.2, 'claim_task \u00b7 {"task_id":"t-down","status":"claimed"}'),
        // Reviewer rejects t-up at 5000ms while dev-a owns it
        toolCell(7, 5000, 0.2, 'verify_task \u00b7 {"task_id":"t-up","decision":"fail"}'),
        // Reviewer then takes over t-up at 6000ms -> must NOT drop or erase the 5000ms review_reject!
        toolCell(8, 6000, 0.2, 'claim_task \u00b7 {"task_id":"t-up","status":"claimed"}'),
      ],
    )],
  ]);

  const tl = buildReplayTimeline(groups, snapshots);

  // 1. Historical verify_task at 5000ms MUST route rev -> dev-a despite rev taking over t-up at 6000ms.
  const reject = tl.interactions.find(i => i.kind === 'review_reject');
  assert.ok(reject !== undefined);
  assert.equal(reject.fromSubjectId, 'team:rev');
  assert.equal(reject.toSubjectId, 'team:dev-a');

  // 2. Handoff t-up -> t-down MUST fire at 4000ms (before t-down claimed at 4100ms), NOT shifted to reopened 9000ms.
  const handoff = tl.interactions.find(i => i.kind === 'handoff');
  assert.ok(handoff !== undefined);
  assert.equal(handoff.timeMs, 4000);
  assert.equal(handoff.fromSubjectId, 'team:dev-a');
  assert.equal(handoff.toSubjectId, 'team:rev');

  // 3. callId-only tool cell matches consistently between interaction recordId, lane activity, and replayMemberIO.
  const dm = tl.interactions.find(i => i.kind === 'message' && i.fromSubjectId === 'team:dev-a');
  assert.equal(dm?.recordId, 'tool\u0000call\u0000call-dm-42');
  const devALane = tl.lanes.find(l => l.subjectId === 'team:dev-a');
  const io = replayMemberIO(snapshots.get('team:dev-a'), devALane, 4500, dm?.recordId);
  assert.equal(io.latestStep?.recordId, 'tool\u0000call\u0000call-dm-42');
  assert.ok(io.latestStep?.input?.includes('check t-up'));

  // 4. Interaction IDs use zero-padded sequence prefixes so seq >= 10 never sorts before seq < 10.
  assert.ok(tl.interactions.every(i => /^int:\d{6}:/.test(i.id)));
});

test('Mesh R3 regressions: group_send_message works with truncated/missing args, consecutive active broadcasts advance latestRecordId, expired DM never clobbers longer active review', () => {
  const groups = [
    group('team:lead', '团队领导', 'team_leader'),
    group('team:a', 'Agent A', 'team_member'),
    group('team:b', 'Agent B', 'team_member'),
  ];
  const toolCell = (idx, startOffsetMs, sec, text, extra = {}) => ({
    index: idx,
    recordId: `r3-tool-${idx}`,
    kind: 'tool',
    text,
    startedAt: BASE + startOffsetMs,
    timeSeconds: sec,
    ...extra,
  });

  const snapshots = new Map([
    ['team:lead', snapshot(
      [request('l1', 0, 20_000, 100)],
      [toolCell(1, 200, 0.2, 'create_task \u00b7 {"task_id":"t-1","assignee":"b"}')],
    )],
    ['team:a', snapshot(
      [request('a1', 500, 20_000, 80)],
      [
        // 1. Truncated/unparseable JSON args on group_send_message MUST still emit broadcast edges
        toolCell(2, 1000, 0.2, 'group_send_message \u00b7 {"content":"very long truncated broadcast...'),
        // 2. Settled direct DM at 2000ms (sets hasDirectInteraction=true on a->b)
        toolCell(3, 2000, 0.2, 'send_message \u00b7 {"to":"b","content":"hi"}'),
        // 3. Consecutive broadcasts at 8000ms and 10000ms -> at 11000ms latestRecordId must advance to #2!
        toolCell(4, 8000, 0.2, 'group_send_message'),
        toolCell(5, 10_000, 0.2, 'group_send_message'),
        // 4. Long-running verify_task (6s: 12000..18000) overlapping short DM (12500..12700, pulse ends 17000)
        toolCell(6, 12_000, 6.0, 'verify_task \u00b7 {"task_id":"t-1","decision":"fail"}'),
        toolCell(7, 12_500, 0.2, 'send_message \u00b7 {"to":"b","content":"quick note"}'),
      ],
    )],
    ['team:b', snapshot([request('b1', 500, 20_000, 80)], [])],
  ]);

  const tl = buildReplayTimeline(groups, snapshots);
  assert.ok(tl.interactions.some(i => i.recordId === 'r3-tool-2' && i.kind === 'broadcast' && i.toSubjectId === 'team:b'));

  // At 11000ms, consecutive active broadcast r3-tool-5 must advance latestRecordId past r3-tool-4.
  const at11 = deriveReplayFrame(tl, 11_000).interactions.find(
    e => e.fromSubjectId === 'team:a' && e.toSubjectId === 'team:b',
  );
  assert.equal(at11?.latestKind, 'broadcast');
  assert.equal(at11?.latestRecordId, 'r3-tool-5');

  // At 17500ms, r3-tool-6 (verify_task 12000..18000) is STILL active while r3-tool-7 (12500..17000) has expired:
  // edge must stay review_reject rather than flipping to expired message!
  const at175 = deriveReplayFrame(tl, 17_500).interactions.find(
    e => e.fromSubjectId === 'team:a' && e.toSubjectId === 'team:b',
  );
  assert.equal(at175?.active, true);
  assert.equal(at175?.latestKind, 'review_reject');
  assert.equal(at175?.latestRecordId, 'r3-tool-6');
});
