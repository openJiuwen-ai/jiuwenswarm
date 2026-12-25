import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { Simulate } from 'react-dom/test-utils';
import { JSDOM } from 'jsdom';
import { build } from 'esbuild';

// AddContentDrawer 自定义日期缺陷（B-M1）行为测试：
// 手输自由文本（如 "abc"）过去会走到 toISOString() 抛 RangeError（提交静默失败）；
// 日期错误在首次输入时可见，并同步拦截保存。

const frontend = fileURLToPath(new URL('../', import.meta.url));
const output = new URL('../node_modules/.cache/personal-context-daterange/', import.meta.url);

// fixture 的 fixed 日期是 RFC 3339 UTC 时间戳（2026-12-01T00:00:00Z），经
// rfc3339ToLocalDate 转本地日期后才成为日历初始月；负 UTC 偏移时区会把它转成
// 2026-11-30，回位断言的「12月」就不再成立。pin 住时区让用例在任何机器一致
//（同文件其余用例只用手输本地日期，不受时区影响）。
process.env.TZ = 'Asia/Shanghai';

await build({
  entryPoints: ['src/components/PersonalContext/AddContentDrawer.tsx'],
  absWorkingDir: frontend,
  outdir: fileURLToPath(output),
  outbase: 'src',
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  plugins: [{
    name: 'daterange-ui-boundaries',
    setup(plugin) {
      const mocks = new Map([
        ['./webClient', 'export const webRequest = async () => ({}); export const webClient = {};'],
        ['../../stores', 'export const usePersonalContextStore = () => globalThis.__pcDateRangeStore;'],
        ['react-i18next', 'export const useTranslation = () => ({ t: (key) => key });'],
        ['../../features/settings/settingsNavigation', 'export const requestSettingsModule = () => {};'],
        ['../../features/workspace/projectDirectoryPicker', 'export const isProjectDirectoryPickerSupported = () => true; export const selectProjectDirectory = async () => ({ ok: false });'],
        ['../../features/workspace/localFilePicker', 'export const isDesktopLocalFilePicker = () => false; export const isLocalFilePickerSupported = () => true; export const selectLocalFiles = async () => ({ ok: false });'],
        ['../../components/ui/Toast/toastStore', 'export const toast = { open() {} };'],
      ]);
      plugin.onResolve({ filter: /\.svg\?react$/ }, (args) => ({ path: args.path, namespace: 'daterange-icon' }));
      plugin.onLoad({ filter: /.*/, namespace: 'daterange-icon' }, () => ({ contents: 'export default function SvgIconStub() { return null; }' }));
      plugin.onResolve({ filter: /.*/ }, (args) => mocks.has(args.path) ? { path: args.path, namespace: 'daterange' } : null);
      plugin.onLoad({ filter: /.*/, namespace: 'daterange' }, (args) => ({ contents: mocks.get(args.path) }));
    },
  }],
});
const module = await import(new URL('components/PersonalContext/AddContentDrawer.js', output));
const { AddContentDrawer, isValidDateInput } = module;

async function withDrawer(run) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  const globals = { window: dom.window, document: dom.window.document, HTMLElement: dom.window.HTMLElement, IS_REACT_ACT_ENVIRONMENT: true };
  const originals = new Map(Object.keys(globals).map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  const submissions = [];
  // 提交抛错让抽屉保持打开：本测试只关心 UI 态（submitAttempted/错误条），提交
  // 成功会走关闭抽屉的回调，后续断言就没 DOM 可查了。
  globalThis.__pcDateRangeStore = {
    config: { master_enabled: true, collection_enabled: true },
    createService: async (...args) => { submissions.push(args); throw new Error('submission stubbed off'); },
    updateService: async (...args) => { submissions.push(args); throw new Error('submission stubbed off'); },
    pendingWrites: {},
    isProviderAuthorized: () => true,
  };
  const root = createRoot(dom.window.document.getElementById('root'));
  try {
    // 编辑模式：service_id 已填（name 门禁满足）；time_range fixed 让初始态即
    // custom + 合法日期（timeRangeFromConfig 从 RFC 3339 回读 YYYY-MM-DD）。
    await act(async () => root.render(createElement(AddContentDrawer, {
      initialProvider: 'browser_bookmarks',
      editService: {
        service_id: 'notes',
        provider: 'browser_bookmarks',
        interval_seconds: 86400,
        max_items_per_run: 20,
        source: {},
        time_range: { mode: 'fixed', start_at: '2026-12-01T00:00:00Z', end_at: '2026-12-31T00:00:00Z' },
      },
      onClose() {},
      onCreated() {},
    })));
    const change = async (input, value) => {
      assert.ok(input, 'input must exist');
      await act(async () => Simulate.change(input, { target: { value } }));
    };
    await run({ document: dom.window.document, submissions, change });
  } finally {
    await act(async () => root.unmount());
    delete globalThis.__pcDateRangeStore;
    for (const [key, value] of originals) {
      if (value) Object.defineProperty(globalThis, key, value);
      else delete globalThis[key];
    }
    dom.window.close();
  }
}

// 通过日历弹窗把手输起始日期改成给定值并确认关闭（advanced 区须先展开一次）。
async function retypeStartDate(document, change, value, errorKey) {
  await act(async () => document.querySelector('[data-testid="personal-context-date-range"]').click());
  const startInput = document.querySelector('[data-testid="personal-context-calendar-start-input"]');
  await change(startInput, value);
  const error = document.getElementById('personal-context-calendar-range-error');
  assert.equal(error?.textContent, errorKey);
  if (errorKey) assert.equal(startInput.getAttribute('aria-describedby'), error.id);
  await act(async () => document.querySelector('.pc-drawer__calendar-confirm').click());
}

test('a hand-typed invalid date disables submit before toISOString can throw', async () => {
  await withDrawer(async ({ document, change, submissions }) => {
    const submit = document.querySelector('.pc-drawer__foot-btn--primary');
    assert.equal(submit.disabled, false, 'well-formed dates keep the editor submittable');
    // 采集时间在高级区里，默认收起；展开一次，retypeStartDate 可反复调用。
    await act(async () => document.querySelector('.pc-drawer__advanced-toggle').click());

    // "abc" 在修复前的基线上会进入 handleSubmit 并在 dateToStartRFC3339 的
    // toISOString() 处抛 RangeError（unhandled rejection、提交无反应）。
    await retypeStartDate(document, change, 'abc', 'personalContext.addContent.dateRangeInvalid');
    assert.equal(submit.disabled, true, 'non-date text must block submit');
    assert.equal(submissions.length, 0);
  });
});

test('a reversed date range shows a linked field error before any submit and recovers on correction', async () => {
  await withDrawer(async ({ document, change, submissions }) => {
    const submit = document.querySelector('.pc-drawer__foot-btn--primary');
    const rangeButton = () => document.querySelector('[data-testid="personal-context-date-range"]');

    await act(async () => document.querySelector('.pc-drawer__advanced-toggle').click());

    await retypeStartDate(document, change, '2027-01-01', 'personalContext.addContent.dateRangeReversed');
    const hint = document.getElementById('personal-context-date-range-error');
    assert.ok(hint, 'invalid custom range must render the field error');
    assert.ok(hint.classList.contains('pc-drawer__field-error'));
    assert.equal(hint.getAttribute('data-testid'), 'personal-context-date-range-error');
    assert.equal(hint.textContent, 'personalContext.addContent.dateRangeReversed');
    assert.equal(rangeButton().getAttribute('aria-invalid'), 'true');
    assert.equal(rangeButton().getAttribute('aria-describedby'), 'personal-context-date-range-error');
    assert.equal(submit.disabled, true);
    await act(async () => submit.click());
    assert.equal(submissions.length, 0);

    // 改回合法日期后错误消除、提交恢复可用。
    await retypeStartDate(document, change, '2026-12-08');
    assert.equal(document.getElementById('personal-context-date-range-error'), null);
    assert.notEqual(rangeButton().getAttribute('aria-invalid'), 'true');
    assert.equal(submit.disabled, false);
    await act(async () => submit.click());
    assert.equal(submissions.length, 1);
  });
});

test('isValidDateInput accepts real YYYY-MM-DD dates only', () => {
  for (const good of ['2026-12-08', '2024-02-29', '2020-01-31']) {
    assert.equal(isValidDateInput(good), true, good);
  }
  for (const bad of ['abc', '', '2026-02-30', '2026-13-01', '2026-00-10', '2026-1-5', '2026-12-08 ', ' 2026-12-08', '2026/12/08', '2026-12']) {
    assert.equal(isValidDateInput(bad), false, bad);
  }
});

test('closing the calendar after paging months reopens back on the selected month (B-L9④)', async () => {
  await withDrawer(async ({ document }) => {
    await act(async () => document.querySelector('.pc-drawer__advanced-toggle').click());
    // 编辑态 fixed 日期 = 2026-12：打开日历初始停在 2026年 12月
    await act(async () => document.querySelector('[data-testid="personal-context-date-range"]').click());
    const modal = () => document.querySelector('.pc-drawer__calendar-modal');
    const monthTitleText = () => document.querySelector('.pc-cal__month-title').textContent;
    const openedMonth = monthTitleText();
    assert.ok(openedMonth.includes('12月'), `calendar opens on the fixed date month, got: ${openedMonth}`);

    // 翻 2 个月（第一次点击 = 上一月 <）
    await act(async () => document.querySelector('.pc-cal__nav-btn').click());
    await act(async () => document.querySelector('.pc-cal__nav-btn').click());
    assert.notEqual(monthTitleText(), openedMonth, 'month view actually paged');

    // 关闭再打开：旧实现组件常驻（open=false 仅 return null），leftMonth 保留翻后月份；
    // 修复 = 调用方条件渲染，挂载即 useState 初始化回位
    // 注意 .pc-drawer__close 有两个（抽屉头部 + 日历弹窗头部），须限定日历内的那个。
    await act(async () => document.querySelector('.pc-drawer__calendar-modal .pc-drawer__close').click());
    assert.equal(modal(), null, 'modal unmounts on close');
    await act(async () => document.querySelector('[data-testid="personal-context-date-range"]').click());
    assert.ok(modal(), 'modal remounts on reopen');
    assert.equal(monthTitleText(), openedMonth, 'reopening must reset the paged month back');
  });
});
