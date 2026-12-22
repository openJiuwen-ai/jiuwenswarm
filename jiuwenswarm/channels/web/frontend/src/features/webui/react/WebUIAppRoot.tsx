/**
 * 应用级宿主组装：创建唯一 WebUI Runtime，并通过 Provider 下发给槽位宿主。
 * 生命周期（start/dispose）集中在这里；业务页面只负责在槽位处渲染 WebUIHost。
 */

import { useEffect, useLayoutEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { webClient } from '../../../services/webClient';
import { useWorkspaceStore } from '../../../stores/workspaceStore';
import { WebHttpClient } from '../../../services/webHttpClient';
import { createWebUIAppRuntime } from '../assembly/createWebUIAppRuntime.ts';
import { componentCatalog } from '../catalog/componentCatalog.ts';
import { createComponentRendererRegistry } from '../renderer/adapters/componentRegistry.ts';
import { WebUIAppearanceHost, resetTabBrand } from './WebUIAppearanceHost.tsx';
import { WebUIBackgroundHost } from './WebUIBackgroundHost.tsx';
import { WebUIEntryHost } from './WebUIEntryHost.tsx';
import { STATIC_NEUTRAL_ID, WebUISplashGate } from './WebUISplashGate.tsx';
import { fetchStartupHint, resolveLaunch } from '../splash/launch.ts';
import { SPLASH_PLAY_EVENT } from '../splash/controller.ts';
import { WebUIProvider } from './WebUIProvider.tsx';
import { browserClientCapabilities } from '../client/browserClient.ts';
import { WebUIUploadContext } from '../renderer/adapters/webuiFileImport/uploadContext.ts';
import { createUploadService, putWithFetch } from '../transfers/uploads.ts';
import { DOWNLOAD_EVENT, readDownloadOffer } from '../transfers/downloads.ts';
import { executeBrowserOperation } from '../host/browserOperations.ts';
import { BeforeWorkspace } from '../../webuiExtensionsV2/BeforeWorkspace';
import { useWebUIExtensionContext } from '../../webuiExtensionsV2/WebUIExtensionRoot.tsx';

export interface WebUIAppRootProps {
  children: ReactNode;
}

export function WebUIAppRoot({ children }: WebUIAppRootProps) {
  const extensions = useWebUIExtensionContext();
  const client = webClient instanceof WebHttpClient ? undefined : webClient;
  const plainHttp = !client && !extensions;
  useLayoutEffect(() => {
    if (!plainHttp) return;
    document.getElementById(STATIC_NEUTRAL_ID)?.remove();
    resetTabBrand(document);
  }, [plainHttp]);
  if (plainHttp) return <>{children}</>;
  return <RuntimeWebUIAppRoot client={client}>{children}</RuntimeWebUIAppRoot>;
}

function RuntimeWebUIAppRoot({ children, client }: WebUIAppRootProps & {
  client?: Exclude<typeof webClient, WebHttpClient>;
}) {
  const extensions = useWebUIExtensionContext();
  const { entry, indexUrl, descriptor: startup, registry } = extensions ?? {};
  const before = !!entry && !!indexUrl;
  // The slots that dress the workbench do not wait for its configuration: they are prepared as soon as
  // the workspace may open, next to the services. The other page views keep their own conditions.
  const look = before ? undefined : startup;
  useLayoutEffect(() => {
    if (!look) return undefined;
    const request = new AbortController();
    void registry?.loadWorkspaceLook(look, request.signal).catch((error) => console.error('WebUI look failed', error));
    return () => request.abort();
  }, [registry, look]);
  const workMode = useWorkspaceStore((state) => state.workMode);
  const { t, i18n } = useTranslation();
  const [startedApp, setStartedApp] = useState<ReturnType<typeof createWebUIAppRuntime> | null>(null);
  const error = useSyncExternalStore(browserClientCapabilities.subscribeErrors, browserClientCapabilities.getError);
  const app = useMemo(
    () =>
      createWebUIAppRuntime({
        client,
        clientCapabilities: client ? browserClientCapabilities : undefined,
        catalog: componentCatalog,
        registry: createComponentRendererRegistry(),
      }),
    [client],
  );

  useLayoutEffect(() => () => app.dispose(), [app]);
  // Only local page instances run during the optional entry.
  useLayoutEffect(() => {
    if (before) return;
    app.start();
    setStartedApp(app);
    if (!client) return;
    const releaseConnection = client.retainConnection();
    const onStorage = (event: StorageEvent) => browserClientCapabilities.storageChanged(event);
    const onVisible = () => { if (document.visibilityState === 'visible') browserClientCapabilities.refresh(); };
    const onFocus = () => browserClientCapabilities.refresh();
    window.addEventListener('storage', onStorage);
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener('storage', onStorage);
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', onVisible);
      releaseConnection();
    };
  }, [app, client, before]);

  // Imports and exports go through the host (Gateway S_10); adapters never reach the client directly.
  const uploads = useMemo(() => client ? createUploadService({
    runtime: app.runtime,
    request: (method, params) => client.request(method, params),
    put: putWithFetch,
  }) : null, [app, client]);
  useEffect(() => before ? undefined : client?.on(DOWNLOAD_EVENT, (event) => {
    const offer = readDownloadOffer(event.payload);
    if (!offer) return;
    const desktop = window.jiuwenDesktop?.downloadFile;
    void executeBrowserOperation('download', offer, { desktopDownload: desktop, document }).catch(() => undefined);
  }), [client, before]);

  const [launch] = useState(() => extensions?.launch ?? resolveLaunch(window.jiuwenDesktop?.launchId));
  const requestProviders = useMemo(() => client && (() => client.request('webui.splash.providers', {})), [client]);
  const subscribePreview = useMemo(() => client && ((listener: (payload: unknown) => void) =>
    client.on(SPLASH_PLAY_EVENT, (event) => listener(event.payload))), [client]);

  if (before && extensions)
    return (
      <WebUIProvider runtime={app.runtime} registry={app.registry}>
        <WebUISplashGate launch={launch} localOnly workMode={workMode}>
          <WebUIAppearanceHost />
          <BeforeWorkspace key={i18n.language} entry={entry} indexUrl={indexUrl} publication={extensions} />
        </WebUISplashGate>
      </WebUIProvider>
    );
  if (startedApp !== app) return null;

  return (
    <WebUIProvider
      runtime={app.runtime}
      registry={app.registry}
      presentationCommands={app.presentationCommands}
      events={client}
    >
      <WebUIUploadContext.Provider value={uploads}>
      <WebUISplashGate
        launch={launch}
        hint={fetchStartupHint}
        requestProviders={requestProviders}
        workMode={workMode}
        subscribePreview={subscribePreview}
      >
        <WebUIBackgroundHost />
        <WebUIAppearanceHost />
        <WebUIEntryHost notice={client && error ? <div role="alert" className="webui-entry-notice" data-testid="webui-client-error">
          {t(error === 'CONFIGURATION_ERROR' ? 'webui.clientConfigurationError' : 'webui.clientOperationError')}
        </div> : undefined}>
          {children}
        </WebUIEntryHost>
      </WebUISplashGate>
      </WebUIUploadContext.Provider>
    </WebUIProvider>
  );
}
