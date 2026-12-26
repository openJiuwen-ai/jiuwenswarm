import { useEffect, useId, useRef, useState, type InputHTMLAttributes } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronUp, Folder, FolderPlus, Keyboard, X } from 'lucide-react';
import type { ProjectDirectory } from '../../features/workspace/projectTypes';
import { projectRegistryClient } from '../../features/workspace/projectRegistryClient';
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

// Windows picker paths and typed paths may differ in case or separators.
function directoryKey(path: string) {
  const normalized = /^[a-z]:[\\/]|^\\\\/i.test(path) ? path.replace(/\\/g, '/').toLowerCase() : path;
  return normalized.replace(/\/+$/, '');
}

export function useProjectDirectories(initialPrimary = '', initialDirectories: string[] = []) {
  const [primary, setPrimary] = useState(initialPrimary);
  const [directories, setDirectories] = useState(initialDirectories);
  const [manualPath, setManualPath] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [checking, setChecking] = useState(false);
  const validation = useRef<symbol | null>(null);
  const [error, setError] = useState<string | null>(null);

  function append(path: string) {
    if (!path) return { primary, directories };
    if (!isLikelyAbsolutePath(path)) {
      setError('multiSession.project.absolutePathError');
      return null;
    }
    const key = directoryKey(path);
    if ([primary, ...directories].some((item) => item && directoryKey(item) === key)) {
      setError('multiSession.project.duplicateDirectory');
      return null;
    }
    return primary ? { primary, directories: [...directories, path] } : { primary: path, directories };
  }

  function cancelCheck() {
    validation.current = null;
    setChecking(false);
  }

  async function resolve() {
    if (picking || validation.current) return null;
    const path = manualPath?.trim();
    if (!path) return { primary, directories };
    const next = append(path);
    if (!next) return null;

    const token = Symbol();
    validation.current = token;
    setChecking(true);
    setError(null);
    try {
      const result = await projectRegistryClient.checkDirectory(path);
      if (validation.current !== token) return null;
      if (result.available === true) return next;
      setError(result.available === false
        ? 'multiSession.project.directoryUnavailable'
        : 'multiSession.project.directoryCheckFailed');
    } catch {
      if (validation.current === token) setError('multiSession.project.directoryCheckFailed');
    } finally {
      if (validation.current === token) cancelCheck();
    }
    return null;
  }

  function reset() {
    cancelCheck();
    setPrimary(initialPrimary);
    setDirectories(initialDirectories);
    setManualPath(null);
    setPicking(false);
    setError(null);
  }

  return {
    primary, setPrimary, directories, setDirectories, manualPath, setManualPath,
    picking, setPicking, checking, busy: picking || checking, validation, cancelCheck,
    error, setError, append, resolve, reset,
  };
}

export function ProjectDirectoryList({
  draft,
  primaryTestId,
  requireDirectory = false,
  directoryInfo,
}: {
  draft: ReturnType<typeof useProjectDirectories>;
  primaryTestId: string;
  requireDirectory?: boolean;
  directoryInfo?: ProjectDirectory[];
}) {
  const { t } = useTranslation();
  const { primary, setPrimary, directories, setDirectories, manualPath, setManualPath,
    picking, setPicking, checking, busy, validation, error, setError } = draft;
  const input = useRef<HTMLInputElement>(null);
  const revision = useRef(0);
  useEffect(() => () => {
    revision.current += 1;
    validation.current = null;
  }, [validation]);
  const headingId = useId();
  const paths = primary ? [primary, ...directories] : directories;

  function add(next: ReturnType<typeof draft.append>) {
    if (!next) return;
    setPrimary(next.primary);
    setDirectories(next.directories);
    setError(null);
    setManualPath((current) => current === null ? null : '');
  }

  function openManual() {
    // A native dialog may still return after switching to manual entry.
    revision.current += 1;
    setPicking(false);
    setError(null);
    setManualPath(manualPath ?? '');
    input.current?.focus();
  }

  async function browse() {
    const startedAt = ++revision.current;
    setPicking(true);
    setManualPath(null);
    setError(null);
    try {
      const result = await selectProjectDirectory();
      if (startedAt !== revision.current) return;
      if (result.ok) {
        add(draft.append(result.path));
      } else if (result.reason !== 'cancelled') {
        setManualPath('');
        setError(result.reason === 'unsupported'
          ? 'multiSession.project.directoryPickerUnsupported'
          : 'multiSession.project.directoryPickerFailed');
      }
    } finally {
      if (startedAt === revision.current) setPicking(false);
    }
  }

  function remove(index: number) {
    setError(null);
    if (index === 0) {
      setPrimary(directories[0] ?? '');
      setDirectories(directories.slice(1));
    } else {
      setDirectories(directories.filter((_, i) => i !== index - 1));
    }
  }

  const pendingPath = manualPath?.trim() ?? '';
  async function addManualPath() {
    if (!pendingPath || busy) return;
    input.current?.focus();
    add(await draft.resolve());
  }

  return (
    <fieldset className="project-folders" aria-labelledby={headingId}>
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
                {path !== name && <small className="project-folders__path" data-testid="multi-session-project-directory-path">{path}</small>}
                {info?.available === false && <small role="status">{t('multiSession.project.workspaceDirectoryMissing')}</small>}
              </span>
              {index === 0 && paths.length > 1 && <span className="project-folders__badge">{t('multiSession.project.primaryDirectory')}</span>}
              {index > 0 && (
                <button type="button" disabled={busy} className="project-folders__promote" data-testid="multi-session-project-promote-directory"
                  aria-label={name + ' · ' + t('multiSession.project.makePrimary')}
                  onClick={() => {
                    setPrimary(path);
                    setDirectories(directories.map((item, i) => i === index - 1 ? primary : item));
                  }}>
                  {t('multiSession.project.makePrimary')}
                </button>
              )}
              <button type="button" className="project-folders__remove" data-testid="multi-session-project-remove-directory"
                aria-label={name + ' · ' + t('multiSession.project.removeDirectory')}
                title={t('multiSession.project.removeDirectory')} disabled={busy || (requireDirectory && paths.length === 1)}
                onClick={() => remove(index)}>
                <X size={15} aria-hidden />
              </button>
            </li>
          );
        })}
        <li className="project-folders__options">
          <button type="button" className="project-folders__add" data-testid="multi-session-project-add-directory"
            disabled={busy || Boolean(pendingPath)} onClick={() => void browse()}>
            <FolderPlus size={17} aria-hidden />
            {t(picking ? 'multiSession.project.waitingForFolder' : 'multiSession.project.browseDirectory')}
          </button>
          <button type="button" className="project-folders__manual" data-testid="multi-session-project-enter-path"
            aria-expanded={manualPath !== null} onClick={openManual}>
            <Keyboard size={17} aria-hidden />
            {t('multiSession.project.enterPath')}
          </button>
        </li>
      </ul>
      {manualPath !== null && (
        <>
          <div className="conversation-project-directories__row">
            <input
              ref={input}
              className="conversation-path-dialog__input"
              aria-label={t('multiSession.project.pathPlaceholder')}
              placeholder={t('multiSession.project.pathPlaceholder')}
              data-testid="multi-session-project-manual-directory"
              autoFocus
              value={manualPath}
              onChange={(event) => {
                draft.cancelCheck();
                setManualPath(event.target.value);
                setError(null);
              }}
              onKeyDown={(event) => {
                if (event.key !== 'Enter') return;
                // Never submit the project form while confirming an IME candidate.
                event.preventDefault();
                if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
                addManualPath();
              }}
            />
            <button type="button" className="conversation-project-directories__button"
              data-testid="multi-session-project-confirm-directory" disabled={!pendingPath || busy} onClick={addManualPath}>
              {t(checking ? 'multiSession.project.checkingDirectory' : 'multiSession.project.addPath')}
            </button>
            <button type="button" className="project-folders__remove" data-testid="multi-session-project-collapse-path"
              aria-label={t('multiSession.project.collapsePath')} disabled={Boolean(pendingPath)}
              onClick={() => { setManualPath(null); setError(null); }}>
              <ChevronUp size={16} aria-hidden />
            </button>
          </div>
          <p className="project-editor__hint" data-testid="multi-session-project-path-hint">
            {t('multiSession.project.pathHint')}
          </p>
        </>
      )}
      {error && (
        <span className="conversation-path-dialog__error" role="alert" data-testid="multi-session-project-path-error">
          {t(error)}
        </span>
      )}
    </fieldset>
  );
}
