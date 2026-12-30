import { gatewayFetch } from '../../services/gatewayFetch';
import { GatewayImage, GatewayVideo, GatewayFrame } from '../../features/webui/client/GatewayResources';
import { useEffect, useState } from 'react';
import { AlertCircle, Download, ExternalLink, LoaderCircle, RotateCcw, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { MarkdownRenderer } from '../MarkdownRenderer';
import { CodePreview } from './CodePreview';
import { DocxPreview } from './DocxPreview';
import { PresentationPreview } from './PresentationPreview';
import { SpreadsheetPreview } from './SpreadsheetPreview';
import {
  formatPreviewerFormats,
  normalizePreviewErrorCode,
  resolveLocalizedText,
  type ArtifactPreviewerInfo,
} from './artifactPreviewers';
import {
  HTML_PREVIEW_SANDBOX,
  artifactBinaryPreviewUrl,
  artifactTextPreviewUrl,
  decodeTextBytes,
  formatArtifactPreviewText,
  previewKind,
  type PreviewKind,
} from './filePreviewModel';

export type PreviewArtifact = {
  id: string;
  name: string;
  mimeType?: string;
  downloadUrl?: string;
  downloadToken?: string;
  path?: string;
  size?: number;
  timestamp?: number;
};

export interface ArtifactPreviewLaunchError {
  previewer: ArtifactPreviewerInfo;
  code?: string;
  status?: string;
  message?: string;
}

type TextKind = Extract<PreviewKind, 'markdown' | 'text' | 'code' | 'json' | 'jsonl'>;

function Notice({ children, action }: { children: string; action?: React.ReactNode }) {
  return (
    <div className="flex min-h-[240px] flex-col items-center justify-center gap-3 px-4 text-sm text-text-muted" data-testid="artifact-preview-notice">
      <div className="flex items-center gap-2 rounded-md border border-border bg-secondary px-3 py-2">
        <AlertCircle size={15} className="shrink-0" />
        <span>{children}</span>
      </div>
      {action}
    </div>
  );
}

function resolveLaunchErrorReason(
  error: ArtifactPreviewLaunchError,
  t: (key: string, opts?: Record<string, unknown>) => string,
  language: string,
): string {
  const name = resolveLocalizedText(error.previewer.display_name, language, error.previewer.handler_id);
  const kind = normalizePreviewErrorCode(error.code, error.status);
  switch (kind) {
    case 'timeout':
      return t('artifacts.pluginPreviewTimeout', { name });
    case 'plugin_disabled':
      return t('artifacts.pluginPreviewDisabled', { name });
    case 'file_too_large':
      return t('artifacts.pluginPreviewTooLarge', { name });
    case 'file_unavailable':
      return t('artifacts.pluginPreviewUnavailable', { name });
    case 'permission_denied':
      return t('artifacts.pluginPreviewPermissionDenied', { name });
    case 'delivery_failed':
      return t('artifacts.pluginPreviewFailed', { name });
    default:
      return error.message?.trim() || t('artifacts.pluginPreviewFailed', { name });
  }
}

function formatPluginSource(
  source: string,
  t: (key: string) => string,
): string {
  const normalized = (source || '').trim().toLowerCase();
  if (!normalized || normalized === 'system-plugin') return t('artifacts.pluginSourceSystem');
  if (normalized === 'marketplace') return t('artifacts.pluginSourceMarketplace');
  if (normalized === 'local') return t('artifacts.pluginSourceLocal');
  return source;
}

function DownloadFallbackButton({ onDownload, label }: { onDownload?: () => void; label: string }) {
  if (!onDownload) return null;
  return (
    <button
      type="button"
      className="inline-flex items-center gap-1.5 rounded-md border border-border bg-secondary px-3 py-1.5 text-xs font-medium text-text hover:bg-[var(--color-tool-tab-active-bg)]"
      data-testid="artifact-preview-download"
      onClick={onDownload}
    >
      <Download size={14} />
      {label}
    </button>
  );
}

function PluginPreviewerChooser({
  artifact,
  matchedPreviewers,
  launchingHandlerId,
  launchError,
  previewersLoadFailed = false,
  onOpenWithPreviewer,
  onRetryPreviewer,
  onRetryLoadPreviewers,
  onDownload,
}: {
  artifact: PreviewArtifact;
  matchedPreviewers: readonly ArtifactPreviewerInfo[];
  launchingHandlerId?: string | null;
  launchError?: ArtifactPreviewLaunchError | null;
  previewersLoadFailed?: boolean;
  onOpenWithPreviewer?: (previewer: ArtifactPreviewerInfo) => void;
  onRetryPreviewer?: () => void;
  onRetryLoadPreviewers?: () => void;
  onDownload?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language || 'en';

  if (launchError) {
    const reason = resolveLaunchErrorReason(launchError, t, lang);
    return (
      <div
        className="flex h-full min-h-[240px] flex-col items-center justify-center px-6"
        data-testid="artifact-plugin-preview-error"
      >
        <div className="w-full max-w-md rounded-lg border border-border bg-secondary p-4 text-sm text-text">
          <div className="flex items-start gap-2 text-text-strong">
            <AlertCircle size={16} className="mt-0.5 shrink-0 text-amber-500" />
            <div className="min-w-0 flex-1">
              <div className="font-medium">{t('artifacts.pluginPreviewErrorTitle')}</div>
              <p className="mt-1 text-xs text-text-muted" data-testid="artifact-plugin-preview-error-reason">
                {reason}
              </p>
            </div>
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            {onRetryPreviewer && (
              <button
                type="button"
                className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
                data-testid="artifact-plugin-preview-retry"
                disabled={Boolean(launchingHandlerId)}
                onClick={onRetryPreviewer}
              >
                <RotateCcw size={13} />
                {t('artifacts.pluginPreviewRetry')}
              </button>
            )}
            <DownloadFallbackButton onDownload={onDownload} label={t('artifacts.download')} />
          </div>
          {matchedPreviewers.length > 1 && onOpenWithPreviewer && (
            <div className="mt-4 border-t border-border pt-3">
              <div className="mb-2 text-xs text-text-muted">{t('artifacts.pluginPreviewOtherOptions')}</div>
              <div className="space-y-1.5">
                {matchedPreviewers.map((previewer) => {
                  const key = `${previewer.package_id}:${previewer.handler_id}`;
                  const displayName = resolveLocalizedText(previewer.display_name, lang, previewer.handler_id);
                  const isLaunching = launchingHandlerId === key;
                  return (
                    <button
                      key={key}
                      type="button"
                      className="flex w-full items-center justify-between rounded-md border border-border px-2.5 py-1.5 text-left text-xs hover:bg-[var(--color-tool-tab-active-bg)] disabled:opacity-50"
                      data-testid="artifact-plugin-preview-option"
                      disabled={Boolean(launchingHandlerId)}
                      onClick={() => onOpenWithPreviewer(previewer)}
                    >
                      <span className="truncate font-medium text-text">{displayName}</span>
                      <span className="ml-2 shrink-0 text-text-muted">
                        {isLaunching ? t('artifacts.pluginPreviewOpening') : formatPreviewerFormats(previewer)}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </div>
    );
  }

  if (matchedPreviewers.length === 0) {
    // A failed catalog load is not "no previewer supports this format": show the
    // load error with a retry action instead of the unsupported-format notice.
    if (previewersLoadFailed) {
      return (
        <div
          className="flex h-full min-h-[240px] flex-col items-center justify-center px-6"
          data-testid="artifact-previewers-load-error"
        >
          <div className="w-full max-w-md rounded-lg border border-border bg-secondary p-4 text-sm text-text">
            <div className="flex items-start gap-2 text-text-strong">
              <AlertCircle size={16} className="mt-0.5 shrink-0 text-amber-500" />
              <p className="min-w-0 flex-1 text-xs text-text-muted">{t('artifacts.pluginPreviewCatalogLoadFailed')}</p>
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-2">
              {onRetryLoadPreviewers && (
                <button
                  type="button"
                  className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-white hover:opacity-90"
                  data-testid="artifact-previewers-load-retry"
                  onClick={onRetryLoadPreviewers}
                >
                  <RotateCcw size={13} />
                  {t('artifacts.pluginPreviewRetry')}
                </button>
              )}
              <DownloadFallbackButton onDownload={onDownload} label={t('artifacts.download')} />
            </div>
          </div>
        </div>
      );
    }
    return (
      <Notice action={<DownloadFallbackButton onDownload={onDownload} label={t('artifacts.download')} />}>
        {t('artifacts.previewUnsupported')}
      </Notice>
    );
  }

  if (matchedPreviewers.length === 1) {
    const previewer = matchedPreviewers[0];
    const key = `${previewer.package_id}:${previewer.handler_id}`;
    const displayName = resolveLocalizedText(previewer.display_name, lang, previewer.handler_id);
    const pluginName = resolveLocalizedText(previewer.plugin_name, lang, previewer.package_id);
    const sourceLabel = formatPluginSource(previewer.plugin_source, t);
    const formats = formatPreviewerFormats(previewer);
    const isLaunching = launchingHandlerId === key;

    return (
      <div
        className="flex h-full min-h-[240px] flex-col items-center justify-center px-6"
        data-testid="artifact-plugin-preview-prompt"
      >
        <div className="w-full max-w-md rounded-lg border border-border bg-secondary p-4 text-sm text-text">
          <div className="font-medium text-text-strong">
            {t('artifacts.pluginPreviewSingleTitle', { name: displayName })}
          </div>
          <p className="mt-1 text-xs text-text-muted">
            {t('artifacts.pluginPreviewSingleDesc', { file: artifact.name, name: displayName })}
          </p>
          <div className="mt-2.5 flex flex-wrap gap-x-3 gap-y-1 text-xs text-text-muted">
            <span>{t('artifacts.pluginPreviewPluginLabel', { plugin: pluginName })}</span>
            <span>{t('artifacts.pluginPreviewSourceLabel', { source: sourceLabel })}</span>
            {formats && <span>{t('artifacts.pluginPreviewFormatsLabel', { formats })}</span>}
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            {onOpenWithPreviewer && (
              <button
                type="button"
                className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
                data-testid="artifact-plugin-preview-open"
                disabled={Boolean(launchingHandlerId)}
                onClick={() => onOpenWithPreviewer(previewer)}
              >
                {isLaunching ? <LoaderCircle size={13} className="animate-spin" /> : <ExternalLink size={13} />}
                {isLaunching
                  ? t('artifacts.pluginPreviewOpening')
                  : t('artifacts.pluginPreviewOpenWith', { name: displayName })}
              </button>
            )}
            <DownloadFallbackButton onDownload={onDownload} label={t('artifacts.download')} />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      className="flex h-full min-h-[240px] flex-col items-center justify-center overflow-auto px-6 py-4"
      data-testid="artifact-plugin-preview-picker"
    >
      <div className="w-full max-w-lg rounded-lg border border-border bg-secondary p-4 text-sm text-text">
        <div className="font-medium text-text-strong">{t('artifacts.pluginPreviewMultiTitle')}</div>
        <p className="mt-1 text-xs text-text-muted">
          {t('artifacts.pluginPreviewMultiDesc', { file: artifact.name })}
        </p>
        <div className="mt-3 space-y-2">
          {matchedPreviewers.map((previewer) => {
            const key = `${previewer.package_id}:${previewer.handler_id}`;
            const displayName = resolveLocalizedText(previewer.display_name, lang, previewer.handler_id);
            const pluginName = resolveLocalizedText(previewer.plugin_name, lang, previewer.package_id);
            const sourceLabel = formatPluginSource(previewer.plugin_source, t);
            const formats = formatPreviewerFormats(previewer);
            const isLaunching = launchingHandlerId === key;

            return (
              <div
                key={key}
                className="flex items-center justify-between gap-3 rounded-md border border-border bg-primary-bg px-3 py-2.5"
                data-testid="artifact-plugin-preview-option"
                data-handler-id={previewer.handler_id}
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate text-xs font-medium text-text-strong">{displayName}</div>
                  <div className="mt-0.5 flex flex-wrap gap-x-2.5 gap-y-0.5 text-[11px] text-text-muted">
                    <span>{t('artifacts.pluginPreviewPluginLabel', { plugin: pluginName })}</span>
                    <span>{t('artifacts.pluginPreviewSourceLabel', { source: sourceLabel })}</span>
                    {formats && <span>{t('artifacts.pluginPreviewFormatsLabel', { formats })}</span>}
                  </div>
                </div>
                {onOpenWithPreviewer && (
                  <button
                    type="button"
                    className="inline-flex shrink-0 items-center gap-1 rounded-md bg-primary px-2.5 py-1 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
                    data-testid="artifact-plugin-preview-option-open"
                    disabled={Boolean(launchingHandlerId)}
                    onClick={() => onOpenWithPreviewer(previewer)}
                  >
                    {isLaunching ? <LoaderCircle size={12} className="animate-spin" /> : <ExternalLink size={12} />}
                    {isLaunching ? t('artifacts.pluginPreviewOpening') : t('artifacts.pluginPreviewOpen')}
                  </button>
                )}
              </div>
            );
          })}
        </div>
        <div className="mt-3 flex justify-end">
          <DownloadFallbackButton onDownload={onDownload} label={t('artifacts.download')} />
        </div>
      </div>
    </div>
  );
}

function TextPreview({ artifact, kind }: { artifact: PreviewArtifact; kind: TextKind }) {
  const { t } = useTranslation();
  const [state, setState] = useState<{ content: string; error: boolean; loading: boolean; oversize: boolean }>({ content: '', error: false, loading: true, oversize: false });
  useEffect(() => {
    const url = artifactTextPreviewUrl(artifact, window.location.origin);
    if (!url) {
      setState({ content: '', error: true, loading: false, oversize: false });
      return;
    }
    let cancelled = false;
    setState({ content: '', error: false, loading: true, oversize: false });
    void gatewayFetch(url, { cache: 'no-store' })
      .then(async response => {
        const contentType = (response.headers.get('content-type') ?? '').toLowerCase();
        if (response.status === 413) throw new Error('file_too_large');
        if (!response.ok || contentType.includes('text/html')) throw new Error('read_failed');
        return decodeTextBytes(await response.arrayBuffer());
      })
      .then(content => {
        if (!cancelled) setState({ content, error: false, loading: false, oversize: false });
      })
      .catch((err: unknown) => {
        if (!cancelled) setState({ content: '', error: true, loading: false, oversize: err instanceof Error && err.message === 'file_too_large' });
      });
    return () => {
      cancelled = true;
    };
  }, [artifact.id, artifact.downloadUrl, artifact.downloadToken, artifact.path, artifact.size, artifact.timestamp]);
  if (state.loading)
    return (
      <div className="flex min-h-[240px] items-center justify-center gap-2 text-sm text-text-muted" data-testid="artifact-text-preview-status" data-variant="loading">
        <LoaderCircle className="animate-spin" size={16} />
        {t('common.loading')}
      </div>
    );
  if (state.error) return <Notice>{state.oversize ? t('artifacts.previewTooLarge') : t('artifacts.previewFailed')}</Notice>;
  if (kind === 'markdown')
    return <MarkdownRenderer content={state.content} className="chat-text chat-markdown h-full max-w-none overflow-auto" testId="artifact-markdown-preview" />;
  if (kind === 'code') return <CodePreview content={state.content} name={artifact.name} mimeType={artifact.mimeType} />;
  if (kind === 'json' || kind === 'jsonl') {
    const pretty = formatArtifactPreviewText(kind, state.content);
    if (pretty === null) return <Notice>{t('artifacts.invalidJson')}</Notice>;
    return (
      <pre className="m-0 h-full w-full max-w-full overflow-auto bg-transparent text-xs text-text" data-testid="artifact-json-preview">
        {pretty}
      </pre>
    );
  }
  return (
    <pre className="m-0 h-full w-full max-w-full overflow-auto bg-transparent text-xs text-text" data-testid="artifact-text-preview">
      {state.content}
    </pre>
  );
}

export function FilePreview({
  artifact,
  onPresentationStructureInvalidChange,
  matchedPreviewers = [],
  launchingHandlerId = null,
  launchError = null,
  previewersLoadFailed = false,
  onOpenWithPreviewer,
  onRetryPreviewer,
  onRetryLoadPreviewers,
  onDismissLaunchError,
  onDownload,
}: {
  artifact: PreviewArtifact;
  onPresentationStructureInvalidChange?: (artifactId: string, invalid: boolean) => void;
  matchedPreviewers?: readonly ArtifactPreviewerInfo[];
  launchingHandlerId?: string | null;
  launchError?: ArtifactPreviewLaunchError | null;
  previewersLoadFailed?: boolean;
  onOpenWithPreviewer?: (previewer: ArtifactPreviewerInfo) => void;
  onRetryPreviewer?: () => void;
  onRetryLoadPreviewers?: () => void;
  onDismissLaunchError?: () => void;
  onDownload?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const kind = previewKind(artifact);
  const url = artifactBinaryPreviewUrl(artifact, window.location.origin);
  if (!url) return <Notice>{t('artifacts.previewMissingPath')}</Notice>;
  if (kind === 'unsupported') {
    return (
      <PluginPreviewerChooser
        artifact={artifact}
        matchedPreviewers={matchedPreviewers}
        launchingHandlerId={launchingHandlerId}
        launchError={launchError}
        previewersLoadFailed={previewersLoadFailed}
        onOpenWithPreviewer={onOpenWithPreviewer}
        onRetryPreviewer={onRetryPreviewer}
        onRetryLoadPreviewers={onRetryLoadPreviewers}
        onDownload={onDownload}
      />
    );
  }

  let nativeContent: React.ReactNode;
  switch (kind) {
    case 'markdown':
    case 'text':
    case 'code':
    case 'json':
    case 'jsonl':
      nativeContent = <TextPreview artifact={artifact} kind={kind} />;
      break;
    case 'html':
      nativeContent = (
        <GatewayFrame
          title={artifact.name}
          src={url}
          sandbox={HTML_PREVIEW_SANDBOX}
          className="block h-full min-h-full w-full border-0 bg-transparent"
          data-testid="artifact-html-preview"
        />
      );
      break;
    case 'image':
      nativeContent = (
        <div className="flex h-full min-h-0 w-full items-center justify-center overflow-hidden" data-testid="artifact-image-preview-frame">
          <GatewayImage src={url} alt={artifact.name} className="h-full w-full object-contain" data-testid="artifact-image-preview" />
        </div>
      );
      break;
    case 'video':
      nativeContent = (
        <div className="flex h-full min-h-0 w-full items-center justify-center overflow-hidden" data-testid="artifact-video-preview-frame">
          <GatewayVideo
            src={url}
            controls
            preload="metadata"
            className="block h-full min-h-0 w-full object-contain"
            data-testid="artifact-video-preview"
          />
        </div>
      );
      break;
    case 'pdf':
      nativeContent = <GatewayFrame title={artifact.name} src={url} className="block h-full min-h-full w-full border-0 bg-transparent" data-testid="artifact-pdf-preview" />;
      break;
    case 'docx':
      nativeContent = <DocxPreview url={url} title={artifact.name} />;
      break;
    case 'spreadsheet':
      nativeContent = <SpreadsheetPreview url={url} title={artifact.name} size={artifact.size} />;
      break;
    case 'presentation':
      nativeContent = (
        <PresentationPreview
          artifactId={artifact.id}
          url={url}
          title={artifact.name}
          size={artifact.size}
          onStructureInvalidChange={onPresentationStructureInvalidChange}
        />
      );
      break;
  }

  if (!launchError) {
    if (previewersLoadFailed && matchedPreviewers.length === 0) {
      return (
        <div className="flex h-full min-h-0 flex-col gap-2">
          <div
            className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-secondary px-3 py-2 text-xs text-text"
            data-testid="artifact-previewers-load-error-banner"
          >
            <div className="flex min-w-0 items-center gap-2">
              <AlertCircle size={14} className="shrink-0 text-amber-500" />
              <span className="min-w-0">{t('artifacts.pluginPreviewCatalogLoadFailed')}</span>
            </div>
            {onRetryLoadPreviewers && (
              <button
                type="button"
                className="inline-flex items-center gap-1 rounded border border-border px-2 py-0.5 text-xs hover:bg-[var(--color-tool-tab-active-bg)]"
                data-testid="artifact-previewers-load-retry"
                onClick={onRetryLoadPreviewers}
              >
                <RotateCcw size={12} />
                {t('artifacts.pluginPreviewRetry')}
              </button>
            )}
          </div>
          <div className="min-h-0 flex-1 overflow-hidden">{nativeContent}</div>
        </div>
      );
    }
    return <>{nativeContent}</>;
  }

  const lang = i18n.language || 'en';
  const reason = resolveLaunchErrorReason(launchError, t, lang);
  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      <div
        className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-secondary px-3 py-2 text-xs text-text"
        data-testid="artifact-plugin-preview-error-banner"
      >
        <div className="flex min-w-0 items-center gap-2">
          <AlertCircle size={14} className="shrink-0 text-amber-500" />
          <span className="truncate">{reason}</span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {onRetryPreviewer && (
            <button
              type="button"
              className="inline-flex items-center gap-1 rounded border border-border px-2 py-0.5 text-xs hover:bg-[var(--color-tool-tab-active-bg)]"
              data-testid="artifact-plugin-preview-retry"
              onClick={onRetryPreviewer}
            >
              <RotateCcw size={12} />
              {t('artifacts.pluginPreviewRetry')}
            </button>
          )}
          {onDownload && (
            <button
              type="button"
              className="inline-flex items-center gap-1 rounded border border-border px-2 py-0.5 text-xs hover:bg-[var(--color-tool-tab-active-bg)]"
              data-testid="artifact-preview-download"
              onClick={onDownload}
            >
              <Download size={12} />
              {t('artifacts.download')}
            </button>
          )}
          {onDismissLaunchError && (
            <button
              type="button"
              className="inline-flex h-5 w-5 items-center justify-center rounded hover:bg-[var(--color-tool-tab-active-bg)]"
              aria-label={t('common.close')}
              onClick={onDismissLaunchError}
            >
              <X size={12} />
            </button>
          )}
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-hidden">{nativeContent}</div>
    </div>
  );
}
