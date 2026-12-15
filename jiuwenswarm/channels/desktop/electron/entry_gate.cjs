const { randomUUID } = require('node:crypto');
const { entryUrlMatches, matchesEntry } = require('./entry_windows.cjs');

const PREFIX = 'desktop:entry-gate:';
const behaviors = new Set(['host', 'hide', 'close', 'quit']);

function createEntryGate({ getWindow, getStartup, getFrontendUrl, quit, credentials, supportsCredentials,
  canControl = () => true, allowsControl = action => action === 'close' || action === 'quit',
  platform = process.platform }) {
  let active;

  function isSupportedSender(event) {
    const window = getWindow();
    return Boolean(window && !window.isDestroyed() && event.sender === window.webContents
      && event.senderFrame === event.sender.mainFrame);
  }

  function isTrustedMainFrame(event) {
    return isSupportedSender(event) && entryUrlMatches(event.senderFrame.url, getFrontendUrl());
  }

  function selected(target, startup) {
    const entry = startup?.requiredEntry;
    return !!entry && target.packageId === entry.packageId && target.id === entry.id
      && target.activation === (entry.activation ?? null)
      && (target.activation !== null || matchesEntry(target, startup));
  }

  async function authorize(event, lease) {
    const owner = active;
    if (!isTrustedMainFrame(event) || !owner || owner.lease !== lease || owner.frame !== event.senderFrame) {
      throw new Error('Inactive desktop entry');
    }
    const startup = await getStartup();
    if (active !== owner || !isTrustedMainFrame(event) || !selected(owner.target, startup)) {
      throw new Error('Inactive desktop entry');
    }
    return startup;
  }

  function reset(sender) {
    if (active?.sender === sender) active = undefined;
  }

  function windowOwner(window) {
    return window && !window.isDestroyed() && active?.sender === window.webContents
      && active.frame === window.webContents.mainFrame ? active : undefined;
  }

  function handleWindowClose(event, window) {
    const { behavior = 'host' } = windowOwner(window) ?? {};
    if (behavior === 'host') return false;
    if (behavior === 'close') return true;
    event.preventDefault();
    if (behavior === 'hide') window.hide();
    else quit();
    return true;
  }

  function register(ipc) {
    ipc.handle(PREFIX + 'activate', async (event, target, behavior) => {
      const fields = ['indexUrl', 'packageId', 'id', 'activation'];
      if (!isTrustedMainFrame(event) || !target || typeof target !== 'object' || Object.keys(target).length !== fields.length
        || !fields.every(key => Object.hasOwn(target, key)) || !behaviors.has(behavior)) {
        throw new Error('Inactive desktop entry');
      }
      const startup = await getStartup();
      if (!isTrustedMainFrame(event) || !selected(target, startup)) throw new Error('Inactive desktop entry');
      // A different release can retain the same entry. Ask the renderer to load
      // the committed release before granting any lease for its document.
      if (startup.indexUrl !== target.indexUrl) return { publicationChanged: true };
      if (active?.frame === event.senderFrame && selected(active.target, startup)) {
        throw new Error('Desktop entry already active');
      }
      const lease = randomUUID();
      const credentialSupport = { supported: supportsCredentials(), platform };
      active = { lease, sender: event.sender, frame: event.senderFrame, target, behavior };
      return { lease, credentialSupport };
    });
    ipc.handle(PREFIX + 'release', (event, lease) => {
      if (isTrustedMainFrame(event) && active?.lease === lease && active.frame === event.senderFrame) active = undefined;
    });
    ipc.handle(PREFIX + 'control', async (event, lease, action) => {
      const startup = await authorize(event, lease);
      if (!canControl()) throw new Error('Entry window transition unavailable');
      if (!allowsControl(action, startup)) throw new Error('Undeclared entry window control');
      const window = getWindow();
      const maximized = window.isMaximized();
      if (action === 'close') window.close();
      else if (action === 'quit') quit();
      else if (action === 'minimize') window.minimize();
      else if (action === 'toggleFullscreen') window.setFullScreen(!window.isFullScreen());
      else if (action === 'toggleMaximize') {
        if (maximized) window.unmaximize();
        else window.maximize();
        return { maximized: window.isMaximized() };
      }
      return { maximized };
    });
    ipc.handle(PREFIX + 'credentials', async (event, lease, request) => {
      await authorize(event, lease);
      if (!credentials || !supportsCredentials()) throw new Error('Credential storage unavailable');
      return credentials(active.target.packageId, request);
    });
  }

  return { register, authorize, isSupportedSender, reset, handleWindowClose, closeOwner: window => windowOwner(window)?.lease };
}

function registerEntryGateIpc(ipc, gate) {
  // The download view shares the workspace preload and waits for this synchronous reply.
  ipc.on(PREFIX + 'support', event => {
    event.returnValue = gate?.isSupportedSender(event) ?? false;
  });
  gate?.register(ipc);
}

module.exports = { createEntryGate, registerEntryGateIpc };
