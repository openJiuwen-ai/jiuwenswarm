/**
 * 生产目录与 schema 组件回归：目录/注册表一致性、Box 的协议规则与布局映射，
 * 以及用 react-dom/server 验证 Box → 子节点 → antd Flex 的真实渲染结果。
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import {
  componentRendererRegistry, componentCatalog, createProtocolPipeline, WebUISchemaRenderer,
  assertCatalogMatchesRegistry, WebUIBox, resolveBoxLayout, webUIInstanceKey,
  createWebUIRuntime, createMockTransport,
} from '../node_modules/.cache/webui-components/components.mjs';

const pipeline = createProtocolPipeline(componentCatalog);

for (const slot of ['application.background', 'application.splash', 'application.settings']) {
  for (const hadFrame of [false, true]) {
    test(`${slot} keeps the clear revision when the previous frame existed=${hadFrame}`, () => {
      const transport = createMockTransport();
      const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
      const target = { session_id: '', scope: 'application', connection_id: 'browser-1',
        slot_id: slot, package_id: 'pkg.theme', instance_key: 'main' };
      const frame = (revision) => ({ target, revision, mode: 'replace', schema_version: 1,
        root: slot === 'application.settings' ? { component: 'Box', children: [] }
          : { component: 'MediaSurface', props: { kind: 'image', src: '/extension-assets/pkg.theme/g1/a.png', title: 'Theme' } } });
      runtime.start();
      let mount = runtime.mountSlot('', slot, { notifyReady: false });
      try {
        if (hadFrame) transport.injectRenderFrame(frame(1));
        transport.injectClearFrame({ target, revision: 2, reason: 'released' });
        transport.injectRenderFrame(frame(1));
        transport.injectErrorFrame({ target, revision: 1, code: 'DELIVERY_FAILED', message: 'old error' });
        assert.deepEqual(runtime.getScopeSnapshot('', slot).instanceKeys, []);
        mount.release();
        mount = runtime.mountSlot('', slot, { notifyReady: false });
        transport.injectRenderFrame(frame(2));
        assert.deepEqual(runtime.getScopeSnapshot('', slot).instanceKeys, [], 'remounting does not reset the server revision');
        transport.injectRenderFrame(frame(3));
        assert.equal(runtime.getScopeSnapshot('', slot).instanceKeys.length, 1, 'a newer activation can render');
        transport.injectClearFrame({ target, revision: 4, reason: 'released' });
        transport.setConnectionState('disconnected');
        transport.injectRenderFrame(frame(3));
        assert.deepEqual(runtime.getScopeSnapshot('', slot).instanceKeys, []);
        transport.setConnectionState('connected');
        transport.injectRenderFrame(frame(1));
        assert.equal(runtime.getScopeSnapshot('', slot).instanceKeys.length, 1, 'a new connection may restart revisions');
      } finally {
        mount.release();
        runtime.dispose();
      }
    });
  }
}

test('Divider title sources and vertical titles follow the shared props contract', () => {
  const child = { component: 'Text', props: { value: 'Title' } };
  for (const [props, children, valid] of [
    [{}, [child], true],
    [{ children: 'Title' }, [], true],
    [{ children: '' }, [child], false],
    [{ children: 'Title' }, [child], false],
    [{ orientation: 'vertical' }, [child], false],
    [{ orientation: 'vertical' }, [], true],
  ]) {
    const divider = { component: 'Divider', props, ...(children.length ? { children } : {}) };
    for (const root of [divider, { component: 'Tabs', props: {
      items: [{ key: 'section', label: 'Section', children: [divider] }],
    } }]) assert.equal(pipeline.processRenderFrame(renderFrame(root)).ok, valid);
  }
});

const gatewayCases = JSON.parse(readFileSync(new URL('./fixtures/webuiGatewayCases.json', import.meta.url), 'utf8'));
for (const { name, root, valid, webClientValid = valid, slot } of gatewayCases) {
  test(`Web Client handling of Gateway fixture: ${name}`, () => {
    // Slot cases check root placement on an application slot as the Gateway does.
    const options = slot
      ? { target: { scope: 'application', slot_id: slot, package_id: 'pkg.contract', instance_key: 'main' } } : {};
    assert.equal(pipeline.processRenderFrame(renderFrame(root, options)).ok, webClientValid);
  });
}

test('Dropdown requires exactly one trigger source, including inside Tabs', () => {
  const props = { items: [{ key: 'action', label: 'Action' }] };
  const child = { component: 'Text', props: { value: 'Open menu' } };
  for (const [extra, valid] of [
    [{}, false], [{ children: [] }, false], [{ children: [child] }, true],
    [{ props: { ...props, icon: 'ellipsis', ariaLabel: 'Actions' } }, true],
    [{ props: { ...props, icon: 'refresh', ariaLabel: 'Refresh' } }, true],
    [{ props: { ...props, icon: 'ellipsis', ariaLabel: 'Actions' }, children: [child] }, false],
  ]) {
    const dropdown = { component: 'Dropdown', props, ...extra };
    for (const root of [dropdown, { component: 'Tabs', props: {
      items: [{ key: 'menu', label: 'Menu', children: [dropdown] }],
    } }]) assert.equal(pipeline.processRenderFrame(renderFrame(root)).ok, valid);
  }
});

test('menu main accepts native component trees while keeping root-only restrictions', () => {
  const target = { slot_id: 'application.menu.main', package_id: 'pkg.demo', instance_key: 'main' };
  assert.equal(pipeline.processRenderFrame(renderFrame({ component: 'Box', children: [
    { component: 'Text', props: { value: 'Native page' } },
  ] }, { target })).ok, true);
  assert.equal(pipeline.processRenderFrame(renderFrame({ component: 'Panel', props: { title: 'Panel' },
    children: [{ component: 'Text' }],
  }, { target })).ok, false);
});

test('Form and Dropdown reject invalid structure and declarations before mounting', () => {
  const field = (props = {}) => ({ component: 'Form.Item', props: { name: 'value', ...props }, children: [{ component: 'Input' }] });
  const form = (children = [field()]) => ({ component: 'Form', props: { name: 'named' }, children });
  const invalid = [
    field(), form([field(), field()]), form([form()]),
    { component: 'Box', children: [form(), form()] },
    { component: 'Button', props: { form: 'missing' }, events: { 'ui.click': { id: 'test' } } },
    form([field({ rules: [{ min: 8, max: 2 }] })]),
    form([field({ rules: [{ pattern: '[' }] })]),
    form([field({ rules: [{ validator: 'function' }] })]),
    { component: 'Dropdown', props: { items: [{ key: 'same', label: 'One' }, { key: 'same', label: 'Two' }] }, children: [{ component: 'Avatar', props: { src: '/logo.svg' } }] },
    { component: 'Dropdown', props: { items: [{ key: 'one', label: 'One' }] }, children: [{ component: 'Button', props: { value: 'Nested control' } }] },
    { component: 'Dropdown', props: { items: [{ key: 'one', label: 'One' }], align: { points: ['bl'] } }, children: [{ component: 'Text', props: { value: 'Menu' } }] },
    { component: 'Dropdown', props: { items: [{ key: 'one', label: 'One' }], align: { points: ['bl', 'tr'], offset: [129, 0] } }, children: [{ component: 'Text', props: { value: 'Menu' } }] },
  ];
  for (const tree of invalid) assert.equal(pipeline.processRenderFrame(renderFrame(tree)).ok, false, JSON.stringify(tree));
  for (const item of [{ type: 'divider', label: 'extra' }, { type: 'divider', disabled: true },
    { key: 'invalid', label: 'Invalid', disabled: 'true' }]) {
    assert.equal(pipeline.processRenderFrame(renderFrame({ component: 'Dropdown', props: { items: [item] },
      children: [{ component: 'Avatar', props: { src: '/logo.svg' } }] })).ok, false);
  }
  assert.equal(typeof componentCatalog.getComponent('Button').validateEvent('ui.click', { extra: 'value' }, {}), 'string');
  assert.equal(typeof componentCatalog.getComponent('Dropdown').validateEvent('ui.select', { key: 'unknown' }, { items: [{ key: 'valid' }] }), 'string');
  const menu = { items: [{ key: 'account', label: 'Alice', disabled: true },
    { type: 'divider', key: 'separator' }, { type: 'item', key: 'exit', label: 'Exit' }] };
  const validateMenu = componentCatalog.getComponent('Dropdown').validateEvent;
  assert.equal(typeof validateMenu('ui.select', { key: 'account' }, menu), 'string');
  assert.equal(typeof validateMenu('ui.select', { key: 'separator' }, menu), 'string');
  assert.equal(validateMenu('ui.select', { key: 'exit' }, menu), null);
});

test('Form resolves local references, control contracts and restricted styles before mounting', () => {
  const field = (component, props = {}, item = {}) => ({
    component: 'Form.Item',
    props: { name: 'a', ...item },
    children: [{ component, props }],
  });
  const form = (child, props = {}) => ({ component: 'Form', props, children: [child] });
  const button = (props) => ({ component: 'Button', props });
  const text = field('Input');
  const toggle = field('Switch');
  const link = (props) => ({ component: 'Box', children: [button(props), form(text, { id: 'edit', name: 'other' })] });
  const invalid = [
    form(text, { ariaLabel: 'unsupported' }),
    form(text, { validateTrigger: true }),
    form(field('Input', {}, { validateTrigger: true })),
    form(field('Input', {}, { rules: [{ warningOnly: true }] })),
    form(field('Input', {}, { rules: [{ required: true, message: { zh: ' ', en: 'required' } }] })),
    form(text, { style: { position: 'absolute' } }),
    form(text, { styles: { help: { width: 5000 } } }),
    form(field('Input', {}, { style: { backgroundImage: 'https://example.com' } })),
    form(text, { styles: { unknown: { width: 100 } } }),
    form(text, { initialValues: { unknown: 'a' } }),
    form(toggle, { initialValues: { a: 'true' } }),
    form(field('Checkbox', {}, { initialValue: 1 })),
    form(field('Select', { options: [] }, { initialValue: 'missing' })),
    form(field('TreeSelect', { treeData: [], multiple: true }, { initialValue: null })),
    form(field('Slider', { step: 2 }, { initialValue: 1 })),
    form(field('Switch', { preference: { key: 'dark', default: true } })),
    form(field('Box')),
    form({ ...text, children: [...text.children, ...text.children] }),
    form({ component: 'Box', children: [{ component: 'Form' }] }),
    button({ htmlType: 'submit' }),
    button({ htmlType: 'reset' }),
    link({ form: 'other' }),
    link({ form: 'edit', href: '/page' }),
    button({ htmlType: 'button', href: '/page' }),
  ];
  for (const root of invalid)
    assert.equal(pipeline.processRenderFrame(renderFrame(root)).ok, false, JSON.stringify(root));
  processTree(link({ form: 'edit', htmlType: 'submit' }));
  processTree(form(button({ htmlType: 'reset' })));
  const group = (offset, count) => ({
    component: 'Box',
    children: Array.from({ length: count }, (_, index) => field('Input', {}, { name: String(index + offset) })),
  });
  processTree({ component: 'Form', children: [group(0, 50), group(50, 50)] });
  assert.equal(
    pipeline.processRenderFrame(renderFrame({ component: 'Form', children: [group(0, 50), group(50, 51)] })).ok,
    false,
  );
  processTree({ component: 'Form.Item', children: [{ component: 'Text' }, button({})] });
  processTree(
    form(toggle, { initialValues: { a: false }, styles: { root: { width: '100%' } }, validateTrigger: false }),
  );
  assert.equal(processTree({ component: 'Input' }).tree.props.size, 'medium');
  assert.equal(processTree(form(text, { size: 'large' })).tree.children[0].children[0].props.size, undefined);
});

test('Form dispatch checks changed and submitted values against the addressed fields', async () => {
  const field = (name, component, props) => ({
    component: 'Form.Item',
    props: { name },
    children: [{ component, props }],
  });
  const root = {
    component: 'Form',
    props: { initialValues: { tags: ['kept'] } },
    events: { 'ui.values_change': { id: 'edit' } },
    children: [
      { component: 'Button', props: { htmlType: 'submit' }, events: { 'ui.click': { id: 'save' } } },
      field('count', 'Slider', { step: 2 }),
      field('fixed', 'Input', { readOnly: true }),
      field('flag', 'Switch', { disabled: true }),
      field('choice', 'Select', {
        options: [
          { value: 1, label: 'One' },
          { value: 3, label: 'Disabled', disabled: true },
        ],
      }),
      field('tags', 'Select', {
        mode: 'multiple',
        options: [
          { value: 'kept', label: 'Initial', disabled: true },
          { value: 'new', label: 'New' },
        ],
      }),
      field('tree', 'TreeSelect', { treeData: [{ value: 'blocked', title: 'Blocked', disabled: true }] }),
    ],
  };
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  const { target, revision } = processTree(root);
  const key = webUIInstanceKey(target);
  runtime.start();
  const owner = runtime.mountSlot(target.sessionId, target.slotId, { notifyReady: false });
  try {
    transport.injectRenderFrame(renderFrame(root));
    const { localFrameId } = runtime.getInstance(key);
    runtime.reportDisplayed(key, revision, localFrameId);
    const form = runtime.bindNode(key, localFrameId, '0', owner.mountLeaseId);
    const button = runtime.bindNode(key, localFrameId, '0.0', owner.mountLeaseId);
    const change = (changedValues, allValues = changedValues) =>
      form.emit('ui.values_change', { changedValues, allValues });
    for (const values of [
      { count: 1 },
      { unknown: 0 },
      { count: '0' },
      { choice: 2 },
      { choice: 3 },
      { tree: 'blocked' },
      { choice: [1] },
      { flag: 0 },
    ]) {
      assert.equal((await button.emit('ui.click', values)).status, 'invalid_action');
      assert.equal((await change(values)).status, 'invalid_action');
    }
    for (const values of [{}, { fixed: 'a' }, { flag: true }, { choice: null }])
      assert.equal((await change(values)).status, 'invalid_action');
    assert.equal((await change({ count: 0 }, { count: 2 })).status, 'invalid_action');
    assert.equal(transport.dispatches.length, 0);
    const values = { flag: false, count: 0, choice: null, fixed: 'a', tags: ['kept', 'new'] };
    assert.equal((await change({ tree: null })).status, 'sent');
    assert.equal((await change({ count: 0 }, values)).status, 'sent');
    assert.equal((await button.emit('ui.click', values)).status, 'sent');
    form.release();
    button.release();
  } finally {
    owner.release();
    runtime.dispose();
  }
});

test('TreeSelect change retains unavailable initial choices without allowing new ones', () => {
  const validate = componentCatalog.getComponent('TreeSelect').validateEvent;
  for (const restriction of [
    { disabled: true },
    { selectable: false },
    { disableCheckbox: true },
    { checkable: false },
  ]) {
    const props = {
      multiple: true,
      treeCheckable: 'checkable' in restriction || 'disableCheckbox' in restriction,
      defaultValue: ['kept'],
      treeData: [
        { value: 'kept', title: 'Kept', ...restriction },
        { value: 'blocked', title: 'Blocked', ...restriction },
        { value: 'new', title: 'New' },
      ],
    };
    assert.equal(validate('ui.change', { value: ['kept', 'new'] }, props), null);
    assert.ok(validate('ui.change', { value: ['blocked', 'new'] }, props));
    assert.ok(validate('ui.select', { value: 'kept' }, props));
  }
});

test('Dropdown image triggers require explicit preview=false throughout the trigger subtree', () => {
  const image = (preview) => ({ component: 'Image', props: {
    src: '/logo.svg', ...(preview === undefined ? {} : { preview }),
  } });
  const dropdown = (child) => ({
    component: 'Dropdown', props: { items: [{ key: 'one', label: 'One' }] }, children: [child],
  });
  for (const preview of [undefined, true, { src: '/large.svg' }]) {
    for (const child of [image(preview), { component: 'Box', children: [image(preview)] }]) {
      const result = pipeline.processRenderFrame(renderFrame(dropdown(child)));
      assert.equal(result.ok, false, JSON.stringify(child));
      assert.equal(result.failure.code, 'SCHEMA_ERROR');
      assert.match(result.failure.message, /Dropdown trigger must contain only display components/);
    }
    assert.equal(pipeline.processRenderFrame(renderFrame(image(preview))).ok, true);
  }
  for (const child of [image(false), { component: 'Box', children: [image(false)] }]) {
    assert.equal(pipeline.processRenderFrame(renderFrame(dropdown(child))).ok, true);
  }
});

test('Dropdown rich labels use the node walker and retain display-only constraints', () => {
  const dropdown = (label, props = {}) => ({ component: 'Dropdown', props: {
    items: [{ key: 'account', label, disabled: true }, { key: 'exit', label: 'Exit' }],
    autoFocus: false, styles: { root: { width: 200 } }, ...props,
  }, children: [{ component: 'Avatar', props: { src: '/avatar.svg' } }] });
  const label = [{ component: 'Box', children: [
    { component: 'Avatar', props: { src: '/avatar.svg' } }, { component: 'Text', props: { value: 'Alice' } },
  ] }];
  const raw = dropdown(label);
  const tree = processTree(raw).tree;
  assert.equal(tree.contentGroups['0'][0].children[1].props.value, 'Alice');
  assert.equal(tree.props.items[1].label, 'Exit', 'string labels remain unchanged');
  assert.deepEqual(raw.props.items[0].label, label, 'normalization preserves the wire declaration');
  for (const invalid of [[], [{ component: 'Unknown' }], [{ component: 'Button', props: { value: 'Nested control' } }],
    [{ component: 'Text', props: { value: 'Action' }, events: { 'ui.click': { id: 'nested' } } }],
    [{ component: 'Image', props: { src: '/image.svg', preview: true } }]]) {
    assert.equal(pipeline.processRenderFrame(renderFrame(dropdown(invalid))).ok, false);
  }
  for (const props of [{ autoFocus: 'false' }, { styles: { root: { width: -1 } } },
    { styles: { root: { width: 4097 } } }, { styles: { root: { width: '200px' } } },
    { styles: { root: { position: 'fixed' } } }]) {
    assert.equal(pipeline.processRenderFrame(renderFrame(dropdown(label, props))).ok, false);
  }
  let nested = { component: 'Text', props: { value: 'Deep label' } };
  for (let i = 0; i < 8; i += 1) nested = { component: 'Box', children: [nested] };
  assert.equal(pipeline.processRenderFrame(renderFrame(dropdown([nested]))).ok, false);
  const items = Array.from({ length: 6 }, (_, index) => ({ key: String(index),
    label: Array.from({ length: 100 }, () => ({ component: 'Text', props: { value: 'Label' } })),
  }));
  assert.equal(pipeline.processRenderFrame(renderFrame(dropdown(label, { items }))).ok, false);
});

test('Box exposes bounded page layout and background properties without arbitrary CSS', () => {
  assert.equal(pipeline.processRenderFrame(renderFrame({ component: 'Box', props: {
    width: '100%', minHeight: '100%', maxWidth: 1200, marginInline: 'auto', padding: 'lg',
    backgroundImage: 'https://example.test/background.svg', backgroundFit: 'cover', visibleFrom: 'lg',
  } })).ok, true);
  for (const props of [{ width: 'calc(100% - 10px)' }, { height: -1 }, { maxWidth: 'auto' },
    { backgroundImage: 'javascript:alert(1)' }, { visibleFrom: 'arbitrary' }, { style: { position: 'fixed' } },
    { marginInline: -1 }, { marginInline: 'calc(100% - 20px)' }]) {
    assert.equal(pipeline.processRenderFrame(renderFrame({ component: 'Box', props })).ok, false);
  }
  assert.equal(pipeline.processRenderFrame(renderFrame({ component: 'Image', props: { src: '/logo.svg', fit: 'contain', preview: false } })).ok, true);
  for (const gap of [0, 12.5, 48]) {
    const frame = processTree({ component: 'Box', props: { gap } });
    assert.match(renderMarkup(frame), new RegExp(`gap:${gap === 0 ? '0' : `${gap}px`}`));
  }
});

function renderFrame(root, options = {}) {
  return {
    target: {
      session_id: 'sess-1',
      slot_id: 'conversation.input.above',
      package_id: 'pkg.demo',
      instance_key: 'main',
    },
    revision: 1,
    mode: 'replace',
    schema_version: 1,
    root,
    ...options,
  };
}

function processTree(root) {
  const result = pipeline.processRenderFrame(renderFrame(root));
  assert.equal(result.ok, true, `expected a legal frame, got ${JSON.stringify(result.failure)}`);
  return result.value;
}

function renderMarkup(frame) {
  return renderToStaticMarkup(
    createElement(WebUISchemaRenderer, {
      tree: frame.tree,
      registry: componentRendererRegistry,
      context: { instanceKey: webUIInstanceKey(frame.target), connected: true },
      renderGeneration: frame.revision,
    }),
  );
}

test('registered adapters have matching component rules', () => {
  assertCatalogMatchesRegistry(componentCatalog, componentRendererRegistry);
  const catalogNames = componentCatalog
    .listComponents()
    .map((rule) => rule.name)
    .sort();
  assert.deepEqual(catalogNames, componentRendererRegistry.list().slice().sort());
  assert.ok(catalogNames.includes('Box'));
  for (const name of ['Avatar', 'Box', 'Text', 'Button', 'Input', 'Switch', 'Select', 'TreeSelect', 'Slider', 'Tabs', 'Card', 'Divider', 'Dropdown', 'Empty', 'Image', 'Icon', 'Tag', 'Panel', 'FileTree', 'FilePreview', 'Iframe']) {
    assert.ok(componentRendererRegistry.has(name), `missing adapter: ${name}`);
  }
});

test('Icon renders whitelisted artwork with accessible semantics', () => {
  const icon = (props, extra = {}) => processTree({ component: 'Icon', props, ...extra });
  const unlabeled = renderMarkup(icon({ name: 'search' }));
  assert.match(unlabeled, /<svg/);
  assert.match(unlabeled, /data-testid="webui-icon"/);
  assert.match(unlabeled, /data-variant="search"/);
  assert.match(unlabeled, /aria-hidden="true"/);
  assert.doesNotMatch(unlabeled, /role="img"/);
  assert.doesNotMatch(unlabeled, /aria-label=/);

  const labeled = renderMarkup(icon({ name: 'refresh', 'aria-label': ' Refresh ' }));
  assert.match(labeled, /data-variant="refresh"/);
  assert.match(labeled, /role="img"/);
  assert.match(labeled, /aria-label="Refresh"/);
  assert.doesNotMatch(labeled, /aria-hidden=/);

  assert.match(renderMarkup(icon({ name: 'search', size: 'small' })), /width="12"/);
  assert.match(renderMarkup(icon({ name: 'search', size: 'large' })), /width="20"/);
  assert.match(renderMarkup(icon({ name: 'search', size: 'lg' })), /width="20"/);
});

test('Icon rejects unknown names, blank labels and children before rendering', () => {
  for (const props of [{ name: 'not-an-icon' }, { name: 'Camera' }, {}, { name: 'search', 'aria-label': '  ' }]) {
    assert.equal(pipeline.processRenderFrame(renderFrame({ component: 'Icon', props })).ok, false, JSON.stringify(props));
  }
  const withChildren = pipeline.processRenderFrame(renderFrame({
    component: 'Icon', props: { name: 'search' }, children: [{ component: 'Text', props: { value: 'x' } }],
  }));
  assert.equal(withChildren.ok, false);
  assert.match(withChildren.failure.message, /component Icon does not accept children/);
});

test('FileTree rejects paths outside the workspace', () => {
  const result = pipeline.processRenderFrame(renderFrame({
    component: 'FileTree',
    props: { treeData: [{ key: 'a', title: 'a', path: '../a', kind: 'file' }] },
  }));
  assert.equal(result.ok, false);
});

test('FilePreview renders plugin supplied text and rejects escaping paths', () => {
  const ok = pipeline.processRenderFrame(renderFrame({
    component: 'FilePreview',
    props: { file: { name: 'notes.txt', path: 'notes.txt', mimeType: 'text/plain', size: 3, content: 'abc' } },
  }));
  assert.equal(ok.ok, true);
  const markup = renderMarkup(ok.value);
  assert.match(markup, /webui-file-preview/);
  assert.match(markup, /abc/);

  const bad = pipeline.processRenderFrame(renderFrame({
    component: 'FilePreview',
    props: { file: { name: 'x', path: '../x', mimeType: 'text/plain', size: 1, content: 'a' } },
  }));
  assert.equal(bad.ok, false);
});

test('FilePreview accepts URL resources and rejects missing content and unsafe URLs', () => {
  for (const [file, valid] of [
    [{ name: 'x.pdf', path: 'x.pdf', downloadUrl: '/file-api/download?token=test' }, true],
    [{ name: 'x.txt', path: 'x.txt', content: '' }, true],
    [{ name: 'x.pdf', path: 'x.pdf' }, false],
    [{ name: 'x.pdf', path: 'x.pdf', downloadUrl: 'javascript:alert(1)' }, false],
    [{ name: 'x.pdf', path: '../x.pdf', downloadUrl: '/file-api/download?token=test' }, false],
    [{ name: 'x.pdf', path: 'x.pdf', downloadUrl: '' }, false],
  ]) {
    assert.equal(pipeline.processRenderFrame(renderFrame({ component: 'FilePreview', props: { file } })).ok, valid);
  }
});

test('display adapters render normalized props and preserve nested content', () => {
  const frame = processTree({
    component: 'Box', children: [
      { component: 'Card', props: { title: 'Summary', extra: 'Details', cover: '/cover.png', hoverable: true },
        children: [{ component: 'Text', props: { value: 'Card body' } }] },
      { component: 'Divider', props: { children: 'Section', variant: 'dashed', titlePlacement: 'start' } },
      { component: 'Empty', props: { image: 'simple', description: 'Nothing here' } },
      { component: 'Image', props: { src: '/image.png', alt: 'Preview', width: 120, preview: false } },
      { component: 'Avatar', props: { src: '/logo.svg', alt: 'User avatar', size: 48, shape: 'circle' } },
      { component: 'Tag', props: { children: 'Link', color: 'success', href: 'https://example.com', target: '_blank' } },
    ],
  });
  const markup = renderMarkup(frame);
  for (const name of ['card', 'divider', 'empty', 'image', 'avatar', 'tag']) {
    assert.match(markup, new RegExp(`data-testid="webui-${name}"`));
  }
  for (const text of ['Summary', 'Details', 'Card body', 'Section', 'Nothing here', 'Preview', 'Link']) {
    assert.ok(markup.includes(text), `missing text: ${text}`);
  }
  assert.match(markup, /rel="noopener noreferrer"/);
  assert.match(markup, /data-testid="webui-card-cover"/);
});

test('Panel renders its body while the host owns its title', () => {
  const result = pipeline.processRenderFrame(renderFrame({
    component: 'Panel', props: { title: 'Host title' },
    children: [{ component: 'Text', props: { value: 'Panel body' } }],
  }, { target: { ...renderFrame(null).target, slot_id: 'conversation.panel.right' } }));
  assert.equal(result.ok, true);
  const markup = renderMarkup(result.value);
  assert.match(markup, /data-testid="webui-panel"/);
  assert.match(markup, /Panel body/);
  assert.doesNotMatch(markup, /Host title/);
});

test('production protocol still rejects unregistered slots', () => {
  const frame = renderFrame({ component: 'Text', props: { value: 'hello' } });
  frame.target.slot_id = 'unknown.slot';
  const result = pipeline.processRenderFrame(frame);
  assert.equal(result.ok, false);
  assert.equal(result.failure.code, 'SCHEMA_ERROR');
});

test('Box accepts children and receives catalog defaults', () => {
  const frame = processTree({
    component: 'Box',
    props: {},
    children: [{ component: 'Text', props: { value: 'hi' } }],
  });
  assert.deepEqual(frame.tree.props, {
    direction: 'row',
    gap: 'md',
    align: 'stretch',
    justify: 'start',
    wrap: false,
    backgroundFit: 'cover',
  });
  assert.equal(frame.tree.children.length, 1);
  assert.equal(frame.tree.children[0].key, '0.0');
  assert.equal(frame.tree.children[0].component, 'Text');
  assert.equal(frame.tree.children[0].props.value, 'hi');
});

test('Box rejects props that are not in the catalog rule', () => {
  const invalid = [
    [{ direction: 'diagonal' }, /invalid direction/],
    [{ gap: -1 }, /invalid gap/],
    [{ gap: NaN }, /plain JSON data/],
    [{ gap: Infinity }, /plain JSON data/],
    [{ align: 'middle' }, /invalid align/],
    [{ justify: 'space-between' }, /invalid justify/],
    [{ wrap: 'yes' }, /invalid wrap/],
    [{ flex: -1 }, /invalid flex/],
    [{ flex: '1' }, /invalid flex/],
    [{ style: { zIndex: 5 } }, /invalid style: unknown field: zIndex/],
    [{ className: 'x' }, /props not allowed for Box: className/],
  ];
  for (const [props, pattern] of invalid) {
    const result = pipeline.processRenderFrame(renderFrame({ component: 'Box', props }));
    assert.equal(result.ok, false, `expected rejection for ${JSON.stringify(props)}`);
    assert.equal(result.failure.kind, 'reject');
    assert.equal(result.failure.code, 'SCHEMA_ERROR');
    assert.match(result.failure.message, pattern);
  }
});

test('Box does not accept an action', () => {
  const result = pipeline.processRenderFrame(
    renderFrame({ component: 'Box', props: {}, action: { id: 'box.press' } }),
  );
  assert.equal(result.ok, false);
  assert.equal(result.failure.code, 'SCHEMA_ERROR');
  assert.match(result.failure.message, /unknown node field/);
});

test('resolveBoxLayout maps every layout token onto antd Flex props', () => {
  assert.deepEqual(resolveBoxLayout({}), {
    vertical: false,
    gap: 'middle',
    align: 'stretch',
    justify: 'flex-start',
    wrap: false,
    flex: undefined,
  });
  assert.deepEqual(resolveBoxLayout({ direction: 'column', gap: 'none', wrap: true }), {
    vertical: true,
    gap: 0,
    align: 'stretch',
    justify: 'flex-start',
    wrap: true,
    flex: undefined,
  });
  assert.deepEqual(
    resolveBoxLayout({ gap: 'sm', align: 'start', justify: 'between', flex: 1 }),
    { vertical: false, gap: 'small', align: 'flex-start', justify: 'space-between', wrap: false, flex: 1 },
  );
  assert.deepEqual(
    resolveBoxLayout({ gap: 'lg', align: 'end', justify: 'around', flex: 2 }),
    { vertical: false, gap: 'large', align: 'flex-end', justify: 'space-around', wrap: false, flex: 2 },
  );
  assert.deepEqual(
    resolveBoxLayout({ align: 'center', justify: 'end' }).justify,
    'flex-end',
  );
  assert.deepEqual(resolveBoxLayout({ align: 'baseline', justify: 'evenly' }).align, 'baseline');
  assert.deepEqual(resolveBoxLayout({ justify: 'center' }).justify, 'center');
  // 未登记取值一律回落到默认布局，交给协议层之前也不会污染宿主样式。
  assert.deepEqual(resolveBoxLayout({ direction: 'diagonal', gap: 'huge', align: 'middle', justify: 'nope' }), {
    vertical: false,
    gap: 'middle',
    align: 'stretch',
    justify: 'flex-start',
    wrap: false,
    flex: undefined,
  });
});

test('Box renders its children through the production registry', () => {
  const frame = processTree({
    component: 'Box',
    props: { direction: 'column', gap: 'lg', align: 'center', justify: 'between', wrap: true, flex: 2 },
    children: [
      { component: 'Text', props: { value: '第一行' } },
      { component: 'Button', props: { value: '确认', type: 'primary' }, events: { 'ui.click': { id: 'confirm' } } },
    ],
  });
  const markup = renderMarkup(frame);
  assert.match(markup, /data-testid="webui-box"/);
  assert.match(markup, /ant-flex-vertical/);
  assert.match(markup, /ant-flex-gap-large/);
  assert.match(markup, /ant-flex-align-center/);
  assert.match(markup, /ant-flex-justify-space-between/);
  assert.match(markup, /ant-flex-wrap-wrap/);
  assert.match(markup, /style="[^"]*flex:\s*2/);
  assert.match(markup, /data-testid="webui-text"/);
  assert.match(markup, /第一行/);
  assert.match(markup, /data-testid="webui-button"/);
  assert.match(markup, /确认/);
  assert.ok(
    markup.indexOf('data-testid="webui-text"') < markup.indexOf('data-testid="webui-button"'),
    'children keep their declared order',
  );
});

test('a row Box keeps the horizontal direction and default layout', () => {
  const frame = processTree({
    component: 'Box',
    children: [{ component: 'Text', props: { value: 'a' } }, { component: 'Text', props: { value: 'b' } }],
  });
  const markup = renderMarkup(frame);
  assert.doesNotMatch(markup, /ant-flex-vertical/);
  assert.match(markup, /ant-flex-gap-middle/);
  assert.match(markup, /ant-flex-justify-flex-start/);
  assert.doesNotMatch(markup, /ant-flex-wrap-wrap/);
});

test('Box adapter tolerates unnormalized props when used directly', () => {
  const markup = renderToStaticMarkup(
    createElement(WebUIBox, {
      node: { key: '0', component: 'Box', props: { direction: 'row', gap: 'sm' }, children: [], events: {} },
      context: { instanceKey: 'x', connected: true },
      children: null,
      emit: async () => ({ status: 'failed' }),
    }),
  );
  assert.match(markup, /data-testid="webui-box"/);
  assert.match(markup, /ant-flex-gap-small/);
});

test('Box rejects component visibility bindings at any depth and accepts instance visibility metadata', () => {
  const binding = { key: 'visible', default: false };
  const box = { component: 'Box', props: { visibleWhen: binding } };
  for (const root of [box, { component: 'Box', children: [box] }]) {
    assert.equal(pipeline.processRenderFrame(renderFrame(root)).ok, false);
  }
  const root = { component: 'Box', children: [{ component: 'Text', props: { value: 'Usage' } }] };
  assert.equal(pipeline.processRenderFrame(renderFrame(root, { visible_when: binding })).ok, true);
});

const visibilityCases = JSON.parse(
  readFileSync(new URL('./fixtures/webuiInstanceVisibilityCases.json', import.meta.url), 'utf8'),
);
for (const { name, valid, ...values } of visibilityCases) {
  test(`Instance visibility contract: ${name}`, () => {
    const payload = renderFrame({ component: 'Text', props: { value: 'Usage' } });
    if (Object.hasOwn(values, 'visible_when')) payload.visible_when = values.visible_when;
    if (Object.hasOwn(values, 'package_id')) payload.target.package_id = values.package_id;
    if (values.mode) payload.mode = values.mode;
    const result =
      payload.mode === 'clear' ? pipeline.processClearFrame(payload) : pipeline.processRenderFrame(payload);
    assert.equal(result.ok, valid);
  });
}

test('instance visibility is detached from input and explicit null is rejected', () => {
  const binding = { key: 'visible', default: false };
  const payload = renderFrame({ component: 'Text', props: { value: 'Usage' } }, { visible_when: binding });
  const result = pipeline.processRenderFrame(payload);
  assert.equal(result.ok, true);
  binding.key = 'mutated';
  assert.deepEqual(result.value.visibleWhen, { key: 'visible', default: false });
  assert.equal(Object.isFrozen(result.value.visibleWhen), true);
  assert.equal(pipeline.processRenderFrame({ ...payload, visible_when: null }).ok, false);
});

const panelDocumentCases = JSON.parse(
  readFileSync(new URL('./fixtures/webuiPanelDocumentCases.json', import.meta.url), 'utf8'),
);
for (const { name, root, valid } of panelDocumentCases) {
  test(`Panel document contract: ${name}`, () => {
    assert.equal(
      pipeline.processRenderFrame(
        renderFrame(root, {
          target: {
            session_id: 'sess-1',
            slot_id: root.component === 'Iframe' ? 'conversation.panel.right' : 'conversation.input.above',
            package_id: 'pkg.demo',
            instance_key: 'details',
          },
        }),
      ).ok,
      valid,
    );
  });
}

const localizedTextCases = JSON.parse(
  readFileSync(new URL('./fixtures/webuiLocalizedTextCases.json', import.meta.url), 'utf8'),
);
for (const { name, root, valid } of localizedTextCases) {
  test(`Localized text contract: ${name}`, () => {
    assert.equal(pipeline.processRenderFrame(renderFrame(root)).ok, valid);
  });
}

test('localized icon-only buttons require a nonempty accessible label in both languages', () => {
  for (const [label, valid] of [
    [{ zh: '刷新', en: 'Refresh' }, true],
    [{ zh: '刷新', en: ' ' }, false],
    [{ zh: '', en: 'Refresh' }, false],
  ]) {
    assert.equal(
      pipeline.processRenderFrame(
        renderFrame({
          component: 'Button',
          props: {
            'aria-label': label,
            icon: 'refresh',
          },
        }),
      ).ok,
      valid,
    );
  }
});


test('normalized client frames retain their host activation stamp for the view lifetime', () => {
  const root = { component: 'Text', props: { value: 'Client view' } };
  const result = pipeline.processRenderFrame({ ...renderFrame(root), activation_generation: 'current-activation' });
  assert.equal(result.ok, true);
  assert.equal(result.value.activationGeneration, 'current-activation');
  for (const activation_generation of [null, false, '', {}]) {
    assert.equal(pipeline.processRenderFrame({ ...renderFrame(root), activation_generation }).ok, false);
  }
});

test('TextArea works standalone and in a Form inside a Modal with a custom footer', () => {
  const field = { component: 'TextArea' };
  const item = (child) => ({ component: 'Form.Item', props: { name: 'description' }, children: [child] });
  const modal = (child) => ({
    component: 'Modal',
    props: {
      open: true,
      footer: [
        { component: 'Button', props: { form: 'space', value: 'Save' }, events: { 'ui.click': { id: 'save' } } },
      ],
    },
    children: [{ component: 'Form', props: { name: 'space' }, children: [item(child)] }],
  });
  const valid = (root) => pipeline.processRenderFrame(renderFrame(root)).ok;
  assert.equal(valid({ component: 'Modal', props: { open: true, footer: [] }, children: [field] }), true);
  assert.equal(valid(modal({ component: 'Input' })), true);
  assert.equal(valid(modal(field)), true);
  assert.equal(valid({ ...field, children: [{ component: 'Text' }] }), false);
  assert.equal(valid({ ...field, events: { 'ui.clear': { id: 'clear' } } }), false);
});
