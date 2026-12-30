import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { webClient, webRequest } from '../../services/webClient';
import { isTransientManagementError, waitForClientContext } from '../../services/extensionsV2Api';
import { ColleagueDeleteDialog } from './components/ColleagueDeleteDialog';
import { ImAuthorizeDialog } from './components/ImAuthorizeDialog';
import { WelinkOauthDialog } from './components/WelinkOauthDialog';
import { JiuwenMateConfirmDialog, JiuwenMateDialog } from './components/JiuwenMateDialog';
import {
  APPLICATION_MENU_MAIN_SLOT,
  WebUIPageHost,
  WebUISlotProvider,
  type WebUIPageTarget,
} from '../webui';
import { JiuwenMateRail, type JiuwenMateRailView } from './components/JiuwenMateRail';
import { MAX_STARTER_PROMPTS } from './components/StarterPromptsEditor';
import {
  cancelColleagueCreation,
  closeCustomColleagueDialog,
  closeTemplateDetail,
  completeColleagueCreation,
  createInitialJiuwenMateState,
  deleteColleague,
  finishColleagueAuthorization,
  openColleagueAuthorization,
  openColleagueCreation,
  clearWorkspaceIntent,
  openColleagueMessages,
  openColleagueProfile,
  openColleagueWorkspace,
  openCustomColleagueCreation,
  officeActivityLoad,
  openOffice,
  replaceColleagues,
  revokeColleagueAuthorization,
  selectColleagueTemplate,
  setColleagueDisabled,
  startColleagueRefinement,
  updateColleagueDraft,
  type JiuwenMateState,
} from './createFlowState';
import {
  createJiuwenMateApi,
  errorMessage,
  selectableColleagueResources,
  selectableKnowledgePages,
  selectablePluginPackages,
  type ColleagueResourceOption,
  type JiuwenMateDeleteMode,
  type JiuwenMateModelCatalog,
  type JiuwenMateSchedule,
  type JiuwenMateSettingsEdit,
} from './jiuwenmateApi';
import {
  templateSkillSearchQueries,
  recommendInstalledTemplateSkills,
  recommendMarketplaceTemplateSkills,
  splitAvailableColleagueCapabilities,
  withInstalledExpertSkills,
  type MutableColleagueCapabilitySelections,
  type SkillInstallCandidate,
  type TemplateSkillRecommendations,
} from './colleagueCapabilities';
import type { ScheduleDraft } from './schedules/types';
import { createLiveAgentManagementClient } from '../agentManagement/client';
import { customAvatarHue } from './colleaguePortraits';
import {
  assignInstalledExpertHues,
  installedExpertTemplateId,
  loadInstalledExpertTemplates,
  templateAlreadyCreated,
} from './installedExperts';
import { emptyCapabilities } from './mockData';
import { ColleagueCreatePage } from './pages/ColleagueCreatePage';
import { ColleagueEmptyPage } from './pages/ColleagueEmptyPage';
import {
  ColleagueProfilePage,
  type ColleagueResourceCatalog,
  type JiuwenMateProfileSection,
} from './pages/ColleagueProfilePage';
import { ColleagueWorkspacePage, type JiuwenMateWorkspaceIntent } from './pages/ColleagueWorkspacePage';
import { OfficeDashboardPage } from './pages/OfficeDashboardPage';
import { OfficeIntroPage } from './pages/OfficeIntroPage';
import type {
  JiuwenMateActivity,
  JiuwenMateColleague,
  JiuwenMateConnection,
  JiuwenMateExistingPage,
  JiuwenMateTemplate,
  JiuwenMateImPlatform,
} from './types';
import { useGroupDirectory } from '../groupChat/useGroupDirectory';
import { useModelRefreshStatus } from '../settings/modules/models/useModelRefreshStatus';
import {
  requestSettingsModule,
  SETTINGS_MODULE_NAVIGATION_EVENT,
  type SettingsModuleTarget,
  type SettingsNavigationTarget,
} from '../settings/settingsNavigation';
import './jiuwenmate.css';

export interface JiuwenMateAppProps {
  onExit: () => void;
  renderExistingPage: (nav: JiuwenMateExistingPage, settingsNavigation?: SettingsNavigationTarget) => ReactNode;
  /** Reused pages whose feature is switched off; they leave the rail and close if open. */
  hiddenExistingPages?: readonly JiuwenMateExistingPage[];
  confirmDiscardSettings?: () => boolean;
  /** Plaza "use" on an installed expert opens the employee creation page for that package. */
  useInstalledExpertRef?: MutableRefObject<(packageName: string) => void>;
  /** Group chat opened in the chat view; driven by the /groups/:id route. */
  groupId?: string;
  onSelectGroup?: (groupId?: string) => void;
}

type PendingConfirm =
  | { kind: 'delete' | 'disable'; colleague: JiuwenMateColleague }
  | { kind: 'unbind'; colleague: JiuwenMateColleague; connection: JiuwenMateConnection };
type LoadStatus = 'loading' | 'ready' | 'failed';

const EMPTY_MODEL_CATALOG: JiuwenMateModelCatalog = { models: [], defaultModelId: '', defaultModelLabel: '' };
const NO_HIDDEN_PAGES: readonly JiuwenMateExistingPage[] = [];
const SCHEDULE_REFRESH_INTERVAL_MS = 5_000;
const EMPTY_MISSING_CAPABILITIES: MutableColleagueCapabilitySelections = {
  skills: [],
  connectors: [],
  plugins: [],
  knowledge: [],
};
const EMPTY_TEMPLATE_SKILL_RECOMMENDATIONS: TemplateSkillRecommendations = {
  status: 'idle',
  local: [],
  plaza: [],
  error: null,
};

interface SkillInstallReply {
  success?: boolean;
  pending?: boolean;
  install_id?: string;
  status?: string;
  detail?: string;
  skill?: { name?: string };
}

export function JiuwenMateApp({
  onExit,
  renderExistingPage,
  hiddenExistingPages = NO_HIDDEN_PAGES,
  confirmDiscardSettings,
  useInstalledExpertRef,
  groupId,
  onSelectGroup = () => undefined,
}: JiuwenMateAppProps) {
  const { t } = useTranslation();
  const groupDirectory = useGroupDirectory({ activeGroupId: groupId, onSelect: onSelectGroup });
  const groupChat = { directory: groupDirectory, activeGroupId: groupId, onSelectGroup };
  const api = useMemo(
    () =>
      createJiuwenMateApi(
        (method, params) => webRequest(
          method,
          params,
          method.startsWith('jiuwenmate.agent_mail.') || method.startsWith('jiuwenmate.welink_office.') || method.startsWith('jiuwenmate.dingtalk_auth.')
            ? { timeoutMs: 130_000 }
            : undefined,
        ),
        (event, handler) => webClient.on(event, (frame) => handler(frame.payload)),
      ),
    [],
  );
  const [state, setState] = useState(() => createInitialJiuwenMateState([]));
  const [loadStatus, setLoadStatus] = useState<LoadStatus>('loading');
  const [loadError, setLoadError] = useState('');
  const [actionError, setActionError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [modelCatalog, setModelCatalog] = useState<JiuwenMateModelCatalog>(EMPTY_MODEL_CATALOG);
  const [activeRailView, setActiveRailView] = useState<JiuwenMateRailView>('office');
  const [existingPage, setExistingPage] = useState<JiuwenMateExistingPage | null>(null);
  const [menuPage, setMenuPage] = useState<WebUIPageTarget | null>(null);
  const [requestedSettingsNavigation, setRequestedSettingsNavigation] = useState<SettingsNavigationTarget>();
  const [installedExperts, setInstalledExperts] = useState<readonly JiuwenMateTemplate[]>([]);
  const visibleInstalledExperts = useMemo(
    () =>
      assignInstalledExpertHues(
        installedExperts,
        state.colleagues.flatMap((colleague) => (colleague.avatarHue != null ? [colleague.avatarHue] : [])),
      ),
    [installedExperts, state.colleagues],
  );
  const [employeeExists, setEmployeeExists] = useState(false);
  const [publicLabel, setPublicLabel] = useState<string | null>(null);
  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm | null>(null);
  const [imNotice, setImNotice] = useState<{ platform: 'feishu' | 'dingtalk' | 'welink'; text: string } | null>(null);
  useEffect(() => {
    if (!imNotice) return undefined;
    const timer = window.setTimeout(() => setImNotice(null), 3000);
    return () => window.clearTimeout(timer);
  }, [imNotice]);
  const [workspaceIntent, setWorkspaceIntent] = useState<{ nonce: number; intent: JiuwenMateWorkspaceIntent | null }>({
    nonce: 0,
    intent: null,
  });
  const [profileIntent, setProfileIntent] = useState<{ nonce: number; section: JiuwenMateProfileSection }>({
    nonce: 0,
    section: 'overview',
  });
  const [connectionEpoch, setConnectionEpoch] = useState(0);
  const { refreshStatus: modelRefreshStatus, checkRefreshStatus } = useModelRefreshStatus(
    webClient.getState() === 'ready', webRequest,
  );
  const [resourceCatalog, setResourceCatalog] = useState<ColleagueResourceCatalog>({
    skills: [],
    connectors: [],
    plugins: [],
    knowledge: [],
    ready: false,
  });
  const [resourceCatalogEpoch, setResourceCatalogEpoch] = useState(0);
  const [missingTemplateCapabilities, setMissingTemplateCapabilities] = useState(EMPTY_MISSING_CAPABILITIES);
  const [skillRecommendations, setSkillRecommendations] = useState(EMPTY_TEMPLATE_SKILL_RECOMMENDATIONS);
  const skillRecommendationRequest = useRef(0);
  const [savingResources, setSavingResources] = useState(false);
  const [activity, setActivity] = useState<JiuwenMateActivity | null>(null);
  const [activityStatus, setActivityStatus] = useState<LoadStatus>('loading');
  const [activityError, setActivityError] = useState('');
  const [schedules, setSchedules] = useState<JiuwenMateSchedule[]>([]);
  const [savingSchedule, setSavingSchedule] = useState(false);

  const colleagueLoadRequest = useRef(0);
  const loadColleagues = useCallback(async () => {
    const requestId = ++colleagueLoadRequest.current;
    setLoadStatus('loading');
    setLoadError('');
    try {
      const [colleagues, welinkResult] = await Promise.all([
        api.loadColleagues().catch(async (error) => {
          if (!isTransientManagementError(error) || requestId !== colleagueLoadRequest.current) throw error;
          if (!(await waitForClientContext()) || requestId !== colleagueLoadRequest.current) throw error;
          return api.loadColleagues();
        }),
        webRequest<{
          agent_ids?: string[];
          bindings?: Array<{ config_id?: string; persistent_agent_id?: string; channel_enabled?: boolean }>;
        }>('channel.welink.get_bindings').then(
          (value) => ({ ok: true as const, value }),
          () => ({ ok: false as const, value: null }),
        ),
      ]);
      if (requestId !== colleagueLoadRequest.current) return;
      setState((current) =>
        replaceColleagues(
          current,
          colleagues.map((colleague) => {
            const feishuConfigured = colleague.connections.some((connection) => connection.channel === 'feishu');
            const dingtalkConfigured = colleague.connections.some((connection) => connection.channel === 'dingtalk');
            const welinkConfigured = welinkResult.ok
              ? (welinkResult.value?.bindings ?? []).some((binding) =>
                  binding.channel_enabled !== false &&
                  (binding.config_id === colleague.configId || binding.persistent_agent_id === colleague.id),
                ) || (welinkResult.value?.agent_ids ?? []).includes(colleague.id)
              : colleague.welinkConfigured === true;
            return {
              ...colleague,
              feishuConfigured,
              dingtalkConfigured,
              welinkConfigured,
              imConfigured: feishuConfigured || dingtalkConfigured || welinkConfigured || colleague.imConfigured,
            };
          }),
        ),
      );
      setLoadStatus('ready');
    } catch (error) {
      if (requestId !== colleagueLoadRequest.current) return;
      setLoadError(errorMessage(error));
      setLoadStatus('failed');
    }
  }, [api]);

  const activityStatusRef = useRef(activityStatus);
  activityStatusRef.current = activityStatus;
  const activityRequest = useRef(0);
  const loadActivity = useCallback(async (silent = false) => {
    const requestId = activityRequest.current + 1;
    activityRequest.current = requestId;
    if (!silent) {
      setActivityStatus('loading');
      setActivityError('');
    }
    try {
      const next = await api.loadActivity();
      if (requestId !== activityRequest.current) return;
      setActivity(next);
      setActivityStatus('ready');
      setActivityError('');
    } catch (error) {
      if (requestId !== activityRequest.current || silent) return;
      setActivity(null);
      setActivityError(errorMessage(error));
      setActivityStatus('failed');
    }
  }, [api]);

  useEffect(() => {
    void loadColleagues();
    return () => { colleagueLoadRequest.current += 1; };
  }, [loadColleagues]);

  useEffect(() => {
    checkRefreshStatus();
  }, [checkRefreshStatus, connectionEpoch, existingPage]);

  useEffect(() => webClient.on('models.updated', checkRefreshStatus), [checkRefreshStatus]);

  useEffect(() => {
    if (!modelRefreshStatus || modelRefreshStatus.status === 'pending' ||
        modelRefreshStatus.status === 'unavailable' || modelRefreshStatus.generation === 0) return;
    void loadColleagues();
  }, [loadColleagues, modelRefreshStatus]);

  const activatedGroupIdRef = useRef<string | undefined>(undefined);
  // Activate chat on group entry, without stealing navigation after a background refresh.
  useEffect(() => {
    if (!groupId) {
      activatedGroupIdRef.current = undefined;
      return;
    }
    if (loadStatus !== 'ready' || activatedGroupIdRef.current === groupId) return;
    activatedGroupIdRef.current = groupId;
    setMenuPage(null);
    setExistingPage(null);
    setPublicLabel(null);
    setActiveRailView('messages');
    setState((current) =>
      current.view === 'colleague-workspace' || current.view === 'colleague-empty' ? current : openColleagueMessages(current),
    );
  }, [groupId, loadStatus]);

  if (useInstalledExpertRef) {
    useInstalledExpertRef.current = (packageName) => {
      const name = packageName.trim();
      setMenuPage(null);
      setExistingPage(null);
      setPublicLabel(null);
      setActiveRailView('office');
      setState((current) =>
        name
          ? selectColleagueTemplate(openColleagueCreation(current), installedExpertTemplateId(name))
          : openColleagueCreation(current),
      );
    };
  }

  useEffect(() => {
    if (state.view !== 'colleague-create') return undefined;
    let cancelled = false;
    const client = createLiveAgentManagementClient();
    void loadInstalledExpertTemplates(
      () => client.listCatalog({ filter: 'mine' }),
      (id) => client.getDefinition(id),
    )
      .then((templates) => {
        if (!cancelled) setInstalledExperts(templates);
      })
      .catch(() => {
        if (!cancelled) setInstalledExperts([]);
      });
    return () => {
      cancelled = true;
    };
  }, [state.view, existingPage]);

  useEffect(() => {
    if (loadStatus !== 'ready') return;
    const plan = officeActivityLoad(state.view, activityStatusRef.current);
    if (plan === 'idle') return;
    void loadActivity(plan === 'refresh');
  }, [loadActivity, loadStatus, connectionEpoch, state.view]);

  useEffect(() => {
    let last = webClient.getState();
    return webClient.onStateChange((next) => {
      if (next === 'ready' && last !== 'ready') setConnectionEpoch((epoch) => epoch + 1);
      last = next;
    });
  }, []);

  useEffect(() => {
    if (state.view !== 'colleague-profile' && state.view !== 'colleague-create') return undefined;
    let active = true;
    setResourceCatalog({ skills: [], connectors: [], plugins: [], knowledge: [], ready: false });
    void (async () => {
      const [skillsResult, connectorsResult, pluginsResult, knowledgeResult] = await Promise.allSettled([
        webRequest('skills.list', { with_installed: true }),
        webRequest('mcp.list', { filter: 'local' }),
        webRequest('plugin_packages.list', { filter: 'mine' }),
        webRequest('jiuwenmate.knowledge.list', {}),
      ]);
      if (!active) return;
      const selected = selectableColleagueResources(
        skillsResult.status === 'fulfilled' ? skillsResult.value : null,
        connectorsResult.status === 'fulfilled' ? connectorsResult.value : null,
      );
      const side = (result: PromiseSettledResult<unknown>, options: ColleagueResourceOption[]) =>
        result.status === 'fulfilled' ? options : null;
      setResourceCatalog({
        skills: side(skillsResult, selected.skills),
        connectors: side(connectorsResult, selected.connectors),
        plugins: side(
          pluginsResult,
          selectablePluginPackages(pluginsResult.status === 'fulfilled' ? pluginsResult.value : null),
        ),
        knowledge: side(
          knowledgeResult,
          selectableKnowledgePages(knowledgeResult.status === 'fulfilled' ? knowledgeResult.value : null),
        ),
        ready: true,
      });
    })();
    return () => {
      active = false;
    };
  }, [connectionEpoch, resourceCatalogEpoch, state.view]);

  useEffect(() => {
    let active = true;
    api.listModels().then(
      (catalog) => {
        if (active) setModelCatalog(catalog);
      },
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, [api, connectionEpoch, existingPage, modelRefreshStatus]);

  const openModelSettings = () => {
    setMenuPage(null);
    setExistingPage('settings');
    setPublicLabel('jiuwenmate.nav.settings');
    requestSettingsModule('models');
  };

  const canLeaveSettings = useCallback((nextPage: JiuwenMateExistingPage | null) => {
    if (existingPage !== 'settings' || nextPage === 'settings') return true;
    return confirmDiscardSettings?.() ?? true;
  }, [confirmDiscardSettings, existingPage]);

  const closeMenuPage = useCallback(() => {
    setMenuPage(null);
  }, []);

  const handleOpenMenuPage = useCallback((target: WebUIPageTarget) => {
    if (target.slotId !== APPLICATION_MENU_MAIN_SLOT) return false;
    if (!canLeaveSettings(null)) return false;
    setExistingPage(null);
    setPublicLabel(null);
    setMenuPage(target);
    return true;
  }, [canLeaveSettings]);

  const handleExit = useCallback(() => {
    if (!canLeaveSettings(null)) return;
    onExit();
  }, [canLeaveSettings, onExit]);

  const showFeature = (railView: JiuwenMateRailView, update: (current: JiuwenMateState) => JiuwenMateState) => {
    if (!canLeaveSettings(null)) return;
    setMenuPage(null);
    setExistingPage(null);
    setPublicLabel(null);
    setActiveRailView(railView);
    setState(update);
  };

  const handleRailViewChange = (view: JiuwenMateRailView) => {
    if (view === 'office' && groupId) onSelectGroup();
    if (view === 'messages') setWorkspaceIntent(clearWorkspaceIntent);
    showFeature(view, view === 'office' ? openOffice : openColleagueMessages);
  };

  const handleOpenExistingPage = useCallback(
    (nav: JiuwenMateExistingPage, labelKey: string, settingsTarget?: SettingsModuleTarget | SettingsNavigationTarget) => {
      if (!canLeaveSettings(nav)) return;
      setMenuPage(null);
      setExistingPage(nav);
      setPublicLabel(labelKey);
      setRequestedSettingsNavigation(typeof settingsTarget === 'string' ? { moduleId: settingsTarget } : settingsTarget);
    },
    [canLeaveSettings],
  );

  useEffect(() => {
    const handler = (event: Event) => {
      const target = (event as CustomEvent<SettingsModuleTarget | SettingsNavigationTarget>).detail;
      handleOpenExistingPage('settings', 'jiuwenmate.nav.settings', target);
    };
    window.addEventListener(SETTINGS_MODULE_NAVIGATION_EVENT, handler);
    return () => window.removeEventListener(SETTINGS_MODULE_NAVIGATION_EVENT, handler);
  }, [handleOpenExistingPage]);

  useEffect(() => {
    if (existingPage && hiddenExistingPages.includes(existingPage)) {
      setExistingPage(null);
      setPublicLabel(null);
    }
  }, [existingPage, hiddenExistingPages]);

  const openPlaza = () => handleOpenExistingPage('agents', 'jiuwenmate.nav.plaza');
  const startCreation = () => {
    skillRecommendationRequest.current += 1;
    setActionError('');
    setMissingTemplateCapabilities(EMPTY_MISSING_CAPABILITIES);
    setSkillRecommendations(EMPTY_TEMPLATE_SKILL_RECOMMENDATIONS);
    setState((current) => openColleagueCreation(current));
  };
  const startCustomCreation = () => {
    skillRecommendationRequest.current += 1;
    setActionError('');
    setMissingTemplateCapabilities(EMPTY_MISSING_CAPABILITIES);
    setSkillRecommendations(EMPTY_TEMPLATE_SKILL_RECOMMENDATIONS);
    setState((current) => openCustomColleagueCreation(current));
  };

  const chooseTemplate = (template: JiuwenMateTemplate) => {
    if (!resourceCatalog.ready) {
      setActionError(t('jiuwenmate.profile.catalogLoading'));
      return;
    }
    const split = splitAvailableColleagueCapabilities(template.capabilities, resourceCatalog);
    const { available, missing } = template.installedPackageName
      ? withInstalledExpertSkills(template.capabilities.skills, split)
      : split;
    const requestId = skillRecommendationRequest.current + 1;
    skillRecommendationRequest.current = requestId;
    const localRecommendations = recommendInstalledTemplateSkills(
      template.skillSearchTerms ?? [],
      resourceCatalog.skills ?? [],
    );
    setSkillRecommendations({
      status: 'loading',
      local: localRecommendations,
      plaza: [],
      error: null,
    });
    setActionError('');
    setMissingTemplateCapabilities(missing);
    setState((current) =>
      startColleagueRefinement(current, 'template', {
        name: template.name,
        description: template.description,
        persona: template.persona,
        tags: [...template.tags],
        category: template.category,
        avatarUrl: template.avatarUrl,
        avatarHue: template.avatarHue,
        sourceTemplateId: template.installedPackageName ?? template.id,
        sourceTemplateName: template.name,
        ...(template.installedPackageName ? { installedPackageName: template.installedPackageName } : {}),
        capabilities: {
          ...template.capabilities,
          skills: available.skills,
          connectors: available.connectors,
          plugins: available.plugins,
          knowledge: available.knowledge,
          starterPrompts: template.capabilities.starterPrompts.slice(0, MAX_STARTER_PROMPTS),
        },
      }),
    );
    const queries = templateSkillSearchQueries(template);
    void Promise.all(
      queries.map((query) =>
        webRequest<{
          success?: boolean;
          detail?: string;
          items?: unknown[];
        }>('skills.online_search.search', { q: query, limit: 20 }, { timeoutMs: 45_000 }).catch((error) => ({
          success: false,
          detail: errorMessage(error),
          items: [],
        })),
      ),
    )
      .then((searches) => {
        if (requestId !== skillRecommendationRequest.current) return;
        const succeeded = searches.filter((search) => search.success);
        if (succeeded.length === 0) {
          setSkillRecommendations({
            status: 'error',
            local: localRecommendations,
            plaza: [],
            error: searches.find((search) => search.detail)?.detail || t('jiuwenmate.create.skillSearchFailed'),
          });
          return;
        }
        const plazaRecommendations = recommendMarketplaceTemplateSkills(
          { items: succeeded.flatMap((search) => search.items ?? []) },
          (resourceCatalog.skills ?? []).map((skill) => skill.name),
          5,
          template.skillSearchTerms ?? [],
        );
        setSkillRecommendations({
          status: 'ready',
          local: localRecommendations,
          plaza: plazaRecommendations,
          error: null,
        });
      })
      .catch((error) => {
        if (requestId !== skillRecommendationRequest.current) return;
        setSkillRecommendations({
          status: 'error',
          local: localRecommendations,
          plaza: [],
          error: errorMessage(error) || t('jiuwenmate.create.skillSearchFailed'),
        });
      });
  };

  const openWorkspace = (colleagueId: string, intent: JiuwenMateWorkspaceIntent | null = null) => {
    setWorkspaceIntent((current) => ({ nonce: current.nonce + 1, intent }));
    showFeature('messages', (current) => openColleagueWorkspace(current, colleagueId));
  };

  const openProfile = (colleagueId: string, section: JiuwenMateProfileSection = 'overview') => {
    setProfileIntent((current) => ({ nonce: current.nonce + 1, section }));
    showFeature('office', (current) => openColleagueProfile(current, colleagueId));
  };

  const setColleagueEnabled = async (colleagueId: string, enabled: boolean) => {
    setActionError('');
    try {
      const colleague = await api.setColleagueEnabled(colleagueId, enabled);
      setState((current) => setColleagueDisabled(current, colleagueId, colleague.disabled));
    } catch (error) {
      setActionError(t('jiuwenmate.load.toggleFailed', { reason: errorMessage(error) }));
    }
  };

  const requestToggleDisabled = (colleagueId: string) => {
    const colleague = state.colleagues.find((item) => item.id === colleagueId);
    if (!colleague) return;
    if (colleague.disabled) {
      void setColleagueEnabled(colleagueId, true);
      return;
    }
    setPendingConfirm({ kind: 'disable', colleague });
  };

  const requestDelete = (colleagueId: string) => {
    const colleague = state.colleagues.find((item) => item.id === colleagueId);
    if (colleague) setPendingConfirm({ kind: 'delete', colleague });
  };

  const saveColleagueSettings = async (agentId: string, edit: JiuwenMateSettingsEdit) => {
    setSavingResources(true);
    setActionError('');
    try {
      const fresh = await api.saveSettings(agentId, modelCatalog.models, edit);
      setState((current) => ({
        ...current,
        colleagues: current.colleagues.map((item) => item.id === fresh.id
          ? {
              ...fresh,
              imConfigured: item.imConfigured,
              feishuConfigured: item.feishuConfigured,
              dingtalkConfigured: item.dingtalkConfigured,
              welinkConfigured: item.welinkConfigured,
            }
          : item),
      }));
    } finally {
      setSavingResources(false);
    }
  };

  const refreshColleague = async (colleagueId: string) => {
    const fresh = await api.getColleague(colleagueId);
    setState((current) => ({
      ...current,
      colleagues: current.colleagues.map((item) => item.id === fresh.id
        ? {
            ...fresh,
            welinkConfigured: item.welinkConfigured,
            imConfigured: fresh.imConfigured || item.welinkConfigured === true,
          }
        : item),
    }));
  };

  const confirmPending = async () => {
    if (!pendingConfirm) return;
    setPendingConfirm(null);
    if (pendingConfirm.kind === 'disable') {
      await setColleagueEnabled(pendingConfirm.colleague.id, false);
      return;
    }
    if (pendingConfirm.kind === 'unbind') {
      setActionError('');
      try {
        const platform = pendingConfirm.connection.channel;
        await api.unbindConnection(pendingConfirm.connection);
        if (platform === 'feishu') {
          setImNotice({ platform, text: t('jiuwenmate.profile.removeConnectionSuccess') });
        }
        await refreshColleague(pendingConfirm.colleague.id);
        if (platform === 'dingtalk') {
          setImNotice({ platform, text: t('jiuwenmate.profile.removeConnectionSuccess') });
        }
      } catch (error) {
        setActionError(errorMessage(error));
      }
    }
  };

  const confirmDelete = async (colleague: JiuwenMateColleague, mode: JiuwenMateDeleteMode) => {
    setPendingConfirm(null);
    setActionError('');
    try {
      await api.deleteColleague(colleague.id, mode);
      setState((current) => deleteColleague(current, colleague.id));
    } catch (error) {
      setActionError(t('jiuwenmate.load.deleteFailed', { reason: errorMessage(error) }));
    }
  };

  const completeCreation = async () => {
    const draft = state.draft;
    if (!draft || submitting) return;
    if (templateAlreadyCreated(draft, state.colleagues)) {
      setEmployeeExists(true);
      return;
    }
    setSubmitting(true);
    setActionError('');
    try {
      const created = await api.createColleague(draft, modelCatalog.models);
      const colleague: JiuwenMateColleague = {
        ...created,
        avatarUrl: created.avatarUrl ?? draft.avatarUrl,
        avatarHue: created.avatarHue ?? draft.avatarHue,
      };
      skillRecommendationRequest.current += 1;
      setSkillRecommendations(EMPTY_TEMPLATE_SKILL_RECOMMENDATIONS);
      setMissingTemplateCapabilities(EMPTY_MISSING_CAPABILITIES);
      setWorkspaceIntent((current) => ({ nonce: current.nonce + 1, intent: null }));
      showFeature('messages', (current) =>
        openColleagueWorkspace(completeColleagueCreation(current, colleague), colleague.id),
      );
    } catch (error) {
      setActionError(t('jiuwenmate.load.createFailed', { reason: errorMessage(error) }));
    } finally {
      setSubmitting(false);
    }
  };

  const installTemplateSkill = async (candidate: SkillInstallCandidate): Promise<string> => {
    const installParams: Record<string, unknown> = {
      source: candidate.source,
      identifier: candidate.identifier,
      display_name: candidate.display_name,
      ...(candidate.owner_handle ? { owner_handle: candidate.owner_handle } : {}),
    };
    let result = await webRequest<SkillInstallReply>(
      'skills.online_search.install',
      installParams,
      { timeoutMs: 180_000 },
    );
    const startedAt = Date.now();
    while (result.pending && result.install_id) {
      if (Date.now() - startedAt > 15 * 60 * 1000) {
        throw new Error(t('jiuwenmate.create.skillInstallTimeout'));
      }
      await new Promise((resolve) => window.setTimeout(resolve, 800));
      result = await webRequest<SkillInstallReply>(
        'skills.skillnet.install_status',
        { install_id: result.install_id },
        { timeoutMs: 30_000 },
      );
      if (result.status === 'failed') break;
    }
    if (!result.success) throw new Error(result.detail || t('jiuwenmate.create.skillInstallFailed'));

    setResourceCatalogEpoch((current) => current + 1);
    return result.skill?.name?.trim() || candidate.name;
  };

  const selectedColleague = state.colleagues.find((item) => item.id === state.selectedColleagueId) ?? null;
  const authorizeColleague = state.colleagues.find((item) => item.id === state.authorizeColleagueId) ?? null;
  // Set when replacing the Secret of one bound app; adding an app leaves it empty.
  const [authorizeConnection, setAuthorizeConnection] = useState<JiuwenMateConnection | null>(null);
  const [authorizeInitialPlatform, setAuthorizeInitialPlatform] = useState<JiuwenMateImPlatform>('feishu');
  const [boundRobotCode, setBoundRobotCode] = useState('');

  useEffect(() => {
    setBoundRobotCode('');
    if (authorizeConnection?.channel !== 'dingtalk') return undefined;
    let cancelled = false;
    type App = { client_id?: unknown; robot_code?: unknown };
    webRequest<{ config?: { apps?: App[] } }>('channel.dingtalk.get_conf')
      .then((payload) => {
        const match = (payload.config?.apps ?? []).find((app) => app.client_id === authorizeConnection.connectionKey);
        if (!cancelled && typeof match?.robot_code === 'string') setBoundRobotCode(match.robot_code);
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [authorizeConnection]);

  const openAuthorization = (
    colleagueId: string,
    connection: JiuwenMateConnection | null,
    platform?: JiuwenMateImPlatform,
  ) => {
    setAuthorizeConnection(connection);
    setAuthorizeInitialPlatform(
      connection?.channel === 'feishu' || connection?.channel === 'dingtalk' ? connection.channel : platform ?? 'feishu',
    );
    setState((current) => openColleagueAuthorization(current, colleagueId));
  };

  useEffect(() => {
    if (state.view !== 'colleague-profile' && state.view !== 'colleague-workspace' && state.view !== 'office-dashboard') {
      setSchedules([]);
      return;
    }
    const agentIds = (state.view === 'colleague-profile'
      ? (state.selectedColleagueId ? [state.selectedColleagueId] : [])
      : state.colleagues.map((item) => item.id)
    ).filter(Boolean);
    if (agentIds.length === 0) {
      setSchedules([]);
      return;
    }
    let cancelled = false;
    let refreshing = false;
    const refreshSchedules = () => {
      if (refreshing) return;
      refreshing = true;
      Promise.all(agentIds.map((agentId) => api.listSchedules(agentId)))
        .then((groups) => {
          if (!cancelled) setSchedules(groups.flat());
        })
        .catch(() => {
          // A silent refresh must not cover the authorization dialog with
          // "请求超时". The previous schedule list stays on screen.
        })
        .finally(() => {
          refreshing = false;
        });
    };
    refreshSchedules();
    const refreshTimer = window.setInterval(refreshSchedules, SCHEDULE_REFRESH_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(refreshTimer);
    };
  }, [api, state.view, state.colleagues, state.selectedColleagueId, connectionEpoch]);

  const failSchedule = (error: unknown) => {
    setActionError(errorMessage(error));
    throw error;
  };

  const createSchedule = (agentId: string, draft: ScheduleDraft) => {
    setSavingSchedule(true);
    setActionError('');
    return api
      .createSchedule(agentId, draft)
      .then((plan) => setSchedules((current) => [...current, plan]))
      .catch(failSchedule)
      .finally(() => setSavingSchedule(false));
  };

  const updateSchedule = (planId: string, draft: ScheduleDraft) => {
    setSavingSchedule(true);
    setActionError('');
    return api
      .updateSchedule(planId, draft)
      .then((plan) => setSchedules((current) => current.map((item) => (item.id === plan.id ? plan : item))))
      .catch(failSchedule)
      .finally(() => setSavingSchedule(false));
  };

  const setScheduleEnabled = (planId: string, enabled: boolean) =>
    api
      .setScheduleEnabled(planId, enabled)
      .then((plan) => setSchedules((current) => current.map((item) => (item.id === plan.id ? plan : item))))
      .catch(failSchedule);

  const removeSchedule = (planId: string) =>
    api
      .deleteSchedule(planId)
      .then(() => setSchedules((current) => current.filter((item) => item.id !== planId)))
      .catch(failSchedule);

  const runSchedule = (planId: string) => api.runSchedule(planId).then(() => undefined).catch(failSchedule);

  const loadScheduleHistory = (planId: string) =>
    Promise.resolve(api.scheduleHistory(planId)).catch(failSchedule);

  const renderFeature = () => {
    if (loadStatus !== 'ready' && state.view !== 'colleague-create') {
      return (
        <div className="jiuwenmate-load-state" data-testid="jiuwenmate-load-state" data-variant={loadStatus}>
          {loadStatus === 'loading' ? (
            <p>{t('jiuwenmate.load.loading')}</p>
          ) : (
            <>
              <p role="alert">{t('jiuwenmate.load.failed', { reason: loadError })}</p>
              <button type="button" className="jiuwenmate-outline-button" onClick={() => void loadColleagues()}>
                {t('jiuwenmate.load.retry')}
              </button>
            </>
          )}
        </div>
      );
    }
    switch (state.view) {
      case 'office-intro':
        return <OfficeIntroPage onCreate={startCreation} />;
      case 'colleague-empty':
        return <ColleagueEmptyPage onCreate={startCreation} groupChat={groupChat} />;
      case 'colleague-create':
        return (
          <ColleagueCreatePage
            step={state.creationStep}
            source={state.creationSource}
            detailTemplateId={state.detailTemplateId}
            customDialogOpen={state.customDialogOpen}
            usedAvatarHues={state.colleagues.flatMap((item) => {
              const hue = customAvatarHue(item);
              return hue === null ? [] : [hue];
            })}
            draft={state.draft}
            modelCatalog={modelCatalog}
            resourceCatalog={resourceCatalog}
            resourceCatalogReady={resourceCatalog.ready}
            missingTemplateCapabilities={missingTemplateCapabilities}
            skillRecommendations={skillRecommendations}
            onDismissSkillRecommendationError={() =>
              setSkillRecommendations((current) => ({ ...current, error: null }))
            }
            onInstallSkill={installTemplateSkill}
            submitting={submitting}
            onOpenTemplateDetail={(id) => setState((current) => selectColleagueTemplate(current, id))}
            onCloseTemplateDetail={() => setState((current) => closeTemplateDetail(current))}
            onChooseTemplate={chooseTemplate}
            installedExperts={visibleInstalledExperts}
            onOpenCustom={startCustomCreation}
            onCloseCustom={() => setState((current) => closeCustomColleagueDialog(current))}
            onConfirmCustom={({ name, description, avatarHue }) =>
              setState((current) =>
                startColleagueRefinement(current, 'custom', {
                  name,
                  description,
                  tags: [],
                  category: 'custom',
                  avatarHue,
                  capabilities: emptyCapabilities(),
                }),
              )
            }
            onOpenPlaza={openPlaza}
            onDraftChange={(patch) => setState((current) => updateColleagueDraft(current, patch))}
            onCancel={() => {
              skillRecommendationRequest.current += 1;
              setSkillRecommendations(EMPTY_TEMPLATE_SKILL_RECOMMENDATIONS);
              setMissingTemplateCapabilities(EMPTY_MISSING_CAPABILITIES);
              setState((current) => cancelColleagueCreation(current));
            }}
            onComplete={() => void completeCreation()}
          />
        );
      case 'office-dashboard':
        return (
          <OfficeDashboardPage
            colleagues={state.colleagues}
            schedules={schedules}
            savingSchedule={savingSchedule}
            activity={activity}
            activityStatus={activityStatus}
            activityError={activityError}
            onCreate={startCreation}
            onChat={(id) => openWorkspace(id)}
            onManage={(id) => openProfile(id)}
            onToggleDisabled={requestToggleDisabled}
            onDelete={requestDelete}
            onOpenTrace={(colleagueId, channelId) => openWorkspace(colleagueId, { recordTab: 'channels', channelId, trace: true })}
            onCreateSchedule={createSchedule}
            onUpdateSchedule={updateSchedule}
            onSetScheduleEnabled={setScheduleEnabled}
            onDeleteSchedule={removeSchedule}
            onRunSchedule={runSchedule}
            onLoadScheduleHistory={loadScheduleHistory}
          />
        );
      case 'colleague-profile':
        return selectedColleague ? (
          <ColleagueProfilePage
            key={`${selectedColleague.id}-${profileIntent.nonce}`}
            colleague={selectedColleague}
            modelCatalog={modelCatalog}
            initialSection={profileIntent.section}
            resourceCatalog={resourceCatalog}
            savingResources={savingResources}
            onLoadSettings={api.readSettings}
            onSaveSettings={(edit) => saveColleagueSettings(selectedColleague.id, edit)}
            onOpenModelSettings={openModelSettings}
            activity={activity?.members.find((item) => item.agentId === selectedColleague.id) ?? null}
            schedules={schedules.filter((plan) => plan.agentId === selectedColleague.id)}
            savingSchedule={savingSchedule}
            onCreateSchedule={(draft) => createSchedule(selectedColleague.id, draft)}
            onUpdateSchedule={updateSchedule}
            onSetScheduleEnabled={setScheduleEnabled}
            onDeleteSchedule={removeSchedule}
            onRunSchedule={runSchedule}
            onLoadScheduleHistory={loadScheduleHistory}
            connectionEpoch={connectionEpoch}
            sharingApi={api.sharing}
            onLoadWelinkOfficeStatus={api.welinkOfficeStatus}
            onConnectWelinkOffice={api.connectWelinkOffice}
            onDisconnectWelinkOffice={api.disconnectWelinkOffice}
            onLoadAgentMailStatus={api.agentMailStatus}
            onBeginAgentMailAuth={api.beginAgentMailAuth}
            onPollAgentMailAuth={api.pollAgentMailAuth}
            onCancelAgentMailAuth={api.cancelAgentMailAuth}
            onDisconnectAgentMail={api.disconnectAgentMail}
            onLoadDingTalkAuthStatus={api.dingtalkAuthStatus}
            onBeginDingTalkAuth={api.beginDingTalkAuth}
            onPollDingTalkAuth={api.pollDingTalkAuth}
            onCancelDingTalkAuth={api.cancelDingTalkAuth}
            onDisconnectDingTalkAuth={api.disconnectDingTalkAuth}
            onOpenOffice={() => showFeature('office', openOffice)}
            onChat={() => openWorkspace(selectedColleague.id)}
            onConfigureIm={(connection, platform) => openAuthorization(selectedColleague.id, connection ?? null, platform)}
            onConfigureWelink={() => {
              setAuthorizeConnection(null);
              setState((current) => openColleagueAuthorization(current, selectedColleague.id, 'welink'));
            }}
            imNotice={imNotice}
            onRevokeChannel={(platform) => {
              const method = platform === 'welink' ? 'channel.welink.revoke' : 'channel.feishu.revoke';
              return webRequest(method, {
                [platform === 'welink' ? 'config_id' : 'persistent_agent_id']:
                  platform === 'welink' ? selectedColleague.configId : selectedColleague.id,
              })
                .then(() => {
                  setState((current) => revokeColleagueAuthorization(current, selectedColleague.id, platform));
                  setImNotice({
                    platform,
                    text: t(platform === 'welink'
                      ? 'jiuwenmate.profile.cancelAuthorizationSuccess'
                      : 'jiuwenmate.profile.removeConnectionSuccess'),
                  });
                })
                .catch((error: unknown) => {
                  setActionError(errorMessage(error));
                  throw error;
                });
            }}
            onRemoveConnection={(connection) => {
              setImNotice(null);
              setPendingConfirm({ kind: 'unbind', colleague: selectedColleague, connection });
            }}
            onToggleDisabled={() => requestToggleDisabled(selectedColleague.id)}
            onDelete={() => requestDelete(selectedColleague.id)}
          />
        ) : null;
      case 'colleague-workspace':
        return selectedColleague ? (
          <ColleagueWorkspacePage
            key={workspaceIntent.nonce}
            groupChat={groupChat}
            colleagues={state.colleagues}
            selectedColleagueId={selectedColleague.id}
            intent={workspaceIntent.intent}
            chat={api}
            connectionEpoch={connectionEpoch}
            onSelectColleague={(id) => setState((current) => ({ ...current, selectedColleagueId: id }))}
            onCreateSchedule={(id) => openProfile(id, 'schedules')}
            schedules={schedules}
            activity={activity}
            savingSchedule={savingSchedule}
            onSaveSchedule={createSchedule}
            onUpdateSchedule={updateSchedule}
            onSetScheduleEnabled={setScheduleEnabled}
            onDeleteSchedule={removeSchedule}
            onRunSchedule={runSchedule}
            onLoadScheduleHistory={loadScheduleHistory}
            channelApi={api}
            modelCatalog={modelCatalog}
            savingPermissionProfile={savingResources}
            onSavePermissionProfile={(agentId, permissionProfile) => saveColleagueSettings(agentId, { permissionProfile })}
            savingModel={savingResources}
            onSaveModel={(agentId, model) => saveColleagueSettings(agentId, { model })}
            onOpenModelSettings={openModelSettings}
            onRenameColleague={async (agentId, name) => {
              const settings = await api.readSettings(agentId);
              await api.updateSettings(agentId, { ...settings, name: name.trim() });
              await api.publish(agentId);
              const fresh = await api.getColleague(agentId);
              setState((current) => ({
                ...current,
                colleagues: current.colleagues.map((item) =>
                  item.id === fresh.id ? { ...fresh, imConfigured: item.imConfigured, disabled: item.disabled } : item,
                ),
              }));
            }}
          />
        ) : null;
      default:
        return null;
    }
  };

  const hasOverlayPage = Boolean(existingPage || menuPage);
  const flush = !hasOverlayPage && (state.view === 'colleague-workspace' || state.view === 'colleague-empty');

  return (
    <WebUISlotProvider
      sessionId={null}
      activePage={menuPage}
      onOpenPage={handleOpenMenuPage}
      onClosePage={closeMenuPage}
    >
    <div className="jiuwenmate-shell" data-testid="jiuwenmate-shell" data-variant={state.view}>
      <JiuwenMateRail
        activeView={menuPage ? null : activeRailView}
        activePublicLabel={publicLabel}
        hiddenPages={hiddenExistingPages}
        onViewChange={handleRailViewChange}
        onOpenExistingPage={handleOpenExistingPage}
        onExit={handleExit}
      />
      <main
        className={`jiuwenmate-shell__content${hasOverlayPage ? ' jiuwenmate-shell__content--reused' : ''}${flush ? ' jiuwenmate-shell__content--flush' : ''}`}
        data-testid="jiuwenmate-content"
        aria-label={t('jiuwenmate.title')}
      >
        {menuPage ? (
          <div
            className="jiuwenmate-menu-page"
            data-testid="jiuwenmate-menu-page"
            data-variant={`${menuPage.packageId}:${menuPage.instanceKey}`}
          >
            <WebUIPageHost target={menuPage} />
          </div>
        ) : existingPage ? (
          <div className="jiuwenmate-reused-page" data-testid="jiuwenmate-reused-page" data-variant={existingPage}>
            {renderExistingPage(existingPage, requestedSettingsNavigation)}
          </div>
        ) : (
          renderFeature()
        )}
      </main>
      {groupDirectory.dialogs}
      {actionError && !hasOverlayPage ? (
        <div className="jiuwenmate-action-error" role="alert" data-testid="jiuwenmate-action-error">
          <span>{actionError}</span>
          <button type="button" className="jiuwenmate-outline-button" onClick={() => setActionError('')}>
            {t('jiuwenmate.common.confirm')}
          </button>
        </div>
      ) : null}
      {authorizeColleague && state.authorizePlatform !== 'welink' && !hasOverlayPage ? (
        <ImAuthorizeDialog
          key={authorizeConnection?.agentId ?? `new-${authorizeInitialPlatform}`}
          created={!authorizeColleague.imConfigured && !authorizeConnection}
          initialPlatform={authorizeInitialPlatform}
          fixed={authorizeConnection && authorizeConnection.channel !== 'web'
            ? { platform: authorizeConnection.channel, appId: authorizeConnection.connectionKey, robotCode: boundRobotCode }
            : undefined}
          onSkip={() => {
            setAuthorizeConnection(null);
            setState((current) => finishColleagueAuthorization(current, false));
          }}
          onConfirm={async ({ platform, appId, appSecret, robotCode }) => {
            await api.bindConnection(authorizeColleague, platform, { appId, appSecret, robotCode });
            setAuthorizeConnection(null);
            setState((current) => finishColleagueAuthorization(current, true));
            await refreshColleague(authorizeColleague.id).catch((error: unknown) => setActionError(errorMessage(error)));
          }}
        />
      ) : null}
      {employeeExists ? (
        <JiuwenMateDialog
          onClose={() => setEmployeeExists(false)}
          testId="jiuwenmate-employee-exists-dialog"
          footer={
            <button
              type="button"
              className="jiuwenmate-dark-button"
              onClick={() => setEmployeeExists(false)}
              data-testid="jiuwenmate-employee-exists-confirm"
            >
              {t('jiuwenmate.common.confirm')}
            </button>
          }
        >
          <p className="jiuwenmate-dialog__message">{t('jiuwenmate.create.employeeExists')}</p>
        </JiuwenMateDialog>
      ) : null}
      {authorizeColleague && state.authorizePlatform === 'welink' && !hasOverlayPage ? (
        <WelinkOauthDialog
          configId={authorizeColleague.configId}
          onSkip={() => setState((current) => finishColleagueAuthorization(current, false))}
          onBound={() => {
            setState((current) => finishColleagueAuthorization(current, true));
            void refreshColleague(authorizeColleague.id).catch((error: unknown) => setActionError(errorMessage(error)));
          }}
        />
      ) : null}
      {pendingConfirm?.kind === 'delete' ? (
        <ColleagueDeleteDialog
          name={pendingConfirm.colleague.name}
          onCancel={() => setPendingConfirm(null)}
          onConfirm={(mode) => void confirmDelete(pendingConfirm.colleague, mode)}
        />
      ) : null}
      {pendingConfirm && pendingConfirm.kind !== 'delete' ? (
        <JiuwenMateConfirmDialog
          title={pendingConfirm.kind === 'unbind' ? t('jiuwenmate.profile.removeConnection') : t('jiuwenmate.office.disable')}
          warning={
            pendingConfirm.kind === 'unbind'
              ? t('jiuwenmate.profile.removeConnectionWarning')
              : t('jiuwenmate.office.disableWarning')
          }
          message={
            <>
              {pendingConfirm.kind === 'unbind'
                ? t('jiuwenmate.profile.removeConnectionConfirm', {
                    platform: t(`jiuwenmate.im.${pendingConfirm.connection.channel}`),
                    app: pendingConfirm.connection.connectionKey,
                  })
                : t('jiuwenmate.office.disableConfirm')}
              <strong>{pendingConfirm.colleague.name}</strong>
            </>
          }
          onCancel={() => setPendingConfirm(null)}
          onConfirm={() => void confirmPending()}
        />
      ) : null}
    </div>
    </WebUISlotProvider>
  );
}
