import { useEffect, useRef, useState, type DialogHTMLAttributes } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';

import { systemPluginApi, type SystemPluginConflict } from '../../services/extensionsV2Api';
import { useSystemPluginStore } from '../../stores/systemPluginStore';
import { CycleResolution } from './CycleResolution';
import './SystemPluginConflictModal.css';

const requiredDialogProps: DialogHTMLAttributes<HTMLDialogElement> = {
  closedby: 'none',
  onCancel: (event) => event.preventDefault(),
  onClose: ({ currentTarget: dialog }) => {
    // Older browsers can ignore closedby and issue a non-cancelable close request.
    // A resolved conflict unmounts its dialog, so only reopen one still on the page.
    if (dialog.isConnected && !dialog.open) dialog.showModal();
  },
};

/** No action can resolve a publishing error. Mount this instead of the application. */
export function BuiltinConflictModal({ issues }: { issues: { zh: string; en: string }[] }) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language.startsWith('en') ? 'en' : 'zh';
  const dialogRef = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    return () => { dialog?.close(); };
  }, []);

  return (
    <dialog ref={dialogRef} className="system-conflict-overlay" aria-labelledby="builtin-conflict-title"
      aria-describedby="builtin-conflict-reasons" {...requiredDialogProps}>
      <section className="system-conflict-dialog" data-testid="builtin-conflict-dialog">
        <div className="system-conflict-heading">
          <span className="system-conflict-mark" aria-hidden="true">!</span>
          <h2 id="builtin-conflict-title">{t('connectorMarket.systemPlugin.builtinConflictTitle')}</h2>
        </div>
        <div id="builtin-conflict-reasons">
          {issues.map((issue, index) => <p className="system-conflict-reason" key={index}>{issue[locale]}</p>)}
        </div>
        <p className="system-conflict-reason">{t('connectorMarket.systemPlugin.builtinConflictHelp')}</p>
      </section>
    </dialog>
  );
}

interface Props {
  isConnected: boolean;
}

export function SystemPluginConflictModal({ isConnected }: Props) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language.startsWith('en') ? 'en' : 'zh';
  const [issues, setIssues] = useState<SystemPluginConflict[]>([]);
  const [selected, setSelected] = useState('');
  const [activeAction, setActiveAction] = useState<'disable' | 'uninstall' | null>(null);
  const busy = activeAction !== null;
  const [error, setError] = useState('');
  const optionRef = useRef<HTMLInputElement>(null);
  const cycleConfirmRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const mountedRef = useRef(false);
  const busyRef = useRef(false);
  const generationRef = useRef(0);
  const requestRef = useRef(0);
  const previousIssues = useRef<SystemPluginConflict[]>([]);
  const issue = issues[0];
  const hasIssue = Boolean(issue);
  const optionKey = issue?.options.join('\0');

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    const generation = ++generationRef.current;
    if (!isConnected) return;
    let pending = 0;
    const refresh = async (force = false) => {
      if ((pending && !force) || busyRef.current) return;
      const request = ++requestRef.current;
      pending = request;
      try {
        const snapshot = await systemPluginApi.conflicts(locale);
        if (generationRef.current === generation && requestRef.current === request && !busyRef.current) {
          setIssues(snapshot);
        }
      } catch {
        // Keep the pending dialog visible through a short disconnect.
      } finally {
        if (pending === request) pending = 0;
      }
    };
    void refresh();
    const unsubscribe = systemPluginApi.onConflictPending(() => void refresh(true));
    const timer = window.setInterval(() => void refresh(), 4000);
    const onVisible = () => {
      if (document.visibilityState === 'visible') void refresh();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      generationRef.current += 1;
      unsubscribe();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [isConnected, locale]);

  useEffect(() => {
    // Another tab may have made the choice. Refresh the visible state once
    // the server drops an issue, including the owning bundle for member choices.
    const resolved = previousIssues.current.filter((old) => !issues.some((next) => next.id === old.id));
    previousIssues.current = issues;
    if (resolved.length) {
      const ids = resolved.flatMap((item) => [
        ...item.options, ...Object.values(item.bundles ?? {}).map((bundle) => bundle.id),
      ]);
      void useSystemPluginStore.getState().refreshAfterConflict(ids);
    }
  }, [issues]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!hasIssue || !dialog) return;
    dialog.showModal();
    return () => { dialog.close(); };
  }, [hasIssue]);

  useEffect(() => {
    setSelected(issue?.options[0] ?? '');
    setError('');
    if (!issue) return;
    optionRef.current?.focus();
    // Never put the keyboard on an irreversible uninstall when a new group appears.
    cycleConfirmRef.current?.focus({ preventScroll: true });
  }, [issue?.id, optionKey]);

  if (!issue) return null;

  const bundleOf = (id: string) => issue.bundles && Object.hasOwn(issue.bundles, id) ? issue.bundles[id] : null;
  const nameOf = (id: string) => (issue.package_names && Object.hasOwn(issue.package_names, id)
    ? issue.package_names[id] : '') || id;

  const resolve = async (action: 'disable' | 'uninstall', uninstall?: string[]) => {
    if (busyRef.current || !isConnected) return;
    if (!issue.cycle && !issue.options.includes(selected)) return;
    busyRef.current = true;
    const generation = generationRef.current;
    const request = ++requestRef.current;
    const isCurrent = () => mountedRef.current && generationRef.current === generation
      && requestRef.current === request;
    setActiveAction(action);
    setError('');
    try {
      await systemPluginApi.resolveConflict(issue.id, uninstall ?? selected, locale, action);
      const snapshot = await systemPluginApi.conflicts(locale);
      if (isCurrent()) setIssues(snapshot);
    } catch {
      if (isCurrent()) setError(t('connectorMarket.systemPlugin.conflictRetry'));
      try {
        const snapshot = await systemPluginApi.conflicts(locale);
        if (isCurrent()) setIssues(snapshot);
      } catch {
        // The original issue stays visible until a later successful query.
      }
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setActiveAction(null);
    }
  };

  const renderResolution = () => {
    if (issue.cycle) {
      return (
        <CycleResolution key={`${issue.id}\0${optionKey}`} issue={issue} cycle={issue.cycle} error={error}
          connected={isConnected} busy={busy} confirmRef={cycleConfirmRef}
          onResolve={(ids) => void resolve(ids.length ? 'uninstall' : 'disable', ids)} />
      );
    }
    return (
      <>
        <div className="system-conflict-section-label" data-testid="connector-market-conflict-involved-label">
          {t('connectorMarket.systemPlugin.conflictInvolved')}
        </div>
        <div className="system-conflict-involved" data-testid="connector-market-conflict-involved">
          {issue.packages.map((packageId) => (
            <span key={packageId} className="system-conflict-chip" title={packageId}
              data-testid="connector-market-conflict-package" data-variant={packageId}>
              {nameOf(packageId)}
            </span>
          ))}
        </div>
        <div className="system-conflict-section-label" data-testid="connector-market-conflict-choose-label">
          {t('connectorMarket.systemPlugin.conflictChoose')}
        </div>
        <div className="system-conflict-options" role="radiogroup" data-testid="connector-market-conflict-options"
          aria-label={t('connectorMarket.systemPlugin.conflictChoose')}>
          {issue.options.map((packageId, index) => {
            const bundle = bundleOf(packageId);
            const name = nameOf(packageId);
            return (
              <label key={packageId} className={`system-conflict-option ${selected === packageId ? 'is-selected' : ''}`}
                data-testid="connector-market-conflict-option" data-variant={packageId}>
                <span className="system-conflict-plugin-mark" aria-hidden="true">
                  {name.slice(0, 1).toUpperCase()}
                </span>
                <span className="system-conflict-option-copy">
                  <strong title={packageId}>{name}</strong>
                  {bundle && (
                    <small className="system-conflict-bundle" data-testid="connector-market-conflict-bundle"
                      data-variant={packageId}>
                      {t('connectorMarket.systemPlugin.conflictBundle', {
                        name: bundle.name || bundle.id, version: bundle.version,
                      })}
                    </small>
                  )}
                  <small data-testid="connector-market-conflict-disable-hint" data-variant={packageId}>
                    {!bundle ? t('connectorMarket.systemPlugin.conflictDisableHint')
                      : bundle.staged ? t('connectorMarket.systemPlugin.conflictStagedBundleHint')
                      : t('connectorMarket.systemPlugin.conflictBundleHint')}
                  </small>
                </span>
                <input ref={index === 0 ? optionRef : undefined} type="radio"
                  name="system-conflict-choice" value={packageId}
                  disabled={busy || !isConnected} data-testid="connector-market-conflict-choice" data-variant={packageId}
                  checked={selected === packageId} onChange={() => setSelected(packageId)} />
              </label>
            );
          })}
        </div>
        {error && <p className="system-conflict-error" role="alert" data-testid="connector-market-conflict-error">{error}</p>}
        <div className="system-conflict-actions">
          <span data-testid="connector-market-conflict-required">{t('connectorMarket.systemPlugin.conflictRequired')}</span>
          <button type="button" className="system-conflict-uninstall" disabled={busy || !selected || !isConnected}
            onClick={() => void resolve('uninstall')}
            data-testid="connector-market-conflict-uninstall">
            {activeAction === 'uninstall' ? t('connectorMarket.systemPlugin.conflictProcessing')
              : bundleOf(selected) ? t('connectorMarket.systemPlugin.conflictUninstallBundle')
              : t('connectorMarket.systemPlugin.conflictUninstall')}
          </button>
          <button type="button" disabled={busy || !selected || !isConnected} onClick={() => void resolve('disable')}
            data-testid="connector-market-conflict-confirm">
            {activeAction === 'disable' ? t('connectorMarket.systemPlugin.conflictProcessing')
              : t('connectorMarket.systemPlugin.conflictConfirm')}
          </button>
        </div>
      </>
    );
  };

  return createPortal(
    <dialog ref={dialogRef} className="system-conflict-overlay"
      data-testid="connector-market-conflict-overlay" aria-modal="true"
      aria-labelledby="system-conflict-title" aria-describedby="system-conflict-reason"
      {...requiredDialogProps}>
      <section className={issue.cycle ? 'system-conflict-dialog system-cycle-dialog' : 'system-conflict-dialog'}
        data-testid="connector-market-conflict-dialog">
        <div className="system-conflict-heading">
          <span className="system-conflict-mark" aria-hidden="true">!</span>
          <div>
            <div className="system-conflict-kicker" data-testid="connector-market-conflict-status">
              {t('connectorMarket.systemPlugin.conflictStatus')}
            </div>
            <h2 id="system-conflict-title" data-testid="connector-market-conflict-title">
              {issue.cycle ? t('connectorMarket.systemPlugin.cycleTitle')
                : t('connectorMarket.systemPlugin.conflictTitle')}
            </h2>
          </div>
        </div>
        <p id="system-conflict-reason" className="system-conflict-reason" data-testid="connector-market-conflict-reason">
          {issue.message}
        </p>
        {renderResolution()}
      </section>
    </dialog>,
    document.body,
  );
}
