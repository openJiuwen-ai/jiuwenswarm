const fs = require('node:fs');
const path = require('node:path');

const PTC_MARKER_FILENAME = '.ptc-enabled';

function applyPackagedPtcEnvironment(env, { isPackaged, resourcesPath }) {
  if (!isPackaged || !resourcesPath) return env;

  const markerPath = path.join(resourcesPath, 'backend', PTC_MARKER_FILENAME);
  let marker;
  try {
    marker = fs.readFileSync(markerPath, 'utf8').trim().toLowerCase();
  } catch {
    return env;
  }
  // Keep accepted markers in sync with common/ptc_config.py (apply_ptc_bundle_marker).
  if (!['1', 'true', 'yes', 'on', 'enabled', 'ptc native runtime enabled'].includes(marker)) return env;

  const nextEnv = { ...env };
  if (!String(nextEnv.JIUWENSWARM_PTC_ENABLED || '').trim()) {
    nextEnv.JIUWENSWARM_PTC_ENABLED = 'true';
  }
  if (!String(nextEnv.JIUWENSWARM_PTC_STORE_ENABLED || '').trim()) {
    nextEnv.JIUWENSWARM_PTC_STORE_ENABLED = 'true';
  }
  return nextEnv;
}

module.exports = {
  PTC_MARKER_FILENAME,
  applyPackagedPtcEnvironment,
};
