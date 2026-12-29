import { useCallback, useEffect, useId, type ReactNode } from 'react';
import { useFullscreenPanel } from '../../hooks';
import { resolvePreviewableArtifact } from '../ArtifactsPanel/artifactPreviewRegistry';
import { ArtifactExpandedPanel, useSessionArtifactsCount } from '../ArtifactsPanel';
import { ExpandedPanelTabs, useExpandedPanelTabs, type PanelTabAddAction, type PanelTabItem } from './ExpandedPanelTabs';
import { OrgInfoPanel } from './OrgInfoPanel';
import { useTeamOrganizationUiEnabled } from '../../features/teamOrganization/featureConfig';
import { useSessionStore, useChatStore } from '../../stores';
import { useTranslation } from 'react-i18next';
import { Building2 } from 'lucide-react';

export interface ExpandedPanelContribution extends PanelTabItem {
  content: ReactNode;
}

export interface ExpandedPanelProps {
  activeTab: string;
  onTabChange: (tab: string) => void;
  onTabClose?: (tab: string) => void;
  onCollapse: () => void;
  shouldFullscreen?: boolean;
  reviewPanel?: ReactNode;
  selectedArtifactId?: string;
  onArtifactSelect?: (artifactId: string) => void;
  middleTab: { key: string; label: string; icon: ReactNode };
  showMiddleTab: boolean;
  showBrowserTab?: boolean;
  resolveActiveTab: (activeTab: string, reviewPanel?: ReactNode) => string;
  renderMiddleTabContent: () => ReactNode;
  renderPlanningContent: () => ReactNode;
  renderBrowserContent?: () => ReactNode;
  additionalTab?: PanelTabItem & { content: ReactNode; actions?: ReactNode };
  additionalPanels?: ExpandedPanelContribution[];
  addTab?: PanelTabAddAction;
  testIdPrefix?: string;
}

export function ExpandedPanel({
  activeTab,
  onTabChange,
  onTabClose,
  onCollapse,
  shouldFullscreen,
  reviewPanel,
  selectedArtifactId,
  onArtifactSelect,
  middleTab,
  showMiddleTab,
  showBrowserTab,
  resolveActiveTab,
  renderMiddleTabContent,
  renderPlanningContent,
  renderBrowserContent,
  additionalTab,
  additionalPanels = [],
  addTab,
  testIdPrefix = 'tool-panel',
}: ExpandedPanelProps) {
  const { t } = useTranslation();
  const organizationUiEnabled = useTeamOrganizationUiEnabled();
  const activeSessionId = useChatStore((state) => state.activeSessionId);
  const mode = useSessionStore((state) => state.runtimes[activeSessionId ?? '']?.mode);
  const showOrganization = organizationUiEnabled && mode === 'team';
  const tabPanelId = useId();
  const previewAsset = resolvePreviewableArtifact(activeSessionId, selectedArtifactId);
  const showArtifacts = useSessionArtifactsCount() > 0 || !!previewAsset;
  const {
    ref: fullscreenRef,
    isFullscreen,
    toggle: toggleFullscreen,
    enter: enterFullscreen,
    exit: exitFullscreen,
  } = useFullscreenPanel<HTMLDivElement>();

  useEffect(() => {
    if (shouldFullscreen) {
      enterFullscreen();
    } else {
      exitFullscreen();
    }
  }, [shouldFullscreen, enterFullscreen, exitFullscreen]);

  const handleToggleFullscreen = useCallback(() => {
    if (shouldFullscreen) {
      onCollapse();
    } else {
      toggleFullscreen();
    }
  }, [shouldFullscreen, onCollapse, toggleFullscreen]);

  const selectedPanel = additionalPanels.find((panel) => panel.key === activeTab);
  let resolvedTab = activeTab;
  if (!selectedPanel && additionalTab?.key !== activeTab) {
    if (activeTab === 'artifacts') resolvedTab = showArtifacts ? activeTab : 'planning';
    else if (activeTab === 'organization') resolvedTab = showOrganization ? activeTab : 'planning';
    else resolvedTab = resolveActiveTab(activeTab, reviewPanel);
  }

  const tabs = useExpandedPanelTabs({ middleTab, showMiddleTab, showArtifacts, reviewPanel, showBrowserTab });
  if (additionalTab) tabs.push(additionalTab);
  if (showOrganization) tabs.push({
    key: 'organization',
    label: t('team.org.tab'),
    icon: <Building2 size={16} aria-hidden="true" />,
  });
  tabs.push(...additionalPanels);

  return (
    <div
      ref={fullscreenRef}
      data-testid={`${testIdPrefix}-expanded-body`}
      className="flex h-full flex-col overflow-hidden bg-card"
    >
      <ExpandedPanelTabs
        actions={!selectedPanel && resolvedTab === additionalTab?.key ? additionalTab.actions : undefined}
        tabs={tabs}
        activeTab={resolvedTab}
        onTabChange={onTabChange}
        onTabClose={onTabClose}
        onCollapse={onCollapse}
        onToggleFullscreen={handleToggleFullscreen}
        isFullscreen={isFullscreen}
        addTab={addTab}
        testIdPrefix={testIdPrefix}
        idPrefix={tabPanelId}
      />

      <div
        data-testid={`${testIdPrefix}-expanded-content`}
        id={`${tabPanelId}-panel`}
        className="flex min-h-0 flex-1 overflow-hidden"
        role="tabpanel"
        aria-labelledby={`${tabPanelId}-${encodeURIComponent(resolvedTab)}`}
      >
        {additionalTab?.key === resolvedTab ? additionalTab.content : selectedPanel ? selectedPanel.content : resolvedTab === 'organization' && showOrganization ? <OrgInfoPanel /> : resolvedTab === middleTab.key ? (
          renderMiddleTabContent()
        ) : resolvedTab === 'artifacts' ? (
          <ArtifactExpandedPanel
            selectedArtifactId={selectedArtifactId}
            previewAsset={previewAsset}
            onSelectArtifact={onArtifactSelect ?? (() => {})}
          />
        ) : resolvedTab === 'review' && reviewPanel ? (
          <div
            data-testid={`${testIdPrefix}-review-pane`}
            data-variant="review"
            className="flex min-w-0 flex-1 overflow-hidden"
          >
            {reviewPanel}
          </div>
        ) : resolvedTab === 'browser' && renderBrowserContent ? (
          renderBrowserContent()
        ) : (
          renderPlanningContent()
        )}
      </div>
    </div>
  );
}
