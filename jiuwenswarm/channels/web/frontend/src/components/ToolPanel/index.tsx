/**
 * ToolPanel 组件
 *
 * 工具面板，显示 Todo 列表和状态信息
 */

import { freezeTeamExecutionPresentation } from '../../features/teamRuntimeInterruption';
import { MemberExecutionStatus } from '../teamArea/MemberExecutionStatus';
import { shouldPresentTeamMemberIdle } from '../../features/teamConnectionPresentation';
import { useOrganizationConversationKey } from '../../features/teamOrganization/conversation';
import { useTranslation } from 'react-i18next';
import { conversationKey, useChatStore, useSessionStore, useTodoStore } from '../../stores';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Building2, Info } from 'lucide-react';
import { useTeamOrganizationUiEnabled } from '../../features/teamOrganization/featureConfig';
import { OrganizationTeamsList } from '../teamArea/OrganizationTeamsList';
import { useSessionArtifacts, useSessionArtifactsCount } from '../ArtifactsPanel';
import { useTaskPlanningMetrics } from '../teamArea';
import { ExpandedPanel } from '../teamArea/ExpandedPanel';
import { isEnterprise, supportsWebUIExtensions } from '../../edition';
import { loadTeamHistoryPanelState } from '../../features/teamHistoryPanelRestore';
import { restoreOrganizationGroupHistory } from '../../features/teamOrganization/groupHistory';
import { mergeTaskTimeline } from '../teamArea/groupChatTimeline';
import { mergeEnterpriseTeamTasks } from '../../stores/teamSliceApply';
import { TaskPlanningPanel } from '../teamArea/TaskPlanningPanel';
import { TeamMembersPanel } from '../teamArea/TeamMembersPanel';
import { TEAM_PANEL_MIN_WIDTH_PX } from '../teamArea/teamPanelLayout';
import { CompactTaskList } from '../teamArea/CompactTaskList';
import { RunGroupHeader } from '../teamArea/RunGroupHeader';
import { groupByWorkflowRun } from '../teamArea/runGrouping';
import { FileIcon } from '../FileIcon';
import { CollapsibleSection } from './CollapsibleSection';
import { BackgroundTasksPanel } from './BackgroundTasksPanel';
import { useBackgroundTaskStore } from '../../stores/backgroundTaskStore';
import { mergeById, mergeRestoredTeamRoster } from '../../features/teamRosterRestore';
import { mergeRestoredExecutionEvents } from '../../features/teamMemberExecutionMerge';
import { NEW_CONVERSATION_ID } from '../../multi-session/state/newConversationLifecycle';
import { subagentAvatarState } from '../../features/subagent/subagentStatusPresentation';
import { TeamMemberAvatar } from '../TeamMemberAvatar';
import { isTeamPanelTeammate } from '../../features/teamLeaderIdentity';
import { getMemberAvatarIdentity, getMemberAvatarKey, getMemberPlainName, type TabType, type TeamDetailTab } from '../teamArea/shared';
import { useWebUIPluginPanelTabs } from '../../features/webui';
import type { useWebUIPanels } from '../../features/webui';

import type { TeamTask, TeamTaskStatus } from '../../stores/sessionStore';
import type { ProjectInfo, TodoItem, TodoStatus } from '../../types';
import teamIcon from '../../assets/team.svg';
import RecentTasksIcon from '../../assets/work-mode/progress-tasks.svg?react';
import artifactsIcon from '../../assets/artifacts.svg';
import emptyArtifactsIcon from '../../assets/empty-artifacts.svg';
import emptyMembersIcon from '../../assets/empty-members.svg';
import emptyPlanningIcon from '../../assets/empty-planning.svg';
import emptyReferencesIcon from '../../assets/empty-references.svg';
import skillIcon from '../../assets/sidebar/skill.svg';
import { CodeEnvironmentPanel } from '../../features/code-mode/CodeEnvironmentPanel';
import { CodeReviewPanel } from '../../features/code-mode/CodeReviewPanel';
import type { CodeReviewTarget } from '../../features/code-mode/types';
import { useCodeGitDiffWatch } from '../../features/code-mode/useCodeGitDiffWatch';
import { type SingleAgentToolTab } from '../../features/singleAgentPanelState';
import { useBrowserAgentActivity } from '../../features/browserAgentActivity';
import { resolveSubagentDisplayName } from '../../features/subagent/subagentNormalizer';
import { useDesktopBrowserHeadless } from '../../features/desktopBrowserDisplay';
import { closeDesktopBrowserTab, openFileInDesktopBrowser, useDesktopBrowserTabFlags } from '../../features/desktopBrowserFile';
import { SubagentExpandedPanel } from '../subagent/SubagentExpandedPanel';
import { useSubagentStore, selectSubagents } from '../../stores/subagentStore';
import { useMinWidth } from '../../hooks/useResponsive';
import { DesktopBrowserPane } from '../DesktopBrowserPane';
import { AppMarketPreviewReload, AppMarketSessionPreview } from '../AppMarketPanel/AppMarketSessionPreview';
import './ToolPanel.css';
import { SessionAssetList } from '../../features/sessionAssets/SessionAssetList';
import { selectSessionAssets, useSessionAssetsStore } from '../../features/sessionAssets/sessionAssets';
import { applicationTasksToTeamTasks, EMPTY_APPLICATION_TASKS, useApplicationTaskStore } from '../../applicationPlugins/taskProgressStore';

/** 规划/性能模式下把 TodoItem 降级映射为 TeamTask，复用 TaskPlanningPanel 紧凑态样式 */
function todoItemToTeamTask(todo: TodoItem): TeamTask {
  const statusMap: Record<TodoStatus, TeamTaskStatus> = {
    pending: 'pending',
    in_progress: 'in_progress',
    completed: 'completed',
    cancelled: 'cancelled',
  };
  const ts = todo.updatedAt ? Date.parse(todo.updatedAt) : NaN;
  return {
    task_id: todo.id,
    title: todo.content || todo.activeForm || todo.id,
    content: todo.description?.trim() || undefined,
    status: statusMap[todo.status] ?? 'pending',
    assignee: todo.claimedBy,
    timestamp: Number.isFinite(ts) ? ts : undefined,
  };
}

interface ToolPanelProps {
  webUIPanels: ReturnType<typeof useWebUIPanels>;
  sessionId?: string;
  project?: ProjectInfo | null;
  consumeNewSessionPromotion?: (sessionId: string) => boolean;
  teamAreaExpanded: boolean;
  teamAreaActiveTab: TabType;
  teamAreaActiveDetailTab: TeamDetailTab;
  teamAreaSelectedMemberId?: string;
  codeReviewTarget?: CodeReviewTarget | null;
  teamAreaSelectedArtifactId?: string;
  singleAgentPanelExpanded: boolean;
  singleAgentPanelActiveTab: SingleAgentToolTab;
  singleAgentPanelSelectedArtifactId?: string;
  singleAgentPanelSelectedSubagentId?: string | null;
  setTeamAreaExpanded: (expanded: boolean) => void;
  setTeamAreaActiveTab: (tab: TabType) => void;
  setTeamAreaActiveDetailTab: (detailTab: TeamDetailTab) => void;
  setTeamAreaSelectedMemberId: (memberId: string) => void;
  setCodeReviewTarget?: (target: CodeReviewTarget | null) => void;
  setTeamAreaSelectedArtifactId: (artifactId: string) => void;
  setSingleAgentPanelExpanded: (expanded: boolean) => void;
  setSingleAgentPanelActiveTab: (tab: SingleAgentToolTab) => void;
  setSingleAgentPanelSelectedArtifactId: (artifactId: string) => void;
  setSingleAgentPanelSelectedSubagentId: (subagentId: string | null) => void;
  shouldFullscreen?: boolean;
  onCloseFloating?: () => void;
  /** 成员对话模式的输入栏：以 user 身份给该成员发消息（相当于在团队里 @ 该成员）。 */
  onSendTeamMemberMessage?: (memberId: string, text: string) => Promise<boolean>;
}

export function ToolPanel({
  webUIPanels,
  sessionId,
  project = null,
  consumeNewSessionPromotion,
  teamAreaExpanded,
  teamAreaActiveTab,
  teamAreaActiveDetailTab,
  teamAreaSelectedMemberId,
  codeReviewTarget = null,
  teamAreaSelectedArtifactId,
  singleAgentPanelExpanded,
  singleAgentPanelActiveTab,
  singleAgentPanelSelectedArtifactId,
  singleAgentPanelSelectedSubagentId,
  setTeamAreaExpanded,
  setTeamAreaActiveTab,
  setTeamAreaActiveDetailTab,
  setTeamAreaSelectedMemberId,
  setCodeReviewTarget,
  setTeamAreaSelectedArtifactId,
  setSingleAgentPanelExpanded,
  setSingleAgentPanelActiveTab,
  setSingleAgentPanelSelectedArtifactId,
  setSingleAgentPanelSelectedSubagentId,
  shouldFullscreen = false,
  onCloseFloating,
  onSendTeamMemberMessage,
}: ToolPanelProps) {
  const { t, i18n } = useTranslation();
  const organizationUiEnabled = useTeamOrganizationUiEnabled();
  const isConnected = useSessionStore((state) => state.isConnected);
  const activeSessionId = useChatStore(s => s.activeSessionId);
  const conversationId = useOrganizationConversationKey(activeSessionId);
  const mode = useSessionStore(s => s.runtimes[activeSessionId ?? '']?.mode ?? 'agent');
  const resolvedSessionId = sessionId ?? activeSessionId ?? '';
  const hasTaskRuntime = useBackgroundTaskStore(s => s.session_id === resolvedSessionId && !!s.agent_id);
  const showBackgroundTasks = mode === 'agent' && hasTaskRuntime;
  const appMarketPreview = useSessionStore(s => s.runtimes[resolvedSessionId]?.appMarketPreview);
  const teamMembers = useSessionStore(s => s.runtimes[conversationId]?.teamMembers ?? []);
  const teamConnectionPresentation = useSessionStore((s) =>
    s.runtimes[activeSessionId ?? '']?.mode === 'team'
      ? (s.runtimes[conversationId]?.teamConnectionPresentation ?? null)
      : null,
  );
  const teamHistoryMessages = useSessionStore(s => s.runtimes[conversationId]?.teamHistoryMessages ?? []);
  const setTeamMembers = useSessionStore(s => s.setTeamMembers);
  const setTeamTaskEvents = useSessionStore(s => s.setTeamTaskEvents);
  const setTeamTaskTimeline = useSessionStore(s => s.setTeamTaskTimeline);
  const setTeamTasks = useSessionStore(s => s.setTeamTasks);
  const setTeamMemberExecutionEvents = useSessionStore(s => s.setTeamMemberExecutionEvents);
  const setTeamHistoryMessages = useSessionStore(s => s.setTeamHistoryMessages);
  const setTeamHumanShareCommands = useSessionStore(s => s.setTeamHumanShareCommands);
  const isProcessing = useChatStore(s => s.runtimes[conversationId]?.isProcessing ?? false);
  const [planningExpanded, setPlanningExpanded] = useState(false);
  const [teamPlanningExpanded, setTeamPlanningExpanded] = useState(false);
  const [teamMembersExpanded, setTeamMembersExpanded] = useState(false);
  const [artifactsExpanded, setArtifactsExpanded] = useState(false);
  const { teamTasks } = useTaskPlanningMetrics();
  const artifactsCount = useSessionArtifactsCount();
  const sessionAssetCount = useSessionAssetsStore(selectSessionAssets(activeSessionId)).length;
  const subagentCount = useSubagentStore(state => Object.keys(state.runtimes[resolvedSessionId]?.subagentsById ?? {}).length);
  const subagentRuntime = useSubagentStore(state => state.runtimes[resolvedSessionId]);
  const subagentList = selectSubagents(subagentRuntime);
  const subagentTasks = useMemo(
    () =>
      subagentList.map(subagent => ({
        task_id: subagent.subagent_id,
        title: resolveSubagentDisplayName(subagent, i18n.language),
        content: subagent.role || subagent.task_description || undefined,
        status: (subagent.status === 'running' ? 'in_progress' : 'completed') as TeamTaskStatus,
        assignee: subagent.subagent_id,
        timestamp: subagent.updated_at,
      })),
    [subagentList, i18n.language],
  );
  const [subagentsExpanded, setSubagentsExpanded] = useState(false);
  const sessionArtifacts = useSessionArtifacts();
  const artifactTasks = useMemo(
    () =>
      sessionArtifacts.map(artifact => ({
        task_id: artifact.id,
        title: artifact.name,
        status: 'completed' as const,
        timestamp: artifact.timestamp,
      })),
    [sessionArtifacts],
  );
  const messages = useChatStore(s => s.runtimes[activeSessionId ?? '']?.messages ?? []);
  const toolExecutions = useChatStore(s => s.runtimes[activeSessionId ?? '']?.toolExecutions ?? new Map());
  const skillTasks = useMemo(() => {
    const seen = new Set<string>();
    for (const msg of messages) {
      if (msg.skills && msg.skills.length > 0) {
        for (const skill of msg.skills) {
          const trimmed = skill.trim();
          if (trimmed && !seen.has(trimmed)) {
            seen.add(trimmed);
          }
        }
      }
    }
    for (const execution of toolExecutions.values()) {
      const name = execution.toolCall.name
        .trim()
        .toLowerCase()
        .replace(/[\s-]+/g, '_');
      if (name !== 'skill_tool' && !name.endsWith('.skill_tool') && !name.endsWith('/skill_tool') && !name.endsWith(':skill_tool')) {
        continue;
      }
      const args = execution.toolCall.arguments;
      if (args) {
        const skillName = (args.skill_name ?? args.skillName) as unknown;
        if (typeof skillName === 'string') {
          const trimmed = skillName.trim();
          if (trimmed) seen.add(trimmed);
        }
      }
    }
    return Array.from(seen).map(name => ({
      task_id: `skill-${name}`,
      title: name,
      status: 'completed' as const,
    }));
  }, [messages, toolExecutions]);
  const teamLeaderMemberIds = useSessionStore(s => s.runtimes[conversationId]?.teamLeaderMemberIds ?? []);
  const memberTasks = useMemo(
    () =>
      teamMembers
        .filter(member => isTeamPanelTeammate(member, teamLeaderMemberIds))
        .map(member => ({
          task_id: member.member_id,
          title: `@${member.member_id} ${getMemberPlainName(member)}`,
          status: 'completed' as const,
          assignee: member.member_id,
          workflow_run_id: member.workflow_run_id,
        })),
    [teamMembers, teamLeaderMemberIds],
  );
  // 镜像的 swarmflow worker 按 run 分组展示；真实队友（无 workflow_run_id）平铺。
  const teamWorkflowRuns = useSessionStore((s) => s.runtimes[conversationId ?? '']?.workflowRuns ?? []);
  const memberRunGroups = useMemo(
    () => groupByWorkflowRun(memberTasks, teamWorkflowRuns),
    [memberTasks, teamWorkflowRuns],
  );
  // 成员行头像：镜像 worker 按 agent.name 哈希（与树视图同源），真实队友按 member_id。
  const memberRowAvatar = (task: TeamTask) => {
    const member = teamMembers.find((item) => item.member_id === task.assignee);
    return (
      <TeamMemberAvatar
        memberId={member?.member_id ?? task.assignee ?? undefined}
        member={member ? getMemberAvatarKey(member) : task.assignee ?? ''}
        identity={member ? getMemberAvatarIdentity(member) : undefined}
        alt={task.title ?? ''}
        className="h-4 w-4 rounded-full shrink-0"
        imageClassName="rounded-full"
      />
    );
  };
  const memberRowStatus = (task: TeamTask) => {
    const member = teamMembers.find(item => item.member_id === task.assignee);
    return member ? <MemberExecutionStatus member={member}
      showIdleStatus={shouldPresentTeamMemberIdle(member.member_id, member.status, teamConnectionPresentation)} /> : null;
  };
  // 规划/性能模式下复用 TaskPlanningPanel 紧凑态：把 TodoItem 降级为 TeamTask
  const todos = useTodoStore(s => s.runtimes[activeSessionId ?? '']?.todos ?? []);
  const codeProject = project?.work_mode === 'code' && !project.is_default ? project : null;
  const canReviewCode = Boolean(codeProject && sessionId && sessionId !== 'new');
  const codeGitDiffWatch = useCodeGitDiffWatch({
    projectId: canReviewCode && codeProject ? codeProject.project_id : null,
    sessionId: canReviewCode && sessionId ? sessionId : null,
    enabled: canReviewCode,
  });
  const codeReviewPanel =
    canReviewCode && codeProject && sessionId ? (
      <CodeReviewPanel
        project={codeProject}
        sessionId={sessionId}
        target={codeReviewTarget}
        diffWatch={codeGitDiffWatch}
        isProcessing={isProcessing}
      />
    ) : undefined;
  const todoTeamTasks = useMemo(() => todos.map(todoItemToTeamTask), [todos]);
  const applicationTasks = useApplicationTaskStore((s) => s.sessions[activeSessionId ?? ''] ?? EMPTY_APPLICATION_TASKS);
  const applicationPlanningTasks = useMemo(
    () => applicationTasksToTeamTasks(applicationTasks, {
      queued: t('chat.applicationTasks.queued'),
      running: t('chat.applicationTasks.running'),
      completed: t('chat.applicationTasks.completed'),
      failed: t('chat.applicationTasks.failed'),
      unknown: t('chat.applicationTasks.unknown'),
      cancelling: t('chat.applicationTasks.cancelling'),
      cancelled: t('chat.applicationTasks.cancelled'),
    }),
    [applicationTasks, t],
  );
  const planningTasks = useMemo(
    () => [...applicationPlanningTasks, ...todoTeamTasks],
    [applicationPlanningTasks, todoTeamTasks],
  );
  const teamPlanningTasks = useMemo(
    () => [...applicationPlanningTasks, ...teamTasks],
    [applicationPlanningTasks, teamTasks],
  );
  const teamCompletedTasks = useMemo(
    () => teamTasks.filter((task) => task.status === 'completed').length,
    [teamTasks],
  );
  const todoCompletedTasks = planningTasks.filter((task) => task.status === 'completed').length;
  const hydratedTeamHistorySessionRef = useRef<string | null>(null);
  const loadingTeamHistorySessionRef = useRef<string | null>(null);
  const floatingPanelRef = useRef<HTMLDivElement>(null);

  const isUltraWide = useMinWidth('ultraWide');
  const isElectron = Boolean(window.jiuwenDesktop?.isElectron);
  const hasBrowserAgentActivity = useBrowserAgentActivity(resolvedSessionId);
  const desktopBrowserTabFlags = useDesktopBrowserTabFlags(resolvedSessionId);
  const browserHeadless = useDesktopBrowserHeadless();
  const showBrowserTab =
    isElectron &&
    !browserHeadless &&
    !desktopBrowserTabFlags.closed &&
    (hasBrowserAgentActivity || desktopBrowserTabFlags.requested);
  useEffect(() => {
    if (!onCloseFloating || isUltraWide) return;
    const handler = (e: MouseEvent) => {
      const target = e.target;
      if (target instanceof Element && target.closest('[data-team-area-toggle]')) return;
      const el = floatingPanelRef.current;
      if (!el) return;
      if (el.contains(e.target as Node)) return;
      onCloseFloating();
    };
    const timer = window.setTimeout(() => {
      document.addEventListener('mousedown', handler);
    }, 0);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('mousedown', handler);
    };
  }, [onCloseFloating, isUltraWide]);

  useEffect(() => {
    if (mode !== 'team' || !isConnected || !sessionId || sessionId === NEW_CONVERSATION_ID) {
      if (sessionId) setTeamHistoryMessages(sessionId, []);
      hydratedTeamHistorySessionRef.current = null;
      loadingTeamHistorySessionRef.current = null;
      return;
    }
    if (consumeNewSessionPromotion?.(sessionId)) {
      setTeamHistoryMessages(sessionId, []);
      hydratedTeamHistorySessionRef.current = sessionId;
      loadingTeamHistorySessionRef.current = null;
      return;
    }
    if (hydratedTeamHistorySessionRef.current === sessionId) {
      return;
    }
    if (loadingTeamHistorySessionRef.current === sessionId) {
      return;
    }

    const controller = new AbortController();
    hydratedTeamHistorySessionRef.current = null;
    loadingTeamHistorySessionRef.current = sessionId;
    setTeamHistoryMessages(sessionId, []);
    const initialRoster = useSessionStore.getState().runtimes[sessionId];
    void loadTeamHistoryPanelState(sessionId, controller.signal)
      .then(historyState => {
        if (controller.signal.aborted) return;
        loadingTeamHistorySessionRef.current = null;
        hydratedTeamHistorySessionRef.current = sessionId;
        restoreOrganizationGroupHistory(sessionId, historyState);
        const current = useSessionStore.getState().runtimes[sessionId];
        const { members: mergedMembers, departedMembers } = mergeRestoredTeamRoster(historyState, initialRoster, current);
        setTeamMembers(sessionId, mergedMembers);
        useSessionStore.getState().setTeamDepartedMembers(sessionId, departedMembers);

        const mergedTaskEvents = mergeById(historyState.taskEvents, current?.teamTaskEvents ?? [], event => event.task_id);
        // Always apply — an empty restored list must clear stale events too.
        setTeamTaskEvents(sessionId, mergedTaskEvents);
        // 时间线：历史为底，叠加恢复期间已到的实时事件（去重见 mergeTaskTimeline）。
        setTeamTaskTimeline(sessionId, mergeTaskTimeline(historyState.taskTimeline, current?.teamTaskTimeline ?? []));

        // History/snapshot is the authoritative board after restore. Never import
        // live-only task_ids (LLM `id` orphans left in the waiting column from
        // a prior optimistic upsert). Always setTeamTasks — including [] — so
        // an empty restore actually clears those orphans instead of leaving
        // the previous store contents untouched.
        if (isEnterprise()) {
          const liveTasks = current?.teamTasks ?? [];
          const noMembers = mergedMembers.length === 0;
          if (historyState.tasks.length === 0) {
            if (noMembers) {
              setTeamTasks(sessionId, []);
            }
          } else {
            setTeamTasks(sessionId, mergeEnterpriseTeamTasks(liveTasks, historyState.tasks));
          }
        } else {
          const restoredTaskIds = new Set(historyState.tasks.map(task => task.task_id));
          const liveTasksForMerge = (current?.teamTasks ?? []).filter(task => restoredTaskIds.has(task.task_id));
          const mergedTasks = mergeById(historyState.tasks, liveTasksForMerge, task => task.task_id);
          setTeamTasks(sessionId, mergedTasks);
        }
        // History may restore in_progress without progress_frozen; re-apply
        // session pause freeze after the board is rebuilt (enterprise HTTP refresh).
        // develop 无 mergeTeamTaskProgressBaseline，只接 freeze。
        if (useChatStore.getState().getRuntime(sessionId)?.isPaused) {
          useSessionStore.getState().freezeRunningTeamTasks(sessionId);
        }


        // 同一次调用在实时、重放、历史三条路径下的 id 不同；调用/结果按 (member, kind,
        // tool_call_id) 合并且历史时间优先，重放来的重复 final 丢弃（见 teamMemberExecutionMerge）。
        const mergedExecutionEvents = mergeRestoredExecutionEvents(historyState.executionEvents, current?.teamMemberExecutionEvents ?? []);
        setTeamMemberExecutionEvents(sessionId, mergedExecutionEvents);
        for (const [teamId, events] of Object.entries(historyState.organizationExecutionEvents ?? {})) {
          const key = conversationKey(sessionId, teamId);
          const store = useSessionStore.getState();
          store.ensureRuntime(key);
          const live = useSessionStore.getState().runtimes[key]?.teamMemberExecutionEvents ?? [];
          setTeamMemberExecutionEvents(key, mergeRestoredExecutionEvents(events, live));
        }

        const mergedHumanShareCommands = mergeById(
          historyState.humanShareCommands,
          current?.teamHumanShareCommands ?? [],
          command => `${command.sessionId}:${command.memberName}`,
        );
        if (mergedHumanShareCommands.length > 0) {
          setTeamHumanShareCommands(sessionId, mergedHumanShareCommands);
        }

        setTeamHistoryMessages(sessionId, historyState.messages);
        if (historyState.runtimeAvailable === false) {
          freezeTeamExecutionPresentation(sessionId, 'runtime_unavailable');
        }
      })
      .catch(error => {
        if (controller.signal.aborted) return;
        if (loadingTeamHistorySessionRef.current === sessionId) loadingTeamHistorySessionRef.current = null;
        if (error instanceof DOMException && error.name === 'AbortError') {
          return;
        }
        console.warn('[team.history.panel] restore failed:', error);
      });

    return () => {
      controller.abort();
      if (loadingTeamHistorySessionRef.current === sessionId) loadingTeamHistorySessionRef.current = null;
    };
  }, [
    isConnected,
    consumeNewSessionPromotion,
    mode,
    sessionId,
    setTeamHistoryMessages,
    setTeamHumanShareCommands,
    setTeamMemberExecutionEvents,
    setTeamMembers,
    setTeamTaskEvents,
    setTeamTaskTimeline,
    setTeamTasks,
  ]);

  const panelExpanded = mode === 'team' ? teamAreaExpanded : singleAgentPanelExpanded;
  const nativePanelTab = mode === 'team' ? teamAreaActiveTab : singleAgentPanelActiveTab;
  const pluginTabsEnabled = supportsWebUIExtensions() && mode !== 'auto_harness';
  // Discovery mounts the slot and keeps every contribution available; the plus button creates a
  // blank plugin tab whose picker converts that tab into the chosen plugin tab.
  const pluginTabs = useWebUIPluginPanelTabs({
    slotId: 'conversation.panel.right',
    sessionId: resolvedSessionId && resolvedSessionId !== 'new' ? resolvedSessionId : null,
    panels: webUIPanels.panels,
    hiddenPanels: webUIPanels.hiddenPanels,
    renderPanel: webUIPanels.renderPanel,
    openRequest: webUIPanels.openRequest,
    consumeOpenRequest: webUIPanels.consumeOpenRequest,
    enabled: pluginTabsEnabled,
    expanded: panelExpanded,
  });

  const handleTabClose = (tab: string) => {
    if (tab === 'browser') {
      closeDesktopBrowserTab();
      return;
    }
    if (tab === 'app') {
      useSessionStore.getState().setAppMarketPreview(resolvedSessionId, undefined);
      return;
    }
    pluginTabs.closeTab(tab);
  };

  const handlePanelTabChange = (key: string) => {
    if (pluginTabs.selectTab(key)) return;
    pluginTabs.selectNativeTab();
    if (mode === 'team') {
      setTeamAreaActiveTab(key as TabType);
      if (key === 'team') setTeamAreaSelectedMemberId('');
    } else {
      setSingleAgentPanelActiveTab(key as SingleAgentToolTab);
    }
  };

  if (panelExpanded && mode !== 'auto_harness') {
    const isTeam = mode === 'team';
    const testId = isTeam ? 'tool-panel-expanded-team' : 'tool-panel-expanded-single-agent';

    return (
      <div
        data-testid={testId}
        className="tool-panel-expanded h-full overflow-hidden flex flex-1 flex-col min-w-[320px]"
        style={isTeam ? { minWidth: TEAM_PANEL_MIN_WIDTH_PX } : undefined}
      >
        <div className="tool-panel-expanded-content h-full flex flex-col overflow-hidden">
          <ExpandedPanel
            activeTab={pluginTabs.activeTabKey ?? nativePanelTab}
            onTabChange={handlePanelTabChange}
            additionalPanels={pluginTabs.tabs}
            addTab={pluginTabsEnabled ? {
              label: t('toolPanel.plugins.add'),
              onOpen: pluginTabs.openDraft,
            } : undefined}
            onTabClose={handleTabClose}
            onCollapse={
              isTeam
                ? () => {
                    setTeamAreaExpanded(false);
                    setTeamAreaSelectedMemberId('');
                  }
                : () => {
                    setSingleAgentPanelExpanded(false);
                  }
            }
            shouldFullscreen={shouldFullscreen}
            reviewPanel={codeReviewPanel}
            selectedArtifactId={isTeam ? teamAreaSelectedArtifactId : singleAgentPanelSelectedArtifactId}
            onArtifactSelect={isTeam ? setTeamAreaSelectedArtifactId : setSingleAgentPanelSelectedArtifactId}
            middleTab={
              isTeam
                ? {
                    key: 'team',
                    label: t('team.membersTab'),
                    icon: <img src={teamIcon} width={16} height={16} aria-hidden="true" />,
                  }
                : {
                    key: 'subagents',
                    label: t('subagent.title'),
                    icon: <img src={teamIcon} width={16} height={16} aria-hidden="true" />,
                  }
            }
            showMiddleTab={isTeam ? true : subagentCount > 0}
            showBrowserTab={showBrowserTab}
            additionalTab={appMarketPreview ? {
              key: 'app', label: appMarketPreview.name, closable: true, closeLabel: t('appMarket.hidePane'),
              actions: <AppMarketPreviewReload preview={appMarketPreview} />,
              content: <AppMarketSessionPreview key={`${resolvedSessionId}:${appMarketPreview.instanceId}`}
                sessionId={resolvedSessionId} preview={appMarketPreview} />,
            } : undefined}
            resolveActiveTab={(tab, review) => {
              if (tab === 'browser') return showBrowserTab ? 'browser' : 'planning';
              if (isTeam) return tab === 'review' && !review ? 'planning' : tab;
              if (tab === 'subagents' && subagentCount > 0) return 'subagents';
              if (tab === 'review' && review) return 'review';
              return 'planning';
            }}
            renderMiddleTabContent={() =>
              isTeam ? (
                <TeamMembersPanel
                  variant="expanded"
                  members={teamMembers}
                  tasks={teamTasks}
                  connectionPresentation={teamConnectionPresentation}
                  selectedMemberId={teamAreaSelectedMemberId ?? ''}
                  selectedMember={teamMembers.find(m => m.member_id === teamAreaSelectedMemberId) ?? null}
                  activeDetailTab={teamAreaActiveDetailTab}
                  historyMessages={teamHistoryMessages}
                  onSelectMember={setTeamAreaSelectedMemberId}
                  onDetailTabChange={setTeamAreaActiveDetailTab}
                  onSendMemberMessage={onSendTeamMemberMessage}
                />
              ) : (
                <SubagentExpandedPanel
                  sessionId={resolvedSessionId}
                  selectedSubagentId={singleAgentPanelSelectedSubagentId ?? null}
                  onSelectSubagent={setSingleAgentPanelSelectedSubagentId}
                />
              )
            }
            renderPlanningContent={() =>
              isTeam ? (
                <TaskPlanningPanel
                  variant="expanded"
                  tasks={teamPlanningTasks}
                  metricTasks={teamTasks}
                  members={teamMembers}
                  totalTasks={teamTasks.length}
                  completedTasks={teamCompletedTasks}
                  statusIconAtEnd
                />
              ) : (
                <div className="flex min-w-0 flex-1 flex-col">
                  <TaskPlanningPanel
                    variant="expanded"
                    tasks={planningTasks}
                    members={teamMembers}
                    totalTasks={planningTasks.length}
                    completedTasks={todoCompletedTasks}
                    hideAssignee
                    emptyIllustration={emptyPlanningIcon}
                  />
                  {showBackgroundTasks && (
                    <div className="max-h-[50%] overflow-y-auto border-t border-border px-6">
                      <BackgroundTasksPanel key={resolvedSessionId} />
                    </div>
                  )}
                </div>
              )
            }
            renderBrowserContent={() => <DesktopBrowserPane sessionId={resolvedSessionId} />}
          />
        </div>
      </div>
    );
  }

  // 收起模式 - 悬浮面板
  const isTeam = mode === 'team';
  const planningProps = isTeam
    ? {
        tasks: teamPlanningTasks,
        metricTasks: teamTasks,
        totalTasks: teamTasks.length,
        completedTasks: teamCompletedTasks,
        expanded: teamPlanningExpanded,
      }
    : {
        tasks: planningTasks,
        totalTasks: planningTasks.length,
        completedTasks: todoCompletedTasks,
        expanded: planningExpanded,
      };
  const expandTo = (tab: TabType | SingleAgentToolTab, teamMemberId?: string) => {
    pluginTabs.selectNativeTab();
    if (isTeam) {
      setTeamAreaActiveTab(tab as TabType);
      if (tab === 'team') {
        setTeamAreaSelectedMemberId(teamMemberId ?? '');
      }
      setTeamAreaExpanded(true);
    } else {
      setSingleAgentPanelActiveTab(tab as SingleAgentToolTab);
      setSingleAgentPanelExpanded(true);
    }
  };

  const collapsedSections = [
    {
      key: 'planning',
      testId: isTeam ? 'tool-panel-team-pane' : 'tool-panel-planning-pane',
      render: () => (
        <CollapsibleSection
          title={t('chat.recentTasks')}
          icon={<RecentTasksIcon className="h-4 w-4" aria-hidden="true" />}
          childCount={planningProps.tasks.length}
          maxCollapsedCount={4}
          onExpand={() => expandTo('planning')}
          onExpandAll={() => (isTeam ? setTeamPlanningExpanded(true) : setPlanningExpanded(true))}
          onCollapseAll={() => (isTeam ? setTeamPlanningExpanded(false) : setPlanningExpanded(false))}
          expanded={isTeam ? teamPlanningExpanded : planningExpanded}
          dataTestId={isTeam ? 'tool-panel-team-planning' : 'tool-panel-planning'}
        >
          <TaskPlanningPanel
            variant="compact"
            members={teamMembers}
            hideBorder
            hideHeader
            hideExpandButton
            hideAssignee={!isTeam}
            statusIconAtEnd
            title={t('chat.recentTasks')}
            maxCollapsedCount={4}
            {...planningProps}
            emptyIllustration={emptyPlanningIcon}
          />
        </CollapsibleSection>
      ),
    },
    isTeam && {
      key: 'members',
      testId: 'tool-panel-team-members-pane',
      render: () => (
        <CollapsibleSection
          title={t('team.membersTab')}
          icon={<img src={teamIcon} width={16} height={16} aria-hidden="true" />}
          childCount={memberTasks.length}
          maxCollapsedCount={4}
          onExpand={() => expandTo('team')}
          onExpandAll={() => setTeamMembersExpanded(true)}
          onCollapseAll={() => setTeamMembersExpanded(false)}
          expanded={teamMembersExpanded}
          dataTestId="tool-panel-team-members"
          defaultCollapsed
          autoExpandOnContent
        >
          {memberTasks.length === 0 ? (
            <CompactTaskList
              tasks={[]}
              members={teamMembers}
              hideAssignee
              maxCollapsedCount={4}
              expanded={teamMembersExpanded}
              emptyText={t('team.noMemberData')}
              emptyIllustration={emptyMembersIcon}
            />
          ) : (
            <>
              {memberRunGroups.ungrouped.length > 0 && (
                <CompactTaskList
                  tasks={memberRunGroups.ungrouped}
                  members={teamMembers}
                  hideAssignee
                  maxCollapsedCount={4}
                  expanded={teamMembersExpanded}
                  emptyText={t('team.noMemberData')}
                  emptyIllustration={emptyMembersIcon}
                  renderTaskIcon={memberRowAvatar}
                  renderStatusIcon={memberRowStatus}
                  statusIconAtEnd
                  onTaskClick={memberId => expandTo('team', memberId)}
                />
              )}
              {memberRunGroups.groups.map(group => {
                const visible = teamMembersExpanded ? group.items : group.items.slice(0, 4);
                const remaining = teamMembersExpanded ? 0 : group.items.length - visible.length;
                return (
                  <div key={group.runId} className="border-b border-border last:border-b-0">
                    <RunGroupHeader name={group.name} shortId={group.shortId} status={group.status} runId={group.runId} executor={group.executor} />
                    <CompactTaskList
                      tasks={visible}
                      members={teamMembers}
                      hideAssignee
                      maxCollapsedCount={4}
                      expanded={teamMembersExpanded}
                      renderTaskIcon={memberRowAvatar}
                      renderStatusIcon={memberRowStatus}
                      statusIconAtEnd
                      onTaskClick={memberId => expandTo('team', memberId)}
                    />
                    {remaining > 0 && <div className="px-2 py-1 text-xs text-text-muted">{t('team.moreTasks', { count: remaining })}</div>}
                  </div>
                );
              })}
            </>
          )}
        </CollapsibleSection>
      ),
    },
    isTeam && organizationUiEnabled && {
      key: 'organization',
      testId: 'tool-panel-organization-pane',
      render: () => (
        <CollapsibleSection
          title={t('team.org.tab')}
          icon={<Building2 size={16} aria-hidden="true" />}
          onExpand={() => expandTo('organization')}
          dataTestId="tool-panel-organization"
          defaultCollapsed
        >
          <OrganizationTeamsList />
        </CollapsibleSection>
      ),
    },
    !isTeam && subagentCount > 0 && {
      key: 'subagents',
      testId: 'tool-panel-subagents-pane',
      render: () => (
        <CollapsibleSection
          title={t('subagent.title')}
          icon={<img src={teamIcon} width={16} height={16} aria-hidden="true" />}
          childCount={subagentTasks.length}
          maxCollapsedCount={4}
          onExpand={() => {
            setSingleAgentPanelSelectedSubagentId(null);
            expandTo('subagents');
          }}
          onExpandAll={() => setSubagentsExpanded(true)}
          onCollapseAll={() => setSubagentsExpanded(false)}
          expanded={subagentsExpanded}
          dataTestId="tool-panel-subagents"
          defaultCollapsed
          autoExpandOnContent
        >
          <CompactTaskList
            tasks={subagentTasks}
            members={[]}
            hideAssignee
            maxCollapsedCount={4}
            expanded={subagentsExpanded}
            emptyText={t('subagent.empty')}
            emptyIllustration={emptyMembersIcon}
            renderStatusIcon={() => null}
            renderTaskIcon={(task) => {
              const actor = subagentRuntime?.subagentsById[task.task_id];
              return (
                <TeamMemberAvatar
                  avatarRole="subagent"
                  avatarState={actor && subagentAvatarState(actor)}
                  member={task.assignee ?? ''}
                  avatarUrl={actor?.avatar}
                  alt={task.title ?? ''}
                  className="h-4 w-4 rounded-full shrink-0"
                  imageClassName="rounded-full"
                />
              );
            }}
            onTaskClick={taskId => {
              setSingleAgentPanelSelectedSubagentId(taskId);
              expandTo('subagents');
            }}
          />
        </CollapsibleSection>
      ),
    },
    canReviewCode &&
      codeProject &&
      sessionId && {
        key: 'code',
        testId: 'tool-panel-code-environment-pane',
        render: () => (
          <CollapsibleSection
            title={t('codeMode.environment')}
            icon={<Info size={16} />}
            showExpandButton={false}
            onExpand={() => {
              setCodeReviewTarget?.({ source: 'working_tree' });
              expandTo('review');
            }}
            dataTestId="tool-panel-code-environment"
          >
            <CodeEnvironmentPanel
              project={codeProject}
              isProcessing={isProcessing}
              diffWatch={codeGitDiffWatch}
              onReview={() => {
                setCodeReviewTarget?.({ source: 'working_tree' });
                if (mode === 'team') {
                  setTeamAreaActiveTab('review');
                  setTeamAreaExpanded(true);
                } else {
                  setSingleAgentPanelActiveTab('review');
                  setSingleAgentPanelExpanded(true);
                }
              }}
            />
          </CollapsibleSection>
        ),
      },
    {
      key: 'assets',
      testId: 'tool-panel-assets-pane',
      render: () => (
        <CollapsibleSection
          title={t('sessionAssets.title')}
          icon={<img src={artifactsIcon} width={16} height={16} aria-hidden="true" />}
          childCount={sessionAssetCount}
          dataTestId="tool-panel-assets"
          defaultCollapsed
          autoExpandOnContent
          showExpandButton={false}
        >
          <SessionAssetList hideTitle />
        </CollapsibleSection>
      ),
    },
    {
      key: 'artifacts',
      testId: 'tool-panel-artifacts-pane',
      render: () => (
        <CollapsibleSection
          title={t('artifacts.tab')}
          icon={<img src={artifactsIcon} width={16} height={16} aria-hidden="true" />}
          childCount={artifactsCount}
          maxCollapsedCount={4}
          onExpand={() => expandTo('artifacts')}
          onExpandAll={() => setArtifactsExpanded(true)}
          onCollapseAll={() => setArtifactsExpanded(false)}
          expanded={artifactsExpanded}
          dataTestId="tool-panel-artifacts"
          defaultCollapsed
          autoExpandOnContent
        >
          <CompactTaskList
            tasks={artifactTasks}
            members={[]}
            hideAssignee
            maxCollapsedCount={4}
            expanded={artifactsExpanded}
            emptyText={t('artifacts.empty')}
            emptyIllustration={emptyArtifactsIcon}
            renderStatusIcon={task => <FileIcon fileName={task.title ?? ''} size={16} className="shrink-0" />}
            onTaskClick={taskId => {
              const artifact = sessionArtifacts.find(item => item.id === taskId);
              if (artifact && openFileInDesktopBrowser({ name: artifact.name, download_url: artifact.downloadUrl })) return;
              expandTo('artifacts');
              if (isTeam) {
                setTeamAreaSelectedArtifactId(taskId);
              } else {
                setSingleAgentPanelSelectedArtifactId(taskId);
              }
            }}
          />
        </CollapsibleSection>
      ),
    },
    {
      key: 'references',
      testId: 'tool-panel-references-pane',
      render: () => (
        <CollapsibleSection
          title={t('references.tab')}
          icon={<img src={artifactsIcon} width={16} height={16} aria-hidden="true" />}
          childCount={skillTasks.length}
          showExpandButton={false}
          dataTestId="tool-panel-references"
          defaultCollapsed
          autoExpandOnContent
        >
          <CompactTaskList
            tasks={skillTasks}
            members={[]}
            hideAssignee
            emptyText={t('references.empty')}
            emptyIllustration={emptyReferencesIcon}
            renderStatusIcon={() => (
              <img src={skillIcon} width={16} height={16} aria-hidden="true" className="shrink-0" />
            )}
          />
        </CollapsibleSection>
      ),
    },
    showBackgroundTasks && {
      key: 'background',
      testId: 'tool-panel-background-pane',
      render: () => <BackgroundTasksPanel key={resolvedSessionId} />,
    },
  ].filter(Boolean) as {
    key: string;
    testId: string;
    render: () => ReactNode;
  }[];

  return (
    <div
      ref={floatingPanelRef}
      data-testid="tool-panel-collapsed"
      className="py-0 tool-panel-floating pl-6 pr-4"
    >
      <div
        className="tool-panel-collapsed-content flex min-w-0 flex-col"
        data-testid="tool-panel-collapsed-content"
      >
        {collapsedSections.map(section => (
          <div key={section.key} data-testid={section.testId}>
            {section.render()}
          </div>
        ))}
      </div>
    </div>
  );
}
