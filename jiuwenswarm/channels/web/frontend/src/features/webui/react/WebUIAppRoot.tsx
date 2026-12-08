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
  return <RuntimeWebUIAppRoot client={client} extensionContext={extensions}>{children}</RuntimeWebUIAppRoot>;
}

function RuntimeWebUIAppRoot({ children, client, extensionContext }: WebUIAppRootProps & {
  client?: Exclude<typeof webClient, WebHttpClient>;
  extensionContext: ReturnType<typeof useWebUIExtensionContext>;
}) {
  const workMode = useWorkspaceStore((state) => state.workMode);
  const customerStartup = extensionContext?.brand;
  const entryPresented = !!extensionContext?.entry;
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

  // Mount children only after the transport is subscribed: the splash gate
  // can report appearance readiness from its own layout effect.
  useLayoutEffect(() => {
    app.start();
    setStartedApp(app);
    if (!client) return () => app.dispose();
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
      app.dispose();
      releaseConnection();
    };
  }, [app, client]);

  // Imports and exports go through the host (Gateway S_10); adapters never reach the client directly.
  const uploads = useMemo(() => client ? createUploadService({
    runtime: app.runtime,
    request: (method, params) => client.request(method, params),
    put: putWithFetch,
  }) : null, [app, client]);
  useEffect(() => client?.on(DOWNLOAD_EVENT, (event) => {
    const offer = readDownloadOffer(event.payload);
    if (!offer) return;
    const desktop = window.jiuwenDesktop?.downloadFile;
    void executeBrowserOperation('download', offer, { desktopDownload: desktop, document }).catch(() => undefined);
  }), [client]);

  const launch = useMemo(() => {
    const entry = resolveLaunch(window.jiuwenDesktop?.launchId);
    return entryPresented ? { ...entry, completed: true } : entry;
  }, [entryPresented]);
  const requestProviders = useMemo(() => client && (() => client.request('webui.splash.providers', {})), [client]);
  const subscribePreview = useMemo(() => client && ((listener: (payload: unknown) => void) =>
    client.on(SPLASH_PLAY_EVENT, (event) => listener(event.payload))), [client]);

  if (startedApp !== app) return null;

  return (
    <WebUIProvider runtime={app.runtime} registry={app.registry} presentationCommands={app.presentationCommands}>
      <WebUIUploadContext.Provider value={uploads}>
      <WebUISplashGate launch={launch} workspacePresented={entryPresented} hint={client ? fetchStartupHint : undefined} requestProviders={requestProviders}
        workMode={workMode} subscribePreview={subscribePreview}>
        <WebUIBackgroundHost />
        <WebUIAppearanceHost defaultTitle={customerStartup?.title[i18n.language.startsWith('zh') ? 'zh' : 'en']}
          defaultIcon={customerStartup?.logo} />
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
