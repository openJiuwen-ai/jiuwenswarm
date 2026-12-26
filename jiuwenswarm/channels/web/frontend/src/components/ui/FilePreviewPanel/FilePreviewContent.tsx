import { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDownToLine } from 'lucide-react';
import { MarkdownRenderer } from '../../MarkdownRenderer';
import { CodePreview } from '../../ArtifactsPanel/CodePreview';
import { inlineDownloadUrl } from '../../ArtifactsPanel/filePreviewModel';
import FileCopyIcon from '../../../assets/agent-management/file-copy.svg?react';
import { writeClipboard } from '../../../utils/writeClipboard';
import {
  downloadPreviewFile,
  formatJsonContent,
  getPreviewCopyText,
  getPreviewFileLabel,
  isJsonFilePath,
  isMarkdownFilePath,
  isPdfFilePath,
  isPreviewableImagePath,
  isPythonFilePath,
  splitMarkdownFrontMatter,
  type FilePreviewStatus,
} from './filePreviewShared';

export type FilePreviewContentFile = {
  path: string;
  /** 文本内容；null/undefined 表示二进制/图片等无法按文本渲染的文件 */
  content?: string | null;
  /** 二进制/图片下载地址（图片预览也用它作为 src） */
  downloadUrl?: string | null;
};

export type FilePreviewContentLabels = {
  selectPrompt: string;
  notPreviewable: string;
  loading: string;
  readError: string;
  copy: string;
  copied: string;
  copyFailed: string;
  download: string;
  downloadFailed: string;
  noPreview: string;
  binaryDownload: string;
};

export type FilePreviewContentProps = {
  selected: boolean;
  selectedPreviewable: boolean;
  file: FilePreviewContentFile | null;
  status: FilePreviewStatus;
  errorText?: string | null;
  labels: FilePreviewContentLabels;
  testId?: string;
  onLinkClick?: (href: string) => boolean | void;
};

/**
 * 共享预览内容区：头部（标题 + 复制/下载）+ 内容分发
 * （Markdown 含 front matter / Python 代码高亮 / JSON 美化 / 图片 / 纯文本 / 二进制提示）。
 * 文案经 labels 由调用方注入，组件自身不耦合 i18n。
 */
export function FilePreviewContent({
  selected,
  selectedPreviewable,
  file,
  status,
  errorText,
  labels,
  testId = 'file-preview-content',
  onLinkClick,
}: FilePreviewContentProps) {
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle');
  // Single-slot reset timer: a slow older timer must not clear a newer feedback early.
  const copyTimerRef = useRef<number | null>(null);
  const isMarkdown = file ? isMarkdownFilePath(file.path) : false;
  const isPython = file ? isPythonFilePath(file.path) : false;
  const isJson = file ? isJsonFilePath(file.path) : false;
  const isPdf = file ? isPdfFilePath(file.path) : false;
  const isImage = file ? isPreviewableImagePath(file.path) : false;
  const markdownParts = useMemo(() => splitMarkdownFrontMatter(file?.content || ''), [file]);
  const formattedContent = useMemo(
    () => (file && isJson ? formatJsonContent(file.content || '') : file?.content || ''),
    [file, isJson],
  );
  const binaryPreviewUrl = useMemo(
    () => (file?.downloadUrl
      ? inlineDownloadUrl(file.downloadUrl, typeof window === 'undefined' ? 'http://localhost' : window.location.origin)
      : null),
    [file?.downloadUrl],
  );

  const handleCopy = async () => {
    if (!file?.content) return;
    // Prefer writeClipboard so Electron still has an execCommand fallback after
    // a failed native save dialog (navigator.clipboard alone can stay denied).
    const ok = await writeClipboard(getPreviewCopyText(file.path, file.content));
    setCopyState(ok ? 'copied' : 'failed');
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => setCopyState('idle'), 1600);
  };

  useEffect(
    () => () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    },
    []
  );

  const handleDownload = async () => {
    if (!file) return;
    const ok = await downloadPreviewFile({
      filename: getPreviewFileLabel(file.path),
      content: file.content,
      downloadUrl: file.downloadUrl,
    });
    if (!ok) window.alert(labels.downloadFailed);
  };

  const stateTestId = `${testId}-state`;
  // loading 且调用方仍提供了可渲染内容（stale-while-revalidate）时继续展示旧内容，
  // 避免内容区塌缩成 loading 占位引起外层滚动跳动；无内容可展示时才回退 loading 占位
  const showStaleContentDuringLoading = status === 'loading' && file?.content != null;
  return (
    <div className="file-preview-content__main" data-testid={testId}>
      {!selected ? (
        <div className="file-preview-state" data-testid={stateTestId} data-variant="empty">
          {labels.selectPrompt}
        </div>
      ) : null}
      {selected && !file && !selectedPreviewable ? (
        <div className="file-preview-state" data-testid={stateTestId} data-variant="unsupported">
          <span>{labels.notPreviewable}</span>
          {status === 'success' && file?.downloadUrl ? (
            <button
              type="button"
              onClick={handleDownload}
              aria-label={labels.download}
              title={labels.download}
              data-testid={`${testId}-download-btn`}
              className="file-preview-state__download-btn"
            >
              <ArrowDownToLine size={16} strokeWidth={1.5} aria-hidden="true" />
              {labels.download}
            </button>
          ) : null}
        </div>
      ) : null}
      {selected && file ? (
        <>
          <header className="file-preview-content__header">
            <span className="file-preview-content__header-title" title={file.path} data-testid={`${testId}-title`}>
              {getPreviewFileLabel(file.path)}
            </span>
            <div className="file-preview-content__header-actions">
              {selectedPreviewable ? (
                <button
                  type="button"
                  onClick={handleCopy}
                  disabled={status !== 'success' || !file.content}
                  aria-label={labels.copy}
                  title={labels.copy}
                  data-testid={`${testId}-copy-btn`}
                >
                  <FileCopyIcon width={16} height={16} aria-hidden="true" />
                  {copyState === 'copied' ? labels.copied : copyState === 'failed' ? labels.copyFailed : null}
                </button>
              ) : null}
              <button
                type="button"
                onClick={handleDownload}
                disabled={status !== 'success' || (!file.content && !file.downloadUrl)}
                aria-label={labels.download}
                title={labels.download}
                data-testid={`${testId}-download-btn`}
              >
                <ArrowDownToLine size={16} strokeWidth={1.5} aria-hidden="true" />
              </button>
            </div>
          </header>
          <div className="file-preview-content__body" data-testid={`${testId}-body`}>
            {!selectedPreviewable && status !== 'error' && (status !== 'loading' || showStaleContentDuringLoading) ? (
              <div className="file-preview-state" data-testid={stateTestId} data-variant="unsupported">
                {labels.notPreviewable}
              </div>
            ) : null}
            {status === 'loading' && !showStaleContentDuringLoading ? (
              <div className="file-preview-state" data-testid={stateTestId} data-variant="loading">
                {labels.loading}
              </div>
            ) : null}
            {status === 'error' ? (
              <div
                className="file-preview-state file-preview-state--error"
                data-testid={stateTestId}
                data-variant="error"
              >
                {errorText || labels.readError}
              </div>
            ) : null}
            {selectedPreviewable &&
            (status === 'success' || showStaleContentDuringLoading) &&
            file.content != null &&
            isMarkdown ? (
              <article className="file-preview-markdown" data-testid={`${testId}-markdown`}>
                {markdownParts.frontMatter ? (
                  <pre className="file-preview-markdown__frontmatter" data-testid={`${testId}-markdown-frontmatter`}>
                    {markdownParts.frontMatter}
                  </pre>
                ) : null}
                <MarkdownRenderer
                  content={markdownParts.body || ' '}
                  className="prose prose-sm max-w-none file-preview-markdown__body"
                  onLinkClick={onLinkClick}
                />
              </article>
            ) : null}
            {selectedPreviewable &&
            (status === 'success' || showStaleContentDuringLoading) &&
            file.content != null &&
            isPython ? (
              <div className="file-preview-code-frame" data-testid={`${testId}-code`}>
                <CodePreview content={file.content} name={getPreviewFileLabel(file.path)} />
              </div>
            ) : null}
            {selectedPreviewable &&
            (status === 'success' || showStaleContentDuringLoading) &&
            file.content != null &&
            isJson ? (
              <pre className="file-preview-code" data-testid={`${testId}-code`}>
                {formattedContent || ' '}
              </pre>
            ) : null}
            {selectedPreviewable &&
            (status === 'success' || showStaleContentDuringLoading) &&
            file.content != null &&
            !isMarkdown &&
            !isPython &&
            !isJson ? (
              <pre className="file-preview-code" data-testid={`${testId}-code`}>
                {file.content || ' '}
              </pre>
            ) : null}
            {selectedPreviewable && status === 'success' && file.content == null && isImage && file.downloadUrl ? (
              <div className="file-preview-image" data-testid={`${testId}-image`}>
                <img src={file.downloadUrl} alt={getPreviewFileLabel(file.path)} />
              </div>
            ) : null}
            {selectedPreviewable && status === 'success' && file.content == null && isPdf && binaryPreviewUrl ? (
              <iframe
                title={getPreviewFileLabel(file.path)}
                src={binaryPreviewUrl}
                className="file-preview-pdf"
                data-testid={`${testId}-pdf`}
              />
            ) : null}
            {selectedPreviewable &&
            status === 'success' &&
            file.content == null &&
            !((isImage || isPdf) && file.downloadUrl) ? (
              <div
                className="file-preview-state"
                data-testid={stateTestId}
                data-variant={file.downloadUrl ? 'binary' : 'no-preview'}
              >
                {file.downloadUrl ? labels.binaryDownload : labels.noPreview}
              </div>
            ) : null}
          </div>
        </>
      ) : null}
    </div>
  );
}
