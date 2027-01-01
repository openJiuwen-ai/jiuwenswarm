// Isolated, non-focusable status panel. No bridge, links, or external resources.
const { ipcRenderer } = require('electron');

window.addEventListener('DOMContentLoaded', () => {
  const style = document.createElement('style');
  style.textContent = `
    * { box-sizing:border-box; }
    body {
      margin:0; padding:0 12px; height:100vh; display:flex; align-items:center; gap:11px;
      color:#fff; background:#1b2a40; border-radius:18px; font:13px system-ui;
      border:1px solid #ffffff26; -webkit-app-region:drag; user-select:none;
    }
    .wave { display:flex; gap:2px; align-items:center; justify-content:center; width:34px;
            height:34px; background:#408bf4; flex-shrink:0; border-radius:50% }
    i { width:2px; height:8px; border-radius:2px; background:white }
    i:nth-child(even) { height:14px } i:nth-child(3) { height:20px }
    main { min-width:0; flex-grow:1 }
    strong, span { display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
    span { margin-top:3px; font-size:12px; color:#cbd9ef }
    button {
      background:#ff808433; color:#ffd3d3; padding:7px 13px; border-radius:11px; flex-shrink:0;
      font:inherit; font-weight:600; border:0; cursor:pointer; -webkit-app-region:no-drag;
    }
    button:hover { background:#ac3945; color:#fff }
  `;
  document.head.append(style);
  document.body.innerHTML = `<div class="wave" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></div>
    <main role="status"><strong>jiuwendive</strong><span></span></main><button type="button">Stop</button>`;
  const stop = document.querySelector('button');
  stop.addEventListener('click', () => ipcRenderer.send('jiuwendive:stop'));
  const labels = {
    starting: ['正在准备', 'Starting'],
    listening: ['正在听', 'Listening'],
    hearing: ['正在听', 'Listening'],
    partial: ['正在听', 'Listening'],
    transcribing: ['正在识别', 'Transcribing'],
    running: ['正在操作', 'Working'],
    question: ['等你回答', 'Waiting for you'],
  };
  ipcRenderer.on('jiuwendive:show', (_, zh, phase, text) => {
    if (!Object.hasOwn(labels, phase)) return;
    const hint = zh ? '连按两次 Esc 可停止' : 'Press Esc twice to stop';
    stop.textContent = zh ? '停止' : 'Stop';
    document.querySelector('strong').textContent = `jiuwendive · ${labels[phase][zh ? 0 : 1]}`;
    const detail = document.querySelector('span');
    detail.textContent = text || hint;
    detail.title = text || hint;
  });
});
