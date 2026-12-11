// Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

import type { WebConnectionState } from '../../types';
import type { SettingsRequest } from './services/settingsContract';
import type {
  ExternalCliAgentKind,
  ExternalCliDependencyInstallStatus,
  ExternalCliDetectResult,
  ExternalCliPendingChoice,
} from '../../components/ExternalCliAgentsSection';
import type { ExternalCliInstallStatuses } from '../../components/ExternalCliInstallDialog';
import { SettingsPageLayout, type SettingsSidebarControls } from './SettingsPageLayout';
import { SettingsServicesProvider } from './services/SettingsServicesProvider';
import type { SettingsPageDefinition, SettingsSectionAccessNode } from './registry/types';
import type { SettingsModuleTarget, SettingsNavigationTarget } from './settingsNavigation';

export function SettingsPage({
  definition,
  appVersion,
  isConnected,
  connectionState,
  request,
  onHasChangesChange,
  onDetectExternalCli,
  onValidateExternalCliPaths,
  onPruneExternalCliPathHistories,
  onSelectExternalCliPath,
  onTrackExternalCliDependencyInstalls,
  externalCliInstallStatuses,
  onGetExternalCliInstallStatus,
  onExternalCliInstallStatusChange,
  externalCliPendingChoices,
  onExternalCliPendingChoicesChange,
  externalCliDetectResults,
  onExternalCliDetectResultsChange,
  onRecommendationEnabledChange,
  initialModuleId,
  hiddenSections,
  navigationTarget,
  sidebar,
}: {
  definition: SettingsPageDefinition;
  appVersion?: string;
  isConnected: boolean;
  connectionState: WebConnectionState;
  request: SettingsRequest;
  onHasChangesChange?: (hasChanges: boolean) => void;
  onDetectExternalCli?: (agent: ExternalCliAgentKind, path?: string, useBuiltin?: boolean) => Promise<ExternalCliDetectResult>;
  onValidateExternalCliPaths?: (paths: string[]) => Promise<Record<string, boolean | null>>;
  onPruneExternalCliPathHistories?: (agent: ExternalCliAgentKind, removePaths: string[]) => Promise<string[]>;
  onSelectExternalCliPath?: (agent: ExternalCliAgentKind, initialPath?: string) => Promise<string | null>;
  onTrackExternalCliDependencyInstalls?: (statuses: ExternalCliInstallStatuses) => void;
  externalCliInstallStatuses?: ExternalCliInstallStatuses;
  onGetExternalCliInstallStatus?: (
    agent: ExternalCliAgentKind,
  ) => Promise<ExternalCliDependencyInstallStatus>;
  onExternalCliInstallStatusChange?: (agent: ExternalCliAgentKind, status: ExternalCliDependencyInstallStatus) => void;
  externalCliPendingChoices?: Partial<Record<ExternalCliAgentKind, ExternalCliPendingChoice>>;
  onExternalCliPendingChoicesChange?: (
    next:
      | Partial<Record<ExternalCliAgentKind, ExternalCliPendingChoice>>
      | ((current: Partial<Record<ExternalCliAgentKind, ExternalCliPendingChoice>>) => Partial<
          Record<ExternalCliAgentKind, ExternalCliPendingChoice>
        >),
  ) => void;
  externalCliDetectResults?: Partial<Record<ExternalCliAgentKind, ExternalCliDetectResult>>;
  onExternalCliDetectResultsChange?: (
    next:
      | Partial<Record<ExternalCliAgentKind, ExternalCliDetectResult>>
      | ((current: Partial<Record<ExternalCliAgentKind, ExternalCliDetectResult>>) => Partial<
          Record<ExternalCliAgentKind, ExternalCliDetectResult>
        >),
  ) => void;
  onRecommendationEnabledChange?: (enabled: boolean) => void;
  initialModuleId?: SettingsModuleTarget;
  hiddenSections?: readonly SettingsSectionAccessNode[];
  navigationTarget?: SettingsNavigationTarget;
  sidebar?: SettingsSidebarControls;
}) {
  return (
    <SettingsServicesProvider
      navigationTarget={navigationTarget}
      appVersion={appVersion}
      isConnected={isConnected}
      connectionState={connectionState}
      request={request}
      onHasChangesChange={onHasChangesChange}
      onDetectExternalCli={onDetectExternalCli}
      onValidateExternalCliPaths={onValidateExternalCliPaths}
      onPruneExternalCliPathHistories={onPruneExternalCliPathHistories}
      onSelectExternalCliPath={onSelectExternalCliPath}
      onTrackExternalCliDependencyInstalls={onTrackExternalCliDependencyInstalls}
      externalCliInstallStatuses={externalCliInstallStatuses}
      onGetExternalCliInstallStatus={onGetExternalCliInstallStatus}
      onExternalCliInstallStatusChange={onExternalCliInstallStatusChange}
      externalCliPendingChoices={externalCliPendingChoices}
      onExternalCliPendingChoicesChange={onExternalCliPendingChoicesChange}
      externalCliDetectResults={externalCliDetectResults}
      onExternalCliDetectResultsChange={onExternalCliDetectResultsChange}
      onRecommendationEnabledChange={onRecommendationEnabledChange}
    >
      <SettingsPageLayout
        definition={definition}
        initialModuleId={initialModuleId}
        hiddenSections={hiddenSections}
        sidebar={sidebar}
      />
    </SettingsServicesProvider>
  );
}
