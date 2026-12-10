import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Folder, FolderPlus, X } from 'lucide-react';
import type { ProjectDirectory } from '../../features/workspace/projectTypes';
import { getDirectoryName, isLikelyAbsolutePath, selectProjectDirectory } from '../../features/workspace/projectDirectoryPicker';

export function ProjectDirectoryList({
  primary,
  onPrimaryChange,
  primaryTestId,
  directories,
  onChange,
  requireDirectory = false,
  directoryInfo,
}: {
  primary: string;
  onPrimaryChange: (path: string) => void;
  primaryTestId: string;
  directories: string[];
  onChange: (directories: string[]) => void;
  requireDirectory?: boolean;
  directoryInfo?: ProjectDirectory[];
}) {
  const { t } = useTranslation();
  const [picking, setPicking] = useState(false);
  const [manualPath, setManualPath] = useState<string | null>(null);
  const [pickerError, setPickerError] = useState<'unsupported' | 'failed' | null>(null);
  const revision = useRef(0);
  useEffect(() => () => { revision.current += 1; }, []);
  const paths = primary ? [primary, ...directories] : directories;

  function add(path: string) {
    if (paths.includes(path)) return;
    if (!primary) onPrimaryChange(path);
    else onChange([...directories, path]);
  }

  async function browse() {
    const startedAt = revision.current;
    setPicking(true);
    setPickerError(null);
    try {
      const result = await selectProjectDirectory();
      if (startedAt !== revision.current) return;
      if (result.ok) {
        add(result.path);
        setManualPath(null);
      } else if (result.reason !== 'cancelled') {
        setManualPath('');
        setPickerError(result.reason);
      }
    } finally {
      if (startedAt === revision.current) setPicking(false);
    }
  }

  function remove(index: number) {
    if (index === 0) {
      onPrimaryChange(directories[0] ?? '');
      onChange(directories.slice(1));
    } else {
      onChange(directories.filter((_, i) => i !== index - 1));
    }
  }

  const pendingPath = manualPath?.trim() ?? '';
  function addManualPath() {
    if (!isLikelyAbsolutePath(pendingPath)) return;
    add(pendingPath);
    setManualPath(null);
  }

  return (
    <fieldset className="conversation-project-directories" disabled={picking}>
      <legend>{t('multiSession.project.sourceFolders')}</legend>
      {paths.map((path, index) => {
        const info = directoryInfo?.find((folder) => folder.path === path);
        const status = info?.available ? 'workspaceDirectoryAccess' : 'workspaceDirectoryMissing';
        return (
          <div className="conversation-project-directories__row" key={info?.directory_id ?? path} data-testid={index === 0 ? primaryTestId : undefined}>
            <Folder size={16} aria-hidden />
            <span className="conversation-project-directories__name" title={path}>
              {info?.name || getDirectoryName(path) || path}
              {info && <small className="conversation-project-directories__status">{t(`multiSession.project.${status}`)}</small>}
            </span>
            {paths.length === 1 ? null : index === 0 ? (
              <span className="conversation-project-directories__primary">{t('multiSession.project.primaryDirectory')}</span>
            ) : (
              <button
                type="button"
                className="conversation-project-directories__button"
                data-testid="multi-session-project-promote-directory"
                onClick={() => {
                  onPrimaryChange(path);
                  onChange(directories.map((value, i) => i === index - 1 ? primary : value));
                }}
              >
                {t('multiSession.project.makePrimary')}
              </button>
            )}
            <button
              type="button"
              className="conversation-project-directories__button"
              aria-label={t('multiSession.project.removeDirectory')}
              title={t('multiSession.project.removeDirectory')}
              disabled={requireDirectory && paths.length === 1}
              data-testid="multi-session-project-remove-directory"
              onClick={() => remove(index)}
            >
              <X size={16} aria-hidden />
            </button>
          </div>
        );
      })}
      <div className="conversation-project-directories__row">
        <button type="button" className="conversation-project-directories__button conversation-project-directories__add"
          data-testid="multi-session-project-add-directory" onClick={() => void browse()}>
          <FolderPlus size={16} aria-hidden />
          {t(picking ? 'multiSession.project.waitingForFolder' : 'multiSession.project.addDirectory')}
        </button>
      </div>
      {manualPath !== null && (
        <div className="conversation-project-directories__row">
          <input
            className="conversation-path-dialog__input"
            aria-label={t('multiSession.project.pathPlaceholder')}
            placeholder={t('multiSession.project.pathPlaceholder')}
            data-testid="multi-session-project-manual-directory"
            autoFocus
            value={manualPath}
            onChange={(event) => setManualPath(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault();
                addManualPath();
              }
            }}
          />
          <button type="button" className="conversation-project-directories__button"
            data-testid="multi-session-project-confirm-directory"
            disabled={!isLikelyAbsolutePath(pendingPath)} onClick={addManualPath}>
            {t('multiSession.project.addDirectory')}
          </button>
          <button type="button" className="conversation-project-directories__button"
            onClick={() => setManualPath(null)}>
            {t('common.cancel')}
          </button>
        </div>
      )}
      {pickerError && manualPath !== null && (
        <span role="alert">{t(pickerError === 'unsupported'
          ? 'multiSession.project.directoryPickerUnsupported'
          : 'multiSession.project.directoryPickerFailed')}</span>
      )}
    </fieldset>
  );
}
