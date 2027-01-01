// Where the logs of the desktop shell go, next to the logs of the Python desktop app.
//
// The location can be changed in config.yaml, in its logging section:
//   unified_dir is the directory of all logs; the dir inside the section of a directory (here channel)
//   moves that directory only. A path can be absolute or relative to the data directory.
//
// config.yaml is read once, when the desktop shell starts. The usual block style is recognised, and a
// logging section written on one line. With any other form the logs stay in their default location.

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const DIRECTORY_NAMES = ['launcher', 'gateway', 'server', 'worker', 'channel', 'video'];
const LOGGING_LINE = /^(?:["']logging["']|logging)\s*:/;
const SETTING = /^(["']?)([\w-]+)\1\s*:\s*(.*)$/;
const RAW_UNC_PATH = /^\\\\[^\\/"\r\n]+\\(?!\\)/;

function withoutComment(line) {
  let quote = null;
  for (let index = 0; index < line.length; index += 1) {
    const char = line[index];
    if (quote) {
      if (char === quote) quote = null;
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (char === '#' && index > 0 && /\s/.test(line[index - 1])) {
      return line.slice(0, index);
    }
  }
  return line;
}

// The text of a value written on one line: quotes removed, the escapes of double quotes resolved.
function scalarText(text) {
  const value = text.trim();
  if (value.length >= 2 && value.startsWith('"') && value.endsWith('"')) {
    const inner = value.slice(1, -1);
    // Preserve the leading pair for UNC paths written with bare separators.
    const decoded = inner.replace(/\\(["\\/])/g, '$1');
    return RAW_UNC_PATH.test(inner) ? '\\' + decoded : decoded;
  }
  if (value.length >= 2 && value.startsWith("'") && value.endsWith("'")) {
    return value.slice(1, -1).replace(/''/g, "'");
  }
  return value;
}

// A directory written in the configuration, or undefined when nothing is written.
function directoryValue(text) {
  const value = scalarText(text ?? '');
  return value === '' || value === '~' || value === 'null' ? undefined : value;
}

function flowValue(body, key) {
  const match = new RegExp('(?:^|[{,]\\s*)' + key + '\\s*:\\s*(\\{[^}]*\\}|[^,}]*)').exec(body.trimStart());
  return match ? match[1] : undefined;
}

// Remember where a directory goes, when the configuration says so.
function setDir(settings, name, text) {
  const dir = directoryValue(text);
  if (dir !== undefined) settings.dirs[name] = dir;
}

function parseFlowLogging(body) {
  const settings = { unifiedDir: directoryValue(flowValue(body, 'unified_dir')), dirs: {} };
  for (const name of DIRECTORY_NAMES) {
    const section = flowValue(body, name);
    if (section !== undefined && section.trimStart().startsWith('{')) {
      setDir(settings, name, flowValue(section.trim().slice(1, -1), 'dir'));
    }
  }
  return settings;
}

function parseBlockLogging(lines, start) {
  const settings = { unifiedDir: undefined, dirs: {} };
  let baseIndent = null;
  let section = null;
  for (let index = start + 1; index < lines.length; index += 1) {
    const line = withoutComment(lines[index]).replace(/\s+$/, '');
    if (!line.trim()) continue;
    const indent = line.length - line.trimStart().length;
    if (indent === 0) break;
    const match = SETTING.exec(line.trim());
    if (!match) continue;
    if (baseIndent === null) baseIndent = indent;
    const key = scalarText(match[2]);
    const value = match[3].trim();
    if (indent === baseIndent) {
      section = null;
      if (key === 'unified_dir') {
        settings.unifiedDir = directoryValue(value);
      } else if (DIRECTORY_NAMES.includes(key)) {
        section = key;
        if (value.startsWith('{')) setDir(settings, key, flowValue(value.slice(1, -1), 'dir'));
      }
    } else if (section && indent > baseIndent && key === 'dir' && settings.dirs[section] === undefined) {
      setDir(settings, section, value);
    }
  }
  return settings;
}

// The settings of the logging section that concern the location of the logs:
// { unifiedDir: string | undefined, dirs: { <directory name>: string } }.
function parseLoggingSection(text) {
  const lines = text.split(/\r?\n/);
  const start = lines.findIndex(line => LOGGING_LINE.test(line));
  if (start < 0) return { unifiedDir: undefined, dirs: {} };
  const line = withoutComment(lines[start]);
  const rest = line.slice(line.indexOf(':') + 1).trim();
  if (rest.startsWith('{')) return parseFlowLogging(rest.slice(1, rest.lastIndexOf('}')));
  return parseBlockLogging(lines, start);
}

function resolveDir(dir, dataDir) {
  if (dir.startsWith('~/') || dir.startsWith('~' + path.sep)) {
    return path.join(os.homedir(), dir.slice(2));
  }
  return path.isAbsolute(dir) ? dir : path.join(dataDir, dir);
}

// Whether the directory can be created and a file can be written in it.
function usable(directory) {
  try {
    fs.mkdirSync(directory, { recursive: true });
    const probe = path.join(directory, `.write_probe_${process.pid}`);
    fs.writeFileSync(probe, '');
    fs.unlinkSync(probe);
    return true;
  } catch {
    return false;
  }
}

// logs/channel/desktop of the data directory, or wherever the logging section of config.yaml puts it.
// Try the configured channel directory and then the unified log root.
function desktopLogsDir(configPath, dataDir) {
  const fallback = path.join(dataDir, 'logs', 'channel', 'desktop');
  let settings;
  try {
    settings = parseLoggingSection(fs.readFileSync(configPath, 'utf8'));
  } catch {
    return fallback;
  }
  const candidates = [];
  if (settings.dirs.channel !== undefined) {
    const configured = resolveDir(settings.dirs.channel, dataDir);
    const name = path.basename(configured);
    const channelDir = (process.platform === 'win32' ? name.toLowerCase() : name) === 'channel'
      ? configured : path.join(configured, 'channel');
    candidates.push(path.join(channelDir, 'desktop'));
  }
  if (settings.unifiedDir !== undefined) {
    candidates.push(path.join(resolveDir(settings.unifiedDir, dataDir), 'channel', 'desktop'));
  }
  for (const configured of new Set(candidates)) {
    if (usable(configured)) return configured;
    console.error(`[electron] log directory ${configured} cannot be used`);
  }
  return fallback;
}

module.exports = { parseLoggingSection, desktopLogsDir };
