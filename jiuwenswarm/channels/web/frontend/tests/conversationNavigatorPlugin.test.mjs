/**
 * 内置页内插件「对话定位」：用宿主的协议校验驱动真实模块的 ui.ready / conversation.queries / ui.change / ui.click
 * （设计 D-20261230-0311，I-05）。
 */

import assert from 'node:assert/strict';
import test from 'node:test';

const { componentCatalog, createProtocolPipeline, navigatorRailLayout } =
  await import('../node_modules/.cache/conversation-navigator/conversationNavigator.js');
const plugin = await import(new URL(
  '../../../../resources/builtin_extension_pks/conversation-navigator/assets/index.mjs',
  import.meta.url,
));
const { buildTree, pageOfQueries, register, rowLabel } = plugin;

const pipeline = createProtocolPipeline(componentCatalog, undefined, 'page');
const TARGET = {
  session_id: 's1', slot_id: 'conversation.panel.right', package_id: 'conversation-navigator', instance_key: 'panel',
};
/** The protocol answer for a tree the plugin built; `ok` is false when the host would refuse it. */
function validate(root) {
  const result = pipeline.processRenderFrame({ target: TARGET, revision: 1, schema_version: 1, mode: 'replace', root });
  return result.ok ? result : { ok: false, error: result.failure?.message ?? JSON.stringify(result.failure) };
}
const rows = (tree) => {
  const list = tree.children.find((child) => child.component === 'Box');
  return list ? list.children.flatMap((chunk) => chunk.children) : [];
};
const query = (index, extra = {}) => ({
  key: `row-${index}`, id: `m-${index}`, text: `question ${index}`, timestamp: '2026-12-30T00:00:00.000Z',
  attachments: 0, supplemental: false, ...extra,
});

/** A registrar that records the handlers the way the host registry does, by event and action or view. */
function fakeRegistrar() {
  const handlers = new Map();
  const views = {};
  const registrar = {
    registerEventHandler(type, handler, pattern) {
      const key = pattern.actionId ? `${type}/${pattern.actionId}` : `${type}/${pattern.viewId}`;
      handlers.set(key, handler);
    },
    registerWsEventHandler(name, handler, pattern) {
      handlers.set(`${name}/${pattern.viewId}`, handler);
    },
    view(id, declaration) {
      views[id] = declaration;
    },
  };
  return {
    registrar,
    views,
    fire(key, input, ops) {
      const handler = handlers.get(key);
      assert.ok(handler, `the plugin registered ${key}`);
      return handler(input, ops);
    },
  };
}

/** The host as the plugin sees it: the conversation capability, the page and the submitted trees. */
function fakeHost({ queries, reveal = async () => true, sessionId = 's1', locale = 'zh', failQueries = false } = {}) {
  const frames = [];
  const reveals = [];
  let currentSession = sessionId;
  const ops = () => ({
    page: { get sessionId() { return currentSession; }, locale },
    conversation: {
      async queries() {
        if (failQueries) throw new Error('WebUI operation is unavailable in the current context');
        return typeof queries === 'function' ? queries() : queries;
      },
      async reveal(key) {
        reveals.push([currentSession, key]);
        return reveal(key);
      },
    },
    ui: { async render(request) { frames.push(request.root); } },
  });
  return {
    frames, reveals, ops,
    switchSession(id) { currentSession = id; },
  };
}

test('the ready handler lists every question in order and the tree passes the host protocol', async () => {
  const { registrar, fire } = fakeRegistrar();
  register(registrar);
  const list = [query(0), query(1, { supplemental: true }), query(2, { attachments: 2 }), query(3, { text: '' , attachments: 1 })];
  const host = fakeHost({ queries: list });
  await fire('ui.ready/panel', { input: {} }, host.ops());
  assert.equal(host.frames.length, 1);
  const tree = host.frames[0];
  assert.equal(tree.component, 'Panel');
  assert.equal(tree.props.title, '对话定位', 'the title follows the page locale');
  assert.equal(tree.props.icon, 'list');
  assert.equal(validate(tree).ok, true, JSON.stringify(validate(tree).error));
  const labels = rows(tree).map((row) => row.props.value);
  assert.deepEqual(labels, ['question 0', '[补充输入] question 1', 'question 2 (2 个附件)', '1 个附件']);
  assert.deepEqual(rows(tree).map((row) => row.events['ui.click'].args.key), ['row-0', 'row-1', 'row-2', 'row-3'],
    'every row carries the timeline key of its question');
});

test('English is used when the page is in English', async () => {
  const { registrar, fire } = fakeRegistrar();
  register(registrar);
  const host = fakeHost({ queries: [query(0, { attachments: 1 })], locale: 'en' });
  await fire('ui.ready/panel', { input: {} }, host.ops());
  const tree = host.frames[0];
  assert.equal(tree.props.title, 'Conversation navigator');
  assert.equal(tree.children[0].props.placeholder, 'Search questions');
  assert.equal(rows(tree)[0].props.value, 'question 0 (1 attachments)');
  assert.equal(validate(tree).ok, true);
});

test('a click on a row reveals its key through the host and an outdated list is read again', async () => {
  const { registrar, fire } = fakeRegistrar();
  register(registrar);
  let list = [query(0), query(1)];
  const host = fakeHost({ queries: () => list, reveal: async (key) => key !== 'row-1' });
  await fire('ui.ready/panel', { input: {} }, host.ops());
  await fire('ui.click/reveal', { input: { actionId: 'reveal', args: { key: 'row-1' } } }, host.ops());
  assert.deepEqual(host.reveals, [['s1', 'row-1']]);
  assert.equal(host.frames.length, 2, 'a question that is no longer in the conversation refreshes the list');
  // The host replaced the list behind the plugin: a host event makes the plugin read it again.
  list = [query(0), query(2)];
  host.frames.length = 0;
  await fire('conversation.queries/panel', { event: 'conversation.queries', payload: { session_id: 's1', revision: 2 } },
    host.ops());
  assert.deepEqual(rows(host.frames[0]).map((row) => row.events['ui.click'].args.key), ['row-0', 'row-2']);
});

test('the search box filters the list, keeps its value and shows an empty state without matches', async () => {
  const { registrar, fire } = fakeRegistrar();
  register(registrar);
  const host = fakeHost({ queries: [query(0, { text: 'plan the trip' }), query(1, { text: 'fix the bug' })] });
  await fire('ui.ready/panel', { input: {} }, host.ops());
  await fire('ui.change/search', { input: { actionId: 'search', data: { value: 'trip', isComposing: false } } }, host.ops());
  let tree = host.frames.at(-1);
  assert.deepEqual(rows(tree).map((row) => row.props.value), ['plan the trip']);
  assert.equal(tree.children[0].props.value, 'trip', 'the search box shows the term it filters by');
  assert.equal(validate(tree).ok, true, JSON.stringify(validate(tree).error));
  // An input method composition does not redraw or change the term.
  await fire('ui.change/search', { input: { actionId: 'search', data: { value: 'tr', isComposing: true } } }, host.ops());
  assert.equal(host.frames.length, 2, 'nothing is redrawn during a composition');
  await fire('ui.change/search', { input: { actionId: 'search', data: { value: 'zzz', isComposing: false } } }, host.ops());
  tree = host.frames.at(-1);
  assert.equal(rows(tree).length, 0);
  assert.equal(tree.children.at(-1).props.description, '没有匹配的提问');
  assert.equal(validate(tree).ok, true);
  await fire('ui.change/search', { input: { actionId: 'search', data: { value: '', isComposing: false } } }, host.ops());
  assert.equal(rows(host.frames.at(-1)).length, 2);
});

test('the list pages through the questions: 300 rows at a time, never past the node budget', async () => {
  const { registrar, fire } = fakeRegistrar();
  register(registrar);
  const host = fakeHost({ queries: Array.from({ length: 1000 }, (_, index) => query(index)) });
  const keys = (tree) => rows(tree).map((row) => row.events['ui.click'].args.key);
  const buttons = (tree) => tree.children.filter((child) => child.component === 'Button').map((child) => child.props.value);
  await fire('ui.ready/panel', { input: {} }, host.ops());
  let tree = host.frames.at(-1);
  let check = validate(tree);
  assert.equal(check.ok, true, JSON.stringify(check.error));
  assert.deepEqual(keys(tree).slice(0, 1).concat(keys(tree).slice(-1)), ['row-700', 'row-999'], 'the first page is the newest 300');
  assert.deepEqual(buttons(tree), ['显示更早的提问 (700)'], 'only the newest page is shown, with a way to go earlier');

  // Earlier pages keep the same size, so the tree stays within the 512-node budget of the protocol.
  const seen = [];
  for (let page = 1; page <= 3; page += 1) {
    await fire('ui.click/show-earlier', { input: { actionId: 'show-earlier' } }, host.ops());
    tree = host.frames.at(-1);
    check = validate(tree);
    assert.equal(check.ok, true, `page ${page}: ${JSON.stringify(check.error)}`);
    const pageKeys = keys(tree);
    seen.push([pageKeys[0], pageKeys.at(-1), pageKeys.length]);
  }
  assert.deepEqual(seen, [
    ['row-400', 'row-699', 300], ['row-100', 'row-399', 300], ['row-0', 'row-99', 100],
  ], 'every question is reachable, the last page is the remainder');
  assert.deepEqual(buttons(tree), ['显示更新的提问 (900)'], 'the oldest page only offers the way back');
  await fire('ui.click/show-newer', { input: { actionId: 'show-newer' } }, host.ops());
  tree = host.frames.at(-1);
  assert.deepEqual(buttons(tree), ['显示更早的提问 (100)', '显示更新的提问 (600)'], 'a middle page offers both ways');
  assert.equal(keys(tree)[0], 'row-100');

  // Searching starts again from the newest matches.
  await fire('ui.change/search', { input: { actionId: 'search', data: { value: 'question 99', isComposing: false } } }, host.ops());
  tree = host.frames.at(-1);
  assert.deepEqual(keys(tree), ['row-99', 'row-990', 'row-991', 'row-992', 'row-993', 'row-994', 'row-995', 'row-996', 'row-997', 'row-998', 'row-999'],
    'matches are shown in order, from the newest page');
});

test('an empty conversation shows an empty state and a host without the capability does not fail ready', async () => {
  const { registrar, fire } = fakeRegistrar();
  register(registrar);
  const warned = [];
  const warn = console.warn;
  console.warn = (...args) => warned.push(String(args[0]));
  try {
    const empty = fakeHost({ queries: [] });
    await fire('ui.ready/panel', { input: {} }, empty.ops());
    assert.equal(empty.frames[0].children.at(-1).props.description, '这个会话还没有提问');
    assert.equal(validate(empty.frames[0]).ok, true);
    // A workspace that mounts the slot without the conversation capability: the plugin stays usable.
    const bare = fakeHost({ queries: [], failQueries: true });
    await fire('ui.ready/panel', { input: {} }, bare.ops());
    assert.equal(bare.frames[0].children.at(-1).props.description, '当前界面不支持对话定位');
    assert.equal(validate(bare.frames[0]).ok, true);
    assert.equal(warned.length, 1);
    assert.match(warned[0], /conversation-navigator/);
  } finally {
    console.warn = warn;
  }
});

test('search terms do not cross conversations', async () => {
  const { registrar, fire } = fakeRegistrar();
  register(registrar);
  const host = fakeHost({ queries: [query(0, { text: 'alpha' }), query(1, { text: 'beta' })] });
  await fire('ui.ready/panel', { input: {} }, host.ops());
  await fire('ui.change/search', { input: { actionId: 'search', data: { value: 'alpha', isComposing: false } } }, host.ops());
  assert.equal(rows(host.frames.at(-1)).length, 1);
  // The panel is shown in another conversation: it starts without the term of the previous one.
  host.switchSession('s2');
  await fire('ui.ready/panel', { input: {} }, host.ops());
  const tree = host.frames.at(-1);
  assert.equal(tree.children[0].props.value, '');
  assert.equal(rows(tree).length, 2);
  // A late host event of the first conversation only touches that conversation's state.
  host.switchSession('s1');
  await fire('conversation.queries/panel', {}, host.ops());
  assert.equal(rows(host.frames.at(-1)).length, 1, 'the first conversation keeps its own term');
});

test('the pure helpers agree with the tree', () => {
  const list = [query(0), query(1), query(2), query(3)];
  assert.deepEqual(pageOfQueries(list, '', 0), { matches: list, rows: list, older: 0, newer: 0 });
  assert.deepEqual(pageOfQueries(list, '  QUESTION 3 ', 0).rows.map((row) => row.key), ['row-3']);
  assert.deepEqual(pageOfQueries(list, 'nothing', 0), { matches: [], rows: [], older: 0, newer: 0 });
  assert.equal(rowLabel(query(0, { text: 'a'.repeat(120) }), 'en'), 'a'.repeat(120));
  assert.equal(buildTree({ queries: [], term: '', visible: 300, unavailable: false }, 'en').component, 'Panel');
});

test('the tick rail spreads its ticks evenly and stays about ten questions tall', () => {
  assert.deepEqual(navigatorRailLayout(0), { height: 0, spacing: 0, tops: [] });
  const few = navigatorRailLayout(3);
  assert.equal(few.spacing, 28);
  assert.deepEqual(few.tops, [14, 42, 70], 'a tick per question, half a row in from each end');
  assert.equal(few.height, 84);
  const ten = navigatorRailLayout(11);
  assert.equal(ten.tops.at(-1) - ten.tops[0], 280, 'eleven questions still get the full spacing');
  const many = navigatorRailLayout(120);
  assert.ok(many.tops.at(-1) - many.tops[0] <= 280 + 0.001, 'the rail never spans more than ten rows');
  assert.ok(many.spacing > 0 && many.spacing < 3);
  assert.equal(many.tops.length, 120);
  assert.ok(many.tops.every((top, index, tops) => index === 0 || top > tops[index - 1]), 'ticks stay in order');
  assert.equal(navigatorRailLayout(1).tops.length, 1);
});

test('every row ends with a dash drawn by the view stylesheet, longest for the question being read', async () => {
  const { registrar, fire, views } = fakeRegistrar();
  register(registrar);
  const sheet = views.panel.styleSheet;
  assert.match(sheet, /\.cn-row::after\s*{[^}]*width:\s*10px/s, 'the dash of a row is 10px');
  assert.match(sheet, /\.cn-row:hover::after\s*{[^}]*width:\s*16px/s, 'the dash of a hovered row is 16px');
  assert.match(sheet, /\.cn-row--active::after\s*{[^}]*width:\s*22px/s, 'the dash of the current question is longest');
  assert.match(sheet, /\.cn-list::-webkit-scrollbar\s*{\s*display:\s*none/, 'the list scrolls without a scrollbar');
  let list = [query(0), query(1), query(2)];
  const host = fakeHost({ queries: () => list });
  await fire('ui.ready/panel', { input: {} }, host.ops());
  const classNames = () => rows(host.frames.at(-1)).map((row) => row.props.className);
  assert.deepEqual(classNames(), ['cn-row', 'cn-row', 'cn-row']);
  assert.equal(rows(host.frames[0])[0].props.style.height, 28, 'rows share the pitch of the host ticks');
  assert.equal(validate(host.frames[0]).ok, true, JSON.stringify(validate(host.frames[0]).error));
  // The reading position moved to the second question: the host marks it, the plugin reads the list again.
  list = [query(0), { ...query(1), active: true }, query(2)];
  await fire('conversation.current_query/panel', {}, host.ops());
  assert.deepEqual(classNames(), ['cn-row', 'cn-row cn-row--active', 'cn-row']);
});
