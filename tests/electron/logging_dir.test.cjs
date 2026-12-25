const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {
  parseLoggingSection,
  desktopLogsDir,
} = require('../../jiuwenswarm/channels/desktop/electron/logging_dir.cjs');

test('without a logging section, or without location settings, nothing is set', () => {
  assert.deepEqual(parseLoggingSection('models: {}\nreact: {}\n'), { unifiedDir: undefined, dirs: {} });
  const levelsOnly = 'models: {}\nlogging:\n  level: INFO\n  gateway: INFO\n  channel: INFO\n  agent_server: INFO\nreact: {}\n';
  assert.deepEqual(parseLoggingSection(levelsOnly), { unifiedDir: undefined, dirs: {} });
});

test('unified_dir and the dir of one directory are read from the usual block style', () => {
  const config = [
    'logging:',
    '  level: INFO',
    '  unified_dir: "D:\\logs\\elsewhere" # all logs',
    "  channel: INFO",
    '  worker:',
    "    dir: 'worker-logs'",
    '  gateway:',
    '    gateway: WARNING',
    '    dir: ~',
    '  server:',
    '    dir: ""',
    'react: {}',
  ].join('\n');
  assert.deepEqual(parseLoggingSection(config), {
    unifiedDir: 'D:\\logs\\elsewhere',
    dirs: { worker: 'worker-logs' },
  });
});

test('a comment after a value and a quoted key do not confuse the reading', () => {
  const config = [
    'logging:',
    '  "unified_dir": logs-elsewhere   # relative to the data directory',
    '  channel:  # a level key with a comment',
    '  video:',
    "    dir: '/var/log/video # not a comment'",
    'react: {}',
  ].join('\n');
  assert.deepEqual(parseLoggingSection(config), {
    unifiedDir: 'logs-elsewhere',
    dirs: { video: '/var/log/video # not a comment' },
  });
});

test('a logging section written on one line is read too', () => {
  const config = 'logging: {level: INFO, gateway: INFO, unified_dir: "D:/all", channel: {channel: INFO, dir: D:/c}}\n';
  assert.deepEqual(parseLoggingSection(config), { unifiedDir: 'D:/all', dirs: { channel: 'D:/c' } });
});

test('Windows drive and UNC paths keep their separators', () => {
  const config = 'logging:\n  unified_dir: "\\\\host\\share\\new"\n  channel:\n    dir: "C:\\new\\temp"\n';
  assert.deepEqual(parseLoggingSection(config), {
    unifiedDir: '\\\\host\\share\\new',
    dirs: { channel: 'C:\\new\\temp' },
  });
});

test('inline logging mappings accept whitespace before the first key', () => {
  const flow = 'logging: { unified_dir: D:/all, channel: { dir: D:/c, channel: INFO } }\n';
  assert.deepEqual(parseLoggingSection(flow), { unifiedDir: 'D:/all', dirs: { channel: 'D:/c' } });

  const block = 'logging:\n  channel: { dir: D:/c }\n';
  assert.deepEqual(parseLoggingSection(block), { unifiedDir: undefined, dirs: { channel: 'D:/c' } });
});

test('a level-only inline section leaves unified_dir in effect', () => {
  const expected = { unifiedDir: 'service-logs', dirs: {} };
  const block = 'logging:\n  unified_dir: service-logs\n  worker: {llm: WARNING}\n';
  assert.deepEqual(parseLoggingSection(block), expected);

  const flow = 'logging: {level: INFO, unified_dir: service-logs, worker: {llm: WARNING}}\n';
  assert.deepEqual(parseLoggingSection(flow), expected);
});

test('any other form of the logging section leaves the settings empty', () => {
  assert.deepEqual(parseLoggingSection('{models: {}, logging: {unified_dir: D:/all}}'), { unifiedDir: undefined, dirs: {} });
  assert.deepEqual(parseLoggingSection('[logging, DEBUG]'), { unifiedDir: undefined, dirs: {} });
});

test('the logs of the desktop shell follow channel.dir, then unified_dir, then the default', t => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'jw-logging-dir-'));
  try {
    const config = path.join(home, 'config.yaml');
    const dataDir = path.join(home, 'data');
    const fallback = path.join(dataDir, 'logs', 'channel', 'desktop');
    assert.equal(desktopLogsDir(config, dataDir), fallback, 'no config.yaml');

    fs.writeFileSync(config, 'logging:\n  level: INFO\n');
    assert.equal(desktopLogsDir(config, dataDir), fallback);

    fs.writeFileSync(config, `logging:\n  level: INFO\n  unified_dir: "${path.join(home, 'all')}"\n`);
    assert.equal(desktopLogsDir(config, dataDir), path.join(home, 'all', 'channel', 'desktop'));

    fs.writeFileSync(
      config,
      `logging:\n  level: INFO\n  unified_dir: logs-elsewhere\n  channel:\n    dir: "${path.join(home, 'desktop-logs')}"\n`,
    );
    assert.equal(desktopLogsDir(config, dataDir), path.join(home, 'desktop-logs', 'channel', 'desktop'));

    const userHome = path.join(home, 'user-home');
    t.mock.method(os, 'homedir', () => userHome);
    fs.writeFileSync(config, 'logging:\n  unified_dir: ~/service-logs\n');
    assert.equal(desktopLogsDir(config, dataDir), path.join(userHome, 'service-logs', 'channel', 'desktop'));

    fs.writeFileSync(config, 'logging:\n  unified_dir: service-logs\n  channel:\n    dir: ~/desktop-logs\n');
    assert.equal(desktopLogsDir(config, dataDir), path.join(userHome, 'desktop-logs', 'channel', 'desktop'));
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
});

test('a location that cannot be used sends the logs of the desktop shell to the default location', () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'jw-logging-dir-'));
  try {
    const config = path.join(home, 'config.yaml');
    const dataDir = path.join(home, 'data');
    // A file where a directory of the location should be. The location is relative to the data directory.
    fs.mkdirSync(dataDir, { recursive: true });
    fs.writeFileSync(path.join(dataDir, 'a-file'), '');
    fs.writeFileSync(config, 'logging:\n  channel:\n    dir: "a-file/desktop-logs"\n');

    const previousError = console.error;
    const printed = [];
    console.error = line => printed.push(String(line));
    try {
      assert.equal(desktopLogsDir(config, dataDir), path.join(dataDir, 'logs', 'channel', 'desktop'));
      fs.writeFileSync(config, 'logging:\n  unified_dir: all\n  channel:\n    dir: a-file/channel\n');
      assert.equal(desktopLogsDir(config, dataDir), path.join(dataDir, 'all', 'channel', 'desktop'));
    } finally {
      console.error = previousError;
    }
    assert.match(printed.join('\n'), /cannot be used/);
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
});

test('both Electron packagers ship the file that reads the log location', () => {
  for (const script of ['build-electron-exe.ps1', 'build-electron-exe.sh']) {
    const source = fs.readFileSync(path.join(__dirname, '../../scripts', script), 'utf8');
    assert.match(source, /(?:Copy-Item|cp).*logging_dir\.cjs/);
  }
});
