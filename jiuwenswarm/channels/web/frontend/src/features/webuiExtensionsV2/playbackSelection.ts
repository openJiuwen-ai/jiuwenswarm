import type { InstalledWebUIExtension } from './readInstalledExtensions';
import type { WebUIOps } from './extensionSdkTypes';
import { activationPattern, identityPattern } from './packagePaths';

const KEY = 'workswarm.webui.startup.provider';

interface Selection {
  id: string;
  activation: string;
  choice: string | null;
  enabled: boolean;
}

function validatePlayback({ sound, volume = 1, policy }: { sound?: unknown; volume?: unknown; policy?: unknown }) {
  if (sound !== undefined && typeof sound !== 'boolean') throw new Error('Invalid playback sound');
  if (typeof volume !== 'number' || !Number.isFinite(volume) || volume < 0 || volume > 1)
    throw new Error('Invalid playback volume');
  if (policy !== undefined && policy !== 'session' && policy !== 'daily' && policy !== 'version')
    throw new Error('Invalid playback policy');
}

function parseSelection(raw: string | null): Selection | null {
  if (raw === null) return null;
  const saved = JSON.parse(raw);
  if (
    typeof saved?.id !== 'string' ||
    !identityPattern.test(saved.id) ||
    typeof saved.activation !== 'string' ||
    !activationPattern.test(saved.activation) ||
    (saved.choice !== null && (typeof saved.choice !== 'string' || !identityPattern.test(saved.choice))) ||
    typeof saved.enabled !== 'boolean'
  )
    throw new Error('Invalid WebUI startup preference');
  validatePlayback(saved);
  const { id, activation, choice, enabled } = saved;
  return { id, activation, choice, enabled };
}

export function choosePlayback(
  pkg: InstalledWebUIExtension,
  settings: Parameters<WebUIOps['splash']['select']>[0],
  initial?: PlaybackCheck,
): boolean {
  const { id: choice, enabled, intent } = settings;
  validatePlayback(settings);
  // A read failure must propagate. Only an explicit action may replace malformed data.
  const raw = window.localStorage.getItem(KEY);
  let old: Selection | null = null;
  try {
    old = parseSelection(raw);
  } catch (error) {
    if (intent !== 'select') throw error;
  }
  const { id, activation } = pkg;
  if (old && old.id !== id && (intent === 'restore' || choice === null)) return false;
  if (old && intent === 'restore') {
    if (old.activation === activation) return old.choice === choice && old.enabled === enabled;
    // An early appearance view can restore its own previous activation only while the record is unchanged.
    if (raw !== initial?.before) return false;
  }
  window.localStorage.setItem(KEY, JSON.stringify({ id, activation, choice, enabled }));
  return true;
}

/** Opening discovery is read-only. It can run before an activation succeeds. */
export function currentPlayback(packages: readonly InstalledWebUIExtension[]) {
  if (typeof window === 'undefined') return null;
  const saved = parseSelection(window.localStorage.getItem(KEY));
  if (!saved) return null;
  const active = packages.find((pkg) => pkg.id === saved.id);
  if (active?.activation === saved.activation) return saved;
  return null;
}

/** Shared by early views and the complete release so neither can undo a later choice in another tab. */
export interface PlaybackCheck {
  readonly before: string | null;
}

export function beginPlaybackCheck(): PlaybackCheck {
  try {
    if (typeof window !== 'undefined') return { before: window.localStorage.getItem(KEY) };
  } catch (error) {
    console.warn('Could not snapshot WebUI playback preferences', error instanceof Error ? error.name : 'Unavailable');
  }
  return { before: null };
}

export function reconcilePlayback(
  { before }: PlaybackCheck,
  packages: readonly InstalledWebUIExtension[],
  errors: ReadonlyMap<string, string>,
) {
  if (before === null) return;
  try {
    const saved = parseSelection(before);
    if (!saved || errors.has(saved.id)) return;
    const owner = packages.find((pkg) => pkg.id === saved.id);
    if (owner?.activation !== saved.activation && window.localStorage.getItem(KEY) === before)
      window.localStorage.removeItem(KEY);
  } catch (error) {
    console.warn('Could not reconcile WebUI playback preferences', error instanceof Error ? error.name : 'Unavailable');
  }
}
