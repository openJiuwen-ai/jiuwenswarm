import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { reportPainted } from '../webui/splash/launch';
import { useSplashGateOpen } from '../webui/react/splashGateContext';
import { ExtensionCover, WebUIExtensionSlot } from './WebUIExtensionRoot';
import { ENTRY_INITIALIZATION_MS, readEntryPublication } from './entryPublication';
import { EntryRecovery, type EntryIssue } from './EntryRecovery';
import type { EntryFrameStatus } from './WebUIExtensionView';
import type { RegisteredView, WebUIRegistry } from './webuiRegistry';
import type { WebUIStartup } from './readInstalledExtensions';

interface Props {
  entry: RegisteredView;
  indexUrl: string;
  publication: { registry: WebUIRegistry; revision: () => number; entered: (startup?: WebUIStartup) => void };
}

export function BeforeWorkspace({ entry, indexUrl, publication }: Props) {
  const { registry, revision, entered } = publication;
  const open = useSplashGateOpen();
  const [issue, setIssue] = useState<EntryIssue>();
  const pending = useRef<AbortSignal>();
  const [shown, setShown] = useState(false);
  const terminal = useRef(false);
  const recover = useCallback((reason: EntryIssue) => {
    if (terminal.current) return;
    terminal.current = true;
    setIssue(reason);
  }, []);
  const leave = useCallback((startup?: WebUIStartup) => {
    if (terminal.current) return;
    terminal.current = true;
    entered(startup);
  }, [entered]);
  const status = useCallback(
    (value: EntryFrameStatus) => {
      if (terminal.current) return;
      if (value === 'displayed') setShown(true);
      else if (value === 'cleared') recover('entryCleared');
      else if (shown || pending.current) recover('entryUnavailable');
      else leave();
    },
    [leave, recover, shown],
  );

  const enter = useCallback(
    async (signal: AbortSignal) => {
      signal.throwIfAborted();
      if (terminal.current || (pending.current && !pending.current.aborted))
        throw new DOMException('Entry no longer available', 'AbortError');
      pending.current = signal;
      try {
        const current = await readEntryPublication(entry.activation.extension.deploymentPath, signal, {
          entry,
          indexUrl,
          registry,
          revision,
        });
        signal.throwIfAborted();
        entry.activation.signal.throwIfAborted();
        if (current.builtin_conflicts?.length) {
          window.location.reload();
          throw new Error('Built-in package conflict');
        }
        if (terminal.current || pending.current !== signal) throw new DOMException('Expired entry', 'AbortError');
        leave(current);
      } catch (error) {
        if (pending.current === signal) recover('entryUnavailable');
        throw error;
      }
    },
    [entry, indexUrl, leave, recover, registry, revision],
  );

  useLayoutEffect(
    () => () => {
      pending.current = undefined;
    },
    [],
  );
  useLayoutEffect(() => {
    if (!open || issue) return;
    if (shown) return reportPainted();
    const timer = window.setTimeout(() => {
      if (!pending.current) recover('entryTimeout');
    }, ENTRY_INITIALIZATION_MS);
    return () => window.clearTimeout(timer);
  }, [open, issue, shown, recover]);

  if (!open) return null;
  if (issue) return <EntryRecovery issue={issue} />;
  return (
    <main className="web-extensions-entry" data-testid="web-extensions-before-workspace">
      {!shown && <ExtensionCover />}
      <WebUIExtensionSlot
        slot="application.entry"
        scope="application"
        packageId={entry.activation.packageId}
        instanceKey={entry.declaration?.instanceKey ?? entry.id}
        enterWorkspace={enter}
        onFrameStatus={status}
      />
    </main>
  );
}
