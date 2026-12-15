import assert from 'node:assert/strict';
import { test } from 'node:test';

const { RuntimeResume } = await import('../node_modules/.cache/runtime-resume/runtimeResume.mjs');

const SESSION = 'design-session';
const WORKER = 'worker-a';

test('a replayed busy frame the snapshot already replaced is superseded', () => {
  const resume = new RuntimeResume();
  resume.adoptSnapshot(SESSION, WORKER, 12);

  // issue 8471: the journal still holds the accepted busy frame at sequence 3,
  // while the snapshot reported idle at cursor 12.
  assert.equal(resume.superseded(SESSION, { worker_instance: WORKER, sequence: 3, replayed: true }), true);
  assert.equal(resume.superseded(SESSION, { worker_instance: WORKER, sequence: 12, replayed: true }), true);
});

test('frames published after the snapshot stay live', () => {
  const resume = new RuntimeResume();
  resume.adoptSnapshot(SESSION, WORKER, 12);

  assert.equal(resume.superseded(SESSION, { worker_instance: WORKER, sequence: 13, replayed: true }), false);
});

test('a different worker journal is not comparable', () => {
  const resume = new RuntimeResume();
  resume.adoptSnapshot(SESSION, WORKER, 12);

  assert.equal(resume.superseded(SESSION, { worker_instance: 'worker-b', sequence: 3, replayed: true }), false);
});

test('without a snapshot baseline nothing is dropped', () => {
  const resume = new RuntimeResume();

  assert.equal(resume.superseded(SESSION, { worker_instance: WORKER, sequence: 3, replayed: true }), false);
  assert.equal(resume.superseded(SESSION, undefined), false);
  assert.equal(resume.superseded('', { worker_instance: WORKER, sequence: 3 }), false);
});

test('a malformed snapshot cannot lower or fake the baseline', () => {
  const resume = new RuntimeResume();
  resume.adoptSnapshot(SESSION, WORKER, 12);

  resume.adoptSnapshot(SESSION, WORKER, 4);
  assert.equal(resume.superseded(SESSION, { worker_instance: WORKER, sequence: 4 }), true);

  resume.adoptSnapshot(SESSION, WORKER, 'not-a-cursor');
  resume.adoptSnapshot(SESSION, '', 40);
  assert.equal(resume.superseded(SESSION, { worker_instance: WORKER, sequence: 13 }), false);
});

test('a restarted worker resets the baseline to its own journal', () => {
  const resume = new RuntimeResume();
  resume.adoptSnapshot(SESSION, WORKER, 900);
  resume.adoptSnapshot(SESSION, 'worker-b', 2);

  assert.equal(resume.superseded(SESSION, { worker_instance: 'worker-b', sequence: 1 }), true);
  assert.equal(resume.superseded(SESSION, { worker_instance: 'worker-b', sequence: 5 }), false);
  assert.equal(resume.superseded(SESSION, { worker_instance: WORKER, sequence: 5 }), false);
});

test('clearing the resume cursor also forgets the snapshot baseline', () => {
  const resume = new RuntimeResume();
  resume.adoptSnapshot(SESSION, WORKER, 12);
  resume.clear();

  assert.equal(resume.superseded(SESSION, { worker_instance: WORKER, sequence: 3 }), false);
});
