import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { setImmediate } from 'node:timers/promises';
import { build } from 'esbuild';

await build({
  entryPoints: ['src/features/settings/services/personalContextVisionSettings.ts'],
  outfile: 'node_modules/.cache/pcs-vision.mjs', bundle: true, format: 'esm', platform: 'node',
});
const { PersonalContextVisionSettings, personalContextVisionModelOptions } = await import('../node_modules/.cache/pcs-vision.mjs');
await build({
  entryPoints: ['src/components/PersonalContext/visionRunResult.ts'],
  outfile: 'node_modules/.cache/pcs-vision-result.mjs', bundle: true, format: 'esm', platform: 'node',
});
const { visionRunResultMessages } = await import('../node_modules/.cache/pcs-vision-result.mjs');
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { resolve, reject, promise };
};

test('auxiliary models use the configured organizer catalogue including text models and aliases', () => {
  const models = [
    { model_id: 'mdl-text', model_name: 'text-model', alias: 'My text model', model_provider: 'OpenAI' },
    { model_id: 'mdl-vision', model_name: 'vision-model', model_provider: 'OpenAI' },
    { model_id: 'mdl-second', model_name: 'vision-model', alias: 'Second connection', model_provider: 'OpenAI' },
    { model_id: 'free', model_name: 'login-model', is_free: true },
  ];
  assert.deepEqual(personalContextVisionModelOptions(models), [
    { value: 'mdl-text', label: 'My text model' },
    { value: 'mdl-vision', label: 'vision-model' },
    { value: 'mdl-second', label: 'Second connection' },
  ]);
});

test('image results show useful counts and preserve text-only and old-history success', () => {
  assert.deepEqual(visionRunResultMessages({ run_state: 'succeeded' }), []);
  assert.deepEqual(visionRunResultMessages({ run_state: 'succeeded', vision_processing: { images_skipped: 3 } }), []);
  assert.deepEqual(visionRunResultMessages({ run_state: 'succeeded', vision_processing: { images_succeeded: 2 } }), [
    { key: 'personalContext.vision.imagesSucceeded', count: 2 },
  ]);
  assert.deepEqual(visionRunResultMessages({ run_state: 'failed', vision_processing: { images_failed: 3 } }), [
    { key: 'personalContext.vision.imagesFailed', count: 3 },
  ]);
  assert.deepEqual(visionRunResultMessages({ run_state: 'partial_succeeded', vision_processing: { images_failed: 1, text_succeeded_image_failed_items: 1 } }), [
    { key: 'personalContext.vision.textSucceededImageFailed' },
  ]);
  assert.deepEqual(visionRunResultMessages({ run_state: 'failed', vision_processing: { images_failed: 1, text_succeeded_image_failed_items: 1 } }), [
    { key: 'personalContext.vision.imagesFailed', count: 1 },
  ]);
  assert.deepEqual(visionRunResultMessages({ run_state: 'running', vision_processing: { images_succeeded: 2 } }), []);
});

test('PCS settings expose only the auxiliary model as a vision setting', async () => {
  const definition = await readFile(
    new URL('../src/features/settings/modules/personalContext/definition.ts', import.meta.url),
    'utf8',
  );
  const keys = Array.from(definition.matchAll(/\bkey:\s*['"](vision_\w+)['"]/g), ([, key]) => key);
  assert.deepEqual(keys, ['vision_model_ref']);
});

test('every explicit selection revalidates including the same saved model', async () => {
  const requests = [];
  const store = new PersonalContextVisionSettings(async (method, params) => {
    requests.push([method, params]);
    return { vision_mode: 'auto', vision_model_ref: 'model-a' };
  });
  await store.load();
  await store.save({ vision_model_ref: 'model-a' });
  await store.save({ vision_model_ref: 'model-a' });
  assert.equal(requests.filter(([method]) => method.endsWith('patch_config')).length, 2);
});

test('failed validation returns to saved choice and retry can succeed', async () => {
  let failure = true;
  const store = new PersonalContextVisionSettings(async (method) => {
    if (method.endsWith('get_config')) return { vision_model_ref: 'old' };
    if (failure) throw new Error('Connection failed');
    return { vision_model_ref: 'new' };
  });
  await store.load();
  await assert.rejects(store.save({ vision_model_ref: 'new' }));
  assert.equal(store.getSnapshot().values.vision_model_ref, 'old');
  assert.deepEqual(store.getSnapshot().pending, {});
  failure = false;
  await store.save({ vision_model_ref: 'new' });
  assert.equal(store.getSnapshot().values.vision_model_ref, 'new');
});

for (const outcome of ['success', 'failure']) {
  test(`older ${outcome} cannot overwrite latest selection or feedback`, async () => {
    const old = deferred();
    const store = new PersonalContextVisionSettings(async (method, params) => {
      if (method.endsWith('get_config')) return { vision_model_ref: 'new' };
      return params.patch.vision_model_ref === 'old' ? old.promise : { vision_model_ref: 'new' };
    });
    const first = store.save({ vision_model_ref: 'old' }).catch(() => undefined);
    await store.save({ vision_model_ref: 'new' });
    if (outcome === 'success') old.resolve({ vision_model_ref: 'old' });
    else old.reject(new Error('older failure'));
    await first;
    assert.equal(store.getSnapshot().values.vision_model_ref, 'new');
    assert.equal(store.getSnapshot().feedback.state, 'saved');
  });
}

test('slow initial read cannot overwrite newly saved settings', async () => {
  const initial = deferred();
  const store = new PersonalContextVisionSettings(async (method) => method.endsWith('get_config')
    ? initial.promise : { vision_mode: 'auto', vision_model_ref: 'new' });
  const loading = store.load();
  await store.save({ vision_model_ref: 'new' });
  initial.resolve({ vision_model_ref: 'old' });
  await loading;
  assert.equal(store.getSnapshot().values.vision_model_ref, 'new');
  assert.equal(store.getSnapshot().loading, false);
});

for (const outcome of ['success', 'failure']) {
  test(`same-model reselection ignores older ${outcome}`, async () => {
    const old = deferred();
    let calls = 0;
    const store = new PersonalContextVisionSettings(async (method) => {
      if (method.endsWith('get_config')) return { vision_model_ref: 'same', vision_resolution: 'auxiliary' };
      return ++calls === 1 ? old.promise : { vision_model_ref: 'same', vision_resolution: 'auxiliary' };
    });
    const first = store.save({ vision_model_ref: 'same' }).catch(() => undefined);
    await store.save({ vision_model_ref: 'same' });
    if (outcome === 'success') old.resolve({ vision_model_ref: 'same', vision_resolution: 'text_only' });
    else old.reject(new Error('older failure'));
    await first;
    assert.equal(calls, 2);
    assert.equal(store.getSnapshot().values.vision_resolution, 'auxiliary');
    assert.equal(store.getSnapshot().feedback.state, 'saved');
  });
}

test('clearing the auxiliary model invalidates an in-flight selection and preserves the stored mode', async () => {
  const initial = deferred();
  const patches = [];
  const store = new PersonalContextVisionSettings(async (method, params) => {
    if (method.endsWith('get_config')) return { vision_mode: 'off', vision_model_ref: '' };
    patches.push(params.patch);
    return params.patch.vision_model_ref ? initial.promise : { vision_mode: 'off', vision_model_ref: '' };
  });
  const selecting = store.save({ vision_model_ref: 'new' });
  await store.save({ vision_model_ref: '' });
  initial.resolve({ vision_mode: 'off', vision_model_ref: 'new' });
  await selecting;
  assert.deepEqual(patches, [{ vision_model_ref: 'new' }, { vision_model_ref: '' }]);
  assert.equal(store.getSnapshot().values.vision_mode, 'off');
  assert.equal(store.getSnapshot().values.vision_model_ref, '');
});

test('the auxiliary model settings writer rejects independent mode updates', async () => {
  const store = new PersonalContextVisionSettings(async () => assert.fail('Unexpected request'));
  await assert.rejects(store.save({ vision_mode: 'off' }), /Unknown personal context vision setting/);
});

test('failed choice reads back a previously accepted save without hiding the error', async () => {
  const store = new PersonalContextVisionSettings(async (method) => {
    if (method.endsWith('get_config')) return { vision_model_ref: 'accepted-before-failure' };
    throw new Error('Validation failed');
  });
  await assert.rejects(store.save({ vision_model_ref: 'failed' }));
  assert.equal(store.getSnapshot().values.vision_model_ref, 'accepted-before-failure');
  assert.equal(store.getSnapshot().feedback.state, 'error');
});

test('older failure readback cannot overwrite a subsequent saved selection', async () => {
  const readback = deferred();
  const store = new PersonalContextVisionSettings(async (method, params) => {
    if (method.endsWith('get_config')) return readback.promise;
    if (params.patch.vision_model_ref === 'failed') throw new Error('Validation failed');
    return { vision_model_ref: 'new' };
  });
  const failed = store.save({ vision_model_ref: 'failed' }).catch(() => undefined);
  await Promise.resolve();
  await store.save({ vision_model_ref: 'new' });
  readback.resolve({ vision_model_ref: 'old' });
  await failed;
  assert.equal(store.getSnapshot().values.vision_model_ref, 'new');
  assert.equal(store.getSnapshot().feedback.state, 'saved');
});

for (const sameModel of [false, true]) {
  test(`earlier accepted save finishing after failed ${sameModel ? 'same-model' : 'new-model'} choice reconciles effective values`, async () => {
    const accepted = deferred();
    let effective = 'old';
    let writes = 0;
    const store = new PersonalContextVisionSettings(async (method) => {
      if (method.endsWith('get_config')) return { vision_model_ref: effective };
      if (++writes === 1) return accepted.promise;
      throw new Error('Latest validation failed');
    });
    await store.load();
    const earlier = store.save({ vision_model_ref: 'accepted' });
    await assert.rejects(store.save({ vision_model_ref: sameModel ? 'accepted' : 'failed' }));
    assert.equal(store.getSnapshot().values.vision_model_ref, 'old');
    effective = 'accepted';
    accepted.resolve({ vision_model_ref: effective });
    await earlier;
    assert.equal(store.getSnapshot().values.vision_model_ref, 'accepted');
    assert.equal(store.getSnapshot().feedback.state, 'error');
    assert.equal(store.getSnapshot().feedback.message, 'Latest validation failed');
  });
}

test('multiple settlement readbacks in reverse order keep the latest effective value and error', async () => {
  const firstWrite = deferred();
  const secondWrite = deferred();
  const reads = [];
  const store = new PersonalContextVisionSettings(async (method, params) => {
    if (method.endsWith('get_config')) {
      const read = deferred();
      reads.push(read);
      return read.promise;
    }
    if (params.patch.vision_model_ref === 'first') return firstWrite.promise;
    if (params.patch.vision_model_ref === 'second') return secondWrite.promise;
    throw new Error('Latest validation failed');
  });
  const first = store.save({ vision_model_ref: 'first' });
  const second = store.save({ vision_model_ref: 'second' });
  const failed = store.save({ vision_model_ref: 'failed' }).catch(() => undefined);
  await setImmediate();
  firstWrite.resolve({ vision_model_ref: 'first' });
  await setImmediate();
  secondWrite.resolve({ vision_model_ref: 'second' });
  await setImmediate();
  assert.equal(reads.length, 3);
  for (let index = reads.length - 1; index >= 0; index--) {
    reads[index].resolve({ vision_model_ref: ['old', 'first', 'second'][index] });
    await Promise.resolve();
  }
  await Promise.all([first, second, failed]);
  assert.equal(store.getSnapshot().values.vision_model_ref, 'second');
  assert.equal(store.getSnapshot().feedback.message, 'Latest validation failed');
});

test('a new selection invalidates an earlier settlement readback', async () => {
  const firstWrite = deferred();
  const readback = deferred();
  let reads = 0;
  const store = new PersonalContextVisionSettings(async (method, params) => {
    if (method.endsWith('get_config')) return ++reads === 1 ? { vision_model_ref: 'old' } : readback.promise;
    if (params.patch.vision_model_ref === 'first') return firstWrite.promise;
    if (params.patch.vision_model_ref === 'failed') throw new Error('Validation failed');
    return { vision_model_ref: 'new' };
  });
  const first = store.save({ vision_model_ref: 'first' });
  await assert.rejects(store.save({ vision_model_ref: 'failed' }));
  firstWrite.resolve({ vision_model_ref: 'first' });
  await setImmediate();
  assert.equal(reads, 2);
  await store.save({ vision_model_ref: 'new' });
  readback.resolve({ vision_model_ref: 'first' });
  await first;
  assert.equal(store.getSnapshot().values.vision_model_ref, 'new');
  assert.equal(store.getSnapshot().feedback.state, 'saved');
});

test('latest accepted save invalidates a readback started while it was pending', async () => {
  const firstWrite = deferred();
  const currentWrite = deferred();
  const readback = deferred();
  const readStarted = deferred();
  let reads = 0;
  const store = new PersonalContextVisionSettings(async (method, params) => {
    if (method.endsWith('get_config')) { ++reads; readStarted.resolve(); return readback.promise; }
    return params.patch.vision_model_ref === 'first' ? firstWrite.promise : currentWrite.promise;
  });
  const first = store.save({ vision_model_ref: 'first' });
  const current = store.save({ vision_model_ref: 'current' });
  firstWrite.resolve({ vision_model_ref: 'first' });
  await readStarted.promise;
  assert.equal(reads, 1);
  currentWrite.resolve({ vision_model_ref: 'current' });
  await current;
  readback.resolve({ vision_model_ref: 'first' });
  await first;
  assert.equal(store.getSnapshot().values.vision_model_ref, 'current');
  assert.equal(store.getSnapshot().feedback.state, 'saved');
});

test('uncertain-save feedback is provided in both interface languages', async () => {
  for (const language of ['zh', 'en']) {
    const locale = JSON.parse(await readFile(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8'));
    const message = locale.personalContext.vision.unconfirmed;
    assert.equal(typeof message, 'string');
    assert.match(message, language === 'zh' ? /尚未确认/ : /not yet confirmed/);
  }
});

for (const action of ['new-selection', 'unsubscribe']) {
  test(`${action} finishes the local recovery wait without cancelling the shared request`, async () => {
    const sharedRequest = deferred();
    const store = new PersonalContextVisionSettings(async (method, params) => {
      if (method.endsWith('get_config')) return sharedRequest.promise;
      if (params.patch.vision_model_ref === 'failed') throw new Error('Validation failed');
      return { vision_model_ref: 'new' };
    });
    const unsubscribe = store.subscribe(() => {});
    let settled = false;
    const saving = store.save({ vision_model_ref: 'failed' }).catch(() => { settled = true; });
    await setImmediate();
    if (action === 'new-selection') await store.save({ vision_model_ref: 'new' });
    else unsubscribe();
    await setImmediate();
    assert.equal(settled, true);
    await saving;
    sharedRequest.resolve({ vision_model_ref: 'too-late' });
    await setImmediate();
    assert.equal(store.getSnapshot().values.vision_model_ref, action === 'new-selection' ? 'new' : '');
    unsubscribe();
  });
}

test('load failure preserves an earlier uncertain-save indication', async () => {
  let failRead = false;
  const store = new PersonalContextVisionSettings(async (method) => {
    if (method.endsWith('get_config') && !failRead) return { vision_model_ref: 'old' };
    throw Object.assign(new Error('Timed out'), { code: 'REQUEST_TIMEOUT' });
  });
  const unsubscribe = store.subscribe(() => {});
  await assert.rejects(store.save({ vision_model_ref: 'unknown' }));
  failRead = true;
  await store.load();
  assert.equal(store.getSnapshot().feedback.unconfirmed, true);
  assert.equal(store.getSnapshot().values.vision_model_ref, 'old');
  unsubscribe();
});
