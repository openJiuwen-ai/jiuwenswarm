import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

await build({
  entryPoints: ['src/hooks/useWebSocket.ts', 'src/services/webClient.ts', 'src/stores/todoStore.ts'],
  outdir: 'node_modules/.cache/todo-snapshots',
  outExtension: { '.js': '.mjs' },
  bundle: true,
  splitting: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  jsx: 'automatic',
  loader: { '.svg': 'dataurl', '.css': 'empty', '.png': 'dataurl' },
  define: { 'import.meta.env': '{}' },
});

test('Flash plan snapshots and legacy todo updates share the session store and pause buffer', async () => {
  const { window } = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  Object.assign(globalThis, {
    window,
    document: window.document,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const { useWebSocket } = await import('../node_modules/.cache/todo-snapshots/hooks/useWebSocket.mjs');
  const { webClient } = await import('../node_modules/.cache/todo-snapshots/services/webClient.mjs');
  const { useTodoStore } = await import('../node_modules/.cache/todo-snapshots/stores/todoStore.mjs');
  function Probe() {
    useWebSocket({});
    return null;
  }

  const root = createRoot(document.getElementById('root'));
  const todos = session => useTodoStore.getState().getRuntime(session)?.todos;
  const emit = (event, payload) => act(() => webClient.injectEvent({ type: 'event', event, payload }));
  const task = { task_id: 'todo:A', task_content: '报告', activeForm: '撰写中', status: 'in_progress' };
  const plan = { session_id: 'flash', source: 'todo', tasks: [task] };
  try {
    await act(async () => root.render(React.createElement(Probe)));
    const legacy = [{ id: 'legacy', content: 'Deep', status: 'pending' }];
    await emit('todo.updated', { session_id: 'deep', todos: legacy });
    await emit('task.update', plan);
    assert.equal(todos('flash')?.length, 1);
    const [item] = todos('flash');
    assert.equal(item.id, 'A');
    assert.equal(item.content, '报告');
    assert.equal(item.activeForm, '撰写中');
    assert.equal(item.status, 'in_progress');

    await emit('task.update', { ...plan, source: 'other', tasks: [] });
    await emit('task.update', { ...plan, tasks: null });
    await emit('task.update', { ...plan, tasks: [task, {}] });
    assert.deepEqual(todos('flash'), [item]);

    const buffered = [];
    webClient.setPauseBufferHook({ isActive: () => true, onBuffer: frame => buffered.push(frame) });
    await emit('task.update', {
      ...plan,
      event_type: 'task.update',
      todo_meta: { plan_id: 'p', revision: 2 },
      tasks: [
        { ...task, status: 'completed' },
        { ...task, task_id: 'todo:B', status: 'cancelled' },
        { ...task, task_id: 'todo:C', status: 'pending' },
      ],
    });
    assert.equal(buffered.length, 1);
    assert.deepEqual(todos('flash'), [item]);
    webClient.setPauseBufferHook(null);
    await act(() => webClient.replayBufferedEvent(buffered[0]));
    assert.deepEqual(todos('flash').map(row => [row.id, row.status]), [
      ['A', 'completed'], ['B', 'cancelled'], ['C', 'pending'],
    ]);
    await emit('task.update', { ...plan, tasks: [] });
    assert.deepEqual(todos('flash'), []);
    await emit('task.update', plan);
    assert.deepEqual(todos('flash').map(row => row.id), ['A']);
    assert.deepEqual(todos('deep'), legacy);
  } finally {
    await act(async () => root.unmount());
    window.close();
  }
});
