const fs = require('node:fs');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { pathToFileURL } = require('node:url');

const releaseIndex = /^\/webui\/releases\/([0-9a-f]{64})\/index\.json$/;
const splashFormats = new Set(['.svg', '.webp', '.png', '.gif', '.jpg', '.jpeg']);
const identity = value => typeof value === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/.test(value);
const record = value => !!value && typeof value === 'object' && !Array.isArray(value);
const exact = (value, keys) => record(value) && Object.keys(value).length === keys.length
  && keys.every(key => Object.hasOwn(value, key));
const sizes = ['width', 'height', 'minWidth', 'minHeight'];
const defaultEntryControls = ['close', 'quit'];
const controls = [...defaultEntryControls, 'minimize', 'toggleMaximize', 'toggleFullscreen'];

function validEntryWindows(value) {
  if (!record(value) || Object.keys(value).length === 0) return false;
  return Object.entries(value).every(([role, profile]) => identity(role) && role !== 'workspace'
    && exact(profile, [...sizes, 'frame', 'controls'])
    && sizes.every(key => Number.isInteger(profile[key]) && profile[key] >= 320 && profile[key] <= 4096)
    && profile.minWidth <= profile.width && profile.minHeight <= profile.height
    && typeof profile.frame === 'boolean' && Array.isArray(profile.controls)
    && profile.controls.every(action => controls.includes(action)) && new Set(profile.controls).size === profile.controls.length);
}

function entryWindowProfile(windows, role) {
  return windows && Object.hasOwn(windows, role) ? windows[role] : undefined;
}

async function readEntryPublication(frontend, request, signal) {
  const url = new URL('/webui/current.json', frontend);
  const response = await request(url, { credentials: 'include', redirect: 'error', signal });
  if (!response.ok) {
    await response.body?.cancel();
    if (response.status === 503) return null;
    throw new Error(`Desktop WebUI startup check returned HTTP ${response.status}`);
  }
  const startup = await response.json();
  if (startup?.schemaVersion !== 1 || !releaseIndex.test(startup.indexUrl)
    || (startup.entryWindows !== undefined && (!startup.requiredEntry || !validEntryWindows(startup.entryWindows)))) {
    throw new Error('Invalid WebUI startup descriptor');
  }
  return startup;
}

async function waitForEntryPublication(frontend, token, signal) {
  const url = new URL('/webui/current.json', frontend);
  const accessUrl = new URL(url);
  accessUrl.searchParams.set('dt', token);
  const access = await fetch(accessUrl, { redirect: 'manual', signal });
  const cookie = access.headers.get('set-cookie')?.split(';', 1)[0];
  if (access.status !== 302 || !cookie) throw new Error('Could not authorize the desktop WebUI startup check');
  const request = (url, options) => fetch(url, { ...options, headers: { Cookie: cookie } });
  while (!await readEntryPublication(frontend, request, signal)) await delay(100, undefined, { signal });
}

function brandFile(directory, name) {
  const target = path.join(fs.realpathSync(directory), name);
  if (fs.realpathSync(target) !== target || !fs.statSync(target).isFile()) {
    throw new Error('Invalid desktop WebUI launch file');
  }
  return target;
}

function readDesktopBrand(directory, locale) {
  if (!fs.existsSync(directory)) return {};
  const brand = JSON.parse(fs.readFileSync(brandFile(directory, 'brand.json'), 'utf8'));
  const { title, splashLabel, splash, splashLayout } = brand ?? {};
  const fields = ['title', 'splashLabel', 'splash'];
  if (splashLayout !== undefined) fields.push('splashLayout');
  const localized = value => exact(value, ['zh', 'en']) && Object.values(value).every(text =>
    typeof text === 'string' && text.trim().length && text.length <= 200);
  if (!exact(brand, fields) || typeof splash !== 'string' || !/^splash\.[a-z]+$/.test(splash)
    || !splashFormats.has(path.extname(splash)) || !localized(title) || !localized(splashLabel)
    || (splashLayout !== undefined && (splashLayout !== 'viewport' || splash !== 'splash.svg'))) {
    throw new Error('Invalid desktop WebUI launch material');
  }
  const language = locale.toLowerCase().startsWith('zh') ? 'zh' : 'en';
  return {
    title: title[language],
    label: splashLabel[language],
    splash: pathToFileURL(brandFile(directory, splash)).href,
    splashLayout,
    language,
  };
}

module.exports = {
  defaultEntryControls, entryWindowProfile, readDesktopBrand,
  validEntryWindows, waitForEntryPublication, readEntryPublication,
};
