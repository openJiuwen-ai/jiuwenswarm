import assert from 'node:assert/strict';
import test from 'node:test';
import { setImmediate as flush } from 'node:timers/promises';

globalThis.window = Object.assign(new EventTarget(), {
  location: { protocol: 'http:', host: 'localhost' }, setTimeout, clearTimeout,
});
const { webClient } = await import('../node_modules/.cache/background-tasks/webClient.mjs');
const { bindBackgroundTasks, useBackgroundTaskStore } = await import('../node_modules/.cache/background-tasks/backgroundTaskStore.mjs');
const { toastStore } = await import('../node_modules/.cache/background-tasks/toastStore.mjs');
const state = useBackgroundTaskStore.getState;
const identity = { session_id: 's', agent_id: 'a', run_generation: 5 };
const candidate = { turn_id: 'round', tool_call_id: 'call', tool_name: 'bash' };
const running = { task_id: 'one', status: 'running', elapsed_ms: 27 };
const done = { ...running, status: 'completed' };
const other = { ...running, task_id: 'other' };
const snapshot = (tasks, extra) => ({ ...identity, tasks, ...extra });
function emit(change = {}, event = 'background_task.changed') {
  const data = { ...identity, ...change };
  const payload = event === 'background_task.changed'
    ? { session_id: data.session_id, content: JSON.stringify(data) } : data;
  webClient.injectEvent({ type: 'event', event, payload });
}

async function connect(t, read, control) {
  const requests = [];
  t.mock.method(webClient, 'request', (method, params) => {
    requests.push({ method, params });
    if (method === 'background_task.list') return read();
    assert.ok(control);
    return control(method, params);
  });
  const dispose = bindBackgroundTasks(identity.session_id);
  t.after(dispose);
  await flush();
  return { requests, dispose };
}

test('unknown statuses are omitted without hiding running or finished tasks', async t => {
  await connect(t, () => snapshot([running, { task_id: 'new', status: 'paused' }, { ...other, status: 'completed' }]));
  assert.deepEqual(state().tasks.map(task => task.task_id), ['one', 'other']);
});

test('a cold session shows saved tasks and can remove one before the agent starts', async t => {
  let next = snapshot([done], { run_generation: 0 });
  await connect(t, () => next, (method, params) => {
    assert.equal(method, 'background_task.remove');
    assert.deepEqual(params, { ...identity, run_generation: 0, task_id: done.task_id });
    next = snapshot([], { run_generation: 0, agent_id: '' });
    return { removed: true };
  });
  assert.equal(state().tasks[0].task_id, done.task_id);
  await state().control('remove', done.task_id);
  assert.deepEqual(state().tasks, []);
});

test('a burst during a read schedules one serial reread and the empty snapshot is authoritative', async t => {
  const first = Promise.withResolvers();
  let next = first.promise;
  const { requests } = await connect(t, () => next);
  emit();
  emit();
  const reading = state().refreshTasks();
  assert.equal(requests.length, 1);
  next = snapshot([done]);
  first.resolve(snapshot([running]));
  await reading;
  assert.equal(requests.length, 2);
  assert.deepEqual(state().tasks.map(row => row.status), ['completed']);
  next = snapshot([]);
  webClient.injectEvent({ type: 'event', event: 'background_task.changed', payload: identity });
  await flush();
  assert.equal(requests.length, 3);
  assert.deepEqual(state().tasks, []);
});

test('foreign and stale events cannot refresh another instance, a new instance is confirmed by list', async t => {
  let next = snapshot([running]);
  const { requests } = await connect(t, () => next);
  emit({ agent_id: 'someone' });
  emit({ session_id: 'other' });
  emit({ run_generation: 4 });
  emit({ tool_call_id: 'unrelated' }, 'chat.tool_update');
  emit({ run_generation: undefined });
  webClient.injectEvent({ type: 'event', event: 'background_task.changed',
    payload: { session_id: 's', content: 'invalid' } });
  assert.equal(requests.length, 1);
  const eligible = { ...candidate, elapsed_ms: 24_000, background_hint_after_ms: 5_000 };
  next = snapshot([], { run_generation: 6, candidates: [eligible] });
  const before = performance.now();
  emit({ run_generation: 6, can_move_to_background: true }, 'chat.tool_update');
  assert.equal(state().run_generation, 5);
  await flush();
  const [{ observedAt, ...rest }] = state().candidates;
  assert.deepEqual(rest, eligible);
  assert.ok(observedAt >= before && observedAt <= performance.now());
  assert.equal(state().run_generation, 6);
  emit();
  assert.equal(requests.length, 2);
  for (const wrong of [{ agent_id: 'foreign', run_generation: 6 }, { session_id: 'x' }, { run_generation: 5 }]) {
    next = snapshot([running], wrong);
    await state().refreshTasks();
    assert.equal(state().tasks.length, 0);
  }
});

test('a changed event during a slow read after an instance rebuild discards the old candidate', async t => {
  const delayed = Promise.withResolvers();
  let next = snapshot([running], { candidates: [candidate] });
  await connect(t, () => next);
  next = delayed.promise;
  const reading = state().refreshTasks();
  emit({ run_generation: 6 });
  next = snapshot([], { run_generation: 6 });
  delayed.resolve(snapshot([done]));
  await reading;
  assert.equal(state().run_generation, 6);
  assert.deepEqual(state().tasks, []);
  assert.deepEqual(state().candidates, []);
});

test('manual handoff selects the current turn once, refreshes after control, reports only real problems', async t => {
  const finished = Promise.withResolvers();
  let next = snapshot([]);
  const { requests } = await connect(t, () => next, () => finished.promise);
  next = snapshot([], { candidates: [
    { ...candidate, turn_id: 'previous' }, { ...candidate, tool_call_id: 'a' }, { ...candidate, tool_call_id: 'b' },
  ] });
  emit({ can_move_to_background: true }, 'chat.tool_update');
  await flush();
  const move = state().control('move_to_background');
  await state().control('move_to_background');
  const controls = requests.filter(request => request.method === 'background_task.move_to_background');
  assert.deepEqual(controls, [{ method: 'background_task.move_to_background',
    params: { ...identity, turn_id: 'round', tool_call_ids: ['a', 'b'] } }]);
  next = snapshot([running], { candidates: [{ ...candidate, tool_call_id: 'b' }] });
  const before = toastStore.getSnapshot().length;
  finished.resolve({ results: [{ status: 'backgrounded' }, { status: 'at_capacity' }] });
  await move;
  assert.deepEqual(state().candidates.map(item => item.tool_call_id), ['b']);
  assert.equal(state().tasks.length, 1);
  assert.deepEqual(toastStore.getSnapshot().slice(before).map(item => item.variant), ['warning']);
});

test('move, stop and remove refresh even without a push and never show success toasts', async t => {
  let next = snapshot([], { candidates: [candidate] });
  const before = toastStore.getSnapshot().length;
  const { requests } = await connect(t, () => next, method => {
    if (method === 'background_task.move_to_background') {
      next = snapshot([running]);
      return { results: [{ status: 'backgrounded' }] };
    }
    if (method === 'background_task.cancel') {
      next = snapshot([{ ...running, status: 'cancelled' }]);
      return { status: 'cancelled' };
    }
    next = snapshot([]);
    return { removed: true };
  });
  await state().control('move_to_background');
  assert.equal(state().tasks[0].status, 'running');
  await state().control('cancel', 'one');
  assert.equal(state().tasks[0].status, 'cancelled');
  await state().control('remove', 'one');
  assert.deepEqual(requests.at(-2), { method: 'background_task.remove', params: { ...identity, task_id: 'one' } });
  assert.deepEqual(state().tasks, []);
  assert.equal(requests.filter(req => req.method === 'background_task.list').length, 4);
  assert.equal(toastStore.getSnapshot().length, before);
});

test('failed cancel does not fabricate a terminal state and double clicks send one request', async t => {
  const result = Promise.withResolvers();
  let next = snapshot([running, other]);
  const { requests } = await connect(t, () => next, () => result.promise);
  const cancel = state().control('cancel', 'one');
  await state().control('cancel', 'one');
  assert.deepEqual(state().pending, ['one']);
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[1], { method: 'background_task.cancel', params: { ...identity, task_id: 'one' } });
  assert.equal(state().tasks[0].status, 'running');
  next = snapshot([done, other]);
  result.reject(new Error('disconnected'));
  await cancel;
  assert.deepEqual(state().pending, []);
  assert.deepEqual(state().tasks.map(row => row.status), ['completed', 'running']);
  assert.equal(toastStore.getSnapshot().at(-1).variant, 'error');
});

test('remove is per record and a delayed reply cannot restore it or lose another completion', async t => {
  const result = Promise.withResolvers();
  const kept = { ...done, task_id: 'kept', status: 'failed' };
  let next = snapshot([done, kept, other]);
  const { requests } = await connect(t, () => next, () => result.promise);
  const removal = state().control('remove', 'one');
  await state().control('remove', 'one');
  assert.deepEqual(state().pending, ['one']);
  assert.deepEqual(requests.slice(1), [{ method: 'background_task.remove', params: { ...identity, task_id: 'one' } }]);
  assert.deepEqual(state().tasks.map(row => row.task_id), ['one', 'kept', 'other']);
  next = snapshot([kept, { ...other, status: 'timed_out' }]);
  emit();
  await flush();
  emit();
  emit();
  result.resolve({ ...identity, removed: true });
  await removal;
  assert.deepEqual(state().pending, []);
  assert.deepEqual(state().tasks.map(row => [row.task_id, row.status]), [['kept', 'failed'], ['other', 'timed_out']]);
});

test('remove requires an ID and leaves a failed deletion available to retry', async t => {
  let next = snapshot([done, other]);
  const { requests } = await connect(t, () => next, () => { throw new Error('offline'); });
  await state().control('remove');
  assert.equal(requests.length, 1);
  await state().control('remove', 'one');
  assert.deepEqual(state().tasks.map(row => row.task_id), ['one', 'other']);
  assert.deepEqual(state().pending, []);
  assert.equal(toastStore.getSnapshot().at(-1).variant, 'error');
  next = snapshot([other]);
  await state().refreshTasks();
  assert.deepEqual(state().tasks.map(row => row.task_id), ['other']);
});

test('failed reads keep the last snapshot, warn once and recover on the next refresh', async t => {
  let next = snapshot([running]);
  await connect(t, () => {
    if (!next) throw new Error('offline');
    return next;
  });
  const before = toastStore.getSnapshot().length;
  next = null;
  await state().refreshTasks();
  await state().refreshTasks();
  assert.equal(state().tasks[0].status, 'running');
  assert.deepEqual(toastStore.getSnapshot().slice(before).map(item => item.variant), ['error']);
  next = snapshot([done]);
  emit();
  await flush();
  assert.equal(state().tasks[0].status, 'completed');
});

test('reconnecting to the same session invalidates both pending controls and list responses', async t => {
  const late = Promise.withResolvers();
  const cancel = Promise.withResolvers();
  let next = snapshot([running]);
  const { requests, dispose } = await connect(t, () => next, () => cancel.promise);
  const stopping = state().control('cancel', 'one');
  next = late.promise;
  emit();
  dispose();
  next = snapshot([other]);
  const reconnect = bindBackgroundTasks('s');
  t.after(reconnect);
  await flush();
  const before = toastStore.getSnapshot().length;
  cancel.reject(new Error('offline'));
  late.resolve(snapshot([done]));
  await stopping;
  await flush();
  assert.deepEqual(state().tasks.map(row => row.task_id), ['other']);
  assert.equal(toastStore.getSnapshot().length, before);
  assert.equal(requests.length, 4);
  emit({}, 'session.deleted');
  emit();
  assert.equal(state().session_id, '');
  assert.equal(state().tasks.length, 0);
  assert.equal(requests.length, 4);
});
