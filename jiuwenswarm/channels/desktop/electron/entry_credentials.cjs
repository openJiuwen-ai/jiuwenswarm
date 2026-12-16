const fs = require('node:fs');

const linuxBackends = new Set(['gnome_libsecret', 'kwallet', 'kwallet5', 'kwallet6']);

function supportsEntryCredentials(safeStorage, platform = process.platform) {
  // On macOS, testing availability can synchronously request Keychain access.
  // Entry activation only advertises the provider. Secret operations check access.
  if (platform === 'darwin') return true;
  return safeStorage.isEncryptionAvailable()
    && (platform !== 'linux' || linuxBackends.has(safeStorage.getSelectedStorageBackend()));
}

function createEntryCredentials(file, safeStorage, platform = process.platform) {
  function load() {
    try {
      return JSON.parse(fs.readFileSync(file, 'utf8'));
    } catch (error) {
      if (error.code === 'ENOENT') return [];
      throw error;
    }
  }

  function persist(records) {
    const temporary = file + '.new';
    fs.writeFileSync(temporary, JSON.stringify(records), { mode: 0o600 });
    fs.renameSync(temporary, file);
  }

  function availableStorage() {
    if (!safeStorage.isEncryptionAvailable()) throw new Error('Credential storage unavailable');
    return safeStorage;
  }

  return (packageId, input) => {
    if (!supportsEntryCredentials(safeStorage, platform)) throw new Error('Credential storage unavailable');
    if (!input || typeof input !== 'object' || Array.isArray(input)
      || typeof input.scope !== 'string' || !input.scope.trim() || input.scope.length > 2048
      || !['list', 'read', 'save', 'forget'].includes(input.operation)) throw new Error('Invalid credential request');
    const fields = ['operation', 'scope'];
    if (input.operation !== 'list') fields.push('account');
    if (input.operation === 'save') fields.push('password');
    if (!Object.keys(input).every(key => fields.includes(key))) throw new Error('Invalid credential request fields');
    const scope = input.scope;
    const records = load();
    const matchesScope = record => record.packageId === packageId && record.scope === scope;
    if (input.operation === 'list') {
      return records.filter(matchesScope).map(record => ({ account: record.account, hasPassword: !!record.encrypted }));
    }
    const account = input.account;
    if (typeof account !== 'string' || !account.trim() || account.length > 256) throw new Error('Invalid credential account');
    const index = records.findIndex(record => matchesScope(record) && record.account === account);
    if (input.operation === 'read') {
      const encrypted = records[index]?.encrypted;
      return encrypted ? availableStorage().decryptString(Buffer.from(encrypted, 'base64')) : null;
    }
    if (index >= 0) records.splice(index, 1);
    if (input.operation === 'save') {
      if (input.password !== undefined && (typeof input.password !== 'string' || !input.password.length || input.password.length > 2048)) {
        throw new Error('Invalid credential secret');
      }
      const encrypted = input.password === undefined ? null : availableStorage().encryptString(input.password).toString('base64');
      records.unshift({ packageId, scope, account, encrypted });
    }
    persist(records);
    return null;
  };
}

module.exports = { createEntryCredentials, supportsEntryCredentials };
