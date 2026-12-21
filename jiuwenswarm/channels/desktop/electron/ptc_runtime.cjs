const fs = require('node:fs');
const path = require('node:path');

const PTC_MARKER_FILENAME = '.ptc-enabled';

function applyPackagedPtcEnvironment(env, { isPackaged, resourcesPath }) {
  if (!isPackaged || !resourcesPath) return env;

  const markerPath = path.join(resourcesPath, 'backend', PTC_MARKER_FILENAME);
  if (!fs.existsSync(markerPath)) return env;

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
