import { gatewayFetch } from '../../services/gatewayFetch';
import { GatewayImage, GatewayVideo, GatewayFrame } from '../../features/webui/client/GatewayResources';
import { useEffect, useRef, useState } from 'react';
import { AlertCircle, ExternalLink, LoaderCircle, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { MarkdownRenderer } from '../MarkdownRenderer';
import { CodePreview } from './CodePreview';
import { DocxPreview } from './DocxPreview';
import { PresentationPreview } from './PresentationPreview';
import { SpreadsheetPreview } from './SpreadsheetPreview';
import {
  HTML_PREVIEW_SANDBOX,
  artifactBinaryPreviewUrl,
  artifactTextPreviewUrl,
  decodeTextBytes,
  formatArtifactPreviewText,
  previewKind,
  type PreviewKind,
} from './filePreviewModel';
import {
  HTML_PREVIEW_OPEN_LINK_MESSAGE,
  buildSandboxedHtmlPreviewDocument,
  createPreviewBridgeToken,
  resolveAllowedExternalLink,
} from './htmlPreviewBridge';

export type PreviewArtifact = {
  id: string;
  name: string;
  mimeType?: string;
  downloadUrl?: string;
  path?: string;
  size?: number;
};

type TextKind = Extract<PreviewKind, 'markdown' | 'text' | 'code' | 'json' | 'jsonl'>;

const HTML_PREVIEW_MAX_BYTES = 10 * 1024 * 1024;

function Notice({ children }: { children: string }) {
  return (
    <div className="flex min-h-[240px] items-center justify-center text-sm text-text-muted" data-testid="artifact-preview-notice">
      <div className="flex items-center gap-2 rounded-md border border-border bg-secondary px-3 py-2">
        <AlertCircle size={15} />
        {children}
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
  }, [artifact.downloadUrl, artifact.path]);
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

function isOpenLinkMessage(data: unknown, token: string): data is { href: string } {
  if (typeof data !== 'object' || data === null || Object.getPrototypeOf(data) !== Object.prototype) return false;
  const message = data as Record<string, unknown>;
  return message.type === HTML_PREVIEW_OPEN_LINK_MESSAGE && message.token === token && typeof message.href === 'string';
}

function HtmlPreview({ artifact, url }: { artifact: PreviewArtifact; url: string }) {
  const { t } = useTranslation();
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [state, setState] = useState<{ srcDoc: string; token: string; error: boolean; loading: boolean; oversize: boolean }>({
    srcDoc: '',
    token: '',
    error: false,
    loading: true,
    oversize: false,
  });
  const [blockedExternalUrl, setBlockedExternalUrl] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const bridgeToken = createPreviewBridgeToken();
    setState({ srcDoc: '', token: '', error: false, loading: true, oversize: false });
    setBlockedExternalUrl(null);
    void gatewayFetch(url, { cache: 'no-store', signal: controller.signal })
      .then(async response => {
        if (response.status === 413) throw new Error('file_too_large');
        if (!response.ok) throw new Error('read_failed');
        const bytes = await response.arrayBuffer();
        if (bytes.byteLength > HTML_PREVIEW_MAX_BYTES) throw new Error('file_too_large');
        return decodeTextBytes(bytes);
      })
      .then(html => {
        if (!controller.signal.aborted)
          setState({ srcDoc: buildSandboxedHtmlPreviewDocument(html, bridgeToken), token: bridgeToken, error: false, loading: false, oversize: false });
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted)
          setState({ srcDoc: '', token: '', error: true, loading: false, oversize: err instanceof Error && err.message === 'file_too_large' });
      });
    return () => controller.abort();
  }, [artifact.id, url]);
  useEffect(() => {
    const token = state.token;
    if (!token) return;
    const onMessage = (event: MessageEvent) => {
      const frame = iframeRef.current?.contentWindow;
      // The sandboxed srcdoc frame always posts from the opaque origin "null".
      if (!frame || event.source !== frame || event.origin !== 'null') return;
      if (!isOpenLinkMessage(event.data, token)) return;
      const safeHref = resolveAllowedExternalLink(event.data.href, window.location.origin);
      if (!safeHref) return;
      // The click in the frame also activates this page; with "noopener" a successful
      // open still returns null, so only a missing activation means the popup was blocked.
      const activated = (navigator.userActivation as UserActivation | undefined)?.isActive;
      const opened = window.open(safeHref, '_blank', 'noopener,noreferrer');
      setBlockedExternalUrl(opened || activated ? null : safeHref);
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [state.token]);
  if (state.loading)
    return (
      <div className="flex min-h-[240px] items-center justify-center gap-2 text-sm text-text-muted" data-testid="artifact-text-preview-status" data-variant="loading">
        <LoaderCircle className="animate-spin" size={16} />
        {t('common.loading')}
      </div>
    );
  if (state.error) return <Notice>{state.oversize ? t('artifacts.previewTooLarge') : t('artifacts.previewFailed')}</Notice>;
  return (
    <div className="flex h-full min-h-0 w-full flex-col">
      {blockedExternalUrl ? (
        <div
          className="flex shrink-0 items-center gap-2 border-b border-border bg-secondary px-3 py-2 text-xs text-text"
          role="status"
          data-testid="artifact-html-blocked-link-banner"
        >
          <AlertCircle size={14} className="shrink-0 text-text-muted" />
          <span className="shrink-0">{t('artifacts.externalLinkBlocked')}</span>
          <span className="min-w-0 flex-1 truncate text-text-muted" title={blockedExternalUrl}>
            {blockedExternalUrl}
          </span>
          <a
            href={blockedExternalUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex shrink-0 items-center gap-1 text-text-link hover:underline"
            data-testid="artifact-html-open-blocked-link"
            onClick={() => setBlockedExternalUrl(null)}
          >
            <ExternalLink size={13} />
            {t('artifacts.openExternalLink')}
          </a>
          <button
            type="button"
            className="inline-flex shrink-0 items-center text-text-muted hover:text-text"
            title={t('artifacts.dismissExternalLink')}
            aria-label={t('artifacts.dismissExternalLink')}
            data-testid="artifact-html-dismiss-blocked-link"
            onClick={() => setBlockedExternalUrl(null)}
          >
            <X size={14} />
          </button>
        </div>
      ) : null}
      <div className="min-h-0 flex-1">
        <iframe
          ref={iframeRef}
          title={artifact.name}
          srcDoc={state.srcDoc}
          sandbox={HTML_PREVIEW_SANDBOX}
          className="block h-full min-h-full w-full border-0 bg-transparent"
          data-testid="artifact-html-preview"
        />
      </div>
    </div>
  );
}

export function FilePreview({
  artifact,
  onPresentationStructureInvalidChange,
}: {
  artifact: PreviewArtifact;
  onPresentationStructureInvalidChange?: (artifactId: string, invalid: boolean) => void;
}) {
  const { t } = useTranslation();
  const kind = previewKind(artifact);
  const url = artifactBinaryPreviewUrl(artifact, window.location.origin);
  if (!url) return <Notice>{t('artifacts.previewMissingPath')}</Notice>;
  if (kind === 'unsupported') return <Notice>{t('artifacts.previewUnsupported')}</Notice>;

  switch (kind) {
    case 'markdown':
    case 'text':
    case 'code':
    case 'json':
    case 'jsonl':
      return <TextPreview artifact={artifact} kind={kind} />;
    case 'html':
      return <HtmlPreview artifact={artifact} url={url} />;
    case 'image':
      return (
        <div className="flex h-full min-h-0 w-full items-center justify-center overflow-hidden" data-testid="artifact-image-preview-frame">
          <GatewayImage src={url} alt={artifact.name} className="h-full w-full object-contain" data-testid="artifact-image-preview" />
        </div>
      );
    case 'video':
      return (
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
    case 'pdf':
      return <GatewayFrame title={artifact.name} src={url} className="block h-full min-h-full w-full border-0 bg-transparent" data-testid="artifact-pdf-preview" />;
    case 'docx':
      return <DocxPreview url={url} title={artifact.name} />;
    case 'spreadsheet':
      return <SpreadsheetPreview url={url} title={artifact.name} size={artifact.size} />;
    case 'presentation':
      return (
        <PresentationPreview
          artifactId={artifact.id}
          url={url}
          title={artifact.name}
          size={artifact.size}
          onStructureInvalidChange={onPresentationStructureInvalidChange}
        />
      );
  }
}
