import { useEffect, useId, useRef, useState, type InputHTMLAttributes } from 'react';
import { useTranslation } from 'react-i18next';
import { Folder, FolderPlus, X } from 'lucide-react';
import type { ProjectDirectory } from '../../features/workspace/projectTypes';
import { getDirectoryName, isLikelyAbsolutePath, selectProjectDirectory } from '../../features/workspace/projectDirectoryPicker';

export function ProjectNameField(props: InputHTMLAttributes<HTMLInputElement>) {
  const { t } = useTranslation();
  return (
    <label className="project-editor__name">
      <span aria-hidden><Folder size={16} /></span>
      <input {...props} aria-label={t('multiSession.project.nameField')} />
    </label>
  );
}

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
  const headingId = useId();
  const paths = primary ? [primary, ...directories] : directories;

  function add(path: string) {
    // Windows folder selection and manual entry may use different separators or case.
    const key = (value: string) => /^[a-z]:[\\/]|^\\\\/i.test(value)
      ? value.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
      : value.replace(/\/+$/, '');
    if (paths.some((value) => key(value) === key(path))) return;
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
    <fieldset className="project-folders" disabled={picking} aria-labelledby={headingId}>
      <div id={headingId} className="project-folders__header">{t('multiSession.project.sourceFolders')}</div>
      <ul className="project-folders__list">
        {paths.map((path, index) => {
          const info = directoryInfo?.find((folder) => folder.path === path);
          const name = info?.name || getDirectoryName(path) || path;
          return (
            <li key={path} className="project-folders__item" data-testid={index === 0 ? primaryTestId : undefined}>
              <Folder size={17} aria-hidden />
              <span className="project-folders__details" title={path}>
                {name}
                {info?.available === false && <small role="status">{t('multiSession.project.workspaceDirectoryMissing')}</small>}
              </span>
              {index === 0 && paths.length > 1 && <span className="project-folders__badge">{t('multiSession.project.primaryDirectory')}</span>}
              {index > 0 && (
                <button type="button" className="project-folders__promote" data-testid="multi-session-project-promote-directory"
                  aria-label={name + ' · ' + t('multiSession.project.makePrimary')}
                  onClick={() => {
                    onPrimaryChange(path);
                    onChange(directories.map((item, i) => i === index - 1 ? primary : item));
                  }}>
                  {t('multiSession.project.makePrimary')}
                </button>
              )}
              <button type="button" className="project-folders__remove" data-testid="multi-session-project-remove-directory"
                aria-label={name + ' · ' + t('multiSession.project.removeDirectory')}
                title={t('multiSession.project.removeDirectory')} disabled={requireDirectory && paths.length === 1}
                onClick={() => remove(index)}>
                <X size={15} aria-hidden />
              </button>
            </li>
          );
        })}
        <li>
          <button type="button" className="project-folders__add" data-testid="multi-session-project-add-directory" onClick={() => void browse()}>
            <FolderPlus size={17} aria-hidden />
            {t(picking ? 'multiSession.project.waitingForFolder' : 'multiSession.project.addDirectory')}
          </button>
        </li>
      </ul>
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
