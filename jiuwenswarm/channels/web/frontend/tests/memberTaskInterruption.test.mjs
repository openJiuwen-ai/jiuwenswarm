import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { JSDOM } from 'jsdom';

await build({
  entryPoints: ['tests/fixtures/memberTaskInterruptionExports.ts'],
  bundle: true, packages: 'external', platform: 'node', format: 'esm',
  outfile: 'node_modules/.cache/member-task-interruption/exports.mjs',
  define: { 'import.meta.env': '{}' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl', '.webp': 'dataurl' },
  plugins: [{
    name: 'member-task-test-assets',
    setup(builder) {
      builder.onResolve({ filter: /\.css$/ }, ({ path }) => ({ path, namespace: 'empty-css' }));
      builder.onLoad({ filter: /.*/, namespace: 'empty-css' }, () => ({ contents: '', loader: 'js' }));
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-component' }));
      builder.onLoad({ filter: /.*/, namespace: 'svg-component' }, () => ({
        contents: "import { createElement } from 'react'; export default function Svg(props) { return createElement('svg', props); }",
        loader: 'js', resolveDir: process.cwd(),
      }));
    },
  }],
});

const { buildTaskMap, buildProcessItems, StatusIcon, MemberTaskListBar, MemberTaskListPanel, ProcessListCard, withMemberExecutionState } =
  await import('../node_modules/.cache/member-task-interruption/exports.mjs');
const noop = () => {};
const event = (id, status = 'in_progress', extra = {}) => ({
  id: 'event-' + id, type: 'team.task.started', task_id: id, team_id: 'team',
  status, member_id: 'writer', title: id, timestamp: 100, ...extra,
});
const task = (id, frozen, extra = {}) => ({
  task_id: id, title: id, content: '', status: 'in_progress', progress_frozen: frozen, ...extra,
});
const render = (component, props) => new JSDOM(renderToStaticMarkup(createElement(component, props))).window.document;
const spinCount = (document) => document.querySelectorAll('.animate-spin').length;
const pausedCount = (document) => document.querySelectorAll('[data-testid="team-area-task-status-icon"][data-variant="paused"]').length;

test('member task list keeps the current board revision over an older event', () => {
  const history = event('verify', 'in_progress', { title: 'Initial check', content: 'Budget 200' });
  const current = task('verify', false, {
    assignee: 'writer', title: 'Revised check', content: 'Budget 150', status: 'completed', timestamp: 200,
  });
  const tasks = buildTaskMap('writer', [], [history], '', [current]);
  assert.equal(tasks.length, 1);
  assert.equal(tasks[0].title, current.title);
  assert.equal(tasks[0].detail, current.content);
  assert.equal(tasks[0].status, 'completed');
  assert.equal(spinCount(render(MemberTaskListPanel, { tasks })), 0);
  const items = buildProcessItems('writer', tasks, [history], []);
  assert.equal(items[0].status, tasks[0].status);
  assert.equal(items[0].subtitle, current.title);
  assert.equal(items[0].raw.status, 'in_progress');
  assert.equal(spinCount(render(ProcessListCard, { items, expandedIds: new Set(), onToggle: noop })), 0);
});

test('member detail preserves the task freeze even when ownership only exists in history', () => {
  const tasks = buildTaskMap('writer', [], [event('write')], '', [task('write', true)]);
  assert.equal(tasks.length, 1);
  assert.equal(tasks[0].status, 'in_progress');
  assert.equal(tasks[0].progressFrozen, true);
  const items = buildProcessItems('writer', tasks, [event('write')], []);
  assert.equal(items[0].status, 'in_progress');
  assert.equal(items[0].raw.status, 'in_progress');
  assert.equal(items[0].progressFrozen, true);
  const document = render(ProcessListCard, { items, expandedIds: new Set([items[0].id]), onToggle: noop });
  assert.equal(spinCount(document), 0);
  assert.equal(pausedCount(document), 1);
  assert.match(document.body.textContent, /in_progress|进行中/);
});

test('member footer and expanded task list stop frozen tasks and preserve completed counts', () => {
  const tasks = buildTaskMap('writer', [], [event('write'), event('done', 'completed')], '', [
    task('write', true), task('done', undefined, { status: 'completed' }),
  ]);
  const bar = render(MemberTaskListBar, { tasks, expanded: false, onToggle: noop });
  const panel = render(MemberTaskListPanel, { tasks });
  assert.equal(spinCount(bar), 0);
  assert.equal(spinCount(panel), 0);
  assert.equal(pausedCount(bar), 1);
  assert.equal(pausedCount(panel), 1);
  assert.match(bar.body.textContent, /1\/2/);
  assert.equal(tasks.find(item => item.id === 'done').status, 'completed');
});

test('partial historical updates and a new task do not inherit or discard another task freeze', () => {
  const events = [event('write'), event('write', 'in_progress', { id: 'content', type: 'team.task.updated' }), event('fresh')];
  const tasks = buildTaskMap('writer', [], events, '', [task('write', true), task('fresh', false)]);
  assert.equal(tasks.find(item => item.id === 'write').progressFrozen, true);
  assert.equal(tasks.find(item => item.id === 'fresh').progressFrozen, false);
  const document = render(MemberTaskListPanel, { tasks });
  assert.equal(pausedCount(document), 1);
  assert.equal(spinCount(document), 1);
  assert.deepEqual(buildTaskMap('other-member', [], events, '', [task('write', true)]), []);
});

test('actual task recovery restores its footer and process running indicators', () => {
  const events = [event('write')];
  const tasks = buildTaskMap('writer', [], events, '', [task('write', false)]);
  const items = buildProcessItems('writer', tasks, events, []);
  for (const [component, props] of [
    [MemberTaskListBar, { tasks, expanded: false, onToggle: noop }],
    [MemberTaskListPanel, { tasks }],
    [ProcessListCard, { items, expandedIds: new Set(), onToggle: noop }],
  ]) {
    const document = render(component, props);
    assert.equal(spinCount(document), 1);
    assert.equal(pausedCount(document), 0);
  }
});

test('terminal and pending status icons ignore a stale presentation freeze', () => {
  for (const status of ['completed', 'cancelled', 'error', 'pending']) {
    const document = render(StatusIcon, { status, frozen: true });
    assert.equal(spinCount(document), 0);
    assert.equal(pausedCount(document), 0);
    assert.ok(document.querySelector('svg'));
  }
});


test('member runtime idle also stops its task footer and process details', () => {
  const raw = [task('write', undefined, { assignee: 'writer' })];
  const shown = withMemberExecutionState(raw, [{ member_id: 'writer', execution_status: 'idle' }]);
  const tasks = buildTaskMap('writer', [], [event('write')], '', shown);
  const items = buildProcessItems('writer', tasks, [event('write')], []);
  for (const [component, props] of [
    [MemberTaskListBar, { tasks, expanded: false, onToggle: noop }],
    [MemberTaskListPanel, { tasks }],
    [ProcessListCard, { items, expandedIds: new Set(), onToggle: noop }],
  ]) {
    const document = render(component, props);
    assert.equal(spinCount(document), 0);
    assert.equal(pausedCount(document), 1);
  }
});
