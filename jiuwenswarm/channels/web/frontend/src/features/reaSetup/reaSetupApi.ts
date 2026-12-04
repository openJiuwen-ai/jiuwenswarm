import { webRequest } from '../../services/webClient';
import { selectLocalFiles } from '../workspace/localFilePicker';
import { selectProjectDirectory } from '../workspace/projectDirectoryPicker';
import type { ReaComponentConfigureResult, ReaSetupJob, ReaSetupScan } from './types';

type ReaPathSelection = { path: string | null; cancelled: boolean };
type ReaPathPickerKind = 'file' | 'directory';

let activePathSelection: {
  kind: ReaPathPickerKind;
  promise: Promise<ReaPathSelection>;
} | null = null;

function pickerError(
  result: { reason: 'unsupported' | 'cancelled' | 'failed'; message?: string },
): Error {
  return new Error(result.message || result.reason);
}

function selectPathOnce(
  kind: ReaPathPickerKind,
  select: () => Promise<ReaPathSelection>,
): Promise<ReaPathSelection> {
  if (activePathSelection) {
    return activePathSelection.kind === kind
      ? activePathSelection.promise
      : Promise.resolve({ path: null, cancelled: true });
  }
  const pending = (async () => {
    try {
      return await select();
    } finally {
      activePathSelection = null;
    }
  })();
  activePathSelection = { kind, promise: pending };
  return pending;
}

export const reaSetupApi = {
  status: (
    scope: 'all' | 'base' | 'enhanced' = 'all',
    timeoutMs?: number,
    probeHopper = false,
  ) =>
    webRequest<ReaSetupScan>(
      'rea.status.get',
      { scope, ...(probeHopper ? { probe_hopper: true } : {}) },
      { timeoutMs: timeoutMs ?? (probeHopper ? 390000 : 180000) },
    ),
  installBase: () => webRequest<ReaSetupJob>('rea.base.install', {}, { timeoutMs: 30000 }),
  installEnhanced: (components?: string[]) =>
    webRequest<ReaSetupJob>(
      'rea.enhanced.install',
      components ? { components } : {},
      { timeoutMs: 30000 },
    ),
  progress: (jobId: string) =>
    webRequest<ReaSetupJob>('rea.setup.progress', { job_id: jobId }, { timeoutMs: 15000 }),
  cancel: (jobId: string) =>
    webRequest<ReaSetupJob>('rea.setup.cancel', { job_id: jobId }, { timeoutMs: 15000 }),
  configure: (id: string, values: Record<string, string>) =>
    webRequest<ReaComponentConfigureResult>(
      'rea.component.configure',
      { id, values },
      { timeoutMs: 600000 },
    ),
  openComponent: (id: string) =>
    webRequest<{ opened: boolean; component_id: string; path: string }>(
      'rea.component.open',
      { id },
      { timeoutMs: 30000 },
    ),
  selectFile: (_title: string) => selectPathOnce('file', async () => {
    const result = await selectLocalFiles(false);
    if (result.ok) {
      return { path: result.files[0]?.path ?? null, cancelled: false };
    }
    if (result.reason === 'cancelled') {
      return { path: null, cancelled: true };
    }
    throw pickerError(result);
  }),
  selectDirectory: (_title: string) => selectPathOnce('directory', async () => {
    const result = await selectProjectDirectory();
    if (result.ok) {
      return { path: result.path, cancelled: false };
    }
    if (result.reason === 'cancelled') {
      return { path: null, cancelled: true };
    }
    throw pickerError(result);
  }),
};
