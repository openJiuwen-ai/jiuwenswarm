const test = require('node:test');
const assert = require('node:assert/strict');
const { mkdtempSync, readFileSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { createCipheriv, createDecipheriv, randomBytes } = require('node:crypto');
const { createEntryCredentials, supportsEntryCredentials } = require('../../jiuwenswarm/channels/desktop/electron/entry_credentials.cjs');

test('managed entry credentials are encrypted, scoped and explicitly removable', (t) => {
  const directory = mkdtempSync(join(tmpdir(), 'entry-credentials-test-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const file = join(directory, 'credentials.json');
  const key = randomBytes(32);
  const safeStorage = {
    isEncryptionAvailable: () => true,
    encryptString(value) {
      const iv = randomBytes(12);
      const cipher = createCipheriv('aes-256-gcm', key, iv);
      const bytes = Buffer.concat([cipher.update(value, 'utf8'), cipher.final()]);
      return Buffer.concat([iv, cipher.getAuthTag(), bytes]);
    },
    decryptString(bytes) {
      const decipher = createDecipheriv('aes-256-gcm', key, bytes.subarray(0, 12));
      decipher.setAuthTag(bytes.subarray(12, 28));
      return Buffer.concat([decipher.update(bytes.subarray(28)), decipher.final()]).toString();
    },
  };
  const store = createEntryCredentials(file, safeStorage, 'win32');
  const apply = (operation, scope = 'A', account = 'demo-user', packageId = 'client.one') => {
    const request = { operation, scope };
    if (operation !== 'list') request.account = account;
    if (operation === 'save') request.password = 'example-fixture-secret';
    return store(packageId, request);
  };
  apply('save');
  assert.equal(readFileSync(file, 'utf8').includes('example-fixture-secret'), false);
  assert.equal(apply('read'), 'example-fixture-secret');
  assert.deepEqual(apply('list', 'B'), []);
  assert.equal(apply('read', 'A', 'demo-user', 'client.two'), null);
  assert.equal(apply('read', 'A', 'other-user'), null);
  apply('save', 'B');
  apply('forget');
  assert.deepEqual(apply('list'), []);
  assert.deepEqual(apply('list', 'B'), [{ account: 'demo-user', hasPassword: true }]);
  store('client.one', { operation: 'save', scope: 'B', account: 'demo-user' });
  assert.deepEqual(apply('list', 'B'), [{ account: 'demo-user', hasPassword: false }]);
  assert.equal(apply('read', 'B'), null);
  assert.throws(() => store('client.one', { operation: 'list', scope: 'B', account: 'demo-user' }), /fields/);
  assert.throws(() => store('client.one', { operation: 'read', scope: 'B', account: 'demo-user', password: 'secret' }), /fields/);
  assert.throws(() => store('client.one', { operation: 'forget', scope: ' ', account: 'demo-user' }), /Invalid/);
  assert.throws(() => createEntryCredentials(file, { isEncryptionAvailable: () => false }, 'win32')('client.one',
    { operation: 'list', scope: 'A' }), /unavailable/);
});

test('macOS keeps the entry and account metadata independent of Keychain authorization', (t) => {
  const directory = mkdtempSync(join(tmpdir(), 'entry-credentials-test-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const file = join(directory, 'credentials.json');
  let probes = 0;
  let available = true;
  const safeStorage = {
    isEncryptionAvailable() { probes++; return available; },
    encryptString() { return Buffer.from('test ciphertext'); },
    decryptString() { return 'test secret'; },
  };
  const store = createEntryCredentials(file, safeStorage, 'darwin');
  const account = { scope: 'service', account: 'test account' };
  assert.equal(supportsEntryCredentials(safeStorage, 'darwin'), true);
  store('test.workbench', { operation: 'save', ...account });
  assert.equal(store('test.workbench', { operation: 'read', ...account }), null);
  assert.deepEqual(store('test.workbench', { operation: 'list', scope: 'service' }), [
    { account: account.account, hasPassword: false },
  ]);
  assert.equal(probes, 0);

  store('test.workbench', { operation: 'save', ...account, password: 'test secret' });
  const saved = readFileSync(file, 'utf8');
  assert.ok(!saved.includes('test secret'));
  assert.equal(store('test.workbench', { operation: 'read', ...account }), 'test secret');
  assert.equal(probes, 2);
  available = false;
  assert.throws(() => store('test.workbench', { operation: 'read', ...account }), /unavailable/);
  assert.throws(() => store('test.workbench', { operation: 'save', ...account, password: 'other secret' }), /unavailable/);
  assert.equal(readFileSync(file, 'utf8'), saved);
  store('test.workbench', { operation: 'forget', ...account });
  assert.equal(probes, 4);
});

test('secure storage discovery rejects Linux plaintext backends and reports platform support', () => {
  let backend = 'basic_text';
  const safeStorage = { isEncryptionAvailable: () => true, getSelectedStorageBackend: () => backend };
  assert.equal(supportsEntryCredentials(safeStorage, 'linux'), false);
  backend = 'unknown';
  assert.equal(supportsEntryCredentials(safeStorage, 'linux'), false);
  backend = 'gnome_libsecret';
  assert.equal(supportsEntryCredentials(safeStorage, 'linux'), true);
  assert.equal(supportsEntryCredentials(safeStorage, 'darwin'), true);
  assert.equal(supportsEntryCredentials(safeStorage, 'win32'), true);
});
