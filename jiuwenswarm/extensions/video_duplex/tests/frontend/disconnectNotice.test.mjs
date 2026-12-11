import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(new URL('../../../../channels/web/frontend/package.json', import.meta.url));
const { build } = require('esbuild');
const root = new URL('../../../../', import.meta.url);
const paths = ['extensions/video_duplex/frontend/taskFullDuplexRuntimeStore.ts',
  'extensions/video_duplex/frontend/duplexFailure.ts', 'extensions/video_duplex/frontend/duplexErrorDetail.ts',
  'extensions/video_duplex/frontend/screenCaptureFailure.ts',
  'channels/web/frontend/src/components/ui/Toast/toastStore.ts'];
const compiled = await build({
  stdin: { contents: paths.map(path => `export * from ${JSON.stringify(fileURLToPath(new URL(path, root)))};`).join('\n')
    + `\nexport {default as i18n} from ${JSON.stringify(fileURLToPath(new URL('channels/web/frontend/src/i18n/index.ts', root)))};`,
    resolveDir: fileURLToPath(new URL('channels/web/frontend/', root)) },
  bundle: true, platform: 'node', format: 'esm', write: false, alias: {'react/jsx-runtime':require.resolve('react/jsx-runtime'),react: require.resolve('react')},
});
const m = await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].text).toString('base64')}`);
const { DuplexFailureState, formatDuplexFailure, ApplicationFailureError, duplexErrorDetail,
  screenCaptureFailure, setTaskFullDuplexRuntimeFailure, getTaskFullDuplexRuntimeSnapshot,
  startTaskFullDuplex, stopTaskFullDuplex, exitTaskFullDuplex, registerTaskFullDuplexController,
  toastStore, i18n } = m;
const summary = value => formatDuplexFailure(value, i18n.t.bind(i18n));
const current = () => getTaskFullDuplexRuntimeSnapshot().failure;

test('screen capture preserves native cause without assuming a cancellation', () => {
  const denied = screenCaptureFailure({name:'NotAllowedError',message:'Permission denied by system'});
  assert.equal(denied.reasonKey, 'permissionOrCancel');
  assert.equal(denied.nativeMessage, 'Permission denied by system');
  assert.equal(screenCaptureFailure(new DOMException('Capture aborted', 'AbortError')).reasonKey, 'aborted');
});

test('diagnostic extraction retains protocol IDs and nested causes without dumping request data', () => {
  const raw = Object.assign(new Error('请求超时'), {code:'REQUEST_TIMEOUT',requestId:'req-42',
    payload:{error:{message:'upstream busy',code:'upstream_busy'},api_key:'private-test-value'}});
  const detail = duplexErrorDetail(raw, {method:'video.core.subscribe'});
  assert.match(detail, /请求超时；upstream busy/);
  assert.match(detail, /request_id=req-42/);
  assert.match(detail, /provider_code=upstream_busy/);
  assert.doesNotMatch(detail, /private-test-value|\[object Object\]/);
  const oversized = duplexErrorDetail({ message: 'x'.repeat(2000), request_id: 'r'.repeat(300) });
  assert.ok(oversized.length < 1800);
  assert.doesNotMatch(oversized, /r{201}/);
});

test('runtime stores objects, deduplicates repeats and replaces summary and detail together', () => {
  stopTaskFullDuplex();
  const state = new DuplexFailureState(); state.transition('response','generating');
  const failure = state.failure('response','provider_event','HTTP 429 request_id=first');
  setTaskFullDuplexRuntimeFailure(failure);
  const first = toastStore.getSnapshot().at(-1);
  assert.equal(first.content.props.failure, failure);
  assert.equal(first.durationMs, 0);
  setTaskFullDuplexRuntimeFailure({...failure});
  assert.equal(toastStore.getSnapshot().at(-1).key, first.key);
  first.onClose(first.key);
  assert.equal(current(), null);
  setTaskFullDuplexRuntimeFailure({...failure,detail:'HTTP 429 request_id=second'});
  assert.match(current().detail, /request_id=second/);
  assert.match(getTaskFullDuplexRuntimeSnapshot().error, /实时模型处理本轮对话时，服务额度不足/);
  stopTaskFullDuplex();
});

test('display-like text cannot impersonate a structured failure', () => {
  for (const text of ['State: provider raw-error-42','状态：服务原文 raw-error-42']) {
    // Deliberately exercise the runtime boundary with an invalid legacy caller.
    setTaskFullDuplexRuntimeFailure(text);
    assert.equal(current().kind, 'application_failure');
    assert.equal(current().detail, text);
    assert.doesNotMatch(getTaskFullDuplexRuntimeSnapshot().error, /raw-error-42/);
  }
  stopTaskFullDuplex();
});

test('language changes update existing summary while keeping the diagnostic object', async () => {
  const failure = new DuplexFailureState().failure('connection','socket_error','HTTP 401 request_id=language');
  setTaskFullDuplexRuntimeFailure(failure);
  assert.match(getTaskFullDuplexRuntimeSnapshot().error, /实时语音通信时，服务未能验证登录凭据/);
  const notice = toastStore.getSnapshot().at(-1);
  await i18n.changeLanguage('en');
  assert.match(getTaskFullDuplexRuntimeSnapshot().error, /During real-time voice communication.*The service could not verify/);
  assert.equal(current(), failure);
  assert.equal(toastStore.getSnapshot().at(-1).key, notice.key);
  await i18n.changeLanguage('zh'); stopTaskFullDuplex();
});

test('startup unavailable and typed microphone errors retain their actual context', async () => {
  registerTaskFullDuplexController(null); await startTaskFullDuplex();
  assert.equal(current().code, 'not_ready');
  const state = new DuplexFailureState(); state.transition('input','permission');
  registerTaskFullDuplexController({startScreenDuplex:async () => {
    throw new ApplicationFailureError(state.failure('input','request_microphone',new DOMException('Permission denied','NotAllowedError')));
  },stop() {}});
  await startTaskFullDuplex();
  assert.equal(current().domain, 'input');
  assert.equal(current().from, 'permission');
  assert.equal(current().code, 'permission');
  registerTaskFullDuplexController(null); stopTaskFullDuplex();
});

test('an old exit cancellation cannot overwrite a newer run', async () => {
  let reject;
  registerTaskFullDuplexController({startScreenDuplex:async () => true,stop() {}},null,
    () => new Promise((_,fail) => {reject=fail;}));
  await startTaskFullDuplex('old'); exitTaskFullDuplex(); await startTaskFullDuplex('new');
  reject(new Error('old cancel failed'));
  for (let i=0;i<5;i++) await Promise.resolve();
  assert.equal(current(), null);
  assert.equal(getTaskFullDuplexRuntimeSnapshot().sessionId, 'new');
  registerTaskFullDuplexController(null); stopTaskFullDuplex();
});

test('confirmation updates reuse the toast, reject older revisions and cannot reopen dismissed failures', () => {
  stopTaskFullDuplex();
  const state=new DuplexFailureState(undefined,setTaskFullDuplexRuntimeFailure);
  state.transition('connection','ready');
  const failure=state.failure('connection','socket_error','network error');
  setTaskFullDuplexRuntimeFailure(failure);
  const key=toastStore.getSnapshot().at(-1).key;
  state.transition('connection','closed');
  assert.equal(current().id,failure.id);
  assert.equal(current().to,'closed');
  assert.equal(current().revision,1);
  assert.equal(toastStore.getSnapshot().at(-1).key,key);
  setTaskFullDuplexRuntimeFailure(failure);
  assert.equal(current().revision,1);
  toastStore.getSnapshot().at(-1).onClose(key);
  assert.equal(current(),null);
  setTaskFullDuplexRuntimeFailure({...failure,to:'closed',resolution:'confirmed',revision:2});
  assert.equal(current(),null);
  stopTaskFullDuplex();
});
