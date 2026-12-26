// Only the trusted, isolated shell runs this preload. It exposes no bridge to page scripts.
const {ipcRenderer} = require('electron');
if (process.isMainFrame) {
  ipcRenderer.once('startup:show', (_event,options)=>{
    const {src,poster,audio,sound,play,skippable,locale,reduced,layout,name='WorkSwarm',label} = options;
    const send = action=>ipcRenderer.send('startup:surface',action);
    const body = document.body;
    body.style.cssText = 'margin:0;display:grid;place-content:center;justify-items:center;gap:20px;height:100vh;overflow:hidden;background:#0f172a;color:white;font:20px system-ui';
    const full = 'position:fixed;inset:0;width:100%;height:100%;object-fit:cover;border:0';
    const image = url=>{
      const img = document.createElement('img');
      img.src=url;
      img.style.cssText=full;
      body.append(img);
      return img;
    };
    const text=value=>{
      const p=document.createElement('div');
      p.textContent=value;
      body.append(p);
    };
    const painted=()=>{
      // A hidden native window may not receive animation callbacks. Reveal it on content readiness.
      send('visible');
      requestAnimationFrame(()=>requestAnimationFrame(()=>send('paint')));
    };
    if (!src.endsWith('.html')) {
      const img=image(src.endsWith('.svg') && layout==='viewport'?src+'#'+locale+(reduced?'-reduced-motion':''):src);
      if (layout !== 'viewport') {
        img.style.cssText='width:72px;height:72px;object-fit:contain';
        if (name) text(name);
        if (label) text(label);
      }
      img.onload=painted;
      img.onerror=()=>{
        img.remove();
        if (layout === 'viewport' && name) text(name);
        painted();
      };
      return;
    }
    const waitingImage = poster ? image(poster) : null;
    if (waitingImage) waitingImage.hidden=play;
    else if (name) text(name);
    const frame=document.createElement('iframe');
    const token=crypto.randomUUID().replaceAll('-','');
    const address=new URL(src);
    address.hash='webui-surface-token='+token;
    frame.sandbox='allow-scripts';
    frame.referrerPolicy='no-referrer';
    frame.style.cssText=full+';pointer-events:none';
    if (sound) frame.allow='autoplay';
    let started=false;
    const music=audio ? new Audio(audio) : null;
    if (music) music.volume=options.volume;
    function start() {
      if (started) return;
      started=true;
      frame.contentWindow.postMessage({type:'webui.surface',version:1,event:'start',
        context:{role:play?'splash':'background',visible:true,reducedMotion:reduced,locale,muted:!sound,volume:options.volume}},'*');
      if (music) void music.play().catch(()=>send('audio-error'));
      painted();
    }
    window.addEventListener('message',event=>{
      const message=event.data;
      if (!frame.contentWindow || event.source!==frame.contentWindow || message?.type!=='webui.surface'
        || message.version!==1 || message.token!==token) return;
      if (message.event==='ready') start();
      if (message.event==='complete' || message.event==='error') send(message.event);
    });
    frame.onload=start;
    frame.src=address.href;
    body.append(frame);
    if (skippable) {
      const skip=document.createElement('button');
      skip.textContent=locale==='zh'?'跳过':'Skip';
      skip.style.cssText='position:fixed;right:28px;bottom:28px;border:1px solid #ffffff66;border-radius:22px;background:#12172299;color:white;font:14px system-ui;padding:10px 22px;cursor:pointer';
      skip.onclick=()=>send('skip');
      body.append(skip);
    }
    ipcRenderer.once('startup:wait',()=>{
      music?.pause();
      if (music) music.removeAttribute('src');
      const visible = waitingImage?.naturalWidth ? waitingImage : null;
      body.replaceChildren();
      if (visible) {
        visible.hidden=false;
        body.append(visible);
      }
      else if (name) text(name);
    });
  });
}
