// B-L9② tooltip 残留回归：合成新版本按钮的悬停 tooltip 必须与按钮同生命周期。
//
// 旧实现把 tooltip 坐标状态提升在 SkillPanel/index.tsx，靠按钮 mouseleave 清除；
// 悬停中按钮被卸载（切页签/关闭详情）时 mouseleave 不触发，fixed +
// pointer-events-none 的 tooltip 永久残留。新实现把状态收进
// SynthesizeNewVersionButton，卸载即随 state 一并丢弃。
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: dom.window.navigator });
const { createRoot } = await import('react-dom/client');
await i18next.use(initReactI18next).init({
  lng: 'zh', showSupportNotice: false, resources: { zh: { translation: {} } },
});
const { SynthesizeNewVersionButton } = await import(
  '../node_modules/.cache/skill-synthesize-tooltip/SkillPanelWidgets.mjs'
);

const readSrc = (relative) =>
  readFileSync(fileURLToPath(new URL(`../${relative}`, import.meta.url)), 'utf8');

// TopAnchorTooltip 无 testid：按「fixed 定位 + 水平居中 transform」识别悬浮层
const findTooltip = () =>
  Array.from(document.querySelectorAll('div.fixed')).find(
    (el) => el.style.transform === 'translateX(-50%)',
  );
// bundle 的 import 链加载真实 zh 资源，按钮文案=「重建技能」；本测试单按钮场景按唯一 button 定位
const findButton = () => document.querySelector('button');

test('hover shows the fixed tooltip and mouseleave clears it', async () => {
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () =>
      root.render(
        React.createElement(SynthesizeNewVersionButton, { rebuildLoading: false, onRebuild: () => {} }),
      ),
    );
    const btn = findButton();
    assert.ok(btn, 'synthesize button renders');
    assert.ok(!findTooltip(), 'no tooltip before hover');
    await act(async () =>
      btn.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })),
    );
    const tip = findTooltip();
    assert.ok(tip, 'tooltip appears on hover');
    assert.equal(tip.textContent, '将积累的技能经验与原技能合成，生成新的版本');
    await act(async () =>
      btn.dispatchEvent(new window.MouseEvent('mouseout', { bubbles: true })),
    );
    assert.ok(!findTooltip(), 'mouseleave clears the tooltip');
  } finally {
    await act(async () => root.unmount());
  }
});

test('unmounting the button unmounts its tooltip (no stale fixed overlay)', async () => {
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () =>
      root.render(
        React.createElement(SynthesizeNewVersionButton, { rebuildLoading: false, onRebuild: () => {} }),
      ),
    );
    const btn = findButton();
    await act(async () =>
      btn.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })),
    );
    assert.ok(findTooltip(), 'tooltip visible while hovering');
    // 悬停中按钮被卸载（切页签/关闭详情的等价形态）：旧实现 tooltip 残留，
    // 新实现 tooltip 随组件卸载一并消失，且无需 mouseleave 参与。
    await act(async () => root.render(React.createElement('div', null)));
    assert.ok(!findTooltip(), 'tooltip must not outlive the button');
    assert.equal(findButton(), null, 'button itself is gone');
  } finally {
    await act(async () => root.unmount());
  }
});

test('legacy panel-level tooltip state is gone from the sources (guard)', () => {
  const widgets = readSrc('src/components/SkillPanel/SkillPanelWidgets.tsx');
  assert.ok(
    widgets.includes('export function SynthesizeNewVersionButton'),
    'button + tooltip lives in its own component',
  );
  const detail = readSrc('src/components/SkillPanel/SkillDetailView.tsx');
  assert.ok(
    detail.includes('<SynthesizeNewVersionButton'),
    'detail view renders the self-contained button',
  );
  assert.ok(
    !detail.includes('setSynthesizeTooltip'),
    'detail view no longer writes panel-level tooltip state',
  );
  const panel = readSrc('src/components/SkillPanel/index.tsx');
  assert.ok(
    !panel.includes('synthesizeTooltip'),
    'panel no longer holds tooltip state nor renders the overlay',
  );
});
