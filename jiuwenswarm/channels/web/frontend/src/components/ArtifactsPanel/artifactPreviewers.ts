import type { WebUIRuntime } from '../../features/webui/runtime/types.ts';
import type { WebUIClientLike } from '../../features/webui/transport/webClientTransport.ts';
import { WEBUI_DISPATCH_METHOD } from '../../features/webui/contracts/wire.ts';
import { requestHostPanelOpen } from '../../features/webui/client/panelNavigation.ts';

export type LocalizedText = string | { zh?: string; en?: string };

export interface ArtifactPreviewerInfo {
  package_id: string;
  handler_id: string;
  display_name: LocalizedText;
  extensions: string[];
  mime_types: string[];
  target_slot: string;
  target_panel: string;
  order: number;
  plugin_name: LocalizedText;
  plugin_source: string;
}

export interface ArtifactPreviewCatalog {
  revision: string;
  previewers: ArtifactPreviewerInfo[];
  errors: Record<string, string>;
}

export interface ArtifactPreviewFileRefPayload {
  ref_id: string;
  token: string;
  name: string;
  mime_type: string;
  size: number;
  file_hash: string;
  file_version: string;
  expires_at: number;
  package_id: string;
  handler_id: string;
  read_only: boolean;
}

export interface ArtifactPreviewOpenReceipt {
  event: string;
  accepted: boolean;
  status: string;
  code?: string;
  message?: string;
  file_ref?: ArtifactPreviewFileRefPayload;
}

export interface ArtifactPreviewTargetArtifact {
  id: string;
  name: string;
  mimeType?: string;
  downloadUrl?: string;
  downloadToken?: string;
  path?: string;
  size?: number;
  timestamp?: number;
}

export type ArtifactPreviewErrorKind =
  | 'timeout'
  | 'plugin_disabled'
  | 'file_too_large'
  | 'file_unavailable'
  | 'permission_denied'
  | 'delivery_failed'
  | 'unknown';

export const ARTIFACT_PREVIEWERS_LIST_EVENT = 'ui.artifact.previewers.list';
export const ARTIFACT_PREVIEW_OPEN_EVENT = 'ui.artifact.preview.open';
export const ARTIFACT_PREVIEW_CLOSE_EVENT = 'ui.artifact.preview.close';
export const DEFAULT_PREVIEWER_SLOT = 'conversation.panel.right';

const GENERIC_MIME_TYPES = new Set(['', 'application/octet-stream', 'binary/octet-stream']);

export function extractFilenameExtension(filename: string): string {
  const cleaned = (filename || '').trim();
  const base = cleaned.split(/[\\/]/).pop() ?? '';
  const dot = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return '';
  return base.slice(dot + 1).trim().toLowerCase();
}

export function extractEffectiveMime(mimeType?: string): string {
  const base = (mimeType || '').split(';', 1)[0].trim().toLowerCase();
  if (!base || GENERIC_MIME_TYPES.has(base)) return '';
  return base;
}

export function resolveLocalizedText(
  value: LocalizedText | undefined,
  language = 'en',
  fallback = '',
): string {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed || fallback;
  }
  if (value && typeof value === 'object') {
    const isZh = language.toLowerCase().startsWith('zh');
    const primary = isZh ? value.zh : value.en;
    const secondary = isZh ? value.en : value.zh;
    const resolved = (primary || secondary || '').trim();
    return resolved || fallback;
  }
  return fallback;
}

function sortLabel(value: LocalizedText): string {
  if (typeof value === 'string') return value.toLowerCase();
  return (value.en || value.zh || '').toLowerCase();
}

function normalizeExtension(ext: string): string {
  return ext.trim().replace(/^\.+/, '').toLowerCase();
}

function normalizeMime(mime: string): string {
  return mime.split(';', 1)[0].trim().toLowerCase();
}

/**
 * Deterministic, installation-order-independent artifact previewer matching.
 * Mirrors backend match_artifact_previewers ordering:
 * (order, sortLabel(display_name), package_id, handler_id).
 */
export function matchArtifactPreviewers(
  previewers: readonly ArtifactPreviewerInfo[],
  artifact: { name: string; mimeType?: string },
): ArtifactPreviewerInfo[] {
  const ext = extractFilenameExtension(artifact.name);
  const mime = extractEffectiveMime(artifact.mimeType);
  if (!ext && !mime) return [];

  const matched = previewers.filter((item) => {
    const extHit = Boolean(ext) && item.extensions.some((candidate) => normalizeExtension(candidate) === ext);
    const mimeHit = Boolean(mime) && item.mime_types.some((candidate) => normalizeMime(candidate) === mime);
    return extHit || mimeHit;
  });

  matched.sort((a, b) => {
    if (a.order !== b.order) return a.order - b.order;
    const labelCmp = sortLabel(a.display_name).localeCompare(sortLabel(b.display_name));
    if (labelCmp !== 0) return labelCmp;
    const pkgCmp = a.package_id.localeCompare(b.package_id);
    if (pkgCmp !== 0) return pkgCmp;
    return a.handler_id.localeCompare(b.handler_id);
  });
  return matched;
}

export function formatPreviewerFormats(previewer: ArtifactPreviewerInfo): string {
  const exts = previewer.extensions
    .map((ext) => normalizeExtension(ext))
    .filter(Boolean)
    .map((ext) => `.${ext}`);
  if (exts.length > 0) return exts.join(', ');
  const mimes = previewer.mime_types.map((m) => normalizeMime(m)).filter(Boolean);
  return mimes.join(', ');
}

/**
 * Versioned identity key for preview state isolation.
 * Switching to another file with the same filename produces a distinct key so
 * stale preview state, refs, or errors are never reused.
 */
export function artifactPreviewIdentityKey(artifact: ArtifactPreviewTargetArtifact): string {
  return [
    artifact.id || '',
    artifact.name || '',
    artifact.downloadUrl || '',
    artifact.downloadToken || '',
    artifact.path || '',
    artifact.size !== undefined ? String(artifact.size) : '',
    artifact.timestamp !== undefined ? String(artifact.timestamp) : '',
  ].join('|');
}

export function normalizePreviewErrorCode(code?: string, status?: string): ArtifactPreviewErrorKind {
  const normalizedCode = (code || '').trim().toUpperCase();
  const normalizedStatus = (status || '').trim().toLowerCase();
  if (normalizedCode === 'PREVIEW_TIMEOUT' || normalizedStatus === 'timeout') return 'timeout';
  if (normalizedCode === 'PLUGIN_INACTIVE' || normalizedStatus === 'plugin_disabled') return 'plugin_disabled';
  if (normalizedCode === 'FILE_TOO_LARGE' || normalizedStatus === 'file_too_large') return 'file_too_large';
  if (normalizedCode === 'FILE_UNAVAILABLE' || normalizedStatus === 'file_unavailable') return 'file_unavailable';
  if (
    normalizedCode === 'PERMISSION_DENIED' ||
    normalizedCode === 'SESSION_MISMATCH' ||
    normalizedCode === 'REF_REVOKED' ||
    normalizedCode === 'REF_EXPIRED'
  ) {
    return 'permission_denied';
  }
  if (normalizedCode === 'DELIVERY_FAILED' || normalizedStatus === 'handler_error') return 'delivery_failed';
  return 'unknown';
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseLocalizedText(value: unknown, fallback: string): LocalizedText {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed || fallback;
  }
  if (isRecord(value)) {
    const out: { zh?: string; en?: string } = {};
    if (typeof value.zh === 'string' && value.zh.trim()) out.zh = value.zh.trim();
    if (typeof value.en === 'string' && value.en.trim()) out.en = value.en.trim();
    if (out.zh || out.en) return out;
  }
  return fallback;
}

function parsePreviewerInfo(raw: unknown): ArtifactPreviewerInfo | null {
  if (!isRecord(raw)) return null;
  const packageId = typeof raw.package_id === 'string' ? raw.package_id.trim() : '';
  const handlerId = typeof raw.handler_id === 'string' ? raw.handler_id.trim() : '';
  if (!packageId || !handlerId) return null;
  const extensions = Array.isArray(raw.extensions)
    ? raw.extensions.filter((x): x is string => typeof x === 'string').map(normalizeExtension).filter(Boolean)
    : [];
  const mimeTypes = Array.isArray(raw.mime_types)
    ? raw.mime_types.filter((x): x is string => typeof x === 'string').map(normalizeMime).filter(Boolean)
    : [];
  if (extensions.length === 0 && mimeTypes.length === 0) return null;
  const targetSlot =
    typeof raw.target_slot === 'string' && raw.target_slot.trim()
      ? raw.target_slot.trim()
      : DEFAULT_PREVIEWER_SLOT;
  const targetPanel =
    typeof raw.target_panel === 'string' && raw.target_panel.trim()
      ? raw.target_panel.trim()
      : handlerId;
  const order = typeof raw.order === 'number' && Number.isFinite(raw.order) ? Math.trunc(raw.order) : 0;
  const pluginSource =
    typeof raw.plugin_source === 'string' && raw.plugin_source.trim()
      ? raw.plugin_source.trim()
      : 'system-plugin';
  return {
    package_id: packageId,
    handler_id: handlerId,
    display_name: parseLocalizedText(raw.display_name, handlerId),
    extensions,
    mime_types: mimeTypes,
    target_slot: targetSlot,
    target_panel: targetPanel,
    order,
    plugin_name: parseLocalizedText(raw.plugin_name, packageId),
    plugin_source: pluginSource,
  };
}

export function parseArtifactPreviewCatalog(raw: unknown): ArtifactPreviewCatalog {
  if (!isRecord(raw)) {
    return { revision: '', previewers: [], errors: {} };
  }
  const revision = typeof raw.revision === 'string' ? raw.revision : '';
  const previewers = Array.isArray(raw.previewers)
    ? raw.previewers.map(parsePreviewerInfo).filter((item): item is ArtifactPreviewerInfo => item !== null)
    : [];
  const errors: Record<string, string> = {};
  if (isRecord(raw.errors)) {
    for (const [k, v] of Object.entries(raw.errors)) {
      if (typeof v === 'string') errors[k] = v;
    }
  }
  return { revision, previewers, errors };
}

export class ArtifactPreviewCatalogLoadError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message);
    this.name = 'ArtifactPreviewCatalogLoadError';
    if (options && 'cause' in options) {
      (this as { cause?: unknown }).cause = options.cause;
    }
  }
}

/**
 * Load the previewer catalog. A failed load throws instead of returning an empty
 * catalog, so callers can tell "loading failed" apart from "no previewers installed"
 * and never cache a transient failure as "format not supported".
 */
export async function fetchArtifactPreviewers(
  client: Pick<WebUIClientLike, 'request'>,
): Promise<ArtifactPreviewCatalog> {
  let response: unknown;
  try {
    response = await client.request<unknown>(WEBUI_DISPATCH_METHOD, {
      event: ARTIFACT_PREVIEWERS_LIST_EVENT,
    });
  } catch (err: unknown) {
    throw new ArtifactPreviewCatalogLoadError(
      err instanceof Error && err.message ? err.message : 'Failed to load artifact previewers',
      { cause: err },
    );
  }
  if (!isRecord(response) || !Array.isArray(response.previewers)) {
    throw new ArtifactPreviewCatalogLoadError('Invalid artifact previewer catalog response');
  }
  return parseArtifactPreviewCatalog(response);
}

export interface ArtifactPreviewersSnapshot {
  catalog: ArtifactPreviewCatalog;
  /** True when the latest catalog load failed; `catalog` keeps the last successful result. */
  loadFailed: boolean;
  /** True once at least one catalog load succeeded. */
  loaded: boolean;
}

export interface ArtifactPreviewersCatalogStore {
  getSnapshot(): ArtifactPreviewersSnapshot;
  subscribe(listener: (snapshot: ArtifactPreviewersSnapshot) => void): () => void;
  refresh(): Promise<ArtifactPreviewCatalog>;
}

/**
 * Shared previewer-catalog cache. A failed load marks `loadFailed` and keeps the
 * last successful catalog, so a transient failure is never cached as an empty
 * catalog ("format not supported"); the next refresh (retry) can recover.
 */
export function createArtifactPreviewersCatalogStore(
  load: () => Promise<ArtifactPreviewCatalog>,
): ArtifactPreviewersCatalogStore {
  let snapshot: ArtifactPreviewersSnapshot = {
    catalog: { revision: '', previewers: [], errors: {} },
    loadFailed: false,
    loaded: false,
  };
  let inFlight: Promise<ArtifactPreviewCatalog> | null = null;
  const listeners = new Set<(snapshot: ArtifactPreviewersSnapshot) => void>();
  const update = (next: ArtifactPreviewersSnapshot) => {
    snapshot = next;
    for (const listener of listeners) listener(snapshot);
  };
  return {
    getSnapshot: () => snapshot,
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    refresh() {
      if (inFlight) return inFlight;
      inFlight = load()
        .then((catalog) => {
          update({ catalog, loadFailed: false, loaded: true });
          return catalog;
        })
        .catch(() => {
          update({ ...snapshot, loadFailed: true });
          return snapshot.catalog;
        })
        .finally(() => {
          inFlight = null;
        });
      return inFlight;
    },
  };
}

export async function closeArtifactPreviewRef(options: {
  client: Pick<WebUIClientLike, 'request'>;
  sessionId: string;
  refId: string;
}): Promise<boolean> {
  const { client, sessionId, refId } = options;
  if (!sessionId.trim() || !refId.trim()) return false;
  try {
    const response = await client.request<unknown>(WEBUI_DISPATCH_METHOD, {
      event: ARTIFACT_PREVIEW_CLOSE_EVENT,
      session_id: sessionId,
      payload: { ref_id: refId },
    });
    return isRecord(response) && Boolean(response.revoked);
  } catch {
    return false;
  }
}

export async function openArtifactWithPreviewer(options: {
  client: Pick<WebUIClientLike, 'request'>;
  runtime?: WebUIRuntime | null;
  sessionId: string;
  artifact: ArtifactPreviewTargetArtifact;
  previewer: ArtifactPreviewerInfo;
  timeoutSeconds?: number;
  previousRefId?: string | null;
}): Promise<ArtifactPreviewOpenReceipt> {
  const { client, runtime, sessionId, artifact, previewer, timeoutSeconds, previousRefId } = options;
  if (!sessionId.trim()) {
    return {
      event: ARTIFACT_PREVIEW_OPEN_EVENT,
      accepted: false,
      status: 'error',
      code: 'SESSION_MISMATCH',
      message: 'No active session for artifact preview',
    };
  }
  if (previousRefId) {
    void closeArtifactPreviewRef({ client, sessionId, refId: previousRefId });
  }
  const slotId = previewer.target_slot || DEFAULT_PREVIEWER_SLOT;
  const instanceKey = previewer.target_panel || previewer.handler_id;
  try {
    const response = await client.request<unknown>(WEBUI_DISPATCH_METHOD, {
      event: ARTIFACT_PREVIEW_OPEN_EVENT,
      session_id: sessionId,
      target: {
        slot_id: slotId,
        package_id: previewer.package_id,
        instance_key: instanceKey,
      },
      payload: {
        handler_id: previewer.handler_id,
        artifact: {
          name: artifact.name,
          mime_type: artifact.mimeType || '',
          download_url: artifact.downloadUrl || '',
          download_token: artifact.downloadToken || '',
          path: artifact.path || '',
        },
        ...(timeoutSeconds !== undefined ? { timeout_seconds: timeoutSeconds } : {}),
      },
    });
    if (!isRecord(response) || typeof response.accepted !== 'boolean') {
      return {
        event: ARTIFACT_PREVIEW_OPEN_EVENT,
        accepted: false,
        status: 'error',
        code: 'DELIVERY_FAILED',
        message: 'Invalid artifact preview response',
      };
    }
    const receipt: ArtifactPreviewOpenReceipt = {
      event: typeof response.event === 'string' ? response.event : ARTIFACT_PREVIEW_OPEN_EVENT,
      accepted: response.accepted,
      status: typeof response.status === 'string' ? response.status : response.accepted ? 'accepted' : 'error',
      code: typeof response.code === 'string' ? response.code : undefined,
      message: typeof response.message === 'string' ? response.message : undefined,
      file_ref: isRecord(response.file_ref)
        ? (response.file_ref as unknown as ArtifactPreviewFileRefPayload)
        : undefined,
    };
    if (receipt.accepted && runtime !== undefined) {
      // The host returns false when the target panel is not mounted/registered yet
      // (or the runtime is missing). Do not report a silent success: release the
      // issued read-only ref and surface a retryable delivery failure.
      let panelOpened = false;
      try {
        panelOpened = runtime
          ? requestHostPanelOpen(runtime, {
              sessionId,
              slotId,
              packageId: previewer.package_id,
              instanceKey,
              panelId: `${previewer.package_id}|${instanceKey}`,
            })
          : false;
      } catch {
        panelOpened = false;
      }
      if (!panelOpened) {
        const refId = receipt.file_ref?.ref_id;
        if (refId) {
          await closeArtifactPreviewRef({ client, sessionId, refId });
        }
        return {
          event: ARTIFACT_PREVIEW_OPEN_EVENT,
          accepted: false,
          status: 'error',
          code: 'DELIVERY_FAILED',
          message: 'The preview panel is not ready to open',
        };
      }
    }
    return receipt;
  } catch (err: unknown) {
    return {
      event: ARTIFACT_PREVIEW_OPEN_EVENT,
      accepted: false,
      status: 'error',
      code: 'DELIVERY_FAILED',
      message: err instanceof Error ? err.message : 'Failed to open artifact previewer',
    };
  }
}
