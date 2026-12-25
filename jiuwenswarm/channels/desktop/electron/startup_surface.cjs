// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
const path = require('node:path');
const {randomUUID} = require('node:crypto');
const {readAsset} = require('./startup_store.cjs');

// JSON parse errors can quote saved data. Filesystem errors and full stacks include local paths.
function startupErrorDetails(stage, error) {
  const details = {stage, name: error?.name ?? 'Error'};
  if (error?.code) details.code = error.code;
  if (error?.syscall) details.syscall = error.syscall;
  if (typeof error?.message === 'string' && !error.path && !error.syscall && error.name !== 'SyntaxError') {
    details.message = error.message.split('\n', 1)[0].slice(0, 256);
  }
  const frames = String(error?.stack ?? '').match(/(?:startup_\w+|main)\.cjs:\d+:\d+/g);
  if (frames) details.at = frames.slice(0, 4);
  return details;
}

const mediaOrigin = 'https://media.invalid';
const hostPage = 'https://startup.invalid/index.html';
const contentTypes = {
  '.html':'text/html; charset=utf-8', '.js':'text/javascript', '.mjs':'text/javascript', '.css':'text/css',
  '.png':'image/png', '.webp':'image/webp', '.svg':'image/svg+xml', '.gif':'image/gif', '.jpg':'image/jpeg',
  '.jpeg':'image/jpeg', '.json':'application/json', '.m4a':'audio/mp4', '.mp3':'audio/mpeg', '.wav':'audio/wav',
  '.ogg':'audio/ogg', '.woff':'font/woff', '.woff2':'font/woff2',
};

function respond(pkg, request) {
  if (request.url === hostPage) {
    return new Response('<!doctype html><html><meta charset="utf-8"><body></body></html>', {headers:{
      'Content-Type':'text/html',
      'Content-Security-Policy':"default-src 'none'; frame-src https://media.invalid; style-src 'unsafe-inline'; img-src data: https://media.invalid; media-src https://media.invalid",
    }});
  }
  const url = new URL(request.url);
  const name = url.pathname.slice(1);
  const type = contentTypes[path.extname(name)];
  if (url.origin !== mediaOrigin || !type || request.method !== 'GET') return new Response(null,{status:403});
  try {
    const data = readAsset(pkg,name);
    const headers = {
      'Content-Type':type, 'X-Content-Type-Options':'nosniff', 'Cache-Control':'no-store',
      'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors https://startup.invalid; script-src 'unsafe-inline' https://media.invalid; style-src 'unsafe-inline' https://media.invalid; img-src data: https://media.invalid; font-src https://media.invalid; media-src https://media.invalid; worker-src 'none'",
      'Access-Control-Allow-Origin':'null',
    };
    return new Response(data,{headers});
  } catch (error) {
    console.error('[startup] unable to read launch resource', startupErrorDetails('read-asset', error));
    return new Response(null,{status:404});
  }
}

/** An ephemeral session with no default-session cookies or external network access. */
function startSurface({window, WebContentsView, ipcMain, session, plan, store, locale, reduced, onResult}) {
  if (!plan.pkg || !plan.src) return null;
  const partition = session.fromPartition('startup-'+randomUUID(),{cache:false});
  partition.setPermissionRequestHandler((_wc,_permission,callback)=>callback(false));
  partition.setPermissionCheckHandler(()=>false);
  partition.webRequest.onBeforeRequest((details,callback)=>{
    const allowed = details.url === hostPage || details.url.startsWith(mediaOrigin+'/') || details.url.startsWith('data:image/');
    callback({cancel:!allowed});
  });
  partition.protocol.handle('https',request=>respond(plan.pkg,request));
  const view = new WebContentsView({webPreferences:{
    session:partition, preload:path.join(__dirname,'startup_preload.cjs'), sandbox:true, nodeIntegration:false,
    contextIsolation:true, backgroundThrottling:false, autoplayPolicy:plan.sound ? 'no-user-gesture-required':'user-gesture-required',
  }});
  const contents = view.webContents;
  let closed = false;
  let ready = false;
  let done = !plan.play;
  let timer;
  const fit = () => {
    const {width,height} = window.getContentBounds();
    view.setBounds({x:0,y:0,width,height});
  };
  function close() {
    if (closed) return;
    closed = true;
    clearTimeout(timer);
    ipcMain.removeListener('startup:surface',onMessage);
    window.removeListener('resize',fit);
    if (!window.isDestroyed()) window.contentView.removeChildView(view);
    if (!contents.isDestroyed()) contents.close();
    partition.protocol.unhandle('https');
  }
  function finish(reason) {
    if (closed || done) return;
    done = true;
    clearTimeout(timer);
    contents.setAudioMuted(true);
    console.log('[startup] media',reason,Date.now());
    try { store.complete(plan,reason); } catch { console.warn('[startup] playback receipt unavailable'); }
    onResult(reason);
    if (ready) return close();
    // The last animation frame may be a fade to a solid color. Keep the verified poster instead.
    contents.send('startup:wait');
  }
  function onMessage(event,action) {
    if (event.sender !== contents || event.senderFrame !== contents.mainFrame) return;
    if (action === 'audio-error') console.warn('[startup] playback audio unavailable');
    if (action === 'visible' && !window.isDestroyed() && !window.isVisible()) window.show();
    if (action === 'paint') console.log('[startup] media painted',Date.now());
    if (action === 'error' || action === 'complete' || (action === 'skip' && plan.skippable)) finish(action);
  }
  contents.setAudioMuted(!plan.sound);
  contents.setWindowOpenHandler(()=>({action:'deny'}));
  contents.on('will-navigate',event=>event.preventDefault());
  contents.on('will-frame-navigate',event=>{
    if (event.isMainFrame || !event.url.startsWith(mediaOrigin+'/')) event.preventDefault();
  });
  contents.on('render-process-gone',(_event,details)=>{
    if (!closed) console.error('[startup] renderer gone', {reason:details.reason,exitCode:details.exitCode});
    close();
  });
  window.contentView.addChildView(view);
  fit();
  window.on('resize',fit);
  window.once('closed',close);
  ipcMain.on('startup:surface',onMessage);
  contents.once('dom-ready',()=>{
    if (closed) return;
    contents.send('startup:show',{
      src:mediaOrigin+'/'+plan.src,poster:plan.poster && mediaOrigin+'/'+plan.poster,
      audio:plan.sound && plan.audio && mediaOrigin+'/'+plan.audio, sound:!!plan.sound,volume:plan.volume ?? 1,
      play:plan.play,skippable:plan.skippable,locale,reduced,
      name:plan.identity?.name ?? window.getTitle(), layout:plan.identity?.splash?.layout, label:plan.identity?.splash?.label?.[locale],
    });
  });
  if (plan.play) timer=setTimeout(()=>finish('timeout'),plan.maxDurationMs);
  void contents.loadURL(hostPage).catch(error=>{
    if (!closed) console.error('[startup] unable to load launch surface', startupErrorDetails('load-surface',error));
    close();
  });
  return {close, fail:()=>finish('error'), active:()=>!closed, ready() {
    if (ready || closed) return;
    ready = true;
    console.log('[startup] Web painted',Date.now());
    if (done) close();
  }};
}

module.exports = {startSurface,respond,startupErrorDetails};
