import { useOptionalWebUIAppContext } from './WebUIProvider.tsx';
import { WebUIHost, type WebUIHostProps } from './WebUIHost.tsx';
import { useWebUISlot } from './useWebUISlot.tsx';
import { useWebUISlotContext, type WebUIPageTarget } from './WebUISlotContext.ts';
import './WebUIPageHost.css';

/** Entry and page slots share package and instance identity, independently of plugin business actions. */
export function WebUINavigationHost({
  slotId,
  className,
  style,
  instanceClassName,
  styles,
}: {
  slotId: 'task.function';
} & Pick<WebUIHostProps, 'className' | 'style' | 'instanceClassName' | 'styles'>) {
  const runtime = useOptionalWebUIAppContext()?.runtime;
  const { onOpenPage, activePage } = useWebUISlotContext();
  const slot = useWebUISlot({
    slotId,
    scope: 'application',
    sessionId: '',
    styles,
  });
  const mainSlotId = `${slotId}.main` as WebUIPageTarget['slotId'];
  const selectedTarget = activePage?.slotId === mainSlotId ? activePage : null;
  // Use slot.shownEntries so preference-read error instances obey slot ordering and capacity rules
  // while still rendering through WebUIInstanceView's error boundary.
  const renderedEntries = slot.shownEntries;

  if (renderedEntries.length === 0) {
    return <>{slot.localViews}</>;
  }

  return (
    <>
      {slot.localViews}
      <div
        className={`webui-host flex flex-col gap-2 ${className ?? ''}`.trim()}
        style={style}
        data-testid="webui-host"
        data-variant={slotId}
        data-connected={slot.connected ? 'true' : 'false'}
      >
        {renderedEntries.map((entry) => {
          const selected = !!selectedTarget
            && selectedTarget.sessionId === entry.target.sessionId
            && selectedTarget.packageId === entry.target.packageId
            && selectedTarget.instanceKey === entry.target.instanceKey;
          return (
            <div
              key={entry.key}
              className={`webui-host-instance ${instanceClassName ?? ''}`.trim()}
              data-testid="webui-host-instance"
              data-variant={entry.key}
              onClick={onOpenPage ? (event) => {
                if (event.defaultPrevented) return;
                const control = event.target instanceof Element
                  ? event.target.closest('button, [role="button"]')
                  : null;
                if (!control || control.hasAttribute('disabled') || control.getAttribute('aria-disabled') === 'true') {
                  return;
                }
                const target = runtime?.getInstance(entry.key)?.target ?? entry.target;
                if (target) {
                  onOpenPage({ ...target, slotId: mainSlotId });
                }
              } : undefined}
            >
              {slot.renderInstance(entry.key, { styles, selected })}
            </div>
          );
        })}
      </div>
    </>
  );
}

export function WebUIPageHost({ target }: { target: WebUIPageTarget }) {
  return (
    <WebUIHost
      slotId={target.slotId}
      sessionId={target.sessionId}
      scope={target.scope}
      packageId={target.packageId}
      instanceKey={target.instanceKey}
      className={`webui-page-host${target.slotId === 'task.mode.main' ? ' webui-page-host--task-mode' : ''}`}
      instanceClassName="flex min-w-0 flex-1 flex-col"
    />
  );
}
