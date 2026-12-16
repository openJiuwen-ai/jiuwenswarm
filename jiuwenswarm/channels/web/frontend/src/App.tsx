import { getWorkspaceContext } from './services/nativeWorkspaceStorage';
import { resolveComposerPermissionProfile, supportsSessionPermissionControl } from './config/permissionProfiles';
import { MemoryPage } from './features/memory/MemoryPage';
import { applyMemorySnapshot, getMemoryRevision, useMemoryEnabled } from './features/memory/featureConfig';
import { gatewayFetch } from './services/gatewayFetch';
import { browserClientCapabilities } from './features/webui/client/browserClient';
import { restoredGitIdentity } from './components/ChatPanel/executionSettings';
import { hasPendingPlanApproval, HistoryRefreshQueue } from './features/historyRefreshQueue';
import { ApplicationConversationRuntimes } from './applicationPlugins/ApplicationConversationRuntimes';
import { AssetPublishHost } from './components/AssetPublishDrawer';
import { PluginReplacementDialog } from './components/ConnectorMarket/PluginReplacementDialog';
import { isEnterprise, ENTERPRISE_HIDDEN_NAV_ITEMS, PERSONAL_HIDDEN_NAV_ITEMS } from './edition';
import {
  isTeamSessionLive,
  mergeLiveTeamMessagesDuringHistory,
  retainBubblesArrivedDuringHistory,
} from './services/sessionLive';

function isAuthRequiredError(error: unknown): boolean {
  const value = error as { code?: unknown; status?: unknown; payload?: unknown } | undefined;
  if (!value) return false;
  if (value.code === 'AUTH_REQUIRED' || value.code === 'UNAUTHORIZED' || value.status === 401) {
    return true;
  }
  const payload = value.payload as { code?: unknown; status?: unknown } | undefined;
  return payload?.code === 'AUTH_REQUIRED' || payload?.status === 401;
}
function isRetryableHistoryFailure(code: string): boolean {
  return code === 'HISTORY_RESTORE_TIMEOUT'
    || code === 'INVALID_HISTORY_RESPONSE'
    || code === 'HISTORY_RESTORE_FAILED'
    || code === 'HISTORY_SNAPSHOT_CHANGED';
}
// Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

/**
 * App 主组件
 *
 * 应用主布局，整合所有组件
 */

import { useState, useCallback, useEffect, useLayoutEffect, useRef, useSyncExternalStore, Component, ReactNode, useMemo, lazy, Suspense, type CSSProperties, type PointerEvent as ReactPointerEvent } from 'react';
import { AppMarketEditorAction } from './components/AppMarketPanel/AppMarketEditorAction';
import { AppMarketPage } from './components/AppMarketPanel/AppMarketPage';
import type { AppMarketEditTarget } from './components/AppMarketPanel';
import { ChatPanel } from './components/ChatPanel';
import { normalizeComposerSkillOrder } from './components/ChatPanel/composerDraftHydrate';
import { useNativeServices } from './features/webuiExtensionsV2/useNativeServices';
import { entityServiceId, isConversationDraft, isNativeModelSelection } from './services/serviceIdentity';
import { usePromptSuggestionBox } from './hooks/usePromptSuggestionBox';
import { DesktopTextEditContextMenu } from './components/DesktopTextEditContextMenu';
import { SessionSidebar } from './components/SessionSidebar';
import { SidebarFooterProvider } from './components/SessionSidebar/SidebarFooter';
import { JiuwenMateApp } from './features/jiuwenmate/JiuwenMateApp';
import { reenterJiuwenMate } from './features/jiuwenmate/publicNav';
import type { JiuwenMateExistingPage } from './features/jiuwenmate/types';
import { SkillPanel } from './components/SkillPanel';
import { AgentManagementPanel } from './components/AgentManagementPanel';
import { WorkspacePanel } from './components/WorkspacePanel/index';
import { ApprovalsPanel } from './components/ApprovalsPanel/index';
import { useWorkspaceQuotaEnabled } from './features/workspace/useWorkspaceQuotaEnabled';
import { requestOpenWorkspaceExpand } from './features/workspace/workspaceExpandRequest';
import { TeamPanel } from './components/TeamPanel';
import { RsiPage } from './features/rsi/RsiPage';
import { ReaSetupPage } from './features/reaSetup/ReaSetupPage';
import {
  isREAPlatformSupported,
  normalizeREAEnabled,
  setREAFeatureEnabled,
  useREAFeatureEnabled,
} from './features/reaSetup/featureConfig';
import { RsiRailPeek } from './features/rsi/components/RsiRailPeek';
import { useRsiStore } from './features/rsi/rsiStore';
import { useMediaQuery } from './hooks/useResponsive';
import { useSecondarySidebarPeek, useSecondarySidebarPreference, type SecondarySidebar } from './hooks/useSecondarySidebar';
import {
  normalizeRSIEnabled,
  setRSIFeatureEnabled,
  useRSIFeatureEnabled,
} from './features/rsi/featureConfig';
import { SessionsPanel } from './components/SessionsPanel';
import CronPanel from './components/CronPanel';
import { watchCronExecutionSessions, watchCronRunUpdates } from './features/cron/cronSessionLive';
import {
  markCronOptimisticProcessing,
  shouldKeepLocalCronProcessing,
  shouldMarkCronOptimisticProcessing,
} from './features/cron/cronProcessingGuard';
import { shouldDiscoverCronActiveSessions } from './features/cron/cronActiveSessionDiscovery';
import type { CronSelectSessionOptions } from './components/CronPanel';
import { maySnapshotRelightProcessing } from './features/interruptSettleGuard';
import { mergeCronRunUserSeed } from './features/cron/cronSeedMessage';
import HeartbeatPanel from './components/HeartbeatPanel';
import { ToolPanel } from './components/ToolPanel';
import { getMaxTeamChatWidthPct } from './components/teamArea/teamPanelLayout';
import { UpdatePanel } from './components/UpdatePanel';
import type { ExternalCliInstallStatuses } from './components/ExternalCliInstallDialog';
import { PersonalContextPanel } from './components/PersonalContext';
import { LoadingSpinner, ToastStack, toast } from './components/ui';
import { SettingsPage } from './features/settings/SettingsPage';
import type { SettingsPageDefinition, SettingsSectionAccessNode } from './features/settings/registry/types';
import { usePluginSettingsCatalogWarmup } from './features/settings/registry/usePluginSettings';
import type { SettingsRequest } from './features/settings/services/settingsContract';
import {
  SETTINGS_MODULE_NAVIGATION_EVENT,
  requestSettingsModule,
  type SettingsModuleTarget,
  type SettingsNavigationTarget,
} from './features/settings/settingsNavigation';
import { ConnectorMarketPanel } from './components/ConnectorMarket';
import { LoginDialog } from './components/LoginDialog';
import { DesignerPage } from './features/designer/components/DesignerPage';
import { createDesignerConversation, submitDesignComposer } from './features/designer/designerEntry';
import type { CodeReviewTarget } from './features/code-mode/types';

import { FEATURE_APP_UPDATER_UI, FEATURE_PERSONAL_CONTEXT_UI } from './featureFlags';
import {
  beginHistoryRestore,
  fetchHistoryCursorBatch,
  HISTORY_GET_METHOD,
  mergeHistoryToolReplayItems,
  recoverSubagentToolHistory,
  type HistoryRestoreHandle,
  type HistoryHarnessReplayItem,
  type HistorySubagentReplayItem,
  type HistoryToolReplayItem,
  type FetchHistoryCursorBatchResult,
  type HistoryRestoreFailure,
} from './features/historyRestore';
import {
  canApplyHistoryCursorBatch,
  prefetchHistoryBatches,
} from './features/historyPagination';
import { isPlanWireMode, resolvePlanWireMode, stripPlanSuffix } from './features/planMode/wireMode';
import { commitSessionMode, type SessionModeCommitOutcome } from './features/sessionMode/commitSessionMode';
import { canSwitchSessionModeInPlace } from './features/sessionMode/inPlaceModeSwitch';
import { isPromptSubmitInFlight, queueActionAfterModeCommit } from './features/sessionMode/modeSwitchGate';
import {
  rememberSessionExecutionMode,
  sessionExecutionMode,
} from './features/sessionMode/sessionExecutionMode';
import { getWebTransport } from './utils/env';
import { resolveRestoredPlanActive, enforceSwarmflowPlanPrecedence } from './features/planMode/planModeGate';
import { queueOrAddGoalObjectiveMessage } from './features/goalPendingObjectiveBubble';
import {
  normalizeToolCallPayload,
  normalizeToolResultPayload,
} from './features/tool-events/toolEventNormalizer';
import { readAgentTemplateName } from './features/agentIdentity';
import { normalizeTeamLeaderIdentity } from './features/teamLeaderIdentity';
import { normalizeTeamGroupIdentity } from './features/teamGroupIdentity';
import { useWebSocket, mergePersistedGoalCompletionMessages, resolveOutgoingMode, stampGoalObjectiveMessages, useResponsiveLayout, useResponsivePanelResize } from './hooks';
import { nativeConnections, webClient, webRequest } from './services/webClient';
import { attachTeamSession, resetTeamAttachments } from './services/teamAttach';
import type { WorkflowRun } from './components/teamArea/workflowTypes';
import { useTeamPanelState } from './features/teamPanelState';
import { useSingleAgentPanelState } from './features/singleAgentPanelState';
import {
  adoptConversationPanelState,
  getWebUIPluginPanelTabsStore,
  resetDraftConversationPanelState,
  setConversationPanelExpanded,
} from './features/webui/react/pluginPanelTabsStore';
import { useDesktopBrowserAutoOpen } from './features/desktopBrowserFile';
import { useBrowserAgentActivity } from './features/browserAgentActivity';
import {
  WebUISlotProvider,
  WebUIPageHost,
  useWebUIPanels,
  type WebUIPageTarget,
  type WebUIStyleOverrides,
} from './features/webui';
import {
  applyBrowserDisplaySettings,
  browserDisplayRevision,
  useDesktopBrowserHeadless,
} from './features/desktopBrowserDisplay';
import {
  AgentMode,
  MediaItem,
  type ChatInputProvenance,
  type ChatSendOptions,
  UserAnswer,
  ModelEntry,
  type MessageForkPoint,
  type ModelSelection,
  type Session,
  type WebError,
} from './types';
import { parseModelGroups, parseModelSelection } from './features/settings/modules/models/modelGroupAdapters';
import { isModelCatalogPending, resolveAvailableModelSelection } from './stores/sessionStore';
import { getWorkspaceModeRevision } from './stores/workspaceStore';
import type { ProjectInfo, WorkMode } from './features/workspace/projectTypes';
import { isDefaultInputProject } from './components/ChatPanel/projectSelection';
import {
  EXTERNAL_CLI_AGENT_KINDS,
  type ExternalCliAgentKind,
  type ExternalCliDependencyInstallStatus,
  type ExternalCliDetectResult,
  type ExternalCliPendingChoice,
} from './components/ExternalCliAgentsSection';
import {
  loadExternalCliPendingChoices,
  persistExternalCliPendingChoices,
} from './features/settings/modules/agent/externalCliInstallState';
import {
  ensureSessionRuntimes,
  useSessionStore,
  useChatStore,
  useTodoStore,
  useGoalStore,
  useHarnessStore,
  usePlanStore,
  useWorkspaceStore,
  useCronStore,
  useSubagentStore,
  usePersonalContextStore,
  useTeamSelectorStore,
} from './stores';
import { useAuthStore } from './stores/authStore';
import { readSessionPermissionSelection } from './stores/sessionStore';
import { useChatRoute } from './multi-session/routing/useChatRoute';
import {
  alignDesignModelGate,
  designSessionPendingRestore,
  getDesignModelGate,
  publishDesignModelGate,
  shouldHoldDesignModelDefault,
  subscribeDesignModelGate,
} from './features/designer/designSessionModelRestore';
import { chatRoutePath, type ChatRoute } from './multi-session/routing/route';
import { ApplicationPresentationHost } from './features/webui/presentation/ApplicationPresentationHost';
import { useWebUIPagePublication } from './features/webuiExtensionsV2/WebUIExtensionRoot';
import type { PresentationConversation } from './features/webui/presentation/protocol';
import { ConversationSidebar, type NewConversationOptions } from './multi-session/sidebar/ConversationSidebar';
import {
  NEW_CONVERSATION_ID,
  createConversationTitle,
  isConversationMissing,
  registerCreatedConversation,
  forgetCreatedConversation,
  moveConversationDraft,
  resolveNewConversationEntrySettings,
  resetNewConversationRuntime,
} from './multi-session/state/newConversationLifecycle';
import { resolveNewConversationProjectDir } from './multi-session/state/newConversationProject';
import { clearAttachmentDrafts } from './features/sessionAssets/attachmentDraftRegistry';
import { clearQueuedDesktopLocalFiles } from './features/workspace/localFilePicker';
import { toDisplaySessionTitle } from './utils/documentMessage';
import {
  getHiddenNavItemsForPlatform,
  resolveFrontendPlatform,
  resolveRuntimeOS,
  type SidebarNavKey,
} from './utils/frontendPlatform';
import {
  createConversationSession,
  isWorkspaceQuotaError,
  parsePersistSessionCommand,
} from './multi-session/state/createConversationSession';
import { NoticeDialog } from './multi-session/dialogs/Dialogs';
import {
  resolvePendingPreviousSession,
  type PendingPreviousSession,
} from './multi-session/state/newConversationPreviousSession';
import { useTranslation } from 'react-i18next';
import {
  normalizeSubagentActivityEvent,
  normalizeSubagentStatusEvent,
  normalizeSubagentWaitResults,
} from './features/subagent/subagentNormalizer';
import {
  normalizeA2UIEnabled,
  setA2UIFeatureEnabled,
} from './features/a2ui/featureConfig';
import {
  buildA2UIClientEventContent,
  setA2UIActionHandler,
} from './features/a2ui/actionBridge';
import { setMcpAppMessageHandler } from './features/mcpApps/mcpAppContext';
import { executeDesktopSave } from './utils/desktopSave';
import { restoreSessionEquipment } from './utils/enabledExtensions';
import { generateUuidV4 } from './utils/uuid';
import { ApplicationPluginOutlet } from './applicationPlugins/ApplicationPluginOutlet';
import { enabledApplicationPlugins } from './applicationPlugins/manifest';
import { useApplicationPlugins } from './applicationPlugins/useApplicationPlugins';
import type { ApplicationPluginNavKey } from './applicationPlugins/types';
import {
  findShareImageJobForSession,
  fetchShareImageJobStatus,
  forgetPendingShareImageJob,
  readPendingShareImageJobId,
  readShareImageJobResponse,
  rememberPendingShareImageJob,
  resumeBrowserShareImageJob,
  waitForShareImageJobTransfer,
  startShareImageJobDownload,
  type ShareImageExportJobStatus,
} from './features/shareImageJob';
import { cancelShareImageJobForClosedTab, openShareImageExportTab } from './features/shareImageBrowserExport';
import {
  ModelSetupGuide,
  type ModelSetupGuideStep,
} from './features/modelSetupGuide/ModelSetupGuide';
import { isSetupGuideEnabled } from './features/modelSetupGuide/modelSetupGuideState';
import { isTeamAgentMode } from './features/planMode/wireMode';
import {
  SingleAgentSurface,
  type ChatSurfaceView,
} from './features/trajectory/SingleAgentSurface';
import { usePluginTrajectorySelection } from './features/trajectory/usePluginTrajectorySelection';
import {
  shouldInsetTrajectoryForFloatingTasks,
  trajectoryComposerClearance,
  type TrajectoryComposerPolicy,
} from './features/trajectory/trajectoryLayout';
import {
  normalizeTrajectoryDiagnosisEnabled,
  setTrajectoryDiagnosisEnabled,
  useTrajectoryDiagnosisEnabled,
} from './features/trajectory/diagnosis/diagnosisFeatureConfig';
import './App.css';
import { setComfyuiWorkflowEnabled } from './features/designer/comfyuiFeatureConfig';
import { setTeamOrganizationUiEnabled } from './features/teamOrganization/featureConfig';
import { organizationOwnerStopTarget } from './features/teamOrganization/conversation';
import {
  isOrganizationOwnerStopped,
  organizationOwnerStateRevision,
  setOrganizationOwnerStopped,
} from './features/teamOrganization/processing';
import {
  normalizeTeamBootstrapMode,
  resolveNewSessionBootstrapMode,
  resolveNewSessionDispatchMode,
  resolveRestoredTeamDispatchMode,
  setTeamScheduledDispatchEnabled,
} from './features/teamDispatch/featureConfig';

const LazyTrajectoryAnalysisPage = lazy(async () => {
  const module = await import('./features/trajectory/TrajectoryAnalysisPage');
  return { default: module.TrajectoryAnalysisPage };
});
const CHAT_PANEL_DEFAULT_WIDTH_PCT = 33.33;
const CHAT_PANEL_MIN_WIDTH_PCT = 20;
const CHAT_PANEL_MAX_WIDTH_PCT = 70;

type ChatPanelResizeDrag = {
  pointerId: number;
  startX: number;
  startPct: number;
  containerWidth: number;
};

const PREVIEW_MODEL_SETUP_GUIDE = import.meta.env.DEV
  && new URLSearchParams(window.location.search).get('modelSetupGuide') === '1';

function shouldPreviewModelSetupGuide(): boolean {
  return PREVIEW_MODEL_SETUP_GUIDE;
}

function normalizeConfigBoolean(value: unknown): boolean {
  if (typeof value === 'boolean') {
    return value;
  }
  return ['1', 'true', 'yes', 'on', 'enabled'].includes(
    String(value ?? '').trim().toLowerCase(),
  );
}

const rightPanelWebUIStyles: WebUIStyleOverrides = {
  Panel: { className: 'flex min-h-0 min-w-0 w-full flex-1 flex-col overflow-auto p-3' },
};

type MainNavKey = SidebarNavKey | 'connectorMarket' | 'webui' | ApplicationPluginNavKey;

type LoadedHistoryBatch = {
  batchSeq: number;
  requestCursor: string | null;
  nextCursor: string | null;
  hasMore: boolean;
  result: FetchHistoryCursorBatchResult;
};

function isSameModelSelection(left: ModelSelection, right: ModelSelection): boolean {
  return left.type === right.type
    && left.id === right.id
    && (left.type !== 'model_group' || left.route_id === right.route_id);
}

/** Restore session model_selection; replace deleted groups with the catalog fallback (#5424). */
function restoreSessionModelSelection(
  sessionId: string,
  modelSelection: unknown,
  modelName?: string | null,
): void {
  const store = useSessionStore.getState();
  const service = nativeConnections.serviceFor(sessionId);
  const models = service?.models ?? store.chatAvailableModels;
  const groups = service?.modelGroups ?? store.availableModelGroups;
  const restoredSelection = parseModelSelection(modelSelection);
  if (restoredSelection) {
    // Catalog often arrives after session.get_metadata on refresh (#5860). Keep the
    // server selection until models.list is ready; do not clear or write back yet.
    if (isModelCatalogPending(models, groups)) {
      store.setSelectedModelSelection(sessionId, restoredSelection);
      return;
    }
    const resolved = resolveAvailableModelSelection(
      restoredSelection,
      models,
      groups,
    );
    if (!resolved) {
      store.setSelectedModelSelection(sessionId, null);
      return;
    }
    store.setSelectedModelSelection(sessionId, resolved);
    if (!isSameModelSelection(restoredSelection, resolved)) {
      void webRequest('session.selection.set', {
        session_id: sessionId,
        model_selection: resolved,
      }).catch(() => {
        // ChatModelSelector will retry when the session is active.
      });
    }
    return;
  }
  if (modelName) {
    store.setSelectedModelName(sessionId, modelName);
  }
}

function getWorkContextForSession(sessionId: string): {
  project_id?: string;
  project_dir?: string;
  work_mode?: WorkMode;
} {
  const sessionState = useSessionStore.getState();
  const workspaceState = useWorkspaceStore.getState();
  const session =
    sessionState.currentSession?.session_id === sessionId
      ? sessionState.currentSession
      : sessionState.sessions.find((item) => item.session_id === sessionId);
  const candidateProject = workspaceState.selectedProject;
  const selectedProject = candidateProject && entityServiceId(candidateProject.project_id) === entityServiceId(sessionId)
    ? candidateProject : null;

  // work_mode 取值顺序与 hooks/useWebSocket.ts 的 getSessionWorkMode 一致：
  // session → selectedProject → 全局 workMode。用 .trim() 过滤空白而非纯 falsy
  // 短路：session.work_mode 存在但为空串时，旧逻辑会 fallback 到全局，把 code
  // profile 的会话路由成 work（profile 由 resolvePlanWireMode 拼进 mode 字段，
  // 错位会被后端按 work 解析）。trim 后空串/纯空白视为未设置，才继续往上游找。
  // 三处来源都是 WorkMode（'work' | 'code'），trim 仅滤空白不改语义，收窄回 WorkMode。
  const work_mode = (
    session?.work_mode?.trim()
    || selectedProject?.work_mode?.trim()
    || workspaceState.workMode
  ) as WorkMode | undefined;

  return {
    project_id: session?.project_id || selectedProject?.project_id || undefined,
    project_dir: session?.project_dir || selectedProject?.project_dir || undefined,
    work_mode,
  };
}

/** The project a new conversation's cards come from: the selected one, with the default project as the global page. */
function newConversationTopicProjectId(selectedProject: ProjectInfo | null): string | null {
  return selectedProject && !isDefaultInputProject(selectedProject) ? selectedProject.project_id : null;
}

function requestForDraft(draftId: string, useHostRequest: typeof webRequest): typeof webRequest {
  if (!nativeConnections.getSnapshot().defaultConnection) return useHostRequest;
  return (method, params, options) => nativeConnections.request(method, params, options, entityServiceId(draftId));
}

function sessionContextChanged(sessionId: string, localEpoch: number, workspace: ReturnType<typeof getWorkspaceContext>): boolean {
  const service = nativeConnections.serviceFor(sessionId);
  return workspace !== getWorkspaceContext() || !nativeConnections.isCurrent(sessionId) || ((!service || service.transport === 'local')
    && localEpoch !== browserClientCapabilities.getEpoch());
}

function clearTeamRuntimeState(sessionId: string): void {
  const sessionStore = useSessionStore.getState();
  sessionStore.setTeamMembers(sessionId, []);
  sessionStore.setTeamDepartedMembers(sessionId, []);
  sessionStore.setTeamTaskEvents(sessionId, []);
  sessionStore.setTeamTasks(sessionId, []);
  sessionStore.setTeamMemberExecutionEvents(sessionId, []);
  sessionStore.clearAllTeamMemberContextCompressionStatus(sessionId);
  sessionStore.setTeamHistoryMessages(sessionId, []);
  sessionStore.setTeamHumanShareCommands(sessionId, []);
}

// An unsent message goes back into the composer, which shows it only when told.
function restoreUnsentInput(sessionId: string, content: string): void {
  useChatStore.getState().setInputValue(sessionId, content);
  window.dispatchEvent(new CustomEvent('chat-input-sync', { detail: { sessionId, value: content } }));
}

function waitForNextPaint(): Promise<void> {
  return new Promise((resolve) => {
    requestAnimationFrame(() => resolve());
  });
}

// 错误边界组件
interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
}

class ErrorBoundary extends Component<
  { children: ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: ReactNode }) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    console.error('React Error:', error, errorInfo);
  }

  render() {
    if (this.state.hasError) {
      return <ErrorFallback error={this.state.error} />;
    }
    return this.props.children;
  }
}

function ErrorFallback({ error }: { error: Error | null }) {
  const { t } = useTranslation();
  return (
    <div className="flex items-center justify-center h-screen bg-bg text-text p-8" data-testid="app-error-fallback">
      <div className="max-w-2xl card" data-testid="app-error-fallback-card">
        <h1 className="text-2xl font-bold text-danger mb-4" data-testid="app-error-fallback-title">
          {t('app.errorTitle')}
        </h1>
        <p className="text-text-muted mb-4" data-testid="app-error-fallback-message">
          {error?.message || t('app.unknownError')}
        </p>
        <pre
          className="bg-secondary p-4 rounded-lg text-sm overflow-auto max-h-64 font-mono"
          data-testid="app-error-fallback-stack"
        >
          {error?.stack}
        </pre>
        <button
          onClick={() => window.location.reload()}
          className="btn primary mt-4"
          data-testid="app-error-fallback-reload"
        >
          {t('app.reload')}
        </button>
      </div>
    </div>
  );
}

const SHARE_IMAGE_EXPORT_POLL_MS = 500;
const SHARE_IMAGE_EXPORT_MAX_QUERY_FAILURES = 3;
const SHARE_IMAGE_EXPORT_ERROR_KEYS: Record<string, string> = {
  share_export_popup_blocked: 'share.popupBlocked',
  share_export_tab_closed: 'share.browserTabClosed',
  share_export_download_start_timeout: 'share.downloadStartFailed',
  share_export_download_interrupted: 'share.downloadInterrupted',
  share_export_status_timeout: 'share.statusTimeout',
};

function shareImageExportErrorKey(error: unknown): string {
  const message = error instanceof Error ? error.message : '';
  const key = SHARE_IMAGE_EXPORT_ERROR_KEYS[message];
  return typeof key === 'string' ? key : 'share.exportFailed';
}

async function saveShareImageJob(jobId: string, filename: string): Promise<boolean> {
  const downloadUrl = `/share-api/jobs/${encodeURIComponent(jobId)}/download`;
  const desktopDownload = window.pywebview?.api?.download_file;
  if (desktopDownload) {
    const outcome = await executeDesktopSave(() => desktopDownload(downloadUrl, filename));
    if (outcome === 'failed') throw new Error('share_desktop_save_failed');
    return outcome === 'saved';
  }
  if (!window.pywebview) {
    const response = await gatewayFetch(downloadUrl, { method: 'HEAD', cache: 'no-store' });
    if (!response.ok) {
      throw new Error(`share_export_download_http_${response.status}`);
    }
    const anchor = document.createElement('a');
    anchor.href = downloadUrl;
    anchor.download = filename;
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    return true;
  }
  throw new Error('share_desktop_download_unavailable');
}

async function waitForShareImageJob(
  initialStatus: ShareImageExportJobStatus,
  isCurrentMonitor: () => boolean,
  onStatus: (status: ShareImageExportJobStatus) => Promise<ShareImageExportJobStatus>,
  onQueryInterrupted: () => void,
): Promise<ShareImageExportJobStatus | null> {
  let status = await onStatus(initialStatus);
  let queryFailures = 0;
  while (status.state === 'queued' || status.state === 'running') {
    if (!isCurrentMonitor()) return null;
    await new Promise(resolve => window.setTimeout(resolve, SHARE_IMAGE_EXPORT_POLL_MS));
    try {
      status = await fetchShareImageJobStatus(status.job_id);
      status = await onStatus(status);
      queryFailures = 0;
    } catch (error) {
      if (!(error instanceof TypeError) && !(error instanceof Error && error.message === 'share_export_status_timeout')) throw error;
      if (++queryFailures >= SHARE_IMAGE_EXPORT_MAX_QUERY_FAILURES) throw new Error('share_export_status_timeout');
      onQueryInterrupted();
      continue;
    }
  }
  return isCurrentMonitor() ? status : null;
}

function getClientRequestContextSnapshot(): string {
  // 首份声明到达时 epoch 不变（configure 初始分支不换代），若不把 hasDeclarations
  // 计入快照，依赖它的恢复 effect 不会重跑：登录回跳后首屏请求被拒一次就停在空白，
  // 只能等用户手动刷新。把声明状态纳入快照，声明落地即自动重试。
  return `${browserClientCapabilities.getEpoch()}:${browserClientCapabilities.isChanging()}:${browserClientCapabilities.isUnavailable()}:${browserClientCapabilities.hasDeclarations()}`;
}

/** 首屏首个客户端能力快照的等待上限，仅用于请求已失败后的补偿重试。 */
const FIRST_DECLARATION_WAIT_MS = 3000;

/** 首个客户端能力快照到达前的 config.get 补偿重试间隔；窗口保持短，真实错误尽快上屏。 */
const CONFIG_RETRY_DELAYS_MS = [500, 1000, 2000];

/**
 * 等待首个客户端能力快照：快照到达后插件的请求凭证才会注入。
 * 已经到达或等待超时都立即返回，不阻塞不支持能力快照的后端。
 */
function waitForFirstDeclarations(timeoutMs = FIRST_DECLARATION_WAIT_MS): Promise<boolean> {
  const host = browserClientCapabilities;
  if (host.hasDeclarations()) return Promise.resolve(true);
  return new Promise((resolve) => {
    let timerId = 0;
    let settled = false;
    const finish = (value: boolean) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timerId);
      unsubscribe();
      resolve(value);
    };
    const unsubscribe = host.subscribe((change) => {
      if (change.phase === 'ready' && host.hasDeclarations()) finish(true);
    });
    // 快照可能在判空与订阅之间到达，订阅后补检一次，避免错过通知白等满超时。
    if (host.hasDeclarations()) finish(true);
    else timerId = window.setTimeout(() => finish(host.hasDeclarations()), timeoutMs);
  });
}

/** 声明快照可能因登录回跳、插件重载等原因晚到（实测可接近 8s），恢复请求最多等这么久。 */
const CLIENT_CONTEXT_DECLARATION_WAIT_MS = 9000;
/** 声明已到达但首包仍被拒时，给绑定落地留一次重试机会。 */
const CLIENT_CONTEXT_AUTH_RETRY_MS = 300;

/**
 * 历史恢复结果仍是“空/超时”时的自动重试间隔与次数。
 * 登录回跳、断线重连期间网关会丢弃没有连上 ws 的回复（日志可见
 * “has no connected ws, dropping msg”），前端表现为首批 history 永远等不到数据，
 * 只能靠手动刷新重新建连；这里做有限次自动重拉，把人工刷新变成自动恢复。
 */
const HISTORY_AUTO_RETRY_DELAY_MS = 800;
const HISTORY_AUTO_RETRY_LIMIT = 2;

/**
 * 首屏或刚重连时插件会拒绝还没有注入请求凭证的请求（AUTH_REQUIRED），
 * 这属于客户端能力快照尚未落地的初始化竞态：
 *   - 没收到声明：等它到达（最多 9s）后重发，期间保持“恢复中”而不是报失败；
 *   - 声明刚到仍被拒：给绑定落地留一次短暂重试。
 * 等完仍失败才把真实错误上抛，避免把一次性的时序问题渲染成“恢复会话失败”。
 */
async function requestWithClientContextRetry<T = unknown>(
  request: <R = unknown>(method: string, params?: Record<string, unknown>) => Promise<R>,
  method: string,
  params?: Record<string, unknown>,
  shouldAbort?: () => boolean,
): Promise<T> {
  let authRetried = false;
  for (;;) {
    try {
      return await request<T>(method, params);
    } catch (error) {
      if (shouldAbort?.()) throw error;
      if (!isAuthRequiredError(error) && browserClientCapabilities.hasDeclarations()) throw error;
      if (!browserClientCapabilities.hasDeclarations()) {
        const ready = await waitForFirstDeclarations(CLIENT_CONTEXT_DECLARATION_WAIT_MS);
        if (shouldAbort?.()) throw error;
        if (!ready && !browserClientCapabilities.hasDeclarations()) throw error;
        continue;
      }
      if (authRetried) throw error;
      authRetried = true;
      await new Promise((resolve) => window.setTimeout(resolve, CLIENT_CONTEXT_AUTH_RETRY_MS));
    }
  }
}

/** 后端重启/断连窗口内不要把配置拉取失败渲染成配置错误。 */
function isBackendRestartWindow(isConnected: boolean, restartModalOpen: boolean): boolean {
  return !isConnected || restartModalOpen || browserClientCapabilities.isAwaitingDeclarations();
}

function AppContent({
  settingsPageDefinition,
  resolveSettingsRequest,
}: {
  settingsPageDefinition: SettingsPageDefinition;
  resolveSettingsRequest: (openSourceRequest: SettingsRequest) => SettingsRequest;
}) {
  const { t, i18n } = useTranslation();
  const { route, navigate } = useChatRoute();
  const nativeWorkspace = useNativeServices();
  const requestedServiceId = route.kind === 'chat-new' ? route.serviceId : undefined;
  const draftServiceId = requestedServiceId ?? nativeWorkspace.defaultConnection;
  const routeDraftId = nativeConnections.defaultDraft(draftServiceId);
  const tRef = useRef(t);
  // 优先使用存储的会话 ID，避免每次刷新创建新会话
  const [sessionId, setSessionId] = useState<string>(() => {
    if (route.kind === 'chat-session' && nativeConnections.isCurrent(route.sessionId)) return route.sessionId;
    return routeDraftId;
  });
  const [chatSurfaceViews, setChatSurfaceViews] = useState<Record<string, ChatSurfaceView>>({});
  // Whether the composer kept available on the trajectory view is collapsed to
  // watch-only, per session, alongside which view that session last showed.
  const [trajectoryComposerCollapsed, setTrajectoryComposerCollapsed] = useState<Record<string, boolean>>({});
  const [trajectoryComposerHeight, setTrajectoryComposerHeight] = useState(0);
  const [diagnosisComposerPolicy, setDiagnosisComposerPolicy] = useState<TrajectoryComposerPolicy>('available');
  const [chatWelcomeVariant, setChatWelcomeVariant] = useState<'group-create' | null>(null);
  const [diagnosisUiRequested, setDiagnosisUiRequested] = useState(false);

  const [activeNav, setActiveNav] = useState<MainNavKey>('chat');
  const [isJiuwenMate, setIsJiuwenMate] = useState(() => {
    if (isEnterprise()) return false;
    try {
      return window.localStorage.getItem('jiuwenswarm:jiuwenmate-mode') === 'true';
    } catch {
      return false;
    }
  });
  useEffect(() => {
    if (isEnterprise()) return;
    try {
      window.localStorage.setItem('jiuwenswarm:jiuwenmate-mode', String(isJiuwenMate));
    } catch {
      // Keep the mode switch usable when browser storage is unavailable.
    }
  }, [isJiuwenMate]);
  const openInstalledExpertRef = useRef<(packageName: string) => void>(() => {});
  const [webUIPage, setWebUIPage] = useState<WebUIPageTarget | null>(null);
  const memoryEnabled = useMemoryEnabled();
  const masterEnabled = usePersonalContextStore(
    (s) => s.config.collection_enabled || s.config.agent_use_enabled,
  );
  const loadPersonalContextConfig = usePersonalContextStore((s) => s.loadConfig);
  const [serverConfig, setServerConfig] = useState<Record<string, unknown> | null>(null);
  const [permissionDrafts, renderPermissionDrafts] = useState<
    Record<string, { profile: import('./types').Permission; revision: number | null }>
  >({});
  const permissionDraftsRef = useRef(permissionDrafts);
  const setPermissionDrafts = useCallback((update: (drafts: typeof permissionDrafts) => typeof permissionDrafts) => {
    const drafts = update(permissionDraftsRef.current);
    permissionDraftsRef.current = drafts;
    renderPermissionDrafts(drafts);
  }, []);
  const savedPermission = useSessionStore((state) => state.runtimes[sessionId]?.permissionSelection);
  const canControlPermission = supportsSessionPermissionControl(isEnterprise(), getWebTransport());
  const httpReadOnly = !isEnterprise() && !canControlPermission && !isConversationDraft(sessionId);
  const pendingPermission = permissionDrafts[sessionId];
  const permissionDraft = pendingPermission && (
    savedPermission?.profile !== pendingPermission.profile
    || (savedPermission?.revision ?? -1) <= (pendingPermission.revision ?? -1)
  ) ? pendingPermission : undefined;
  const composerPermissionProfile = permissionDraft?.profile ?? savedPermission?.profile
    ?? (isConversationDraft(sessionId) || (savedPermission === null && serverConfig)
      ? resolveComposerPermissionProfile(serverConfig)
      : null);
  useEffect(() => {
    if (!pendingPermission || permissionDraft) return;
    setPermissionDrafts((drafts) => {
      if (drafts[sessionId] !== pendingPermission) return drafts;
      const { [sessionId]: _settled, ...remaining } = drafts;
      return remaining;
    });
  }, [pendingPermission, permissionDraft, sessionId, setPermissionDrafts]);
  const trajectoryDiagnosisEnabled = useTrajectoryDiagnosisEnabled();
  const [configError, setConfigError] = useState<string | null>(null);
  const [initialDataLoaded, setInitialDataLoaded] = useState(false);
  useWebUIPagePublication(activeNav === 'webui' && webUIPage
    ? JSON.stringify([activeNav, webUIPage.packageId, webUIPage.slotId, webUIPage.instanceKey])
    : activeNav, initialDataLoaded);
  const clientRequestContext = useSyncExternalStore(
    browserClientCapabilities.subscribe,
    getClientRequestContextSnapshot,
    getClientRequestContextSnapshot,
  );
  const clientRequestContextReady = !browserClientCapabilities.isChanging() && !browserClientCapabilities.isUnavailable();
  const [restartModalOpen, setRestartModalOpen] = useState(false);
  const [restartSuccess, setRestartSuccess] = useState(false);
  const [exportingShareSessionIds, setExportingShareSessionIds] = useState<ReadonlySet<string>>(() => new Set());
  const [shareExportProgress, setShareExportProgress] = useState<Record<string, string>>({});
  const [waitingShareExportSessionIds, setWaitingShareExportSessionIds] = useState<ReadonlySet<string>>(() => new Set());
  const waitingBrowserExportsRef = useRef(new Map<string, { status: ShareImageExportJobStatus; locale: string }>());
  const browserExportTabsRef = useRef(new Map<string, Window>());
  const [restartSeenDisconnect, setRestartSeenDisconnect] = useState(false);
  const [appliedWithoutRestart, setAppliedWithoutRestart] = useState(false);
  const [saveToastVisible, setSaveToastVisible] = useState(false);
  const [authToastVisible, setAuthToastVisible] = useState(false);
  const [securityAlertVisible, setSecurityAlertVisible] = useState(false);
  const [securityAlertContent, setSecurityAlertContent] = useState('');
  /** 新建会话失败提示（配额满等）：配额场景带「空间/申请扩容」超链接与申请扩容按钮。 */
  const [createErrorNotice, setCreateErrorNotice] = useState<{
    title: string;
    message?: string;
    kind?: 'quota' | 'generic';
  } | null>(null);
  const [externalCliInstallStatuses, setExternalCliInstallStatuses] = useState<ExternalCliInstallStatuses>({});
  const [hasVisitedAgents, setHasVisitedAgents] = useState(false);
  const [agentManagementNavigationRequest, setAgentManagementNavigationRequest] = useState<{
    target: 'agent' | 'group';
    requestId: number;
  } | null>(null);
  // Deferred CLI agent choices held here (not inside Settings) so they survive
  // leaving/returning to Settings and a full page refresh while an install runs.
  const [externalCliPendingChoices, setExternalCliPendingChoices] =
    useState<Partial<Record<ExternalCliAgentKind, ExternalCliPendingChoice>>>(loadExternalCliPendingChoices);
  // Latest CLI detect results, also held at the App layer so returning to the
  // Settings page shows the previous status instead of flashing "not checked".
  const [externalCliDetectResults, setExternalCliDetectResults] =
    useState<Partial<Record<ExternalCliAgentKind, ExternalCliDetectResult>>>({});
  const [hasVisitedSkills, setHasVisitedSkills] = useState(false);
  const [hasVisitedPersonalContext, setHasVisitedPersonalContext] = useState(false);
  const [requestedSettingsNavigation, setRequestedSettingsNavigation] = useState<SettingsNavigationTarget | null>(null);
  const {
    isMobile,
    isToolPanelAutoHideViewport,
    toolPanelHidden,
    setToolPanelHidden,
  } = useResponsiveLayout();

  const [secondarySidebarCollapsed, setSecondarySidebarCollapsed] = useSecondarySidebarPreference();
  const [designSidebarCollapsed, setDesignSidebarCollapsed] = useState(true);
  const {
    target: sidebarPeek,
    open: openSidebarPeek,
    hover: hoverSidebarPeek,
    close: closeSidebarPeek,
    surfaceProps: peekSurfaceProps,
  } = useSecondarySidebarPeek();
  const isSettingsNarrowViewport = useMediaQuery('(max-width: 640px)');
  const isRsiNarrowViewport = useMediaQuery('(max-width: 1250px)');
  const rsiHasExperiments = useRsiStore((s) => s.list.length > 0);
  const rsiListKnownEmpty = useRsiStore((s) => s.listLoadedOnce && s.list.length === 0);
  const webUITaskPageVisible = activeNav === 'webui' && webUIPage?.slotId === 'task.function.main';

  const [modelSetupGuideStep, setModelSetupGuideStep] = useState<ModelSetupGuideStep | null>(null);
  // peek 内点击“新建实验”时递增：跳转实验页后自动打开创建对话框；handleNavigate 统一归零防重挂载误触发
  const [rsiOpenCreateNonce, setRsiOpenCreateNonce] = useState(0);
  const [composerFocusNonce, setComposerFocusNonce] = useState(0);
  const [missingSessionId, setMissingSessionId] = useState<string | null>(null);
  const startupUpdateCheckRef = useRef(false);
  const modelSetupGuideEvaluatedRef = useRef(false);

  useEffect(() => {
    tRef.current = t;
  }, [t]);

  const designModelGate = useSyncExternalStore(
    subscribeDesignModelGate,
    getDesignModelGate,
    getDesignModelGate,
  );

  useLayoutEffect(() => {
    const pendingSessionId = designSessionPendingRestore(
      route.kind,
      route.kind === 'design-project' ? route.sessionId : null,
      NEW_CONVERSATION_ID,
    );
    publishDesignModelGate(alignDesignModelGate(getDesignModelGate(), pendingSessionId));
  }, [route]);

  useEffect(() => {
    if (activeNav === 'chat') {
      // A shared model_name matches the first catalogue row. Wait for the
      // design session's saved id before that fallback can write it.
      if (shouldHoldDesignModelDefault(getDesignModelGate(), sessionId)) return;
      if (isConversationDraft(sessionId) && nativeConnections.modelMenuSources(sessionId).length) return;
      const store = useSessionStore.getState();
      const service = nativeConnections.serviceFor(sessionId);
      const defaultModelName = service ? service.defaultModel : store.defaultModelName;
      if (!defaultModelName) return;
      const runtime = store.ensureRuntime(sessionId);
      if (!runtime.selectedModelName && !runtime.selectedModelSelection) {
        store.setSelectedModelName(sessionId, defaultModelName);
      }
    }
  }, [activeNav, designModelGate, sessionId]);

  useEffect(() => {
    if (!FEATURE_APP_UPDATER_UI && activeNav === 'updatepanel') {
      setActiveNav('chat');
    }
  }, [activeNav]);

  useEffect(() => {
    if (!FEATURE_PERSONAL_CONTEXT_UI && (activeNav === 'personalContext' || activeNav === 'personalContextSettings')) {
      setActiveNav('chat');
    }
  }, [activeNav]);

  useEffect(() => {
    if ((!masterEnabled && activeNav === 'personalContext') || (!memoryEnabled && activeNav === 'memory')) {
      setActiveNav('chat');
    }
  }, [activeNav, masterEnabled, memoryEnabled]);

  useEffect(() => {
    const handler = (e: Event) => {
      const nav = (e as CustomEvent<MainNavKey>).detail;
      if (nav) setActiveNav(nav);
    };
    window.addEventListener('jiuwen:nav', handler);
    return () => window.removeEventListener('jiuwen:nav', handler);
  }, []);

  useEffect(() => {
    if (isJiuwenMate) return;
    const handler = (event: Event) => {
      const target = (event as CustomEvent<SettingsModuleTarget | SettingsNavigationTarget>).detail;
      setRequestedSettingsNavigation(typeof target === 'string' ? { moduleId: target } : target);
      setActiveNav('settings');
    };
    window.addEventListener(SETTINGS_MODULE_NAVIGATION_EVENT, handler);
    return () => window.removeEventListener(SETTINGS_MODULE_NAVIGATION_EVENT, handler);
  }, [isJiuwenMate]);

  const restartAutoCloseTimerRef = useRef<number | null>(null);
  const saveToastTimerRef = useRef<number | null>(null);
  const authToastTimerRef = useRef<number | null>(null);
  const settingsHasChangesRef = useRef(false);
  const [historyLoadingMore, setHistoryLoadingMore] = useState(false);
  const [historyPrepending, setHistoryPrepending] = useState(false);
  const [historyRetrySessions, setHistoryRetrySessions] = useState<ReadonlySet<string>>(
    () => new Set()
  );
  /** 仅用于强制重跑「首屏 history」effect：从会话列表恢复时若 sessionId 未变，也要重新拉 history 并恢复 historyPagerMeta */
  const [historyBootstrapKey, setHistoryBootstrapKey] = useState(0);
  const historyRefreshQueueRef = useRef(new HistoryRefreshQueue());
  const forcedHistoryRefreshRef = useRef(new Set<string>());
  const recoveryHistoryRefreshRef = useRef(new Set<string>());
  /** 每个会话的空/超时自动重拉次数，成功落地后清零。 */
  const historyAutoRetryRef = useRef(new Map<string, number>());
  const [historyRecoveryRevision, setHistoryRecoveryRevision] = useState(0);
  const sessionIdRef = useRef(sessionId);
  useEffect(() => nativeConnections.on('runtime.history_required', (event) => {
    const targetSessionId = event.payload.session_id;
    if (typeof targetSessionId !== 'string' || !targetSessionId) return;
    historyRefreshQueueRef.current.request(targetSessionId);
    setHistoryRecoveryRevision((revision) => revision + 1);
  }), []);
  const sessionRestoreQueueRef = useRef<Promise<void>>(Promise.resolve());
  const sessionMetadataRequestsRef = useRef(new Map<string, Promise<Session | null>>());
  // 断线重连后的首次元数据快照允许纠正运行态：断线期间终态事件可能已经丢失。
  // 其余场景下快照只能把运行态拉起来，不能把正在跑的轮次压回空闲——worker 的
  // 运行态快照会滞后于事件流，用滞后快照回落会让发送按钮和任务转圈闪回空闲
  // （#6196 新建会话首条消息、#6154 code 模式首条消息空白、#6155 切回会话不转圈）。
  const metadataDowngradeAllowedRef = useRef(new Set<string>());
  const sessionViewIdRef = useRef(generateUuidV4());
  const inputIntentSessionRef = useRef<string | null>(null);
  const historyLoadingSessionsRef = useRef(new Set<string>());
  const historyRestoreHandlesRef = useRef(new Map<string, HistoryRestoreHandle>());
  const pendingSessionEventReleasesRef = useRef(new Map<string, () => void>());
  const pendingCronUserSeedsRef = useRef(new Map<string, string>());
  const releasePendingSessionEvents = useCallback((sid: string) => {
    const release = pendingSessionEventReleasesRef.current.get(sid);
    pendingSessionEventReleasesRef.current.delete(sid);
    release?.();
  }, []);
  useEffect(() => () => {
    for (const release of pendingSessionEventReleasesRef.current.values()) release();
    pendingSessionEventReleasesRef.current.clear();
  }, []);
  useEffect(() => webClient.onStateChange((state) => {
    if (state === 'ready') return;
    for (const sid of pendingSessionEventReleasesRef.current.keys()) {
      const service = nativeConnections.serviceFor(sid);
      if (!service || service.transport === 'local') releasePendingSessionEvents(sid);
    }
  }), [releasePendingSessionEvents]);
  const subagentHistoryRestoreHandlesRef = useRef(new Map<string, HistoryRestoreHandle>());
  const subagentHistoryRestoreRevisionRef = useRef(new Map<string, string>());
  const subagentToolReplayBySessionRef = useRef(new Map<string, HistoryToolReplayItem[]>());
  const historyBatchHandlesRef = useRef(new Map<string, HistoryRestoreHandle>());
  const historyBatchPromisesRef = useRef(new Map<string, Promise<LoadedHistoryBatch | null>>());
  const historyBatchCancelRef = useRef(new Map<string, () => void>());
  const historyBackgroundPrefetchTokensRef = useRef(new Map<string, number>());
  const historyCursorFailuresRef = useRef(new Map<string, HistoryRestoreFailure>());
  const historyRevealTargetRef = useRef(new Map<string, number>());
  const creatingSessionRef = useRef(false);
  const pendingAppEditsRef = useRef(new Map<string, Promise<Session>>());
  const appEditTokensRef = useRef(new Map<string, string>());
  const [appEditSessionToReveal, setAppEditSessionToReveal] = useState<string | null>(null);
  const handleAppEditSessionRevealed = useCallback((id: string) => {
    setAppEditSessionToReveal((pendingId) => pendingId === id ? null : pendingId);
  }, []);
  /** 离开新建任务页后，仍未发送的临时会话可以被再次打开。 */
  const pendingNewConversationRef = useRef(route.kind === 'chat-new');
  const sessionIdsCreatedInThisPageRef = useRef(new Set<string>());
  const shareExportMonitorTokensRef = useRef(new Map<string, symbol>());
  const preserveSelectedProjectOnChatNewRef = useRef(false);
  const activeProjectViewRef = useRef<{ route: ChatRoute; nav: MainNavKey } | null>(null);
  const newConversationPreviousSessionRef = useRef<PendingPreviousSession | null>(null);
  /** 为 true 表示刚从「会话列表」恢复；history 为空时在 useEffect 的 onEmpty 中提示一次 */
  const historyRestoreFromPanelHintRef = useRef(false);
  const { loadProjects, setSelectedProject } = useWorkspaceStore();
  const workspaceWorkMode = useWorkspaceStore((state) => state.workMode);
  const designCanvasOpen = workspaceWorkMode === 'design' && route.kind === 'design-project';

  useLayoutEffect(() => {
    activeProjectViewRef.current = { route, nav: activeNav };
    return () => { activeProjectViewRef.current = null; };
  }, [activeNav, route]);

  const setHistoryRetryAvailable = useCallback((sid: string, available: boolean) => {
    setHistoryRetrySessions((current) => {
      if (current.has(sid) === available) {
        return current;
      }
      const next = new Set(current);
      if (available) {
        next.add(sid);
      } else {
        next.delete(sid);
      }
      return next;
    });
  }, []);

  useEffect(() => {
    sessionIdRef.current = sessionId;
    // A new foreground visit gets one fresh input-intent opportunity. Merely
    // switching to the Session does not publish input intent; the first real
    // editor insertion below does.
    inputIntentSessionRef.current = null;
    setHistoryLoadingMore(false);
    // Background cursor prefetch does not mutate the published timeline.  Treating
    // it as a visible prepend leaves a revisited Session unable to reveal batches
    // that have already arrived, because the top-boundary gate stays disabled.
    setHistoryPrepending(false);
  }, [sessionId]);

  useEffect(() => {
    // A Session can stay mounted in its own browser tab/window while another
    // Session is used elsewhere. In that case `sessionId` never changes, so
    // the per-visit input latch above would otherwise remain consumed by the
    // Session's initial turn. Re-arm only when this page returns to the
    // foreground; focus/visibility alone still does not publish input intent.
    const rearmInputIntent = () => {
      inputIntentSessionRef.current = null;
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        rearmInputIntent();
      }
    };

    window.addEventListener('focus', rearmInputIntent);
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      window.removeEventListener('focus', rearmInputIntent);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
    };
  }, []);

  const mode = useSessionStore((s) => s.runtimes[sessionId]?.mode ?? 'agent');
  const panelStore = getWebUIPluginPanelTabsStore('conversation.panel.right', sessionId);
  const panelPreference = useSyncExternalStore(panelStore.subscribe, panelStore.getPreference, panelStore.getPreference);
  const temporarilyCollapsed = useSyncExternalStore(
    panelStore.subscribe, panelStore.isTemporarilyCollapsed, panelStore.isTemporarilyCollapsed,
  );
  const setPanelExpanded = panelStore.setExpanded;
  const {
    teamAreaActiveTab,
    teamAreaActiveDetailTab,
    teamAreaSelectedMemberId,
    teamAreaSelectedArtifactId,
    setTeamAreaActiveTab,
    setTeamAreaActiveDetailTab,
    setTeamAreaSelectedMemberId,
    setTeamAreaSelectedArtifactId,
  } = useTeamPanelState(sessionId, mode === 'team');
  const {
    singleAgentPanelActiveTab,
    singleAgentPanelSelectedArtifactId,
    singleAgentPanelSelectedSubagentId,
    setSingleAgentPanelActiveTab,
    setSingleAgentPanelSelectedArtifactId,
    setSingleAgentPanelSelectedSubagentId,
  } = useSingleAgentPanelState(sessionId, mode === 'agent');
  const panelExpanded = !temporarilyCollapsed && (panelPreference.expanded ?? false);

  useEffect(() => {
    if (route.kind === 'chat-session') {
      if (!nativeConnections.isCurrent(route.sessionId)) {
        navigate({ kind: 'chat-new', serviceId: nativeWorkspace.defaultConnection }, { replace: true });
        return;
      }
      sessionIdRef.current = route.sessionId;
      setSessionId(route.sessionId);
      setActiveNav('chat');
    } else if (route.kind === 'group-chat') {
      if (isEnterprise()) {
        navigate({ kind: 'chat-new' }, { replace: true });
        return;
      }
      // Group chats live in the JiuwenMate chat view.
      sessionIdRef.current = NEW_CONVERSATION_ID;
      setSessionId(NEW_CONVERSATION_ID);
      setIsJiuwenMate(true);
      setConversationPanelExpanded(NEW_CONVERSATION_ID, false);
    } else if (route.kind === 'design-project' && !isEnterprise()) {
      let cancelled = false;
      const nextSessionId = route.sessionId ?? NEW_CONVERSATION_ID;
      sessionIdRef.current = nextSessionId;
      setSessionId(nextSessionId);
      setActiveNav('chat');
      void useWorkspaceStore.getState().setWorkMode('design').then(() => {
        if (cancelled) return;
        const project = useWorkspaceStore.getState().projects.find(
          (item) => item.project_id === route.projectId,
        );
        useWorkspaceStore.getState().setSelectedProject(project ?? null);
      });
      setDesignSidebarCollapsed(true);
      setToolPanelHidden(true);
      return () => { cancelled = true; };
    } else if (route.kind === 'chat-new') {
      const next = { kind: 'chat-new' as const, serviceId: draftServiceId };
      if (window.location.pathname !== chatRoutePath(next)) {
        navigate(next, { replace: true });
      }
      pendingNewConversationRef.current = true;
      const preserveProject = preserveSelectedProjectOnChatNewRef.current;
      preserveSelectedProjectOnChatNewRef.current = false;
      if (!preserveProject) {
        useWorkspaceStore.getState().setSelectedProject(null);
      }
      if (sessionIdRef.current !== routeDraftId) resetDraftConversationPanelState(routeDraftId);
      sessionIdRef.current = routeDraftId;
      setSessionId(routeDraftId);
      setActiveNav('chat');
      setConversationPanelExpanded(routeDraftId, false);
    }
  }, [draftServiceId, nativeWorkspace.defaultConnection, navigate, route, routeDraftId, setToolPanelHidden]);

  useEffect(() => {
    ensureSessionRuntimes(sessionId);
    useChatStore.getState().setActiveSessionId(sessionId);
    useSubagentStore.getState().hydrateRuntime(sessionId);
  }, [sessionId]);

  // A local draft may depend on a remote catalog arriving after its own.
  const draftService = isConversationDraft(sessionId) ? nativeConnections.serviceFor(sessionId) : undefined;
  const draftModels = draftService?.models;
  const draftGroups = draftService?.modelGroups;
  useEffect(() => {
    if (draftModels && draftGroups) useSessionStore.getState().refreshDraftModels(sessionId, draftModels, draftGroups);
  }, [sessionId, draftModels, draftGroups, nativeWorkspace.services]);

  // 企业版 cron 结果不走长连接，改订 /sessions/{id}/live。
  // 当前打开的会话要盯（含带 cron_id 的统一会话）；切走后也要后台盯到结束，
  // 否则 isProcessing 停不掉（一直转圈）、也收不到终稿标蓝点。
  const activeCronId = useSessionStore((state) =>
    state.currentSession?.session_id === sessionId
      ? state.currentSession.cron_id
      : state.sessions.find((session) => session.session_id === sessionId)?.cron_id,
  );
  const cronLastRunSessionId = useCronStore((s) => s.lastRunSessionId);
  useEffect(() => {
    const ids = [sessionId, ...Object.values(cronLastRunSessionId)];
    return watchCronExecutionSessions(ids, sessionId, Boolean(activeCronId));
  }, [sessionId, cronLastRunSessionId, activeCronId]);

  const {
    setCurrentSession,
    setAvailableModels,
    setAvailableModelGroups,
    setMode,
    setTeamLeaderMemberIds,
  } = useSessionStore.getState();
  const sessions = useSessionStore((s) => s.sessions);
  const currentSession = useSessionStore((s) => s.currentSession);
  const teamName = currentSession?.session_id === sessionId ? currentSession.team_name : undefined;
  const boundTeamPermission = savedPermission?.bound_team_name
    && (!httpReadOnly || savedPermission.bound_team_name === teamName) ? savedPermission.profile : undefined;
  const routeSessionId = route.kind === 'chat-session' ? route.sessionId : null;
  useEffect(() => {
    if (!routeSessionId) return;
    const session = currentSession?.session_id === routeSessionId
      ? currentSession : sessions.find((item) => item.session_id === routeSessionId);
    if (session?.type === 'group_chat') {
      navigate({ kind: 'group-chat', groupId: routeSessionId }, { replace: true });
    }
  }, [currentSession, navigate, routeSessionId, sessions]);
  const projects = useWorkspaceStore((s) => s.projects);
  // A new conversation belongs to the selected project: its message is sent there and its cards come from there.
  const newConversationProjectId = useWorkspaceStore((s) => newConversationTopicProjectId(s.selectedProject));
  const sessionTitle = useMemo(() => {
    const session = currentSession?.session_id === sessionId
      ? currentSession
      : sessions.find((s) => s.session_id === sessionId);
    const raw = session?.title?.trim() ?? '';
    return toDisplaySessionTitle(raw);
  }, [currentSession, sessions, sessionId]);
  const continuedFromSessionId = useMemo(() => {
    const session = currentSession?.session_id === sessionId
      ? currentSession
      : sessions.find((item) => item.session_id === sessionId);
    const sourceSessionId = session?.forked_from?.trim() ?? '';
    return sourceSessionId && sourceSessionId !== sessionId ? sourceSessionId : null;
  }, [currentSession, sessions, sessionId]);
  const sessionProjectName = useMemo(() => {
    const session = currentSession?.session_id === sessionId
      ? currentSession
      : sessions.find((s) => s.session_id === sessionId);
    if (!session?.project_dir) return '';
    const project = projects.find((item) => !item.is_default && item.project_dir === session.project_dir);
    return project?.name?.trim() ?? '';
  }, [currentSession, projects, sessions, sessionId]);
  const sessionProject = useMemo(() => {
    const session = currentSession?.session_id === sessionId
      ? currentSession
      : sessions.find((item) => item.session_id === sessionId);
    if (!session) return null;
    return projects.find((project) => (
      (!project.is_default && project.project_id === session.project_id)
      || Boolean(project.project_dir && project.project_dir === session.project_dir)
    )) ?? null;
  }, [currentSession, projects, sessions, sessionId]);
  const topicStarterProjectId =
    isConversationDraft(sessionId) ? newConversationProjectId : (sessionProject?.project_id ?? null);
  const surfaceModeSupported = mode === 'agent' || mode === 'team';
  // The diagnosis view has its own switch: it needs an Agent or Team session that exists, but not the trajectory UI.
  const diagnosisEntryAvailable = trajectoryDiagnosisEnabled
    && surfaceModeSupported
    && !isConversationDraft(sessionId);
  const requestedChatSurfaceView: ChatSurfaceView = surfaceModeSupported
    ? (chatSurfaceViews[sessionId] ?? 'chat')
    : 'chat';
  // The standalone chat/trajectory tabs were removed; only the diagnosis entry remains.
  const chatSurfaceView: ChatSurfaceView = (
    requestedChatSurfaceView === 'trajectory'
    || (requestedChatSurfaceView === 'diagnosis' && !diagnosisEntryAvailable)
  )
    ? 'chat'
    : requestedChatSurfaceView;
  const selectChatSurfaceView = useCallback((nextView: ChatSurfaceView) => {
    if (nextView === 'trajectory') return;
    if (nextView === 'diagnosis') setDiagnosisUiRequested(true);
    setChatSurfaceViews((current) => (
      current[sessionId] === nextView
        ? current
        : { ...current, [sessionId]: nextView }
    ));
  }, [sessionId]);
  // The chat header entry opens the diagnosis view, and leaves it for the chat.
  const toggleDiagnosisView = useCallback(() => {
    selectChatSurfaceView(chatSurfaceView === 'diagnosis' ? 'chat' : 'diagnosis');
  }, [chatSurfaceView, selectChatSurfaceView]);
  const leaveDiagnosisView = useCallback(() => {
    selectChatSurfaceView('chat');
  }, [selectChatSurfaceView]);
  const { selection: pluginTrajectorySelection, complete: completePluginTrajectorySelection } = usePluginTrajectorySelection(
    sessionId,
    diagnosisEntryAvailable,
    selectChatSurfaceView,
  );
  const returnToChatAfterFill = useCallback(() => {
    selectChatSurfaceView('chat');
    setComposerFocusNonce((nonce) => nonce + 1);
  }, [selectChatSurfaceView]);
  const composerDocked = chatSurfaceView === 'diagnosis';
  const composerCollapsed = trajectoryComposerCollapsed[sessionId] ?? false;
  const composerHeldClosed = composerDocked && diagnosisComposerPolicy !== 'available';
  const toggleTrajectoryComposer = useCallback(() => {
    if (composerHeldClosed) return;
    setTrajectoryComposerCollapsed((current) => ({
      ...current,
      [sessionId]: !(current[sessionId] ?? false),
    }));
  }, [composerHeldClosed, sessionId]);
  useEffect(() => {
    if (diagnosisComposerPolicy === 'available') return;
    setTrajectoryComposerCollapsed((current) => (
      current[sessionId] === true ? current : { ...current, [sessionId]: true }
    ));
  }, [diagnosisComposerPolicy, sessionId]);
  const teamTaskEvents = useSessionStore((s) => s.runtimes[sessionId]?.teamTaskEvents ?? []);
  const teamTasks = useSessionStore((s) => s.runtimes[sessionId]?.teamTasks ?? []);
  const teamMembers = useSessionStore((s) => s.runtimes[sessionId]?.teamMembers ?? []);
  const browserAgentActive = useBrowserAgentActivity(sessionId);
  const browserHeadless = useDesktopBrowserHeadless();
  const [chatPanelWidthPct, setChatPanelWidthPct] = useState(CHAT_PANEL_DEFAULT_WIDTH_PCT);
  const chatPanelResizeDragRef = useRef<ChatPanelResizeDrag | null>(null);
  const [codeReviewTarget, setCodeReviewTarget] = useState<CodeReviewTarget | null>(null);
  const [heartbeatPanelOpen, setHeartbeatPanelOpen] = useState(false);

  useEffect(() => {
    setCodeReviewTarget(null);
  }, [sessionId]);

  // 心跳面板是会话级功能，切换会话时收起，避免带着上一个会话的任务列表进入新会话
  useEffect(() => {
    setHeartbeatPanelOpen(false);
  }, [sessionId]);

  const handleToggleHeartbeatPanel = useCallback(() => {
    if (!isEnterprise()) setHeartbeatPanelOpen((v) => !v);
  }, []);

  const handleToggleDetailPanel = useCallback((expanded: boolean | null) => {
    // 团队/代码审核面板和心跳面板互斥，共用右侧工作区同一栏
    setHeartbeatPanelOpen(false);
    if (expanded === null) {
      setToolPanelHidden(true);
      setPanelExpanded(false);
      return;
    }
    setToolPanelHidden(false);
    if (mode === 'team') {
      // 真正处于 Team 模式时不动 teamAreaActiveTab：下面这段"陈旧 team tab 切回
      // planning"的兜底只是给单 Agent 面板用的。曾经按某版交接文档建议去掉这层
      // mode 隔离，复核后确认那条建议的前提不成立（mode 是 zustand selector，
      // 渲染时始终最新，不存在"滞后短路"的竞态窗口），且会导致真正在 Team 模式、
      // 停留在 team tab 的用户每次收起/展开面板都被强制踢回 planning——teamArea
      // 组件把 'team' 当合法 tab，没有兜底。这个 early return 就是隔离本身。
      setPanelExpanded(expanded);
      return;
    }
    if (expanded && teamAreaActiveTab === 'team') {
      setTeamAreaActiveTab('planning');
    }
    setPanelExpanded(expanded);
  }, [mode, setPanelExpanded, setTeamAreaActiveTab, teamAreaActiveTab]);

  const browserAutoExpandedSessionRef = useRef<string | null>(null);
  useEffect(() => {
    if (browserHeadless) {
      browserAutoExpandedSessionRef.current = null;
      return;
    }
    if (!window.jiuwenDesktop?.isElectron || !browserAgentActive) return;
    // Electron 内置浏览器页签只在浏览器 Agent 真正被调用后出现；每个会话只自动
    // 展开一次，之后尊重用户手动收起的选择。team 模式不抢 tab，等回到单 agent
    // 模式再展开。
    if (mode === 'team') return;
    if (browserAutoExpandedSessionRef.current === sessionId) return;
    browserAutoExpandedSessionRef.current = sessionId;
    if (panelPreference.panelId) return;
    setToolPanelHidden(false);
    setSingleAgentPanelActiveTab('browser');
    setPanelExpanded(true);
  }, [
    browserAgentActive,
    browserHeadless,
    mode,
    panelPreference.panelId,
    sessionId,
    setSingleAgentPanelActiveTab,
    setPanelExpanded,
    setToolPanelHidden,
  ]);
  const handleBrowserTaskOpen = useCallback(() => {
    setHeartbeatPanelOpen(false);
    setToolPanelHidden(false);
    if (mode === 'team') {
      setTeamAreaActiveTab('browser');
    } else {
      setSingleAgentPanelActiveTab('browser');
    }
    setPanelExpanded(true);
  }, [
    mode,
    setSingleAgentPanelActiveTab,
    setPanelExpanded,
    setTeamAreaActiveTab,
    setToolPanelHidden,
  ]);
  useDesktopBrowserAutoOpen(sessionId, handleBrowserTaskOpen);

  const handleOpenCodeReview = useCallback((target: CodeReviewTarget) => {
    setHeartbeatPanelOpen(false);
    setCodeReviewTarget(target);
    setToolPanelHidden(false);
    if (mode === 'team') {
      setTeamAreaActiveTab('review');
    } else {
      setSingleAgentPanelActiveTab('review');
    }
    setPanelExpanded(true);
  }, [mode, setPanelExpanded, setSingleAgentPanelActiveTab, setTeamAreaActiveTab, setToolPanelHidden]);

  const handleDividerPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || chatPanelResizeDragRef.current) return;
    const container = event.currentTarget.parentElement;
    if (!container) return;
    const containerWidth = container.getBoundingClientRect().width;
    if (containerWidth <= 0) return;

    event.preventDefault();
    document.body.classList.add('workspace-resize-active');
    event.currentTarget.setPointerCapture(event.pointerId);
    chatPanelResizeDragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startPct: mode === 'team'
        ? Math.min(chatPanelWidthPct, getMaxTeamChatWidthPct(containerWidth))
        : chatPanelWidthPct,
      containerWidth,
    };
  }, [chatPanelWidthPct, mode]);

  const handleDividerPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = chatPanelResizeDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const dx = event.clientX - drag.startX;
    const nextWidthPct = drag.startPct + (dx / drag.containerWidth) * 100;
    const maxWidthPct = mode === 'team'
      ? getMaxTeamChatWidthPct(drag.containerWidth)
      : CHAT_PANEL_MAX_WIDTH_PCT;
    const minWidthPct = Math.min(CHAT_PANEL_MIN_WIDTH_PCT, maxWidthPct);
    const clampedWidthPct = Math.min(maxWidthPct, Math.max(minWidthPct, nextWidthPct));
    setChatPanelWidthPct(clampedWidthPct);
  }, [mode]);

  const clearChatPanelResize = useCallback((pointerId?: number): boolean => {
    if (pointerId !== undefined && chatPanelResizeDragRef.current?.pointerId !== pointerId) return false;
    chatPanelResizeDragRef.current = null;
    document.body.classList.remove('workspace-resize-active');
    return true;
  }, []);

  const finishDividerResize = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (!clearChatPanelResize(event.pointerId)) return;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  }, [clearChatPanelResize]);

  const clearMessages = useChatStore((s) => s.clearMessages);
  const addMessage = useChatStore((s) => s.addMessage);
  const addToolCall = useChatStore((s) => s.addToolCall);
  const addToolResult = useChatStore((s) => s.addToolResult);
  const settleHistoricalToolExecutions = useChatStore((s) => s.settleHistoricalToolExecutions);
  const prependMessages = useChatStore((s) => s.prependMessages);
  const isProcessing = useChatStore((s) => s.runtimes[sessionId]?.isProcessing ?? false);
  const isPaused = useChatStore((s) => s.runtimes[sessionId]?.isPaused ?? false);
  const hasPendingQuestion = useChatStore((s) => Boolean(s.runtimes[sessionId]?.pendingQuestions[0]));
  const setProcessing = useChatStore((s) => s.setProcessing);
  const setThinking = useChatStore((s) => s.setThinking);
  const setLoadingHistory = useChatStore((s) => s.setLoadingHistory);
  const setHistoryPagerMeta = useChatStore((s) => s.setHistoryPagerMeta);
  /** 自「恢复会话」加载 history 后的分页元数据；与消息一样按 session 隔离。 */
  const historyPagerMeta = useChatStore((s) => s.runtimes[sessionId]?.historyPagerMeta ?? null);
  const setPaused = useChatStore((s) => s.setPaused);
  const messages = useChatStore((s) => s.runtimes[sessionId]?.messages ?? []);
  const isLoadingHistory = useChatStore((s) => s.runtimes[sessionId]?.isLoadingHistory ?? false);
  const replaceHistoryMessages = useChatStore((s) => s.replaceHistoryMessages);
  const restoreReasoningSegments = useChatStore((s) => s.restoreReasoningSegments);
  // 登录回跳/断线重连后，首份 client.declarations 到达前不会发起恢复请求
  // （clientRequestContextReady=false）。这段时间 meta 与 messages 都为空，
  // 若不显示加载态，会话详情就是纯空白，用户会误判失败而手动刷新。
  const isRestoringHistorySession = !historyPagerMeta && messages.length === 0
    && (isLoadingHistory
      || (!clientRequestContextReady && Boolean(sessionId) && !isConversationDraft(sessionId)
        && !sessionIdsCreatedInThisPageRef.current.has(sessionId as string)));
  const isRestoringTeamHistory = mode === 'team' && isRestoringHistorySession;

  const frontendPlatform = resolveFrontendPlatform(
    typeof window !== 'undefined' ? window.__JIWEN_PLATFORM__ : undefined,
    import.meta.env.VITE_PLATFORM,
    import.meta.env.MODE,
    typeof serverConfig?.runtime_platform === 'string' ? serverConfig.runtime_platform : undefined,
  );
  const runtimeOS = resolveRuntimeOS(
    typeof serverConfig?.runtime_os === 'string' ? serverConfig.runtime_os : undefined,
    typeof serverConfig?.runtime_platform === 'string' ? serverConfig.runtime_platform : undefined,
  );
  const rsiFeatureEnabled = useRSIFeatureEnabled();
  const reaFeatureEnabled = useREAFeatureEnabled();
  const reaPlatformSupported = isREAPlatformSupported(runtimeOS);
  const reaEntryEnabled = reaFeatureEnabled && reaPlatformSupported;
  const workspaceQuotaEnabled = useWorkspaceQuotaEnabled();
  const hiddenSettingsSections = useMemo<SettingsSectionAccessNode[]>(
    () => (
      reaPlatformSupported
        ? []
        : [{ kind: 'section', moduleId: 'experimental', sectionId: 'rea' }]
    ),
    [reaPlatformSupported],
  );
  const hiddenNavItems = useMemo<MainNavKey[]>(() => {
    const base: MainNavKey[] = [
      ...getHiddenNavItemsForPlatform(frontendPlatform),
      ...(isEnterprise() ? ENTERPRISE_HIDDEN_NAV_ITEMS : PERSONAL_HIDDEN_NAV_ITEMS),
    ];
    if (!memoryEnabled) base.push('memory');
    // 用户空间仅企业版 + WORKSPACE_QUOTA_ENABLED；关闭时隐藏工作空间与审批入口。
    if (!workspaceQuotaEnabled) {
      base.push('workspace', 'approvals');
    }
    const hiddenFeatureItems: MainNavKey[] = [
      ...(rsiFeatureEnabled ? [] : ['experiments' as const]),
      ...(reaEntryEnabled ? [] : ['rea' as const]),
    ];
    const rsiFiltered: MainNavKey[] = hiddenFeatureItems.length > 0
      ? [...base, ...hiddenFeatureItems]
      : base;
    // feature 关闭时移除全部个人上下文入口
    if (!FEATURE_PERSONAL_CONTEXT_UI) {
      return [...rsiFiltered, 'personalContext', 'personalContextSettings'];
    }
    // 总开关关闭时隐藏导航入口（设置页入口保留，供打开总开关）
    if (!masterEnabled) return [...rsiFiltered, 'personalContext'];
    return rsiFiltered;
  }, [frontendPlatform, masterEnabled, memoryEnabled, reaEntryEnabled, rsiFeatureEnabled, workspaceQuotaEnabled]);
  const jiuwenMateHiddenPages = useMemo<JiuwenMateExistingPage[]>(
    () => [
      ...(FEATURE_PERSONAL_CONTEXT_UI && masterEnabled ? [] : ['personalContext' as const]),
      ...(memoryEnabled ? [] : ['memory' as const]),
    ],
    [masterEnabled, memoryEnabled],
  );

  useEffect(() => {
    const hidden = isEnterprise() ? ENTERPRISE_HIDDEN_NAV_ITEMS : PERSONAL_HIDDEN_NAV_ITEMS;
    if ((hidden as readonly string[]).includes(activeNav)) {
      setActiveNav('chat');
    }
  }, [activeNav]);


  useEffect(() => {
    if (!workspaceQuotaEnabled && (activeNav === 'workspace' || activeNav === 'approvals')) {
      setActiveNav('chat');
    }
  }, [activeNav, workspaceQuotaEnabled]);

  useEffect(() => {
    if (!rsiFeatureEnabled && activeNav === 'experiments') {
      setActiveNav('chat');
    }
  }, [activeNav, rsiFeatureEnabled]);

  useEffect(() => {
    if (!reaEntryEnabled && activeNav === 'rea') {
      setActiveNav('chat');
    }
  }, [activeNav, reaEntryEnabled]);

  useEffect(() => {
    if (!serverConfig) {
      if (sessionId) setTeamLeaderMemberIds(sessionId, []);
      return;
    }
    const leaderIds = Object.entries(serverConfig)
      .filter(([key]) => /^team_leader_member_name_\d+$/.test(key) || /^team_\d+_leader_member_name$/.test(key))
      .map(([, value]) => (typeof value === 'string' ? value.trim() : ''))
      .filter(Boolean);
    if (sessionId) setTeamLeaderMemberIds(sessionId, leaderIds);
  }, [serverConfig, sessionId, setTeamLeaderMemberIds]);

  const disposeInFlightHistoryHandles = useCallback((sid?: string) => {
    const cancelSession = (targetSid: string) => {
      const prevToken = historyBackgroundPrefetchTokensRef.current.get(targetSid) ?? 0;
      historyBackgroundPrefetchTokensRef.current.set(targetSid, prevToken + 1);
      historyLoadingSessionsRef.current.delete(targetSid);
      setHistoryRetryAvailable(targetSid, false);
      if (targetSid === sessionIdRef.current) {
        setHistoryPrepending(false);
        setHistoryLoadingMore(false);
      }
      setLoadingHistory(targetSid, false);
      historyRestoreHandlesRef.current.get(targetSid)?.dispose();
      historyRestoreHandlesRef.current.delete(targetSid);
      for (const [key, handle] of Array.from(subagentHistoryRestoreHandlesRef.current.entries())) {
        if (!key.startsWith(`${encodeURIComponent(targetSid)}:`)) continue;
        handle.dispose();
        subagentHistoryRestoreHandlesRef.current.delete(key);
      }
      for (const key of subagentHistoryRestoreRevisionRef.current.keys()) {
        if (key.startsWith(`${encodeURIComponent(targetSid)}:`)) {
          subagentHistoryRestoreRevisionRef.current.delete(key);
        }
      }
      subagentToolReplayBySessionRef.current.delete(targetSid);
      historyCursorFailuresRef.current.delete(targetSid);
      historyRevealTargetRef.current.delete(targetSid);
      for (const [key, handle] of Array.from(historyBatchHandlesRef.current.entries())) {
        if (!key.startsWith(`${encodeURIComponent(targetSid)}:`)) continue;
        handle.dispose();
        historyBatchHandlesRef.current.delete(key);
        historyBatchPromisesRef.current.delete(key);
        historyBatchCancelRef.current.get(key)?.();
        historyBatchCancelRef.current.delete(key);
      }
    };

    if (sid) {
      cancelSession(sid);
      return;
    }

    for (const targetSid of new Set([
      ...historyRestoreHandlesRef.current.keys(),
      ...Array.from(subagentHistoryRestoreHandlesRef.current.keys(), (key) => decodeURIComponent(key.split(':', 1)[0])),
      ...Array.from(historyBatchHandlesRef.current.keys(), (key) => decodeURIComponent(key.split(':', 1)[0])),
      ...historyLoadingSessionsRef.current,
    ])) {
      cancelSession(targetSid);
    }
  }, [setHistoryRetryAvailable, setLoadingHistory]);

  useEffect(() => () => disposeInFlightHistoryHandles(), [disposeInFlightHistoryHandles]);

  const todos = useTodoStore((s) => s.runtimes[sessionId]?.todos ?? []);
  const subagentCount = useSubagentStore((s) => Object.keys(s.runtimes[sessionId]?.subagentsById ?? {}).length);
  const subagentStatusSignature = useSubagentStore((s) => Object.values(s.runtimes[sessionId]?.subagentsById ?? {})
    .sort((left, right) => left.subagent_id.localeCompare(right.subagent_id))
    .map((subagent) => `${subagent.subagent_id}:${subagent.status}:${subagent.turn_outcome ?? ''}:${subagent.closed_reason ?? ''}:${subagent.revision}:${subagent.updated_at}`)
    .join('|'));
  const clearTodos = useTodoStore((s) => s.clearTodos);
  const extensionReady = useHarnessStore((s) => s.runtimes[sessionId]?.extensionReady ?? null);
  const resetHarnessStore = useHarnessStore((s) => s.reset);
  const isElectron = Boolean(window.jiuwenDesktop?.isElectron);
  const appMarketPreview = useSessionStore(s => s.runtimes[sessionId ?? '']?.appMarketPreview);
  const activeService = nativeWorkspace.services.find((service) => service.id === entityServiceId(sessionId));
  const isRemoteConversation = activeService !== undefined && activeService.transport !== 'local';
  const webUIPanels = useWebUIPanels({
    slotId: 'conversation.panel.right',
    sessionId: sessionId && !isConversationDraft(sessionId) && !isRemoteConversation ? sessionId : null,
    sessionKey: sessionId && !isConversationDraft(sessionId) ? sessionId : null,
    styles: rightPanelWebUIStyles,
    autoOpenEnabled: mode !== 'auto_harness',
  });
  useEffect(() => {
    const request = webUIPanels.openRequest;
    if (!request || request.sessionId !== sessionId) return;
    if (mode === 'auto_harness' || !webUIPanels.panels.some((panel) => panel.key === request.key)) {
      webUIPanels.consumeOpenRequest(request.id, false);
      return;
    }
    handleToggleDetailPanel(true);
  }, [webUIPanels.openRequest, webUIPanels.consumeOpenRequest, webUIPanels.panels, sessionId, mode, handleToggleDetailPanel]);
  const toolPanelHasContent = useMemo(() => {
    if (appMarketPreview) return true;
    // Electron 下工具面板始终可达（内置浏览器页签等桌面能力），但新建会话首页
    // 没有任何会话内容，悬浮收起条不应出现（tool-panel-collapsed 首页闪现 bug）。
    if (isElectron) return !isConversationDraft(sessionId);
    if (mode !== 'auto_harness' && (webUIPanels.panels.length > 0 || (panelExpanded && panelPreference.panelId))) {
      return true;
    }
    const hasMessages = messages.length > 0;
    const hasCodeEnvironment = sessionProject?.work_mode === 'code' && !isConversationDraft(sessionId);
    switch (mode) {
      case 'auto_harness':
        return Boolean(extensionReady?.runtimePath) || hasMessages;
      case 'team':
        return isRestoringTeamHistory || teamTaskEvents.length > 0 || teamTasks.length > 0 || teamMembers.length > 0 || hasMessages || hasCodeEnvironment;
      default:
        return todos.length > 0
          || subagentCount > 0
          || hasMessages
          || hasCodeEnvironment;
    }
  }, [appMarketPreview, isElectron, mode, todos.length, subagentCount, teamTaskEvents.length, teamTasks.length, teamMembers.length, extensionReady?.runtimePath, messages.length, isRestoringTeamHistory, sessionId, sessionProject?.work_mode, panelExpanded, panelPreference.panelId, webUIPanels.panels.length]);
  // 单 agent 模式同样复用集群模式的展开布局（百分比宽度 + 可拖拽分割线），
  // 避免右侧面板与聊天面板平分空间导致宽度与集群模式不一致；auto_harness 走收起态分支。
  // 心跳面板打开时，团队/代码审核面板让出右侧工作区（两者互斥，不共同占用宽度）。
  const isTeamAreaExpanded = mode !== 'auto_harness' && panelExpanded && toolPanelHasContent && !heartbeatPanelOpen && !toolPanelHidden;

  useEffect(() => {
    if (panelExpanded && toolPanelHidden) {
      setToolPanelHidden(false);
    }
  }, [panelExpanded, toolPanelHidden, setToolPanelHidden]);

  const { shouldFullscreen, sidebarAutoCollapsed } = useResponsivePanelResize({
    isTeamAreaExpanded,
    conversationSidebarCollapsed: designCanvasOpen ? designSidebarCollapsed : secondarySidebarCollapsed,
    setSingleAgentPanelExpanded: panelStore.collapseTemporarily,
    setTeamAreaExpanded: panelStore.collapseTemporarily,
    mode,
  });
  const conversationSidebarCollapsed = (designCanvasOpen ? designSidebarCollapsed : secondarySidebarCollapsed) || isMobile || sidebarAutoCollapsed;
  const toggleConversationSidebar = useCallback(() => {
    closeSidebarPeek();
    if (designCanvasOpen) setDesignSidebarCollapsed(value => !value);
    else setSecondarySidebarCollapsed(value => !value);
  }, [closeSidebarPeek, designCanvasOpen, setSecondarySidebarCollapsed]);
  const rsiSidebarCollapsed = secondarySidebarCollapsed || isRsiNarrowViewport;
  const hasFixedSecondarySidebar =
    ((activeNav === 'chat' || activeNav === 'cron' || webUITaskPageVisible) && !conversationSidebarCollapsed) ||
    (activeNav === 'experiments' && rsiHasExperiments && !rsiSidebarCollapsed);

  useEffect(() => {
    if (hasFixedSecondarySidebar || (sidebarPeek === 'settings' && !isSettingsNarrowViewport)) closeSidebarPeek();
  }, [hasFixedSecondarySidebar, sidebarPeek, isSettingsNarrowViewport, closeSidebarPeek]);

  const trajectoryTaskPanelAvailable = toolPanelHasContent || isRestoringTeamHistory;
  const effectiveTeamAreaExpanded = isTeamAreaExpanded;
  const insetTrajectoryFloatingTasks = shouldInsetTrajectoryForFloatingTasks(
    mode,
    chatSurfaceView,
    trajectoryTaskPanelAvailable,
    toolPanelHidden,
    isTeamAreaExpanded,
  );

  // WebSocket 连接 - provider 由后端配置决定 - provider 由后端配置决定，前端默认不在 URL query 传递
  const {
    isConnected,
    connectionState,
    request,
    persistMedia,
    persistDocuments,
    discardMedia,
    sendMessage,
    sendStructuredChatContent,
    pause,
    cancel,
    supplement,
    sendUserAnswer,
    setGoalObjective,
    pauseGoal,
    resumeGoal,
    clearGoal,
    refreshGoal,
    drainTaskQueueIfIdle,
  } = useWebSocket({
    activeSessionId: sessionId,
    isActiveSessionVisible: activeNav === 'chat',
    onConnect: () => {
      console.log('Connected');
      resetTeamAttachments();
      // 连接建立/断线重连后重拉侧边栏定时任务：首屏常早于 Gateway/Agent Pod 就绪。
      // 失败时 store 不再清空已有列表；这里再按间隔重试，避免「会话已出、定时任务仍空」。
      void (async () => {
        if (await useCronStore.getState().loadJobs()) return;
        for (const delayMs of [2000, 5000, 10000, 15000, 30000]) {
          await new Promise((resolve) => setTimeout(resolve, delayMs));
          if (await useCronStore.getState().loadJobs()) return;
        }
      })();
    },
    onDisconnect: () => {
      console.log('Disconnected');
    },
    onError: (error) => {
      console.error('WebSocket error:', error);
    },
    onConfigChanged: () => {
      handleConfigChanged();
    },
    onModelsUpdated: () => {
      handleModelsRefresh();
    },
    onCronResultArrived: (cronSessionId: string, cronJobId: string) => {
      // 人还停在这次执行的会话上时，把已经写好的回复读回来。
      // 多个任务同时返回、或人已经切走时不跳。
      // 点「立即执行」时记下的会话，和结果里的执行会话，对上当前页面都算还在等。
      //
      // 执行过程中页面可能已经拉过一次「半截」历史，historyPagerMeta 会让后续
      // 恢复直接跳过。结果到了必须清掉这个标记，并取消还在飞的旧历史请求，
      // 否则会出现：推送其实到了，但不刷新就一直看不到完整回复。
      if (!cronSessionId) return;
      const current = sessionIdRef.current;
      const lastSid = cronJobId
        ? (useCronStore.getState().lastRunSessionId[cronJobId] ?? '')
        : '';
      if (current === cronSessionId || (lastSid !== '' && current === lastSid)) {
        disposeInFlightHistoryHandles(cronSessionId);
        useChatStore.getState().setHistoryPagerMeta(cronSessionId, null);
        void handleRestoreSession(cronSessionId);
      }
    },
  });
  const conversationConnected = activeService ? activeService.state === 'ready' : isConnected;
  const serviceReadySignature = nativeWorkspace.services.filter((service) => service.state === 'ready')
    .map((service) => service.id).join(',');
  useEffect(() => {
    if (serviceReadySignature) void loadProjects();
  }, [loadProjects, serviceReadySignature]);
  // Team live events are attached through the conversation's own service once it is connected.
  useEffect(() => {
    if (!conversationConnected || !isTeamAgentMode(mode)) return;
    void attachTeamSession(sessionId, mode).catch((error) => {
      console.warn('[teamAttach] failed to attach session:', sessionId, error);
    });
  }, [conversationConnected, mode, sessionId]);

  const applicationPluginState = useApplicationPlugins(isConnected, clientRequestContextReady);
  useEffect(() => {
    if (!isConnected) return;
    return watchCronRunUpdates(() => useCronStore.getState().clearUnconfirmedRuns());
  }, [isConnected]);
  const applicationPlugins = applicationPluginState.plugins;
  const visibleApplicationPlugins = enabledApplicationPlugins(applicationPlugins);
  const settingsRequest = useMemo(() => resolveSettingsRequest(request), [request, resolveSettingsRequest]);
  // Plugin settings menus are loaded once the connection is ready and kept for the whole page, so Settings
  // shows them at once, on the first visit and after switching back from another page (#7257).
  const subscribeInstalledPackages = useCallback(
    (listener: () => void) => webClient.on('extensions.v2.installed', listener),
    [],
  );
  usePluginSettingsCatalogWarmup(settingsRequest, isConnected, subscribeInstalledPackages);

  useEffect(() => {
    if (!isConnected || !window.jiuwenDesktop?.isElectron) return;
    let active = true;
    let requestId = 0;
    const refresh = () => {
      const id = ++requestId;
      const revision = browserDisplayRevision();
      void settingsRequest<{ headless?: unknown }>('path.get')
        .then((settings) => {
          if (active && id === requestId) return applyBrowserDisplaySettings(settings, revision);
        })
        .catch((error) => console.warn('[desktop.browser] display setting load failed:', error));
    };
    refresh();
    const unsubscribe = webClient.on('config.changed', ({ payload }) => {
      const keys = payload.updated_keys;
      const browserChanged = !Array.isArray(keys) || keys.length === 0 || keys.some(
        (key) => typeof key === 'string' && (key.startsWith('browser') || key === 'headless'),
      );
      if (browserChanged) refresh();
    });
    return () => {
      active = false;
      unsubscribe();
    };
  }, [isConnected, settingsRequest]);

  const applySubagentHistoryReplay = useCallback((sid: string, items: HistorySubagentReplayItem[]) => {
    const subagentStore = useSubagentStore.getState();
    for (const item of items) {
      if (item.kind === 'updated') {
        const event = normalizeSubagentStatusEvent({ ...item.payload, session_id: sid });
        if (!event || event.subagent.parent_session_id !== sid) continue;
        subagentStore.applyHistoryEvent(sid, event);
        continue;
      }
      if (item.kind === 'activity') {
        const event = normalizeSubagentActivityEvent({
          ...item.payload,
          event_type: 'chat.subagent_activity',
          session_id: sid,
        });
        if (!event) continue;
        subagentStore.applyHistoryEvent(sid, event);
        continue;
      }
      const subagentId = typeof item.payload.subagent_id === 'string' ? item.payload.subagent_id.trim() : '';
      const content = typeof item.payload.content === 'string' ? item.payload.content : '';
      if (subagentId && content.trim()) {
        const parentSessionId = typeof item.payload.parent_session_id === 'string'
          ? item.payload.parent_session_id
          : undefined;
        const taskId = typeof item.payload.task_id === 'string' ? item.payload.task_id : undefined;
        const atMs = Date.parse(item.at);
        subagentStore.applyTranscript(sid, {
          subagent_id: subagentId,
          content,
          ...(parentSessionId ? { parent_session_id: parentSessionId } : {}),
          ...(taskId ? { task_id: taskId } : {}),
          ...(Number.isFinite(atMs) ? { at_ms: atMs } : {}),
        });
      }
    }
  }, []);

  const restoreSubagentHistory = useCallback((sid: string) => {
    useSubagentStore.getState().hydrateRuntime(sid);
    const runtime = useSubagentStore.getState().getRuntime(sid);
    const subagentIds = Object.keys(runtime?.subagentsById ?? {});
    for (const subagentId of subagentIds) {
      const key = `${encodeURIComponent(sid)}:${subagentId}`;
      const subagent = runtime?.subagentsById[subagentId];
      if (!subagent) continue;
      const expectedRevision = subagent.revision;
      const expectedUpdatedAt = subagent.updated_at;
      const revisionMarker = `${subagent.status}:${subagent.turn_outcome ?? ''}:${subagent.closed_reason ?? ''}:${subagent.revision}:${subagent.updated_at}`;
      if (subagentHistoryRestoreRevisionRef.current.get(key) === revisionMarker) continue;
      if (subagentHistoryRestoreHandlesRef.current.has(key)) continue;
      subagentHistoryRestoreRevisionRef.current.set(key, revisionMarker);
      const batchHandles = new Set<HistoryRestoreHandle>();
      const batchSettlers = new Set<(batch: LoadedHistoryBatch | null) => void>();
      let disposed = false;
      const handle: HistoryRestoreHandle = {
        generation: 0,
        dispose: () => {
          if (disposed) return;
          disposed = true;
          useSubagentStore.getState().finishHistoryRestore(sid, subagentId);
          for (const settlePending of batchSettlers) {
            settlePending(null);
          }
          batchSettlers.clear();
          for (const batchHandle of batchHandles) {
            batchHandle.dispose();
          }
          batchHandles.clear();
        },
      };
      subagentHistoryRestoreHandlesRef.current.set(key, handle);
      useSubagentStore.getState().beginHistoryRestore(sid, subagentId);

      const fetchSubagentHistoryBatch = (
        cursor: string | null,
        batchSeq: number,
      ): Promise<LoadedHistoryBatch | null> => new Promise((resolve) => {
        if (disposed) {
          resolve(null);
          return;
        }

        let settled = false;
        let batchHandle: HistoryRestoreHandle | null = null;
        const settle = (batch: LoadedHistoryBatch | null) => {
          if (settled) return;
          settled = true;
          batchSettlers.delete(settle);
          if (batchHandle) batchHandles.delete(batchHandle);
          resolve(batch);
        };
        batchSettlers.add(settle);

        batchHandle = fetchHistoryCursorBatch({
          sessionId: sid,
          subagentId,
          cursor,
          onReady: (result) => {
            settle({
              batchSeq,
              requestCursor: result.cursor.requestCursor,
              nextCursor: result.cursor.nextCursor,
              hasMore: result.cursor.hasMore,
              result,
            });
          },
          onFailure: () => {
            settle(null);
          },
          onError: (message) => console.warn('[subagent.history]', message),
        });
        batchHandles.add(batchHandle);
        void request(HISTORY_GET_METHOD, {
          session_id: sid,
          subagent_id: subagentId,
          cursor,
          limit: 50,
        }).catch((error) => {
          batchHandle?.dispose();
          settle(null);
          console.warn('[subagent.history] request failed', error);
        });
      });

      const restorePages = async () => {
        const cleanup = () => {
          handle.dispose();
          if (subagentHistoryRestoreHandlesRef.current.get(key) === handle) {
            subagentHistoryRestoreHandlesRef.current.delete(key);
          }
        };
        let hasSubagentHistory = false;
        const applyBatch = (batch: LoadedHistoryBatch) => {
          const items = batch.result.subagentReplay;
          if (items.length > 0) {
            hasSubagentHistory = true;
            applySubagentHistoryReplay(sid, items);
          }
        };

        const firstBatch = await fetchSubagentHistoryBatch(null, 1);
        if (disposed || !firstBatch) {
          cleanup();
          return;
        }
        applyBatch(firstBatch);

        const prefetchOutcome = await prefetchHistoryBatches({
          initialCursor: firstBatch.nextCursor,
          initialHasMore: firstBatch.hasMore,
          initialBatchSeq: 1,
          isCurrent: () => !disposed,
          fetchBatch: (nextCursor, nextBatchSeq) =>
            fetchSubagentHistoryBatch(nextCursor, nextBatchSeq),
          applyBatch,
          waitForNextPaint: async () => {},
        });
        if (disposed || prefetchOutcome !== 'completed') {
          cleanup();
          return;
        }
        if (!hasSubagentHistory) {
          useSubagentStore.getState().dropCachedSubagent(
            sid,
            subagentId,
            expectedRevision,
            expectedUpdatedAt,
          );
        }
        cleanup();
      };

      void restorePages().catch((error) => {
        handle.dispose();
        if (subagentHistoryRestoreHandlesRef.current.get(key) === handle) {
          subagentHistoryRestoreHandlesRef.current.delete(key);
        }
        console.warn('[subagent.history] restore failed', error);
      });
    }
  }, [applySubagentHistoryReplay, request]);

  const seedDiscoveredSubagents = useCallback((sid: string, ids: string[]) => {
    // Cold refresh has no in-memory roster; parent history.done lists on-disk
    // subagent buckets so we can seed ids and then pull per-subagent history
    // (GitCode #4887). Placeholder status is replaced by roster frames.
    if (!ids.length) return;
    const subagentStore = useSubagentStore.getState();
    let seeded = false;
    for (const subagentId of ids) {
      if (subagentStore.getRuntime(sid)?.subagentsById[subagentId]) continue;
      const event = normalizeSubagentStatusEvent({
        event_type: 'chat.subtask_update',
        session_id: sid,
        parent_session_id: sid,
        subagent_id: subagentId,
        display_name: subagentId,
        status: 'completed',
        revision: 0,
        created_at: 0,
        updated_at: 0,
      });
      if (!event || event.subagent.parent_session_id !== sid) continue;
      subagentStore.applyHistoryEvent(sid, event);
      seeded = true;
    }
    if (seeded) {
      restoreSubagentHistory(sid);
    }
  }, [restoreSubagentHistory]);

  const applyRecoveredSubagentToolHistory = useCallback((sid: string, items: HistoryToolReplayItem[]) => {
    const subagentStore = useSubagentStore.getState();
    const mergedToolReplay = mergeHistoryToolReplayItems(
      subagentToolReplayBySessionRef.current.get(sid) ?? [],
      items,
    );
    subagentToolReplayBySessionRef.current.set(sid, mergedToolReplay);
    const recoveredItems = recoverSubagentToolHistory(mergedToolReplay, sid);
    for (const recovered of recoveredItems) {
      const event = normalizeSubagentStatusEvent({ ...recovered.subagent, session_id: sid });
      if (event && event.subagent.parent_session_id === sid) {
        subagentStore.applyHistoryEvent(sid, event);
        if (event.subagent.status === 'closed') {
          subagentStore.applyToolStatus(
            sid,
            event.subagent.subagent_id,
            'closed',
            event.subagent.updated_at,
            event.subagent.task_description,
          );
        }
      }
      const recoveredSubagentId = typeof recovered.subagent.subagent_id === 'string'
        ? recovered.subagent.subagent_id.trim()
        : '';
      if (!recoveredSubagentId) continue;
      for (const turn of recovered.turns ?? []) {
        subagentStore.applyTurn(
          sid,
          recoveredSubagentId,
          turn.task_id,
          turn.task_description,
          turn.started_at,
        );
      }
      if (recovered.result) {
        subagentStore.applyResult(sid, recovered.result);
      }
    }
    if (recoveredItems.length > 0 && !getWebUIPluginPanelTabsStore('conversation.panel.right', sid).getPreference().panelId) {
      setSingleAgentPanelActiveTab('subagents', sid);
    }
    restoreSubagentHistory(sid);
  }, [restoreSubagentHistory, setSingleAgentPanelActiveTab]);

  const applyHistoryBatchResult = useCallback((
    sid: string,
    result: FetchHistoryCursorBatchResult,
    batchSeq: number,
  ) => {
    // 只 stamp 徽章：merge 完成卡只适合整批 replace（首次 history 恢复）。
    // 这里若再 merge，localStorage 里的完成卡不在本批 messages 里就会被再次注入，
    // prepend 又不按 id 去重，导致完成卡重复。
    prependMessages(
      sid,
      stampGoalObjectiveMessages(
        sid,
        result.messages.map((message) => ({ ...message, historyBatchSeq: batchSeq })),
      ),
    );
    if (result.contextUsageSnapshot) {
      useSessionStore.getState().receiveContextUsage(result.contextUsageSnapshot);
    }
    if (result.tokenUsageSnapshot) {
      useSessionStore.getState().receiveSessionTokenUsage(result.tokenUsageSnapshot);
    }
    for (const item of result.toolReplay) {
      if (item.kind === 'tool_call') {
        const n = normalizeToolCallPayload(item.payload);
        addToolCall(
          sid,
          {
            id: n.id,
            name: n.name,
            arguments: n.arguments,
            outputOrder: n.outputOrder,
            description: n.description,
            formatted_args: n.formatted_args,
            call_goal: n.call_goal,
            display_name: n.display_name,
            memberName: n.memberName,
            reviewer: n.reviewer,
          },
          {
            startedAt: item.at,
            agentTemplateName: readAgentTemplateName(item.payload),
            historyBatchSeq: batchSeq,
          }
        );
      } else {
        const n = normalizeToolResultPayload(item.payload);
        addToolResult(
          sid,
          {
            toolName: n.toolName,
            result: n.result,
            success: n.success,
            ...(n.pending ? { pending: true } : {}),
            toolCallId: n.toolCallId,
            summary: n.summary,
            skillTree: n.skillTree,
            ...(n.mermaid ? { mermaid: n.mermaid } : {}),
            ...(n.mcpApp ? { mcpApp: n.mcpApp } : {}),
            ...(n.timedOut ? { timedOut: true } : {}),
            ...(n.beamSearch ? { beamSearch: n.beamSearch } : {}),
            reviewer: n.reviewer,
          },
          { updatedAt: item.at }
        );
      }
    }
    if (result.discoveredSubagentIds.length > 0) {
      seedDiscoveredSubagents(sid, result.discoveredSubagentIds);
    }
    if (result.subagentReplay.length > 0) {
      applySubagentHistoryReplay(sid, result.subagentReplay);
    }
    if (result.toolReplay.length > 0) {
      applyRecoveredSubagentToolHistory(sid, result.toolReplay);
    }
    settleHistoricalToolExecutions(sid);

    const harnessStore = useHarnessStore.getState();
    const harnessRuntime = harnessStore.getRuntime(sid);
    for (const item of result.harnessReplay) {
      if (item.kind === 'harness_message') {
        const content = typeof item.payload.content === 'string' ? item.payload.content : '';
        const stage = typeof item.payload.stage === 'string' ? item.payload.stage : undefined;
        if (content) {
          harnessStore.addHarnessMessage(sid, content, stage);
          if (stage) {
            const existingStage = harnessRuntime?.stageResults.find((s) => s.stage === stage);
            if (existingStage?.status !== 'running') {
              harnessStore.updateStageResult(sid, {
                stage,
                stageLabel: content,
                status: 'running',
                messages: [],
                metrics: {},
              });
            }
          }
        }
      } else if (item.kind === 'harness_stage_result') {
        const stage = typeof item.payload.stage === 'string' ? item.payload.stage : '';
        const status = typeof item.payload.status === 'string' ? item.payload.status : 'success';
        const error = typeof item.payload.error === 'string' ? item.payload.error : undefined;
        const messages = Array.isArray(item.payload.messages) ? item.payload.messages : [];
        const metrics = item.payload.metrics || {};
        if (stage) {
          harnessStore.updateStageResult(sid, {
            stage,
            status: status as 'success' | 'failed' | 'timeout',
            error,
            messages,
            metrics,
          });
        }
      }
    }

    if (result.reasoningReplay.length > 0) {
      const store = useChatStore.getState();
      const current = store.runtimes[sid]?.reasoningSegments ?? [];
      const currentItems = current.map((segment) => ({
        // 后台逐批恢复会反复合并该列表；沿用 ID，避免已发布的折叠节点被重新挂载。
        id: segment.id,
        at: new Date(segment.startedAt + 1).toISOString(),
        text: segment.text,
        agentTemplateName: segment.agentTemplateName,
        // live 内存里的真实末帧时刻并入 replay，刷新重建后耗时终点不丢。
        updatedAt: segment.updatedAt,
        historyBatchSeq: segment.historyBatchSeq,
      }));
      store.restoreReasoningSegments(sid, [
        ...result.reasoningReplay.map((item) => ({ ...item, historyBatchSeq: batchSeq })),
        ...currentItems,
      ]);
    }
  }, [addToolCall, addToolResult, applyRecoveredSubagentToolHistory, applySubagentHistoryReplay, prependMessages, seedDiscoveredSubagents, settleHistoricalToolExecutions]);

  const fetchHistoryBatch = useCallback(async (
    sid: string,
    cursor: string,
    batchSeq: number,
  ): Promise<LoadedHistoryBatch | null> => {
    const batchKey = `${encodeURIComponent(sid)}:${cursor}`;
    const existingPromise = historyBatchPromisesRef.current.get(batchKey);
    if (existingPromise) return existingPromise;

    const promise = new Promise<LoadedHistoryBatch | null>((resolve) => {
      let settled = false;
      const settleCanceled = () => settle(null);
      const settle = (batch: LoadedHistoryBatch | null) => {
        if (settled) return;
        settled = true;
        if (historyBatchCancelRef.current.get(batchKey) === settleCanceled) {
          historyBatchCancelRef.current.delete(batchKey);
        }
        historyBatchHandlesRef.current.delete(batchKey);
        historyBatchPromisesRef.current.delete(batchKey);
        resolve(batch);
      };
      historyBatchCancelRef.current.set(batchKey, settleCanceled);

      const batchHandle = fetchHistoryCursorBatch({
        sessionId: sid,
        cursor,
        onReady: (result) => {
          historyCursorFailuresRef.current.delete(sid);
          settle({
            batchSeq,
            requestCursor: result.cursor.requestCursor,
            nextCursor: result.cursor.nextCursor,
            hasMore: result.cursor.hasMore,
            result,
          });
        },
        onFailure: (failure) => {
          historyCursorFailuresRef.current.set(sid, failure);
          settle(null);
        },
        onError: (message) => {
          console.warn('[history.cursor]', message);
        },
      });
      historyBatchHandlesRef.current.set(batchKey, batchHandle);

      void requestWithClientContextRetry(request, HISTORY_GET_METHOD, {
        session_id: sid,
        cursor,
        limit: 50,
      }).catch((error) => {
        batchHandle.dispose();
        if (historyBatchHandlesRef.current.get(batchKey) === batchHandle) {
          historyBatchHandlesRef.current.delete(batchKey);
        }
        console.error('Failed to load older history:', error);
        settle(null);
      });
    });
    historyBatchPromisesRef.current.set(batchKey, promise);
    return promise;
  }, [request]);

  const applyLoadedHistoryBatch = useCallback((
    sid: string,
    batch: LoadedHistoryBatch,
  ): boolean => {
    const runtime = useChatStore.getState().runtimes[sid];
    const current = runtime?.historyPagerMeta;
    if (!current || !canApplyHistoryCursorBatch(current, {
      requestCursor: batch.requestCursor,
      nextCursor: batch.nextCursor,
      hasMore: batch.hasMore,
      batchSeq: batch.batchSeq,
      snapshotId: batch.result.cursor.snapshotId,
      snapshotEnd: batch.result.cursor.snapshotEnd,
    })) {
      return false;
    }

    const revealTarget = historyRevealTargetRef.current.get(sid) ?? 0;
    const shouldPublish = revealTarget >= batch.batchSeq;
    if (shouldPublish && sessionIdRef.current === sid) {
      setHistoryPrepending(true);
    }
    applyHistoryBatchResult(sid, batch.result, batch.batchSeq);
    setHistoryPagerMeta(sid, {
      nextCursor: batch.nextCursor,
      hasMore: batch.hasMore,
      snapshotId: current.snapshotId,
      snapshotEnd: current.snapshotEnd,
      loadedBatchSeq: batch.batchSeq,
      publishedBatchSeq: shouldPublish ? batch.batchSeq : current.publishedBatchSeq,
      historyComplete: !batch.hasMore,
    });
    if (shouldPublish) {
      historyRevealTargetRef.current.delete(sid);
      window.requestAnimationFrame(() => {
        if (sessionIdRef.current === sid) {
          setHistoryPrepending(false);
          setHistoryLoadingMore(false);
        }
      });
    }
    return true;
  }, [applyHistoryBatchResult, setHistoryPagerMeta]);

  const startBackgroundHistoryPrefetch = useCallback((sid: string) => {
    const initialMeta = useChatStore.getState().runtimes[sid]?.historyPagerMeta;
    if (!initialMeta?.hasMore || !initialMeta.nextCursor || historyLoadingSessionsRef.current.has(sid)) {
      return;
    }
    const token = (historyBackgroundPrefetchTokensRef.current.get(sid) ?? 0) + 1;
    historyBackgroundPrefetchTokensRef.current.set(sid, token);
    historyLoadingSessionsRef.current.add(sid);
    setHistoryRetryAvailable(sid, false);

    void (async () => {
      try {
        const outcome = await prefetchHistoryBatches({
          initialCursor: initialMeta.nextCursor,
          initialHasMore: initialMeta.hasMore,
          initialBatchSeq: initialMeta.loadedBatchSeq,
          isCurrent: () => token === historyBackgroundPrefetchTokensRef.current.get(sid),
          fetchBatch: (cursor, batchSeq) =>
            fetchHistoryBatch(sid, cursor, batchSeq),
          applyBatch: (batch) => applyLoadedHistoryBatch(sid, batch),
          waitForNextPaint,
        });
        if (
          outcome === 'failed' &&
          token === historyBackgroundPrefetchTokensRef.current.get(sid)
        ) {
          const failure = historyCursorFailuresRef.current.get(sid);
          if (failure?.code === 'HISTORY_SNAPSHOT_CHANGED') {
            setHistoryPagerMeta(sid, null);
            if (sessionIdRef.current === sid) {
              setHistoryBootstrapKey((value) => value + 1);
            }
          } else {
            setHistoryRetryAvailable(sid, true);
            historyRevealTargetRef.current.delete(sid);
            if (sessionIdRef.current === sid) {
              setHistoryLoadingMore(false);
              setHistoryPrepending(false);
            }
          }
        }
      } finally {
        historyLoadingSessionsRef.current.delete(sid);
      }
    })();
  }, [
    applyLoadedHistoryBatch,
    fetchHistoryBatch,
    setHistoryRetryAvailable,
  ]);

  const upsertSessionMetadata = useCallback((session: Session, options: { setCurrent?: boolean } = {}) => {
    const sessionStore = useSessionStore.getState();
    const exists = sessionStore.sessions.some((item) => item.session_id === session.session_id);
    if (exists) {
      sessionStore.updateSession(session.session_id, session);
    } else {
      sessionStore.addSession(session);
    }
    if (options.setCurrent) {
      sessionStore.setCurrentSession(session);
    }
  }, []);

  // A failed metadata read is not the same as a missing session. Authentication
  // rejections are tracked so the restore path can ask the user to sign in
  // instead of reporting that the conversation no longer exists.
  const sessionAuthRequiredRef = useRef<Set<string>>(new Set());

  const fetchSessionMetadata = useCallback(async (targetSessionId: string): Promise<Session | null> => {
    const ownerStateRevision = organizationOwnerStateRevision(targetSessionId);
    const initialRuntime = useChatStore.getState().getRuntime(targetSessionId);
    const snapshotTurnRevision = initialRuntime?.turnRevision ?? 0;
    const workspace = getWorkspaceContext();
    const modeRevision = getWorkspaceModeRevision();
    const queueSnapshot = useChatStore.getState().beginQueuedSessionMessageSnapshot(targetSessionId);
    let requestEpoch = browserClientCapabilities.getEpoch();
    try {
      // 登录回跳/重连会换代：请求已等到声明就绪，这里再容忍一次上下文换代，
      // 避免把“重连中”误报成“会话不存在”。
      let response: (Session & { runtime?: { recovery_pending?: boolean } }) | null = null;
      for (let attempt = 0; attempt < 2; attempt += 1) {
        requestEpoch = browserClientCapabilities.getEpoch();
        if (sessionContextChanged(targetSessionId, requestEpoch, workspace)) return null;
        const current = await requestWithClientContextRetry<Session & { runtime?: { recovery_pending?: boolean } }>(
          request,
          'session.get_metadata',
          { session_id: targetSessionId },
          () => workspace !== getWorkspaceContext() || !nativeConnections.isCurrent(targetSessionId),
        );
        if (!sessionContextChanged(targetSessionId, requestEpoch, workspace)) {
          response = current;
          break;
        }
      }
      if (!response) return null;
      const { queued_session_messages: queuedMessages, can_continue_queued_session_messages: canContinueQueuedMessages, ...session } = response;
      if ((session as unknown as Record<string, unknown>).archived === true) {
        if (sessionIdRef.current === targetSessionId) {
          navigate({ kind: 'chat-new' }, { replace: true });
        }
        return null;
      }
      if (Array.isArray(queuedMessages)) {
        useChatStore.getState().reconcileQueuedSessionMessageSnapshot(
          targetSessionId,
          queueSnapshot,
          queuedMessages
            .filter((message) => message.status === 'queued' && message.target_session_id === targetSessionId)
            .map((message) => ({
              messageId: message.message_id,
              sourceSessionId: message.source_session_id,
              sourceTitle: message.source_title,
              content: message.content,
            }))
        );
      }
      useChatStore.getState().setCanContinueQueuedSessionMessages(
        targetSessionId,
        canContinueQueuedMessages === true,
      );
      // Metadata can report aggregate child activity after the Owner has stopped.
      // Only restore a persisted stop if no newer organization action raced this query.
      if (
        session.organization_owner_stopped === true && !isOrganizationOwnerStopped(targetSessionId) &&
        organizationOwnerStateRevision(targetSessionId) === ownerStateRevision
      ) {
        setOrganizationOwnerStopped(targetSessionId, true);
      }
      if (isOrganizationOwnerStopped(targetSessionId)) {
        session.is_processing = false;
        session.status = 'interrupted';
      }
      // Enterprise HTTP refresh: rebuild pause UI from AgentServer pool state.
      // Do this before history merge so later team-board restore can re-freeze.
      const currentRuntime = useChatStore.getState().getRuntime(targetSessionId);
      const stalePause = session.is_paused === true && (currentRuntime?.turnRevision ?? 0) !== snapshotTurnRevision;
      if (stalePause) {
        // Keep the newer turn's state in the session lists as well as the chat.
        session.is_paused = currentRuntime?.isPaused ?? false;
        session.is_processing = currentRuntime?.isProcessing ?? false;
      } else if (session.is_paused === true) {
        useChatStore.getState().setPaused(targetSessionId, true);
        useChatStore.getState().setProcessing(targetSessionId, false);
        useChatStore.getState().setThinking(targetSessionId, false);
        useSessionStore.getState().freezeRunningTeamTasks(targetSessionId);
        session.is_processing = false;
      }
      const runtime = useChatStore.getState().getRuntime(targetSessionId);
      // Cursor recovery still owns the wire order while recovery_pending=true.
      // Preserve the one-shot reconnect allowance until a non-pending snapshot;
      // a response without an activity field must not consume it either.
      const hasProcessingSnapshot = typeof session.is_processing === 'boolean';
      const recoveryPending = response.runtime?.recovery_pending === true;
      const allowDowngrade = hasProcessingSnapshot && !recoveryPending
        ? metadataDowngradeAllowedRef.current.delete(targetSessionId)
        : false;
      let interruptSettled = runtime?.interruptSettledEpoch != null;
      // Recovery can return a pending snapshot after the client has cleared its local recovery flag.
      const recoveringExecution = recoveryPending || (
        hasProcessingSnapshot
        && nativeConnections.isRecoveringExecution(targetSessionId)
      );
      const snapshotMatchesCurrentTurn =
        (runtime?.turnRevision ?? 0) === snapshotTurnRevision;
      // A Goal terminal (and pause/cancel) is authoritative for this turn, but
      // Gateway metadata can remain busy until its stream bookkeeping retires.
      // Filter that stale snapshot before either session store sees it; otherwise
      // the sidebar spinner can relight even when the chat runtime stays idle.
      if (
        session.is_processing === true
        && !recoveringExecution
        && snapshotMatchesCurrentTurn
        && !maySnapshotRelightProcessing(true, interruptSettled, allowDowngrade)
      ) {
        session.is_processing = false;
        if (session.status === 'processing') session.status = 'idle';
      } else if (session.is_processing === true && interruptSettled && allowDowngrade) {
        // The first snapshot after a reconnect is allowed to restore genuine
        // work. End the old settle window so later recovery echoes stay valid.
        useChatStore.getState().clearInterruptSettled(targetSessionId);
        interruptSettled = false;
      }
      upsertSessionMetadata(session, { setCurrent: sessionIdRef.current === targetSessionId });
      if (modeRevision === getWorkspaceModeRevision()) {
        useWorkspaceStore.getState().upsertSession(session);
      }
      // is_processing 由 Gateway 在 session.get_metadata 响应入队前读取当前
      // session 的运行态并覆盖，不是磁盘 metadata 的历史值。刷新页面时用这条
      // 明确状态恢复停止按钮；之后同一 WebSocket 上的 processing_status 事件
      // 继续按发送顺序推进状态机。
      //
      // 企业版 cron 执行态走 /sessions/{id}/live，不写进 web channel 的 busy 表，
      // metadata 常误报 false。乐观宽限期内挡住误报；权威 idle / 宽限过期必须放行。
      if (!stalePause && typeof session.is_processing === 'boolean' && response.runtime?.recovery_pending !== true) {
        const localProcessing = runtime?.isProcessing ?? false;
        const locallyBusy = runtime?.foregroundIsProcessing === true;
        const trackedLastRun = Object.values(useCronStore.getState().lastRunSessionId).includes(
          targetSessionId,
        );
        // The cursor recovery owns settlement while it can still replay the terminal output.
        const mayDowngrade = allowDowngrade && !recoveringExecution && snapshotMatchesCurrentTurn;
        if (
          (session.is_processing || mayDowngrade || !locallyBusy)
          && maySnapshotRelightProcessing(session.is_processing, interruptSettled, allowDowngrade)
          && !shouldKeepLocalCronProcessing(targetSessionId, session.is_processing, localProcessing, {
            // 统一会话未必 cron_ 前缀，靠 cron_id / lastRun 放行
            hasCronMetadata: Boolean(session.cron_id) || trackedLastRun,
            // 组织负责人停止是权威空闲，不能被守卫吞掉
            authoritativeIdle:
              session.organization_owner_stopped === true
              || isOrganizationOwnerStopped(targetSessionId),
          })
        ) {
          setProcessing(targetSessionId, session.is_processing);
          if (!session.is_processing) {
            setThinking(targetSessionId, false);
          }
        }
      }
      if (session.session_equipment && typeof session.session_equipment === 'object') {
        restoreSessionEquipment(targetSessionId, session.session_equipment);
      }
      if (sessionIdRef.current === targetSessionId) {
        setMissingSessionId((current) => (current === targetSessionId ? null : current));
        if (Object.prototype.hasOwnProperty.call(session, 'agent_group_name')) {
          const pendingAgentGroupBinding = useSessionStore.getState()
            .getRuntime(targetSessionId)?.agentGroupBindingPending;
          const sessionGroupBinding = typeof session.agent_group_name === 'string'
            ? session.agent_group_name.trim()
            : '';
          // 首次 chat.send 的 session metadata 可能先于后端绑定落盘返回空值。
          // 保留本地乐观锁，交给 reconcileAgentGroupBinding 的成功/失败结果收敛，
          // 避免路由恢复的 metadata 读回把发送瞬间的锁定提前清掉。
          const confirmedAgentGroupBinding = useSessionStore.getState()
            .getRuntime(targetSessionId)?.agentGroupBinding;
          if (sessionGroupBinding || (!pendingAgentGroupBinding && !confirmedAgentGroupBinding)) {
            useSessionStore.getState().setAgentGroupBinding(targetSessionId, sessionGroupBinding || null);
            if (!sessionGroupBinding && !pendingAgentGroupBinding && !confirmedAgentGroupBinding) {
              // 旧版本允许在已有普通 Team 上留下专家团草稿；该会话并没有可绑定的
              // 首次构建窗口，恢复 metadata 时一并清掉，避免后续发送再次提交非法字段。
              useSessionStore.getState().clearAgentGroupSelectionIntent(targetSessionId);
            }
          }
        }
        const sessionGroupId = typeof session.agent_group_name === 'string'
          ? session.agent_group_name.trim()
          : '';
        useSessionStore.getState().setTeamLeaderIdentity(
          targetSessionId,
          sessionGroupId && Object.prototype.hasOwnProperty.call(session, 'team_leader_identity')
            ? normalizeTeamLeaderIdentity(session.team_leader_identity)
            : null,
        );
        useSessionStore.getState().setTeamGroupIdentity(
          targetSessionId,
          sessionGroupId && Object.prototype.hasOwnProperty.call(session, 'team_group_identity')
            ? normalizeTeamGroupIdentity(session.team_group_identity)
            : null,
        );
        // 同 handleRestoreSession：拿到后端 metadata 里的 model 后还原 selectedModelName，
        // 覆盖"targetSession 为空、走 loadSessionMetadata"这条恢复路径（如从 cron 触发
        // 会话列表点进来的占位 session 之后补全元数据的场景，bug002）。
        // Prefer stable model_selection when present; never restore a group from active_model/model name.
        restoreSessionModelSelection(targetSessionId, session?.model_selection, session?.model);
        // 恢复会话时同步 swarmflow 开关 + budget：后端 metadata 里的
        // session_swarmflow_config 是上次会话持久化的配置，刷新/重进后读回。
        const sfConfig = (session as unknown as Record<string, unknown> | null)?.session_swarmflow_config;
        if (sfConfig && typeof sfConfig === 'object') {
          const cfg = sfConfig as {
            enable_swarmflow?: boolean;
            swarmflow_budget?: number | null;
          };
          if (cfg.enable_swarmflow) {
            useSessionStore.getState().setSwarmflowActive(
              targetSessionId,
              true,
              cfg.swarmflow_budget ?? undefined,
            );
            // 动态工作流优先：handleRestoreSession 可能已按 metadata.mode 点亮了
            // 计划标签（那一刻这份配置还没回来），这里把它灭掉，使两条恢复链路
            // 不论先后都收敛到「动态工作流开 → 计划灭」。
            enforceSwarmflowPlanPrecedence(targetSessionId);
          }
        }
        // 恢复会话时同步团队调度模式：团队建好后不可再改，前端只读展示。
        const sessionRecord = session as unknown as Record<string, unknown> | null;
        const restoredBootstrapMode = normalizeTeamBootstrapMode(
          sessionRecord?.session_team_bootstrap_mode,
        );
        const restoredDispatchMode = resolveRestoredTeamDispatchMode(
          sessionRecord?.session_team_dispatch_mode,
          restoredBootstrapMode,
        );
        if (restoredDispatchMode) {
          useSessionStore.getState().setTeamDispatchMode(targetSessionId, restoredDispatchMode);
        }
        if (restoredBootstrapMode) {
          useSessionStore.getState().setTeamBootstrapMode(targetSessionId, restoredBootstrapMode);
        }
        // 恢复会话时同步独立 Git 身份：后端把 chat.send 提交的设置镜像到 metadata.execution_settings。
        const restoredIdentity = restoredGitIdentity(sessionRecord);
        if (restoredIdentity !== undefined) {
          useSessionStore.getState().setIndependentGitIdentity(targetSessionId, restoredIdentity);
        }
      }
      sessionAuthRequiredRef.current.delete(targetSessionId);
      return session;
    } catch (error) {
      if (sessionContextChanged(targetSessionId, requestEpoch, workspace)) return null;
      if (isAuthRequiredError(error)) {
        sessionAuthRequiredRef.current.add(targetSessionId);
        console.warn('Session metadata requires authentication:', targetSessionId);
        return null;
      }
      sessionAuthRequiredRef.current.delete(targetSessionId);
      console.warn('Failed to fetch session metadata:', error);
      if (sessionIdRef.current === targetSessionId && (error as WebError | undefined)?.code === 'NOT_FOUND') {
        setMissingSessionId(targetSessionId);
      }
      return null;
    }
  }, [navigate, request, setProcessing, setThinking, upsertSessionMetadata]);

  const handleContinueQueuedSessionMessages = useCallback(async (targetSessionId: string) => {
    try {
      await request('session.message.continue_queued', { session_id: targetSessionId });
    } catch {
      toast.open({ content: t('network.resumeFailed'), variant: 'error' });
    }
  }, [request, t]);

  const loadSessionMetadata = useCallback((targetSessionId: string): Promise<Session | null> => {
    const requestKey = JSON.stringify([browserClientCapabilities.getEpoch(), getWorkspaceModeRevision(), targetSessionId]);
    const inFlight = sessionMetadataRequestsRef.current.get(requestKey);
    if (inFlight) return inFlight;
    const pending = fetchSessionMetadata(targetSessionId).finally(() => {
      if (sessionMetadataRequestsRef.current.get(requestKey) === pending) {
        sessionMetadataRequestsRef.current.delete(requestKey);
      }
    });
    sessionMetadataRequestsRef.current.set(requestKey, pending);
    return pending;
  }, [fetchSessionMetadata]);

  useEffect(() => {
    const pendingSessionId = designSessionPendingRestore(
      route.kind,
      route.kind === 'design-project' ? route.sessionId : null,
      NEW_CONVERSATION_ID,
    );
    if (!pendingSessionId || !isConnected) return undefined;
    const current = getDesignModelGate();
    if (!current || current.sessionId !== pendingSessionId || current.status !== 'loading') return undefined;
    const attempt = current.attempt;
    let cancelled = false;
    sessionIdRef.current = pendingSessionId;
    useSessionStore.getState().ensureRuntime(pendingSessionId);
    void loadSessionMetadata(pendingSessionId).then((session) => {
      if (cancelled) return;
      const latest = getDesignModelGate();
      if (
        !latest
        || latest.sessionId !== pendingSessionId
        || latest.attempt !== attempt
        || latest.status !== 'loading'
      ) return;
      if (session) {
        useSessionStore.getState().ensureRuntime(pendingSessionId);
        restoreSessionModelSelection(pendingSessionId, session.model_selection, session.model);
      }
      publishDesignModelGate({
        sessionId: pendingSessionId,
        status: session ? 'ready' : 'failed',
        attempt,
      });
    });
    return () => {
      cancelled = true;
    };
  }, [designModelGate, isConnected, loadSessionMetadata, route]);

  // 获取服务端配置（通过 WS 方法）
  const fetchConfig = useCallback(async (attempt = 0): Promise<void> => {
    const contextEpoch = browserClientCapabilities.getEpoch();
    try {
      const memoryRevision = getMemoryRevision();
      const config = await request<Record<string, unknown>>('config.get');
      if (contextEpoch !== browserClientCapabilities.getEpoch()) return;
      applyMemorySnapshot(config.memory_portal_enabled, memoryRevision);
      setA2UIFeatureEnabled(normalizeA2UIEnabled(config.a2ui_enabled));
      setRSIFeatureEnabled(normalizeRSIEnabled(config.rsi_enabled));
      setREAFeatureEnabled(normalizeREAEnabled(config.rea_enabled));
      setTrajectoryDiagnosisEnabled(
        normalizeTrajectoryDiagnosisEnabled(config.trajectory_ui_diagnosis_enabled),
      );
      setTeamOrganizationUiEnabled(config.team_organization_ui_enabled);
      setComfyuiWorkflowEnabled(config.comfyui_workflow_enabled);
      setTeamScheduledDispatchEnabled(config.team_scheduled_dispatch_enabled);
      setServerConfig(config);
      setConfigError(null);
      if (!modelSetupGuideEvaluatedRef.current) {
        modelSetupGuideEvaluatedRef.current = true;
        if (!isEnterprise() && (shouldPreviewModelSetupGuide() || isSetupGuideEnabled(config.setup_guide_enabled))) {
          setActiveNav('chat');
          setModelSetupGuideStep(1);
        }
      }
    } catch (error) {
      if (contextEpoch !== browserClientCapabilities.getEpoch()) return;
      // 冷启动/重启窗口内，首个客户端能力快照到达前的请求没有插件凭证，
      // 可能被插件策略拒绝；按退避重试，不要立刻渲染成配置错误。
      if (!browserClientCapabilities.hasUsableDeclarations()
        && attempt < CONFIG_RETRY_DELAYS_MS.length) {
        if (browserClientCapabilities.isAwaitingDeclarations()) {
          await waitForFirstDeclarations(CONFIG_RETRY_DELAYS_MS[attempt]);
        } else {
          await new Promise((resolve) => window.setTimeout(resolve, CONFIG_RETRY_DELAYS_MS[attempt]));
        }
        if (contextEpoch !== browserClientCapabilities.getEpoch()) return;
        return fetchConfig(attempt + 1);
      }
      console.error('Failed to fetch config:', error);
      setServerConfig(null);
      setConfigError(t('app.configError'));
    }
    // 同步获取多模型列表与模型组目录
    try {
      const resp = await request<{ models: ModelEntry[]; active_model: string; model_groups?: unknown }>('models.list');
      if (contextEpoch !== browserClientCapabilities.getEpoch()) return;
      if (resp?.models) {
        setAvailableModels(resp.models, resp.active_model);
      }
      setAvailableModelGroups(parseModelGroups(resp?.model_groups));
    } catch (error) {
      if (contextEpoch !== browserClientCapabilities.getEpoch()) return;
      console.warn('Failed to fetch models list:', error);
    }
  }, [request, t, setAvailableModelGroups, setAvailableModels]);

  useEffect(() => {
    if (isEnterprise() || !FEATURE_APP_UPDATER_UI || !isConnected || startupUpdateCheckRef.current) {
      return;
    }
    startupUpdateCheckRef.current = true;
    const timeoutId = window.setTimeout(() => {
      void request('updater.check', { manual: false })
        .then((payload) => {
          window.dispatchEvent(new CustomEvent('jiuwenswarm:updater-status', { detail: payload }));
        })
        .catch((updateError) => {
          console.warn('Startup updater check failed:', updateError);
        });
    }, 5000);
    return () => {
      window.clearTimeout(timeoutId);
    };
  }, [isConnected, request]);

  const clearRestartAutoCloseTimer = useCallback(() => {
    if (restartAutoCloseTimerRef.current != null) {
      window.clearTimeout(restartAutoCloseTimerRef.current);
      restartAutoCloseTimerRef.current = null;
    }
  }, []);

  const closeRestartModal = useCallback(() => {
    clearRestartAutoCloseTimer();
    setRestartModalOpen(false);
    setRestartSuccess(false);
    setRestartSeenDisconnect(false);
    setAppliedWithoutRestart(false);
  }, [clearRestartAutoCloseTimer]);

  const clearSaveToastTimer = useCallback(() => {
    if (saveToastTimerRef.current != null) {
      window.clearTimeout(saveToastTimerRef.current);
      saveToastTimerRef.current = null;
    }
  }, []);

  const showSaveToast = useCallback(() => {
    setSaveToastVisible(true);
    clearSaveToastTimer();
    saveToastTimerRef.current = window.setTimeout(() => {
      setSaveToastVisible(false);
      saveToastTimerRef.current = null;
    }, 3000);
  }, [clearSaveToastTimer]);

  const securityAlertTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const handleSecurityAlert = (e: CustomEvent) => {
      setSecurityAlertContent(e.detail.message);
      setSecurityAlertVisible(true);
      if (securityAlertTimerRef.current) {
        clearTimeout(securityAlertTimerRef.current);
      }
      securityAlertTimerRef.current = window.setTimeout(() => {
        setSecurityAlertVisible(false);
        securityAlertTimerRef.current = null;
      }, 5000);
    };
    window.addEventListener('security-alert', handleSecurityAlert as EventListener);
    return () => {
      window.removeEventListener('security-alert', handleSecurityAlert as EventListener);
      if (securityAlertTimerRef.current) clearTimeout(securityAlertTimerRef.current);
    };
  }, []);

  const handleConfigChanged = useCallback(() => {
    void fetchConfig();
  }, [fetchConfig]);

  const handleSettingsHasChangesChange = useCallback((hasChanges: boolean) => {
    settingsHasChangesRef.current = hasChanges;
  }, []);

  const handleModelsRefresh = useCallback(async () => {
    try {
      const resp = await request<{ models: ModelEntry[]; active_model: string; model_groups?: unknown }>('models.list');
      if (resp?.models) {
        setAvailableModels(resp.models, resp.active_model);
      }
      setAvailableModelGroups(parseModelGroups(resp?.model_groups));
    } catch (error) {
      console.warn('Failed to refresh models list:', error);
    }
  }, [request, setAvailableModelGroups, setAvailableModels]);

  // 登录态或账号变化时要丢掉上一个账号留在内存里的会话数据：运行时不清，历史回填会把
  // 同一份消息再灌一遍（界面上显示两份），也会把 A 账号的会话内容暴露给切过来的 B 账号。
  const authIdentityRef = useRef<{ islogin: boolean; userId: string | null } | null>(null);
  useEffect(() => {
    const onAuthChanged = (event: Event) => {
      void handleModelsRefresh();
      const { islogin, userId } = useAuthStore.getState();
      const previous = authIdentityRef.current;
      authIdentityRef.current = { islogin, userId };
      if (previous && (previous.islogin !== islogin || previous.userId !== userId)) {
        useChatStore.setState({ runtimes: {} });
        useSessionStore.getState().setSessions([]);
        sessionAuthRequiredRef.current.clear();
        // 正在恢复历史的会话已把实时事件闸门交给 beginHistoryRestore，不再挂在
        // pendingSessionEventReleasesRef 上；只清后者会让恢复结束时把上个账号缓冲的
        // 事件 flush 回已经清空的运行时。这里按“挂起中 / 恢复中 / 当前会话 / 子智能体”
        // 合并去重后一起丢弃。
        const heldSessionIds = new Set<string>(pendingSessionEventReleasesRef.current.keys());
        for (const restoringSessionId of historyRestoreHandlesRef.current.keys()) {
          heldSessionIds.add(restoringSessionId);
        }
        for (const key of subagentHistoryRestoreHandlesRef.current.keys()) {
          heldSessionIds.add(decodeURIComponent(key.split(':', 1)[0]));
        }
        if (sessionIdRef.current) heldSessionIds.add(sessionIdRef.current);
        for (const heldSessionId of heldSessionIds) {
          nativeConnections.discardSessionEvents(heldSessionId);
        }
        pendingSessionEventReleasesRef.current.clear();
        disposeInFlightHistoryHandles();
        historyAutoRetryRef.current.clear();
        historyRestoreFromPanelHintRef.current = false;
        const currentSessionId = sessionIdRef.current;
        if (currentSessionId && !isConversationDraft(currentSessionId)) {
          // 运行时已被清空，但当前会话的历史恢复 effect 不会因账号变化重跑，
          // 这里显式强制重拉一次，避免账号切换后当前会话一直空白。
          forcedHistoryRefreshRef.current.add(currentSessionId);
          setHistoryBootstrapKey((key) => key + 1);
        }
        window.dispatchEvent(new CustomEvent('jiuwen:sessions-refresh'));
      }
      if (!(event as CustomEvent<{ islogin?: boolean }>).detail?.islogin) return;
      setAuthToastVisible(true);
      if (authToastTimerRef.current != null) window.clearTimeout(authToastTimerRef.current);
      authToastTimerRef.current = window.setTimeout(() => {
        setAuthToastVisible(false);
        authToastTimerRef.current = null;
      }, 3000);
    };
    window.addEventListener('jiuwen:auth-changed', onAuthChanged);
    return () => {
      window.removeEventListener('jiuwen:auth-changed', onAuthChanged);
      if (authToastTimerRef.current != null) window.clearTimeout(authToastTimerRef.current);
    };
  }, [disposeInFlightHistoryHandles, handleModelsRefresh]);

  const detectExternalCli = useCallback(async (
    cliAgent: ExternalCliAgentKind,
    cliPath?: string,
    useBuiltin?: boolean,
  ) => {
    return request<{
      cli_agent: ExternalCliAgentKind;
      status: "ok" | "warning" | "missing" | "unsupported" | "unavailable";
      path?: string;
      builtin_path?: string;
      version?: string;
      reference_version?: string;
      message?: string;
    }>("external_cli.detect", {
      cli_agent: cliAgent,
      cli_path: cliPath || "",
      use_builtin: useBuiltin ? "true" : "false",
    });
  }, [request]);

  const validateExternalCliPaths = useCallback(async (paths: string[]) => {
    const payload = await request<{ results: Record<string, boolean | null> }>('external_cli.validate_paths', {
      paths,
    });
    return payload?.results ?? {};
  }, [request]);

  const pruneExternalCliPathHistories = useCallback(async (cliAgent: ExternalCliAgentKind, removePaths: string[]) => {
    const payload = await request<{ histories: string[] }>('external_cli.prune_path_histories', {
      cli_agent: cliAgent,
      remove_paths: removePaths,
    });
    return payload?.histories ?? [];
  }, [request]);

  const selectExternalCliPath = useCallback(async (cliAgent: ExternalCliAgentKind, initialPath?: string) => {
    const desktopPicker = window.pywebview?.api?.select_local_file_path;
    const title = t("config.externalCli.selectFileTitle", { agent: cliAgent });
    if (typeof desktopPicker === "function") {
      const selectedPath = await desktopPicker(initialPath || "", title);
      return selectedPath || null;
    }
    const payload = await request<{ path?: string | null; cancelled?: boolean }>(
      "path.select_file",
      {
        cli_agent: cliAgent,
        initial_path: initialPath || "",
        title,
      },
      { timeoutMs: 10 * 60 * 1000 },
    );
    if (payload?.cancelled || !payload?.path) {
      return null;
    }
    return payload.path;
  }, [request, t]);

  const getExternalCliDependencyInstallStatus = useCallback(
    async (cliAgent: ExternalCliAgentKind): Promise<ExternalCliDependencyInstallStatus> => {
      return request<ExternalCliDependencyInstallStatus>(
        "external_cli.install_status",
        { cli_agent: cliAgent },
        { timeoutMs: 10 * 1000 },
      );
    },
    [request],
  );

  useEffect(() => {
    persistExternalCliPendingChoices(externalCliPendingChoices);
  }, [externalCliPendingChoices]);

  useEffect(() => {
    if (!isConnected) return undefined;
    let cancelled = false;
    const restoreInstallStatuses = async () => {
      const results = await Promise.allSettled(
        EXTERNAL_CLI_AGENT_KINDS.map(async (agent) => {
          const status = await getExternalCliDependencyInstallStatus(agent);
          return [agent, status] as const;
        }),
      );
      if (cancelled) return;
      const restored: ExternalCliInstallStatuses = {};
      for (const result of results) {
        if (result.status === 'fulfilled') restored[result.value[0]] = result.value[1];
      }
      if (Object.keys(restored).length === 0) return;
      setExternalCliInstallStatuses((current) => ({ ...current, ...restored }));
    };
    void restoreInstallStatuses();
    return () => {
      cancelled = true;
    };
  }, [getExternalCliDependencyInstallStatus, isConnected]);

  const trackExternalCliDependencyInstalls = useCallback((statuses: ExternalCliInstallStatuses) => {
    // Merge, not replace: a save response may only carry a subset of agents
    // (e.g. the one just committed), and replacing would drop another agent's
    // in-flight install state and stop its progress updates.
    setExternalCliInstallStatuses((current) => ({ ...current, ...statuses }));
  }, []);

  const updateExternalCliInstallStatus = useCallback(
    (cliAgent: ExternalCliAgentKind, status: ExternalCliDependencyInstallStatus) => {
      setExternalCliInstallStatuses((current) => ({ ...current, [cliAgent]: status }));
    },
    [],
  );

  const permissionRequestsRef = useRef(new Map<string, Promise<boolean>>());
  const [permissionControlsPending, setPermissionControlsPending] = useState<ReadonlySet<string>>(new Set());
  const commitPermissionDraft = useCallback((targetId: string) => {
    const previous = permissionRequestsRef.current.get(targetId);
    if (previous) return previous;
    setPermissionControlsPending((current) => new Set(current).add(targetId));
    const pending = (async () => {
      await previous;
      const draft = permissionDraftsRef.current[targetId];
      if (!draft) return true;
      try {
        const state = await request<{ permission_selection: import('./types').PermissionSelection; read_only: boolean }>(
          'session.permission.get', { session_id: targetId },
        );
        if (state.read_only || useSessionStore.getState().getRuntime(targetId)?.mode !== 'agent') {
          throw new Error(t('chat.sessionModeSwitch.busy'));
        }
        const confirmed = readSessionPermissionSelection(state.permission_selection);
        if (confirmed) useSessionStore.getState().updateSession(targetId, { permission_selection: confirmed });
        if (permissionDraftsRef.current[targetId] !== draft) return false;
        if (draft.revision !== null && draft.revision !== state.permission_selection?.revision) {
          throw new Error(t('chat.sessionModeSwitch.conflict'));
        }
        const result = await request<{ permission_selection: import('./types').PermissionSelection }>(
          'session.permission.set', {
            session_id: targetId, profile: draft.profile, revision: state.permission_selection?.revision ?? null,
          },
        ).catch(async (error) => {
          const recovered = await request<{ permission_selection: import('./types').PermissionSelection }>(
            'session.permission.get', { session_id: targetId },
          );
          if (recovered.permission_selection?.profile !== draft.profile
            || recovered.permission_selection.revision <= (state.permission_selection?.revision ?? -1)) throw error;
          return recovered;
        });
        const selection = readSessionPermissionSelection(result.permission_selection);
        if (!selection) throw new Error(t('chat.sessionModeSwitch.uncertain'));
        useSessionStore.getState().updateSession(targetId, { permission_selection: selection });
        useWorkspaceStore.getState().patchSession(targetId, { permission_selection: selection });
        setPermissionDrafts((drafts) => {
          if (drafts[targetId] !== draft) return drafts;
          const { [targetId]: _confirmed, ...remaining } = drafts;
          return remaining;
        });
        return true;
      } catch (error) {
        toast.open({ content: t('chat.sessionModeSwitch.failed', {
          error: error instanceof Error ? error.message : String(error),
        }), variant: 'error' });
        return false;
      }
    })();
    permissionRequestsRef.current.set(targetId, pending);
    void pending.finally(() => {
      if (permissionRequestsRef.current.get(targetId) === pending) permissionRequestsRef.current.delete(targetId);
      setPermissionControlsPending((current) => {
        const remaining = new Set(current);
        remaining.delete(targetId);
        return remaining;
      });
    });
    return pending;
  }, [request, setPermissionDrafts, t]);

  const savePermissionSilent = useCallback(async (updates: Record<string, string>) => {
    const profile = updates.permissions_profile;
    if (sessionIdRef.current !== sessionId || (!isConversationDraft(sessionId) && !canControlPermission)) return;
    if (permissionRequestsRef.current.has(sessionId)) {
      toast.open({ content: t('chat.sessionModeSwitch.uncertain'), variant: 'error' });
      return;
    }
    if (profile !== 'default' && profile !== 'automatic' && profile !== 'full_access') return;
    const saved = useSessionStore.getState().getRuntime(sessionId)?.permissionSelection;
    setPermissionDrafts((drafts) => ({
      ...drafts, [sessionId]: { profile, revision: saved?.revision ?? null },
    }));
    if (!isConversationDraft(sessionId)) await commitPermissionDraft(sessionId);
  }, [canControlPermission, commitPermissionDraft, sessionId, setPermissionDrafts, t]);

  useEffect(() => {
    if (!canControlPermission || !isConnected || isProcessing || isConversationDraft(sessionId)) return;
    let disposed = false;
    void request<{ permission_selection?: import('./types').PermissionSelection }>(
      'session.permission.get', { session_id: sessionId },
    ).then(({ permission_selection }) => {
      if (disposed) return;
      const selection = readSessionPermissionSelection(permission_selection);
      if (selection) {
        useSessionStore.getState().updateSession(sessionId, { permission_selection: selection });
        useWorkspaceStore.getState().patchSession(sessionId, { permission_selection: selection });
      }
    }).catch(() => undefined);
    return () => { disposed = true; };
  }, [canControlPermission, isConnected, isProcessing, mode, request, sessionId]);

  const applyConfigSaveUiState = useCallback((appliedWithoutRestart: boolean) => {
    setConfigError(null);
    setRestartModalOpen(true);
    setRestartSuccess(false);
    setRestartSeenDisconnect(false);
    setAppliedWithoutRestart(appliedWithoutRestart);
    clearRestartAutoCloseTimer();
    if (appliedWithoutRestart) {
      setRestartSuccess(true);
      restartAutoCloseTimerRef.current = window.setTimeout(() => {
        closeRestartModal();
      }, 5000);
    }
  }, [clearRestartAutoCloseTimer, closeRestartModal]);

  const saveSymphonyEnabled = useCallback(async (enabled: boolean) => {
    const updates = { symphony_enabled: enabled ? 'true' : 'false' };
    const result = await request<{ updated?: string[]; applied_without_restart?: boolean }>(
      'config.set',
      updates,
    );
    setServerConfig((prev) => ({ ...(prev ?? {}), ...updates }));
    setConfigError(null);
    const appliedWithoutRestart = result?.applied_without_restart === true;
    if (!appliedWithoutRestart) {
      applyConfigSaveUiState(false);
    }
    return appliedWithoutRestart;
  }, [applyConfigSaveUiState, request]);

  useEffect(() => {
    if (!restartModalOpen || restartSuccess) {
      return;
    }
    if (!isConnected) {
      setRestartSeenDisconnect(true);
      return;
    }
    if (restartSeenDisconnect && isConnected) {
      setRestartSuccess(true);
      clearRestartAutoCloseTimer();
      restartAutoCloseTimerRef.current = window.setTimeout(() => {
        closeRestartModal();
      }, 5000);
    }
  }, [
    clearRestartAutoCloseTimer,
    closeRestartModal,
    isConnected,
    restartModalOpen,
    restartSeenDisconnect,
    restartSuccess,
  ]);

  // 连接状态提示：断连期间在右上角挂一条常驻 toast（不自动消失），重连后收起；
  // 携带业务 id，配置加载/语言切换导致文案变化时原地更新，始终只有一条。
  const connectionToastKeyRef = useRef<number | null>(null);
  const connectionStatusText = serverConfig ? t('connection.connecting') : t('connection.loadingConfig');
  useEffect(() => {
    if (isConnected) {
      if (connectionToastKeyRef.current !== null) {
        toast.close(connectionToastKeyRef.current);
        connectionToastKeyRef.current = null;
      }
      return;
    }
    connectionToastKeyRef.current = toast.open({
      // 保留旧 DOM 契约：外层 app-connection-toast 定位，内层 message 元素带
      // data-variant="connecting|loadingConfig"；id 仅作业务去重键，不进 DOM
      id: 'app-connection-toast-message',
      content: (
        <span data-testid="app-connection-toast-message" data-variant={serverConfig ? 'connecting' : 'loadingConfig'}>
          {connectionStatusText}
        </span>
      ),
      duration: 0,
      position: 'right',
      variant: 'info',
      icon: <LoadingSpinner size={14} />,
      closable: false,
      testId: 'app-connection-toast',
    });
  }, [isConnected, connectionStatusText]);

  useEffect(() => {
    return () => {
      clearRestartAutoCloseTimer();
      clearSaveToastTimer();
    };
  }, [clearRestartAutoCloseTimer, clearSaveToastTimer]);

  const fetchConfigRef = useRef(fetchConfig);
  fetchConfigRef.current = fetchConfig;

  const configInitializationRef = useRef<{ context: string; pending: Promise<void> } | null>(null);
  useEffect(() => {
    if (!isConnected) {
      configInitializationRef.current = null;
      return;
    }
    if (!clientRequestContextReady) return;
    const contextEpoch = browserClientCapabilities.getEpoch();
    const initialization = configInitializationRef.current;
    const pending = initialization?.context === clientRequestContext ? initialization.pending : fetchConfigRef.current();
    configInitializationRef.current = { context: clientRequestContext, pending };
    let cancelled = false;
    void (async () => {
      await pending;
      if (!cancelled && contextEpoch === browserClientCapabilities.getEpoch()) setInitialDataLoaded(true);
    })();
    return () => {
      cancelled = true;
    };
  }, [clientRequestContext, clientRequestContextReady, isConnected]);

  const initialProjectsLoadedRef = useRef(false);

  useEffect(() => {
    if (!initialDataLoaded || !isConnected || !clientRequestContextReady || initialProjectsLoadedRef.current) {
      return;
    }
    let cancelled = false;
    const retryDelaysMs = [2000, 5000, 10000, 15000, 30000];
    const reloadCronJobs = async () => {
      // 项目列表重试成功 ≈ 路由/Agent 侧已可用；顺带补拉定时任务，
      // 覆盖「WS 已连上但 Agent Pod 更晚就绪」时 onConnect 那一次失败的情况。
      if (cancelled) return;
      if (await useCronStore.getState().loadJobs()) return;
      for (const delayMs of retryDelaysMs) {
        await new Promise((resolve) => setTimeout(resolve, delayMs));
        if (cancelled) return;
        if (await useCronStore.getState().loadJobs()) return;
      }
    };
    const run = async () => {
      if (await loadProjects()) {
        if (!cancelled) initialProjectsLoadedRef.current = true;
        await reloadCronJobs();
        return;
      }
      for (const delayMs of retryDelaysMs) {
        await new Promise((resolve) => setTimeout(resolve, delayMs));
        if (cancelled) return;
        if (await loadProjects()) {
          if (!cancelled) initialProjectsLoadedRef.current = true;
          await reloadCronJobs();
          return;
        }
      }
    };
    void run();
    return () => {
      cancelled = true;
    };
  }, [clientRequestContext, clientRequestContextReady, initialDataLoaded, isConnected, loadProjects]);

  // 记录连接状态跃迁：断线期间终态事件可能丢失，重连后允许用一次元数据快照
  // 把残留的运行态纠正回空闲。
  const prevConnectedRef = useRef(conversationConnected);
  useEffect(() => {
    const reconnected = conversationConnected && prevConnectedRef.current === false;
    prevConnectedRef.current = conversationConnected;
    if (!conversationConnected || !routeSessionId) {
      setMissingSessionId(null);
      return;
    }
    if (reconnected) {
      metadataDowngradeAllowedRef.current.add(routeSessionId);
    }
    if (!isRemoteConversation && !clientRequestContextReady) return;
    void loadSessionMetadata(routeSessionId);
  }, [clientRequestContext, clientRequestContextReady, conversationConnected, isRemoteConversation, loadSessionMetadata, routeSessionId]);

  // A segment final can make the UI idle while the request is still running.
  useEffect(() => {
    if (!isConnected || !sessionId) return;
    let refreshTimer: number | undefined;
    const unsubscribe = nativeConnections.on('chat.processing_status', ({ payload }) => {
      if (
        payload.session_id !== sessionId ||
        payload.is_processing !== false ||
        typeof payload.runtime_recovery_revision === 'number' ||
        !historyRefreshQueueRef.current.has(sessionId)
      ) return;
      const runtime = useChatStore.getState().getRuntime(sessionId);
      if (hasPendingPlanApproval(runtime?.pendingQuestions)) return;
      const turnRevision = runtime?.turnRevision;
      window.clearTimeout(refreshTimer);
      refreshTimer = window.setTimeout(() => {
        if (useChatStore.getState().getRuntime(sessionId)?.turnRevision !== turnRevision) return;
        setHistoryRecoveryRevision((revision) => revision + 1);
      }, 500);
    });
    return () => {
      unsubscribe();
      window.clearTimeout(refreshTimer);
    };
  }, [isConnected, sessionId]);

  useEffect(() => {
    if (!isConnected || !sessionId) return;
    const currentRuntime = useChatStore.getState().getRuntime(sessionId);
    // The approval ACK can remove the card before the resumed turn reports processing.
    if (hasPendingPlanApproval(currentRuntime?.pendingQuestions)) return;
    const isBusy = (currentRuntime?.isProcessing ?? false) || isLoadingHistory;
    if (!historyRefreshQueueRef.current.take(sessionId, isBusy)) return;
    recoveryHistoryRefreshRef.current.add(sessionId);
    forcedHistoryRefreshRef.current.add(sessionId);
    setHistoryBootstrapKey((key) => key + 1);
  }, [
    historyRecoveryRevision,
    isConnected,
    isLoadingHistory,
    sessionId,
  ]);

  // 聊天处理完成后更新本地会话元数据，以便拾取自动生成的标题等更新。
  const prevProcessingBySessionRef = useRef(new Map<string, boolean>());
  useEffect(() => {
    if (!sessionId || isConversationDraft(sessionId)) {
      return;
    }

    const prevProcessing = prevProcessingBySessionRef.current.get(sessionId) ?? false;
    if (prevProcessing && !isProcessing) {
      if (hasPendingQuestion) {
        return;
      }
      void loadSessionMetadata(sessionId);
    }
    prevProcessingBySessionRef.current.set(sessionId, isProcessing);
  }, [sessionId, isProcessing, hasPendingQuestion, loadSessionMetadata]);

  // 连接成功后同步 preferred_language（个人版 yaml / 企业版 Gateway 用户习惯表）到前端显示
  useEffect(() => {
    if (!isConnected) return;
    void webRequest<{ preferred_language?: string }>('locale.get_conf')
      .then((payload) => {
        const lang = payload?.preferred_language;
        if (lang === 'zh' || lang === 'en') {
          i18n.changeLanguage(lang);
        }
      })
      .catch(() => {});
  }, [isConnected]);

  // 连接成功后拉取个人上下文配置，使总开关（派生态）在刷新后与后端持久化状态一致
  useEffect(() => {
    if (!isConnected || !FEATURE_PERSONAL_CONTEXT_UI) return;
    void loadPersonalContextConfig().catch(() => {
      // 静默；未配置时后端返回投影，拉取失败不影响主流程
    });
  }, [isConnected, loadPersonalContextConfig]);

  // 当会话 ID 变化或页面加载时，自动加载历史会话
  useEffect(() => {
    // The canvas restores its own director history through DesignerPage.
    if (route.kind === 'design-project') return;
    if (!conversationConnected || (!isRemoteConversation && !clientRequestContextReady) || !sessionId || isConversationDraft(sessionId)) return;
    const workspace = getWorkspaceContext();
    const contextEpoch = browserClientCapabilities.getEpoch();
    const forceRefresh = forcedHistoryRefreshRef.current.delete(sessionId);
    const recoveryRefresh = recoveryHistoryRefreshRef.current.delete(sessionId);
    const existingRuntime = useChatStore.getState().getRuntime(sessionId);
    // An approval can arrive between scheduling recovery and starting the request.
    if (recoveryRefresh && hasPendingPlanApproval(existingRuntime?.pendingQuestions)) {
      historyRefreshQueueRef.current.request(sessionId);
      return;
    }
    
    if (!forceRefresh && sessionIdsCreatedInThisPageRef.current.has(sessionId)) {
      releasePendingSessionEvents(sessionId);
      setHistoryPagerMeta(sessionId, null);
      setHistoryLoadingMore(false);
      setLoadingHistory(sessionId, false);
      return;
    }

    // 新建会话时跳过历史加载
    const isNew = useChatStore.getState().runtimes[sessionId]?.isNewSession ?? false;
    if (isNew && !forceRefresh) {
      releasePendingSessionEvents(sessionId);
      useChatStore.getState().setNewSession(sessionId, false);
      setHistoryPagerMeta(sessionId, null);  // 新会话无历史，不显示分页栏
      setLoadingHistory(sessionId, false);
      return;
    }

    // 当前页面新建的会话已在上方复用实时内存数据；对于其他会话，
    // historyPagerMeta 表示已完成 history 首屏恢复，可直接复用并继续补齐剩余分页。
    const subagentRuntime = useSubagentStore.getState().getRuntime(sessionId);
    const hasStorageOnlySubagentCache = Object.keys(subagentRuntime?.cacheOnlySubagentIds ?? {}).length > 0;
    // 只有“真的显示了内容”才能复用已恢复状态。登录回跳/断线重连时网关会丢弃没有
    // 连上 ws 的回复（logs 里的 “has no connected ws, dropping msg”），前端会收到
    // 空批次：meta 非空但页面空白。此时若直接复用，声明到达或重连引起的重跑都会被
    // 挡住，用户只能手动刷新才能恢复。
    const hasRestoredContent = (existingRuntime?.messages?.length ?? 0) > 0;
    if (!forceRefresh && existingRuntime && existingRuntime.historyPagerMeta
      && (hasRestoredContent || hasStorageOnlySubagentCache)) {
      if (hasStorageOnlySubagentCache) {
        useSubagentStore.getState().removeRuntime(sessionId);
      } else {
        setLoadingHistory(sessionId, false);
        startBackgroundHistoryPrefetch(sessionId);
        releasePendingSessionEvents(sessionId);
        return;
      }
    }

    // 清理之前的历史加载句柄
    disposeInFlightHistoryHandles(sessionId);
    setHistoryPagerMeta(sessionId, null);
    setHistoryLoadingMore(false);
    
    setLoadingHistory(sessionId, true);

    // 历史消息恢复只回放白名单事件类型，workflow.updated 不在其中——
    // 后端把完整 workflow 快照存在 session metadata（persist_workflow_runs），
    // 恢复完成后主动拉 command.workflows 列表 + 每个工作流的首页 phase 摘要，
    // 把已执行过的工作流重新灌入 sessionStore.workflowRuns，否则刷新/切回后树视图空白。
    const restoreWorkflowSnapshot = (sid: string) => {
      void (async () => {
        try {
          const payload = await webRequest<{
            workflows?: unknown[];
            total?: number;
            has_more?: boolean;
          }>('command.workflows', { session_id: sid, action: 'list' });
          const list = Array.isArray(payload?.workflows) ? payload.workflows : [];
          if (list.length === 0) return;
          const store = useSessionStore.getState();
          for (const item of list) {
            if (item && typeof item === 'object' && (item as { id?: unknown }).id) {
              store.applyWorkflowUpdate(sid, item as WorkflowRun);
            }
          }
          // List 返回的是 summary（无 phases）——对每个工作流拉首页 get_workflow，
          // 拿到 phase 摘要后灌入 store，树视图才有 phase 卡片可渲染。
          for (const item of list) {
            const wfId = (item as { id?: string } | null)?.id;
            if (!wfId) continue;
            try {
              const detail = await webRequest<{
                workflow?: WorkflowRun;
                phase_total?: number;
                has_more?: boolean;
              }>('command.workflows', {
                session_id: sid,
                action: 'get_workflow',
                workflow_id: wfId,
                phase_offset: 0,
              });
              if (detail?.workflow && (detail.workflow as { id?: string }).id) {
                store.applyWorkflowUpdate(sid, detail.workflow as WorkflowRun);
              }
            } catch {
              // 单个工作流详情失败不阻断整体恢复。
            }
          }
        } catch (error) {
          console.warn('[history.restore] workflow snapshot failed', error);
        }
      })();
    };

    const recoveryTurnRevision = existingRuntime?.turnRevision;
    const discardRecoveryHistory = () => {
      if (historyRestoreHandlesRef.current.get(sessionId) !== restoreHandle) return;
      historyRestoreHandlesRef.current.delete(sessionId);
      historyRefreshQueueRef.current.request(sessionId);
      setLoadingHistory(sessionId, false);
      setHistoryRecoveryRevision((revision) => revision + 1);
    };

    // 开始历史会话加载
    const idsAtHistoryStart = isEnterprise()
      ? new Set(
          (useChatStore.getState().getRuntime(sessionId)?.messages ?? []).map((message) => message.id),
        )
      : null;

    let cancelled = false;
    const scheduleHistoryAutoRetry = (): boolean => {
      const attempts = historyAutoRetryRef.current.get(sessionId) ?? 0;
      if (attempts >= HISTORY_AUTO_RETRY_LIMIT) return false;
      historyAutoRetryRef.current.set(sessionId, attempts + 1);
      setLoadingHistory(sessionId, true);
      window.setTimeout(() => {
        if (sessionIdRef.current !== sessionId) return;
        forcedHistoryRefreshRef.current.add(sessionId);
        setHistoryBootstrapKey((key) => key + 1);
      }, HISTORY_AUTO_RETRY_DELAY_MS);
      return true;
    };
    const restoreHandle = beginHistoryRestore({
      sessionId: sessionId,
      shouldApply: recoveryRefresh ? () => {
        const runtime = useChatStore.getState().getRuntime(sessionId);
        return runtime?.turnRevision === recoveryTurnRevision
          && !runtime?.isProcessing
          && !hasPendingPlanApproval(runtime?.pendingQuestions);
      } : undefined,
      onDiscard: recoveryRefresh ? discardRecoveryHistory : undefined,
      requestNextBatch: (cursor) => requestWithClientContextRetry(request, HISTORY_GET_METHOD, {
        session_id: sessionId,
        cursor,
        limit: 50,
      }, () => cancelled || sessionContextChanged(sessionId, contextEpoch, workspace)),
      onReady: (messages, cursorMeta) => {
        if (cancelled || sessionContextChanged(sessionId, contextEpoch, workspace)) return;
        historyAutoRetryRef.current.delete(sessionId);
        const seed = pendingCronUserSeedsRef.current.get(sessionId);
        pendingCronUserSeedsRef.current.delete(sessionId);
        historyRestoreFromPanelHintRef.current = false;
        // "目标完成"回显消息纯前端合成，从未写进后端 session 历史，history.get 拉回来的
        // messages 里不会有它——按时间戳把本地持久化的记录补回去，见
        // hooks/useWebSocket.ts 的 applyIncomingGoal/mergePersistedGoalCompletionMessages。
        // 同时给命中"曾经设置过目标"的 user 消息回填 isGoalObjectiveMessage 徽章标记，
        // 见 stampGoalObjectiveMessages。
        const restored = stampGoalObjectiveMessages(
          sessionId,
          mergePersistedGoalCompletionMessages(
            sessionId,
            mergeCronRunUserSeed(messages, sessionId, seed).map((message) => ({ ...message, historyBatchSeq: 1 })),
          ),
        );
        const currentMessages = useChatStore.getState().getRuntime(sessionId)?.messages ?? [];
        replaceHistoryMessages(
          sessionId,
          mergeLiveTeamMessagesDuringHistory(
            retainBubblesArrivedDuringHistory(
              restored,
              idsAtHistoryStart,
              currentMessages,
              isTeamSessionLive(sessionId),
            ),
            currentMessages,
          ),
          true,
        );
        setHistoryPagerMeta(sessionId, {
          nextCursor: cursorMeta.nextCursor,
          hasMore: cursorMeta.hasMore,
          snapshotId: cursorMeta.snapshotId,
          snapshotEnd: cursorMeta.snapshotEnd,
          loadedBatchSeq: 1,
          publishedBatchSeq: 1,
          historyComplete: !cursorMeta.hasMore,
        });
        setLoadingHistory(sessionId, false);
        startBackgroundHistoryPrefetch(sessionId);
        restoreWorkflowSnapshot(sessionId);
        queueMicrotask(() => {
          if (historyRestoreHandlesRef.current.get(sessionId) === restoreHandle) {
            historyRestoreHandlesRef.current.delete(sessionId);
          }
        });
      },
      onContextUsage: (payload) => {
        useSessionStore.getState().receiveContextUsage(payload);
      },
      onSessionTokenUsage: (payload) => {
        useSessionStore.getState().receiveSessionTokenUsage(payload);
      },
      onEmpty: (cursorMeta) => {
        if (cancelled || sessionContextChanged(sessionId, contextEpoch, workspace)) return;
        const seed = pendingCronUserSeedsRef.current.get(sessionId);
        // 已经恢复出内容的会话，如果又收到一次空历史（重连/换号后的重复请求、
        // 同一会话的并发 history.get），不要用空列表覆盖，只更新分页状态，
        // 否则用户会看到“内容闪了一下就没了”。
        const alreadyRestored = (useChatStore.getState().getRuntime(sessionId)?.messages?.length ?? 0) > 0;
        // 空批次不一定代表会话真的没有历史：登录回跳/重连窗口内网关可能丢弃回复后
        // 补一个空结果。先有限次自动重拉，避免 settle 成“有分页栏但正文空白”的状态。
        if (!alreadyRestored && !recoveryRefresh && !historyRestoreFromPanelHintRef.current
          && scheduleHistoryAutoRetry()) {
          if (historyRestoreHandlesRef.current.get(sessionId) === restoreHandle) {
            historyRestoreHandlesRef.current.delete(sessionId);
          }
          releasePendingSessionEvents(sessionId);
          return;
        }
        pendingCronUserSeedsRef.current.delete(sessionId);
        historyAutoRetryRef.current.delete(sessionId);
        if (!alreadyRestored) {
          const currentMessages = useChatStore.getState().getRuntime(sessionId)?.messages ?? [];
          replaceHistoryMessages(
            sessionId,
            mergeLiveTeamMessagesDuringHistory(
              retainBubblesArrivedDuringHistory(
                mergePersistedGoalCompletionMessages(
                  sessionId, mergeCronRunUserSeed([], sessionId, seed),
                ),
                idsAtHistoryStart,
                currentMessages,
                isTeamSessionLive(sessionId),
              ),
              currentMessages,
            ),
            true,
          );
        }
        setHistoryPagerMeta(sessionId, {
          nextCursor: cursorMeta.nextCursor,
          hasMore: cursorMeta.hasMore,
          snapshotId: cursorMeta.snapshotId,
          snapshotEnd: cursorMeta.snapshotEnd,
          loadedBatchSeq: 1,
          publishedBatchSeq: 1,
          historyComplete: !cursorMeta.hasMore,
        });
        if (historyRestoreFromPanelHintRef.current) {
          historyRestoreFromPanelHintRef.current = false;
          addMessage(sessionId, {
            id: `history-restore-empty-${Date.now()}`,
            role: 'system',
            content: tRef.current('sessions.restoreEmpty'),
            timestamp: new Date().toISOString(),
          });
        }
        setLoadingHistory(sessionId, false);
        startBackgroundHistoryPrefetch(sessionId);
        restoreWorkflowSnapshot(sessionId);
        if (historyRestoreHandlesRef.current.get(sessionId) === restoreHandle) {
          historyRestoreHandlesRef.current.delete(sessionId);
        }
      },
      onToolReplay: (items) => {
        for (const item of items) {
          for (const result of normalizeSubagentWaitResults(item.payload)) {
            useSubagentStore.getState().applyResult(sessionId, result);
          }
          if (item.kind === 'tool_call') {
            const n = normalizeToolCallPayload(item.payload);
            addToolCall(
              sessionId,
              {
                id: n.id,
                name: n.name,
                arguments: n.arguments,
            outputOrder: n.outputOrder,
                description: n.description,
                formatted_args: n.formatted_args,
                call_goal: n.call_goal,
                display_name: n.display_name,
                memberName: n.memberName,
                reviewer: n.reviewer,
              },
              {
                startedAt: item.at,
                agentTemplateName: readAgentTemplateName(item.payload),
                historyBatchSeq: 1,
              }
            );
          } else {
            const n = normalizeToolResultPayload(item.payload);
            addToolResult(
              sessionId,
              {
                toolName: n.toolName,
                result: n.result,
                success: n.success,
                ...(n.pending ? { pending: true } : {}),
                toolCallId: n.toolCallId,
                summary: n.summary,
                skillTree: n.skillTree,
                ...(n.mermaid ? { mermaid: n.mermaid } : {}),
                ...(n.mcpApp ? { mcpApp: n.mcpApp } : {}),
                ...(n.timedOut ? { timedOut: true } : {}),
                ...(n.beamSearch ? { beamSearch: n.beamSearch } : {}),
                reviewer: n.reviewer,
              },
              { updatedAt: item.at }
            );
          }
        }
        applyRecoveredSubagentToolHistory(sessionId, items);
        settleHistoricalToolExecutions(sessionId);
      },
      onHarnessReplay: (items: HistoryHarnessReplayItem[]) => {
        const harnessStore = useHarnessStore.getState();
        const harnessRuntime = harnessStore.getRuntime(sessionId);
        for (const item of items) {
          if (item.kind === 'harness_message') {
            const content = typeof item.payload.content === 'string' ? item.payload.content : '';
            const stage = typeof item.payload.stage === 'string' ? item.payload.stage : undefined;
            if (content) {
              harnessStore.addHarnessMessage(sessionId, content, stage);
              // Update stage result with running status and label from message
              if (stage) {
                const existingStage = harnessRuntime?.stageResults.find((s) => s.stage === stage);
                if (existingStage?.status !== 'running') {
                  harnessStore.updateStageResult(sessionId, {
                    stage,
                    stageLabel: content,
                    status: 'running',
                    messages: [],
                    metrics: {},
                  });
                }
              }
            }
          } else if (item.kind === 'harness_stage_result') {
            const stage = typeof item.payload.stage === 'string' ? item.payload.stage : '';
            const status = typeof item.payload.status === 'string' ? item.payload.status : 'success';
            const error = typeof item.payload.error === 'string' ? item.payload.error : undefined;
            const messages = Array.isArray(item.payload.messages) ? item.payload.messages : [];
            const metrics = item.payload.metrics || {};
            if (stage) {
              harnessStore.updateStageResult(sessionId, {
                stage,
                status: status as 'success' | 'failed' | 'timeout',
                error,
                messages,
                metrics,
              });
            }
          }
        }
      },
      onSubagentReplay: (items) => {
        applySubagentHistoryReplay(sessionId, items);
      },
      onDiscoveredSubagentIds: (ids) => {
        seedDiscoveredSubagents(sessionId, ids);
      },
      onReasoningReplay: (items) => {
        restoreReasoningSegments(
          sessionId,
          items.map((item) => ({ ...item, historyBatchSeq: 1 })),
        );
      },
      onCompactionReplay: (info) => {
        // 回显「本轮完成上下文压缩 N 次」：恢复进 chatStore，渲染与实时事件同一处
        const chatStore = useChatStore.getState();
        chatStore.ensureRuntime(sessionId);
        chatStore.setContextCompressionStatus(sessionId, undefined, {
          count: info.count,
          summaries: info.summaries,
        });
      },
      onPendingQuestionReplay: (items) => {
        const chatStore = useChatStore.getState();
        chatStore.ensureRuntime(sessionId);
        const sorted = [...items].sort((a, b) => (Date.parse(a.at) || 0) - (Date.parse(b.at) || 0));
        for (const item of sorted) {
          chatStore.enqueuePendingQuestion(sessionId, item.payload);
        }
      },
      onAnsweredQuestionReplay: (items) => {
        // 运行中的会话可能先从 runtime 快照收到已答问题，历史到达后再清理。
        const chatStore = useChatStore.getState();
        chatStore.ensureRuntime(sessionId);
        chatStore.markQuestionsAnswered(sessionId, items.map((item) => item.payload.request_id));
      },
      onError: (message) => {
        console.warn('[history.restore]', message);
      },
      onFailure: (failure) => {
        if (cancelled || sessionContextChanged(sessionId, contextEpoch, workspace)) return;
        historyRestoreFromPanelHintRef.current = false;
        if (historyRestoreHandlesRef.current.get(sessionId) === restoreHandle) {
          historyRestoreHandlesRef.current.delete(sessionId);
        }
        // 同一会话可能同时存在并发/重连前后的两个 history.get，其中一个被拒时
        // 不应把另一个已经成功恢复的消息整体清空。
        const alreadyRestored = (useChatStore.getState().runtimes[sessionId]?.messages?.length ?? 0) > 0;
        // 断线/登录回跳导致的超时、空回复、快照换代可自动重拉，不必让用户手动刷新。
        if (!alreadyRestored && !recoveryRefresh && isRetryableHistoryFailure(failure.code)
          && scheduleHistoryAutoRetry()) {
          console.warn('[history.restore] retry after', failure.code);
          return;
        }
        historyAutoRetryRef.current.delete(sessionId);
        if (!alreadyRestored) setHistoryPagerMeta(sessionId, null);
        setLoadingHistory(sessionId, false);
        if (!recoveryRefresh && sessionIdRef.current === sessionId && !alreadyRestored) {
          clearMessages(sessionId);
          addMessage(sessionId, {
            id: `history-load-failed-${Date.now()}`,
            role: 'system',
            content: tRef.current('sessions.errors.restoreFailed', { sessionId }),
            timestamp: new Date().toISOString(),
          });
        }
        console.error('[history.restore]', failure.code, failure.message);
      },
    });
    historyRestoreHandlesRef.current.set(sessionId, restoreHandle);
    // beginHistoryRestore now owns the gate until history has been merged.
    releasePendingSessionEvents(sessionId);

    // 调用历史会话接口
    void (async () => {
      try {
        await requestWithClientContextRetry(request, HISTORY_GET_METHOD, {
          session_id: sessionId,
          cursor: null,
          limit: 50,
        }, () => cancelled || sessionContextChanged(sessionId, contextEpoch, workspace));
      } catch (error) {
        if (cancelled) return;
        if (recoveryRefresh && historyRestoreHandlesRef.current.get(sessionId) !== restoreHandle) return;
        historyRestoreFromPanelHintRef.current = false;
        restoreHandle.dispose();
        if (historyRestoreHandlesRef.current.get(sessionId) === restoreHandle) {
          historyRestoreHandlesRef.current.delete(sessionId);
        }
        // 发生错误时，设置 historyPagerMeta 为 null，显示欢迎信息；
        // 但已经恢复出内容时要保留分页状态，避免内容闪一下后被欢迎页顶掉。
        if (cancelled || sessionContextChanged(sessionId, contextEpoch, workspace)) return;
        console.error('Failed to load history:', error);
        // 同一会话可能同时存在并发/重连前后的两个 history.get，其中一个被拒时
        // 不应把另一个已经成功恢复的消息整体清空。
        const alreadyRestored = (useChatStore.getState().runtimes[sessionId]?.messages?.length ?? 0) > 0;
        // 非鉴权类失败（网关丢回复、超时、断线）先自动重拉，避免停在空白页；
        // 401 交给「请先登录」提示与声明到达后的重试。
        if (!alreadyRestored && !recoveryRefresh && !isAuthRequiredError(error)
          && scheduleHistoryAutoRetry()) {
          console.warn('[history.restore] retry after request error');
          return;
        }
        historyAutoRetryRef.current.delete(sessionId);
        setLoadingHistory(sessionId, false);
        if (!alreadyRestored) setHistoryPagerMeta(sessionId, null);
        if (!recoveryRefresh && sessionIdRef.current === sessionId && !alreadyRestored) {
          clearMessages(sessionId);
          addMessage(sessionId, {
            id: `history-load-failed-${Date.now()}`,
            role: 'system',
            content: tRef.current('sessions.errors.restoreFailed', { sessionId }),
            timestamp: new Date().toISOString(),
          });
        }
      }
    })();
    return () => {
      cancelled = true;
      restoreHandle.dispose();
      if (historyRestoreHandlesRef.current.get(sessionId) === restoreHandle) {
        historyRestoreHandlesRef.current.delete(sessionId);
      }
    };
  }, [
    clientRequestContext,
    clientRequestContextReady,
    conversationConnected,
    isRemoteConversation,
    sessionId,
    historyBootstrapKey,
    route.kind,
    request,
    addMessage,
    addToolCall,
    addToolResult,
    applyRecoveredSubagentToolHistory,
    applySubagentHistoryReplay,
    seedDiscoveredSubagents,
    settleHistoricalToolExecutions,
    clearMessages,
    disposeInFlightHistoryHandles,
    releasePendingSessionEvents,
    setLoadingHistory,
    setHistoryPagerMeta,
    replaceHistoryMessages,
    restoreReasoningSegments,
    startBackgroundHistoryPrefetch,
  ]);

  useEffect(() => {
    if (!isConnected || !sessionId || isConversationDraft(sessionId)) return;
    restoreSubagentHistory(sessionId);
  }, [historyBootstrapKey, isConnected, restoreSubagentHistory, sessionId]);

  useEffect(() => {
    if (!isConnected || !sessionId || isConversationDraft(sessionId) || !subagentStatusSignature) return;
    const runtime = useSubagentStore.getState().getRuntime(sessionId);
    if (!Object.values(runtime?.subagentsById ?? {}).some((subagent) => subagent.status !== 'running')) return;
    restoreSubagentHistory(sessionId);
  }, [isConnected, restoreSubagentHistory, sessionId, subagentStatusSignature]);

  // 会话切换/页面加载时主动拉一次当前 Goal 状态（协议文档 v2 §11 推荐流程）——不然刷新页面
  // 后 GoalBar 要等下一次 goal.updated 推送才会重新出现，目标 paused/静默期时甚至会一直缺失
  // （2026-07-21 真机联调发现，见 backend-requests.md #1 末尾）。新会话（promoted from 'new'）
  // 同样可能已经有 Goal（欢迎页 armed 流程可以直接创建），不跳过。
  // get 完如果 status 是 active，按 §11 第4步再补发一次流式 resume——不是"目标被暂停了要恢复"，
  // 是"重新抢一次输出听筒"：切会话/刷新导致之前监听后端输出的那条连接断了，目标可能还在后台跑，
  // 这时候没人在听它的实时输出（chat.delta/chat.reasoning 等）。resume 对一个本来就 active 的
  // 目标发是幂等的（状态不会变），抢到听筒就能继续收到实时输出，抢不到收 runtime.accepted，
  // 都不算错误。
  useEffect(() => {
    if (!isConnected || !sessionId || isConversationDraft(sessionId)) return;
    void (async () => {
      await refreshGoal(sessionId);
      // 等 get 落地这段时间里用户可能已经切到别的会话，避免对着旧会话发 resume。
      if (sessionIdRef.current !== sessionId) return;
      const goal = useGoalStore.getState().runtimes[sessionId]?.goal;
      if (goal?.status === 'active') {
        void resumeGoal(sessionId);
      }
    })();
  }, [isConnected, sessionId, refreshGoal, resumeGoal]);

  // 会话进入 / 刷新 / 断线重连时问一次后端「当前还在不在计划里」，把输入框下方的「计划」
  // 标签恢复回来。planStore 是纯内存、刷新即空，标签只看 planStore.active，所以必须像
  // Goal 一样回后端问一次——否则刷新后标签一直缺失，只能靠「切走再切回」触发
  // performSessionRestore 的 *.plan 兜底（且那条兜底对「建会话后才开 plan 的单 agent
  // 会话」无效，因为它 metadata.mode 是光杆 agent）。
  // 依赖后端 RPC session.plan_status（PR #5794）；后端未合入前 catch 掉未知 method，
  // 静默无效果、不造成回归。单 agent 与集群均覆盖。
  // 只在「进入已有会话 / 刷新」时问：本页面刚新建（提权）的会话 plan 状态以本地为准，
  // 不问后端——新建 team 会话时后端 metadata.mode 处于 team.work.plan / team 的写入
  // 竞态窗口，问回来的 false 会把刚从 'new' 搬过来的 active:true 顶掉（标签丢失）。
  useEffect(() => {
    if (!isConnected || !sessionId || isConversationDraft(sessionId)) return;
    if (sessionIdsCreatedInThisPageRef.current.has(sessionId)) return;
    let cancelled = false;
    const targetSessionId = sessionId;
    void (async () => {
      // 参考 useWebSocket.ts 的 performGoalGet：轻量退避重试，失败到底就什么都不做，
      // 不插聊天错误消息、不改本地标签。
      const retryDelaysMs = [400, 1200];
      for (let attempt = 0; !cancelled; attempt += 1) {
        try {
          const payload = await request<{ in_plan?: boolean }>('session.plan_status', {
            session_id: targetSessionId,
          });
          if (cancelled || sessionIdRef.current !== targetSessionId) return;
          // 用户刚手动打开开关、还没发消息：本地未提交态优先，别被后端「还没落盘」的
          // 结果顶掉（覆盖「新会话提权」「响应晚于用户手动操作」两个竞态）。
          if (usePlanStore.getState().hasPendingExplicitEntry(targetSessionId)) return;
          // 只用 in_plan===true 开标签，false 不关：team 会话的 metadata.mode 有多方
          // 写入竞态（sync_team_identity_metadata 会盖回 team），in_plan:false 不可靠，
          // 不能拿它顶掉本地状态。关标签仍由 plan.mode_exited 推送和用户手动操作负责。
          if (resolveRestoredPlanActive(
            payload?.in_plan,
            useSessionStore.getState().getRuntime(targetSessionId)?.enableSwarmflow ?? false,
          )) {
            // 不带 explicitEntry：刷新恢复的是「已经在计划里」，不是「用户刚打开开关」，
            // 不能触发 plan_entry_source 一次性标记。
            usePlanStore.getState().setActive(targetSessionId, true);
          }
          return;
        } catch {
          if (attempt >= retryDelaysMs.length) return;
          await new Promise((resolve) => window.setTimeout(resolve, retryDelaysMs[attempt]));
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [isConnected, sessionId, request]);

  const requestComposerFocus = useCallback(() => {
    setComposerFocusNonce((nonce) => nonce + 1);
  }, []);

  const enterNewConversation = useCallback((
    targetMode: AgentMode = mode,
    options: NewConversationOptions = {},
    lifecycle: { clearPreviousSession?: boolean } = {},
  ) => {
    const currentSessionId = sessionIdRef.current;
    const currentRuntime = useSessionStore.getState().getRuntime(currentSessionId);
    const draftServiceId = options.serviceId ?? entityServiceId(options.project?.project_id)
      ?? nativeConnections.newConversationService(currentSessionId);
    const draftId = nativeConnections.defaultDraft(draftServiceId);
    const pendingNewRuntime = useSessionStore.getState().getRuntime(draftId);
    const shouldRestorePendingNewConversation =
      !isConversationDraft(currentSessionId)
      && pendingNewConversationRef.current
      && Boolean(pendingNewRuntime);
    // 草稿会话（'new'）的未发送附件和它的输入框文字、专家选择一样只在内存里存着，
    // 但没有跟着 resetNewConversationRuntime 走同一套"要不要带到这次新对话"的判断
    // （附件草稿存在 InputArea.tsx 模块作用域里，resetNewConversationRuntime 够不着）。
    // 不是回到刚才那个还没发出去的草稿时，上一次遗留的附件就清掉，不然用户随手上传、
    // 没发送就切到别的会话，再点"新建对话"时那个文件会悄悄带进这个新对话，并在它第一次
    // 真正发消息时被当成这个新会话自己的素材注册上去。
    if (!shouldRestorePendingNewConversation) {
      clearAttachmentDrafts(draftId);
    }
    newConversationPreviousSessionRef.current = resolvePendingPreviousSession({
      currentSessionId,
      currentMode: currentRuntime?.mode ?? mode,
      pending: newConversationPreviousSessionRef.current,
      newConversationId: draftId,
      clear: lifecycle.clearPreviousSession || options.clearPreviousSession,
    });
    // Resume an unsent draft or let sessionStore restore the destination's last model choice.
    const resolvedEntrySettings = resolveNewConversationEntrySettings(
      targetMode,
      useSessionStore.getState().defaultModelName,
      currentRuntime?.selectedModelName ?? null,
      shouldRestorePendingNewConversation ? pendingNewRuntime : null,
    );
    // 扩展页"使用插件/使用 MCP/试试这样用"等入口传 forceMode:'agent'——插件/MCP 不支持集群
    // 模式，无论当前会话是什么模式、也无论有没有未发送的集群模式草稿，跳转会话都要回到单
    // agent 模式（bug003）。
    const nextMode = options.forceMode ?? resolvedEntrySettings.mode;
    const { selectedModelName } = resolvedEntrySettings;
    const selectedModelSelection = nativeConnections.modelMenuSources(draftId).length
      ? undefined : resolvedEntrySettings.selectedModelSelection;
    setChatWelcomeVariant(options.welcomeVariant ?? null);
    const selectedProject = options.project ?? useWorkspaceStore.getState().selectedProject;
    const projectDir = resolveNewConversationProjectDir(
      options.preserveProject,
      options.project?.project_dir,
      selectedProject?.project_dir,
    );
    disposeInFlightHistoryHandles(
      !isConversationDraft(currentSessionId) ? currentSessionId : undefined,
    );
    setHistoryLoadingMore(false);
    const preservePendingDefinitionSelections = shouldRestorePendingNewConversation && !options.welcomeVariant;
    const pendingAgentSelection = preservePendingDefinitionSelections
      && pendingNewRuntime?.agentSelectionIntent.kind === 'select'
      ? pendingNewRuntime.agentSelectionIntent
      : null;
    const pendingAgentGroupSelection = preservePendingDefinitionSelections
      && nextMode === 'team'
      && pendingNewRuntime?.agentGroupSelectionIntent.kind === 'select'
      ? pendingNewRuntime.agentGroupSelectionIntent
      : null;
    resetNewConversationRuntime({ mode: nextMode, selectedModelName, selectedModelSelection, projectDir }, draftId);
    if (pendingAgentSelection) {
      useSessionStore.getState().setAgentSelectionIntent(draftId, pendingAgentSelection);
    }
    if (pendingAgentGroupSelection) {
      useSessionStore.getState().setAgentGroupSelectionIntent(draftId, pendingAgentGroupSelection);
    }
    const leadingSkillPositions = (options.initialSelectedSkills ?? [])
      .map((name) => name.trim())
      .filter(Boolean)
      .map((name) => ({ name, offset: 0 }));
    if (options.initialInputValue || leadingSkillPositions.length > 0) {
      const initialInputValue = options.initialInputValue
        ?? useChatStore.getState().getRuntime(draftId)?.inputValue
        ?? '';
      useChatStore.getState().setInputValue(
        draftId,
        initialInputValue,
        leadingSkillPositions,
      );
    }
    options.initialSelectedSkills?.forEach((skill) => useSessionStore.getState().addSelectedSkill(draftId, skill));
    // 扩展详情页"使用"按钮跳转——除了带上 demo 示例文案，还要顺带把这个扩展的会话内启用
    // 开关打开，跟 initialInputValue 走的是同一条通道。
    options.initialEnabledPlugins?.forEach((id) => useSessionStore.getState().addEnabledPlugin(draftId, id));
    options.initialEnabledMcps?.forEach((name) => useSessionStore.getState().addEnabledMcp(draftId, name));
    if (options.metadata) {
      useSessionStore.getState().ensureRuntime(draftId);
      useSessionStore.getState().setSessionMetadata(draftId, options.metadata);
    }
    if (options.preserveProject) {
      preserveSelectedProjectOnChatNewRef.current = true;
    } else {
      setSelectedProject(null);
    }
    resetDraftConversationPanelState(draftId);
    sessionIdRef.current = draftId;
    setSessionId(draftId);
    setCurrentSession(null);
    setConversationPanelExpanded(draftId, false);
    // 删除/归档当前会话后 replace，避免后退回到已失效的 /chat/session/:id
    navigate(
      { kind: 'chat-new', serviceId: draftServiceId },
      (lifecycle.clearPreviousSession || options.clearPreviousSession) ? { replace: true } : undefined,
    );
    setActiveNav('chat');
    requestComposerFocus();
  }, [disposeInFlightHistoryHandles, mode, navigate, requestComposerFocus, setCurrentSession, setSelectedProject]);

  // 监听从 SkillPanel 发来的"新建会话并插入技能"事件
  useEffect(() => {
    const handler = (e: Event) => {
      const detail = (e as CustomEvent).detail as {
        skillName: string;
        prefixText?: string;
        suffixText?: string;
        secondSkillName?: string;
        preserveDraft?: boolean;
        metadata?: Record<string, unknown>;
        mode?: AgentMode;
        resetAttachmentDrafts?: boolean;
      };
      if (detail.resetAttachmentDrafts) {
        clearAttachmentDrafts(sessionIdRef.current);
        clearQueuedDesktopLocalFiles();
      }
      // 事件显式带了 mode 时用 forceMode，避免未发送的草稿会话把模式改回去
      // （例如「通过聊天创建技能」要求单 Agent，不能停在集群模式）。
      enterNewConversation(
        detail.mode,
        detail.mode ? { forceMode: detail.mode } : {},
      );
      // 存储 metadata，sendMessage 时随 chat.send 发送后清除（skill-creator 统一入口等场景）
      if (detail.metadata) {
        useSessionStore.getState().ensureRuntime(sessionIdRef.current);
        useSessionStore.getState().setSessionMetadata(sessionIdRef.current, detail.metadata);
      }
      // 延迟派发，确保 ChatPanel/InputArea 已挂载并注册了事件监听器
      setTimeout(() => {
        window.dispatchEvent(new CustomEvent('chat-input-insert-skill', {
          detail: {
            skillName: detail.skillName,
            prefixText: detail.prefixText,
            suffixText: detail.suffixText,
            secondSkillName: detail.secondSkillName,
            preserveDraft: detail.preserveDraft,
          }
        }));
      }, 0);
    };
    window.addEventListener('jiuwen:new-conversation', handler);
    return () => window.removeEventListener('jiuwen:new-conversation', handler);
  }, [enterNewConversation]);

  const handleNewSession = useCallback(async (options?: NewConversationOptions) => {
    enterNewConversation(mode, options);
  }, [enterNewConversation, mode]);

  const handleCreateDraftProject = useCallback(async (name: string, projectDir: string) => {
    const view = activeProjectViewRef.current;
    const workspace = getWorkspaceContext();
    const project = await useWorkspaceStore.getState().createProject(name, projectDir);
    if (!view || view !== activeProjectViewRef.current || sessionId !== sessionIdRef.current
      || workspace !== getWorkspaceContext()
      || workspaceWorkMode !== useWorkspaceStore.getState().workMode || creatingSessionRef.current) return project;

    const serviceId = entityServiceId(project.project_id);
    if (serviceId !== entityServiceId(sessionId)) {
      if (view.nav !== 'chat' || view.route.kind !== 'chat-new' || !isConversationDraft(sessionId)) return project;
      // The project owns the destination. Each service keeps its own unsent draft.
      preserveSelectedProjectOnChatNewRef.current = true;
      newConversationPreviousSessionRef.current = null;
      const nextDraftId = nativeConnections.defaultDraft(serviceId);
      sessionIdRef.current = nextDraftId;
      setSessionId(nextDraftId);
      navigate({ kind: 'chat-new', serviceId }, { replace: true });
    }
    setSelectedProject(project);
    return project;
  }, [navigate, sessionId, setSelectedProject, workspaceWorkMode]);

  // 会话内切换模式：经 mode.set 提交，以服务端返回的模式为准。
  // Resolves true only when the Session now runs the target mode.
  const sessionModeCommitsRef = useRef<Set<string>>(new Set());
  const switchSessionModeInPlace = useCallback(async (
    targetSessionId: string,
    currentMode: AgentMode,
    targetMode: AgentMode,
  ): Promise<boolean> => {
    const inFlight = sessionModeCommitsRef.current;
    if (inFlight.has(targetSessionId)) return false;
    inFlight.add(targetSessionId);
    // Prompts submitted from now on wait in the queue until the switch settles.
    useChatStore.getState().setModeSwitchPending(targetSessionId, true);
    let outcome: SessionModeCommitOutcome;
    try {
      // The CAS names the route it expects to replace. Prefer the mode the server
      // last reported: merging the base mode with the project's work mode can name
      // a route this Session never had (a legacy `agent` Session in a code project
      // is stored as `agent.work.normal`).
      let expectedMode = sessionExecutionMode(targetSessionId);
      if (!expectedMode) {
        try {
          const payload = await request<{ mode?: unknown }>('mode.get', { session_id: targetSessionId });
          if (typeof payload?.mode === 'string' && payload.mode.trim()) {
            expectedMode = payload.mode.trim();
            rememberSessionExecutionMode(targetSessionId, expectedMode);
          }
        } catch {
          // Fall back to the project-derived route below; a real conflict is
          // still read back and remembered by commitSessionMode.
        }
      }
      outcome = await commitSessionMode(request, {
        sessionId: targetSessionId,
        mode: resolveOutgoingMode(targetSessionId, targetMode),
        expectedMode: expectedMode ?? resolveOutgoingMode(targetSessionId, currentMode),
      });
    } finally {
      inFlight.delete(targetSessionId);
      useChatStore.getState().setModeSwitchPending(targetSessionId, false);
    }
    if (outcome.status === 'committed' || outcome.status === 'not_applied') {
      rememberSessionExecutionMode(targetSessionId, outcome.mode);
      const committedMode = stripPlanSuffix(outcome.mode) as AgentMode;
      setMode(targetSessionId, committedMode);
      useSessionStore.getState().updateSession(targetSessionId, { mode: committedMode });
      // The sidebar reopens a Session with this list's mode.
      useWorkspaceStore.getState().patchSession(targetSessionId, { mode: committedMode });
    }
    const queueAction = queueActionAfterModeCommit(
      outcome.status,
      useChatStore.getState().getRuntime(targetSessionId)?.taskQueue.length ?? 0,
    );
    if (queueAction === 'drain') {
      // A drained prompt reads selectedSkills synchronously. Drop the skills
      // picked in the previous mode before it is sent in the new one.
      if (outcome.status === 'committed') {
        useSessionStore.getState().clearSelectedSkills(targetSessionId);
      }
      drainTaskQueueIfIdle(targetSessionId);
    }
    // Prompts that waited for a switch that did not happen are not sent in the old mode.
    if (queueAction === 'pause') useChatStore.getState().setQueuePaused(targetSessionId, true);
    if (outcome.status === 'committed') return true;
    const content = outcome.status === 'not_applied'
      ? t('chat.sessionModeSwitch.conflict')
      : outcome.status === 'busy'
        ? t('chat.sessionModeSwitch.busy')
        : outcome.status === 'uncertain'
          ? t('chat.sessionModeSwitch.uncertain')
          : t('chat.sessionModeSwitch.failed', {
            error: outcome.error instanceof Error ? outcome.error.message : String(outcome.error),
          });
    toast.open({
      content,
      variant: 'error',
      testId: 'app-session-mode-switch-toast',
      dataVariant: outcome.status,
    });
    return false;
  }, [drainTaskQueueIfIdle, request, setMode, t]);

  // 切换模式。Resolves true only when the current Session itself switched (a draft,
  // or a saved Session whose mode.set committed); opening a fresh conversation or a
  // refused switch leaves this Session, and its draft, as they were.
  const handleSwitchMode = useCallback(async (targetMode: AgentMode): Promise<boolean> => {
    const currentId = sessionIdRef.current;
    const chatRuntime = useChatStore.getState().getRuntime(currentId);
    // A prompt already sent (including one still being prepared) keeps the mode it was sent in.
    if (chatRuntime?.isProcessing || chatRuntime?.modeSwitchPending || isPromptSubmitInFlight(currentId)) return false;
    const currentSessionRuntime = useSessionStore.getState().getRuntime(currentId);
    if ((currentSessionRuntime?.agentGroupBinding || currentSessionRuntime?.agentGroupBindingPending) && targetMode !== 'team') return false;
    if (isConversationDraft(currentId)) {
      setMode(currentId, targetMode);
      return true;
    }
    const currentMode = currentSessionRuntime?.mode;
    const inPlace = canSwitchSessionModeInPlace(
      { enterprise: isEnterprise(), transport: getWebTransport() },
      currentMode,
      targetMode,
    );
    if (inPlace && currentMode) {
      return switchSessionModeInPlace(currentId, currentMode, targetMode);
    }
    enterNewConversation(targetMode);
    return false;
  }, [enterNewConversation, setMode, switchSessionModeInPlace]);

  const handleSessionInputIntent = useCallback((targetSessionId: string) => {
    if (!targetSessionId || isConversationDraft(targetSessionId)) return;
    if (inputIntentSessionRef.current === targetSessionId) return;

    // Publish on the first real insertion instead of waiting until the user
    // stops typing. InputArea reports beforeinput, paste and input as browser-
    // compatible fallbacks; this latch collapses them into one lifecycle
    // notification for the current foreground visit.
    inputIntentSessionRef.current = targetSessionId;
    const runtime = useSessionStore.getState().getRuntime(targetSessionId);
    void request<{ scheduled?: boolean; outcome?: string }>('session.input.intent', {
      session_id: targetSessionId,
      intent_id: generateUuidV4(),
      view_id: sessionViewIdRef.current,
      mode: resolvePlanWireMode(
        runtime?.mode ?? mode,
        usePlanStore.getState().isActive(targetSessionId),
        getWorkContextForSession(targetSessionId).work_mode,
      ),
    }).then((response) => {
      if (response?.outcome === 'failed'
          && inputIntentSessionRef.current === targetSessionId) {
        inputIntentSessionRef.current = null;
      }
    }).catch((error) => {
      // Allow the next editor event to retry when the control request itself
      // could not reach AgentServer. Lifecycle extensions remain optional.
      if (inputIntentSessionRef.current === targetSessionId) {
        inputIntentSessionRef.current = null;
      }
      console.debug('session.input.intent skipped:', error);
    });
  }, [mode, request]);

  const handleUseAgent = useCallback((agentId: string) => {
    enterNewConversation('agent', { forceMode: 'agent' });
    useSessionStore.getState().setAgentSelectionIntent(sessionIdRef.current, { kind: 'select', id: agentId });
  }, [enterNewConversation]);

  const handleUseAgentPrompt = useCallback((agentId: string, prompt: string) => {
    enterNewConversation('agent', { initialInputValue: prompt, forceMode: 'agent' });
    useSessionStore.getState().setAgentSelectionIntent(sessionIdRef.current, { kind: 'select', id: agentId });
  }, [enterNewConversation]);

  const ensureApplicationPluginSession = useCallback(async (initialTitle = 'Application conversation') => {
    const workspace = getWorkspaceContext();
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId) return null;
    if (!isConversationDraft(currentSessionId)) return currentSessionId;
    if (creatingSessionRef.current) return null;

    creatingSessionRef.current = true;
    useChatStore.getState().setProcessing(currentSessionId, true);
    const sessionStore = useSessionStore.getState();
    const pendingRuntime = sessionStore.getRuntime(currentSessionId);
    const runtimeSettings = {
      mode: pendingRuntime?.mode ?? mode,
      selectedModelName: sessionStore.getEffectiveModelName(currentSessionId),
      selectedModelSelection: pendingRuntime?.selectedModelSelection ?? null,
      projectDir: pendingRuntime?.projectDirectory ?? null,
      persistSession: false,
    };
    const workContext = getWorkContextForSession(currentSessionId);
    const createRequest = requestForDraft(currentSessionId, request);

    try {
      if (workContext.work_mode === 'design') {
        const created = await createDesignerConversation(initialTitle);
        if (workspace !== getWorkspaceContext()) return null;
        pendingNewConversationRef.current = false;
        newConversationPreviousSessionRef.current = null;
        sessionIdRef.current = created.sessionId;
        setSessionId(created.sessionId);
        useChatStore.getState().setProcessing(currentSessionId, false);
        navigate({ kind: 'design-project', projectId: created.projectId, sessionId: created.sessionId });
        return created.sessionId;
      }
      const createParams: Record<string, unknown> = {
        create_token: generateUuidV4(),
        mode: resolvePlanWireMode(
          runtimeSettings.mode,
          usePlanStore.getState().isActive(currentSessionId),
          workContext.work_mode,
        ),
        is_swarm: runtimeSettings.mode === 'team',
        ...(permissionDraft ? { permissions_profile: permissionDraft.profile } : {}),
        title: createConversationTitle(initialTitle).slice(0, 100),
        work_mode: workContext.work_mode,
        view_id: sessionViewIdRef.current,
        persist_session: false,
      };
      const previousSession = newConversationPreviousSessionRef.current;
      if (previousSession) {
        createParams.previous_session_id = previousSession.sessionId;
        createParams.previous_mode = previousSession.mode;
      }
      if (nativeConnections.modelMenuSources(currentSessionId).length || isNativeModelSelection(pendingRuntime?.selectedModelSelection)
      ) {
        Object.assign(createParams, sessionStore.getModelSelectionPayload(currentSessionId));
      } else {
        if (runtimeSettings.selectedModelName) createParams.model_name = runtimeSettings.selectedModelName;
        if (pendingRuntime?.selectedModelSelection) createParams.model_selection = pendingRuntime.selectedModelSelection;
      }
      if (workContext.project_id) createParams.project_id = workContext.project_id;
      if (workContext.project_dir) createParams.project_dir = workContext.project_dir;

      const created = await createConversationSession(createRequest, createParams);
      if (workspace !== getWorkspaceContext()) return null;
      const newSid = created.session_id;
      setPermissionDrafts(({ [currentSessionId]: _used, ...other }) => other);
      const createdSession = registerCreatedConversation(
        newSid,
        { ...runtimeSettings, persistSession: created.persist_session },
        Date.now(),
        initialTitle,
        {
          project_id: created.project_id || workContext.project_id,
          project_dir: created.project_dir || workContext.project_dir,
          work_mode: created.work_mode || workContext.work_mode,
          persist_session: created.persist_session,
          permission_selection: created.permission_selection,
        },
      );

      moveConversationDraft(currentSessionId, newSid);

      if (created.session_equipment) restoreSessionEquipment(newSid, created.session_equipment);
      (pendingRuntime?.selectedSkills ?? []).forEach((skill) => sessionStore.addSelectedSkill(newSid, skill));
      (pendingRuntime?.enabledPlugins ?? []).forEach((id) => sessionStore.addEnabledPlugin(newSid, id));
      (pendingRuntime?.draftDisabledPlugins ?? []).forEach((id) => sessionStore.removeEnabledPlugin(newSid, id));
      (pendingRuntime?.enabledMcps ?? []).forEach((name) => sessionStore.addEnabledMcp(newSid, name));
      if (pendingRuntime?.metadata) sessionStore.setSessionMetadata(newSid, pendingRuntime.metadata);
      if (pendingRuntime?.teamGroupIdentity) {
        sessionStore.setTeamGroupIdentity(newSid, pendingRuntime.teamGroupIdentity);
      }
      if (pendingRuntime?.selectedModelSelection) {
        sessionStore.setSelectedModelSelection(newSid, pendingRuntime.selectedModelSelection);
        void request('session.selection.set', {
          session_id: newSid,
          model_selection: pendingRuntime.selectedModelSelection,
        }).catch((error) => {
          console.warn('Failed to persist model selection for new session:', error);
        });
      }
      sessionStore.setAgentSelectionIntent(
        newSid,
        pendingRuntime?.agentSelectionIntent ?? { kind: 'keep' as const },
      );
      if (pendingRuntime?.enableSwarmflow) {
        sessionStore.setSwarmflowActive(newSid, true, pendingRuntime.swarmflowBudget);
      }
      if (pendingRuntime?.independentGitIdentity !== undefined) {
        sessionStore.setIndependentGitIdentity(newSid, pendingRuntime.independentGitIdentity);
      }
      const pendingDispatchMode = resolveNewSessionDispatchMode(pendingRuntime?.teamDispatchMode);
      if (pendingDispatchMode) {
        sessionStore.setTeamDispatchMode(newSid, pendingDispatchMode);
      }
      const pendingBootstrapMode = resolveNewSessionBootstrapMode(
        pendingDispatchMode,
        pendingRuntime?.teamBootstrapMode,
      );
      if (pendingBootstrapMode) {
        sessionStore.setTeamBootstrapMode(newSid, pendingBootstrapMode);
      }
      if (usePlanStore.getState().isActive(currentSessionId)) {
        usePlanStore.getState().setActive(newSid, true, {
          explicitEntry: usePlanStore.getState().hasPendingExplicitEntry(currentSessionId),
          entrySource: usePlanStore.getState().getPendingEntrySource(currentSessionId) ?? undefined,
        });
      }

      pendingNewConversationRef.current = false;
      sessionStore.removeRuntime(currentSessionId);
      usePlanStore.getState().removeRuntime(currentSessionId);
      useGoalStore.getState().setArmed(currentSessionId, false);
      createdSession.is_processing = false;
      useWorkspaceStore.getState().upsertSession(createdSession, { isNew: true });
      sessionIdsCreatedInThisPageRef.current.add(newSid);
      useChatStore.getState().setProcessing(currentSessionId, false);
      useChatStore.getState().setProcessing(newSid, false);
      adoptConversationPanelState(newSid, currentSessionId);
      sessionIdRef.current = newSid;
      setSessionId(newSid);
      navigate({ kind: 'chat-session', sessionId: newSid }, { replace: true });
      newConversationPreviousSessionRef.current = null;
      return newSid;
    } catch (error) {
      if (workspace !== getWorkspaceContext() || !nativeConnections.isCurrent(currentSessionId)) return null;
      useChatStore.getState().setProcessing(currentSessionId, false);
      useChatStore.getState().setThinking(currentSessionId, false);
      console.error('Failed to create application plugin conversation:', error);
      const quotaHit = isWorkspaceQuotaError(error);
      setCreateErrorNotice(
        quotaHit
          ? {
              title: t('multiSession.errors.quotaExceededTitle'),
              kind: 'quota',
            }
          : { title: t('multiSession.errors.create'), kind: 'generic' },
      );
      return null;
    } finally {
      creatingSessionRef.current = false;
    }
  }, [permissionDraft, mode, navigate, request, setPermissionDrafts, t]);

  const handleUseAgentGroup = useCallback((groupId: string) => {
    enterNewConversation('team', { forceMode: 'team' });
    useSessionStore.getState().setAgentGroupSelectionIntent(sessionIdRef.current, { kind: 'select', id: groupId });
  }, [enterNewConversation]);

  const handleUseGroupPrompt = useCallback((groupId: string, prompt: string) => {
    enterNewConversation('team', { initialInputValue: prompt, forceMode: 'team' });
    useSessionStore.getState().setAgentGroupSelectionIntent(sessionIdRef.current, { kind: 'select', id: groupId });
  }, [enterNewConversation]);

  const handleSendMessage = useCallback(async (
    content: string,
    mediaItems?: MediaItem[],
    options?: ChatSendOptions | ChatInputProvenance,
  ) => {
    content = normalizeComposerSkillOrder(content);
    const workspace = getWorkspaceContext();
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId) return;
    const current = useSessionStore.getState().currentSession;
    if (current?.session_id === currentSessionId && current.npc_session) return;
    if (options && 'queuedTaskId' in options) {
      const sent = await sendMessage(content, currentSessionId, mediaItems, options);
      return sent ? currentSessionId : undefined;
    }
    const provenance = options && 'input_origin' in options ? options : undefined;
    const currentState = useSessionStore.getState();
    const currentRuntime = currentState.getRuntime(currentSessionId);
    const isDesignLanding = !isEnterprise() && route.kind === 'chat-new' && isConversationDraft(currentSessionId)
      && useWorkspaceStore.getState().workMode === 'design';
    let modelParams: Record<string, unknown> | undefined;
    if (!isDesignLanding && (isNativeModelSelection(currentRuntime?.selectedModelSelection)
      || (isConversationDraft(currentSessionId) && (nativeConnections.modelMenuSources(currentSessionId).length
      )))) {
      try {
        modelParams = currentState.getModelSelectionPayload(currentSessionId);
      } catch (error) {
        toast.open({ content: error instanceof Error ? error.message : t('chat.modelSelector.errors.MODEL_UNAVAILABLE'), variant: 'error' });
        restoreUnsentInput(currentSessionId, content);
        return;
      }
    }
    if (isConversationDraft(currentSessionId)) {
      const persistCommand = parsePersistSessionCommand(content);
      if (persistCommand.persistSession && !persistCommand.content) {
        window.alert(t('persistSession.textRequired'));
        return;
      }
      const messageContent = persistCommand.content;
      if (creatingSessionRef.current) return;
      creatingSessionRef.current = true;
      useChatStore.getState().setProcessing(currentSessionId, true);
      if (isDesignLanding) {
        try {
          const created = await submitDesignComposer({
            prompt: messageContent,
            mediaItems,
          });
          if (workspace !== getWorkspaceContext()) return;
          const store = useWorkspaceStore.getState();
          const project = store.projects.find(
            (item) => item.project_id === created.projectId,
          );
          if (project && !project.is_default) store.setSelectedProject(project);
          navigate({
            kind: 'design-project',
            projectId: created.projectId,
            sessionId: created.sessionId,
          });
          if (!store.expandedProjectIds[created.projectId]) {
            store.toggleProjectExpanded(created.projectId);
          }
          await store.loadProjects();
          await store.loadProjectSessions(created.projectId);
          return created.sessionId;
        } catch (error) {
          if (workspace !== getWorkspaceContext()) return;
          const code = error instanceof Error ? error.message : '';
          const referenceError = code === 'image_limit'
            ? t('designer.chat.limitImages')
            : code === 'video_limit'
              ? t('designer.chat.limitVideo')
              : code === 'audio_limit'
                ? t('designer.chat.limitAudio')
                : code === 'too_large'
                  ? t('designer.chat.tooLarge')
                  : code === 'unsupported'
                    ? t('designer.chat.unsupported')
                    : '';
          toast.open({
            content: referenceError || (code && code !== 'empty' ? code : t('designer.chat.bootstrapError')),
            variant: 'error',
          });
        } finally {
          creatingSessionRef.current = false;
          if (workspace === getWorkspaceContext()) useChatStore.getState().setProcessing(currentSessionId, false);
        }
        return;
      }
      const newRuntime = useSessionStore.getState().getRuntime(currentSessionId);
      const runtimeSettings = {
        mode: newRuntime?.mode ?? mode,
        selectedModelName: useSessionStore.getState().getEffectiveModelName(currentSessionId),
        selectedModelSelection: newRuntime?.selectedModelSelection ?? null,
        projectDir: newRuntime?.projectDirectory ?? null,
        persistSession: persistCommand.persistSession,
      };
      const pendingNewAgentGroupBinding = runtimeSettings.mode === 'team'
        && newRuntime?.agentGroupSelectionIntent.kind === 'select'
        ? newRuntime.agentGroupSelectionIntent.id
        : null;
      if (pendingNewAgentGroupBinding) {
        // 欢迎页创建真实会话前也要立即锁住已选专家团；否则 create conversation
        // 的异步等待期间，用户仍能看到并操作未绑定的草稿标签。
        useSessionStore.getState().setAgentGroupBindingPending(
          currentSessionId,
          pendingNewAgentGroupBinding,
        );
      }
      const workContext = getWorkContextForSession(currentSessionId);
      try {
        const createParams: Record<string, unknown> = {
          create_token: generateUuidV4(),
          mode: resolvePlanWireMode(
            runtimeSettings.mode,
            usePlanStore.getState().isActive(currentSessionId),
            workContext.work_mode,
          ),
          is_swarm: runtimeSettings.mode === 'team',
        ...(permissionDraft ? { permissions_profile: permissionDraft.profile } : {}),
          title: createConversationTitle(messageContent).slice(0, 100),
          work_mode: workContext.work_mode,
          view_id: sessionViewIdRef.current,
          persist_session: runtimeSettings.persistSession,
        };
        const previousSession = newConversationPreviousSessionRef.current;
        if (previousSession) {
          createParams.previous_session_id = previousSession.sessionId;
          createParams.previous_mode = previousSession.mode;
        }
        if (modelParams) {
          Object.assign(createParams, modelParams);
        } else {
          if (runtimeSettings.selectedModelSelection?.type === 'model_group') {
            createParams.model_selection = runtimeSettings.selectedModelSelection;
          } else if (runtimeSettings.selectedModelName) {
            createParams.model_name = runtimeSettings.selectedModelName;
          }
        }
        if (workContext.project_id) {
          createParams.project_id = workContext.project_id;
        }
        if (workContext.project_dir) {
          createParams.project_dir = workContext.project_dir;
        }
        const created = await createConversationSession(requestForDraft(currentSessionId, request), createParams);
        if (workspace !== getWorkspaceContext()) return;
        const newSid = created.session_id;
        setPermissionDrafts(({ [currentSessionId]: _used, ...other }) => other);
        const createdSession = registerCreatedConversation(
          created.session_id,
          { ...runtimeSettings, persistSession: created.persist_session },
          Date.now(),
          messageContent,
          {
            project_id: created.project_id || workContext.project_id,
            project_dir: created.project_dir || workContext.project_dir,
            work_mode: created.work_mode || workContext.work_mode,
            persist_session: created.persist_session,
            permission_selection: created.permission_selection,
          },
        );
        // 迁移 'new' 会话的已选技能到新会话
        const pendingSkills = useSessionStore.getState().getRuntime(currentSessionId)?.selectedSkills ?? [];
        pendingSkills.forEach((skill) => useSessionStore.getState().addSelectedSkill(newSid, skill));
        useSessionStore.getState().clearSelectedSkills(currentSessionId);
        // 迁移 'new' 会话的 metadata 到新会话（skill-creator 统一入口等场景）
        // 必须在 removeRuntime 之前完成，否则 NEW 会话 runtime 会被清掉
        const pendingMetadata = useSessionStore.getState().getRuntime(currentSessionId)?.metadata;
        if (pendingMetadata) {
          useSessionStore.getState().setSessionMetadata(newSid, pendingMetadata);
          useSessionStore.getState().setSessionMetadata(currentSessionId, null);
        }
        if (newRuntime?.selectedModelSelection) {
          useSessionStore.getState().setSelectedModelSelection(newSid, newRuntime.selectedModelSelection);
          void request('session.selection.set', {
            session_id: newSid,
            model_selection: newRuntime.selectedModelSelection,
          }).catch((error) => {
            console.warn('Failed to persist model selection for new session:', error);
          });
        }
        // 同样搬家：欢迎页（'new'）上如果已经通过"+"菜单"扩展"面板开了某些插件/MCP 的会话内
        // 开关（或者是"使用"按钮带过来的 initialEnabledPlugins/initialEnabledMcps），真实
        // session_id 创建后要跟着过去，否则下面 removeRuntime('new') 会把这些选择直接冲掉。
        if (created.session_equipment) restoreSessionEquipment(newSid, created.session_equipment);
        const pendingEnabledPlugins = useSessionStore.getState().getRuntime(currentSessionId)?.enabledPlugins ?? [];
        pendingEnabledPlugins.forEach((id) => useSessionStore.getState().addEnabledPlugin(newSid, id));
        (newRuntime?.draftDisabledPlugins ?? []).forEach((id) => useSessionStore.getState().removeEnabledPlugin(newSid, id));
        useSessionStore.getState().clearEnabledPlugins(currentSessionId);
        const pendingEnabledMcps = useSessionStore.getState().getRuntime(currentSessionId)?.enabledMcps ?? [];
        pendingEnabledMcps.forEach((name) => useSessionStore.getState().addEnabledMcp(newSid, name));
        useSessionStore.getState().clearEnabledMcps(currentSessionId);
        const pendingAgentSelection = useSessionStore.getState().getRuntime(currentSessionId)?.agentSelectionIntent ?? { kind: 'keep' as const };
        useSessionStore.getState().setAgentSelectionIntent(newSid, pendingAgentSelection);
        useSessionStore.getState().clearAgentSelectionIntent(currentSessionId);
        const pendingAgentGroupSelection = useSessionStore.getState().getRuntime(currentSessionId)?.agentGroupSelectionIntent ?? { kind: 'keep' as const };
        useSessionStore.getState().setAgentGroupSelectionIntent(newSid, pendingAgentGroupSelection);
        const pendingAgentGroupBinding = useSessionStore.getState().getRuntime(currentSessionId)?.agentGroupBindingPending;
        if (pendingAgentGroupBinding) {
          useSessionStore.getState().setAgentGroupBindingPending(newSid, pendingAgentGroupBinding);
        }
        const pendingTeamGroupIdentity = useSessionStore.getState()
          .getRuntime(currentSessionId)?.teamGroupIdentity;
        if (pendingTeamGroupIdentity) {
          useSessionStore.getState().setTeamGroupIdentity(newSid, pendingTeamGroupIdentity);
        }
        useSessionStore.getState().clearAgentGroupSelectionIntent(currentSessionId);
        // Swarmflow 开关同样按 session 存，必须在 removeRuntime('new') 之前搬到真实会话，
        // 否则草稿的 runtime 被删后读到 undefined，chat.send 不带 enable_swarmflow=true。
        const newConvSwarmflow = useSessionStore.getState().getRuntime(currentSessionId);
        if (newConvSwarmflow?.enableSwarmflow) {
          useSessionStore.getState().setSwarmflowActive(newSid, true, newConvSwarmflow.swarmflowBudget);
        }
        if (newConvSwarmflow?.independentGitIdentity !== undefined) {
          useSessionStore.getState().setIndependentGitIdentity(newSid, newConvSwarmflow.independentGitIdentity);
        }
        // 调度模式同理，且在这里落成显式值：团队按首条消息建好后就不能再改。
        const newConvDispatchMode = resolveNewSessionDispatchMode(newConvSwarmflow?.teamDispatchMode);
        if (newConvDispatchMode) {
          useSessionStore.getState().setTeamDispatchMode(newSid, newConvDispatchMode);
        }
        const newConvBootstrapMode = resolveNewSessionBootstrapMode(
          newConvDispatchMode,
          newConvSwarmflow?.teamBootstrapMode,
        );
        if (newConvBootstrapMode) {
          useSessionStore.getState().setTeamBootstrapMode(newSid, newConvBootstrapMode);
        }
        pendingNewConversationRef.current = false;
        useSessionStore.getState().removeRuntime(currentSessionId);
        // Plan 开关是按 session 存的。欢迎页上开关记在 'new' 名下，这里必须搬到真实
        // 会话，否则 sendMessage 取到的是新会话的默认值 false，这条消息就不会带
        // `.plan`，整个 Plan 流程（只读约束、计划审批弹窗）全都不会触发。
        if (usePlanStore.getState().isActive(currentSessionId)) {
          // 连"用户手动打开开关"这个一次性标记一起搬过去：欢迎页那次点击就是显式
          // 进入 Plan，标记决定这条消息是否带 plan_entry_source。
          usePlanStore.getState().setActive(newSid, true, {
            explicitEntry: usePlanStore
              .getState()
              .hasPendingExplicitEntry(currentSessionId),
            entrySource:
              usePlanStore.getState().getPendingEntrySource(currentSessionId) ?? undefined,
          });
        }
        usePlanStore.getState().removeRuntime(currentSessionId);
        useWorkspaceStore.getState().upsertSession(createdSession, { isNew: true });
        sessionIdsCreatedInThisPageRef.current.add(newSid);
        useChatStore.getState().setProcessing(currentSessionId, false);
        adoptConversationPanelState(newSid, currentSessionId);
        sessionIdRef.current = newSid;
        setSessionId(newSid);
        navigate({ kind: 'chat-session', sessionId: newSid }, { replace: true });
        const goalArmedOnNew = useGoalStore.getState().runtimes[currentSessionId]?.armed ?? false;
        useGoalStore.getState().setArmed(currentSessionId, false);
        let chatSent = false;
        if (goalArmedOnNew) {
          // 欢迎页 "+" 选了「目标」：这条内容不走普通 chat.send，
          // 本地落一条 user 消息（供徽章匹配）后改调 command.goal（见 InputArea.tsx 的同款分流逻辑）
          queueOrAddGoalObjectiveMessage(newSid, messageContent);
          setGoalObjective(newSid, messageContent);
        } else {
          chatSent = await sendMessage(messageContent, newSid, mediaItems, undefined, provenance);
          if (chatSent !== true && workspace === getWorkspaceContext()) {
            restoreUnsentInput(newSid, messageContent);
          }
        }
        newConversationPreviousSessionRef.current = null;
        // A goal objective is handed over once its conversation exists.
        return chatSent === true || goalArmedOnNew ? newSid : undefined;
      } catch (error) {
        if (workspace !== getWorkspaceContext() || !nativeConnections.isCurrent(currentSessionId)) return;
        if (pendingNewAgentGroupBinding) {
          useSessionStore.getState().setAgentGroupBindingPending(currentSessionId, null);
        }
        useChatStore.getState().setProcessing(currentSessionId, false);
        useChatStore.getState().setThinking(currentSessionId, false);
        restoreUnsentInput(currentSessionId, content);
        console.error('Failed to create conversation:', error);
        const quotaHit = isWorkspaceQuotaError(error);
        const jevConfigRequired = (error as WebError | undefined)?.code === 'JEV_CONFIGURATION_REQUIRED';
        setCreateErrorNotice(
          quotaHit
            ? {
                title: t('multiSession.errors.quotaExceededTitle'),
                kind: 'quota',
              }
            : {
                title: t(jevConfigRequired ? 'chat.modelSelector.jevConfigurationRequired' : 'multiSession.errors.create'),
                kind: 'generic',
              },
        );
      } finally {
        creatingSessionRef.current = false;
      }
      return;
    }
    const permissionMode = useSessionStore.getState().getRuntime(currentSessionId)?.mode;
    const pending = permissionRequestsRef.current.get(currentSessionId);
    if (!canControlPermission && (pending || permissionDraftsRef.current[currentSessionId])) {
      toast.open({ content: t('chat.config.permission.reloadDraft'), variant: 'error' });
      return;
    }
    if (canControlPermission && (permissionMode === 'agent' || permissionMode === 'team')) {
      if (pending && !(await pending)) {
        return;
      }
      if (permissionDraftsRef.current[currentSessionId] && !(await commitPermissionDraft(currentSessionId))) {
        return;
      }
      try {
        const state = await request<{ permission_selection: import('./types').PermissionSelection; ready: boolean; read_only: boolean; reason?: string }>(
          'session.permission.get', { session_id: currentSessionId },
        );
        if ((!state.ready && state.reason !== 'team_not_bound')
          || sessionIdRef.current !== currentSessionId || permissionDraftsRef.current[currentSessionId]) {
          throw new Error(t('chat.sessionModeSwitch.uncertain'));
        }
        const selection = readSessionPermissionSelection(state.permission_selection);
        if (!selection) throw new Error(t('chat.sessionModeSwitch.uncertain'));
        useSessionStore.getState().updateSession(currentSessionId, { permission_selection: selection });
      } catch (error) {
        toast.open({ content: t('chat.sessionModeSwitch.failed', {
          error: error instanceof Error ? error.message : String(error),
        }), variant: 'error' });
        return;
      }
    }
    disposeInFlightHistoryHandles(currentSessionId);
    const sent = await sendMessage(content, currentSessionId, mediaItems, undefined, provenance);
    if (workspace !== getWorkspaceContext()) return;
    if (sent === true) {
      const sessionState = useSessionStore.getState();
      const session =
        sessionState.currentSession?.session_id === currentSessionId
          ? sessionState.currentSession
          : sessionState.sessions.find((item) => item.session_id === currentSessionId);
      await useWorkspaceStore.getState().refreshSessionWorkspace(session);
    } else {
      restoreUnsentInput(currentSessionId, content);
    }
    return sent === true ? currentSessionId : undefined;
  }, [
    canControlPermission, commitPermissionDraft, permissionDraft, disposeInFlightHistoryHandles, mode,
    navigate, request, route.kind, sendMessage, setGoalObjective, setPermissionDrafts, t,
  ]);

  const handlePersistMedia = useCallback((content: string, mediaItems: MediaItem[]) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || isConversationDraft(currentSessionId)) {
      return Promise.reject(new Error(t('chat.sessionNotReady')));
    }
    return persistMedia(content, currentSessionId, mediaItems);
  }, [persistMedia, t]);

  const handleDiscardMedia = useCallback((sessionId: string, path: string) => {
    if (!sessionId || isConversationDraft(sessionId) || !path) {
      return Promise.resolve();
    }
    return discardMedia(sessionId, path);
  }, [discardMedia]);

  const handlePersistDocuments = useCallback((content: string, mediaItems: MediaItem[]) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || isConversationDraft(currentSessionId)) {
      return Promise.reject(new Error(t('chat.sessionNotReady')));
    }
    return persistDocuments(content, currentSessionId, mediaItems);
  }, [persistDocuments, t]);

  useEffect(() => {
    return setA2UIActionHandler((message) => {
      const currentSessionId = sessionIdRef.current;
      if (!currentSessionId || isConversationDraft(currentSessionId)) return;
      return sendStructuredChatContent(
        buildA2UIClientEventContent(message),
        currentSessionId,
      );
    });
  }, [sendStructuredChatContent]);

  useEffect(() => setMcpAppMessageHandler(async (targetSessionId, content) => {
    if (!targetSessionId || isConversationDraft(targetSessionId)) return false;
    const runtime = useChatStore.getState().getRuntime(targetSessionId);
    if (runtime?.isProcessing || runtime?.queuePaused || runtime?.modeSwitchPending) return false;
    return sendMessage(content, targetSessionId);
  }), [sendMessage]);

  const handleInterrupt = useCallback((newInput?: string) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || isConversationDraft(currentSessionId)) return;
    const trimmed = newInput?.trim();
    if (!trimmed) return;
    void supplement(currentSessionId, trimmed);
  }, [supplement]);

  const cancelAgentConversation = useCallback((targetSessionId: string) => {
    const runtime = useChatStore.getState().getRuntime(targetSessionId);
    if (useSessionStore.getState().getRuntime(targetSessionId)?.mode === 'agent' && runtime?.taskQueue.length) {
      useChatStore.getState().setQueuePaused(targetSessionId, true);
    }
    const pending = cancel(targetSessionId);
    if (useGoalStore.getState().runtimes[targetSessionId]?.goal?.status === 'active') void pauseGoal(targetSessionId);
    return pending;
  }, [cancel, pauseGoal]);

  const handleCancel = useCallback(() => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || isConversationDraft(currentSessionId)) return;
    // 目标是否 active 决定停止按钮要不要顺带把目标转为 paused——约定行为：其它状态
    // （paused/blocked/completed/无目标）下，停止只结束会话，不碰目标本身。
    const isGoalActive = useGoalStore.getState().runtimes[currentSessionId]?.goal?.status === 'active';
    if (mode === 'team') {
      // Stop must not let the queue send its next prompt: the stopped round
      // ends with an ordinary processing_status(false).
      const runtime = useChatStore.getState().getRuntime(currentSessionId);
      if (runtime && runtime.taskQueue.length > 0) {
        useChatStore.getState().setQueuePaused(currentSessionId, true);
      }
      // 与个人版一致：输入框「停止」对临时团队走 pause（可同会话续跑）。
      // 组织 Owner 停整队仍走 cancel。pause 成功后由 interrupt_result 立刻
      // freeze 任务板进度，避免右侧 in_progress 继续转圈（issue #90）。
      if (organizationOwnerStopTarget(currentSessionId)) {
        void cancel(currentSessionId);
      } else {
        void pause(currentSessionId);
      }
      if (isGoalActive) void pauseGoal(currentSessionId);
      return;
    }
    void cancelAgentConversation(currentSessionId);
  }, [cancel, cancelAgentConversation, mode, pause, pauseGoal]);

  /**
   * 删除目标：active 时除了清目标，还要顺带结束当前会话输出——复用停止按钮同一套中断调用
   * （个人版团队走 pause，企业版团队和其余模式走 cancel）。先清目标再补发中断，避免目标还没清掉那个空档被
   * "ACTIVE 目标保持交互打开"的后端逻辑又续上一轮。非 active 状态下只清目标，不打断当前
   * 会话（如果还有一轮在自然跑完，让它继续）。
   */
  const handleClearGoal = useCallback(
    (sessionId: string) => {
      const isGoalActive = useGoalStore.getState().runtimes[sessionId]?.goal?.status === 'active';
      void clearGoal(sessionId);
      if (!isGoalActive) return;
      if (mode === 'team' && !isEnterprise()) {
        void pause(sessionId);
      } else {
        void cancel(sessionId);
      }
    },
    [cancel, clearGoal, mode, pause]
  );

  const handleUserAnswer = useCallback((requestId: string, answers: UserAnswer[], source?: string) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || isConversationDraft(currentSessionId)) {
      return Promise.resolve(false);
    }
    return sendUserAnswer(currentSessionId, requestId, answers, source);
  }, [sendUserAnswer]);

  const handleLoadMoreHistory = useCallback(async () => {
    const sid = sessionId;
    const current = useChatStore.getState().runtimes[sid]?.historyPagerMeta;
    if (!current || historyPrepending) return;
    setHistoryRetryAvailable(sid, false);
    if (current.publishedBatchSeq < current.loadedBatchSeq) {
      setHistoryPrepending(true);
      setHistoryPagerMeta(sid, {
        ...current,
        publishedBatchSeq: current.publishedBatchSeq + 1,
      });
      await waitForNextPaint();
      if (sessionIdRef.current === sid) setHistoryPrepending(false);
      return;
    }
    if (!current.hasMore) return;

    historyRevealTargetRef.current.set(sid, current.publishedBatchSeq + 1);
    if (historyLoadingMore) return;
    setHistoryLoadingMore(true);
    startBackgroundHistoryPrefetch(sid);
  }, [
    historyLoadingMore,
    historyPrepending,
    sessionId,
    setHistoryRetryAvailable,
    setHistoryPagerMeta,
    startBackgroundHistoryPrefetch,
  ]);

  const chatHistoryPager = useMemo(() => {
    if (!historyPagerMeta) return null;
    return {
      loadedBatchSeq: historyPagerMeta.loadedBatchSeq,
      publishedBatchSeq: historyPagerMeta.publishedBatchSeq,
      hasMore: historyPagerMeta.hasMore,
      loadingMore: historyLoadingMore,
      prepending: historyPrepending,
      retryAvailable: historyRetrySessions.has(sessionId),
      onLoadMore: handleLoadMoreHistory,
    };
  }, [
    handleLoadMoreHistory,
    historyLoadingMore,
    historyPagerMeta,
    historyPrepending,
    historyRetrySessions,
    sessionId,
  ]);

  const performSessionRestore = useCallback(
    async (
      targetSessionId: string,
      targetMode?: string,
      targetSession?: Session,
      seedUserMessage?: string,
      options?: { canActivate?: () => boolean; cronDeliveryChannel?: string },
    ) => {
      const workspace = getWorkspaceContext();
      if (!nativeConnections.isCurrent(targetSessionId) || (options?.canActivate && !options.canActivate())) return;
      for (const sid of pendingSessionEventReleasesRef.current.keys()) {
        if (sid !== targetSessionId) releasePendingSessionEvents(sid);
      }
      const release = nativeConnections.suspendSessionEvents(targetSessionId);
      releasePendingSessionEvents(targetSessionId);
      pendingSessionEventReleasesRef.current.set(targetSessionId, release);
      if (!targetSession) {
        try {
          targetSession = await loadSessionMetadata(targetSessionId) ?? undefined;
        } catch (error) {
          releasePendingSessionEvents(targetSessionId);
          throw error;
        }
        if (!targetSession) {
          releasePendingSessionEvents(targetSessionId);
          const needsSignIn = sessionAuthRequiredRef.current.delete(targetSessionId);
          throw new Error(t(
            needsSignIn ? 'sessions.errors.authRequired' : 'sessions.errors.restoreFailed',
            { sessionId: targetSessionId },
          ));
        }
        targetMode = targetSession.mode;
      }
      setChatWelcomeVariant(null);
      const previousSessionId = sessionIdRef.current;
      const previousMode =
        useSessionStore.getState().getRuntime(previousSessionId)?.mode ?? mode;
      const resolvedMode = targetMode ?? targetSession?.mode ?? previousMode;
      const targetHistory = useChatStore.getState().runtimes[targetSessionId]?.historyPagerMeta;
      if (!targetHistory) {
        disposeInFlightHistoryHandles(targetSessionId);
      }
      if (previousSessionId && previousSessionId !== targetSessionId) {
        try {
          await requestWithClientContextRetry(request, 'session.switch', {
            session_id: targetSessionId,
            previous_session_id: previousSessionId, previous_mode: previousMode,
            mode: resolvedMode,
            view_id: sessionViewIdRef.current,
          });
        } catch (error) {
          if (workspace !== getWorkspaceContext() || !nativeConnections.isCurrent(targetSessionId)) {
            releasePendingSessionEvents(targetSessionId);
            return;
          }
          if (isTeamAgentMode(resolvedMode)) {
            releasePendingSessionEvents(targetSessionId);
            console.error('Failed to switch team session:', error);
            window.alert(t('sessions.errors.switchSession'));
            return;
          }
          console.warn('Session switch lifecycle hook failed; continuing restore:', error);
        }
      }

      if (seedUserMessage?.trim()) {
        pendingCronUserSeedsRef.current.set(targetSessionId, seedUserMessage);
        forcedHistoryRefreshRef.current.add(targetSessionId);
      }

      if (workspace !== getWorkspaceContext() || (options?.canActivate && !options.canActivate())) return;
      setHistoryLoadingMore(false);
      const existingRuntime = useChatStore.getState().getRuntime(targetSessionId);
      if (!existingRuntime) {
        useChatStore.getState().ensureRuntime(targetSessionId);
        setProcessing(targetSessionId, false);
        setThinking(targetSessionId, false);
        setPaused(targetSessionId, false);
        clearTeamRuntimeState(targetSessionId);
        clearMessages(targetSessionId);
        clearTodos(targetSessionId);
        resetHarnessStore(targetSessionId);
        historyRestoreFromPanelHintRef.current = !targetSession?.cron_id;
      }
      // 企业版 HTTP live 不推「正在执行中」占位气泡；普通发消息会乐观标 processing，
      // 「立即执行」跳进会话时同样立刻标上，对话里才会马上出现「任务执行 Xs」提示。
      // 必须放在上面 ensureRuntime 默认 setProcessing(false) 之后，否则会被盖掉。
      // mark 开启宽限期：挡住紧随其后的 metadata 误报，超时后仍放行以免永久卡住。
      // 无 cron live（个人版 / 企业版 websocket）时，非 web 推送渠道不亮灯：
      // 结果只去飞书等渠道，网页收不到终态会一直转圈。
      if (seedUserMessage?.trim()) {
        // An immediate cron run is a new execution. Do not let a settle barrier
        // retained from the previous Goal rewrite its busy metadata to idle.
        useChatStore.getState().clearInterruptSettled(targetSessionId);
        if (shouldMarkCronOptimisticProcessing({
          cronLiveCanSettle: shouldDiscoverCronActiveSessions(),
          targets: options?.cronDeliveryChannel,
        })) {
          markCronOptimisticProcessing(targetSessionId);
          setProcessing(targetSessionId, true);
        }
      }
      // 确保 session runtime 存在；否则 useSessionStore.setMode 会因找不到 runtime 而直接跳过，
      // 导致从会话页签恢复后前端 mode 不会切换到目标会话对应的 mode。
      ensureSessionRuntimes(targetSessionId);
      sessionIdRef.current = targetSessionId;
      setSessionId(targetSessionId);
      if (targetSession) {
        upsertSessionMetadata(targetSession, { setCurrent: true });
        // 会话打开时还原模型选择——单 Agent 与集群（team）会话同样恢复，
        // 保证刷新页面后模型选择不回退到默认模型。
        // Prefer stable model_selection when present; never restore a group from active_model/model name.
        restoreSessionModelSelection(targetSessionId, targetSession.model_selection, targetSession.model);
      } else {
        setCurrentSession(null);
      }
      if (resolvedMode) {
        setMode(targetSessionId, resolvedMode as AgentMode);
        // The mode list/runtime keeps only Agent/Team; remember the canonical
        // route so the next mode.set names the mode the server actually stores.
        rememberSessionExecutionMode(targetSessionId, resolvedMode);
        // 恢复会话时同步 Plan 开关：后端回传的 mode 可能是三段命名
        // `agent.{work|code}.plan` / `team.{work|code}.plan`，而 setMode 会把
        // 它归一成基础模式（normalizeAgentMode 折叠成 `agent` / `team`）。若不
        // 补一次 setActive，planStore 仍是空 runtime（active:false），后续
        // sendMessage 走 resolveOutgoingMode 时 isActive 为 false，出站 mode
        // 会话退回基础模式，Plan 流程静默丢失。按 isPlanWireMode 判定，非 plan
        // 会话不受影响；动态工作流已在本地 runtime 里为真时不点亮（避免闪一下
        // 又被 enforceSwarmflowPlanPrecedence 灭掉），冷开会话由那条不变量兜底。
        if (resolveRestoredPlanActive(
          isPlanWireMode(resolvedMode),
          useSessionStore.getState().getRuntime(targetSessionId)?.enableSwarmflow ?? false,
        )) {
          usePlanStore.getState().setActive(targetSessionId, true);
        }
      }
      setActiveNav('chat');
      navigate({ kind: 'chat-session', sessionId: targetSessionId });
      setHistoryBootstrapKey((k) => k + 1);
      requestComposerFocus();
      // 始终拉一次 metadata——targetSession 从会话列表来（summary，无 swarmflow config），
      // 需要完整 metadata 才能恢复 session_swarmflow_config。
      void loadSessionMetadata(targetSessionId);
    },
    [
      addMessage,
      clearMessages,
      clearTodos,
      disposeInFlightHistoryHandles,
      mode,
      navigate,
      loadSessionMetadata,
      releasePendingSessionEvents,
      request,
      requestComposerFocus,
      resetHarnessStore,
      setActiveNav,
      setCurrentSession,
      setHistoryLoadingMore,
      setMode,
      setPaused,
      setProcessing,
      setSessionId,
      setThinking,
      t,
      upsertSessionMetadata,
    ]
  );

  const handleRestoreSession = useCallback(
    (
      targetSessionId: string,
      targetMode?: string,
      targetSession?: Session,
      seedUserMessage?: string,
      options?: { canActivate?: () => boolean; cronDeliveryChannel?: string },
    ): Promise<void> => {
      // WebSocket requests are processed concurrently by AgentServer. Queue
      // navigation here so rapid A -> B -> C clicks cannot race and let an
      // older response overwrite the latest selected session.
      const queuedRestore = sessionRestoreQueueRef.current
        .catch(() => undefined)
        .then(() => performSessionRestore(
          targetSessionId,
          targetMode,
          targetSession,
          seedUserMessage,
          options,
        ));
      sessionRestoreQueueRef.current = queuedRestore.catch(() => undefined);
      return queuedRestore;
    },
    [performSessionRestore],
  );

  const preparePresentationConversation = useCallback(async (conversation: PresentationConversation | null) => {
    if (!conversation) return;
    if (isConversationDraft(conversation.sessionId)) {
      const targetMode = conversation.mode === 'team' ? 'team' : 'agent';
      if (targetMode === 'team' && useWorkspaceStore.getState().workMode === 'design') {
        await useWorkspaceStore.getState().setWorkMode('work');
      }
      await handleNewSession({
        initialInputValue: useChatStore.getState().getRuntime(conversation.sessionId)?.inputValue ?? '',
        preserveProject: true,
        forceMode: targetMode,
      });
      return;
    }
    const workspace = useWorkspaceStore.getState();
    const target = [...Object.values(workspace.projectSessions).flat(), ...workspace.pinnedSessions,
      ...useSessionStore.getState().sessions].find((item) => item.session_id === conversation.sessionId);
    await handleRestoreSession(conversation.sessionId, target?.mode, target);
    if (sessionIdRef.current !== conversation.sessionId) throw new Error('TARGET_INACTIVE');
  }, [handleNewSession, handleRestoreSession]);

  const handleOpenContinuedFromSession = useCallback(
    (sourceSessionId: string): void => {
      const sessionStore = useSessionStore.getState();
      const sourceSession = sessionStore.sessions.find((session) => session.session_id === sourceSessionId);
      void handleRestoreSession(sourceSessionId, sourceSession?.mode, sourceSession);
    },
    [handleRestoreSession],
  );

  const handleForkSession = useCallback(
    async (
      sourceSessionId: string,
      forkPoint?: MessageForkPoint,
    ): Promise<void> => {
      if (!sourceSessionId || isConversationDraft(sourceSessionId)) {
        throw new Error('A persisted session is required to fork');
      }

      const sourceSessionStore = useSessionStore.getState();
      const sourceSession = sourceSessionStore.sessions.find((session) => session.session_id === sourceSessionId);
      const sourceRuntime = sourceSessionStore.getRuntime(sourceSessionId);
      const sourceMode = sourceSession?.mode ?? sourceRuntime?.mode ?? mode;
      const equipmentOverride: { agent_template_name?: string; plugin_names?: string[]; mcp?: string[] } = {};
      if (sourceRuntime?.agentSelectionIntent.kind === 'select') {
        equipmentOverride.agent_template_name = sourceRuntime.agentSelectionIntent.id;
      } else if (sourceRuntime?.agentSelectionIntent.kind === 'clear') {
        equipmentOverride.agent_template_name = '';
      }
      if (sourceRuntime?.extensionsHydrated) {
        equipmentOverride.plugin_names = sourceRuntime.enabledPlugins;
        equipmentOverride.mcp = sourceRuntime.enabledMcps;
      }
      const result = await request<{ session_id?: string }>(
        'session.fork',
        {
          session_id: sourceSessionId,
          source_session_id: sourceSessionId,
          mode: sourceMode,
          ...(Object.keys(equipmentOverride).length > 0
            ? { session_equipment_override: equipmentOverride }
            : {}),
          ...(forkPoint
            ? {
                fork_point: {
                  message_id: forkPoint.messageId,
                  role: forkPoint.role,
                  content: forkPoint.content,
                  timestamp: forkPoint.timestamp,
                },
              }
            : {}),
        },
        { timeoutMs: 60_000 },
      );
      const forkSessionId = typeof result.session_id === 'string' ? result.session_id.trim() : '';
      if (!forkSessionId) {
        throw new Error('session.fork did not return a session id');
      }
      if (useGoalStore.getState().getRuntime(sourceSessionId)?.armed) {
        useGoalStore.getState().setArmed(forkSessionId, true);
      }
      await handleRestoreSession(forkSessionId, sourceMode);
    },
    [handleRestoreSession, mode, request],
  );

  const confirmDiscardSettings = useCallback(
    () => !settingsHasChangesRef.current || window.confirm(t('settingsPanel.dialog.discardConfirm')),
    [t],
  );
  const confirmLeaveSettings = useCallback(
    () => activeNav !== 'settings' || confirmDiscardSettings(),
    [activeNav, confirmDiscardSettings],
  );

  const handleSelectDesignSession = useCallback((project: ProjectInfo, nextSessionId: string) => {
    if (!confirmLeaveSettings()) {
      return;
    }
    if (isToolPanelAutoHideViewport) {
      setToolPanelHidden(true);
    }
    setSelectedProject(project.is_default ? null : project);
    setActiveNav('chat');
    navigate({
      kind: 'design-project',
      projectId: project.project_id,
      sessionId: nextSessionId,
    });
  }, [
    confirmLeaveSettings,
    isToolPanelAutoHideViewport,
    navigate,
    setSelectedProject,
    setToolPanelHidden,
  ]);

  const handleProjectRemoved = useCallback((projectId: string, removedWorkMode: WorkMode) => {
    const selected = useWorkspaceStore.getState().selectedProject;
    if (selected?.project_id === projectId) {
      setSelectedProject(null);
    }
    // 目前 Design 功能页是唯一需要处理项目软删除的场景
    if (
      removedWorkMode === 'design'
      && route.kind === 'design-project'
      && route.projectId === projectId
    ) {
      navigate({ kind: 'chat-new' });
      enterNewConversation(mode, undefined, { clearPreviousSession: true });
    }
  }, [enterNewConversation, mode, navigate, route, setSelectedProject]);

  const requestSessionNavigation = useCallback(
    (target: Session | 'new', options?: NewConversationOptions) => {
      // 会话切换同样尊重未保存守卫：非设置页恒放行，设置页（仅 peek 入口可达）弹确认框
      if (!confirmLeaveSettings()) {
        return;
      }
      closeSidebarPeek();
      if (target !== 'new' && target.type === 'group_chat') {
        navigate({ kind: 'group-chat', groupId: target.session_id });
        return;
      }
      if (target === 'new') {
        enterNewConversation(mode, options, { clearPreviousSession: options?.clearPreviousSession });
        return;
      }
      if (isToolPanelAutoHideViewport) {
        setToolPanelHidden(true);
      }
      void handleRestoreSession(target.session_id, target.mode, target);
    },
    [
      confirmLeaveSettings,
      closeSidebarPeek,
      navigate,
      enterNewConversation,
      handleRestoreSession,
      isToolPanelAutoHideViewport,
      mode,
      setToolPanelHidden,
    ],
  );

  const handleTeamSessionsDeleted = useCallback(async (sessionIds: string[]) => {
    const deleted = new Set(sessionIds.filter(Boolean));
    for (const id of deleted) {
      forgetCreatedConversation(id);
      useSessionStore.getState().removeSession(id);
      useSessionStore.getState().removeRuntime(id);
      useTeamSelectorStore.getState().removeRuntime(id);
      useChatStore.getState().removeRuntime(id);
      useSubagentStore.getState().removeRuntime(id);
      useTodoStore.getState().removeRuntime(id);
      useHarnessStore.getState().removeRuntime(id);
      useGoalStore.getState().removeRuntime(id);
      usePlanStore.getState().removeRuntime(id);
    }
    useWorkspaceStore.getState().removeSessions([...deleted]);
    if (routeSessionId && deleted.has(routeSessionId)) {
      setMissingSessionId(routeSessionId);
    }
    await useWorkspaceStore.getState().refreshWorkspaceAndCron();
  }, [routeSessionId]);

  const handleNavigate = useCallback(
    (nav: MainNavKey, peekTarget: SecondarySidebar | null = null): boolean => {
      if (nav !== 'settings' && !confirmLeaveSettings()) {
        return false;
      }
      if (peekTarget) openSidebarPeek(peekTarget);
      else closeSidebarPeek();
      // 创建对话框信号一次性消费：归零避免携带旧 nonce 重进实验页时误开对话框
      setRsiOpenCreateNonce(0);
      if (nav !== 'settings') setRequestedSettingsNavigation(null);
      setActiveNav(nav);
      if (nav === 'chat') {
        if (route.kind === 'group-chat') navigate({ kind: 'chat-new' });
        if (isMobile) {
          setToolPanelHidden(true);
        }
      }
      if (modelSetupGuideStep === 1 && nav === 'settings') {
        setRequestedSettingsNavigation({ moduleId: 'models' });
        setModelSetupGuideStep(2);
      }
      if (nav === 'agents') setHasVisitedAgents(true);
      if (nav === 'skills') setHasVisitedSkills(true);
      if (nav === 'personalContext') setHasVisitedPersonalContext(true);
      if (nav === 'design') {
        setToolPanelHidden(true);
      }
      return true;
    },
    [
      closeSidebarPeek,
      openSidebarPeek,
      navigate,
      route.kind,
      confirmLeaveSettings,
      isMobile,
      modelSetupGuideStep,
      setHasVisitedPersonalContext,
      setRequestedSettingsNavigation,
      setToolPanelHidden,
    ],
  );

  const handleNavItemClick = (nav: MainNavKey) => {
    const peekTarget = (
      (nav === 'chat' && conversationSidebarCollapsed) ||
      (nav === 'experiments' && !rsiListKnownEmpty && rsiSidebarCollapsed) ||
      (nav === 'settings' && isSettingsNarrowViewport)
    ) ? nav : null;
    handleNavigate(nav, peekTarget);
  };

  // 应用市场卡片"编辑"——创建新的编辑会话并跳转过去，随后在会话右栏打开应用预览
  // （app_market.preview 面板 tab）。原先内联在扩展页 ConnectorMarketPanel 的 onEditApp 里，
  // 应用市场提升为侧边栏一级入口后由 AppMarketPage 继续使用，提取到这里避免随渲染分支重复。
  const handleEditApp = useCallback(
    async (target: AppMarketEditTarget, isCurrent: () => boolean) => {
      if (creatingSessionRef.current) return;
      let pending = pendingAppEditsRef.current.get(target.appId);
      if (!pending) {
        const editToken = appEditTokensRef.current.get(target.appId) ?? generateUuidV4();
        appEditTokensRef.current.set(target.appId, editToken);
        pending = request<{ session: Session; created: boolean; git_available?: boolean | null; git_initialized?: boolean | null }>(
          'app_market.edit_session', {
            app_id: target.appId,
            edit_token: editToken,
            title: t('appMarket.editSessionTitle', { name: target.name }),
            ...useSessionStore.getState().getModelSelectionPayload(sessionIdRef.current),
          }, { timeoutMs: 180_000 }).then(({ session, created, git_available }) => {
            appEditTokensRef.current.delete(target.appId);
            // Initialize only the new session, even if navigation was canceled.
            // An existing runtime includes drafts the user deliberately cleared.
            const chatStore = useChatStore.getState();
            if (created && !chatStore.getRuntime(session.session_id)) {
              chatStore.ensureRuntime(session.session_id);
              chatStore.setInputValue(session.session_id,
                t('appMarket.editPrompt', {
                  name: target.name,
                  version: target.version || '',
                  description: (target.description || '').trim() || t('appMarket.noDescription'),
                  entryPath: target.entryPath,
                }));
            }
            if (created) {
              toast.open({
                content: t(git_available === false ? 'appMarket.gitUnavailableHint' : 'appMarket.gitHint'),
                variant: 'info',
              });
            }
            return session;
          }).finally(() => pendingAppEditsRef.current.delete(target.appId));
        pendingAppEditsRef.current.set(target.appId, pending);
      }
      const session = await pending;
      if (!isCurrent()) return;
      closeSidebarPeek();
      await handleRestoreSession(session.session_id, session.mode, session, undefined, { canActivate: isCurrent });
      if (sessionIdRef.current !== session.session_id) return;
      const projectId = session.project_id;
      if (projectId) {
        const workspace = useWorkspaceStore.getState();
        const workMode = session.work_mode;
        const switchMode = !isEnterprise() && workMode && workMode !== workspace.workMode;
        if (switchMode) {
          void workspace.setWorkMode(workMode);
        } else if (!workspace.projects.some((project) => project.project_id === projectId)) {
          void workspace.loadProjects();
        }
        // Switching modes clears expansion state synchronously before fetching projects.
        if (!useWorkspaceStore.getState().expandedProjectIds[projectId]) {
          workspace.toggleProjectExpanded(projectId);
        } else {
          void workspace.loadProjectSessions(projectId);
        }
        setAppEditSessionToReveal(session.session_id);
      }
      useSessionStore.getState().setAppMarketPreview(session.session_id, {
        appId: target.appId, name: target.name, instanceId: target.instanceId,
      });
      setHeartbeatPanelOpen(false);
      setToolPanelHidden(false);
      setSingleAgentPanelActiveTab('app', session.session_id);
      setConversationPanelExpanded(session.session_id, true);
    },
    [
      t,
      closeSidebarPeek,
      handleRestoreSession,
      setHeartbeatPanelOpen,
      setSingleAgentPanelActiveTab,
      setToolPanelHidden,
    ],
  );

  const pinSecondarySidebar = (target: SecondarySidebar) => {
    if (!handleNavigate(target === 'chat' && activeNav === 'cron' ? 'cron' : target)) return;
    if (target === 'chat' && designCanvasOpen) setDesignSidebarCollapsed(false);
    else setSecondarySidebarCollapsed(false);
    if (target === 'chat' && sidebarAutoCollapsed) {
      panelStore.collapseTemporarily();
    }
  };

  const handleNavigateToAgentManagement = useCallback(
    (target: 'agent' | 'group' = 'agent') => {
      setAgentManagementNavigationRequest((current) => ({
        target,
        requestId: (current?.requestId ?? 0) + 1,
      }));
      handleNavigate('agents');
    },
    [handleNavigate],
  );

  const skipModelSetupGuide = useCallback(() => {
    setModelSetupGuideStep(null);

    void request('config.set', { setup_guide_enabled: 'false' })
      .then(() => {
        setServerConfig((current) => ({
          ...(current ?? {}),
          setup_guide_enabled: 'false',
        }));
      })
      .catch((error) => {
        console.error('Failed to disable setup guide:', error);
      });
  }, [request]);

  const acknowledgeModelSetupGuide = useCallback(() => {
    setModelSetupGuideStep(null);

    void request('config.set', { setup_guide_enabled: 'false' })
      .then(() => {
        setServerConfig((current) => ({
          ...(current ?? {}),
          setup_guide_enabled: 'false',
        }));
      })
      .catch((error) => {
        console.error('Failed to disable setup guide:', error);
      });
  }, [request]);

  const setShareExportSessionActive = useCallback((targetSessionId: string, active: boolean) => {
    if (!active) {
      waitingBrowserExportsRef.current.delete(targetSessionId);
      setWaitingShareExportSessionIds(current => {
        const next = new Set(current);
        next.delete(targetSessionId);
        return next;
      });
    }
    if (!active) setShareExportProgress(current => {
      const next = { ...current };
      delete next[targetSessionId];
      return next;
    });
    setExportingShareSessionIds(current => {
      const next = new Set(current);
      if (active) next.add(targetSessionId);
      else next.delete(targetSessionId);
      return next;
    });
  }, []);

  const closeShareExportTab = useCallback((targetSessionId: string) => {
    browserExportTabsRef.current.get(targetSessionId)?.close();
    browserExportTabsRef.current.delete(targetSessionId);
  }, []);

  const shareExportPhaseText = useCallback((phase?: string, progress?: number | null) => (
    phase === 'rendering' && progress != null
      ? t('share.renderingProgress', { percent: progress })
      : phase === 'download_started' ? t('share.downloading')
        : phase === 'saving' || phase === 'completed' || phase === 'download_sent'
        ? t(window.jiuwenDesktop?.isElectron ? 'share.savingDesktop' : 'share.saving')
        : phase === 'rendering' ? t('share.preparingDocument')
          : phase === 'loading_snapshot' ? t('share.loadingHistory') : t('share.preparing')
  ), [t]);

  useEffect(() => {
    if (!window.jiuwenDesktop?.isElectron || typeof window.jiuwenDesktop.onShareImageExportProgress !== 'function') return;
    return window.jiuwenDesktop.onShareImageExportProgress(({ sessionId: targetSessionId, phase, progress }) => {
      if (!shareExportMonitorTokensRef.current.has(targetSessionId)) return;
      setShareExportProgress(previous => ({ ...previous, [targetSessionId]: shareExportPhaseText(phase, progress) }));
    });
  }, [shareExportPhaseText]);

  const monitorAndSaveShareImageJob = useCallback(async (
    initialStatus: ShareImageExportJobStatus,
    targetSessionId: string,
    token: symbol,
    startBrowser = false,
  ) => {
    const resumedStatus = await resumeBrowserShareImageJob(initialStatus, targetSessionId, window.sessionStorage);
    let startedBrowser = false;
    let status = await waitForShareImageJob(
      resumedStatus,
      () => shareExportMonitorTokensRef.current.get(targetSessionId) === token,
      async snapshot => {
        const current = await cancelShareImageJobForClosedTab(
          { ...snapshot, client_token: resumedStatus.client_token },
          browserExportTabsRef.current.get(targetSessionId),
        );
        const text = shareExportPhaseText(current.phase, current.progress);
        setShareExportProgress(previous => ({ ...previous, [targetSessionId]: text }));
        if (current.state !== 'queued') {
          waitingBrowserExportsRef.current.delete(targetSessionId);
          setWaitingShareExportSessionIds(previous => {
            if (!previous.has(targetSessionId)) return previous;
            const next = new Set(previous); next.delete(targetSessionId); return next;
          });
        }
        if (current.renderer === 'browser' && current.state === 'queued' && !startedBrowser) {
          startedBrowser = true;
          const browserJob = { status: { ...current, client_token: resumedStatus.client_token }, locale: resumedStatus.locale ?? i18n.resolvedLanguage ?? i18n.language };
          rememberPendingShareImageJob(window.sessionStorage, targetSessionId, browserJob.status, browserJob.locale);
          const tab = startBrowser ? openShareImageExportTab(browserJob.status, browserJob.locale) : null;
          if (tab) browserExportTabsRef.current.set(targetSessionId, tab);
          else {
            waitingBrowserExportsRef.current.set(targetSessionId, browserJob);
            setWaitingShareExportSessionIds(previous => new Set(previous).add(targetSessionId));
          }
        }
        return current;
      },
      () => setShareExportProgress(previous => ({ ...previous, [targetSessionId]: tRef.current('share.statusReconnecting') })),
    );
    if (status === null) return;
    if (status.state === 'failed') {
      closeShareExportTab(targetSessionId);
      forgetPendingShareImageJob(window.sessionStorage, targetSessionId, status.job_id);
      if (status.error === 'share_export_tab_closed') {
        const sessionState = useSessionStore.getState();
        const exportedSession = sessionState.currentSession?.session_id === targetSessionId
          ? sessionState.currentSession
          : sessionState.sessions.find(session => session.session_id === targetSessionId);
        const exportedSessionTitle = toDisplaySessionTitle(exportedSession?.title ?? '') || targetSessionId;
        toast.open({
          id: `share-export-stopped:${status.job_id}`,
          content: tRef.current('share.exportStopped', { sessionTitle: exportedSessionTitle }),
          duration: 5,
          testId: 'app-share-export-stopped-toast',
          dataVariant: targetSessionId,
        });
        return;
      }
      throw new Error(status.error || 'share_export_job_failed');
    }

    if (status.renderer === 'browser' && resumedStatus.state === 'completed' && status.phase !== 'download_started' && status.phase !== 'download_sent') {
      // A reloaded chat can resume a published artifact after its renderer has gone.
      status = await startShareImageJobDownload({ ...status, client_token: resumedStatus.client_token });
    }
    let saved: boolean;
    try {
      saved = status.renderer === 'browser'
        ? await waitForShareImageJobTransfer(status, () => shareExportMonitorTokensRef.current.get(targetSessionId) === token,
          current => setShareExportProgress(previous => ({ ...previous, [targetSessionId]: shareExportPhaseText(current.phase, current.progress) }))) !== null
        : await saveShareImageJob(status.job_id, status.filename.trim());
    } catch (error) {
      if (error instanceof Error && ['share_export_download_start_timeout', 'share_export_download_interrupted'].includes(error.message)) closeShareExportTab(targetSessionId);
      throw error;
    }
    if (saved) closeShareExportTab(targetSessionId);
    forgetPendingShareImageJob(window.sessionStorage, targetSessionId, status.job_id);
    if (saved) showSaveToast();
  }, [closeShareExportTab, showSaveToast, shareExportPhaseText, i18n.language, i18n.resolvedLanguage]);

  useEffect(() => {
    const targetSessionId = sessionId;
    if (isEnterprise() || window.jiuwenDesktop?.isElectron) return;
    if (!targetSessionId || isConversationDraft(targetSessionId)) return;
    if (shareExportMonitorTokensRef.current.has(targetSessionId)) return;

    void (async () => {
      const pendingJobId = readPendingShareImageJobId(window.sessionStorage, targetSessionId);
      let status: ShareImageExportJobStatus | null;
      try {
        status = await findShareImageJobForSession(targetSessionId, window.sessionStorage);
      } catch (error) {
        console.error('Failed to query active share image export:', error);
        if (pendingJobId !== null) window.alert(tRef.current('share.exportFailed'));
        return;
      }
      if (status === null) return;
      // A failed transfer is retried by the user's next export click. Reloading
      // preserves its artifact without repeating the failure dialog or download.
      if (status.renderer === 'browser' && status.state === 'completed' && status.phase === 'download_failed') return;
      if (shareExportMonitorTokensRef.current.has(targetSessionId)) return;

      const token = Symbol(targetSessionId);
      shareExportMonitorTokensRef.current.set(targetSessionId, token);
      setShareExportSessionActive(targetSessionId, true);
      try {
        await monitorAndSaveShareImageJob(
          status,
          targetSessionId,
          token,
        );
      } catch (error) {
        console.error('Failed to monitor share image export:', error);
        window.alert(tRef.current(shareImageExportErrorKey(error)));
      } finally {
        if (shareExportMonitorTokensRef.current.get(targetSessionId) === token) {
          shareExportMonitorTokensRef.current.delete(targetSessionId);
          setShareExportSessionActive(targetSessionId, false);
        }
      }
    })();
  }, [monitorAndSaveShareImageJob, sessionId, setShareExportSessionActive]);

  const handleExportShare = useCallback(async () => {
    if (isEnterprise()) return;
    const currentSessionId = sessionIdRef.current;
    if (window.jiuwenDesktop?.isElectron && typeof window.jiuwenDesktop.onShareImageExportProgress !== 'function') {
      window.alert(t('share.desktopRestartRequired'));
      return;
    }
    const waitingJob = waitingBrowserExportsRef.current.get(currentSessionId);
    if (waitingJob) {
      const tab = openShareImageExportTab(waitingJob.status, waitingJob.locale);
      if (!tab) { window.alert(t('share.popupBlocked')); return; }
      browserExportTabsRef.current.set(currentSessionId, tab);
      waitingBrowserExportsRef.current.delete(currentSessionId);
      setWaitingShareExportSessionIds(previous => {
        const next = new Set(previous);
        next.delete(currentSessionId);
        return next;
      });
      return;
    }
    if (
      !currentSessionId
      || isConversationDraft(currentSessionId)
      || (isProcessing && !isPaused)
      || shareExportMonitorTokensRef.current.has(currentSessionId)
    ) {
      return;
    }
    const token = Symbol(currentSessionId);
    const plainWeb = !window.jiuwenDesktop?.isElectron && !window.pywebview;
    shareExportMonitorTokensRef.current.set(currentSessionId, token);
    setShareExportSessionActive(currentSessionId, true);
    setShareExportProgress(current => ({ ...current, [currentSessionId]: t('share.preparing') }));
    try {
      if (window.jiuwenDesktop?.isElectron) {
        const saved = await window.jiuwenDesktop.exportShareImage(
          currentSessionId,
          i18n.resolvedLanguage ?? i18n.language,
        );
        if (saved) showSaveToast();
        return;
      }
      const pending = await findShareImageJobForSession(currentSessionId, window.sessionStorage);
      if (pending && pending.state === 'completed') {
        await monitorAndSaveShareImageJob(pending, currentSessionId, token);
        return;
      }
      const createResponse = await gatewayFetch('/share-api/jobs', {
        method: 'POST',
        cache: 'no-store',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          session_id: currentSessionId,
          locale: i18n.resolvedLanguage ?? i18n.language,
          allow_browser_render: plainWeb,
        }),
      });
      const created = await readShareImageJobResponse(createResponse);
      rememberPendingShareImageJob(window.sessionStorage, currentSessionId, created, i18n.resolvedLanguage ?? i18n.language);
      await monitorAndSaveShareImageJob(
        created,
        currentSessionId,
        token,
        plainWeb,
      );
    } catch (error) {
      console.error('Failed to export share image:', error);
      window.alert(t(shareImageExportErrorKey(error)));
    } finally {
      if (shareExportMonitorTokensRef.current.get(currentSessionId) === token) {
        shareExportMonitorTokensRef.current.delete(currentSessionId);
        setShareExportSessionActive(currentSessionId, false);
      }
    }
  }, [
    i18n.language,
    i18n.resolvedLanguage,
    isPaused,
    isProcessing,
    monitorAndSaveShareImageJob,
    setShareExportSessionActive,
    showSaveToast,
    t,
  ]);

  const routeSessionMissing = routeSessionId !== null
    && initialDataLoaded
    && missingSessionId === routeSessionId
    && isConversationMissing(routeSessionId, true, sessions);
  const showConversationNotFound = route.kind === 'not-found' || routeSessionMissing;
const showWorkspaceDivider = effectiveTeamAreaExpanded && !showConversationNotFound && !shouldFullscreen;
  const isNewSessionPromotion = Boolean(sessionId && sessionIdsCreatedInThisPageRef.current.has(sessionId));
  const composerFocusKey = showConversationNotFound ? null : `${sessionId}:${composerFocusNonce}`;
  const activeApplicationPlugin = visibleApplicationPlugins.find(
    (plugin) => plugin.nav_key === activeNav,
  );
  const isExportingShare = exportingShareSessionIds.has(sessionId);

  useEffect(() => {
    if (!showWorkspaceDivider) clearChatPanelResize();
    return () => {
      clearChatPanelResize();
    };
  }, [clearChatPanelResize, showWorkspaceDivider]);

  const promptSuggestionSessionId = useChatStore((s) => s.activeSessionId);
  const hasSuggestionConversation = useChatStore((s) => {
    const runtime = s.runtimes[s.activeSessionId ?? ''];
    return Boolean(runtime && (runtime.isLoadingHistory || runtime.historyPagerMeta
      || runtime.messages.length || runtime.toolExecutionOrder.length));
  });
  const promptSuggestionBox = usePromptSuggestionBox(promptSuggestionSessionId, hasSuggestionConversation, activeNav === 'chat');
  useEffect(() => {
    promptSuggestionBox.setEnabled(normalizeConfigBoolean(serverConfig?.prompt_suggestion_enabled));
  }, [promptSuggestionBox.setEnabled, serverConfig?.prompt_suggestion_enabled]);
  const renderJiuwenMateExistingPage = (nav: JiuwenMateExistingPage, settingsNavigation?: SettingsNavigationTarget) => {
    if (nav === 'memory') {
      return memoryEnabled ? <MemoryPage isConnected={isConnected} request={request} /> : null;
    }
    if (nav === 'agents') {
      return (
        <div className="app-section min-h-0">
          <AgentManagementPanel
            isActive
            onUseAgent={(packageName) => openInstalledExpertRef.current(packageName)}
            onUsePrompt={handleUseAgentPrompt}
            onUseAgentGroup={(groupId) => {
              setIsJiuwenMate(false);
              handleUseAgentGroup(groupId);
            }}
            onUseGroupPrompt={(groupId, prompt) => {
              setIsJiuwenMate(false);
              handleUseGroupPrompt(groupId, prompt);
            }}
            onCreateViaChat={() => {
              setIsJiuwenMate(false);
              requestSessionNavigation('new', {
                initialInputValue: t('agentManagement.actions.createViaChatPrompt'),
                initialSelectedSkills: ['agent-creator'],
              });
            }}
            onCreateGroupViaChat={() => {
              setIsJiuwenMate(false);
              requestSessionNavigation('new', {
                initialInputValue: t('agentManagement.group.actions.createViaChatPrompt'),
                initialSelectedSkills: ['agent-group-creator'],
                forceMode: 'agent',
              });
            }}
            navigationRequest={agentManagementNavigationRequest}
          />
        </div>
      );
    }
    if (nav === 'personalContext') {
      if (!FEATURE_PERSONAL_CONTEXT_UI) return null;
      return (
        <div className="app-section">
          <PersonalContextPanel isConnected={isConnected} isActive />
        </div>
      );
    }
    if (nav === 'skills') {
      return (
        <div className="app-section">
          <SkillPanel
            sessionId={sessionId}
            isConnected={isConnected}
            isActive
            symphonyEnabled={normalizeConfigBoolean(serverConfig?.symphony_enabled)}
            onSymphonyEnabledChange={saveSymphonyEnabled}
            onNavigateToSettings={() => requestSettingsModule('agent')}
          />
        </div>
      );
    }
    if (nav === 'connectorMarket') {
      return (
        <div className="app-page-body">
          <div className="page-content">
            <ConnectorMarketPanel
              sessionUse={false}
              onCreateViaChat={() => window.dispatchEvent(new CustomEvent('jiuwen:new-conversation', {
                detail: {
                  skillName: 'plugin-creator',
                  suffixText: t('connectorMarket.chatPrompts.createPlugin'),
                  metadata: { scene: 'create_plugin' },
                },
              }))}
            />
          </div>
        </div>
      );
    }
    return (
      <div className="app-section">
        <SettingsPage
          definition={settingsPageDefinition}
          isConnected={isConnected}
          connectionState={connectionState}
          request={settingsRequest}
          onHasChangesChange={handleSettingsHasChangesChange}
          onDetectExternalCli={detectExternalCli}
          onSelectExternalCliPath={selectExternalCliPath}
          onTrackExternalCliDependencyInstalls={trackExternalCliDependencyInstalls}
          externalCliInstallStatuses={externalCliInstallStatuses}
          onGetExternalCliInstallStatus={getExternalCliDependencyInstallStatus}
          onExternalCliInstallStatusChange={updateExternalCliInstallStatus}
          externalCliPendingChoices={externalCliPendingChoices}
          onExternalCliPendingChoicesChange={setExternalCliPendingChoices}
          externalCliDetectResults={externalCliDetectResults}
          onExternalCliDetectResultsChange={setExternalCliDetectResults}
          initialModuleId={settingsNavigation?.moduleId}
          hiddenSections={hiddenSettingsSections}
          navigationTarget={settingsNavigation}
        />
      </div>
    );
  };

  useEffect(() => {
    if (webUIPage && webUIPage.scope !== 'application' && webUIPage.sessionId !== sessionId) {
      setWebUIPage(null);
      if (activeNav === 'webui') setActiveNav('chat');
    }
  }, [activeNav, sessionId, webUIPage]);

  const webUIReady = (initialDataLoaded || configError !== null) && isConnected;
  const sidebarSessionId = sessionId && !isConversationDraft(sessionId) && !isRemoteConversation ? sessionId : null;
  const applicationPresentation = (
    <ApplicationPresentationHost sessionId={sessionId} connected={isConnected}
      onSelect={preparePresentationConversation}
      onSend={async (conversation, text) => {
        if (isConversationDraft(conversation.sessionId)) {
          const acceptedSessionId = await handleSendMessage(text);
          return { accepted: typeof acceptedSessionId === 'string', conversationKey: acceptedSessionId ?? sessionIdRef.current };
        }
        const accepted = await sendMessage(text, conversation.sessionId);
        return { accepted, conversationKey: conversation.conversationKey };
      }}
      onStop={(conversation) => cancelAgentConversation(conversation.sessionId)}
      onWorkspace={preparePresentationConversation} />
  );

  if (isJiuwenMate) {
    return (
      <SidebarFooterProvider ready={webUIReady} sessionId={null}>
        {applicationPresentation}
        <JiuwenMateApp
          webUIReady={webUIReady}
          onExit={() => {
            setIsJiuwenMate(false);
            if (route.kind === 'group-chat') navigate({ kind: 'chat-new' });
          }}
          groupId={route.kind === 'group-chat' ? route.groupId : undefined}
          onSelectGroup={(groupId) => navigate(groupId ? { kind: 'group-chat', groupId } : { kind: 'chat-new' })}
          renderExistingPage={renderJiuwenMateExistingPage}
          hiddenExistingPages={jiuwenMateHiddenPages}
          useInstalledExpertRef={openInstalledExpertRef}
          confirmDiscardSettings={confirmDiscardSettings}
        />
        <LoginDialog />
      </SidebarFooterProvider>
    );
  }

  const webUIPageSection =
    webUIPage && (webUIPage.scope === 'application' || (activeNav === 'webui' && webUIPage.sessionId === sessionId)) ? (
      <div
        className={`app-section flex min-h-0 min-w-0 flex-col overflow-y-auto${activeNav === 'webui' ? '' : ' is-hidden'}`}
        data-testid="app-webui-page"
      >
        <WebUIPageHost target={webUIPage} />
      </div>
    ) : null;

  return (
    <SidebarFooterProvider ready={webUIReady} sessionId={sidebarSessionId}>
    {applicationPresentation}
    <WebUISlotProvider
      sessionId={sidebarSessionId}
      sessionKey={sessionId && !isConversationDraft(sessionId) ? sessionId : null}
      activePage={activeNav === 'webui' ? webUIPage : null}
      onOpenPage={(target) => {
        if (handleNavigate('webui')) setWebUIPage(target);
      }}
    >
    {webUIPanels.localViews}
    <div
      className={`shell shell--icon-rail ${activeNav === 'agents' ? 'shell--agent-management' : ''}`}
      data-testid="app-shell"
      data-session-id={sessionId}
    >
      <ApplicationConversationRuntimes sessionId={sessionId} />
      {/* Navigation Sidebar */}
      <SessionSidebar
        webUIReady={webUIReady}
        activeNav={activeNav}
        onNavigate={handleNavItemClick}
        onNewSession={handleNewSession}
        showNewSession={false}
        hiddenNavItems={hiddenNavItems}
        applicationPlugins={isEnterprise() ? [] : visibleApplicationPlugins}
        onNavItemHover={(key) => {
          const target = (
            key === 'chat' ||
            (key === 'settings' && isSettingsNarrowViewport) ||
            (key === 'experiments' && !rsiListKnownEmpty)
          ) ? key : null;
          hoverSidebarPeek(!hasFixedSecondarySidebar ? target : null);
        }}
        onNavItemPointerDownCapture={(key) => {
          if (key === sidebarPeek) peekSurfaceProps.onPointerDownCapture();
        }}
        onToggleJiuwenMate={isEnterprise() ? undefined : () => {
          setIsJiuwenMate(reenterJiuwenMate({ isJiuwenMate, activeNav }).isJiuwenMate);
        }}
      />

      {modelSetupGuideStep !== null ? (
        <ModelSetupGuide
          step={modelSetupGuideStep}
          onAcknowledge={acknowledgeModelSetupGuide}
          onSkip={skipModelSetupGuide}
        />
      ) : null}

      {/* Main Content */}
      <main
        className={`content ${activeNav === 'chat' ? 'content--chat' : ''} ${effectiveTeamAreaExpanded ? 'content--team-expanded' : ''}`}
      >
        {configError && (
          isBackendRestartWindow(isConnected, restartModalOpen) ? (
            <div className="card mb-4" data-testid="app-config-restarting">
              <div className="text-sm text-text-muted">{t('app.restarting')}</div>
            </div>
          ) : (
            <div className="card mb-4" data-testid="app-config-error">
              <div className="text-sm text-text-muted">
                {configError}. {t('app.configErrorHint')}
                <span className="mono"> python -m tests.web_gateway_jiuwenclaw_integration </span>
                {t('app.configErrorDefault')}
                <span className="mono"> jiuwenswarm/channels/web/frontend/.env.local </span>
                {t('app.configErrorEnv')} <span className="mono">VITE_API_BASE</span> {t('common.and')}{' '}
                <span className="mono">VITE_WS_BASE</span>.
              </div>
            </div>
          )
        )}

        {sidebarPeek && sidebarPeek !== 'settings' && !hasFixedSecondarySidebar && (sidebarPeek !== 'experiments' || !rsiListKnownEmpty) && (
          <div className="chat-layout--peek-host" {...peekSurfaceProps}>
            {sidebarPeek === 'chat' ? (
              <ConversationSidebar
                activeSessionId={route.kind === 'group-chat'
                  ? route.groupId ?? null
                  : activeNav === 'cron' || isConversationDraft(sessionId) ? null : sessionId}
                revealSessionId={activeNav === 'chat' ? appEditSessionToReveal : null}
                onSessionRevealed={handleAppEditSessionRevealed}
                onNew={(options) => requestSessionNavigation('new', options)}
                onSelect={requestSessionNavigation}
                onCreateProject={handleCreateDraftProject}
                onSelectDesignSession={handleSelectDesignSession}
                activeDesignSessionId={route.kind === 'design-project' ? route.sessionId : undefined}
                designCanvasOpen={activeNav !== 'cron' && designCanvasOpen}
                onProjectRemoved={handleProjectRemoved}
                onOpenCron={() => handleNavigate('cron')}
                isCronActive={activeNav === 'cron'}
                collapsed={false}
                floating
                peek
                onToggleCollapse={isMobile ? undefined : () => pinSecondarySidebar('chat')}
              />
            ) : (
              <RsiRailPeek
                onOpenExperiments={() => handleNavigate('experiments')}
                onCreate={() => {
                  if (handleNavigate('experiments')) setRsiOpenCreateNonce((n) => n + 1);
                }}
                onPin={isRsiNarrowViewport ? undefined : () => pinSecondarySidebar('experiments')}
              />
            )}
          </div>
        )}

        {activeNav === 'chat' && (
          <>
            <div className="chat-layout flex-1 flex min-h-0 overflow-hidden">
              <ConversationSidebar
                activeSessionId={route.kind === 'group-chat'
                  ? route.groupId ?? null
                  : isConversationDraft(sessionId) ? null : sessionId}
                revealSessionId={appEditSessionToReveal}
                onSessionRevealed={handleAppEditSessionRevealed}
                onNew={(options) => requestSessionNavigation('new', options)}
                onSelect={requestSessionNavigation}
                onCreateProject={handleCreateDraftProject}
                onSelectDesignSession={handleSelectDesignSession}
                activeDesignSessionId={route.kind === 'design-project' ? route.sessionId : undefined}
                designCanvasOpen={designCanvasOpen}
                onProjectRemoved={handleProjectRemoved}
                onOpenCron={() => handleNavigate('cron')}
                isCronActive={false}
                collapsed={conversationSidebarCollapsed}
                onToggleCollapse={toggleConversationSidebar}
                hideCollapseButton={designCanvasOpen}
              />
              {!isEnterprise() && workspaceWorkMode === 'design' && route.kind === 'design-project' ? (
                  <DesignerPage
                    projectId={route.projectId}
                    sessionId={route.sessionId}
                    sidebarCollapsed={conversationSidebarCollapsed}
                    onToggleSidebarCollapse={() => {
                      if (isMobile) {
                        if (sidebarPeek === 'chat') closeSidebarPeek();
                        else openSidebarPeek('chat');
                        return;
                      }
                      toggleConversationSidebar();
                    }}
                    onOpenSession={(nextProjectId, nextSessionId, options) => {
                      navigate(
                        { kind: 'design-project', projectId: nextProjectId, sessionId: nextSessionId },
                        options,
                      );
                    }}
                  />
              ) : (
              <div
                className={`chat-workspace flex-1 flex min-h-0 overflow-hidden ${insetTrajectoryFloatingTasks ? 'chat-workspace--trajectory-floating-tools' : ''}`}
              >
                {showConversationNotFound && (
                  <div
                    className="flex-1 flex flex-col items-center justify-center gap-4"
                    data-testid="app-conversation-not-found"
                  >
                    <h1 className="text-lg font-semibold text-text" data-testid="app-conversation-not-found-title">{t('multiSession.notFound.title')}</h1>
                    <div className="flex gap-2">
                      <button
                        className="btn primary"
                        onClick={() => enterNewConversation()}
                        data-testid="app-conversation-not-found-new-button"
                      >
                        {t('multiSession.notFound.newConversation')}
                      </button>
                    </div>
                  </div>
                )}
                {/* Chat Panel - 在展开时可拖拽调整宽度 */}
                <div
                  className={`${showConversationNotFound || shouldFullscreen ? 'hidden' : 'flex'} chat-layout__surface pt-0 flex-col ${isConversationDraft(sessionId) ? 'chat-layout__surface--draft' : ''} ${effectiveTeamAreaExpanded ? '' : 'min-w-0'} min-h-0 ${effectiveTeamAreaExpanded ? '' : 'flex-1'}`}
                  style={{
                    ...(effectiveTeamAreaExpanded ? { width: `${chatPanelWidthPct}%` } : {}),
                    '--trajectory-composer-clearance': `${trajectoryComposerClearance(
                      composerDocked,
                      composerCollapsed || composerHeldClosed,
                      trajectoryComposerHeight,
                    )}px`,
                  } as CSSProperties}
                  data-testid="app-chat-surface"
                >
<SingleAgentSurface
                    activeView={chatSurfaceView}
                    chat={(
                      <ChatPanel
                        promptSuggestionBox={promptSuggestionBox}
                        onOpenGeneralSettings={() => requestSettingsModule('general')}
                        onSendMessage={handleSendMessage}
                        onEnsureSession={ensureApplicationPluginSession}
                        conversationCreated={!isConversationDraft(sessionId)}
                        npcSession={currentSession?.session_id === sessionId && currentSession?.npc_session === true}
                        headerActions={sessionId && !isConversationDraft(sessionId) ? (
                          <AppMarketEditorAction key={sessionId} sessionId={sessionId} onOpen={preview => {
                            useSessionStore.getState().setAppMarketPreview(sessionId, preview);
                            setHeartbeatPanelOpen(false);
                            setToolPanelHidden(false);
                            setSingleAgentPanelActiveTab('app');
                            setPanelExpanded(true);
                          }} />
                        ) : undefined}
                        onForkSession={handleForkSession}
                        continuedFromSessionId={continuedFromSessionId}
                        onOpenContinuedFromSession={handleOpenContinuedFromSession}
                        onInputIntent={handleSessionInputIntent}
                        onPersistMedia={handlePersistMedia}
                        onPersistDocuments={handlePersistDocuments}
                        onDiscardMedia={handleDiscardMedia}
                        onInterrupt={handleInterrupt}
                        onCancel={handleCancel}
                        onSwitchMode={handleSwitchMode}
                        onCreateProject={handleCreateDraftProject}
                        onSelectService={(serviceId) => handleNewSession({ serviceId })}
                        isProcessing={isProcessing}
                        isConnected={isConnected}
                        onUserAnswer={handleUserAnswer}
                        onExportShare={handleExportShare}
                        isExportingShare={isExportingShare}
                        shareExportProgress={shareExportProgress[sessionId]}
                        isWaitingShareExportTab={waitingShareExportSessionIds.has(sessionId)}
                        canExportShare={Boolean(sessionId && !isConversationDraft(sessionId) && (!isProcessing || isPaused))}
                        sessionTitle={sessionTitle}
                        sessionProjectName={sessionProjectName}
                        sessionProject={sessionProject}
                        topicStarterProjectId={topicStarterProjectId}
                        welcomeVariant={isConversationDraft(sessionId) ? chatWelcomeVariant : null}
                        teamAreaExpanded={toolPanelHidden ? null : isTeamAreaExpanded}
                        autoFocusKey={composerFocusKey}
                        onNavigateToSkills={() => handleNavigate('skills')}
                        onNavigateToAgents={handleNavigateToAgentManagement}
                        onToggleTeamArea={handleToggleDetailPanel}
                        onOpenCodeReview={handleOpenCodeReview}
                        permissionProfile={httpReadOnly ? savedPermission?.profile ?? null : composerPermissionProfile}
                        boundTeamPermission={boundTeamPermission}
                        pendingPermissionChange={mode === 'agent' && !!permissionDraft}
                        permissionControlPending={permissionControlsPending.has(sessionId)}
                        heartbeatPanelOpen={heartbeatPanelOpen}
                        onToggleHeartbeatPanel={handleToggleHeartbeatPanel}
                        onSavePermission={savePermissionSilent}
                        historyPager={chatHistoryPager}
                        isHistoryRestoring={isRestoringHistorySession}
                        onSetGoal={setGoalObjective}
                        onPauseGoal={pauseGoal}
                        onResumeGoal={resumeGoal}
                        onRefreshGoal={refreshGoal}
                        onClearGoal={handleClearGoal}
                        onDrainTaskQueueIfIdle={drainTaskQueueIfIdle}
                        composerDocked={composerDocked}
                        composerCollapsed={composerCollapsed || composerHeldClosed}
                        composerToggleDisabled={composerHeldClosed}
                        onToggleComposerCollapsed={toggleTrajectoryComposer}
                        onComposerHeightChange={setTrajectoryComposerHeight}
                        onContinueQueuedSessionMessages={handleContinueQueuedSessionMessages}
                        diagnosisEntryAvailable={diagnosisEntryAvailable}
                        diagnosisActive={chatSurfaceView === 'diagnosis'}
                        onToggleDiagnosis={toggleDiagnosisView}
                      />
                    )}
                    chatLabel={t('nav.chat')}
                    diagnosis={(
                      <Suspense
                        fallback={(
                          <div className="trajectory-view-loading">
                            {t('trajectory.loading')}
                          </div>
                        )}
                      >
                        <LazyTrajectoryAnalysisPage
                          active={chatSurfaceView === 'diagnosis'}
                          mode={mode}
                          sessionId={sessionId}
                          onBack={leaveDiagnosisView}
                          onComposerPolicyChange={setDiagnosisComposerPolicy}
                          onComposerFilled={returnToChatAfterFill}
                          pluginGenerationSelection={pluginTrajectorySelection}
                          onPluginGenerationSelectionComplete={completePluginTrajectorySelection}
                        />
                      </Suspense>
                    )}
                    diagnosisEnabled={diagnosisEntryAvailable}
                    diagnosisRequested={diagnosisUiRequested}
                    mode={mode}
                    onViewChange={selectChatSurfaceView}
                    tabListLabel={t('trajectory.tabs.aria')}
                    trajectory={null}
                    trajectoryEnabled={false}
                    trajectoryLabel={t('trajectory.tabs.trajectory')}
                    showNavigation={!isConversationDraft(sessionId)}
                    trajectoryRequested={false}
                  />
                </div>

                {/* 可拖拽分割线 */}
                {showWorkspaceDivider && (
                  <div
                    className="resize-divider resize-divider--workspace touch-none select-none"
                    role="separator"
                    aria-orientation="vertical"
                    onPointerDown={handleDividerPointerDown}
                    data-testid="app-workspace-divider"
                    onPointerMove={handleDividerPointerMove}
                    onPointerUp={finishDividerResize}
                    onPointerCancel={finishDividerResize}
                    onLostPointerCapture={(event) => {
                      clearChatPanelResize(event.pointerId);
                    }}
                  />
                )}

                {/* Tool Panel / Expanded Team Panel */}
                {!toolPanelHidden && trajectoryTaskPanelAvailable && !showConversationNotFound && !heartbeatPanelOpen && (
                  <ToolPanel
                    webUIPanels={webUIPanels}
                    sessionId={sessionId}
                    isConnected={conversationConnected}
                    project={sessionProject}
                    isNewSessionPromotion={isNewSessionPromotion}
                    teamAreaExpanded={panelExpanded}
                    teamAreaActiveTab={teamAreaActiveTab}
                    teamAreaActiveDetailTab={teamAreaActiveDetailTab}
                    teamAreaSelectedMemberId={teamAreaSelectedMemberId}
                    codeReviewTarget={codeReviewTarget}
                    teamAreaSelectedArtifactId={teamAreaSelectedArtifactId}
                    singleAgentPanelExpanded={panelExpanded}
                    singleAgentPanelActiveTab={singleAgentPanelActiveTab}
                    singleAgentPanelSelectedArtifactId={singleAgentPanelSelectedArtifactId}
                    singleAgentPanelSelectedSubagentId={singleAgentPanelSelectedSubagentId}
                    setTeamAreaExpanded={setPanelExpanded}
                    setTeamAreaActiveTab={setTeamAreaActiveTab}
                    setTeamAreaActiveDetailTab={setTeamAreaActiveDetailTab}
                    setTeamAreaSelectedMemberId={setTeamAreaSelectedMemberId}
                    setCodeReviewTarget={setCodeReviewTarget}
                    setTeamAreaSelectedArtifactId={setTeamAreaSelectedArtifactId}
                    setSingleAgentPanelExpanded={setPanelExpanded}
                    setSingleAgentPanelActiveTab={setSingleAgentPanelActiveTab}
                    setSingleAgentPanelSelectedArtifactId={setSingleAgentPanelSelectedArtifactId}
                    setSingleAgentPanelSelectedSubagentId={setSingleAgentPanelSelectedSubagentId}
                    shouldFullscreen={shouldFullscreen}
                    onCloseFloating={() => handleToggleDetailPanel(null)}
                  />
                )}

                {/* 心跳面板：跟 ToolPanel 一样占用右侧工作区一栏，而不是浮在页面上方的浮层 */}
                {!isEnterprise() && heartbeatPanelOpen && sessionId && !isConversationDraft(sessionId) && !showConversationNotFound && (
                  <HeartbeatPanel sessionId={sessionId} onClose={() => setHeartbeatPanelOpen(false)} />
                )}
              </div>
              )}
            </div>
          </>
        )}
        {activeNav === 'experiments' && (
          <div className="app-section">
            <RsiPage
              collapsed={rsiSidebarCollapsed}
              onCollapse={() => { closeSidebarPeek(); setSecondarySidebarCollapsed((v) => !v); }}
              openCreateNonce={rsiOpenCreateNonce}
            />
          </div>
        )}
        {reaEntryEnabled && activeNav === 'rea' && (
          <div className="app-section">
            <ReaSetupPage
              onUseRea={(prompt) =>
                requestSessionNavigation('new', {
                  initialInputValue: prompt,
                  initialSelectedSkills: ['reverse-engineer-anything'],
                  initialEnabledMcps: ['rea'],
                  forceMode: 'agent.code.normal',
                  metadata: { prefer_mcp: 'rea' },
                })
              }
            />
          </div>
        )}
        {hasVisitedAgents && (
          <div className={`app-section min-h-0 ${activeNav === 'agents' ? '' : 'is-hidden'}`}>
            <AgentManagementPanel
              isActive={activeNav === 'agents'}
              onUseAgent={handleUseAgent}
              onUsePrompt={handleUseAgentPrompt}
              onUseAgentGroup={handleUseAgentGroup}
              onUseGroupPrompt={handleUseGroupPrompt}
              onCreateViaChat={() => requestSessionNavigation('new', {
                initialInputValue: t('agentManagement.actions.createViaChatPrompt'),
                initialSelectedSkills: ['workswarm-builtin'],
              })}
              onCreateGroupViaChat={() => requestSessionNavigation('new', {
                initialInputValue: t('agentManagement.group.actions.createViaChatPrompt'),
                initialSelectedSkills: ['workswarm-builtin'],
                forceMode: 'agent',
              })}
              navigationRequest={agentManagementNavigationRequest}
            />
          </div>
        )}
        {activeNav === 'workspace' && isEnterprise() && workspaceQuotaEnabled && (
          <div className="app-section min-h-0">
            <WorkspacePanel sessionId={sessionId} />
          </div>
        )}
        {activeNav === 'approvals' && isEnterprise() && workspaceQuotaEnabled && (
          <div className="app-section min-h-0">
            <ApprovalsPanel />
          </div>
        )}
        {isEnterprise() && activeNav === 'teams' && (
          <div className="app-section min-h-0">
            <TeamPanel onSessionsDeleted={handleTeamSessionsDeleted} />
          </div>
        )}
        {activeNav === 'sessions' && (
          <div className="app-section">
            <SessionsPanel
                currentSessionId={sessionId}
                isConnected={isConnected}
                isProcessing={isProcessing}
                mode={mode}
                onRestoreSession={handleRestoreSession}
            />
          </div>
        )}
        {activeNav === 'cron' && (
          <div className="chat-layout flex-1 flex min-h-0 overflow-hidden">
            {/*
              停留在定时任务时，项目/会话列表不应该还显示"选中"效果——定时任务和它们是同一级的。
              互斥选中关系，传 null 让列表里的选中态清空（沿用"新建会话时传 null"的既有语义）。
            */}
            <ConversationSidebar
              activeSessionId={null}
              onNew={(options) => requestSessionNavigation('new', options)}
              onSelect={requestSessionNavigation}
              onOpenCron={() => handleNavigate('cron')}
              isCronActive
              collapsed={conversationSidebarCollapsed}
              onToggleCollapse={() => { closeSidebarPeek(); setSecondarySidebarCollapsed((v) => !v); }}
            />
            <div className="chat-workspace flex-1 flex min-h-0 overflow-hidden">
              <CronPanel
                  sessionId={sessionId}
                  onCreateViaChat={(initialInputValue) => requestSessionNavigation('new', { initialInputValue })}
                  onSelectSession={(session, seedUserMessage, selectOptions?: CronSelectSessionOptions) => {
                  if (typeof session === 'string') {
                    return handleRestoreSession(session, undefined, undefined, seedUserMessage, {
                      cronDeliveryChannel: selectOptions?.deliveryChannel,
                    });
                  }
                  requestSessionNavigation(session);
                  }}
              />
            </div>
          </div>
        )}
        {(activeNav === 'settings' || (isSettingsNarrowViewport && sidebarPeek === 'settings' && !hasFixedSecondarySidebar)) && (
          <div className={activeNav === 'settings' ? 'app-section' : 'app-section--peek-only'}>
            <SettingsPage
              definition={settingsPageDefinition}
              appVersion={typeof serverConfig?.app_version === 'string' ? serverConfig.app_version : undefined}
              onRecommendationEnabledChange={promptSuggestionBox.setEnabled}
              isConnected={isConnected}
              connectionState={connectionState}
              request={settingsRequest}
              onHasChangesChange={handleSettingsHasChangesChange}
              onDetectExternalCli={detectExternalCli}
              onValidateExternalCliPaths={validateExternalCliPaths}
              onPruneExternalCliPathHistories={pruneExternalCliPathHistories}
              onSelectExternalCliPath={selectExternalCliPath}
              onTrackExternalCliDependencyInstalls={trackExternalCliDependencyInstalls}
              externalCliInstallStatuses={externalCliInstallStatuses}
              onGetExternalCliInstallStatus={getExternalCliDependencyInstallStatus}
              onExternalCliInstallStatusChange={updateExternalCliInstallStatus}
              externalCliPendingChoices={externalCliPendingChoices}
              onExternalCliPendingChoicesChange={setExternalCliPendingChoices}
              externalCliDetectResults={externalCliDetectResults}
              onExternalCliDetectResultsChange={setExternalCliDetectResults}
              initialModuleId={requestedSettingsNavigation?.moduleId}
              hiddenSections={hiddenSettingsSections}
              navigationTarget={requestedSettingsNavigation ?? undefined}
              sidebar={{
                isActive: activeNav === 'settings',
                collapsed: isSettingsNarrowViewport,
                peek: isSettingsNarrowViewport && sidebarPeek === 'settings' && !hasFixedSecondarySidebar,
                surfaceProps: peekSurfaceProps,
                onNavigate: () => { handleNavigate('settings'); },
              }}
            />
          </div>
        )}
        {activeApplicationPlugin && (
          <div className="app-section">
            <ApplicationPluginOutlet contribution={activeApplicationPlugin} />
          </div>
        )}
        {/* 任务功能区的右侧页面：会话列表保留在左，插件页面进入工作区；菜单主页面仍为独立整页 */}
        {webUIPageSection && webUIPage?.slotId === 'task.function.main' ? (
          <div
            className="chat-layout flex-1 flex min-h-0 overflow-hidden"
            style={{ display: activeNav === 'webui' ? undefined : 'none' }}
            data-testid="app-webui-task-page"
          >
            {activeNav === 'webui' && (
              <ConversationSidebar
                activeSessionId={isConversationDraft(sessionId) ? null : sessionId}
                onNew={(options) => requestSessionNavigation('new', options)}
                onSelect={requestSessionNavigation}
                onSelectDesignSession={handleSelectDesignSession}
                activeDesignSessionId={route.kind === 'design-project' ? route.sessionId : undefined}
                onProjectRemoved={handleProjectRemoved}
                onOpenCron={() => handleNavigate('cron')}
                isCronActive={false}
                collapsed={conversationSidebarCollapsed}
                onToggleCollapse={() => { closeSidebarPeek(); setSecondarySidebarCollapsed(true); }}
                hideCollapseButton={workspaceWorkMode === 'design' && route.kind === 'design-project'}
              />
            )}
            <div className="chat-workspace flex-1 flex min-h-0 overflow-hidden">
              {webUIPageSection}
            </div>
          </div>
        ) : (
          webUIPageSection
        )}
        {FEATURE_APP_UPDATER_UI && activeNav === 'updatepanel' && (
          <div className="app-section">
            <UpdatePanel isConnected={isConnected} request={request} />
          </div>
        )}

        {memoryEnabled && activeNav === 'memory' && (
          <div className="app-section" data-testid="app-memory-section">
            <MemoryPage isConnected={isConnected} request={request} />
          </div>
        )}

        {FEATURE_PERSONAL_CONTEXT_UI && hasVisitedPersonalContext && (
          <div className={`app-section ${activeNav === 'personalContext' ? '' : 'is-hidden'}`}>
            <PersonalContextPanel isConnected={isConnected} isActive={activeNav === 'personalContext'} />
          </div>
        )}

        {hasVisitedSkills && (
          <div className={`app-section ${activeNav === 'skills' ? '' : 'is-hidden'}`}>
            <SkillPanel
                sessionId={sessionId}
                isConnected={isConnected}
                isActive={activeNav === 'skills'}
                symphonyEnabled={normalizeConfigBoolean(serverConfig?.symphony_enabled)}
                onSymphonyEnabledChange={saveSymphonyEnabled}
                onNavigateToSettings={() => requestSettingsModule('agent')}
            />
          </div>
        )}
        {activeNav === 'connectorMarket' && (
          <div className="app-page-body">
            <div className="page-content">
              <ConnectorMarketPanel
                onCreateViaChat={() => window.dispatchEvent(new CustomEvent('jiuwen:new-conversation', {
                  detail: {
                    skillName: 'workswarm-builtin',
                    suffixText: t('connectorMarket.chatPrompts.createPlugin'),
                    metadata: { scene: 'create_plugin' },
                  },
                }))}
                onUseExample={(initialInputValue, mcpName, displayName) =>
                  requestSessionNavigation('new', {
                    initialInputValue,
                    initialEnabledMcps: [mcpName],
                    forceMode: 'agent',
                    metadata: { prefer_mcp: { id: mcpName, display_name: displayName ?? mcpName } },
                  })
                }
                onUsePluginExample={(initialInputValue, pluginId) =>
                  requestSessionNavigation('new', { initialInputValue, initialEnabledPlugins: [pluginId], forceMode: 'agent' })
                }
                onUseExtension={({ kind, id }) =>
                  requestSessionNavigation(
                    'new',
                    kind === 'plugin'
                      ? { initialEnabledPlugins: [id], forceMode: 'agent' }
                      : { initialEnabledMcps: [id], forceMode: 'agent' },
                  )
                }
              />
            </div>
          </div>
        )}
        {activeNav === 'appMarket' && (
          <div className="app-page-body">
            <div className="page-content">
              <AppMarketPage onEditApp={handleEditApp} />
            </div>
          </div>
        )}
      </main>

      {/* 全局命令式 toast 渲染出口（toast.open） */}
      <ToastStack />

      {saveToastVisible && (
        <div className="app-toast-wrapper app-toast-wrapper--top-center" data-testid="app-save-toast">
          <div className="app-session-toast animate-rise" data-testid="app-save-toast-message">
            {t('common.saveSuccess')}
          </div>
        </div>
      )}

      {authToastVisible && (
        <div className="app-toast-wrapper app-toast-wrapper--top-center" data-testid="app-auth-toast">
          <div className="app-session-toast animate-rise" data-testid="app-auth-toast-message">
            {t('auth.huawei.loginSuccessToast')}
          </div>
        </div>
      )}

      {/* 安全警告提示 */}
      {createErrorNotice && (
        <NoticeDialog
          title={createErrorNotice.title}
          message={createErrorNotice.message}
          messageKey={
            createErrorNotice.kind === 'quota'
              ? 'multiSession.errors.quotaExceeded'
              : undefined
          }
          actionLabel={
            createErrorNotice.kind === 'quota' && isEnterprise()
              ? t('agent.quota.requestExpand')
              : undefined
          }
          onNavigateSpace={() => {
            setCreateErrorNotice(null);
            window.dispatchEvent(new CustomEvent<string>('jiuwen:nav', { detail: 'workspace' }));
          }}
          onRequestExpand={() => {
            setCreateErrorNotice(null);
            requestOpenWorkspaceExpand();
          }}
          onAction={() => {
            setCreateErrorNotice(null);
            requestOpenWorkspaceExpand();
          }}
          onClose={() => setCreateErrorNotice(null)}
        />
      )}

      {securityAlertVisible && (
        <div className="app-toast-wrapper app-toast-wrapper--top" data-testid="app-security-alert">
          <div className="app-security-alert animate-rise" data-testid="app-security-alert-panel">
            <div className="app-security-alert__header" data-testid="app-security-alert-header">
              <div className="app-security-alert__title" data-testid="app-security-alert-title">
                <span>⚠️</span>
                <span className="text-xs font-medium text-text" data-testid="app-security-alert-title-text">{t('app.securityAlertTitle')}</span>
              </div>
              <button
                type="button"
                onClick={() => {
                  setSecurityAlertVisible(false);
                  if (securityAlertTimerRef.current) {
                    clearTimeout(securityAlertTimerRef.current);
                    securityAlertTimerRef.current = null;
                  }
                }}
                className="app-security-alert__close"
                data-testid="app-security-alert-close"
              >
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
                </svg>
              </button>
            </div>
            <div className="app-security-alert__content text-sm" data-testid="app-security-alert-content">
              {securityAlertContent}
            </div>
          </div>
        </div>
      )}

      {/* 配置保存后重启状态弹窗 */}
      {restartModalOpen && (
        <div className="app-restart-modal" data-testid="app-restart-modal">
          <div className="app-restart-modal__backdrop" data-testid="app-restart-modal-backdrop" />
          <div className="app-restart-modal__panel" data-testid="app-restart-modal-panel">
            <div className="flex flex-col items-center text-center" data-testid="app-restart-modal-body">
              {!restartSuccess ? (
                <div
                  className="w-12 h-12 rounded-full border-4 border-border border-t-accent animate-spin mb-4"
                  data-testid="app-restart-modal-status-icon"
                  data-variant="loading"
                />
              ) : (
                <div
                  className="w-12 h-12 rounded-full bg-ok/15 text-ok flex items-center justify-center mb-4"
                  data-testid="app-restart-modal-status-icon"
                  data-variant="success"
                >
                  <svg className="w-7 h-7" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                    <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                  </svg>
                </div>
              )}
              <h3 className="text-base font-semibold text-text mb-1" data-testid="app-restart-modal-title">
                {!restartSuccess
                  ? t('app.restarting')
                  : appliedWithoutRestart
                    ? t('app.configApplied')
                    : t('app.restartSuccess')}
              </h3>
              <p className="text-sm text-text-muted mb-5" data-testid="app-restart-modal-description">
                {!restartSuccess
                  ? t('app.restartWaiting')
                  : appliedWithoutRestart
                    ? t('app.configAppliedDesc')
                    : t('app.restartSuccessDesc')}
              </p>
              {restartSuccess && (
                <button
                  type="button"
                  onClick={closeRestartModal}
                  className="btn primary !px-4 !py-2"
                  data-testid="app-restart-modal-ok"
                >
                  {t('common.ok')}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* 登录弹窗：默认不显示，由 requestLogin() 等事件唤起 */}
      <LoginDialog />
    </div>
    </WebUISlotProvider>
    </SidebarFooterProvider>
  );
}

function App({
  settingsPageDefinition,
  resolveSettingsRequest,
}: {
  settingsPageDefinition: SettingsPageDefinition;
  resolveSettingsRequest: (openSourceRequest: SettingsRequest) => SettingsRequest;
}) {
  return (
    <ErrorBoundary>
      <DesktopTextEditContextMenu />
      <AppContent
        settingsPageDefinition={settingsPageDefinition}
        resolveSettingsRequest={resolveSettingsRequest}
      />
      <AssetPublishHost />
      <PluginReplacementDialog />
    </ErrorBoundary>
  );
}

export default App;
