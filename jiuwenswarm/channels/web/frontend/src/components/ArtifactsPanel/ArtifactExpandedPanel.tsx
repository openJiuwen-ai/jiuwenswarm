import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, ExternalLink, LoaderCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useSessionArtifacts } from '.';
import { ArtifactList } from '.';
import { useChatStore } from '../../stores';
import { webClient } from '../../services/webClient';
import { useOptionalWebUIAppContext } from '../../features/webui/react/WebUIProvider';
import { FilePreview, type ArtifactPreviewLaunchError } from './FilePreview';
import { resolvePreviewableArtifact } from './artifactPreviewRegistry';
import {
  artifactPreviewIdentityKey,
  closeArtifactPreviewRef,
  formatPreviewerFormats,
  matchArtifactPreviewers,
  openArtifactWithPreviewer,
  resolveLocalizedText,
  type ArtifactPreviewerInfo,
} from './artifactPreviewers';
import { downloadArtifact } from './downloadArtifact';
import { previewKind } from './filePreviewModel';
import { useArtifactPreviewers } from './useArtifactPreviewers';
import BackIcon from '../../assets/work-mode/back.svg?react';
import ArrowLeftIcon from '../../assets/work-mode/arrow-left.svg?react';
import ArrowRightIcon from '../../assets/work-mode/arrow-right.svg?react';

export function ArtifactExpandedPanel({
  selectedArtifactId,
  onSelectArtifact,
}: {
  selectedArtifactId?: string;
  onSelectArtifact: (artifactId: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language || 'en';
  const activeSessionId = useChatStore((s) => s.activeSessionId) ?? '';
  const webuiContext = useOptionalWebUIAppContext();
  const { previewers, loadFailed: previewersLoadFailed, refresh: refreshPreviewers } = useArtifactPreviewers();
  const artifacts = useSessionArtifacts();
  // 素材（session assets）不一定在消息产物里：只有走过 send_file_to_user 的才会进
  // buildArtifacts。点素材时先把它登记进 registry，这里查不到列表就回退查 registry，
  // 素材于是也能像产物一样打开预览。prev/next 只在命中列表时可用，避免跳到不相关的产物。
  const listedArtifact = artifacts.find(a => a.id === selectedArtifactId) ?? null;
  const selectedArtifact = listedArtifact ?? resolvePreviewableArtifact(selectedArtifactId);
  const selectedIndex = listedArtifact ? artifacts.findIndex(a => a.id === listedArtifact.id) : -1;
  const hasPrev = selectedIndex > 0;
  const hasNext = Boolean(listedArtifact) && selectedIndex < artifacts.length - 1;
  const [, setInvalidPresentationIds] = useState<Set<string>>(() => new Set());
  const [openWithMenuOpen, setOpenWithMenuOpen] = useState(false);
  const [launchingHandlerId, setLaunchingHandlerId] = useState<string | null>(null);
  const [launchError, setLaunchError] = useState<ArtifactPreviewLaunchError | null>(null);
  const activeRefRef = useRef<{ sessionId: string; refId: string } | null>(null);
  const menuContainerRef = useRef<HTMLDivElement | null>(null);
  const launchSeqRef = useRef(0);

  const identityKey = selectedArtifact ? artifactPreviewIdentityKey(selectedArtifact) : '';
  const nativeKind = selectedArtifact ? previewKind(selectedArtifact) : 'unsupported';
  const matchedPreviewers = useMemo(
    () => (selectedArtifact ? matchArtifactPreviewers(previewers, selectedArtifact) : []),
    [previewers, selectedArtifact],
  );

  const revokePreviousRef = useCallback(() => {
    const active = activeRefRef.current;
    if (!active) return;
    activeRefRef.current = null;
    void closeArtifactPreviewRef({
      client: webClient,
      sessionId: active.sessionId,
      refId: active.refId,
    });
  }, []);

  // Reset per-artifact launch state and revoke stale refs when switching files (even same-named ones).
  useEffect(() => {
    launchSeqRef.current += 1;
    setOpenWithMenuOpen(false);
    setLaunchingHandlerId(null);
    setLaunchError(null);
    revokePreviousRef();
  }, [identityKey, revokePreviousRef]);

  useEffect(() => {
    if (!openWithMenuOpen) return;
    const handleOutside = (event: MouseEvent) => {
      if (menuContainerRef.current && !menuContainerRef.current.contains(event.target as Node)) {
        setOpenWithMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, [openWithMenuOpen]);

  const handlePresentationStructureInvalidChange = useCallback((artifactId: string, invalid: boolean) => {
    setInvalidPresentationIds(current => {
      if (current.has(artifactId) === invalid) return current;
      const next = new Set(current);
      if (invalid) next.add(artifactId);
      else next.delete(artifactId);
      return next;
    });
  }, []);

  const handleDownloadSelected = useCallback(() => {
    if (!selectedArtifact) return;
    void downloadArtifact(selectedArtifact, (name) => {
      window.alert(t('artifacts.downloadFailed', { name }));
    });
  }, [selectedArtifact, t]);

  const handleOpenWithPreviewer = useCallback(
    async (previewer: ArtifactPreviewerInfo) => {
      if (!selectedArtifact) return;
      const seq = ++launchSeqRef.current;
      const handlerKey = `${previewer.package_id}:${previewer.handler_id}`;
      setOpenWithMenuOpen(false);
      setLaunchingHandlerId(handlerKey);
      setLaunchError(null);

      const previousRefId =
        activeRefRef.current && activeRefRef.current.sessionId === activeSessionId
          ? activeRefRef.current.refId
          : null;
      activeRefRef.current = null;

      const receipt = await openArtifactWithPreviewer({
        client: webClient,
        runtime: webuiContext?.runtime ?? null,
        sessionId: activeSessionId,
        artifact: selectedArtifact,
        previewer,
        previousRefId,
      });

      if (launchSeqRef.current !== seq) {
        if (receipt.accepted && receipt.file_ref?.ref_id && activeSessionId) {
          void closeArtifactPreviewRef({
            client: webClient,
            sessionId: activeSessionId,
            refId: receipt.file_ref.ref_id,
          });
        }
        return;
      }

      setLaunchingHandlerId(null);
      if (!receipt.accepted) {
        setLaunchError({
          previewer,
          code: receipt.code,
          status: receipt.status,
          message: receipt.message,
        });
        return;
      }
      if (receipt.file_ref?.ref_id && activeSessionId) {
        activeRefRef.current = { sessionId: activeSessionId, refId: receipt.file_ref.ref_id };
      }
    },
    [activeSessionId, selectedArtifact, webuiContext?.runtime],
  );

  const handleRetryPreviewer = useCallback(() => {
    if (!launchError) return;
    void handleOpenWithPreviewer(launchError.previewer);
  }, [handleOpenWithPreviewer, launchError]);

  const handleBack = useCallback(() => {
    revokePreviousRef();
    onSelectArtifact('');
  }, [onSelectArtifact, revokePreviousRef]);

  if (selectedArtifact) {
    const showOpenWithMenu = nativeKind !== 'unsupported' && matchedPreviewers.length > 0;

    return (
      <div data-variant="artifacts-preview" className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <div
          className="flex h-[46px] w-full shrink-0 items-center gap-3 border-b border-border pl-6 pr-3"
          data-testid="artifact-preview-toolbar"
          style={{ color: 'var(--color-artifact-toolbar-icon)' }}
        >
          <button type="button" className="shrink-0" data-testid="artifact-back" onClick={handleBack} style={{ display: 'flex' }}>
            <BackIcon width={16} height={16} />
          </button>
          <div className="w-px h-4 shrink-0" style={{ backgroundColor: 'var(--color-artifact-toolbar-divider)' }} />
          <div className="flex min-w-0 flex-1 items-center gap-2" data-testid="artifact-preview-name">
            <span className="min-w-0 truncate text-sm font-medium text-text">{selectedArtifact.name}</span>
          </div>
          {showOpenWithMenu && (
            <div ref={menuContainerRef} className="relative shrink-0">
              <button
                type="button"
                className="inline-flex items-center gap-1 rounded-md border border-border bg-secondary px-2 py-1 text-xs font-medium text-text hover:bg-[var(--color-tool-tab-active-bg)]"
                data-testid="artifact-open-with-trigger"
                disabled={Boolean(launchingHandlerId)}
                onClick={() => setOpenWithMenuOpen((open) => !open)}
              >
                {launchingHandlerId ? <LoaderCircle size={12} className="animate-spin" /> : null}
                <span>{t('artifacts.openWith')}</span>
                <ChevronDown size={12} />
              </button>
              {openWithMenuOpen && (
                <div
                  className="absolute right-0 top-full z-30 mt-1 w-64 rounded-md border border-border bg-primary-bg p-1 shadow-lg"
                  data-testid="artifact-open-with-menu"
                >
                  <button
                    type="button"
                    className="flex w-full items-center justify-between rounded px-2.5 py-1.5 text-left text-xs text-text hover:bg-[var(--color-tool-tab-active-bg)]"
                    data-testid="artifact-open-with-native"
                    onClick={() => {
                      setOpenWithMenuOpen(false);
                      setLaunchError(null);
                    }}
                  >
                    <span className="font-medium">{t('artifacts.openWithNative')}</span>
                    <Check size={12} className="text-primary" />
                  </button>
                  <div className="my-1 h-px bg-border" />
                  {matchedPreviewers.map((previewer) => {
                    const key = `${previewer.package_id}:${previewer.handler_id}`;
                    const displayName = resolveLocalizedText(previewer.display_name, lang, previewer.handler_id);
                    const pluginName = resolveLocalizedText(previewer.plugin_name, lang, previewer.package_id);
                    const formats = formatPreviewerFormats(previewer);
                    return (
                      <button
                        key={key}
                        type="button"
                        className="flex w-full items-start justify-between gap-2 rounded px-2.5 py-1.5 text-left text-xs text-text hover:bg-[var(--color-tool-tab-active-bg)]"
                        data-testid="artifact-open-with-plugin"
                        data-handler-id={previewer.handler_id}
                        onClick={() => void handleOpenWithPreviewer(previewer)}
                      >
                        <div className="min-w-0 flex-1">
                          <div className="truncate font-medium text-text-strong">{displayName}</div>
                          <div className="truncate text-[11px] text-text-muted">
                            {pluginName}
                            {formats ? ` · ${formats}` : ''}
                          </div>
                        </div>
                        <ExternalLink size={12} className="mt-0.5 shrink-0 text-text-muted" />
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}
          <button
            type="button"
            className="shrink-0"
            data-testid="artifact-prev"
            disabled={!hasPrev}
            onClick={() => hasPrev && onSelectArtifact(artifacts[selectedIndex - 1].id)}
            style={{
              color: hasPrev ? 'var(--color-artifact-toolbar-icon)' : 'var(--color-artifact-toolbar-icon-disabled)',
              cursor: hasPrev ? 'pointer' : 'default',
              display: 'flex',
            }}
          >
            <ArrowLeftIcon width={16} height={16} />
          </button>
          <button
            type="button"
            className="shrink-0"
            data-testid="artifact-next"
            disabled={!hasNext}
            onClick={() => hasNext && onSelectArtifact(artifacts[selectedIndex + 1].id)}
            style={{
              color: hasNext ? 'var(--color-artifact-toolbar-icon)' : 'var(--color-artifact-toolbar-icon-disabled)',
              cursor: hasNext ? 'pointer' : 'default',
              display: 'flex',
            }}
          >
            <ArrowRightIcon width={16} height={16} />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-hidden bg-transparent p-3" data-testid="artifact-preview-surface">
          <FilePreview
            key={identityKey}
            artifact={selectedArtifact}
            onPresentationStructureInvalidChange={handlePresentationStructureInvalidChange}
            matchedPreviewers={matchedPreviewers}
            launchingHandlerId={launchingHandlerId}
            launchError={launchError}
            previewersLoadFailed={previewersLoadFailed}
            onRetryLoadPreviewers={() => void refreshPreviewers()}
            onOpenWithPreviewer={(p) => void handleOpenWithPreviewer(p)}
            onRetryPreviewer={handleRetryPreviewer}
            onDismissLaunchError={() => setLaunchError(null)}
            onDownload={handleDownloadSelected}
          />
        </div>
      </div>
    );
  }

  return (
    <div data-variant="artifacts" className="flex min-w-0 flex-1 flex-col overflow-hidden px-6 pb-6">
      <div className="flex h-8 items-center justify-between gap-3 my-6">
        <h2 className="text-sm font-semibold leading-5 text-text-strong" data-testid="tool-panel-artifacts-title">
          {t('artifacts.title')}
        </h2>
      </div>
      {/* 负 margin 让滚动容器延伸到面板右缘，滚动条贴到最右侧；pr-6 保持列表内容与滚动条之间原有的右侧间距 */}
      <ArtifactList selectedArtifactId={selectedArtifactId} onSelectArtifact={onSelectArtifact} className="-mr-6 flex-1 pr-6" />
    </div>
  );
}
