import { useMemo } from 'react';
import { Download } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import clsx from 'clsx';
import { useChatStore } from '../../stores';
import { FileIcon } from '../FileIcon';
import { buildArtifacts, type ArtifactItem } from './artifactCollection';
import { downloadArtifact } from './downloadArtifact';
import { openFileInDesktopBrowser } from '../../features/desktopBrowserFile';

export { fileArtifactId } from './artifactCollection';
export { ArtifactExpandedPanel } from './ArtifactExpandedPanel';

export function useSessionArtifacts(): ArtifactItem[] {
  const activeSessionId = useChatStore(s => s.activeSessionId);
  const messages = useChatStore(s => s.runtimes[activeSessionId ?? '']?.messages ?? []);

  return useMemo(() => buildArtifacts(messages), [messages]);
}

export function useSessionArtifactsCount(): number {
  return useSessionArtifacts().length;
}

export function ArtifactList({
  onSelectArtifact,
  className,
}: {
  selectedArtifactId?: string;
  onSelectArtifact?: (artifactId: string) => void;
  className?: string;
}) {
  const { t } = useTranslation();
  const artifacts = useSessionArtifacts();

  const handleDownload = async (artifact: ArtifactItem) => {
    await downloadArtifact(artifact, (name) => {
      window.alert(t('artifacts.downloadFailed', { name }));
    });
  };

  return (
    <div className={clsx('min-h-0 overflow-y-auto', className)} data-testid="artifact-list-scroll">
      {artifacts.length === 0 ? (
        <div className="flex h-full items-center justify-center px-5 text-center text-sm text-text-muted" data-testid="artifact-list-empty">
          {t('artifacts.empty')}
        </div>
      ) : (
        <div className="space-y-2" data-testid="artifact-list-items">
          {artifacts.map(artifact => {
            return (
              <div
                key={artifact.id}
                className="group flex h-9 w-full min-w-0 items-center gap-2 rounded-md px-2 text-sm text-text hover:bg-[var(--color-tool-tab-active-bg)]"
                data-testid="artifact-list-item"
                data-variant={artifact.id}
                onClick={() => {
                  if (openFileInDesktopBrowser({ name: artifact.name, download_url: artifact.downloadUrl })) return;
                  onSelectArtifact?.(artifact.id);
                }}
                role="button"
                tabIndex={0}
                onKeyDown={e => {
                  if (e.target !== e.currentTarget) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    if (openFileInDesktopBrowser({ name: artifact.name, download_url: artifact.downloadUrl })) return;
                    onSelectArtifact?.(artifact.id);
                  }
                }}
              >
                <FileIcon fileName={artifact.name} size={16} className="shrink-0" />
                <span className="min-w-0 flex-1 truncate" data-testid="artifact-list-item-name">
                  {artifact.name}
                </span>
                <button
                  type="button"
                  className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-text-muted opacity-0 group-hover:opacity-100 hover:bg-secondary hover:text-text disabled:cursor-not-allowed disabled:opacity-40"
                  title={t('artifacts.download')}
                  aria-label={t('artifacts.download')}
                  data-testid="artifact-list-item-download"
                  disabled={!artifact.downloadUrl && !artifact.path}
                  onClick={e => {
                    e.stopPropagation();
                    void handleDownload(artifact);
                  }}
                >
                  <Download size={14} />
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
