import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, test } from 'node:test';
import { act, createElement } from 'react';
import { JSDOM } from 'jsdom';
import esbuild from 'esbuild';
import { createRequire } from 'node:module';

const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/', pretendToBeVisual: true });
class ResizeObserverStub { observe() {} unobserve() {} disconnect() {} }
dom.window.ResizeObserver = ResizeObserverStub;
globalThis.ResizeObserver = ResizeObserverStub;
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: dom.window.navigator });
after(() => dom.window.close());

// The bundled component loads react-i18next through CJS, so initialise that same instance.
const requireCjs = createRequire(import.meta.url);
const i18next = requireCjs('i18next');
const reactI18next = requireCjs('react-i18next');
const zh = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf-8'));
await i18next.use(reactI18next.initReactI18next).init({ lng: 'zh', showSupportNotice: false, resources: { zh: { translation: zh } } });

const { outputFiles } = await esbuild.build({
  stdin: {
    contents: `export { PtcRunCard } from './src/features/ptc/PtcRunCard';`,
    resolveDir: process.cwd(),
    loader: 'ts',
  },
  bundle: true, write: false, platform: 'node', format: 'cjs', packages: 'external',
  jsx: 'automatic', define: { 'import.meta.env': '{}' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
});
const mod = { exports: {} };
new Function('module', 'require', outputFiles[0].text)(mod, requireCjs);
const { PtcRunCard } = mod.exports;
const { createRoot } = await import('react-dom/client');

const SECTION_LABEL = '控制台与返回输出';

function makeRun(overrides = {}) {
  return {
    runId: 'ptc_run_1',
    anchorToolCallId: 'tc_run_1',
    toolCallIds: ['tc_run_1'],
    description: '统计 notes 目录下文件行数',
    code: 'console.log("a.txt: 3");',
    status: 'completed',
    durationMs: 1200,
    subCalls: [],
    consoleChunks: ['a.txt: 3', 'b.txt: 2', 'c.txt: 1'],
    outerResultText: '{"a":3,"b":2,"c":1}',
    ...overrides,
  };
}

function render(run) {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => root.render(createElement(PtcRunCard, { run })));
  return { host, root };
}

function sectionHeader(host, label) {
  return Array.from(host.querySelectorAll('button')).find((el) => (el.textContent || '').includes(label));
}

function svgClasses(header) {
  return Array.from(header.querySelectorAll('svg')).map((el) => el.getAttribute('class') || '');
}

test('PTC 运行卡片的「控制台与返回输出」标题只带展开箭头，不再多出 >_ 终端图标', () => {
  const { host, root } = render(makeRun());
  try {
    const header = sectionHeader(host, SECTION_LABEL);
    assert.ok(header, '应渲染「控制台与返回输出」区块标题');
    assert.equal(header.textContent.trim(), SECTION_LABEL, '标题文字应为「控制台与返回输出」');
    assert.deepEqual(
      svgClasses(header).map((name) => name.replace('lucide lucide-', '')),
      ['chevron-down'],
      '标题左侧只应有展开箭头一个图标，不应多出 >_ 终端图标',
    );
    // 同卡片的其他区块标题保持同样结构：箭头 + 文字
    const scriptHeader = sectionHeader(host, 'JavaScript 脚本');
    assert.ok(scriptHeader, '应渲染 JavaScript 脚本区块标题');
    assert.deepEqual(
      svgClasses(scriptHeader).map((name) => name.replace('lucide lucide-', '')),
      ['chevron-right'],
      '脚本区块标题只有展开箭头',
    );
  } finally {
    act(() => root.unmount());
    host.remove();
  }
});

test('「控制台与返回输出」区块可折叠展开并展示输出内容', () => {
  const { host, root } = render(makeRun());
  try {
    const header = sectionHeader(host, SECTION_LABEL);
    assert.ok(header, '应渲染「控制台与返回输出」区块标题');
    assert.equal(header.getAttribute('aria-expanded'), 'true', '有输出时区块默认展开');
    assert.match(host.textContent, /"a":3/, '展开后应显示返回输出内容');
    act(() => header.click());
    assert.equal(header.getAttribute('aria-expanded'), 'false', '点击标题可折叠输出区');
    act(() => header.click());
    assert.equal(header.getAttribute('aria-expanded'), 'true', '再次点击标题可展开输出区');
  } finally {
    act(() => root.unmount());
    host.remove();
  }
});

test('只有 console 输出时区块内显示多行控制台内容', () => {
  const { host, root } = render(makeRun({ outerResultText: undefined }));
  try {
    assert.match(host.textContent, /a\.txt: 3/, '展开后应显示首行控制台输出');
    assert.match(host.textContent, /c\.txt: 1/, '多行控制台输出都应显示');
  } finally {
    act(() => root.unmount());
    host.remove();
  }
});

test('运行中和失败状态下的输出区标题同样只有展开箭头', () => {
  for (const run of [
    makeRun({ status: 'running', outerResultText: undefined, consoleChunks: ['a.txt: 3'] }),
    makeRun({ status: 'failed', outerResultText: 'PTC 执行失败：脚本运行超时' }),
  ]) {
    const { host, root } = render(run);
    try {
      const header = sectionHeader(host, SECTION_LABEL);
      assert.ok(header, '有输出内容时应渲染「控制台与返回输出」区块');
      assert.deepEqual(
        svgClasses(header).map((name) => name.replace('lucide lucide-', '')),
        [run.status === 'running' ? 'chevron-down' : 'chevron-down'],
        '状态为 ' + run.status + ' 时标题左侧也只有展开箭头',
      );
      assert.equal(
        svgClasses(header).some((name) => name.includes('lucide-terminal')),
        false,
        '状态为 ' + run.status + ' 时不应出现冗余的 >_ 终端图标',
      );
    } finally {
      act(() => root.unmount());
      host.remove();
    }
  }
});

test('没有任何输出时仍不渲染「控制台与返回输出」区块', () => {
  const { host, root } = render(makeRun({ status: 'running', consoleChunks: [], outerResultText: undefined }));
  try {
    assert.equal(sectionHeader(host, SECTION_LABEL), undefined, '无输出时该区块保持隐藏');
  } finally {
    act(() => root.unmount());
    host.remove();
  }
});
