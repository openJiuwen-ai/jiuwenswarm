import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost' });
const previous = { window: globalThis.window, document: globalThis.document };
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
after(() => {
  globalThis.window = previous.window;
  globalThis.document = previous.document;
  dom.window.close();
});

const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { MemberChatComposer } = await import('../node_modules/.cache/team-member-chat/memberChatComposer.js');

async function mount(props) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => root.render(createElement(MemberChatComposer, { memberName: 'Claude', ...props })));
  const input = container.querySelector('[data-testid="team-area-member-chat-input"]');
  const button = container.querySelector('[data-testid="team-area-member-chat-send"]');
  return {
    input,
    button,
    async type(value) {
      const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, 'value').set;
      await act(async () => {
        setter.call(input, value);
        input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
      });
    },
    async key(init) {
      await act(async () => {
        input.dispatchEvent(new dom.window.KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init }));
      });
    },
    async unmount() {
      await act(async () => root.unmount());
      container.remove();
    },
  };
}

test('Enter sends the draft and clears it once delivery succeeds', async () => {
  const sent = [];
  const view = await mount({ onSend: async (text) => { sent.push(text); return true; } });
  assert.equal(view.button.disabled, true);
  await view.type('hello');
  assert.equal(view.button.disabled, false);
  await view.key({ key: 'Enter' });
  assert.deepEqual(sent, ['hello']);
  assert.equal(view.input.value, '');
  await view.unmount();
});

test('a failed send keeps the draft for retry', async () => {
  const view = await mount({ onSend: async () => false });
  await view.type('keep me');
  await act(async () => view.button.click());
  assert.equal(view.input.value, 'keep me');
  await view.unmount();
});

test('Shift+Enter and IME composition do not send', async () => {
  const sent = [];
  const view = await mount({ onSend: async (text) => { sent.push(text); return true; } });
  await view.type('你好');
  await view.key({ key: 'Enter', shiftKey: true });
  await view.key({ key: 'Enter', isComposing: true });
  assert.deepEqual(sent, []);
  assert.equal(view.input.value, '你好');
  await view.unmount();
});

test('an unreachable member disables input and explains why', async () => {
  const sent = [];
  const view = await mount({
    disabled: true,
    disabledReason: 'Claude has left the team',
    onSend: async (text) => { sent.push(text); return true; },
  });
  assert.equal(view.input.disabled, true);
  assert.equal(view.input.placeholder, 'Claude has left the team');
  assert.equal(view.button.disabled, true);
  await view.key({ key: 'Enter' });
  assert.deepEqual(sent, []);
  await view.unmount();
});
