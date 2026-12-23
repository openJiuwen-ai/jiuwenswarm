// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
const fs = require('node:fs');
const path = require('node:path');
const { createHash, randomUUID } = require('node:crypto');
const { isDeepStrictEqual } = require('node:util');

const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const safeId = value => typeof value === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/.test(value);
const assetName = value => typeof value === 'string' && /^assets\/(?:[\w-][\w.-]*\/)*[\w-][\w.-]*$/.test(value);

function readBytes(root, relative, max = 8 * 1024 * 1024) {
  const base = fs.realpathSync(root);
  const file = path.resolve(base, relative);
  if (!file.startsWith(base + path.sep) || fs.realpathSync(file) !== file) throw new Error('Invalid managed path');
  const stat = fs.lstatSync(file);
  if (!stat.isFile() || stat.size > max) throw new Error('Invalid managed file');
  return fs.readFileSync(file);
}

function readJSON(root, name) {
  try {
    return JSON.parse(readBytes(root, name).toString());
  } catch (error) {
    if (error.code === 'ENOENT') return undefined;
    throw error;
  }
}

// All writes are small, synchronous and complete before the renderer receives its receipt.
function writeJSON(directory, key, value) {
  const body = JSON.stringify(value);
  if (Buffer.byteLength(body) > 1024 * 1024) throw new Error('Desktop preferences too large');
  fs.mkdirSync(directory, {recursive:true,mode:0o700});
  if (fs.lstatSync(directory).isSymbolicLink()) throw new Error('Invalid preference directory');
  const temporary = path.join(directory, randomUUID());
  try {
    fs.writeFileSync(temporary, body, {flag:'wx',mode:0o600,flush:true});
    fs.renameSync(temporary, path.join(directory, key));
  } catch (error) {
    fs.rmSync(temporary, { force: true });
    throw error;
  }
}

function publication(directory) {
  const current = readJSON(directory,'webui/current.json');
  const revision = /^\/webui\/releases\/([a-f0-9]{64})\/index\.json$/.exec(current?.indexUrl)?.[1];
  if (current===undefined) return null;
  if (!revision) throw new Error('Invalid desktop publication pointer');
  const index = readBytes(directory,current.indexUrl.slice(1));
  if (digest(index) !== revision) throw new Error('Invalid publication hash');
  const published = JSON.parse(index);
  if (!Array.isArray(published.packages)) throw new Error('Invalid desktop publication');
  const packages = new Map();
  for (const pkg of published.packages) {
    if (!safeId(pkg.id) || packages.has(pkg.id) || !Array.isArray(pkg.views) ||
        !/^[a-f0-9]{32,64}$/.test(pkg.activation)) throw new Error('Invalid desktop package descriptor');
    packages.set(pkg.id, pkg);
  }
  return { packages, revision, session: current._desktopSession, roots: current._desktopRoots, directory };
}

// Preferences are scoped to a published activation. They require no file access.
function activePackage(record, current) {
  if (!record || !current) return null;
  const pkg = current.packages.get(record.id);
  return pkg && pkg.activation === record.activation ? pkg : null;
}

// Only offline resources need a verified, package-specific filesystem root.
function mediaPackage(pkg, current) {
  if (!pkg) return null;
  const relative = current.roots?.[pkg.id];
  const projected = 'webui/desktop-assets/' + pkg.activation;
  const ordinary = 'extension_pkgs/' + pkg.id + '/' + pkg.version;
  const builtin = typeof relative === 'string' && /^builtin_extension_pkgs(?:\/[\w-][\w+.-]*)+$/.test(relative);
  if (!builtin && relative !== projected && (relative !== ordinary || !/^[\w-][\w.+-]*$/.test(pkg.version))) {
    throw new Error('Invalid managed package source');
  }
  const root = path.join(current.directory, relative);
  try {
    if (fs.realpathSync(root) !== path.join(fs.realpathSync(current.directory), relative)) {
      throw new Error('Redirected desktop package');
    }
  } catch (error) {
    if (error.code === 'ENOENT') return null;
    throw error;
  }
  return { ...pkg, root };
}

function readAsset(pkg, name) {
  if (!assetName(name) || !pkg.hashes?.[name]) throw new Error('Unpublished startup resource');
  const bytes = readBytes(pkg.root,name,32*1024*1024);
  if (digest(bytes) !== pkg.hashes[name]) throw new Error('Startup resource changed');
  return bytes;
}

function needsIdentityRoot(value) {
  return !!(value?.splash || value?.logo || value?.favicon || value?.sidebarLogo);
}

function checkedIdentity(identity, pkg) {
  if (!identity || typeof identity !== 'object') return null;
  const value = {};
  const own = name => {
    if (!assetName(name) || !pkg.hashes[name]) throw new Error('Invalid identity resource');
    return name;
  };
  if (Object.hasOwn(identity,'name')) {
    if (typeof identity.name !== 'string' || [...identity.name].length > 32 || /[\p{Cc}\p{Zl}\p{Zp}]/u.test(identity.name)) {
      throw new Error('Invalid startup identity name');
    }
    value.name=identity.name;
  }
  for (const key of ['logo','favicon','sidebarLogo']) if (identity[key]) value[key] = own(identity[key]);
  if (identity.splash) {
    const {kind,src,layout,poster,label} = identity.splash;
    if (kind !== 'image' && kind !== 'html') throw new Error('Invalid startup surface');
    value.splash = {kind,src:own(src),layout:layout === 'viewport' ? layout : 'center'};
    if (poster) value.splash.poster = own(poster);
    if (label && ['zh','en'].every(key => typeof label[key] === 'string' && [...label[key]].length <= 200)) {
      value.splash.label = {zh:label.zh,en:label.en};
    }
  }
  return value;
}

function day() {
  const date = new Date();
  return [date.getFullYear(),date.getMonth()+1,date.getDate()].join('-');
}

function readState(target) {
  const value = readJSON(target, 'startup.json');
  if (value === undefined) return {};
  if (!value || typeof value !== 'object' || Array.isArray(value) ||
      Object.keys(value).some(key => !['identity', 'playback', 'played'].includes(key))) {
    throw new Error('Invalid desktop startup record');
  }
  for (const key of ['identity', 'playback']) {
    if (!(key in value)) continue;
    const item = value[key];
    if (!safeId(item?.id) || !/^[a-f0-9]{32,64}$/.test(item.activation)) throw new Error('Invalid startup owner');
    if (key === 'identity' && (!item.value || typeof item.value !== 'object' || Array.isArray(item.value))) {
      throw new Error('Invalid saved identity');
    }
    if (key === 'playback') validatePlayback(item);
  }
  if ('played' in value && (!value.played || typeof value.played !== 'object' || Array.isArray(value.played)
      || Object.values(value.played).some(day => typeof day !== 'string'))) throw new Error('Invalid playback history');
  return value;
}

function updateStorage(target, pkg, request) {
  const file = digest(pkg.id) + '.json';
  const saved = readJSON(target, file);
  if (saved !== undefined && (!Array.isArray(saved) || saved.some(row =>
      !Array.isArray(row) || row.length !== 2 || typeof row[0] !== 'string' ||
      (row[1] !== null && typeof row[1] !== 'string')))) throw new Error('Invalid plugin preferences');
  const values = new Map(saved);
  for (const stored of values.values()) if (stored !== null) JSON.parse(stored);
  if (saved && saved.length !== values.size) throw new Error('Duplicate plugin preference');
  const { method, key, value, legacy } = request;
  if (typeof key !== 'string' || !key.trim() || Buffer.byteLength(key) > 128) throw new Error('Invalid storage key');
  if (method === 'get') {
    // A tombstone distinguishes deletion from a preference awaiting migration.
    if (values.has(key)) return values.get(key);
    if (legacy == null) return null;
  }
  const next = method === 'get' ? legacy : value;
  if (method === 'delete') values.set(key, null);
  else if (['get', 'set'].includes(method) && typeof next === 'string' && Buffer.byteLength(next) <= 65536) {
    JSON.parse(next);
    values.set(key, next);
  } else throw new Error('Invalid storage operation');
  writeJSON(target, file, [...values]);
  return method === 'get' ? next : true;
}

function validatePlayback({ choice, enabled, policy, sound, volume = 1 }) {
  if (choice !== null && !safeId(choice)) throw new Error('Invalid playback option');
  if (!Number.isFinite(volume) || volume < 0 || volume > 1) throw new Error('Invalid playback volume');
  if ((policy !== undefined && !['session', 'daily', 'version'].includes(policy)) ||
      typeof enabled !== 'boolean' || typeof sound !== 'boolean') throw new Error('Invalid playback selection');
}

function setPlayback(candidate, request, pkg, current) {
  const { choice, sound, enabled, policy, volume = 1, intent } = request;
  validatePlayback(request);
  const options = pkg.views.flatMap(view => view.startup ?? []);
  if (!['select','restore'].includes(intent) || !options.length ||
      (choice !== null && !options.some(option => option.id === choice))) throw new Error('Invalid playback request');
  const saved = candidate.playback;
  const previous = saved && current.packages.get(saved.id);
  if (previous && previous.activation === saved.activation) {
    if (intent === 'restore') {
      return saved.id === pkg.id && saved.choice === choice && saved.sound === sound &&
        saved.enabled === enabled && saved.policy === policy && (saved.volume ?? 1) === volume;
    }
    if (choice === null && saved.id !== pkg.id) return false;
  }
  candidate.playback = { id: pkg.id, activation: pkg.activation, choice, sound, enabled, policy, volume };
  return true;
}

function createStartupStore(directory, session) {
  const target = path.join(directory, 'desktop-startup', 'default');

  // The file is the sole committed state. Each synchronous transaction has a private
  // candidate, so a failed rename cannot leak changes into a later unrelated commit.
  function update(request) {
    const current = publication(directory);
    if (!current || current.session !== session) throw new Error('Desktop publication has changed');
    const pkg = activePackage(request,current);
    if (request.type === 'storage') {
      if (!pkg) throw new Error('Desktop package is no longer active');
      return updateStorage(target, pkg, request);
    }
    const saved = readState(target);
    const candidate = { ...saved };
    if (request.type === 'identity' && request.revision !== current.revision) {
      throw new Error('Desktop identity publication changed');
    }
    if (request.type === 'identity' && request.value === null) {
      delete candidate.identity;
    } else if (!pkg) {
      throw new Error('Desktop package is no longer active');
    } else if (request.type === 'identity') {
      if (!pkg.appearance && !pkg.views.some(view=>view.slot==='application.appearance')) throw new Error('No appearance');
      const value = checkedIdentity(request.value,pkg);
      if (!value) throw new Error('Invalid identity');
      if (needsIdentityRoot(value) && !mediaPackage(pkg,current)) throw new Error('Desktop package is no longer active');
      candidate.identity = { id: pkg.id, activation: pkg.activation, value };
    } else if (request.type === 'playback') {
      if (!setPlayback(candidate, request, pkg, current)) return false;
      if (request.choice !== null && !mediaPackage(pkg,current)) throw new Error('Desktop package is no longer active');
    } else throw new Error('Unknown desktop operation');
    for (const field of ['identity','playback']) {
      const record = candidate[field];
      if (record && current.packages.get(record.id)?.activation !== record.activation) delete candidate[field];
    }
    // Compare after validation and retirement: a new activation can reuse the same brand.
    if (!isDeepStrictEqual(saved, candidate)) writeJSON(target, 'startup.json', candidate);
    return true;
  }

  function selection() {
    const current = publication(directory);
    const { playback } = readState(target);
    if (!activePackage(playback, current)) return null;
    return { id: playback.id, activation: playback.activation, choice: playback.choice, enabled: playback.enabled };
  }

  function resolve(reduced) {
    const current = publication(directory);
    const state = readState(target);
    const publishedIdentity = activePackage(state.identity,current);
    const identityOwner = needsIdentityRoot(state.identity?.value) ? mediaPackage(publishedIdentity,current) : publishedIdentity;
    const identity = identityOwner ? checkedIdentity(state.identity.value,identityOwner) : undefined;
    const preference = state.playback;
    const owner = preference?.choice ? mediaPackage(activePackage(preference,current),current) : null;
    const view = owner?.views.find(item=>item.startup?.some(option=>option.id===preference.choice));
    const media = view?.startup.find(option=>option.id===preference.choice);
    const key = media && JSON.stringify([owner.id,owner.version,media.id]);
    const played = state.played?.[key];
    const policy = preference?.policy ?? media?.policy;
    const eligible = media && preference.enabled && !reduced && (policy === 'session'
      || (policy === 'daily' ? played !== day() : !played));
    if (eligible) {
      return {pkg:owner,src:media.src,poster:media.poster,sound:preference.sound,audio:media.audio,volume:preference.volume,
        ...view.splash,play:true,claim:true,key,choice:media.id};
    }
    const splash = identity?.splash;
    const image = reduced && splash?.kind === 'html' ? splash.poster : splash?.src;
    return {pkg:identityOwner,src:image ?? identity?.logo,identity,play:false,claim:!!media,poster:splash?.poster};
  }

  function complete(plan, reason) {
    if (!plan.key || !['complete','skip'].includes(reason)) return;
    const state = readState(target);
    const owner = activePackage(state.playback, publication(directory));
    if (!owner || owner.id !== plan.pkg.id || owner.activation !== plan.pkg.activation ||
        state.playback.choice !== plan.choice) return;
    const played = Object.fromEntries([...Object.entries(state.played ?? {}),[plan.key,day()]].slice(-128));
    writeJSON(target,'startup.json',{...state,played});
  }
  return {resolve,update,complete,selection};
}

module.exports = {createStartupStore,readAsset};
