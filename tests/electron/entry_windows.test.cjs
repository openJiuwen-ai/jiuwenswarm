const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter, once } = require('node:events');
const { createEntryWindows, entryUrlMatches, shellBounds } = require('../../jiuwenswarm/channels/desktop/electron/entry_windows.cjs');
const { validEntryWindows } = require('../../jiuwenswarm/channels/desktop/electron/desktop_webui_brand.cjs');

const dimensions = {
  compact: { width: 800, height: 666, minWidth: 640, minHeight: 560 },
  standard: { width: 1440, height: 900, minWidth: 1280, minHeight: 640 },
};
const target = { indexUrl: '/webui/releases/' + '1'.repeat(64) + '/index.json', packageId: 'demo', id: 'gate' };
const profiles = {
  compact: { ...dimensions.compact, frame: false, controls: ['close', 'quit'] },
  standard: { ...dimensions.standard, frame: false, controls: ['close', 'toggleFullscreen'] },
};
const startup = { indexUrl: target.indexUrl, requiredEntry: target, entryWindows: profiles };
const single = { signin: { ...dimensions.compact, frame: true, controls: ['close', 'minimize'] } };

test('every entry window role requires explicit frame and control settings', () => {
  assert.equal(validEntryWindows(profiles), true);
  assert.equal(validEntryWindows(single), true);
  for (const bad of [null, {}, dimensions, { ...profiles, url: '/test' },
    { workspace: single.signin }, { 'outside/path': single.signin },
    { signin: { ...single.signin, frame: 'true' } },
    { signin: { ...single.signin, controls: ['minimize', 'minimize'] } },
    { signin: { ...single.signin, controls: ['fullscreen'] } },
    { signin: single.signin, compact: dimensions.compact },
    ...[{}, { width: 4 }, { width: 4097 }, { width: 800.5 }, { minWidth: 801 }, { url: 'https://example' }]
      .map(fields => ({ ...profiles, compact: Object.keys(fields).length ? { ...profiles.compact, ...fields } : {} }))]) {
    assert.equal(validEntryWindows(bad), false);
  }
});

test('native geometry is centered on the source display with all minimums clamped to its work area', () => {
  assert.deepEqual(shellBounds(dimensions.standard, { workArea: { x: -920, y: 100, width: 600, height: 400 } }, 'darwin'),
    { x: -920, y: 100, width: 600, height: 400, minWidth: 600, minHeight: 400 });
  assert.deepEqual(shellBounds(dimensions.compact, { workArea: { x: -2200, y: 100, width: 1600, height: 900 } }, 'linux'),
    { x: -1800, y: 217, width: 800, height: 666, minWidth: 640, minHeight: 560 });
});

test('a Windows secondary monitor centers inside a left taskbar and clamps above a bottom taskbar', () => {
  const display = { bounds: { x: -1366, y: -180, width: 1366, height: 768 },
    workArea: { x: -1318, y: -180, width: 1318, height: 728 } };
  assert.deepEqual(shellBounds(dimensions.compact, display),
    { x: -1059, y: -149, width: 800, height: 666, minWidth: 640, minHeight: 560 });
  assert.deepEqual(shellBounds(dimensions.standard, display),
    { x: -1318, y: -180, width: 1318, height: 728, minWidth: 1280, minHeight: 640 });
});

test('only main application documents at the launched HTTP origin qualify', () => {
  const origin = 'http://127.0.0.1:65173';
  for (const path of ['/', '/index.html?dt=sample', '/chat', '/chat/new', '/chat/session%2F2',
    '/chat/work%3Aabc', '/chat/new/cloud', '/chat/new/example.work_2',
    '/design/project/session', '/groups/g', '/system-plugin-recovery']) assert.ok(entryUrlMatches(origin + path, origin));
  for (const address of ['https://another.local/', origin + '/extension-assets/x/1/ui.html',
    origin + '/chat/source/foo/bar/bad/42', origin + '/chat/new/local', origin + '/chat/new/work/42',
    origin + '/webui/releases/index.html', origin + '/bubble.html']) {
    assert.equal(entryUrlMatches(address, origin), false);
  }
});

test('the old shell survives until native show, including after a failed transition', async () => {
  const handlers = new Map(), windows = [];
  const showRequests = new EventEmitter();
  const area = { x: 0, y: 0, width: 1600, height: 1000 };
  let simulateFailure = true, owner, release = startup;
  class Window extends EventEmitter {
    constructor(options) {
      super();
      this.bounds = options;
      this.visible = false;
      this.children = new Set();
      this.contentView = { addChildView: view => this.children.add(view), removeChildView: view => this.children.delete(view) };
      windows.push(this);
    }
    getBounds() { return this.bounds; }
    getContentBounds() { return this.bounds; }
    show() {
      if (simulateFailure && this.bounds.width === dimensions.compact.width) {
        reentrant = present(event, { ...target, role: 'standard' }, 'lease');
        void reentrant.catch(() => {});
        throw new Error('Display failed');
      }
      if (simulateFailure) this.visible = true;
      showRequests.emit('show', this);
    }
    isVisible() { return this.visible; }
    focus() {}
    destroy() { this.destroyed = true; this.emit('closed'); }
    isDestroyed() { return !!this.destroyed; }
  }
  class View {
    constructor() { this.webContents = { mainFrame: { url: 'http://127.0.0.1/' }, focus() {}, isDestroyed() { return false; } }; }
    setBounds() {}
  }
  const manager = createEntryWindows({ BaseWindow: Window, WebContentsView: View,
    screen: { getDisplayMatching: () => ({ workArea: area, bounds: area }), getPrimaryDisplay: () => ({ workArea: area, bounds: area }) },
    options: { ...dimensions.standard, width: 1600 }, onAdopt: window => { owner = window; },
    getStartup: () => release, getFrontendUrl: () => 'http://127.0.0.1',
    authorizeEntry(_event, lease) {
      if (lease !== 'lease') throw new Error('Inactive desktop entry');
      return release;
    },
  });
  manager.register({ handle: (channel, callback) => handlers.set(channel, callback) });
  const present = handlers.get('desktop:entry-window:present');
  let reentrant;
  const first = manager.open();
  const event = { sender: first.webContents, senderFrame: first.webContents.mainFrame };
  assert.equal(manager.role, null);
  assert.equal(first.bounds.width, 1600, 'a new entry cannot select its window until it requests a role');
  assert.equal(manager.allowsControl('close', startup), true);
  assert.equal(manager.allowsControl('toggleMaximize', startup), false);
  assert.equal(first.isVisible(), false);
  await assert.rejects(present({ ...event, senderFrame: { ...event.senderFrame } }, { ...target, role: 'compact' }), /Untrusted/);
  await assert.rejects(present({ ...event, sender: {} }, { ...target, role: 'compact' }), /Untrusted/);
  await assert.rejects(present(event, { ...target, role: 'compact' }), /Inactive desktop entry/);
  await assert.rejects(present(event, { ...target, role: 'compact' }, 'lease'), /Display failed/);
  await assert.rejects(reentrant, /transition unavailable/);
  assert.equal(owner, first);
  assert.equal(first.isVisible(), true, 'the initial shell can display a retry after the new shell fails');
  assert.equal(first.children.size, 1);
  assert.ok(windows[1].isDestroyed());
  simulateFailure = false;
  const requested = once(showRequests, 'show');
  const transition = present(event, { ...target, role: 'compact' }, 'lease');
  const [compact] = await requested;
  assert.equal(owner, first);
  assert.equal(compact.isVisible(), false);
  assert.equal(first.isDestroyed(), false);
  compact.visible = true;
  compact.emit('show');
  await transition;
  assert.equal(manager.role, 'compact');
  assert.equal(owner.bounds.fullscreenable, false);
  assert.equal(manager.allowsControl('toggleFullscreen', release), false);
  assert.ok(first.isDestroyed());
  assert.equal(owner.children.size, 1);

  simulateFailure = true;
  await present(event, { ...target, role: 'standard' }, 'lease');
  assert.equal(manager.role, 'standard');
  assert.equal(owner.bounds.fullscreenable, true);
  assert.equal(manager.allowsControl('toggleFullscreen', release), true);
  assert.equal(owner.isVisible(), true, 'native visibility can be synchronous without a show event');
  release = { ...startup, entryWindows: single };
  simulateFailure = false;
  const showing = once(showRequests, 'show');
  const switching = present(event, { ...target, role: 'signin' }, 'lease');
  const [next] = await showing;
  next.visible = true;
  next.emit('show');
  await switching;
  assert.equal(owner.bounds.frame, true);
  assert.equal(owner.bounds.minimizable, true);
  assert.equal(owner.bounds.maximizable, false);
  assert.equal(owner.bounds.closable, true);
  assert.equal(owner.bounds.fullscreenable, false);
  assert.equal(manager.allowsControl('minimize', release), true);
  assert.equal(manager.allowsControl('toggleMaximize', release), false);
  assert.equal(manager.allowsControl('quit', release), false);
  assert.equal(manager.allowsControl('minimize', startup), false);
  await assert.rejects(present(event, { ...target, role: 'standard' }, 'lease'), /Undeclared/);
});
