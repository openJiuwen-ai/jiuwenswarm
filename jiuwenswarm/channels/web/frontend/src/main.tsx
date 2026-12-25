import './i18n';
import { useLayoutEffect } from 'react';
import { reportPainted } from './features/webuiExtensionsV2/desktopStartup';
import ReactDOM from 'react-dom/client';
import { A2UIProvider } from '@a2ui/react';
import type { A2UIClientEventMessage } from '@a2ui/react';
import { injectStyles } from '@a2ui/react/styles';
import App from './App.tsx'
import { isUserLoginRoute, userWebPaths } from './auth/manager/userWebPaths';
import { UserLoginPage } from './auth/manager/UserLoginPage';
import { EnterpriseEntry } from './EnterpriseEntry.tsx'
import { BuiltinConflictModal } from './components/ConnectorMarket/SystemPluginConflictModal';
import { SkillPackInstallPlanHost } from './components/SkillPanel/SkillPackInstallPlan';
import { WebUIAppRoot } from './features/webui'
import { ShareImageExportRunner } from './features/shareImageExport'
import { openSourceSettingsPageDefinition } from './features/settings/registry/openSourceDefinition'
import { enterpriseSettingsPageDefinition } from './features/settings/registry/enterpriseDefinition';
import { isEnterprise, supportsWebUIExtensions } from './edition';
import type { SettingsRequest } from './features/settings/services/settingsContract'
import { dispatchA2UIAction } from './features/a2ui/actionBridge';
import { installDesktopLocalFilesBridge } from './features/workspace/localFilePicker';
import { applySavedAppearancePreferences } from './features/settings/modules/appearance/appearancePreferences';
import './styles/foundation.css'
import './styles/themes/default/light.css'
import './index.css'
import './features/a2ui/a2ui.css'
import { PresentationWindow } from './features/webui/presentation/PresentationWindow.tsx';
import { WebUIExtensionRoot } from './features/webuiExtensionsV2/WebUIExtensionRoot';
import { EntryRecovery } from './features/webuiExtensionsV2/EntryRecovery';
import { beginPlaybackCheck } from './features/webuiExtensionsV2/playbackSelection';
import { readEntryPublication } from './features/webuiExtensionsV2/entryPublication';
import { readWebUIStartup, type WebUIStartup } from './features/webuiExtensionsV2/readInstalledExtensions';
import { webClient } from './services/webClient';
import { appRoutePath } from './multi-session/routing/route';

// Durable desktop drop bridge — must exist before ChatPanel mounts / effect cleanup.
installDesktopLocalFilesBridge();

// Apply saved appearance preferences (interface/code font, font size) before first render to avoid font flash.
applySavedAppearancePreferences();

function flagA2UIIconFontAvailability() {
  if (typeof document === 'undefined' || !('fonts' in document)) {
    return
  }

  const fonts = document.fonts
  const hasMaterialSymbols =
    fonts.check('20px "Material Symbols Outlined"') ||
    fonts.check('20px "Google Symbols"')

  document.documentElement.classList.toggle(
    'a2ui-material-symbols-unavailable',
    !hasMaterialSymbols
  )
}

injectStyles();
flagA2UIIconFontAvailability()
void document.fonts?.ready.then(flagA2UIIconFontAvailability)

function handleA2UIAction(message: A2UIClientEventMessage) {
  void dispatchA2UIAction(message);
}

function resolveOpenSourceSettingsRequest(request: SettingsRequest): SettingsRequest {
  return request
}

function subscribePublicationChanged(listener: () => void): () => void {
  return webClient.on('webui.publication.changed', listener);
}

function subscribeConnectionReady(listener: () => void): () => void {
  const unsubscribe = webClient.onStateChange((state) => {
    if (state === 'ready') listener();
  });
  if (webClient.getState() === 'ready') listener();
  return unsubscribe;
}

const webUIEnabled = supportsWebUIExtensions();

function Painted() {
  useLayoutEffect(reportPainted, []);
  return null;
}

function Workspace({ startup }: { startup: WebUIStartup | null }) {
  const workspace = (
    <EnterpriseEntry>
      <App
        settingsPageDefinition={isEnterprise() ? enterpriseSettingsPageDefinition : openSourceSettingsPageDefinition}
        resolveSettingsRequest={resolveOpenSourceSettingsRequest}
      />
    </EnterpriseEntry>
  );
  if (!webUIEnabled) return workspace;
  return (
    <WebUIExtensionRoot
      startup={startup}
      initialCheck={initialCheck}
      subscribePublicationChanged={subscribePublicationChanged}
      subscribeConnectionReady={subscribeConnectionReady}
    >
      <WebUIAppRoot>{workspace}</WebUIAppRoot>
    </WebUIExtensionRoot>
  );
}

const runnerQuery = new URLSearchParams(window.location.search)
const presentationWindow = webUIEnabled && runnerQuery.get('application-presentation') === '1' && !!window.jiuwenPresentation;
if (presentationWindow) {
  document.documentElement.setAttribute('data-application-presentation', '');
  document.getElementById('workswarm-neutral')?.remove();
}
const browserRunner = window.location.pathname === '/share-export-runner' && runnerQuery.get('client') === '1'
const runnerSessionId = window.location.pathname === '/share-export-runner'
  ? runnerQuery.get('session_id')?.trim() || null
  : null
const runnerJobId = window.location.pathname === '/share-export-runner'
  ? runnerQuery.get('job_id')?.trim() || null
  : null
const enterpriseLogin = isEnterprise() && isUserLoginRoute(userWebPaths().route)
const initialCheck = webUIEnabled && !presentationWindow && !browserRunner && !runnerJobId && !runnerSessionId && !enterpriseLogin
  ? beginPlaybackCheck()
  : undefined;
let extensionStartup: WebUIStartup | null = null;
try {
  // The embedded descriptor can report built-in conflicts even when WebUI extensions are disabled.
  extensionStartup = readWebUIStartup(document);
} catch (error) {
  console.error('WebUI startup descriptor could not be read', error);
}

function mountApplication(extensionStartup: WebUIStartup | null) {
  const builtinConflicts = extensionStartup?.builtin_conflicts ?? [];
  // Block before login or plugin execution. The underlying application must not be mounted.
  if (builtinConflicts.length || !webUIEnabled || browserRunner || runnerJobId || runnerSessionId) {
    document.getElementById('workswarm-neutral')?.remove();
  }

  ReactDOM.createRoot(document.getElementById('root')!).render(
    builtinConflicts.length ? <><BuiltinConflictModal issues={builtinConflicts} /><Painted /></> :
    <A2UIProvider onAction={handleA2UIAction}>
      {!webUIEnabled && <Painted />}
      {presentationWindow ? <PresentationWindow /> : browserRunner || runnerJobId || runnerSessionId ? (
        <ShareImageExportRunner
          jobId={runnerJobId}
          sessionId={runnerSessionId}
          locale={runnerQuery.get('locale')}
          client={browserRunner}
        />
      ) : enterpriseLogin ? (
        <UserLoginPage />
      ) : <Workspace startup={extensionStartup} />}
      <SkillPackInstallPlanHost />
    </A2UIProvider>,
  )
}

// The first desktop navigation can precede publication. Never infer an absent entry from a pending descriptor.
if (
  webUIEnabled &&
  !extensionStartup &&
  !presentationWindow &&
  !browserRunner &&
  !runnerJobId &&
  !runnerSessionId &&
  location.protocol !== 'file:'
) {
  void readEntryPublication(appRoutePath('/').slice(0, -1), new AbortController().signal).then(
    mountApplication,
    (error) => {
      console.error('WebUI startup is unavailable', error);
      ReactDOM.createRoot(document.getElementById('root')!).render(<EntryRecovery issue="entryUnavailable" />);
    },
  );
} else {
  mountApplication(extensionStartup);
}
