import { useLayoutEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';
import { ConfigProvider } from 'antd';
import { useTranslation } from 'react-i18next';
import { WebUIContentActivity } from '../renderer/ContentActivity.tsx';
import type { WebUIRendererRegistry } from '../renderer/types.ts';
import type { WebUIRuntime } from '../runtime/types.ts';
import type { WebUIDispatchReceipt } from '../transport/types.ts';
import { preferenceVersion, subscribePreferences } from '../client/preferences.ts';
import { WebUIHost } from './WebUIHost.tsx';
import { selectSlotInstances } from './slotSelection.ts';
import { useOptionalWebUIAppContext } from './WebUIProvider.tsx';
import { useSplashGateOpen } from './splashGateContext.ts';
import './WebUIEntryHost.css';

const ENTRY_SLOT_ID = 'application.entry';
const ENTRY_SESSION_ID = '';
const ENTRY_VISIT_STORAGE_KEY = 'workswarm.webui.entry.visited';
const noopSubscribe = (): (() => void) => () => undefined;
const noopVersion = (): string => '';

export interface WebUIEntryHostProps {
  notice?: ReactNode;
  children?: ReactNode;
  runtime?: WebUIRuntime;
  registry?: WebUIRendererRegistry;
}

function getStorage(): Storage | undefined {
  try {
    return globalThis.localStorage ?? (globalThis as { window?: Window }).window?.localStorage;
  } catch {
    return undefined;
  }
}

function isFirstVisit(): boolean {
  try {
    return getStorage()?.getItem(ENTRY_VISIT_STORAGE_KEY) !== '1';
  } catch {
    return false;
  }
}

function markVisited(): void {
  try {
    getStorage()?.setItem(ENTRY_VISIT_STORAGE_KEY, '1');
  } catch {
    // Storage failures must not block normal workspace entry.
  }
}

export function WebUIEntryHost({
  children,
  notice,
  runtime: runtimeOverride,
  registry: registryOverride,
}: WebUIEntryHostProps) {
  const { t } = useTranslation();
  const context = useOptionalWebUIAppContext();
  const runtime = runtimeOverride ?? context?.runtime;
  const registry = registryOverride ?? context?.registry;
  const [dialog, setDialog] = useState<HTMLDialogElement | null>(null);
  const firstVisit = useMemo(() => isFirstVisit(), []);
  const mountOptions = useMemo(() => ({
    notifyReady: firstVisit,
    readyOnce: true,
    readyPayload: { reason: 'first_visit' },
    onReadySettled: (receipt: WebUIDispatchReceipt | null) => {
      if (firstVisit && receipt?.accepted) {
        markVisited();
      }
    },
  }), [firstVisit]);

  // A preference change re-reads whether the entry is shown at all.
  const preference = useSyncExternalStore(subscribePreferences, preferenceVersion, preferenceVersion);
  // Follow the entry slot as a whole: an entry can be replaced, fail or be removed without the set changing.
  const entryStore = useMemo(() => {
    if (!runtime) {
      return null;
    }
    const read = () => JSON.stringify([
      runtime.getScopeVersion(ENTRY_SESSION_ID, ENTRY_SLOT_ID),
      ...runtime.getScopeSnapshot(ENTRY_SESSION_ID, ENTRY_SLOT_ID).instanceKeys
        .map((key) => [key, runtime.getInstanceVersion(key)]),
    ]);
    return {
      subscribe(listener: () => void) {
        let instanceSubscriptions: Array<() => void> = [];
        const trackInstances = () => {
          instanceSubscriptions.forEach((unsubscribe) => unsubscribe());
          instanceSubscriptions = runtime.getScopeSnapshot(ENTRY_SESSION_ID, ENTRY_SLOT_ID).instanceKeys
            .map((key) => runtime.subscribeInstance(key, listener));
        };
        const unsubscribeScope = runtime.subscribeScope(ENTRY_SESSION_ID, ENTRY_SLOT_ID, () => {
          trackInstances();
          listener();
        });
        trackInstances();
        return () => {
          unsubscribeScope();
          instanceSubscriptions.forEach((unsubscribe) => unsubscribe());
        };
      },
      getSnapshot: read,
    };
  }, [runtime]);

  const version = useSyncExternalStore(
    entryStore ? entryStore.subscribe : noopSubscribe,
    entryStore ? entryStore.getSnapshot : noopVersion,
    entryStore ? entryStore.getSnapshot : noopVersion,
  );

  // The dialog follows the entry the slot host shows. Both use one selection: an entry hidden by its
  // client preference does not open the dialog or block the workspace, and a service entry comes first.
  const latestInstance = useMemo(() => (runtime ? selectSlotInstances(runtime, ENTRY_SESSION_ID, ENTRY_SLOT_ID).shown[0] : undefined),
    [runtime, version, preference]);
  const hasFailedInstance = Boolean(
    latestInstance && (latestInstance.state === 'error' || Boolean(latestInstance.error || latestInstance.renderFailure)),
  );
  const hasActiveTree = Boolean(
    latestInstance && latestInstance.state === 'active' && latestInstance.frame && !latestInstance.error && !latestInstance.renderFailure,
  );

  const entryMounted = Boolean(runtime && registry);
  // A modal dialog sits in the browser top layer, above any splash, so it waits for the startup gate.
  const gateOpen = useSplashGateOpen();
  const entryOpen = Boolean(entryMounted && gateOpen && (hasActiveTree || hasFailedInstance));
  useLayoutEffect(() => {
    if (!dialog) return;
    if (entryOpen && !dialog.open) dialog.showModal();
    else if (!entryOpen && dialog.open) dialog.close();
  }, [dialog, entryOpen]);

  return (
    <>
      {entryMounted && (
        <dialog
          ref={setDialog}
          aria-modal={entryOpen ? 'true' : undefined}
          aria-label={t('webui.entryLabel', 'Welcome')}
          className="webui-entry-host"
          data-testid="webui-entry-host"
          onCancel={(event) => event.preventDefault()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          {entryOpen && notice}
          {dialog && (
            <ConfigProvider getPopupContainer={() => dialog}>
              <WebUIHost
                slotId={ENTRY_SLOT_ID}
                sessionId={ENTRY_SESSION_ID}
                mountOptions={mountOptions}
                runtime={runtime}
                registry={registry}
                className="webui-entry-host__body"
                instanceClassName="webui-entry-host__instance"
              />
            </ConfigProvider>
          )}
        </dialog>
      )}
      {children === undefined ? null : (
        <div style={{ display: 'contents' }} aria-hidden={entryOpen || undefined}
          {...(entryOpen ? { inert: '' } : {})} data-testid="webui-entry-content">
          {!entryOpen && notice}
          <WebUIContentActivity active={!entryOpen}>{children}</WebUIContentActivity>
        </div>
      )}
    </>
  );
}
