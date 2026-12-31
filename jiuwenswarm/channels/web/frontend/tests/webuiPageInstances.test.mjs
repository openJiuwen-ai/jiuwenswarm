/**
 * Instances a package renders inside the page. They are records of the runtime instance table next to
 * the service frames of the same slot, and they enter it the same way, so the tests cover three layers:
 * the table and its capacity rules, the render requests that reach it through the real Ops, and the hosts
 * that show it.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { register } from 'node:module';
import { Fragment, act, createElement, useState } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';

import { withReadyWorkspace } from './fixtures/webuiWorkspace.mjs';

const host = await import('../node_modules/.cache/webui-page-instances/webuiPageInstances.js');
const WebUIExtensionRoot = withReadyWorkspace(host);
const {
  chooseWebUIPluginPanel,
  componentCatalog,
  componentRendererRegistry,
  createMockTransport,
  createProtocolPipeline,
  createWebUIRuntime,
  pageCaller,
  pageInvocation,
  pageTarget,
  renderPage,
  retainViewAddress,
  selectSlotInstances,
  useWebUIPanels,
  useWebUIPluginPanelTabs,
  webUIInstanceKey,
  webUIPanelIdentity,
  writePreference,
  WebUIEntryHost,
  WebUIExtensionSlot,
  WebUIHost,
  WebUIPageHost,
  WebUIPluginPanelHome,
  WebUIProvider,
  WebUIRegistry,
} = host;

const FOOTER = 'application.sidebar.footer';
const NOTES = 'conversation.session.content.after';
const BELOW = 'conversation.input.below';
const META = 'message.assistant.meta';
const INPUT_EVENT = 'Invalid input for WebUI event: ui.render';
/** A render tree as a package supplies it. */
const text = (value) => ({ component: 'Text', props: { value } });
/** The address of an instance of the declared view `view` of the package `pkg.page`. */
const address = (slotId, instanceKey, sessionId = '') => ({
  sessionId,
  slotId,
  packageId: 'pkg.page',
  instanceKey,
  ...(sessionId ? {} : { scope: 'application' }),
  source: 'page',
  viewId: 'view',
});
const serviceTarget = (slotId, instanceKey, sessionId) => ({
  slot_id: slotId, package_id: 'pkg.service', instance_key: instanceKey, ...(sessionId ? { session_id: sessionId } : {}),
});
const serviceFrame = (target, revision = 1) => ({
  target, revision, schema_version: 1, mode: 'replace', root: { component: 'Text', props: { value: 'service' } },
});
/** A binding that answers every event of an instance as sent. */
const sent = (signal) => ({ signal, deliver: async () => ({ status: 'sent' }) });
/**
 * Submit a frame the way the page layer does. `binding` receives the lifetime of the record and returns
 * what answers the events of the instance; the result exposes the signal the runtime revokes with the record.
 */
function submit(runtime, target, root = text(target.instanceKey), { declared = false, binding = sent,
  ...frame } = {}) {
  let signal;
  runtime.submitPageFrame({ kind: 'render', target, root, ...frame }, {
    declared, catalog: componentCatalog,
    attach: (lifetime) => { signal = lifetime; return binding(lifetime); },
  });
  return { signal };
}
/** Add an instance under a key the package chose, or update the one there; the result is the lifetime of its record. */
const targeted = (runtime, target, root, options) => submit(runtime, target, root, options).signal;
const clear = (runtime, target) =>
  runtime.submitPageFrame({ kind: 'clear', target }, { declared: false, catalog: componentCatalog, attach: sent });
const keys = (runtime, sessionId, slotId) => runtime.getScopeSnapshot(sessionId, slotId).instanceKeys;
const instances = (runtime, sessionId, slotId) =>
  keys(runtime, sessionId, slotId).map((key) => runtime.getInstance(key)).filter(Boolean);

function withStorage(t) {
  const dom = new JSDOM('', { url: 'http://localhost/' });
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: dom.window });
  t.after(() => {
    dom.window.localStorage.clear();
    if (previous) Object.defineProperty(globalThis, 'window', previous);
    else delete globalThis.window;
    dom.window.close();
  });
  return dom.window;
}

// ---- The instance table ----

test('a view owns no record until its first frame; the frame is listed after the service frames', (t) => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('', FOOTER);
  const target = address(FOOTER, 'menu');
  const key = webUIInstanceKey(target);
  // The view is notified that its slot is ready. Nothing is shown for it yet, so it takes no place.
  assert.equal(runtime.getInstance(key), undefined);
  assert.equal(runtime.countOccupiedPlaces('', FOOTER), 0);

  submit(runtime, target, text('first'), { declared: true });
  assert.equal(runtime.getInstance(key).page, 'declared');
  assert.equal(runtime.getInstance(key).connected, true, 'a page instance does not depend on the connection');
  assert.equal(runtime.getInstance(key).revision, 1, 'the first frame of a page instance is numbered 1');

  transport.injectRenderFrame(serviceFrame(serviceTarget(FOOTER, 'remote')));
  const remote = '|application.sidebar.footer|pkg.service|remote';
  assert.deepEqual(keys(runtime, '', FOOTER), [remote, key], 'service frames come first');

  // A later frame replaces the first one where it is.
  submit(runtime, target, text('second'), { declared: true });
  assert.equal(runtime.getInstance(key).revision, 2);
  assert.equal(runtime.getInstance(key).frame.tree.props.value, 'second');
  assert.equal(runtime.countOccupiedPlaces('', FOOTER), 2);

  // A clear removes the frame; the view can draw again.
  clear(runtime, target);
  assert.equal(runtime.getInstance(key), undefined);
  assert.deepEqual(keys(runtime, '', FOOTER), [remote]);
  submit(runtime, target, text('again'), { declared: true });
  assert.equal(runtime.getInstance(key).revision, 4, 'the frame number keeps counting, and the clear took one of its own');

  // The address alone decides what an instance is: the frame of the view, or one the package added.
  const other = { ...target, instanceKey: 'extra' };
  targeted(runtime, other);
  assert.equal(runtime.getInstance(webUIInstanceKey(other)).page, 'chosen');
  assert.equal(runtime.listPageInstances('').length, 1, 'only an instance the package added is a registration');
});

test('instances leave with the last consumer of their slot, from both sources alike', (t) => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const view = address(BELOW, 'lab', 's1');
  const added = address(BELOW, 'A', 's1');
  const remote = serviceTarget(BELOW, 'remote', 's1');
  const first = runtime.mountSlot('s1', BELOW);
  const second = runtime.mountSlot('s1', BELOW);
  submit(runtime, view, text('frame of the view'), { declared: true });
  targeted(runtime, added, text('A'));
  transport.injectRenderFrame(serviceFrame(remote));
  assert.equal(keys(runtime, 's1', BELOW).length, 3);

  // Another consumer still shows the slot: every instance stays.
  first.release();
  assert.equal(keys(runtime, 's1', BELOW).length, 3);

  // The last consumer leaves: the frame of the view, the added instance and the service frame leave together.
  second.release();
  assert.deepEqual(keys(runtime, 's1', BELOW), []);
  assert.equal(runtime.listPageInstances('s1').length, 0, 'the added instance is no registration anymore');

  // The slot is shown again: nothing comes back by itself. The service answers the next ready notification,
  // and the package submits its instances again from the notification its view receives.
  runtime.mountSlot('s1', BELOW);
  assert.deepEqual(keys(runtime, 's1', BELOW), []);
  submit(runtime, added, text('A again'));
  assert.equal(runtime.getInstance(webUIInstanceKey(added)).frame.tree.props.value, 'A again');
});

test('a declared view cannot draw into a slot mounted for another package with the same key', (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const slot = 'application.menu.main';
  const target = address(slot, 'main');
  runtime.mountSlot('', slot, { packageId: 'pkg.other', instanceKey: 'main' });
  assert.throws(() => submit(runtime, target, text('early'), { declared: true }), { code: 'TARGET_UNMOUNTED' });
  assert.deepEqual(keys(runtime, '', slot), []);
});

test('a page frame passes the validation of the service frames and is committed like one of theirs', (t) => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const target = address(FOOTER, 'A');
  // A service frame reaches only a slot that a consumer holds open.
  runtime.mountSlot('', FOOTER);

  // What the common validation refuses for a service frame, it refuses for a page frame.
  assert.throws(() => submit(runtime, target, { component: 'Nope', props: {} }), /component not registered: Nope/);
  assert.throws(() => submit(runtime, target, { component: 'Panel', props: { title: 'Not here' }, children: [text('x')] }),
    /Panel is only allowed/);
  assert.throws(() => submit(runtime, { ...address('not.a.slot', 'A') }), /slot is not allowed/);
  assert.throws(() => submit(runtime, target, text('x'), { visibleWhen: { key: 'lab.show' } }), /visible_when/);
  assert.deepEqual(keys(runtime, '', FOOTER), [], 'a refused frame registers nothing');

  // The same tree arrives from both sides as the same frame.
  const root = { component: 'Box', props: { direction: 'row' }, children: [text('same')] };
  submit(runtime, target, root);
  transport.injectRenderFrame({ ...serviceFrame(serviceTarget(FOOTER, 'remote')), root });
  const [service, page] = instances(runtime, '', FOOTER);
  assert.equal(page.target.source, 'page', 'the page frame keeps the identity of its view');
  assert.equal(page.target.viewId, 'view');
  assert.deepEqual({ ...page.frame, target: null }, { ...service.frame, target: null },
    'tree, node count, schema version and revision number are those of the service frame');
});

test('instances a package adds keep their first place; a full slot refuses a new one and still takes updates', (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('', FOOTER);
  const target = (instanceKey) => address(FOOTER, instanceKey);
  targeted(runtime, target('A'));
  targeted(runtime, target('B'));
  targeted(runtime, target('C'));
  assert.equal(runtime.countOccupiedPlaces('', FOOTER), 3, 'application.sidebar.footer shows three');
  assert.throws(() => targeted(runtime, target('D')), { code: 'SLOT_FULL', name: 'WebUIPageInstanceError' });
  assert.deepEqual(instances(runtime, '', FOOTER).map((instance) => instance.target.instanceKey), ['A', 'B', 'C']);

  // Drawing a registered target again keeps its place and is never refused for capacity.
  submit(runtime, target('A'));
  assert.equal(runtime.getInstance(keys(runtime, '', FOOTER)[0]).revision, 2);
  assert.deepEqual(instances(runtime, '', FOOTER).map((instance) => instance.target.instanceKey), ['A', 'B', 'C']);

  clear(runtime, target('A'));
  // Clearing a target that is already gone completes without a change.
  clear(runtime, target('A'));
  targeted(runtime, target('D'));
  assert.deepEqual(instances(runtime, '', FOOTER).map((instance) => instance.target.instanceKey), ['B', 'C', 'D']);
  assert.equal(runtime.listPageInstances('').length, 3);
});

test('an instance hidden by its preference frees a display place and keeps its registration', (t) => {
  withStorage(t);
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('', FOOTER);
  const target = (instanceKey) => address(FOOTER, instanceKey);
  const stored = 'jiuwenswarm.webui.preference.v1:["pkg.page","lab.show"]';
  submit(runtime, target('A'), text('A'), { visibleWhen: { key: 'lab.show', default: true } });
  targeted(runtime, target('B'));
  targeted(runtime, target('C'));
  assert.throws(() => targeted(runtime, target('D')), { code: 'SLOT_FULL' });

  window.localStorage.setItem(stored, 'false');
  assert.equal(runtime.countOccupiedPlaces('', FOOTER), 2);
  targeted(runtime, target('D'));
  assert.equal(runtime.listPageInstances('').length, 4, 'a hidden instance still counts as registered');

  window.localStorage.setItem(stored, 'true');
  assert.equal(keys(runtime, '', FOOTER).length, 4, 'showing it again removes nothing');
  assert.equal(runtime.countOccupiedPlaces('', FOOTER), 3, 'the slot shows three; the fourth is kept behind them');
});

test('only page frames can address draft slots and their registration limit is independent', (t) => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog, pageInstanceLimit: 1 });
  runtime.start();
  t.after(() => runtime.dispose());
  const slot = 'conversation.input.footer.actions';
  const pipeline = createProtocolPipeline(componentCatalog);
  for (const target of [
    { ...serviceTarget(BELOW, 'bad'), scope: 'draft' },
    serviceTarget(slot, 'bad'),
    { ...serviceTarget(slot, 'bad', 'new'), scope: 'draft' },
  ]) {
    assert.equal(pipeline.processRenderFrame(serviceFrame(target)).ok, false);
    assert.equal(pipeline.processClearFrame({ target, revision: 2, reason: 'closed' }).ok, false);
    assert.equal(pipeline.processErrorFrame({ target, code: 'FAILED', message: 'error' }).ok, false);
  }
  assert.throws(() => runtime.mountSlot('s1', slot, { scope: 'draft' }));
  runtime.mountSlot('', FOOTER);
  runtime.mountSlot('', slot, { scope: 'draft' });
  targeted(runtime, address(FOOTER, 'app'));
  const draft = { ...address(slot, 'draft'), scope: 'draft' };
  targeted(runtime, draft);
  assert.throws(() => targeted(runtime, { ...draft, instanceKey: 'second' }), { code: 'INSTANCE_LIMIT' });
  assert.equal(runtime.listPageInstances('').length, 1);
  clear(runtime, draft);
  assert.deepEqual(keys(runtime, '', slot), []);
  assert.equal(keys(runtime, '', FOOTER).length, 1);
});

test('each conversation and the application scope keep their own limit of registered instances', (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog, pageInstanceLimit: 2 });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('s1', NOTES);
  runtime.mountSlot('s2', NOTES);
  runtime.mountSlot('', 'task.function');
  const note = (sessionId, instanceKey) => address(NOTES, instanceKey, sessionId);
  assert.equal(runtime.pageInstanceLimit, 2);
  targeted(runtime, note('s1', 'a'));
  targeted(runtime, note('s1', 'b'));
  assert.throws(() => targeted(runtime, note('s1', 'c')), { code: 'INSTANCE_LIMIT' });
  submit(runtime, note('s1', 'a'), text('again'));
  assert.equal(runtime.getInstance(keys(runtime, 's1', NOTES)[0]).revision, 2, 'an update needs no free registration');

  targeted(runtime, note('s2', 'a'));
  targeted(runtime, note('s2', 'b'));
  assert.throws(() => targeted(runtime, note('s2', 'c')), { code: 'INSTANCE_LIMIT' });
  targeted(runtime, address('task.function', 'one'));
  targeted(runtime, address('task.function', 'two'));
  assert.throws(() => targeted(runtime, address('task.function', 'three')), { code: 'INSTANCE_LIMIT' });

  clear(runtime, note('s1', 'a'));
  targeted(runtime, note('s1', 'c'));
  assert.equal(runtime.listPageInstances('s1').length, 2);

  // An instance at the key its view declares is no registration: the limit does not hold it back.
  submit(runtime, address('task.function', 'menu'), text('frame of the view'), { declared: true });
  assert.equal(runtime.listPageInstances('').length, 2, 'the frame of the view is not counted');
  assert.throws(() => targeted(runtime, address('task.function', 'third')), { code: 'INSTANCE_LIMIT' });
});

test('removing a record leaves the table first, then revokes its callbacks, then wakes the page layer', async (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('', FOOTER);
  const target = address(FOOTER, 'A');
  const record = targeted(runtime, target);
  const key = webUIInstanceKey(target);
  const snapshot = runtime.getInstance(key);
  const binding = runtime.bindPageNode(key, snapshot.localFrameId, '0', () => true);
  runtime.reportDisplayed(key, snapshot.revision, snapshot.localFrameId);
  let scopeNotifications = 0;
  runtime.subscribeScope('', FOOTER, () => { scopeNotifications += 1; });
  let woken;
  record.addEventListener('abort', () => {
    woken = { instance: runtime.getInstance(key), listed: keys(runtime, '', FOOTER).includes(key),
      click: binding.emit('ui.click', {}) };
  }, { once: true });

  clear(runtime, target);
  assert.equal(scopeNotifications, 1, 'the scope hears about the removal exactly once');
  assert.equal(woken.instance, undefined, 'a listener woken by the abort no longer finds the record');
  assert.equal(woken.listed, false);
  assert.equal((await woken.click).status, 'inactive', 'and its callbacks were already revoked');
  assert.equal(scopeNotifications, 1);
});

test('a package release, a deleted conversation and the page end page instances; connection changes do not', (t) => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('s1', NOTES);
  runtime.mountSlot('s2', NOTES);
  runtime.mountSlot('', FOOTER);
  runtime.mountSlot('', 'task.function');

  // Deactivating a package ends its activation, and with it every instance the package registered.
  const activation = new AbortController();
  const owned = submit(runtime, address(FOOTER, 'owned'), undefined, { binding: () => sent(activation.signal) });
  activation.abort();
  assert.equal(owned.signal.aborted, true);
  assert.equal(keys(runtime, '', FOOTER).length, 0);

  const note = (sessionId, instanceKey) => address(NOTES, instanceKey, sessionId);
  targeted(runtime, note('s1', 'page'));
  targeted(runtime, note('s2', 'page'));
  targeted(runtime, address('task.function', 'page'));
  transport.injectRenderFrame(serviceFrame(serviceTarget(NOTES, 'remote', 's1')));
  transport.injectRenderFrame(serviceFrame(serviceTarget(NOTES, 'remote', 's2')));
  const serviceKey = (sessionId) => keys(runtime, sessionId, NOTES)
    .find((key) => runtime.getInstance(key).target.packageId === 'pkg.service');

  // A new request context replaces the service frames of the connection only.
  runtime.resetRequestContext();
  assert.equal(runtime.getInstance(serviceKey('s1')), undefined);
  assert.equal(keys(runtime, 's1', NOTES).length, 1);
  assert.equal(keys(runtime, 's2', NOTES).length, 1);
  assert.equal(keys(runtime, '', 'task.function').length, 1);

  // A disconnect keeps every record; the service answers for its own frames after the reconnect.
  transport.setConnectionState('disconnected');
  const pageKey = keys(runtime, 's1', NOTES)[0];
  assert.equal(runtime.getInstance(pageKey).connected, true, 'a page instance does not depend on the connection');
  transport.setConnectionState('connected');
  assert.equal(runtime.getInstance(pageKey).revision, 1, 'reconnecting does not touch the page frame');

  // Only a deleted conversation drops its records, from both sources alike. The app passes the
  // session_id of its session.deleted notification, as payload.session_id, to the runtime of this page.
  runtime.clearSession(' s1 ');
  assert.equal(keys(runtime, 's2', NOTES).length, 1, 'another conversation keeps its records');
  assert.equal(runtime.getInstance(pageKey), undefined);
  assert.equal(keys(runtime, 's1', NOTES).length, 0);
  assert.equal(keys(runtime, 's2', NOTES).length, 1);
  assert.equal(keys(runtime, '', 'task.function').length, 1);
  // A conversation that was deleted has no position left to show anything in.
  assert.throws(() => targeted(runtime, note('s1', 'again')), { code: 'TARGET_UNMOUNTED' });
  runtime.reportPageStartupFailure(note('s1', 'late'));
  assert.deepEqual(keys(runtime, 's1', NOTES), [], 'a late ready failure cannot recreate a deleted view');
});

test('a page entry does not keep a service entry frame out of the single entry slot', (t) => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('', 'application.entry');
  targeted(runtime, address('application.entry', 'welcome'));
  transport.injectRenderFrame(serviceFrame(serviceTarget('application.entry', 'login')));
  assert.ok(runtime.getInstance('|application.entry|pkg.service|login'), 'the service entry is accepted');
  // The rule that keeps one service entry at a time still holds between service frames.
  transport.injectRenderFrame(serviceFrame(serviceTarget('application.entry', 'second')));
  assert.equal(runtime.getInstance('|application.entry|pkg.service|second'), undefined);
});

test('reply-bound slots name the replies a conversation shows, in mount order', (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const first = runtime.mountSlot('s1', META, { instanceKey: 'request-1' });
  runtime.mountSlot('s2', META, { instanceKey: 'request-9' });
  assert.deepEqual(runtime.listMountedInstanceKeys('s1', META), ['request-1']);
  runtime.mountSlot('s1', META, { instanceKey: 'request-2' });
  assert.deepEqual(runtime.listMountedInstanceKeys('s1', META), ['request-1', 'request-2']);
  first.release();
  assert.deepEqual(runtime.listMountedInstanceKeys('s1', META), ['request-2']);
});

// ---- The render requests, through the event bus, the Ops and the page layer ----

const view = (id, slot, scope, extra = {}) => ({ id, slot, scope, order: 0, ...extra });
const descriptor = (id, views) => ({
  id, domain: 'webui', version: '1.0.0', entry: 'assets/index.js', resources: ['assets/index.js'], dependencies: [], views,
});
const LAB_VIEWS = [
  view('lab', 'conversation.header.actions', 'session'),
  view('probe', BELOW, 'session'), view('welcome', 'application.entry', 'application'),
  view('note', META, 'session'), view('shared', FOOTER, 'application'),
];
/** Views that answer their ready notification without drawing anything. */
const QUIET = (ids) => ids.map((id) =>
  `registrar.view('${id}', {}); registrar.registerEventHandler('ui.ready', () => {}, { viewId: '${id}' });`).join('\n  ');
/** A lab view that renders whatever the test queued, and keeps what the host answered. */
const LAB_SOURCE = `
export const state = { outcomes: [], requests: [] };
export function register(registrar) {
  ${QUIET(['probe', 'welcome', 'note', 'shared'])}
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    for (const request of state.requests) {
      try { await ops.ui.render(request); state.outcomes.push('ok'); }
      catch (error) { state.outcomes.push(error.code ?? error.message); }
    }
  }, { viewId: 'lab' });
}`;

let serial = 0;
/** Publish test packages whose browser modules are sources; the registry imports them as a page would. */
async function loadPage(t, packages, { refused = false, registry = new WebUIRegistry() } = {}) {
  const release = '/webui/releases/' + (serial++).toString(16).padStart(64, '0') + '/';
  const publication = { schemaVersion: 1, indexUrl: release + 'index.json' };
  const entries = new Map(packages.map((pkg) => [release + 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry,
    // Node caches a module by URL: each publication gets its own text.
    'data:text/javascript,' + encodeURIComponent(`${pkg.source}\n// publication ${serial}`)]));
  t.mock.method(globalThis, 'fetch', async (url) => {
    assert.equal(url, publication.indexUrl, 'only the publication index is read');
    return Response.json({ schemaVersion: 1, packages: packages.map(({ source, ...pkg }) => pkg) });
  });
  const table = JSON.stringify([...entries]);
  register('data:text/javascript,' + encodeURIComponent(`export function resolve(path, context, next) {
    const entry = ${table}.find(([candidate]) => candidate === path);
    return entry ? { url: entry[1], shortCircuit: true } : next(path, context);
  }`), import.meta.url);
  t.after(() => registry.dispose());
  await registry.loadInstalled(publication);
  const errors = registry.getSnapshot().errors;
  if (!refused) assert.equal(errors.size, 0, JSON.stringify([...errors]));
  const plugins = {};
  for (const pkg of packages) {
    plugins[pkg.id] = await import(entries.get(release + 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry));
  }
  return {
    registry, plugins, startup: publication,
    view: (id, packageId = packages[0].id) => registry.getSnapshot().views.find((item) => item.id === id
      && item.activation.packageId === packageId),
  };
}

/** The address of the frame of a declared view, in the conversation or the application scope the view declares. */
function ownTarget(registered, sessionId = '') {
  const { slot, scope } = registered.declaration;
  return {
    sessionId, slotId: slot, packageId: registered.activation.packageId,
    instanceKey: registered.declaration.instanceKey ?? registered.id,
    ...(scope === 'application' ? { scope } : {}), source: 'page', viewId: registered.id,
  };
}

/**
 * Show a declared view the way a slot host does: the slot is mounted, the address of the view is recorded,
 * and the view can be notified that the slot is ready. It owns no record until it submits its first frame.
 */
function mountView(runtime, registry, registered, sessionId = '', selection = {}) {
  const target = ownTarget(registered, sessionId);
  const context = { registry, runtime, view: registered };
  const signal = new AbortController().signal;
  const { scope } = registered.declaration;
  const owner = runtime.mountSlot(sessionId, target.slotId, scope === 'application' ? { scope, ...selection } : selection);
  const releaseAddress = retainViewAddress(registry, target);
  return {
    caller: pageCaller(context, target), context, target, signal,
    unmount() { releaseAddress(); owner.release(); },
  };
}

test('every declared view answers a ready notification, and view declarations accept only CSS text', async (t) => {
  // The registry reports each refused registration; the assertions below name the reason.
  t.mock.method(console, 'error', () => undefined);
  const page = await loadPage(t, [{ ...descriptor('pkg.lab', LAB_VIEWS), source: LAB_SOURCE }]);
  assert.equal(page.view('probe').declaration.slot, BELOW, 'a view is declared by the manifest alone');
  // A view without a ready handler would never be drawn.
  const silent = await loadPage(t, [{ ...descriptor('pkg.silent', [view('probe', BELOW, 'session')]), source: `
    export function register(registrar) { registrar.view('probe', {}); }` }], { refused: true });
  assert.equal(silent.registry.getSnapshot().errors.get('pkg.silent'), 'REGISTRATION_FAILED');
  // The earlier mount option made a view that waits for a targeted render instead of a ready notification.
  for (const [id, declaration] of [
    ['pkg.demand', "{ mount: 'onDemand' }"],
    ['pkg.lazy', "{ mount: 'lazy' }"],
    ['pkg.fonts', '{ fonts: [] }'],
    ['pkg.object', '{ styleSheet: {} }'],
    ['pkg.import', `{ styleSheet: '@import "other.css";' }`],
    ['pkg.font', `{ styleSheet: '@font-face { font-family: custom; }' }`],
    ['pkg.asset', `{ styleSheet: '.x { background: url(assets/missing.png); }' }`],
  ]) {
    const refused = await loadPage(t, [{ ...descriptor(id, [view('probe', BELOW, 'session')]), source: `
      export function register(registrar) {
        registrar.view('probe', ${declaration});
        registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'probe' });
      }` }], { refused: true });
    assert.equal(refused.registry.getSnapshot().errors.get(id), 'REGISTRATION_FAILED');
  }
  // A ready notification still goes to one declared view of the package.
  const stray = await loadPage(t, [{ ...descriptor('pkg.stray', [view('probe', BELOW, 'session')]), source: `
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'missing' });
    }` }], { refused: true });
  assert.equal(stray.registry.getSnapshot().errors.get('pkg.stray'), 'REGISTRATION_FAILED');
});

test('targeted renders register, update and clear instances from a real handler', async (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.lab', LAB_VIEWS), source: LAB_SOURCE }]);
  runtime.mountSlot('s1', META, { instanceKey: 'request-1' });
  runtime.mountSlot('s1', BELOW);
  runtime.mountSlot('', 'application.entry');
  runtime.mountSlot('', FOOTER);
  runtime.mountSlot('s1', BELOW);
  const { caller, signal } = mountView(runtime, page.registry, page.view('lab'), 's1');
  const { state } = page.plugins['pkg.lab'];
  const probe = (instanceKey) => ({ viewId: 'probe', instanceKey });
  const root = text('A');
  const at = (viewId, instanceKey, sessionId = '') => runtime.getInstance(
    `page:${[sessionId, slotOf(viewId), 'pkg.lab', instanceKey, viewId].join('|')}`);
  const slotOf = (viewId) => page.view(viewId).declaration.slot;

  state.requests.push(
    { root, target: probe('A') },
    { root, target: probe('B'), visibleWhen: { key: 'lab.show', default: true } },
    // A conversation view may also address the application scope.
    { root, target: { viewId: 'welcome', instanceKey: 'main' } },
    { root, target: { viewId: 'shared', instanceKey: 'one' } },
    // A reply-bound slot takes only a reply the conversation shows.
    { root, target: { viewId: 'note', instanceKey: 'request-1' } },
    { root, target: { viewId: 'note', instanceKey: 'request-9' } },
    // Drawing the same target again replaces its frame where it is.
    { root: text('A2'), target: probe('A') },
    { mode: 'clear', target: probe('A') },
    { mode: 'clear', target: probe('A') },
    // Every declared view of the calling package is an address.
    { root, target: { viewId: 'lab', instanceKey: 'A' } },
    { root, target: { viewId: 'missing', instanceKey: 'A' } },
  );
  await page.registry.ready(page.view('lab'), pageInvocation(caller, signal));
  assert.deepEqual(state.outcomes, [
    'ok', 'ok', 'ok', 'ok', 'ok', 'REPLY_REQUIRED', 'ok', 'ok', 'ok', 'ok', 'UNKNOWN_VIEW',
  ]);

  assert.equal(at('probe', 'A', 's1'), undefined, 'A was cleared');
  assert.equal(at('probe', 'B', 's1').frame.visibleWhen.default, true);
  assert.equal(at('welcome', 'main').target.scope, 'application');
  assert.equal(at('shared', 'one').target.scope, 'application');
  assert.equal(at('note', 'request-1', 's1').target.instanceKey, 'request-1');
  assert.equal(at('note', 'request-1', 's1').target.viewId, 'note', 'the target of the instance names the declared view');
  assert.equal(at('lab', 'A', 's1').page, 'chosen', 'an instance the package added under a key of its own is not the frame of the view');
  assert.equal(runtime.listPageInstances('s1').length, 3, 'probe B, the note of request-1 and lab A');
  assert.equal(runtime.listPageInstances('').length, 2);
  // A request without a target is for the view that received the call: it draws the frame of the view.
  state.requests.length = 0;
  state.requests.push({ root: text('own') });
  await page.registry.ready(page.view('lab'), pageInvocation(caller, signal));
  assert.equal(at('lab', 'lab', 's1').page, 'declared');
  assert.equal(at('lab', 'lab', 's1').frame.tree.props.value, 'own');
});

test('invalid render requests are refused and leave every frame as it was', async (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.lab', LAB_VIEWS), source: LAB_SOURCE }]);
  runtime.mountSlot('s1', BELOW);
  const { caller, signal } = mountView(runtime, page.registry, page.view('lab'), 's1');
  const { state } = page.plugins['pkg.lab'];
  const probe = (instanceKey) => ({ viewId: 'probe', instanceKey });
  const root = text('A');
  const refused = [
    // A clear takes an address and nothing else.
    { mode: 'clear', root },
    { mode: 'clear', visibleWhen: { key: 'lab.show', default: true } },
    { mode: 'clear', target: 'entry' },
    { mode: 'clear', target: { viewId: 'probe' } },
    // The early page API addressed the entry by a string; that stays refused.
    { root, target: 'entry' },
    { root, target: { viewId: 'probe' } },
    { root, target: { viewId: 'probe', instanceKey: 'A', slot: 'application.entry' } },
    // The visibility condition is the service binding or nothing.
    { root, target: probe('A'), visibleWhen: { key: 'lab.show' } },
    { root, target: probe('A'), visibleWhen: { key: ' ', default: true } },
    { root, target: probe('A'), visibleWhen: { key: 'lab.show', default: 'yes' } },
    // Unknown fields and modes are refused.
    { root, target: probe('A'), extra: true },
    { root, target: probe('A'), mode: 'merge' },
    { target: probe('A') },
    { root, target: probe('A'), schemaVersion: 2 },
  ];
  state.requests.push({ root, target: probe('A') });
  await page.registry.ready(page.view('lab'), pageInvocation(caller, signal));
  const key = keys(runtime, 's1', BELOW)[0];
  const before = runtime.getInstance(key);

  state.requests.length = 0;
  state.outcomes.length = 0;
  state.requests.push(...refused);
  // Content the slot does not take, and an action the package never registered.
  state.requests.push({ root: { component: 'Panel', props: { title: 'Not here' }, children: [root] }, target: probe('B') });
  state.requests.push({ root: { component: 'Button', props: { value: 'X' }, events: { 'ui.click': { id: 'never-registered' } } },
    target: probe('B') });
  await page.registry.ready(page.view('lab'), pageInvocation(caller, signal));
  assert.deepEqual(state.outcomes.slice(0, refused.length), Array(refused.length).fill(INPUT_EVENT));
  assert.match(state.outcomes[refused.length], /Panel is only allowed/);
  assert.match(state.outcomes[refused.length + 1], /Unregistered WebUI action/);
  assert.equal(runtime.getInstance(key), before, 'the refused requests did not touch the shown frame');
  assert.deepEqual(keys(runtime, 's1', BELOW), [key], 'and registered nothing');
});

test('a view addresses only the views of its own package and of a scope it is in', async (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const labSource = (ids, readyFor) => `
export const state = { outcomes: [], requests: [] };
export function register(registrar) {
  ${QUIET(ids)}
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    for (const request of state.requests) {
      try { await ops.ui.render(request); state.outcomes.push('ok'); }
      catch (error) { state.outcomes.push(error.code ?? error.message); }
    }
  }, { viewId: '${readyFor}' });
}`;
  const page = await loadPage(t, [
    { ...descriptor('pkg.one', [view('menu', 'task.function', 'application'), view('probe', FOOTER, 'application'),
      view('sessionProbe', BELOW, 'session')]),
      source: labSource(['probe', 'sessionProbe'], 'menu') },
    { ...descriptor('pkg.two', [view('lab', 'conversation.header.actions', 'session'), view('probe', FOOTER, 'application')]),
      source: labSource(['probe'], 'lab') },
  ]);
  const root = text('A');
  const lab = mountView(runtime, page.registry, page.view('lab', 'pkg.two'), 's1');
  runtime.mountSlot('', FOOTER);
  const labState = page.plugins['pkg.two'].state;
  labState.requests.push(
    { root, target: { viewId: 'sessionProbe', instanceKey: 'A' } },
    { root, target: { viewId: 'probe', instanceKey: 'A' } },
  );
  await page.registry.ready(page.view('lab', 'pkg.two'), pageInvocation(lab.caller, lab.signal));
  assert.deepEqual(labState.outcomes, ['UNKNOWN_VIEW', 'ok']);
  assert.deepEqual(runtime.listPageInstances('').map((instance) => instance.target.packageId), ['pkg.two']);

  const menu = mountView(runtime, page.registry, page.view('menu', 'pkg.one'));
  const menuState = page.plugins['pkg.one'].state;
  menuState.requests.push(
    { root, target: { viewId: 'sessionProbe', instanceKey: 'A' } },
    { root, target: { viewId: 'probe', instanceKey: 'A' } },
  );
  await page.registry.ready(page.view('menu', 'pkg.one'), pageInvocation(menu.caller, menu.signal));
  assert.deepEqual(menuState.outcomes, ['SESSION_REQUIRED', 'ok'], 'an application view cannot reach a conversation');
  assert.deepEqual(runtime.listPageInstances('').map((instance) => instance.target.packageId), ['pkg.two', 'pkg.one']);
});

test('a settings target is registered only under a key the package declared for a settings item', async (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const item = (instanceKey) => view('item', 'application.settings', 'application', { instanceKey });
  const source = `
export const state = { outcomes: [], requests: [] };
export function register(registrar) {
  ${QUIET(['item'])}
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    for (const request of state.requests) {
      try { await ops.ui.render(request); state.outcomes.push('ok'); }
      catch (error) { state.outcomes.push(error.code ?? error.message); }
    }
  }, { viewId: 'menu' });
}`;
  const page = await loadPage(t, [
    { ...descriptor('pkg.one', [view('menu', 'task.function', 'application'), item('density')]), source },
    { ...descriptor('pkg.two', [item('language')]), source: `export function register(registrar) {
  ${QUIET(['item'])}
}` },
  ]);
  const menu = mountView(runtime, page.registry, page.view('menu', 'pkg.one'));
  // The settings page shows the item of the package, so the view of the item is shown too.
  mountView(runtime, page.registry, page.view('item', 'pkg.one'));
  const { state } = page.plugins['pkg.one'];
  const root = text('Compact');
  const at = (packageId, instanceKey) => `page:|application.settings|${packageId}|${instanceKey}|item`;
  state.requests.push(
    // The settings page shows an item under its declared key; another key could never be shown.
    { root, target: { viewId: 'item', instanceKey: 'anything' } },
    { mode: 'clear', target: { viewId: 'item', instanceKey: 'anything' } },
    // A key another package declared is not one of this package's items either.
    { root, target: { viewId: 'item', instanceKey: 'language' } },
    { root, target: { viewId: 'item', instanceKey: 'density' } },
  );
  await page.registry.ready(page.view('menu', 'pkg.one'), pageInvocation(menu.caller, menu.signal));
  assert.deepEqual(state.outcomes, ['SETTINGS_ITEM_REQUIRED', 'SETTINGS_ITEM_REQUIRED', 'SETTINGS_ITEM_REQUIRED', 'ok']);
  assert.equal(runtime.getInstance(at('pkg.one', 'density')).frame.tree.props.value, 'Compact');
  assert.equal(runtime.listPageInstances('').length, 0, 'the frame at the declared key of the item is no registration');
});

test('a click on an instance reaches its package as that instance, which can redraw or remove itself',
  async (t) => {
    const runtime = createWebUIRuntime({ catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    const page = await loadPage(t, [{ ...descriptor('pkg.lab', [view('lab', 'conversation.header.actions', 'session'),
      view('probe', BELOW, 'session')]), source: `
export const calls = [];
const card = (label) => ({ component: 'Box', props: { direction: 'row' }, children: [
  { component: 'Text', props: { value: label } },
  { component: 'Button', props: { value: 'Ping' }, events: { 'ui.click': { id: 'card', args: { action: 'ping' } } } },
  { component: 'Button', props: { value: 'Update' }, events: { 'ui.click': { id: 'card', args: { action: 'update' } } } },
  { component: 'Button', props: { value: 'Remove' }, events: { 'ui.click': { id: 'card', args: { action: 'remove' } } } },
] });
export function register(registrar) {
  ${QUIET(['probe'])}
  registrar.registerEventHandler('ui.ready', (_event, ops) =>
    ops.ui.render({ target: { viewId: 'probe', instanceKey: 'A' }, root: card('A') }), { viewId: 'lab' });
  registrar.registerEventHandler('ui.click', async ({ input }, ops) => {
    calls.push({ action: input.args.action,
      identity: Object.fromEntries(Object.entries(ops.page).filter(([name, value]) => name !== 'signal' && value !== undefined)) });
    // Without a target the request is for the instance that was clicked.
    if (input.args.action === 'update') await ops.ui.render({ root: card('A updated') });
    else if (input.args.action === 'remove') await ops.ui.render({ mode: 'clear' });
  }, { actionId: 'card' });
}` }]);
    runtime.mountSlot('s1', BELOW);
  const { caller, signal } = mountView(runtime, page.registry, page.view('lab'), 's1');
    await page.registry.ready(page.view('lab'), pageInvocation(caller, signal));
    const key = keys(runtime, 's1', BELOW)[0];
    const nodeKey = (snapshot, label) =>
      [...snapshot.frame.tree.children].find((node) => node.props.value === label).key;
    const callback = (snapshot, label) =>
      runtime.bindPageNode(key, snapshot.localFrameId, nodeKey(snapshot, label), () => true);

    // A callback lives once the frame is on screen, as for a service frame.
    let binding = callback(runtime.getInstance(key), 'Ping');
    assert.equal((await binding.emit('ui.click', {})).status, 'inactive');
    const first = runtime.getInstance(key);
    runtime.reportDisplayed(key, first.revision, first.localFrameId);
    assert.equal((await binding.emit('ui.click', {})).status, 'sent');
    assert.deepEqual(page.plugins['pkg.lab'].calls, [{
      action: 'ping', identity: { locale: 'en', sessionId: 's1', scope: 'session', instanceKey: 'A', viewId: 'probe' },
    }]);

    // The handler replaces the frame of the instance that was clicked; that frame's callbacks end with it.
    binding = callback(first, 'Update');
    assert.equal((await binding.emit('ui.click', {})).status, 'stale');
    const second = runtime.getInstance(key);
    assert.equal(second.revision, first.revision + 1);
    assert.equal(second.lifetimeId, first.lifetimeId, 'the same instance, not a new one');
    assert.equal(page.plugins['pkg.lab'].calls[1].action, 'update');
    assert.equal((await callback(first, 'Update').emit('ui.click', {})).status, 'inactive',
      'the frame of that callback is gone');

    binding = callback(second, 'Remove');
    runtime.reportDisplayed(key, second.revision, second.localFrameId);
    assert.equal((await binding.emit('ui.click', {})).status, 'stale');
    assert.equal(runtime.getInstance(key), undefined, 'a clear from inside the instance removes it');
    assert.equal((await binding.emit('ui.click', {})).status, 'inactive');
    assert.equal(runtime.listPageInstances('s1').length, 0);
  });

test('two views of one package keep apart instances with the same key in the same slot', async (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.twin', [view('lab', 'conversation.header.actions', 'session'),
    view('probe', BELOW, 'session'), view('twin', BELOW, 'session')]), source: `
export const calls = [];
const card = (view, note) => ({ component: 'Box', props: { direction: 'row' }, children: [
  { component: 'Text', props: { value: view + ' ' + note } },
  { component: 'Button', props: { value: 'Ping ' + view }, events: { 'ui.click': { id: 'card', args: { view } } } },
] });
export function register(registrar) {
  ${QUIET(['probe', 'twin'])}
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    // Both views use the same instance key on purpose.
    for (const id of ['probe', 'twin']) await ops.ui.render({ target: { viewId: id, instanceKey: 'A' }, root: card(id, 'v1') });
  }, { viewId: 'lab' });
  registrar.registerEventHandler('ui.click', async ({ input }, ops) => {
    const identity = Object.fromEntries(Object.entries(ops.page)
      .filter(([name, value]) => name !== 'signal' && value !== undefined));
    calls.push({ view: input.args.view, identity });
    await ops.ui.render({ root: card(input.args.view, 'clicked') });
  }, { actionId: 'card' });
}` }]);
  runtime.mountSlot('s1', BELOW);
  const { caller, signal } = mountView(runtime, page.registry, page.view('lab'), 's1');
  await page.registry.ready(page.view('lab'), pageInvocation(caller, signal));
  const keyOf = (viewId) => `page:s1|${BELOW}|pkg.twin|A|${viewId}`;
  const targetOf = (viewId) => ({ sessionId: 's1', slotId: BELOW, packageId: 'pkg.twin', instanceKey: 'A', source: 'page', viewId });
  const instance = (viewId) => runtime.getInstance(keyOf(viewId));
  const title = (viewId) => instance(viewId).frame.tree.children[0].props.value;
  // The same card the package builds, supplied by the test.
  const card = (view, note) => ({ component: 'Box', props: { direction: 'row' }, children: [
    { component: 'Text', props: { value: view + ' ' + note } },
    { component: 'Button', props: { value: 'Ping ' + view }, events: { 'ui.click': { id: 'card', args: { view } } } },
  ] });
  assert.deepEqual(keys(runtime, 's1', BELOW), [keyOf('probe'), keyOf('twin')], 'two instances, one for each declared view');
  assert.equal(title('probe'), 'probe v1');
  assert.equal(title('twin'), 'twin v1');

  // A frame for one view replaces that instance only.
  targeted(runtime, targetOf('probe'), card('probe', 'v2'));
  assert.equal(title('probe'), 'probe v2');
  assert.equal(instance('twin').revision, 1, 'the other view kept its frame and its revision');

  // A click reaches the handler as the instance of the view that was clicked.
  const ping = async (viewId) => {
    const snapshot = instance(viewId);
    const node = [...snapshot.frame.tree.children].find((child) => child.component === 'Button');
    const binding = runtime.bindPageNode(keyOf(viewId), snapshot.localFrameId, node.key, () => true);
    runtime.reportDisplayed(keyOf(viewId), snapshot.revision, snapshot.localFrameId);
    return (await binding.emit('ui.click', {})).status;
  };
  assert.equal(await ping('probe'), 'stale', 'the handler replaced the frame the click belonged to');
  assert.equal(await ping('twin'), 'stale');
  assert.deepEqual(page.plugins['pkg.twin'].calls, [
    { view: 'probe', identity: { locale: 'en', sessionId: 's1', scope: 'session', instanceKey: 'A', viewId: 'probe' } },
    { view: 'twin', identity: { locale: 'en', sessionId: 's1', scope: 'session', instanceKey: 'A', viewId: 'twin' } },
  ]);

  // Clearing one leaves the other registered, shown and clickable.
  clear(runtime, targetOf('probe'));
  assert.deepEqual(keys(runtime, 's1', BELOW), [keyOf('twin')]);
  assert.equal(title('twin'), 'twin clicked');
  assert.equal(await ping('twin'), 'stale');
  assert.equal(runtime.listPageInstances('s1').length, 1);
});

test('a handler still running when its instance is removed cannot bring it back', async (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.lab', [view('lab', 'conversation.header.actions', 'session'),
    view('probe', BELOW, 'session')]), source: `
export const gate = { release: null };
export const outcomes = [];
export function register(registrar) {
  ${QUIET(['probe'])}
  registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({
    target: { viewId: 'probe', instanceKey: 'A' }, root: { component: 'Button', props: { value: 'Wait' },
      events: { 'ui.click': { id: 'wait' } } } }), { viewId: 'lab' });
  registrar.registerEventHandler('ui.click', async (_event, ops) => {
    await new Promise((resolve) => { gate.release = resolve; });
    try { await ops.ui.render({ root: { component: 'Text', props: { value: 'late' } } }); outcomes.push('rendered'); }
    catch (error) { outcomes.push(error.name); }
  }, { actionId: 'wait' });
}` }]);
  const plugin = page.plugins['pkg.lab'];
  runtime.mountSlot('s1', BELOW);
  const { caller, signal } = mountView(runtime, page.registry, page.view('lab'), 's1');
  await page.registry.ready(page.view('lab'), pageInvocation(caller, signal));
  const key = keys(runtime, 's1', BELOW)[0];
  const snapshot = runtime.getInstance(key);
  runtime.reportDisplayed(key, snapshot.revision, snapshot.localFrameId);
  const click = runtime.bindPageNode(key, snapshot.localFrameId, '0', () => true).emit('ui.click', {});
  while (!plugin.gate.release) await new Promise((resolve) => setTimeout(resolve, 0));
  clear(runtime, { sessionId: 's1', slotId: BELOW, packageId: 'pkg.lab', instanceKey: 'A',
    source: 'page', viewId: 'probe' });
  assert.equal(runtime.getInstance(key), undefined, 'removed while the handler waits');
  plugin.gate.release();
  assert.equal((await click).status, 'stale');
  assert.deepEqual(plugin.outcomes, ['AbortError']);
  assert.equal(keys(runtime, 's1', BELOW).length, 0, 'the finished handler did not register the instance again');
});

// ---- The hosts: the slot under the input box, the entry dialog and a settings item ----

function installDom(t) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/', virtualConsole: new VirtualConsole() });
  dom.window.HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', ''); };
  dom.window.HTMLDialogElement.prototype.close = function () { this.removeAttribute('open'); };
  const globals = {
    window: dom.window, document: dom.window.document, navigator: dom.window.navigator, location: dom.window.location,
    Element: dom.window.Element, HTMLElement: dom.window.HTMLElement, SVGElement: dom.window.SVGElement,
    Node: dom.window.Node, MutationObserver: dom.window.MutationObserver,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    requestAnimationFrame: (callback) => setTimeout(callback, 0), cancelAnimationFrame: (id) => clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const previous = new Map();
  for (const [name, value] of Object.entries(globals)) {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const cleanups = [];
  // Roots unmount while the document and the act environment still exist.
  t.after(async () => {
    // Each root leaves before the next test starts; a render in flight would keep the act scope open.
    for (const cleanup of cleanups.reverse()) await cleanup();
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  });
  return { window: dom.window, defer: (cleanup) => cleanups.push(cleanup) };
}

test('scoped animations distinguish shorthand keywords from names when variables defer CSS parsing', async (t) => {
  installDom(t);
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [
    {
      ...descriptor('pkg.motion', [view('motion', BELOW, 'session')]),
      source: `
        export function register(registrar) {
          registrar.view('motion', {styleSheet: \`
            @keyframes linear { from { opacity: 0; } }
            @keyframes infinite { from { opacity: 0; } }
            @keyframes fade { from { opacity: 0; } }
            .idle { animation: var(--duration) linear 1s; }
            .loop { animation: fade var(--duration, 1s) linear infinite; }
            .pair { animation: var(--duration) linear linear, fade 2s linear; }
            .timing { animation: fade 1s var(--timing, linear); }
            .steps { animation: steps(3) var(--duration) linear; }
            .count { animation: 2 var(--duration) infinite; }
            .named { animation-name: var(--name, linear), infinite; }
          \`});
          registrar.registerEventHandler('ui.ready', () => {}, {viewId:'motion'});
        }`,
    },
  ]);
  const mount = mountView(runtime, page.registry, page.view('motion'), 's1');
  t.after(() => mount.unmount());
  renderPage({ root: text('Motion') }, mount.caller);
  const scope = runtime.getInstance(webUIInstanceKey(mount.target)).styleScope.split(' ')[0];
  const css = document.head.querySelector('style').textContent;
  const linear = scope + '-animation-0';
  const infinite = scope + '-animation-1';
  const fade = scope + '-animation-2';
  assert.ok(css.includes('animation: var(--duration) linear 1s;'));
  assert.ok(css.includes(`animation: ${fade} var(--duration, 1s) linear infinite;`));
  assert.ok(css.includes(`animation: var(--duration) linear ${linear}, ${fade} 2s linear;`));
  assert.ok(css.includes(`animation: ${fade} 1s var(--timing, linear);`));
  assert.ok(css.includes(`animation: steps(3) var(--duration) ${linear};`));
  assert.ok(css.includes(`animation: 2 var(--duration) ${infinite};`));
  assert.ok(css.includes(`animation-name: var(--name, ${linear}), ${infinite};`));
});

test('styles belong to the target activation and view until its last instance leaves', async (t) => {
  installDom(t);
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const source = `
    export function register(registrar) {
      registrar.view('source', {styleSheet: '.source { padding: 12px; }'});
      registrar.view('target', {styleSheet: \`
        @keyframes appear { from { opacity: 0; } to { opacity: 1; } }
        @media (min-width: 1px) {
          .box { & .item, &:hover::after { animation: appear 1s; background: url(./assets/icon.png); } }
        }
        .first , .last { padding: 1px; }
        .set { background-image: image-set("assets/low.png" 1x, url("assets/icon.png") type("image/png") 2x); }
        .fallback { animation: var(--animation-name, appear) 1s; }
        :scope + button { position: fixed !important; }
      \`});
      for(const viewId of ['source','target']) registrar.registerEventHandler('ui.ready', () => {}, {viewId});
    }`;
  const page = await loadPage(
    t,
    ['pkg.one', 'pkg.two'].map((id) => ({
      ...descriptor(id, [
        view('source', BELOW, 'session'),
        view('target', 'conversation.input.above', 'session'),
      ]),
      resources: ['assets/index.js', 'assets/icon.png', 'assets/low.png'],
      source,
    })),
  );
  const mount = (pkg, id) => mountView(runtime, page.registry, page.view(id, pkg), 's1');
  const owner = mount('pkg.one', 'source');
  const a = mount('pkg.one', 'target');
  const b = mount('pkg.two', 'target');
  const root = {
    component: 'Button',
    props: { className: 'item', style: { position: 'fixed' }, styles: { icon: { zIndex: 2 } } },
  };
  const styles = () => [...document.head.querySelectorAll('style')].map((s) => s.textContent);
  const scope = (instance) => runtime.getInstance(webUIInstanceKey(instance.target)).styleScope.split(' ')[0];
  assert.equal(styles().length, 0);
  renderPage({ root }, a.caller);
  renderPage({ root }, b.caller);
  const other = { viewId: 'target', instanceKey: 'another' };
  renderPage({ root, target: other }, owner.caller);
  assert.equal(styles().length, 2);
  assert.notEqual(scope(a), scope(b));
  for (const instance of [a, b]) {
    const css = styles().find((text) => text.includes(scope(instance) + '-animation-0'));
    assert.ok(css.includes('animation: ' + scope(instance) + '-animation-0'));
    assert.ok(css.includes('/packages/' + instance.target.packageId + '/1.0.0/assets/icon.png'));
    assert.ok(css.includes('.box .item:where('));
    assert.ok(css.includes('::after'));
    assert.ok(css.includes('button:where('));
    assert.ok(css.includes('.first:where('));
    assert.ok(css.includes('/packages/' + instance.target.packageId + '/1.0.0/assets/low.png'));
    assert.ok(css.includes('type("image/png")'));
    assert.ok(css.includes('var(--animation-name, ' + scope(instance) + '-animation-0)'));
  }
  assert.throws(() =>
    renderPage({ root: { component: 'Button', props: { styles: { body: { color: 'red' } } } } }, a.caller),
  );
  assert.throws(() => renderPage({ root: { component: 'Button', part: 'item' } }, a.caller));
  for (const props of [{ className: 'item ' + scope(b) }, { classNames: { content: scope(b) } }]) {
    assert.throws(() => renderPage({ root: { component: 'Button', props } }, a.caller));
  }
  renderPage({ mode: 'clear' }, a.caller);
  assert.equal(styles().length, 2);
  renderPage({ mode: 'clear', target: other }, owner.caller);
  assert.equal(styles().length, 1);
  const previous = scope(b);
  await loadPage(
    t,
    [
      {
        ...descriptor('pkg.two', [view('target', 'conversation.input.above', 'session')]),
        version: '1.0.1',
        source: `export function register(registrar) {
          registrar.view('target', { styleSheet: '.next { display: block; }' });
          registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'target' });
        }`,
      },
    ],
    { registry: page.registry },
  );
  assert.equal(styles().length, 0);
  const replacement = mount('pkg.two', 'target');
  renderPage({ root }, replacement.caller);
  assert.notEqual(scope(replacement), previous);
  assert.equal(styles().length, 1);
  assert.ok(styles()[0].includes('.next'));
  page.registry.dispose();
  assert.equal(styles().length, 0);
});

async function until(predicate, message) {
  for (let round = 0; round < 400 && !predicate(); round++) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
  }
  assert.ok(predicate(), message);
}

async function mountTree(dom, tree) {
  const root = createRoot(document.getElementById('root'));
  await act(async () => root.render(tree));
  dom.defer(async () => { await act(async () => root.unmount()); });
  return { container: document.getElementById('root') };
}

async function pageI18n() {
  const i18n = i18next.createInstance();
  await i18n.init({ lng: 'en', resources: { en: { translation: {} } } });
  return i18n;
}

const buttonIn = (scope, label) => [...scope.querySelectorAll('button')].find((node) => node.textContent === label);

test('decorating the session list does not subscribe a package to inactive conversations', async (t) => {
  await loadPage(
    t,
    [
      {
        ...descriptor('pkg.list', [view('badge', 'conversation.list.item.prefix', 'session')]),
        source: `export function register(registrar){
      registrar.view('badge',{});
      registrar.registerEventHandler('ui.ready',()=>{},{viewId:'badge'});
      registrar.registerWsEventHandler('chat.delta',()=>{},{viewId:'badge'});
    }`,
      },
    ],
    { refused: true },
  ).then((page) => assert.ok(page.registry.getSnapshot().errors.has('pkg.list')));
});

test('conversation rows own the two page decorations and never notify a service', async (t) => {
  const dom = installDom(t);
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const slots = ['prefix', 'suffix'].map((id) => view(id, 'conversation.list.item.' + id, 'session'));
  const page = await loadPage(t, [
    {
      ...descriptor('pkg.rows', slots),
      source: `
    export const seen=[];
    export function register(registrar) {
      for (const viewId of ['prefix','suffix']){
        registrar.view(viewId,{});
        registrar.registerEventHandler('ui.ready',({input},ops)=>{
          const row=input.session;
          seen.push([viewId,ops.page.sessionId,row]);
          if(!row.pinned && !row.processing) return;
          return ops.ui.render({root:{component:'Icon',props:{name:viewId==='prefix'?'plus':'check','aria-label':row.sessionId}}});
        },{viewId});
      }
    }`,
    },
  ]);
  const i18n = await pageI18n();
  let update;
  function Rows() {
    const [busy, setBusy] = useState(false);
    update = setBusy;
    return ['s1', 's2'].map((id) =>
      createElement(
        'section',
        { key: id, id },
        ...['prefix', 'suffix'].map((position) =>
          createElement(host.ConversationDecoration, {
            position,
            key: position,
            session: {
              session_id: id,
              mode: 'team',
              project_id: 'project',
              work_mode: 'code',
              pinned: id === 's1',
              user_id: 'private',
              project_dir: '/secret',
            },
            processing: id === 's2' && busy,
          }),
        ),
      ),
    );
  }
  const tree = createElement(
    WebUIExtensionRoot,
    { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(
      I18nextProvider,
      { i18n },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Rows)),
    ),
  );
  const { container } = await mountTree(dom, tree);
  const icons = (id) =>
    [...container.querySelectorAll('#' + id + ' [data-testid="webui-icon"]')].map((icon) => [
      icon.dataset.variant,
      icon.getAttribute('aria-label'),
    ]);
  await until(() => icons('s1').length === 2 && page.plugins['pkg.rows'].seen.length === 4, 'initial row decorations');
  assert.deepEqual(icons('s1'), [
    ['plus', 's1'],
    ['check', 's1'],
  ]);
  assert.deepEqual(icons('s2'), []);
  for (const [, id, row] of page.plugins['pkg.rows'].seen) {
    assert.equal(id, row.sessionId);
    assert.equal(row.workMode, 'code');
    assert.deepEqual(Object.keys(row).sort(), [
      'mode',
      'pinned',
      'processing',
      'projectId',
      'scheduled',
      'sessionId',
      'type',
      'workMode',
    ]);
  }
  await act(async () => update(true));
  await until(() => icons('s2').length === 2, 'processing row draws both icons');
  assert.deepEqual(icons('s2'), [
    ['plus', 's2'],
    ['check', 's2'],
  ]);
  await act(async () => update(false));
  assert.deepEqual(icons('s2'), []);
  assert.equal(icons('s1').length, 2);
  assert.equal(transport.dispatches.length, 0);
  const local = createProtocolPipeline(componentCatalog, undefined, 'page');
  const remote = createProtocolPipeline(componentCatalog);
  for (const item of slots) {
    const frame = serviceFrame(serviceTarget(item.slot, item.id, 's1'));
    const root = { component: 'Image', props: { src: '/picture.png', preview: false } };
    assert.equal(local.processRenderFrame({ ...frame, root }).ok, true);
    assert.equal(remote.processRenderFrame({ ...frame, root }).ok, false);
    for (const bad of [
      text('title'),
      { component: 'Button' },
      { component: 'Image', props: { src: '/picture.png' } },
      { ...root, events: { 'ui.click': { id: 'bad' } } },
    ]) {
      assert.equal(local.processRenderFrame({ ...frame, root: bad }).ok, false);
    }
  }
});

test('page appearances verify every asset before replacing parts and withdraw on unmount', async (t) => {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [
    {
      ...descriptor('pkg.appearance', [view('theme', 'application.appearance', 'application')]),
      resources: ['assets/index.js', 'assets/picture.svg'],
      source: `
    export const rejected=[];
    export function register(registrar){
      registrar.view('theme',{});
      registrar.registerEventHandler('ui.ready',async(_,ops)=>{
        const src=ops.assets.url('assets/picture.svg');
        await ops.appearance.apply({
          colors:{surfaces:{sidebar:{backgroundImage:'url("'+src+'")'},newConversation:{backgroundColor:'red'}}},
          identity:{name:''},welcome:{default:{zh:'你好',en:'Hello'}},mascot:{src,hoverSrc:src,hoverMs:30000,playOn:'enter'},
          replyAvatar:{done:src},subagentAvatar:{default:src},teamMemberAvatars:[{role:'leader',default:src}]
        });
        const other='/extension-assets/another/pkg/icon.svg';
        for(const change of [{colors:{surfaces:{sidebar:{backgroundImage:'url('+other+')'}}}},{replyAvatar:{default:other}},
          {teamMemberAvatars:[{memberId:'worker',default:other}]},{subagentAvatar:{running:other}}]){
          try{await ops.appearance.apply(change);}catch{rejected.push(true);}
        }
      },{viewId:'theme'});
    }`,
    },
  ]);
  let remove;
  function Theme() {
    const [active, setActive] = useState(true);
    remove = () => setActive(false);
    return active
      ? createElement(WebUIExtensionSlot, { slot: 'application.appearance', scope: 'application', mountOnly: true })
      : null;
  }
  await mountTree(
    dom,
    createElement(
      WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(
        I18nextProvider,
        { i18n: await pageI18n() },
        createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Theme)),
      ),
    ),
  );
  await until(() => page.plugins['pkg.appearance'].rejected.length === 4, 'foreign assets refused');
  const parts = runtime.getAppearance().parts;
  assert.equal(parts.identity.value.name, '', 'an empty brand name is kept as declared');
  assert.equal(parts.welcome.value.default.en, 'Hello');
  assert.equal(parts.mascot.value.hoverMs, 30000);
  assert.equal(parts.teamMemberAvatars.value[0].role, 'leader');
  assert.ok(parts.colors.value.surfaces.sidebar.backgroundImage.includes(parts.replyAvatar.value.done));
  await act(async () => remove());
  assert.equal(runtime.getAppearance(), null);
});

const CARDS_SOURCE = `
export const log = [];
const button = (value, action) => ({ component: 'Button', props: { value }, events: { 'ui.click': { id: 'lab', args: { action } } } });
const card = (key, note) => ({ component: 'Box', props: { direction: 'row', gap: 'sm' }, children: [
  { component: 'Text', props: { value: key + ' ' + note } },
  { component: 'Button', props: { value: 'Ping ' + key }, events: { 'ui.click': { id: 'card', args: { key } } } },
] });
export function register(registrar) {
  ${QUIET(['probe'])}
  registrar.registerEventHandler('ui.ready', (_event, ops) => {
    log.push('ready');
    return ops.ui.render({ root: { component: 'Box', props: { direction: 'row', wrap: true }, children: [
      button('Add A', 'addA'), button('Add B', 'addB'), button('Update A', 'updateA'), button('Remove A', 'removeA'),
      button('Add hidden', 'addHidden'),
      { component: 'Switch', props: { preference: { key: 'lab.show', default: true }, ariaLabel: 'Show hidden card' } },
    ] } });
  }, { viewId: 'lab' });
  registrar.registerEventHandler('ui.click', async ({ input }, ops) => {
    const probe = (instanceKey) => ({ viewId: 'probe', instanceKey });
    const actions = {
      addA: () => ops.ui.render({ target: probe('A'), root: card('A', 'v1') }),
      addB: () => ops.ui.render({ target: probe('B'), root: card('B', 'v1') }),
      updateA: () => ops.ui.render({ target: probe('A'), root: card('A', 'v2') }),
      removeA: () => ops.ui.render({ target: probe('A'), mode: 'clear' }),
      addHidden: () => ops.ui.render({ target: probe('H'), root: card('H', 'pref'), visibleWhen: { key: 'lab.show', default: true } }),
    };
    if (actions[input.args.action]) await actions[input.args.action]();
  }, { actionId: 'lab' });
  registrar.registerEventHandler('ui.click', async ({ input }, ops) => {
    log.push('ping ' + input.args.key);
    await ops.ui.render({ root: card(input.args.key, 'clicked') });
  }, { actionId: 'card' });
}`;

async function mountCards(t) {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.cards', [view('lab', 'conversation.header.actions', 'session'),
    view('probe', BELOW, 'session')]), source: CARDS_SOURCE }]);
  const host = (slotId, testId) => createElement('section', { 'data-testid': testId },
    createElement(WebUIHost, { slotId, sessionId: 's1' }));
  const tree = createElement(WebUIExtensionRoot, { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        host('conversation.header.actions', 'header'), host(BELOW, 'below'))));
  const mounted = await mountTree(dom, tree);
  const container = mounted.container;
  const header = () => container.querySelector('[data-testid="header"]');
  const click = async (label) => {
    await until(() => buttonIn(header(), label), `the lab should offer "${label}"`);
    await act(async () => buttonIn(header(), label).click());
  };
  await until(() => buttonIn(header(), 'Add A'), 'the lab should draw its controls');
  const cards = () => [...container.querySelectorAll('[data-testid="below"] [data-testid="webui-host-instance"]')];
  return { window: dom.window, runtime, plugin: page.plugins['pkg.cards'], container, header, click, cards };
}

test('two cards live under the input box: updating A keeps both, removing A leaves a clickable B', async (t) => {
  const page = await mountCards(t);
  const texts = () => page.cards().map((node) => node.textContent);
  assert.deepEqual(texts(), []);
  await page.click('Add A');
  assert.deepEqual(texts(), ['A v1Ping A']);
  await page.click('Add B');
  assert.deepEqual(texts(), ['A v1Ping A', 'B v1Ping B']);
  await page.click('Update A');
  assert.deepEqual(texts(), ['A v2Ping A', 'B v1Ping B'], 'updating A redraws that instance only');
  assert.equal(page.runtime.getScopeSnapshot('s1', BELOW).instanceKeys.length, 2);

  await page.click('Remove A');
  assert.deepEqual(texts(), ['B v1Ping B']);
  assert.equal(page.runtime.getScopeSnapshot('s1', BELOW).instanceKeys.length, 1);
  await until(() => buttonIn(page.cards()[0], 'Ping B'), 'B keeps its button');
  await act(async () => buttonIn(page.cards()[0], 'Ping B').click());
  await until(() => texts()[0] === 'B clickedPing B', 'the click on B reaches its package and B shows the result');
  assert.deepEqual(page.plugin.log.filter((entry) => typeof entry === 'string'), ['ready', 'ping B']);
});

test('the instances of a slot leave with the host of the slot, and the package submits them again on the next ready',
  async (t) => {
    const dom = installDom(t);
    const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    // The package keeps what it showed in the slot, and its view of the slot submits it again when notified.
    const page = await loadPage(t, [{ ...descriptor('pkg.weather', [view('sidebar', FOOTER, 'application')]), source: `
export const log = [];
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    log.push('ready');
    // The instance the package added, and then the frame of the view itself.
    await ops.ui.render({ target: { viewId: 'sidebar', instanceKey: 'detail' },
      root: { component: 'Text', props: { value: 'detail' } } });
    return ops.ui.render({ root: { component: 'Text', props: { value: 'weather ' + log.length } } });
  }, { viewId: 'sidebar' });
}` }]);
    const i18n = await pageI18n();
    // The page stays; only the host of the slot comes and goes.
    let showHost;
    function Page() {
      const [shown, setShown] = useState(true);
      showHost = setShown;
      return shown ? createElement(WebUIHost, { slotId: FOOTER, sessionId: '' }) : null;
    }
    const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(I18nextProvider, { i18n },
        createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Page)))));
    const shown = () => [...mounted.container.querySelectorAll('[data-testid="webui-host-instance"]')]
      .map((node) => node.textContent);
    const own = ownTarget(page.view('sidebar'));
    const detail = { ...own, instanceKey: 'detail' };

    await until(() => shown().length === 2, 'the package adds an instance and the view draws its frame');
    assert.deepEqual(shown(), ['detail', 'weather 1']);
    assert.equal(runtime.getInstance(webUIInstanceKey(own)).page, 'declared');
    assert.equal(runtime.getInstance(webUIInstanceKey(detail)).page, 'chosen');

    // The host of the slot leaves: both instances leave with it, as a service frame would.
    await act(async () => showHost(false));
    assert.equal(runtime.getInstance(webUIInstanceKey(own)), undefined, 'the frame of the view leaves with the slot');
    assert.equal(runtime.getInstance(webUIInstanceKey(detail)), undefined, 'the added instance leaves with the slot too');
    assert.equal(runtime.listPageInstances('').length, 0);

    // The host returns: the view is notified again, and the package submits both again.
    await act(async () => showHost(true));
    await until(() => shown().length === 2, 'the package submits its instances again when the slot returns');
    assert.deepEqual(shown(), ['detail', 'weather 2']);
    assert.deepEqual(page.plugins['pkg.weather'].log, ['ready', 'ready']);
  });

test('draft views write only to the mounted editor and never notify the server', async (t) => {
  const dom = installDom(t);
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const actions = 'conversation.input.footer.actions';
  const views = [
    view('tasks', BELOW, 'draft'),
    view('tools', actions, 'draft'),
    view('chat', BELOW, 'session'),
    view('app', FOOTER, 'application'),
  ];
  const page = await loadPage(t, [
    {
      ...descriptor('pkg.draft', views),
      source: `
export const calls = [];
export const errors = [];
export let resume;
const button = value => ({ component: 'Button', props: { value }, events: { 'ui.click': { id: 'write' } } });
export function register(registrar) {
  for (const id of ['tasks', 'tools', 'chat', 'app']) {
    registrar.view(id, {});
    registrar.registerEventHandler('ui.ready', async (_, ops) => {
      calls.push([id, ops.page.scope, ops.page.sessionId, ops.page.workMode]);
      if (id === 'app') return;
      if (id === 'tools') {
        await ops.ui.render({ target: { viewId: 'tasks', instanceKey: 'filled' }, root: button('prefill') });
      }
      await ops.ui.render({ root: button(id) });
      if (id === 'tasks') {
        await ops.ui.render({ target: { viewId: 'app', instanceKey: 'external' }, root: button('external') });
        await ops.ui.render({ target: { viewId: 'tools', instanceKey: 'other' }, root: button('other') });
      }
      if (id !== 'tools') {
        const viewId = id === 'tasks' ? 'chat' : 'tasks';
        try { await ops.ui.render({ target: { viewId, instanceKey: 'other' }, root: button('bad') }); }
        catch (error) { errors.push(error.code); }
      }
    }, { viewId: id });
  }
  registrar.registerEventHandler('ui.click', async (_, ops) => {
    if (ops.page.viewId === 'tasks' && ops.page.workMode === 'code') await new Promise(resolve => { resume = resolve; });
    if (ops.page.viewId === 'tasks' && ops.page.instanceKey === 'tasks' && ops.page.workMode === 'work') {
      await ops.ui.render({ target: { viewId: 'tasks', instanceKey: 'filled' }, root: button('redrawn') });
    }
    if (ops.page.viewId === 'tools' && ops.page.instanceKey === 'tools') {
      await ops.ui.render({ target: { viewId: 'tasks', instanceKey: 'tasks' }, root: button('updated') });
    }
    try { await ops.conversationInput.setDraft('write ' + ops.page.workMode); }
    catch { errors.push('unavailable'); }
  }, { actionId: 'write' });
}`,
    },
  ]);
  const plugin = page.plugins['pkg.draft'];
  const edits = [];
  let navigate;
  function Page() {
    const [mode, setMode] = useState('work');
    navigate = setMode;
    const props = { scope: 'draft', workMode: mode };
    return createElement(
      Fragment,
      null,
      createElement(WebUIHost, { slotId: FOOTER }),
      mode === 'session'
        ? createElement(WebUIHost, { slotId: BELOW, sessionId: 's1' })
        : createElement(
            Fragment,
            { key: mode },
            createElement(WebUIHost, { slotId: BELOW, ...props, setDraft: (text) => edits.push(text) }),
            createElement(WebUIHost, { slotId: actions, ...props }),
          ),
    );
  }
  const mounted = await mountTree(
    dom,
    createElement(
      WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(
        I18nextProvider,
        { i18n: await pageI18n() },
        createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Page)),
      ),
    ),
  );
  const click = (label) => act(async () => buttonIn(mounted.container, label).click());
  await until(() => buttonIn(mounted.container, 'external'), 'the draft also renders an application instance');
  assert.deepEqual(
    plugin.calls.filter(([id]) => id !== 'app'),
    [
      ['tasks', 'draft', undefined, 'work'],
      ['tools', 'draft', undefined, 'work'],
    ],
  );
  await click('prefill');
  await click('tasks');
  await click('redrawn');
  await click('external');
  await click('tools');
  await click('updated');
  await click('other');
  assert.deepEqual(edits, Array(4).fill('write work'));
  assert.deepEqual(plugin.errors, ['SESSION_REQUIRED', 'unavailable', 'unavailable', 'unavailable']);
  await act(async () => {
    transport.setConnectionState('disconnected');
    transport.setConnectionState('connected');
    transport.injectPackagesChanged(['pkg.draft']);
  });
  assert.ok(transport.dispatches.every(({ target }) => target.slotId === FOOTER));
  await act(async () => navigate('code'));
  await click('tasks');
  await until(() => plugin.resume, 'the draft action is pending');
  await act(async () => navigate('session'));
  assert.deepEqual(keys(runtime, '', BELOW), []);
  assert.deepEqual(keys(runtime, '', actions), []);
  assert.ok(transport.dispatches.some(({ target }) => target.slotId === BELOW && target.sessionId === 's1'));
  assert.ok(plugin.calls.some(([id, scope, session]) => id === 'chat' && scope === 'session' && session === 's1'));
  assert.equal(plugin.errors.filter((error) => error === 'SESSION_REQUIRED').length, 3);
  await click('chat');
  await act(async () => navigate('work'));
  await act(async () => plugin.resume());
  assert.deepEqual(edits, Array(4).fill('write work'));
  assert.equal(plugin.errors.filter((error) => error === 'unavailable').length, 5);
});

test('a view of a slot can fill the slot again from its ready, although the last submission ends its offer', async (t) => {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  // The package keeps the cards it added for each conversation. Its view of the slot submits them again
  // when the slot is ready; the slot shows two, so the second card fills the slot the view is offered in.
  const page = await loadPage(t, [{ ...descriptor('pkg.cards', [view('probe', BELOW, 'session')]), source: `
export const log = [];
const card = (key) => ({ component: 'Text', props: { value: key } });
const added = new Map();
export function add(ops, key) {
  added.set(ops.page.sessionId, [...(added.get(ops.page.sessionId) ?? []), key]);
}
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    const session = ops.page.sessionId;
    log.push('ready ' + session);
    for (const key of added.get(session) ?? []) {
      await ops.ui.render({ target: { viewId: 'probe', instanceKey: key }, root: card(key) });
    }
  }, { viewId: 'probe' });
}` }]);
  const plugin = page.plugins['pkg.cards'];
  let showSession;
  function Page() {
    const [sessionId, setSessionId] = useState('s1');
    showSession = setSessionId;
    return createElement(WebUIHost, { slotId: BELOW, sessionId });
  }
  const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
    { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Page)))));
  const shown = () => [...mounted.container.querySelectorAll('[data-testid="webui-host-instance"]')]
    .map((node) => node.textContent);
  await until(() => plugin.log.length === 1, 'the view of the slot is notified for the first conversation');
  assert.deepEqual(shown(), []);

  // Another view of the package adds two cards: the slot is full, and the view of the slot is offered no place.
  for (const key of ['A', 'B']) {
    plugin.add({ page: { sessionId: 's1' } }, key);
    targeted(runtime, { sessionId: 's1', slotId: BELOW, packageId: 'pkg.cards', instanceKey: key, source: 'page', viewId: 'probe' },
      text(key));
  }
  await until(() => shown().length === 2, 'both cards are shown');
  assert.deepEqual(plugin.log, ['ready s1'], 'a slot that is full notifies no view');

  // The user leaves the conversation: its instances leave with the host of the slot.
  await act(async () => showSession('s2'));
  assert.deepEqual(shown(), []);
  assert.deepEqual(plugin.log, ['ready s1', 'ready s2'], 'the view is notified for the conversation it shows now');
  assert.deepEqual(keys(runtime, 's1', BELOW), [], 'the cards of the first conversation are gone from the table');

  // The user returns: the view is notified again, and submits both cards although the second one fills the slot.
  await act(async () => showSession('s1'));
  await until(() => shown().length === 2, 'the package submits its cards again');
  assert.deepEqual(shown(), ['A', 'B']);
  assert.deepEqual(plugin.log, ['ready s1', 'ready s2', 'ready s1']);
});

test('an instance with a visibility condition follows the client preference without a new ready', async (t) => {
  const page = await mountCards(t);
  const texts = () => page.cards().map((node) => node.textContent);
  await page.click('Add A');
  await page.click('Add hidden');
  assert.deepEqual(texts(), ['A v1Ping A', 'H prefPing H']);
  const control = () => page.header().querySelector('[data-testid="webui-switch"]');
  await act(async () => control().click());
  assert.deepEqual(texts(), ['A v1Ping A'], 'the preference hides the instance it belongs to');
  assert.equal(page.runtime.getScopeSnapshot('s1', BELOW).instanceKeys.length, 2, 'the hidden instance stays registered');

  // While it is hidden the slot has a free place, which another instance takes.
  await page.click('Add B');
  assert.deepEqual(texts(), ['A v1Ping A', 'B v1Ping B']);
  await act(async () => control().click());
  assert.equal(texts().length, 2, 'a slot that shows two keeps the last registered instance outside');
  await page.click('Remove A');
  assert.deepEqual(texts().map((value) => value.slice(0, 1)), ['H', 'B'], 'the instance shows its latest frame again');
  assert.equal(page.plugin.log.filter((entry) => entry === 'ready').length, 1, 'showing it again sends no ready');
});

test('the welcome page is registered from the lab, opens the entry dialog, and its own button closes the dialog', async (t) => {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const source = `
export const log = [];
const welcome = { component: 'Box', props: { direction: 'column' }, children: [
  { component: 'Text', props: { value: 'WebUI Playground is ready' } },
  { component: 'Button', props: { value: 'Enter workspace' }, events: { 'ui.click': { id: 'enter' } } },
] };
export function register(registrar) {
  ${QUIET(['welcome'])}
  registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({ root: { component: 'Button',
    props: { value: 'Open welcome' }, events: { 'ui.click': { id: 'open' } } } }), { viewId: 'menu' });
  registrar.registerEventHandler('ui.click', (_event, ops) =>
    ops.ui.render({ target: { viewId: 'welcome', instanceKey: 'visit' }, root: welcome }), { actionId: 'open' });
  registrar.registerEventHandler('ui.click', async (_event, ops) => {
    // The button clears the target of the page it is part of.
    log.push(ops.page.instanceKey);
    await ops.ui.render({ target: { viewId: 'welcome', instanceKey: ops.page.instanceKey }, mode: 'clear' });
  }, { actionId: 'enter' });
}`;
  const page = await loadPage(t, [{ ...descriptor('pkg.entry', [view('menu', FOOTER, 'application'),
    view('welcome', 'application.entry', 'application')]), source }]);
  const tree = createElement(WebUIExtensionRoot, { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement(WebUIEntryHost, null,
          createElement('main', null,
            createElement(WebUIHost, { slotId: FOOTER, sessionId: '' }),
            createElement('button', null, 'Under the dialog'))))));
  const mounted = await mountTree(dom, tree);
  const dialog = () => mounted.container.querySelector('[data-testid="webui-entry-host"]');
  const entryCount = () => dialog().querySelectorAll('[data-testid="webui-host-instance"]').length;
  const open = async () => {
    await until(() => buttonIn(mounted.container, 'Open welcome'), 'the menu view draws its button');
    await act(async () => buttonIn(mounted.container, 'Open welcome').click());
  };
  // The welcome view is notified like every view, and answers without drawing: the workspace starts without a dialog.
  assert.equal(dialog().hasAttribute('open'), false);
  assert.equal(entryCount(), 0);

  await open();
  await until(() => dialog().hasAttribute('open'), 'registering the welcome page opens the entry dialog');
  assert.equal(entryCount(), 1);
  assert.match(dialog().textContent, /Enter workspace/);
  assert.equal(runtime.countOccupiedPlaces('', 'application.entry'), 1);

  await act(async () => buttonIn(dialog(), 'Enter workspace').click());
  await until(() => !dialog().hasAttribute('open'), 'clearing the same target closes the dialog');
  assert.equal(entryCount(), 0);
  assert.equal(runtime.countOccupiedPlaces('', 'application.entry'), 0, 'the entry place is free again');
  assert.deepEqual(page.plugins['pkg.entry'].log, ['visit']);

  await open();
  await until(() => dialog().hasAttribute('open'), 'the welcome page opens again');
  assert.equal(entryCount(), 1);
});

test('switching menu pages with the same key keeps the first frame of the newly selected package', async (t) => {
  const dom = installDom(t);
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const slotId = 'application.menu.main';
  const page = await loadPage(t, ['pkg.first', 'pkg.second'].map((id) => ({
    ...descriptor(id, [view('main', slotId, 'application')]),
    source: `
export const visits = [];
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_, ops) => {
    visits.push(ops.page.signal);
    return ops.ui.render({ root: { component: 'Text', props: { value: '${id}' } } });
  }, { viewId: 'main' });
}`,
  })));
  let select;
  function MenuPage() {
    const [packageId, setPackageId] = useState('pkg.first');
    select = setPackageId;
    return createElement(WebUIPageHost, {
      target: { slotId, scope: 'application', sessionId: '', packageId, instanceKey: 'main' },
    });
  }
  const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
    { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(MenuPage)))));
  const shown = () => mounted.container.querySelector('[data-testid="webui-host-instance"]')?.textContent;
  await until(() => shown() === 'pkg.first', 'the first menu page is ready');
  await act(async () => select('pkg.second'));
  assert.equal(shown(), 'pkg.second');
  assert.equal(page.plugins['pkg.first'].visits[0].aborted, true);
  assert.equal(page.plugins['pkg.second'].visits.length, 1);

  await act(async () => select('pkg.service'));
  const remote = serviceTarget(slotId, 'main');
  await act(async () => transport.injectRenderFrame(serviceFrame(remote)));
  assert.equal(shown(), 'service');
  await act(async () => select('pkg.first'));
  await act(async () => transport.injectRenderFrame(serviceFrame(remote, 2)));
  assert.equal(shown(), 'pkg.first');
  assert.equal(page.plugins['pkg.first'].visits.length, 2);
  assert.equal(keys(runtime, '', slotId).length, 1);
});

test('a settings item draws its control when its own host mounts it, and the control leaves with that host', async (t) => {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.settings',
    [view('item', 'application.settings', 'application', { instanceKey: 'density' })]), source: `
export const log = [];
export function register(registrar) {
  registrar.view('item', {});
  registrar.registerEventHandler('ui.ready', (_event, ops) => {
    log.push('ready');
    return ops.ui.render({ root: { component: 'Text', props: { value: 'Density: compact' } } });
  }, { viewId: 'item' });
}` }]);
  // One settings page; which item host it shows changes during the test.
  let showItemOf;
  function Settings() {
    const [packageId, setPackageId] = useState('pkg.other');
    showItemOf = setPackageId;
    return createElement(WebUIHost, { slotId: 'application.settings', scope: 'application', packageId, instanceKey: 'density' });
  }
  const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
    { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Settings)))));
  const shown = () => mounted.container.querySelector('[data-testid="webui-host-instance"]');

  // Another package has no settings item here, so the view is not mounted for it and draws nothing.
  assert.equal(shown(), null, 'another package cannot show it');
  assert.deepEqual(page.plugins['pkg.settings'].log, [], 'the item is not notified while no host of it is mounted');

  await act(async () => showItemOf('pkg.settings'));
  await until(() => shown()?.textContent === 'Density: compact', 'the item draws its control when its host mounts it');
  assert.deepEqual(page.plugins['pkg.settings'].log, ['ready']);
  const key = runtime.getScopeSnapshot('', 'application.settings').instanceKeys[0];
  assert.equal(runtime.getInstance(key).page, 'declared');

  await act(async () => showItemOf('pkg.other'));
  assert.equal(runtime.getInstance(key), undefined, 'the control leaves with the host that mounted the item');
});

const SINGLE = 'task.function.main';
async function singleTree(dom, page, runtime) {
  const i18n = await pageI18n();
  const lab = page.plugins['pkg.single'].menu ? createElement(WebUIHost, { slotId: 'task.function', sessionId: '' }) : null;
  return mountTree(dom, createElement(WebUIExtensionRoot,
    { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, lab,
        createElement(WebUIHost, { slotId: SINGLE, sessionId: '' })))));
}

test('a view is notified once when its slot appears, and a late first frame waits behind a service frame', async (t) => {
  const dom = installDom(t);
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.single', [view('page', SINGLE, 'application')]), source: `
export const gate = { release: null, wait: true };
export const log = [];
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    log.push('ready');
    // The first frame waits for the test.
    if (gate.wait) await new Promise((resolve) => { gate.release = resolve; });
    await ops.ui.render({ root: { component: 'Text', props: { value: 'page frame' } } });
  }, { viewId: 'page' });
}` }]);
  const plugin = page.plugins['pkg.single'];
  const mounted = await singleTree(dom, page, runtime);
  const shown = () => [...mounted.container.querySelectorAll('[data-testid="webui-host-instance"]')]
    .map((node) => node.textContent);
  const service = serviceTarget(SINGLE, 'main');
  const pageKeys = () => keys(runtime, '', SINGLE).filter((key) => key.startsWith('page:'));

  // The view is notified when its slot appears, and owns nothing while its first frame is pending.
  await until(() => plugin.gate.release, 'the view receives its ready notification');
  assert.deepEqual(pageKeys(), []);
  assert.deepEqual(shown(), []);

  // A service frame takes the single place while the handler of the view still waits. The frame the view
  // submits afterwards is the frame of the view itself: it is kept behind the service frame, as a service
  // frame is kept behind a newer one, and is not refused.
  await act(async () => transport.injectRenderFrame(serviceFrame(service, 1)));
  plugin.gate.release();
  await until(() => pageKeys().length === 1, 'the first frame of the view is kept behind the service frame');
  assert.deepEqual(shown(), ['service']);

  // A place that frees brings no new notification: the frame of the view shows again by itself.
  await act(async () => transport.injectClearFrame({ target: service, revision: 2 }));
  await until(() => shown()[0] === 'page frame', 'the frame of the view shows when the service frame leaves');
  assert.deepEqual(plugin.log, ['ready'], 'the view was notified once, when its slot appeared');
});

test('a place that frees brings no new ready notification', async (t) => {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  // The view of the slot fills the slot with two instances when it is notified; the lab removes one of them.
  const page = await loadPage(t, [{ ...descriptor('pkg.place', [view('lab', 'conversation.header.actions', 'session'),
    view('probe', BELOW, 'session')]), source: `
export const log = [];
const card = (key) => ({ component: 'Text', props: { value: key } });
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    log.push('probe');
    for (const key of ['A', 'B']) await ops.ui.render({ target: { viewId: 'probe', instanceKey: key }, root: card(key) });
  }, { viewId: 'probe' });
  registrar.registerEventHandler('ui.ready', (_event, ops) => {
    log.push('lab');
    return ops.ui.render({ root: { component: 'Button', props: { value: 'Remove A' },
      events: { 'ui.click': { id: 'lab' } } } });
  }, { viewId: 'lab' });
  registrar.registerEventHandler('ui.click', (_event, ops) =>
    ops.ui.render({ target: { viewId: 'probe', instanceKey: 'A' }, mode: 'clear' }), { actionId: 'lab' });
}` }]);
  const plugin = page.plugins['pkg.place'];
  const host = (slotId, testId) => createElement('section', { 'data-testid': testId },
    createElement(WebUIHost, { slotId, sessionId: 's1' }));
  const mounted = await mountTree(dom, createElement(WebUIExtensionRoot, { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        host('conversation.header.actions', 'header'), host(BELOW, 'below')))));
  const texts = () => [...mounted.container.querySelectorAll('[data-testid="below"] [data-testid="webui-host-instance"]')]
    .map((node) => node.textContent);
  const remove = () => buttonIn(mounted.container, 'Remove A');
  await until(() => texts().length === 2 && remove(), 'the view of the slot fills the slot and the lab draws its button');
  assert.deepEqual(texts(), ['A', 'B']);

  // Removing one instance frees a place. The slot is still shown, so no view is notified again, and the
  // instance the lab removed does not come back.
  await act(async () => remove().click());
  await until(() => texts().length === 1, 'the removed instance is gone');
  assert.deepEqual(texts(), ['B']);
  assert.deepEqual([...plugin.log].sort(), ['lab', 'probe'], 'the view of the slot was not notified a second time');
});

test('every view of a slot is notified when the slot appears, also the ones after views that draw nothing', async (t) => {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  // The slot shows two instances. The first two views leave their places empty; only the third one draws.
  const page = await loadPage(t, [{ ...descriptor('pkg.views', [view('first', BELOW, 'session'), view('second', BELOW, 'session'),
    view('third', BELOW, 'session')]), source: `
export const log = [];
export function register(registrar) {
  for (const id of ['first', 'second', 'third']) {
    registrar.registerEventHandler('ui.ready', async (_event, ops) => {
      log.push(id);
      if (id === 'third') await ops.ui.render({ root: { component: 'Text', props: { value: id } } });
    }, { viewId: id });
  }
}` }]);
  const mounted = await mountTree(dom, createElement(WebUIExtensionRoot, { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement(WebUIHost, { slotId: BELOW, sessionId: 's1' })))));
  const shown = () => [...mounted.container.querySelectorAll('[data-testid="webui-host-instance"]')].map((node) => node.textContent);
  await until(() => shown()[0] === 'third', 'the third view draws, although two views come before it');
  assert.deepEqual([...page.plugins['pkg.views'].log].sort(), ['first', 'second', 'third'], 'every view is notified once');
});

test('a ready handler can draw at a sibling view address without using the quota for added instances', async (t) => {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.siblings',
    [view('first', BELOW, 'session'), view('second', BELOW, 'session')]), source: `
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
    target: { viewId: 'second', instanceKey: 'second' },
    root: { component: 'Text', props: { value: 'Sibling' } },
  }), { viewId: 'first' });
  registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'second' });
}` }]);
  const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
    { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement(WebUIHost, { slotId: BELOW, sessionId: 's1' })))));
  await until(() => mounted.container.textContent === 'Sibling', 'the second view receives its frame');
  assert.equal(instances(runtime, 's1', BELOW)[0].page, 'declared');
  assert.deepEqual(runtime.listPageInstances('s1'), []);
});

test('a view the host keys by the reply it shows takes no registration: every reply can carry its frame', async (t) => {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.notes', [view('note', META, 'session')]), source: `
export const refused = [];
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    try { await ops.ui.render({ root: { component: 'Text', props: { value: ops.page.instanceKey } } }); }
    catch (error) { refused.push(error.code); }
  }, { viewId: 'note' });
}` }]);
  const plugin = page.plugins['pkg.notes'];
  const registered = page.view('note');
  // Thirty-three replies are shown. Each has a host of its own, which keys the view by the reply.
  for (let reply = 1; reply <= 33; reply += 1) {
    const id = `request-${reply}`;
    runtime.mountSlot('s1', META, { instanceKey: id });
    const target = { sessionId: 's1', slotId: META, packageId: 'pkg.notes', instanceKey: id, source: 'page', viewId: 'note' };
    retainViewAddress(page.registry, target);
    const context = { registry: page.registry, runtime, view: registered };
    await page.registry.ready(registered, pageInvocation(pageCaller(context, target), new AbortController().signal));
  }
  assert.deepEqual(plugin.refused, [], 'no frame was refused');
  assert.equal(keys(runtime, 's1', META).length, 33, 'every reply carries its frame');
  assert.equal(runtime.listPageInstances('s1').length, 0, 'the frames are the frames of the view, not instances the package added');
});

test('a frame for a position that is not shown is refused, so nothing outlives its position', async (t) => {
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.late', [view('lab', 'conversation.header.actions', 'session'),
    view('cards', BELOW, 'session')]), source: `export function register(registrar) {
  ${QUIET(['cards', 'lab'])}
}` }]);
  const lab = mountView(runtime, page.registry, page.view('lab'), 's1');
  const request = { target: { viewId: 'cards', instanceKey: 'late' }, root: text('late') };

  // Nobody shows the slot under the input box of this conversation yet.
  assert.throws(() => renderPage(request, lab.caller), { code: 'TARGET_UNMOUNTED' });
  assert.deepEqual(keys(runtime, 's1', BELOW), []);

  // The slot appears, the instance is added, and it leaves with the slot again.
  const cards = mountView(runtime, page.registry, page.view('cards'), 's1');
  renderPage(request, lab.caller);
  assert.equal(runtime.getInstance(keys(runtime, 's1', BELOW)[0]).frame.tree.props.value, 'late');
  cards.unmount();
  assert.deepEqual(keys(runtime, 's1', BELOW), []);

  // A frame that a handler of a view in another slot submits after this slot left arrives too late.
  assert.throws(() => renderPage(request, lab.caller), { code: 'TARGET_UNMOUNTED' });
  assert.deepEqual(keys(runtime, 's1', BELOW), []);
});

test('a view that a component shows itself, the way the splash shows one, leaves the instance table with that component',
  async (t) => {
    const dom = installDom(t);
    const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    const page = await loadPage(t, [{ ...descriptor('pkg.screen', [view('screen', FOOTER, 'application')]), source: `
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_event, ops) =>
    ops.ui.render({ root: { component: 'Text', props: { value: 'screen' } } }), { viewId: 'screen' });
}` }]);
    const i18n = await pageI18n();
    const container = document.createElement('div');
    document.body.appendChild(container);
    let showScreen;
    function Page() {
      const [shown, setShown] = useState(true);
      showScreen = setShown;
      return shown ? createElement(WebUIExtensionSlot, { slot: FOOTER, scope: 'application', containerFor: () => container })
        : null;
    }
    const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(I18nextProvider, { i18n },
        createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Page)))));
    const key = webUIInstanceKey(ownTarget(page.view('screen')));
    await until(() => runtime.getInstance(key)?.frame?.tree.props.value === 'screen', 'the view draws into the component');
    assert.match(container.textContent, /screen/);

    // The component that shows the view leaves: its frame leaves the table with it.
    await act(async () => showScreen(false));
    assert.equal(runtime.getInstance(key), undefined, 'the frame leaves with the component that showed it');
    assert.deepEqual(keys(runtime, '', FOOTER), []);
    void mounted;
  });

test('an ApplicationSurface shows a page published for the package of its frame, whichever side published it',
  async (t) => {
    const runtime = createWebUIRuntime({ catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    const page = await loadPage(t, [{ ...descriptor('pkg.page', [view('surface', 'application.presentation', 'application')]),
      resources: ['assets/index.js', 'assets/page.html'], source: `export function register(registrar) {
  ${QUIET(['surface'])}
}` }]);
    const screen = mountView(runtime, page.registry, page.view('surface'));
    const own = page.view('surface').activation.assetUrl('assets/page.html');
    const surface = (src) => ({ component: 'ApplicationSurface', props: { src, title: 'Page' } });
    // One rule for every frame: the page has to be published for the package of the frame. The service
    // publishes the pages of a package under a path of its own; a package of this page publishes them with itself.
    const frame = (packageId, src) => ({
      target: { scope: 'application', slot_id: 'application.presentation', package_id: packageId, instance_key: 'main' },
      revision: 1, schema_version: 1, mode: 'replace', root: surface(src),
    });
    const service = '/extension-assets/pkg.service/1.0.0/panel.html';
    const check = createProtocolPipeline(componentCatalog);
    assert.equal(check.processRenderFrame(frame('pkg.page', own)).ok, true, 'a page published with the package in this page');
    assert.equal(check.processRenderFrame(frame('pkg.service', service)).ok, true, 'a page the service published for the package');
    assert.equal(check.processRenderFrame(frame('pkg.service', own)).ok, false, 'a page another package published in this page');
    assert.equal(check.processRenderFrame(frame('pkg.other', service)).ok, false, 'a page the service published for another package');

    // The frame of the page package passes the same validation and is kept.
    renderPage({ root: surface(own) }, screen.caller);
    assert.equal(runtime.getInstance(webUIInstanceKey(screen.target)).frame.tree.component, 'ApplicationSurface');
  });

test('a host that shows one settings item does not show the other items of the slot', async (t) => {
  const dom = installDom(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const item = (id) => view(id, 'application.settings', 'application', { instanceKey: id });
  // The menu view of the package offers a button that adds the control of the settings item B.
  const page = await loadPage(t, [{ ...descriptor('pkg.items', [view('menu', 'task.function', 'application'),
    item('A'), item('B')]), source: `
export const outcomes = [];
export function register(registrar) {
  ${QUIET(['A', 'B'])}
  registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({ root: { component: 'Button',
    props: { value: 'Add B' }, events: { 'ui.click': { id: 'add' } } } }), { viewId: 'menu' });
  registrar.registerEventHandler('ui.click', async (_event, ops) => {
    try {
      await ops.ui.render({ target: { viewId: 'B', instanceKey: 'B' },
        root: { component: 'Text', props: { value: 'B control' } } });
      outcomes.push('ok');
    } catch (error) { outcomes.push(error.code); }
  }, { actionId: 'add' });
}` }]);
  const plugin = page.plugins['pkg.items'];
  // One settings page; which item of which package it shows changes during the test.
  let showItem;
  function Settings() {
    const [shown, setShown] = useState({ packageId: 'pkg.other', instanceKey: 'A' });
    showItem = setShown;
    return createElement(Fragment, null,
      createElement('section', { 'data-testid': 'menu' }, createElement(WebUIHost, { slotId: 'task.function', sessionId: '' })),
      createElement('section', { 'data-testid': 'settings' }, createElement(WebUIHost, { slotId: 'application.settings', scope: 'application',
        packageId: shown.packageId, instanceKey: shown.instanceKey })));
  }
  const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
    { startup: page.startup, subscribePublicationChanged: () => () => {} },
    createElement(I18nextProvider, { i18n: await pageI18n() },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Settings)))));
  const add = async () => {
    await until(() => buttonIn(mounted.container, 'Add B'), 'the menu view offers its button');
    await act(async () => buttonIn(mounted.container, 'Add B').click());
  };
  const settings = () => mounted.container.querySelector('[data-testid="settings"]').textContent;
  const itemB = 'page:|application.settings|pkg.items|B|B';

  // The settings page shows an item of another package: the position of item B is not shown.
  await add();
  assert.deepEqual(plugin.outcomes, ['TARGET_UNMOUNTED']);
  assert.equal(runtime.getInstance(itemB), undefined, 'the refused frame left no record');

  // The settings page shows item A of the package. Item B is another position, which is still not shown.
  await act(async () => showItem({ packageId: 'pkg.items', instanceKey: 'A' }));
  await add();
  assert.deepEqual(plugin.outcomes, ['TARGET_UNMOUNTED', 'TARGET_UNMOUNTED']);
  assert.equal(runtime.getInstance(itemB), undefined);

  // The settings page shows item B: its control is accepted and displayed there.
  await act(async () => showItem({ packageId: 'pkg.items', instanceKey: 'B' }));
  await add();
  assert.deepEqual(plugin.outcomes, ['TARGET_UNMOUNTED', 'TARGET_UNMOUNTED', 'ok']);
  assert.match(settings(), /B control/);
});

test('the closed notification of a page instance names the instance that was closed', async (t) => {
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.window', [view('surface', 'application.presentation', 'application')]),
    resources: ['assets/index.js', 'assets/page.html'], source: `
export const closed = [];
export function register(registrar) {
  registrar.registerEventHandler('ui.closed', (_event, ops) => {
    closed.push({ key: ops.page.instanceKey, scope: ops.page.scope });
  }, { viewId: 'surface' });
  ${QUIET(['surface'])}
}` }]);
  const plugin = page.plugins['pkg.window'];
  const screen = mountView(runtime, page.registry, page.view('surface'));
  const own = page.view('surface').activation.assetUrl('assets/page.html');
  const surface = { component: 'ApplicationSurface', props: { src: own, title: 'Page' } };
  // The view draws its own frame, and the package adds a second instance of the view under a key of its own.
  renderPage({ root: surface }, screen.caller);
  renderPage({ target: { viewId: 'surface', instanceKey: 'B' }, root: surface }, screen.caller);
  const close = (target) => {
    const key = webUIInstanceKey(target);
    runtime.reportPageClosed(key, 'closed', runtime.getInstance(key).revision, 1);
  };
  close({ ...screen.target, instanceKey: 'B' });
  close(screen.target);
  assert.deepEqual(plugin.closed, [{ key: 'B', scope: 'application' }, { key: screen.target.instanceKey, scope: 'application' }]);
});

test('a frame that waits behind the frames of a full slot takes no display place until it is shown', (t) => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('s1', BELOW);
  // Two service frames fill the slot, which shows two.
  const first = serviceTarget(BELOW, 'one', 's1');
  const second = serviceTarget(BELOW, 'two', 's1');
  transport.injectRenderFrame(serviceFrame(first, 1));
  transport.injectRenderFrame(serviceFrame(second, 1));
  const own = address(BELOW, 'lab', 's1');
  submit(runtime, own, text('waiting'), { declared: true });
  assert.equal(keys(runtime, 's1', BELOW).length, 3, 'the frame of the view is kept behind the two service frames');
  assert.equal(runtime.countOccupiedPlaces('s1', BELOW), 2, 'and takes no display place while it waits');
  assert.throws(() => targeted(runtime, address(BELOW, 'extra', 's1')), { code: 'SLOT_FULL' });

  // One service frame leaves: the frame of the view is shown in the place that freed.
  transport.injectClearFrame({ target: first, revision: 2 });
  assert.deepEqual(selectSlotInstances(runtime, 's1', BELOW).shown.map((instance) => instance.target.instanceKey), ['two', 'lab']);
  assert.equal(runtime.countOccupiedPlaces('s1', BELOW), 2);
});

test('each host of a slot keeps its own registration: a target is shown only while a host that selects it remains',
  async (t) => {
    const dom = installDom(t);
    const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    const SLOT = 'conversation.panel.right';
    // The lab of the package offers a button for each instance the test adds under the slot of the lab.
    const page = await loadPage(t, [{ ...descriptor('pkg.panel', [view('lab', SLOT, 'session', { instanceKey: 'lab' })]),
      source: `
export const outcomes = [];
const button = (key) => ({ component: 'Button', props: { value: 'Add ' + key }, events: { 'ui.click': { id: 'add', args: { key } } } });
const panel = (name, children = [{ component: 'Text', props: { value: name } }]) =>
  ({ component: 'Panel', props: { title: name }, children });
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_event, ops) =>
    ops.ui.render({ root: panel('Lab', [button('B'), button('C'), button('D')]) }), { viewId: 'lab' });
  registrar.registerEventHandler('ui.click', async (_event, ops) => {
    const key = _event.input.args.key;
    try {
      await ops.ui.render({ target: { viewId: 'lab', instanceKey: key }, root: panel(key) });
      outcomes.push(key + ' ok');
    } catch (error) { outcomes.push(key + ' ' + error.code); }
  }, { actionId: 'add' });
}` }]);
    const plugin = page.plugins['pkg.panel'];
    // Two hosts show the slot. One shows only the lab; the other shows the whole slot, as the tab area does.
    let showTabArea;
    function Page() {
      const [tabArea, setTabArea] = useState(true);
      showTabArea = setTabArea;
      return createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement('section', { 'data-testid': 'lab' },
          createElement(WebUIHost, { slotId: SLOT, sessionId: 's1', instanceKey: 'lab' })),
        tabArea ? createElement('section', { 'data-testid': 'tabs' }, createElement(WebUIHost, { slotId: SLOT, sessionId: 's1' }))
          : null);
    }
    const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(I18nextProvider, { i18n: await pageI18n() }, createElement(Page))));
    const lab = () => mounted.container.querySelector('[data-testid="lab"]');
    const add = async (key) => {
      await until(() => buttonIn(lab(), 'Add ' + key), `the lab offers "Add ${key}"`);
      await act(async () => buttonIn(lab(), 'Add ' + key).click());
    };
    const instance = (key) => runtime.getInstance(`page:s1|${SLOT}|pkg.panel|${key}|lab`);

    // Both hosts show the slot: the instance is accepted.
    await add('B');
    assert.deepEqual(plugin.outcomes, ['B ok']);

    // The tab area leaves. The host that remains shows only the lab, so nothing shows another instance
    // of the slot: the frame for it is refused and leaves no record.
    await act(async () => showTabArea(false));
    await add('C');
    assert.deepEqual(plugin.outcomes, ['B ok', 'C TARGET_UNMOUNTED']);
    assert.equal(instance('C'), undefined, 'the refused frame left no record');

    // The tab area is back, and with it the position of the other instances.
    await act(async () => showTabArea(true));
    await add('D');
    assert.deepEqual(plugin.outcomes, ['B ok', 'C TARGET_UNMOUNTED', 'D ok']);
  });

test('a record that only reports an error takes no display place and makes room for a frame', (t) => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  runtime.mountSlot('s1', BELOW);
  // The slot shows two: an error report of the service and one card of a page package.
  transport.injectErrorFrame({ target: serviceTarget(BELOW, 'broken', 's1'), revision: 1, code: 'FAILED', message: 'broken' });
  targeted(runtime, address(BELOW, 'A', 's1'), text('A'));
  assert.equal(runtime.countOccupiedPlaces('s1', BELOW), 1, 'the error report takes no display place');

  // A second card fits, and the error report makes room for it.
  targeted(runtime, address(BELOW, 'B', 's1'), text('B'));
  assert.deepEqual(selectSlotInstances(runtime, 's1', BELOW).shown.map((instance) => instance.target.instanceKey), ['A', 'B']);
  assert.equal(runtime.countOccupiedPlaces('s1', BELOW), 2);
  assert.throws(() => targeted(runtime, address(BELOW, 'C', 's1')), { code: 'SLOT_FULL' });
});

test('an instance a package added waits behind a service frame of a single slot, and no new instance enters a taken place', async (t) => {
  const dom = installDom(t);
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [{ ...descriptor('pkg.single', [view('menu', 'task.function', 'application'),
    view('extra', SINGLE, 'application')]), source: `
export const menu = true;
export function register(registrar) {
  ${QUIET(['extra'])}
  registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({
    target: { viewId: 'extra', instanceKey: 'later' },
    root: { component: 'Text', props: { value: 'page frame 1' } } }), { viewId: 'menu' });
}` }]);
  void page.plugins['pkg.single'].menu;
  const mounted = await singleTree(dom, page, runtime);
  const shown = () => [...mounted.container.querySelectorAll('[data-testid="webui-host-instance"]')]
    .map((node) => node.textContent);
  const service = serviceTarget(SINGLE, 'main');
  const later = { sessionId: '', slotId: SINGLE, packageId: 'pkg.single', instanceKey: 'later',
    scope: 'application', source: 'page', viewId: 'extra' };
  await until(() => shown()[0] === 'page frame 1', 'the lab registers the instance in the single slot');

  await act(async () => transport.injectRenderFrame(serviceFrame(service, 1)));
  assert.deepEqual(shown(), ['service'], 'the service frame takes the single place');
  assert.equal(runtime.listPageInstances('').length, 1, 'the registered instance waits behind it');
  // The place is taken, so no other instance can be registered in the slot meanwhile.
  assert.throws(() => targeted(runtime, { ...later, instanceKey: 'blocked' }), { code: 'SLOT_FULL' });
  assert.equal(runtime.listPageInstances('').length, 1, 'the refused instance left nothing behind');

  // The registered instance draws a newer frame while the service frame is shown.
  submit(runtime, later, text('page frame 2'));
  assert.deepEqual(shown(), ['service'], 'a page frame drawn later does not take the place of a service frame');

  await act(async () => transport.injectClearFrame({ target: service, revision: 2 }));
  assert.deepEqual(shown(), ['page frame 2'], 'without the service frame the registered instance shows its latest frame');
});

test('an entry hidden by its preference leaves the workspace usable; showing it opens the dialog and hiding frees the place',
  async (t) => {
    const dom = installDom(t);
    const transport = createMockTransport();
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    const show = { key: 'lab.show-welcome', default: false };
    const page = await loadPage(t, [{ ...descriptor('pkg.entry', [view('menu', 'task.function', 'application'),
      view('welcome', 'application.entry', 'application')]), source: `
export const show = { key: 'lab.show-welcome', default: false };
const page = (note) => ({ component: 'Card', props: { title: 'WebUI Playground' }, children: [
  { component: 'Text', props: { value: note } },
  { component: 'Button', props: { value: 'Enter workspace' }, events: { 'ui.click': { id: 'enter' } } },
] });
export function register(registrar) {
  ${QUIET(['welcome'])}
  registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({ root: { component: 'Box',
    props: { direction: 'row', gap: 'sm', wrap: true }, children: [
    { component: 'Button', props: { value: 'Add hidden welcome' }, events: { 'ui.click': { id: 'open', args: { hidden: true } } } },
    { component: 'Button', props: { value: 'Add welcome' }, events: { 'ui.click': { id: 'open', args: { hidden: false } } } },
  ] } }), { viewId: 'menu' });
  registrar.registerEventHandler('ui.click', ({ input }, ops) => ops.ui.render({
    target: { viewId: 'welcome', instanceKey: input.args.hidden ? 'hidden' : 'visit' },
    root: page(input.args.hidden ? 'hidden welcome' : 'visible welcome'),
    ...(input.args.hidden ? { visibleWhen: show } : {}),
  }), { actionId: 'open' });
  registrar.registerEventHandler('ui.click', (_event, ops) =>
    ops.ui.render({ target: { viewId: ops.page.viewId, instanceKey: ops.page.instanceKey }, mode: 'clear' }), { actionId: 'enter' });
}` }]);
    let workspaceClicks = 0;
    const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(I18nextProvider, { i18n: await pageI18n() },
        createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
          createElement(WebUIEntryHost, null,
            createElement('main', null,
              createElement(WebUIHost, { slotId: 'task.function', sessionId: '' }),
              createElement('button', { 'data-testid': 'under', onClick: () => { workspaceClicks += 1; } }, 'Under')))))));
    const dialog = () => mounted.container.querySelector('[data-testid="webui-entry-host"]');
    const content = () => mounted.container.querySelector('[data-testid="webui-entry-content"]');
    const workspaceOpen = () => !dialog().hasAttribute('open') && !content().hasAttribute('inert')
      && content().getAttribute('aria-hidden') !== 'true';
    const clickIn = async (scope, label) => {
      await until(() => buttonIn(scope(), label), `button "${label}" should be offered`);
      await act(async () => buttonIn(scope(), label).click());
    };
    await clickIn(() => mounted.container, 'Add hidden welcome');
    assert.equal(runtime.listPageInstances('').length, 1, 'the entry is registered');
    assert.equal(workspaceOpen(), true, 'an entry hidden by its preference does not open the dialog or block the workspace');
    await act(async () => buttonIn(mounted.container, 'Under').click());
    assert.equal(workspaceClicks, 1, 'the workspace takes input while the entry is hidden');
    assert.equal(runtime.countOccupiedPlaces('', 'application.entry'), 0, 'a hidden entry holds no display place');

    await act(async () => writePreference('pkg.entry', show, true));
    await until(() => dialog().hasAttribute('open'), 'showing the preference opens the dialog');
    assert.match(dialog().textContent, /hidden welcome/);

    await act(async () => writePreference('pkg.entry', show, false));
    await until(() => !dialog().hasAttribute('open'), 'hiding the entry closes the dialog');
    assert.equal(workspaceOpen(), true);
    assert.equal(runtime.countOccupiedPlaces('', 'application.entry'), 0, 'hiding the entry frees its place again');
    await clickIn(() => mounted.container, 'Add welcome');
    await until(() => dialog().hasAttribute('open'), 'the place is free for another entry');
    assert.match(dialog().textContent, /visible welcome/);
    assert.equal(runtime.listPageInstances('').length, 2, 'the hidden entry stays registered');

    // The dialog and its slot host agree on which entry is shown: a service entry comes first.
    const service = serviceTarget('application.entry', 'login');
    await act(async () => transport.injectRenderFrame(serviceFrame(service)));
    await until(() => dialog().textContent.includes('service'), 'the service entry takes the place of the page entry');
    await act(async () => transport.injectClearFrame({ target: service, revision: 2 }));
    await until(() => dialog().textContent.includes('visible welcome'), 'without the service entry the page entry shows');
  });

test('a failed page ready leaves no placeholder and other packages still render', async (t) => {
  const dom = installDom(t);
  const reported = t.mock.method(console, 'error', () => undefined);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const page = await loadPage(t, [
    {
      ...descriptor('pkg.broken', [view('menu', FOOTER, 'application')]),
      source: `
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', () => { throw new Error('broken package'); }, { viewId: 'menu' });
}`,
    },
    {
      ...descriptor('pkg.fine', [view('menu', FOOTER, 'application')]),
      source: `
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_event, ops) =>
    ops.ui.render({ root: { component: 'Text', props: { value: 'fine' } } }), { viewId: 'menu' });
}`,
    },
  ]);
  const mounted = await mountTree(
    dom,
    createElement(
      WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(
        I18nextProvider,
        { i18n: await pageI18n() },
        createElement(
          WebUIProvider,
          { runtime, registry: componentRendererRegistry },
          createElement(WebUIHost, { slotId: FOOTER, sessionId: '' }),
        ),
      ),
    ),
  );
  await until(() => mounted.container.textContent === 'fine', 'the healthy view renders');
  assert.deepEqual(
    instances(runtime, '', FOOTER).map((instance) => instance.target.packageId),
    ['pkg.fine'],
  );
  assert.equal(mounted.container.querySelector('[role="alert"]'), null);
  assert.deepEqual(
    reported.mock.calls
      .map((call) => call.arguments)
      .filter(([message]) => message === 'WebUI extension handler failed'),
    [['WebUI extension handler failed', 'pkg.broken', 'ui.ready', 'Error']],
  );
});

for (const failure of ['Error', 'AbortError']) {
  test(`a failed click keeps the entry and a ready ${failure} prevents late writes`, async (t) => {
    const dom = installDom(t);
    const reported = t.mock.method(console, 'error', () => undefined);
    const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    const page = await loadPage(t, [
      {
        ...descriptor('pkg.entry', [view('welcome', 'application.entry', 'application')]),
        source: `
export let failReady;
export let finishOtherTask;
export let lateResult;
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', async (_, ops) => {
    await ops.ui.render({ root: { component: 'Button', props: { value: 'Try' }, events: { 'ui.click': { id: 'try' } } } });
    const first = new Promise((_, reject) => { failReady = reject; });
    const second = new Promise(resolve => { finishOtherTask = resolve; }).then(async () => {
      try {
        await ops.ui.render({ root: { component: 'Text', props: { value: 'late' } } });
        lateResult = 'drawn';
      } catch (error) { lateResult = error.name; }
    });
    await Promise.all([first, second]);
  }, { viewId: 'welcome' });
  registrar.registerEventHandler('ui.click', () => { throw new Error('click'); }, { actionId: 'try' });
}`,
      },
    ]);
    const mounted = await mountTree(
      dom,
      createElement(
        WebUIExtensionRoot,
        { startup: page.startup, subscribePublicationChanged: () => () => {} },
        createElement(
          I18nextProvider,
          { i18n: await pageI18n() },
          createElement(
            WebUIProvider,
            { runtime, registry: componentRendererRegistry },
            createElement(WebUIEntryHost, null, createElement('main', null, 'Workspace')),
          ),
        ),
      ),
    );
    const dialog = () => mounted.container.querySelector('dialog');
    const workspace = () => mounted.container.querySelector('[data-testid="webui-entry-content"]');
    await until(() => dialog()?.open && buttonIn(dialog(), 'Try'), 'ready draws the entry before finishing');
    assert.ok(workspace().hasAttribute('inert'));
    const button = buttonIn(dialog(), 'Try');
    await act(async () => button.click());
    assert.equal(buttonIn(dialog(), 'Try'), button);
    assert.equal(dialog().querySelector('[role="alert"]'), null);
    const plugin = page.plugins['pkg.entry'];
    const error = failure === 'AbortError' ? new DOMException('cancelled request', 'AbortError') : new Error('startup');
    await act(async () => plugin.failReady(error));
    assert.equal(dialog().open, false, 'failed ready releases the modal dialog');
    assert.equal(workspace().hasAttribute('inert'), false);
    assert.deepEqual(keys(runtime, '', 'application.entry'), []);
    await act(async () => plugin.finishOtherTask());
    assert.equal(plugin.lateResult, 'AbortError');
    assert.equal(dialog().open, false);
    assert.equal(workspace().hasAttribute('inert'), false);
    assert.deepEqual(keys(runtime, '', 'application.entry'), []);
    const expected = [['WebUI extension handler failed', 'pkg.entry', 'ui.click', 'Error']];
    if (failure === 'Error') expected.push(['WebUI extension handler failed', 'pkg.entry', 'ui.ready', 'Error']);
    assert.deepEqual(
      reported.mock.calls
        .map((call) => call.arguments)
        .filter(([message]) => message === 'WebUI extension handler failed'),
      expected,
    );
  });
}

test('two panels of one package registered under the same key are two tabs, and a saved service tab keeps its place',
  async (t) => {
    const dom = installDom(t);
    const transport = createMockTransport();
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    const SESSION = 'panel-identity-session';
    const SLOT = 'conversation.panel.right';
    const showBeta = { key: 'lab.show-beta', default: true };
    const page = await loadPage(t, [{ ...descriptor('pkg.panels', [view('lab', 'conversation.header.actions', 'session'),
      view('alpha', SLOT, 'session'), view('beta', SLOT, 'session')]), source: `
export const calls = [];
const panel = (name) => ({ component: 'Panel', props: { title: name }, children: [
  { component: 'Text', props: { value: name + ' body' } },
  { component: 'Button', props: { value: 'Ping ' + name }, events: { 'ui.click': { id: 'ping', args: { name } } } },
] });
export function register(registrar) {
  ${QUIET(['alpha', 'beta'])}
  registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({ root: { component: 'Button',
    props: { value: 'Add panels' }, events: { 'ui.click': { id: 'add' } } } }), { viewId: 'lab' });
  registrar.registerEventHandler('ui.click', async (_event, ops) => {
    // Both views are registered under the same instance key on purpose.
    await ops.ui.render({ target: { viewId: 'alpha', instanceKey: 'A' }, root: panel('Alpha') });
    await ops.ui.render({ target: { viewId: 'beta', instanceKey: 'A' }, root: panel('Beta'), visibleWhen: { key: 'lab.show-beta', default: true } });
  }, { actionId: 'add' });
  registrar.registerEventHandler('ui.click', ({ input }) => { calls.push(input.args.name); }, { actionId: 'ping' });
}` }]);
    let current;
    function Panels() {
      const discovery = useWebUIPanels({ slotId: SLOT, sessionId: SESSION });
      const tabs = useWebUIPluginPanelTabs({ slotId: SLOT, sessionId: SESSION, ...discovery });
      current = { discovery, tabs };
      return createElement('div', null,
        discovery.localViews,
        ...tabs.tabs.map((tab) => createElement('button', { key: tab.key, 'data-testid': 'tab', 'data-variant': tab.label,
          onClick: () => tabs.selectTab(tab.key) }, tab.label)),
        createElement('div', { 'data-testid': 'active' },
          tabs.tabs.find((tab) => tab.key === tabs.activeTabKey)?.content ?? null));
    }
    const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(I18nextProvider, { i18n: await pageI18n() },
        createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
          createElement(WebUIHost, { slotId: 'conversation.header.actions', sessionId: SESSION }),
          createElement(Panels)))));
    const labels = () => [...mounted.container.querySelectorAll('[data-testid="tab"]')].map((node) => node.textContent);
    const active = () => mounted.container.querySelector('[data-testid="active"]')?.textContent ?? '';
    const activePanel = () => mounted.container.querySelector('[data-testid="active"]');
    const weatherId = 'pkg.hub|weather';
    const chooseFromPlus = async (panelId) => {
      await act(async () => current.tabs.openDraft());
      const item = [...mounted.container.querySelectorAll('[data-testid="webui-panel-home-item"]')]
        .find((node) => node.getAttribute('data-variant') === panelId);
      assert.ok(item, `the plus list offers ${panelId}: ${[...mounted.container.querySelectorAll('[data-testid="webui-panel-home-item"]')].map((node) => node.getAttribute('data-variant'))}`);
      await act(async () => item.click());
    };
    const service = { session_id: SESSION, slot_id: SLOT, package_id: 'pkg.hub', instance_key: 'weather' };
    await act(async () => transport.injectRenderFrame({ ...serviceFrame(service), root: { component: 'Panel', props: { title: 'Weather' },
      children: [{ component: 'Text', props: { value: 'Weather body' } }] } }));
    // The service panel is open and selected before the page panels arrive, as a saved Hub tab would be.
    await chooseFromPlus(weatherId);
    assert.deepEqual(labels(), ['Weather']);
    assert.match(active(), /Weather body/);
    assert.equal(webUIPanelIdentity({ sessionId: SESSION, slotId: SLOT, packageId: 'pkg.hub', instanceKey: 'weather' }, undefined),
      weatherId, 'a service frame keeps its tab identity');

    await until(() => buttonIn(mounted.container, 'Add panels'), 'the lab offers its button');
    await act(async () => buttonIn(mounted.container, 'Add panels').click());
    await until(() => current.discovery.panels.length === 3, 'both page panels are discovered next to the service panel');
    assert.deepEqual(current.discovery.panels.map((panel) => panel.panelId),
      [weatherId, 'pkg.panels|A|alpha', 'pkg.panels|A|beta'], 'same key, two identities');
    assert.deepEqual(current.discovery.panels.map((panel) => panel.title), ['Weather', 'Alpha', 'Beta']);
    assert.deepEqual(labels(), ['Weather'], 'arriving panels do not open or select a tab by themselves');
    assert.equal(active(), 'Weather body', 'the selected service tab keeps the selection');

    await chooseFromPlus('pkg.panels|A|alpha');
    assert.deepEqual(labels(), ['Weather', 'Alpha']);
    assert.match(active(), /Alpha body/);
    await act(async () => [...mounted.container.querySelectorAll('[data-testid="tab"]')].find((node) => node.textContent === 'Alpha').click());
    assert.match(active(), /Alpha body/, 'the Alpha tab shows its own panel');
    await act(async () => current.discovery.openPanel({ packageId: 'pkg.panels', instanceKey: 'A', viewId: 'beta' }));
    assert.match(active(), /Beta body/, 'the other panel opens by its declared view');
    assert.equal(current.discovery.openPanel('pkg.panels|A|beta'), true, 'or by its tab identity');
    await act(async () => [...activePanel().querySelectorAll('button')].find((node) => node.textContent === 'Ping Beta').click());
    assert.deepEqual(page.plugins['pkg.panels'].calls, ['Beta'], 'the Beta panel answers with its own identity');

    // Removing one panel leaves the other one in place and operable.
    clear(runtime, { sessionId: SESSION, slotId: SLOT, packageId: 'pkg.panels', instanceKey: 'A',
      source: 'page', viewId: 'alpha' });
    await until(() => labels().length === 2, 'only the Alpha tab leaves');
    assert.deepEqual(labels(), ['Weather', 'Beta']);
    assert.match(active(), /Beta body/);
    await act(async () => [...activePanel().querySelectorAll('button')].find((node) => node.textContent === 'Ping Beta').click());
    assert.deepEqual(page.plugins['pkg.panels'].calls, ['Beta', 'Beta'], 'the Beta panel still answers after Alpha is gone');

    // A panel hidden by its preference parks its tab; showing it again brings the tab back without selecting it.
    await act(async () => [...mounted.container.querySelectorAll('[data-testid="tab"]')].find((node) => node.textContent === 'Weather').click());
    assert.equal(active(), 'Weather body');
    await act(async () => writePreference('pkg.panels', showBeta, false));
    await until(() => labels().length === 1, 'the hidden panel parks its tab');
    assert.equal(active(), 'Weather body');
    await act(async () => writePreference('pkg.panels', showBeta, true));
    await until(() => labels().length === 2, 'the parked tab returns');
    assert.deepEqual(labels(), ['Weather', 'Beta']);
    assert.equal(active(), 'Weather body', 'the restored tab does not take the selection');
  });

test('a session panel reaches the questions of its conversation through ops.conversation; other views cannot',
  async (t) => {
    const dom = installDom(t);
    const transport = createMockTransport();
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    t.after(() => runtime.dispose());
    const SESSION = 'conversation-queries-session';
    const NEXT = 'conversation-queries-next';
    const SLOT = 'conversation.panel.right';
    const UNAVAILABLE = 'WebUI operation is unavailable in the current context';
    const page = await loadPage(t, [{
      ...descriptor('pkg.nav', [view('panel', SLOT, 'session'), view('app', FOOTER, 'application'),
        view('plain', BELOW, 'session')]),
      source: `
export const state = { ready: {}, outcomes: [] };
const probe = async (ops) => {
  try { return (await ops.conversation.queries()).map((query) => query.key); }
  catch (error) { return error.message; }
};
export function register(registrar) {
  for (const viewId of ['app', 'plain']) {
    registrar.registerEventHandler('ui.ready', async (_event, ops) => { state.ready[viewId] = [ops.page.scope, await probe(ops)]; },
      { viewId });
  }
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    state.ready.panel = [ops.page.scope, ops.page.sessionId, await probe(ops)];
    await ops.ui.render({ root: { component: 'Panel', props: { title: 'Navigator' }, children: [
      { component: 'Button', props: { value: 'Reveal' }, events: { 'ui.click': { id: 'reveal', args: { key: 'q-2' } } } },
    ] } });
  }, { viewId: 'panel' });
  registrar.registerEventHandler('ui.click', async ({ input }, ops) => {
    try { state.outcomes.push([ops.page.sessionId, await ops.conversation.reveal(input.args.key)]); }
    catch (error) { state.outcomes.push([ops.page.sessionId, error.message]); }
  }, { actionId: 'reveal' });
}`,
    }]);
    const plugin = page.plugins['pkg.nav'];
    const asked = [];
    const reveals = [];
    const conversation = {
      queries: (sid) => { asked.push(sid); return [{ key: 'q-1' }, { key: 'q-2' }]; },
      reveal: (sid, key) => { reveals.push([sid, key]); return Promise.resolve(key === 'q-2'); },
    };
    let navigate;
    let current;
    function Panels() {
      const [sessionId, setSessionId] = useState(SESSION);
      navigate = setSessionId;
      const discovery = useWebUIPanels({ slotId: SLOT, sessionId, conversation });
      current = discovery;
      const tabs = useWebUIPluginPanelTabs({ slotId: SLOT, sessionId, ...discovery });
      return createElement('div', null,
        discovery.localViews,
        createElement(WebUIHost, { slotId: FOOTER }),
        createElement(WebUIHost, { slotId: BELOW, sessionId }),
        createElement('div', { 'data-testid': 'active' },
          tabs.tabs.find((tab) => tab.key === tabs.activeTabKey)?.content ?? null));
    }
    const mounted = await mountTree(dom, createElement(WebUIExtensionRoot,
      { startup: page.startup, subscribePublicationChanged: () => () => {} },
      createElement(I18nextProvider, { i18n: await pageI18n() },
        createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, createElement(Panels)))));
    await until(() => current.panels.some((panel) => panel.packageId === 'pkg.nav'), 'the navigator panel is discovered');
    await act(async () => current.openPanel({ packageId: 'pkg.nav', instanceKey: 'panel' }));
    await until(() => buttonIn(mounted.container, 'Reveal'), 'the navigator panel is shown');
    // Application views and session views of a host without the capability reject like any other unavailable Ops.
    await until(() => Object.keys(plugin.state.ready).length === 3, 'every view answered its ready notification');
    assert.deepEqual(plugin.state.ready.panel, ['session', SESSION, ['q-1', 'q-2']]);
    assert.deepEqual(plugin.state.ready.app, ['application', UNAVAILABLE]);
    assert.deepEqual(plugin.state.ready.plain, ['session', UNAVAILABLE], 'a session view of another host has no binding');
    assert.deepEqual(asked, [SESSION], 'the binding is fixed to the conversation the panel is shown in');
    await act(async () => buttonIn(mounted.container, 'Reveal').click());
    await until(() => plugin.state.outcomes.length === 1, 'the click reached the package');
    assert.deepEqual(reveals, [[SESSION, 'q-2']], 'the package only names the key; the host names the conversation');
    assert.deepEqual(plugin.state.outcomes, [[SESSION, true]]);
    // Another conversation: the same package sees only that conversation from now on.
    await act(async () => navigate(NEXT));
    await until(() => plugin.state.ready.panel?.[1] === NEXT, 'the panel is shown in the next conversation');
    assert.deepEqual(plugin.state.ready.panel, ['session', NEXT, ['q-1', 'q-2']]);
    assert.deepEqual(asked, [SESSION, NEXT]);
    assert.deepEqual(reveals, [[SESSION, 'q-2']], 'nothing is revealed for a conversation the plugin did not act in');
  });

test('a single slot keeps the service frame first; without one the page instance registered first shows', (t) => {
  withStorage(t);
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  const SLOT = 'task.function.main';
  runtime.mountSlot('', SLOT);
  const shown = () => selectSlotInstances(runtime, '', SLOT).shown.map((instance) => instance.target.instanceKey);
  const target = (viewId, instanceKey) => ({ ...address(SLOT, instanceKey), viewId });
  const show = { key: 'lab.show', default: false };
  const stored = 'jiuwenswarm.webui.preference.v1:["pkg.page","lab.show"]';

  // The first instance is hidden, so the single place is free for the second one.
  submit(runtime, target('first', 'first'), text('first'), { visibleWhen: show });
  targeted(runtime, target('second', 'second'));
  assert.deepEqual(shown(), ['second']);
  window.localStorage.setItem(stored, 'true');
  assert.deepEqual(shown(), ['first'], 'two visible page instances: the one registered first keeps the place');
  submit(runtime, target('second', 'second'), text('drawn again'));
  assert.deepEqual(shown(), ['first'], 'a page frame drawn later does not take the place');
  clear(runtime, target('first', 'first'));
  assert.deepEqual(shown(), ['second']);

  // A service frame takes the place from a page instance; between service frames the latest one wins.
  const service = (instanceKey) => serviceTarget(SLOT, instanceKey);
  transport.injectRenderFrame(serviceFrame(service('login')));
  assert.deepEqual(shown(), ['login']);
  transport.injectRenderFrame(serviceFrame(service('other')));
  assert.deepEqual(shown(), ['other'], 'the latest service frame wins');
  transport.injectRenderFrame(serviceFrame(service('login'), 2));
  assert.deepEqual(shown(), ['login']);
  transport.injectClearFrame({ target: service('login'), revision: 3 });
  assert.deepEqual(shown(), ['other'], 'the other service frame is still there');
  transport.injectClearFrame({ target: service('other'), revision: 2 });
  assert.deepEqual(shown(), ['second'], 'without a service frame the page instance shows again');

  // A slot outside the catalog is no legal place to show anything.
  assert.deepEqual(selectSlotInstances(runtime, '', 'not.a.registered.slot'), { matching: [], shown: [] });
});
