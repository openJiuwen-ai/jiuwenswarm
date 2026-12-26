import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import { act, createElement } from 'react';

const output = new URL('../node_modules/.cache/project-directories/list.mjs', import.meta.url);
await build({
  entryPoints: [fileURLToPath(new URL('../src/multi-session/sidebar/ProjectDirectoryList.tsx', import.meta.url))],
  outfile: fileURLToPath(output),
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  plugins: [{
    name: 'project-dialog-ports',
    setup(plugin) {
      plugin.onResolve({ filter: /services\/webClient$|^react-i18next$/ }, ({ path }) => ({ path, namespace: 'mock' }));
      plugin.onLoad({ filter: /.*/, namespace: 'mock' }, ({ path }) => ({
        contents: path === 'react-i18next'
          ? 'export const useTranslation = () => ({ t: key => key });'
          : 'export const webRequest = (...args) => window.request(...args);',
      }));
    },
  }],
});
const { ProjectDirectoryList, useProjectDirectories } = await import(output);
const dom = new JSDOM('<div id="root"></div>');
const { window } = dom;
const { document } = window;
Object.assign(globalThis, { window, document, IS_REACT_ACT_ENVIRONMENT: true });
const { createRoot } = await import('react-dom/client');
after(() => {
  window.close();
  delete globalThis.window;
  delete globalThis.document;
  delete globalThis.IS_REACT_ACT_ENVIRONMENT;
});

const get = (id) => document.querySelector('[data-testid="multi-session-project-' + id + '"]');
const click = (id) => act(async () => get(id).click());
const input = () => get('manual-directory');
const type = (value) => act(async () => {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  setter.call(input(), value);
  input().dispatchEvent(new window.Event('input', { bubbles: true }));
});
const enter = (init = {}) => act(async () => {
  const event = new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, ...init });
  input().dispatchEvent(event);
  assert.equal(event.defaultPrevented, true, 'Enter in the path field must not submit the parent form');
});

async function mount(t, primary = '', directories = []) {
  window.request = async () => ({ available: true });
  const root = createRoot(document.getElementById('root'));
  let draft;
  function Form() {
    draft = useProjectDirectories(primary, directories);
    return createElement(ProjectDirectoryList, { draft, primaryTestId: 'primary', requireDirectory: !!primary });
  }
  t.after(async () => {
    await act(async () => root.unmount());
    delete window.request;
    delete window.pywebview;
  });
  await act(async () => root.render(createElement(Form)));
  return async () => {
    let result;
    await act(async () => { result = await draft.resolve(); });
    return result;
  };
}

test('manual entry needs no picker, keeps focus and includes the pending path on save', async (t) => {
  const submit = await mount(t);
  assert.deepEqual(await submit(), { primary: '', directories: [] });
  await click('enter-path');
  assert.equal(document.activeElement, input());
  await type(' /srv/api ');
  await enter({ isComposing: true });
  assert.equal(input().value, ' /srv/api ');
  await enter({ keyCode: 229 });
  assert.equal(input().value, ' /srv/api ');
  await enter();
  assert.equal(input().value, '');
  await type('/srv/ui');
  await click('confirm-directory');
  assert.equal(document.activeElement, input());
  await type('/srv/docs');
  assert.deepEqual(await submit(), { primary: '/srv/api', directories: ['/srv/ui', '/srv/docs'] });
  assert.equal(input().value, '/srv/docs', 'preserve draft if the server rejects the submit');
});

test('Add, Enter and Save check only the typed folder and preserve invalid input', async (t) => {
  const submit = await mount(t, '/srv/api');
  const requests = [];
  window.request = async (method, params) => {
    requests.push([method, params]);
    return { available: false };
  };
  await click('enter-path');
  await type(' /srv/missing ');
  await click('confirm-directory');
  assert.match(get('path-error').textContent, /directoryUnavailable/);
  assert.equal(input().value, ' /srv/missing ');
  await enter();
  assert.equal(await submit(), null);
  assert.deepEqual(requests, Array(3).fill(['project.create', { project_dir: '/srv/missing', validate_only: true }]));
  await type('');
  assert.deepEqual(await submit(), { primary: '/srv/api', directories: [] });
});

test('failure can be retried and a late check cannot add a changed path or submit twice', async (t) => {
  const submit = await mount(t);
  await click('enter-path');
  await type('/srv/one');
  window.request = async () => { throw new Error('timeout'); };
  await enter();
  assert.match(get('path-error').textContent, /directoryCheckFailed/);
  assert.equal(input().value, '/srv/one');
  const pending = [];
  window.request = () => new Promise(resolve => pending.push(resolve));
  await enter();
  assert.equal(get('confirm-directory').disabled, true);
  assert.match(get('confirm-directory').textContent, /checkingDirectory/);
  await enter();
  assert.equal(await submit(), null);
  assert.equal(pending.length, 1);
  await type('/srv/two');
  await enter();
  await act(async () => pending[0]({ available: true }));
  assert.equal(input().value, '/srv/two');
  assert.equal(get('confirm-directory').disabled, true);
  await act(async () => pending[1]({ available: true }));
  assert.equal(input().value, '');
  assert.deepEqual(await submit(), { primary: '/srv/two', directories: [] });
});

test('editing rejects relative and duplicate paths and preserves primary promotion and removal', async (t) => {
  const submit = await mount(t, 'C:\\Work\\Repo');
  assert.equal(get('remove-directory').disabled, true);
  await click('enter-path');
  await type('../src');
  assert.equal(await submit(), null);
  assert.match(get('path-error').textContent, /absolutePathError/);
  await type('c:/work/repo/');
  await enter();
  assert.match(get('path-error').textContent, /duplicateDirectory/);
  assert.equal(await submit(), null);
  await type('C:\\Work\\Other');
  await enter();
  await click('promote-directory');
  assert.deepEqual(await submit(), { primary: 'C:\\Work\\Other', directories: ['C:\\Work\\Repo'] });
  await click('remove-directory');
  assert.deepEqual(await submit(), { primary: 'C:\\Work\\Repo', directories: [] });
});

test('remote cancellation leaves manual entry available; a late picker cannot override it', async (t) => {
  const submit = await mount(t);
  window.request = async () => ({ path: null, cancelled: true });
  await click('add-directory');
  assert.equal(input(), null);
  assert.equal(get('path-error'), null);
  let finish;
  window.request = () => new Promise((resolve) => { finish = resolve; });
  await click('add-directory');
  assert.equal(get('add-directory').disabled, true);
  assert.equal(await submit(), null);
  await click('enter-path');
  await type('/srv/manual');
  window.request = async () => ({ available: true });
  assert.deepEqual(await submit(), { primary: '/srv/manual', directories: [] });
  await enter();
  await act(async () => finish({ path: '/stale' }));
  assert.deepEqual(await submit(), { primary: '/srv/manual', directories: [] });
});

test('unsupported picker opens manual entry and desktop picker still adds a folder', async (t) => {
  const submit = await mount(t);
  window.request = async () => { throw Object.assign(new Error(), { code: 'UNSUPPORTED' }); };
  await click('add-directory');
  assert.equal(document.activeElement, input());
  assert.match(get('path-error').textContent, /directoryPickerUnsupported/);
  await click('collapse-path');
  window.pywebview = { api: { select_project_directory: async () => '/srv/desktop' } };
  await click('add-directory');
  assert.deepEqual(await submit(), { primary: '/srv/desktop', directories: [] });
});
