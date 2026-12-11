import { fetchSessionFile } from '../../services/sessionFile';
import { GatewayImage, GatewayVideo, GatewayFrame } from '../../features/webui/client/GatewayResources';
import { useEffect, useState } from 'react';
import { AlertCircle, LoaderCircle } from 'lucide-react';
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

export type PreviewArtifact = {
  id: string;
  name: string;
  mimeType?: string;
  downloadUrl?: string;
  path?: string;
  size?: number;
};

type TextKind = Extract<PreviewKind, 'markdown' | 'text' | 'code' | 'json' | 'jsonl'>;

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

function TextPreview({ artifact, kind, sessionKey }: { artifact: PreviewArtifact; kind: TextKind; sessionKey?: string | null }) {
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
    const controller = new AbortController();
    void fetchSessionFile(sessionKey, url, { cache: 'no-store', signal: controller.signal })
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
      controller.abort();
    };
  }, [artifact.downloadUrl, artifact.path, sessionKey]);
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
  sessionKey,
  onPresentationStructureInvalidChange,
}: {
  artifact: PreviewArtifact;
  sessionKey?: string | null;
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
      return <TextPreview artifact={artifact} kind={kind} sessionKey={sessionKey} />;
    case 'html':
      return (
        <GatewayFrame
          sessionKey={sessionKey}
          title={artifact.name}
          src={url}
          sandbox={HTML_PREVIEW_SANDBOX}
          className="block h-full min-h-full w-full border-0 bg-transparent"
          data-testid="artifact-html-preview"
        />
      );
    case 'image':
      return (
        <div className="flex h-full min-h-0 w-full items-center justify-center overflow-hidden" data-testid="artifact-image-preview-frame">
          <GatewayImage sessionKey={sessionKey} src={url} alt={artifact.name} className="h-full w-full object-contain" data-testid="artifact-image-preview" />
        </div>
      );
    case 'video':
      return (
        <div className="flex h-full min-h-0 w-full items-center justify-center overflow-hidden" data-testid="artifact-video-preview-frame">
          <GatewayVideo
            sessionKey={sessionKey}
            src={url}
            controls
            preload="metadata"
            className="block h-full min-h-0 w-full object-contain"
            data-testid="artifact-video-preview"
          />
        </div>
      );
    case 'pdf':
      return <GatewayFrame sessionKey={sessionKey} title={artifact.name} src={url} className="block h-full min-h-full w-full border-0 bg-transparent" data-testid="artifact-pdf-preview" />;
    case 'docx':
      return <DocxPreview sessionKey={sessionKey} url={url} title={artifact.name} />;
    case 'spreadsheet':
      return <SpreadsheetPreview sessionKey={sessionKey} url={url} title={artifact.name} size={artifact.size} />;
    case 'presentation':
      return (
        <PresentationPreview
          sessionKey={sessionKey}
          artifactId={artifact.id}
          url={url}
          title={artifact.name}
          size={artifact.size}
          onStructureInvalidChange={onPresentationStructureInvalidChange}
        />
      );
  }
}
