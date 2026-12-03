import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { WebUIHost } from '../../features/webui/react/WebUIHost';
import { WebUISlotProvider } from '../../features/webui/react/WebUISlotProvider';
import { useInitialWebUIReady } from '../../features/webui/react/useInitialWebUIReady';

const SidebarFooterContainer = createContext<HTMLDivElement | null>(null);

function SidebarFooterHost({ ready }: { ready: boolean }) {
  const applicationReady = useInitialWebUIReady(ready);
  const mountOptions = useMemo(() => ({ notifyReady: applicationReady }), [applicationReady]);
  return (
    <WebUIHost
      slotId="application.sidebar.footer"
      sessionId=""
      mountOptions={mountOptions}
      className="icon-rail-user-slot"
      instanceClassName="flex justify-center"
    />
  );
}

export function SidebarFooterProvider({ children, ready, sessionId }: {
  children: ReactNode;
  ready: boolean;
  sessionId: string | null;
}) {
  // Keep the portal container and WebUI lease alive while the two rails exchange places.
  const [container] = useState(() => document.createElement('div'));
  return (
    <SidebarFooterContainer.Provider value={container}>
      <WebUISlotProvider sessionId={sessionId}>
        {children}
        {createPortal(<SidebarFooterHost ready={ready} />, container)}
      </WebUISlotProvider>
    </SidebarFooterContainer.Provider>
  );
}

export function SidebarFooter({ ready }: { ready: boolean }) {
  const container = useContext(SidebarFooterContainer);
  const attach = useCallback((placeholder: HTMLDivElement | null) => {
    if (placeholder && container) placeholder.appendChild(container);
  }, [container]);
  return container ? (
    <div ref={attach} className="icon-rail-footer-anchor" data-testid="session-sidebar-footer-anchor" />
  ) : (
    <SidebarFooterHost ready={ready} />
  );
}
