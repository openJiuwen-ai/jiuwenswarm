const { defaultEntryControls, entryWindowProfile } = require('./desktop_webui_brand.cjs');

const ENTRY_PREFIX = 'desktop:entry-window:';

function entryUrlMatches(actual, expected) {
  if (!actual || !expected) return false;
  const page = new URL(actual);
  const host = new URL(expected);
  if (host.protocol === 'file:') {
    return page.protocol === 'file:' && page.host === host.host && page.pathname === host.pathname;
  }
  return ['http:', 'https:'].includes(host.protocol) && page.origin === host.origin
    && /^\/(?:index\.html|system-plugin-recovery|chat(?:\/[^/]+)?|chat\/new\/(?!local(?:\/|$))[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}|groups(?:\/[^/]+)?|design\/[^/]+(?:\/[^/]+)?)?\/?$/.test(page.pathname);
}

function sameEntry(first, second) {
  return !!first && !!second && first.packageId === second.packageId && first.id === second.id;
}

function matchesEntry(target, startup) {
  return !!startup && startup.indexUrl === target.indexUrl && sameEntry(target, startup.requiredEntry);
}

function shellBounds(size, display) {
  const area = display.workArea;
  const width = Math.min(size.width, area.width);
  const height = Math.min(size.height, area.height);
  return {
    width, height, minWidth: Math.min(size.minWidth, width), minHeight: Math.min(size.minHeight, height),
    x: area.x + Math.floor((area.width - width) / 2), y: area.y + Math.floor((area.height - height) / 2),
  };
}

function sameProfile(first, second) {
  return ['width', 'height', 'minWidth', 'minHeight', 'frame'].every(key => first[key] === second[key])
    && first.controls.length === second.controls.length && first.controls.every(action => second.controls.includes(action));
}

// A single trusted JS realm moves between real native windows. Credentials, DOM and
// pending handlers stay inside that realm throughout a role change.
function createEntryWindows({ BaseWindow, WebContentsView, screen, options, onAdopt, getStartup,
  getFrontendUrl, authorizeEntry, isQuitting = () => false }) {
  const { webPreferences, ...windowOptions } = options;
  let view;
  let current;
  let role = null;
  let profile;
  let pending = false;
  let lastEntry;

  function layout(window) {
    const { width, height } = window.getContentBounds();
    view.setBounds({ x: 0, y: 0, width, height });
  }

  function shell(nextProfile) {
    const display = current ? screen.getDisplayMatching(current.getBounds()) : screen.getPrimaryDisplay();
    const window = new BaseWindow({
      ...windowOptions, ...shellBounds(nextProfile ?? options, display),
      frame: nextProfile?.frame ?? true,
      minimizable: nextProfile?.controls.includes('minimize') ?? true,
      maximizable: nextProfile?.controls.includes('toggleMaximize') ?? true,
      closable: nextProfile?.controls.includes('close') ?? true,
      fullscreenable: nextProfile?.controls.includes('toggleFullscreen') ?? true,
    });
    const contents = view.webContents;
    Object.assign(window, {
      webContents: contents,
      loadURL: url => contents.loadURL(url),
      loadFile: file => contents.loadFile(file),
    });
    window.on('resize', () => { if (window === current) layout(window); });
    window.on('focus', () => { if (window === current) view.webContents.focus(); });
    window.on('close', event => { if (pending && !isQuitting()) event.preventDefault(); });
    window.on('closed', () => {
      if (window !== current) return;
      current = undefined;
      view = undefined;
      role = null;
      profile = undefined;
      lastEntry = undefined;
      if (!contents.isDestroyed()) contents.close({ waitForBeforeUnload: false });
    });
    return window;
  }

  function open() {
    if (current) throw new Error('A desktop entry window is already open');
    view = new WebContentsView({ webPreferences });
    try {
      current = shell();
      current.contentView.addChildView(view);
      layout(current);
      onAdopt(current);
      return current;
    } catch (error) {
      if (current) current.destroy();
      else {
        view.webContents.close({ waitForBeforeUnload: false });
        view = undefined;
      }
      throw error;
    }
  }

  function checkSender(event) {
    if (!current || event.sender !== view.webContents || event.senderFrame !== view.webContents.mainFrame
      || !entryUrlMatches(event.senderFrame?.url, getFrontendUrl())) throw new Error('Untrusted entry window sender');
  }

  async function authorize(event, target, lease) {
    checkSender(event);
    const keys = ['indexUrl', 'packageId', 'id', 'role'];
    if (!target || typeof target !== 'object' || Object.keys(target).length !== keys.length
      || !keys.every(key => Object.hasOwn(target, key) && typeof target[key] === 'string')) {
      throw new Error('Invalid entry window request');
    }
    const workspace = target.role === 'workspace';
    if (!workspace || lease !== undefined) {
      const startup = await authorizeEntry(event, lease);
      checkSender(event);
      if (!sameEntry(target, startup?.requiredEntry)) throw new Error('Inactive entry window owner');
      if (!workspace && !entryWindowProfile(startup.entryWindows, target.role)) throw new Error('Undeclared entry window role');
      return startup;
    }
    const startup = await getStartup();
    checkSender(event);
    if (matchesEntry(target, startup) || (!startup?.requiredEntry && sameEntry(target, lastEntry?.requiredEntry))) return startup;
    throw new Error('Inactive entry window owner');
  }

  function showShell(window) {
    // The initial shell may already be displaying the packaged splash.
    if (window.isVisible()) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const complete = (error) => {
        clearTimeout(timeout);
        window.removeListener('show', show);
        window.removeListener('closed', closed);
        if (error) reject(error);
        else resolve();
      };
      const show = () => { if (window.isVisible()) complete(); };
      const closed = () => complete(new Error('Entry window closed before showing'));
      const timeout = setTimeout(() => complete(new Error('Entry window did not emit show')), 5000);
      window.once('show', show);
      window.once('closed', closed);
      try {
        window.show();
        // BaseWindow on macOS can become visible without emitting a new show event.
        show();
      } catch (error) { complete(error); }
    });
  }

  async function present(event, target, lease) {
    const startup = await authorize(event, target, lease);
    if (pending || isQuitting()) throw new Error('Entry window transition unavailable');
    const nextRole = target.role;
    const nextProfile = entryWindowProfile(startup?.entryWindows, nextRole);
    const sameShell = nextRole === 'workspace' ? role === 'workspace'
      : nextRole === role && sameEntry(startup.requiredEntry, lastEntry?.requiredEntry)
        && startup.requiredEntry.activation === lastEntry.requiredEntry.activation && sameProfile(nextProfile, profile);
    if (sameShell && nextRole === role && current.isVisible()) {
      lastEntry = startup?.requiredEntry ? startup : undefined;
      return;
    }
    pending = true;
    const previous = current;
    let next;
    try {
      next = sameShell ? previous : shell(nextProfile);
      if (next !== previous) {
        previous.contentView.removeChildView(view);
        next.contentView.addChildView(view);
        layout(next);
      }
      await showShell(next);
      if (isQuitting() || next.isDestroyed() || previous.isDestroyed()) throw new Error('Entry window transition interrupted');
      await authorize(event, target, lease);
      next.focus();
      view.webContents.focus();
    } catch (error) {
      if (next && next !== previous) {
        if (!next.isDestroyed()) next.contentView.removeChildView(view);
        if (!previous.isDestroyed() && !view.webContents.isDestroyed()) {
          previous.contentView.addChildView(view);
          layout(previous);
        }
        if (!next.isDestroyed()) next.destroy();
      }
      if (next !== previous && !isQuitting() && !previous.isDestroyed() && !view.webContents.isDestroyed()) {
        // Make the restored page available to its retry controls.
        try {
          if (!previous.isVisible()) await showShell(previous);
          previous.focus();
        } catch (showError) {
          throw new AggregateError([error, showError], error.message);
        }
      }
      throw error;
    } finally {
      pending = false;
    }
    current = next;
    role = nextRole;
    profile = nextProfile;
    lastEntry = startup?.requiredEntry ? startup : undefined;
    if (next !== previous) {
      onAdopt(next);
      previous.destroy();
    }
  }

  function allowsControl(action, startup) {
    if (profile) {
      const entry = startup?.requiredEntry;
      return sameEntry(entry, lastEntry.requiredEntry) && entry.activation === lastEntry.requiredEntry.activation
        && profile.controls.includes(action) && !!entryWindowProfile(startup.entryWindows, role)?.controls.includes(action);
    }
    return defaultEntryControls.includes(action);
  }

  function register(ipc) {
    ipc.handle(ENTRY_PREFIX + 'present', present);
  }

  return {
    open, register, allowsControl,
    get role() { return role; },
    get controls() { return profile?.controls; },
    get transitioning() { return pending; },
  };
}

module.exports = { createEntryWindows, entryUrlMatches, matchesEntry, sameEntry, shellBounds };
