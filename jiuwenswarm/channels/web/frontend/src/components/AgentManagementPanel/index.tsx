import { isEnterprise } from '../../edition';
import { useEnterpriseContext } from '../../services/enterpriseContext';
import { canUploadLocalExpert } from '../SkillPanel/skillPanelUtils';
import { InstallationFilterSelect, matchesInstallation, type InstallationFilter } from '../marketplace/InstallationFilterSelect';
import { CatalogCacheNotice } from '../marketplace/CatalogCacheNotice';
import { catalogAwaitingItems, scheduleCatalogRefresh, catalogScope, withCatalogCache, catalogCacheOf } from '../../features/catalogCache';
import { ChevronDown } from 'lucide-react';
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { CatalogPage } from './CatalogPage';
import { AgentEditor } from './AgentEditor';
import { DefinitionDetailPage } from './DefinitionDetailPage';
import { AgentGroupEditor } from './AgentGroupEditor';
import { AgentGroupDetailPage } from './AgentGroupDetailPage';
import { DefinitionUploadDialog } from './AgentGroupUploadDialog';
import { GroupCatalogPage } from './GroupCatalogPage';
import { PendingConnectorModals, usePendingConnectorFlow } from '../ConnectorMarket/usePendingConnectorFlow';
import { useConnectorStore } from '../../stores/connectorStore';
import { useSessionStore } from '../../stores/sessionStore';
import { seedAgentCatalog } from '../../stores/agentCatalogStore';
import { seedSelectedAgentGroup } from '../../stores/agentGroupCatalogSeed';
import {
  AgentInstallPendingError,
  AgentManagementError,
  advancePendingInstallQueue,
  createAgentGroupManagementClient,
  deriveAgentGroupId,
  deriveAgentId,
  createPendingInstallQueue,
  createAgentManagementClient,
  type AgentFileContent,
  enqueuePendingInstall,
  extractPendingConnectors,
  type AgentCatalogItem,
  type AgentDetail,
  type AgentDraft,
  type AgentGroupCatalogItem,
  type AgentGroupDetail,
  type AgentGroupDraft,
  type AgentGroupMember,
  type AgentGroupManagementClient,
  type AgentManagementClient,
  type DefinitionFileEntry,
  type McpOption,
  type PendingInstallJob,
  type PendingInstallQueue,
  type SkillOption,
  type SkillListOptions,
  type RequestStatus,
  type InstallOutcome,
  isUncertainInstallError,
  isUncertainTransportCode,
  agentManagementReducer,
  buildCatalogViewModel,
  buildGroupCatalogViewModel,
  collectCategories,
  describeMemberSyncTargets,
  groupDetailToDraft,
  initialAgentManagementState,
  isPreviewableFile,
  mergeAgentDetailWithCatalog,
  mergeAgentGroupDetailWithCatalog,
} from '../../features/agentManagement';
import { agentAccessDeniedCopyKey } from '../../features/agentManagement/accessDenied';
import { clearAgentGroupUnavailable } from '../../features/agentManagement/agentGroupAvailability';
import { assetIssueKeyForKind, discardAssetPackage, importAssetFromPath } from '../../features/assetTransfer';
import { AGENT_TAG_OPTIONS } from '../../features/agentManagement/tagOptions';
import { AGENT_CUSTOM_TAG_MAX_LENGTH } from '../../features/agentManagement/limits';
import { findDefaultDefinitionFile } from './DefinitionFilePreview';
import './agentManagement.css';
import { equipmentListFilter } from '../../features/equipmentMarketplace';
import { Button, CategoryTabs, CloseButton, Dialog, PageHeader, PageToolbarSearch, Tabs, toast } from '../ui';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { webRequest } from '../../services/webClient';

type PanelView = 'catalog' | 'teams' | 'mine' | 'detail' | 'group-detail' | 'create' | 'group-create';

type AgentManagementPanelProps = {
  isActive?: boolean;
  onUseAgent?: (id: string) => void;
  onUsePrompt?: (id: string, prompt: string) => void;
  onCreateViaChat?: () => void;
  onUseAgentGroup?: (id: string) => void;
  onUseGroupPrompt?: (id: string, prompt: string) => void;
  onCreateGroupViaChat?: () => void;
  navigationRequest?: {
    target: 'agent' | 'group';
    requestId: number;
  } | null;
  onViewChange?: (view: PanelView) => void;
};

const EMPTY_DRAFT: AgentDraft = {
  id: '',
  name: '',
  description: '',
  persona: '',
  tagIds: [],
  customTags: [],
  skillRefs: [],
  mcpRefs: [],
  suggestedPrompts: [],
  useExternalHarness: false,
  externalHarnessProvider: 'claudecode',
  externalHarnessConfig: {},
  runtimePassthrough: null,
};

const EMPTY_GROUP_DRAFT: AgentGroupDraft = {
  id: '',
  name: '',
  description: '',
  persona: '',
  category: '',
  tagIds: [],
  customTags: [],
  leaderId: '',
  memberIds: [],
  skillRefs: [],
  suggestedPrompts: [],
};

const EMPTY_GROUP_MEMBERS: readonly AgentGroupMember[] = [];

function detailToDraft(detail: AgentDetail): AgentDraft {
  const presetIds = new Set<string>(AGENT_TAG_OPTIONS.map((option) => option.id));
  const harnessTagLabels = new Set(['三方Harness', 'External Harness']);
  const tagIds = detail.tags
    .map((tag) => tag.id)
    .filter((id): id is string => presetIds.has(id));
  const customTags = detail.tags
    .filter((tag) => !presetIds.has(tag.id) && !harnessTagLabels.has(tag.label) && !harnessTagLabels.has(tag.id))
    .map((tag) => tag.label);
  const provider = detail.runtime?.provider_name;
  const useExternalHarness = provider === 'claudecode' || provider === 'codex';
  return {
    id: detail.id,
    name: detail.displayName,
    description: detail.description,
    persona: detail.persona,
    tagIds,
    customTags,
    skillRefs: detail.skills.map((skill) => skill.id),
    mcpRefs: useExternalHarness ? [] : detail.mcps.map((mcp) => mcp.id),
    suggestedPrompts: detail.suggestedPrompts,
    useExternalHarness,
    externalHarnessProvider: provider === 'codex' ? 'codex' : 'claudecode',
    externalHarnessConfig: detail.runtime?.config ? { ...detail.runtime.config } : {},
    // 未识别 provider：编辑器无法回填，记录待透传，保存时省略 runtime 键
    // （后端按保留旧配置处理）——绝不退化为显式 null 清空
    runtimePassthrough: detail.runtime && !useExternalHarness ? { ...detail.runtime } : null,
  };
}

function getErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message.trim()) {
    return error.message.trim();
  }
  if (error && typeof error === 'object' && 'payload' in error) {
    const payload = (error as { payload?: unknown }).payload;
    if (payload && typeof payload === 'object') {
      const apiError = (payload as { error?: unknown }).error;
      if (typeof apiError === 'string' && apiError.trim()) {
        return apiError.trim();
      }
    }
  }
  return fallback;
}

function getFriendlyErrorMessage(
  error: unknown,
  fallback: string,
  translate: (key: string, options?: Record<string, unknown>) => string,
  resolveAgentDisplayName?: (id: string) => string | undefined,
): string {
  const message = typeof error === 'string' ? error : getErrorMessage(error, fallback);
  const code =
    error && typeof error === 'object' && 'code' in error ? String((error as { code?: unknown }).code || '') : '';
  // 后端 not-found 消息只带包 id，用户认不出 uuid：能解析出展示名就点名道姓
  const describeMissingAgent = (rawId: string | undefined): string => {
    const id = rawId?.trim();
    const name = id ? resolveAgentDisplayName?.(id) : undefined;
    return name
      ? translate('agentManagement.group.states.memberDeleted', { name })
      : translate('agentManagement.group.states.memberUnavailable');
  };
  if (code === 'agent_detail_empty') return translate('agentManagement.states.detailError');
  if (code === 'pod_start_timeout') return translate('experts.podStartTimeout');
  const normalizedMessage = message.trim();
  if (agentAccessDeniedCopyKey(normalizedMessage)) {
    return translate('agentManagement.states.agentAccessDenied');
  }
  if (code === 'REQUEST_TIMEOUT') return translate('network.requestTimeout');
  if (code === 'WS_NOT_READY') return translate('network.connectionUnavailable');
  if (code === 'WS_DISCONNECTED') return translate('network.connectionClosed');
  if (code === 'REQUEST_ABORTED') return translate('network.requestAborted');
  if (code === 'AGENT_GROUP_DUPLICATE') return translate('agentManagement.group.states.duplicateName');
  if (error instanceof AgentManagementError) {
    const payload = error.payload as { detail_key?: string; pending_connectors?: string[] } | undefined;
    const key = 'agentManagement.group.states.connectorsPending';
    if (code === 'AGENT_GROUP_CONNECTORS_PENDING' || payload?.detail_key === key) {
      const pending = payload?.pending_connectors;
      if (Array.isArray(pending) && pending.length) return translate(key, { connectors: pending.join(', ') });
    }
  }
  if (code === 'AGENT_GROUP_MEMBER_NOT_FOUND') {
    return describeMissingAgent(
      /^(?:leader|member) agent_template not found:\s*(.+)$/i.exec(normalizedMessage)?.[1],
    );
  }
  if (code === 'AGENT_GROUP_TEMPLATE_INVALID' || code === 'AGENT_GROUP_MEMBER_INCOMPATIBLE' || code === 'AGENT_GROUP_MEMBER_AGENT_MD') {
    return translate('agentManagement.group.states.memberUnavailable');
  }
  if (code === 'AGENT_GROUP_LEADER_REQUIRED' || code === 'AGENT_GROUP_MEMBERS_REQUIRED' || code === 'AGENT_GROUP_MEMBER_INVALID' || code === 'AGENT_GROUP_LEADER_MEMBER_CONFLICT' || code === 'AGENT_GROUP_MEMBER_RESERVED' || code === 'AGENT_GROUP_MEMBER_DUPLICATE') {
    return translate('agentManagement.group.states.membersInvalid');
  }
  if (code === 'AGENT_GROUP_NAME_INVALID') return translate('agentManagement.states.formInvalid');
  if (/^agent_template package already exists in (?:local|built_in|resources):/i.test(normalizedMessage)) {
    return translate('agentManagement.states.duplicateName');
  }
  if (/^agent_group package already exists in (?:local|built_in|resources):/i.test(normalizedMessage)) {
    return translate('agentManagement.group.states.duplicateName');
  }
  if (/^agent_group package not found:/i.test(normalizedMessage)) {
    return translate('agentManagement.group.states.unavailable');
  }
  if (/^agent_group package (?:missing\/corrupt manifest\.json|wrong package_type|conflict):/i.test(normalizedMessage)) {
    return translate('agentManagement.group.states.definitionUnavailable');
  }
  if (/^(?:agent_group manifest|AgentGroup|AgentTemplate|agent directory not found:|shared skill |failed to extract archive|archive )/i.test(normalizedMessage)) {
    return translate('agentManagement.group.states.packageValidationError', { reason: normalizedMessage });
  }
  if (/^(?:missing or invalid leaderId|missing or invalid memberIds|invalid memberId|leaderId must not appear|duplicate memberId|memberId 'leader')/i.test(normalizedMessage)) {
    return translate('agentManagement.group.states.membersInvalid');
  }
  const legacyMissingAgent = /^(?:leader|member) agent_template not found:\s*(.+)$/i.exec(normalizedMessage)?.[1];
  if (legacyMissingAgent) return describeMissingAgent(legacyMissingAgent);
  if (/^(?:leader|member) agent_template (?:is invalid|is Team-compatible)/i.test(normalizedMessage)) {
    return translate('agentManagement.group.states.memberUnavailable');
  }
  if (/(?:agent_template|agent_group|plugin) skill dir must be package-relative/i.test(normalizedMessage)) {
    return translate('agentManagement.states.uploadSkillPathNotRelative');
  }
  if (/^agent_template package not found:/i.test(normalizedMessage)) {
    return translate('agentManagement.states.agentUnavailable');
  }
  if (/^agent_template package (?:wrong package_type|conflict):/i.test(normalizedMessage)) {
    return translate('agentManagement.states.agentDefinitionUnavailable');
  }
  if (/^(?:skill not found:|invalid skill name:|missing or invalid skills$)/i.test(normalizedMessage)) {
    return translate('agentManagement.states.skillUnavailable');
  }
  if (/^(?:mcp .* not found|invalid mcp name:|missing or invalid mcps$)/i.test(normalizedMessage)) {
    return translate('agentManagement.states.mcpUnavailable');
  }
  if (/^symbolic links are not allowed in package:/i.test(normalizedMessage)) {
    return translate('agentManagement.states.packageSymlinkRejected');
  }
  if (/^(?:invalid quick input:|missing or invalid quickInputs$)/i.test(normalizedMessage)) {
    return translate('agentManagement.states.promptInvalid');
  }
  if (/^(?:invalid tag|missing or invalid tags$)/i.test(normalizedMessage)) {
    return translate('agentManagement.states.tagInvalid');
  }
  const invalidField = /^missing or invalid (name|description|persona)$/i.exec(normalizedMessage)?.[1];
  if (invalidField) return translate(`agentManagement.form.errors.${invalidField}Required`);
  if (/^invalid params$/i.test(normalizedMessage)) {
    return translate('agentManagement.states.formInvalid');
  }
  if (/^file not found:/i.test(normalizedMessage)) {
    return translate('agentManagement.files.fileUnavailable');
  }
  if (/^file too large:/i.test(normalizedMessage)) {
    return translate('agentManagement.files.fileTooLarge');
  }
  if (/^file not previewable:/i.test(normalizedMessage)) {
    return translate('agentManagement.files.notPreviewable');
  }
  const connector = /^connector not connected:\s*(.+)$/i.exec(normalizedMessage)?.[1];
  if (connector) return translate('agentManagement.states.connectorUnavailableNamed', { connector });
  return fallback;
}

export function AgentManagementPanel({
  isActive = true,
  onUseAgent,
  onUsePrompt,
  onCreateViaChat,
  onUseAgentGroup,
  onUseGroupPrompt,
  onCreateGroupViaChat,
  navigationRequest,
  onViewChange,
}: AgentManagementPanelProps) {
  const { t } = useTranslation();
  const enterpriseContext = useEnterpriseContext();
  const showUploadCreate = !isEnterprise()
    || canUploadLocalExpert(true, enterpriseContext?.selected?.allow_local_expert_upload);
  const client = useMemo<AgentManagementClient>(() => createAgentManagementClient(), []);
  const groupClient = useMemo<AgentGroupManagementClient>(() => createAgentGroupManagementClient(), []);
  const [state, dispatch] = useReducer(agentManagementReducer, initialAgentManagementState);
  const [view, setView] = useState<PanelView>('catalog');
  useEffect(() => {
    onViewChange?.(view);
  }, [view, onViewChange]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [groupSelectedId, setGroupSelectedId] = useState<string | null>(null);
  const [mineKind, setMineKind] = useState<'agent' | 'group'>('agent');
  const [detailTab, setDetailTab] = useState<'content' | 'files'>('content');
  const [query, setQuery] = useState('');
  const [mineQuery, setMineQuery] = useState('');
  const [category, setCategory] = useState('');
  const [groupCategory, setGroupCategory] = useState('');
  const [groupCatalogQuery, setGroupCatalogQuery] = useState('');
  const [groupMineQuery, setGroupMineQuery] = useState('');
  const [busyIds, setBusyIds] = useState<ReadonlySet<string>>(() => new Set());
  const [catalogPodStarting, setCatalogPodStarting] = useState(false);
  const [busySkillId, setBusySkillId] = useState<string | null>(null);
  const [detailOrigin, setDetailOrigin] = useState<'catalog' | 'mine'>('catalog');
  const [groupDetailOrigin, setGroupDetailOrigin] = useState<'teams' | 'mine'>('teams');
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [actionNoticeError, setActionNoticeError] = useState(false);
  const [groupRuntimeNotice, setGroupRuntimeNotice] = useState<string | null>(null);
  const [connectorFlowId, setConnectorFlowId] = useState<string | null>(null);
  const [pendingInstallQueue, setPendingInstallQueue] = useState<PendingInstallQueue>(() =>
    createPendingInstallQueue(),
  );
  const [draft, setDraft] = useState<AgentDraft>(EMPTY_DRAFT);
  const initialAgentDraft = useRef(EMPTY_DRAFT);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [createMenuOpen, setCreateMenuOpen] = useState(false);
  const [uploadDialogOpen, setUploadDialogOpen] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [mcpOptions, setMcpOptions] = useState<McpOption[]>([]);
  const [mcpStatus, setMcpStatus] = useState<RequestStatus>('idle');
  const catalogRef = useRef<AgentCatalogItem[]>(state.catalog);
  const [groupCatalog, setGroupCatalog] = useState<AgentGroupCatalogItem[]>([]);
  const [groupCatalogStatus, setGroupCatalogStatus] = useState<RequestStatus>('idle');
  const [groupCatalogError, setGroupCatalogError] = useState<string | null>(null);
  const [groupMine, setGroupMine] = useState<AgentGroupCatalogItem[]>([]);
  const [groupMineStatus, setGroupMineStatus] = useState<RequestStatus>('idle');
  const [groupMineError, setGroupMineError] = useState<string | null>(null);
  const [groupDetail, setGroupDetail] = useState<AgentGroupDetail | null>(null);
  const [groupDetailStatus, setGroupDetailStatus] = useState<RequestStatus>('idle');
  const [groupDetailError, setGroupDetailError] = useState<string | null>(null);
  const [groupDetailTab, setGroupDetailTab] = useState<'content' | 'files'>('content');
  const [groupFiles, setGroupFiles] = useState<DefinitionFileEntry[]>([]);
  const [groupFilesStatus, setGroupFilesStatus] = useState<RequestStatus>('idle');
  const [groupFilesError, setGroupFilesError] = useState<string | null>(null);
  const [groupSelectedFilePath, setGroupSelectedFilePath] = useState<string | null>(null);
  const [groupFileContent, setGroupFileContent] = useState<AgentFileContent | null>(null);
  const [groupFileStatus, setGroupFileStatus] = useState<RequestStatus>('idle');
  const [groupFileError, setGroupFileError] = useState<string | null>(null);
  const [groupDraft, setGroupDraft] = useState<AgentGroupDraft>(EMPTY_GROUP_DRAFT);
  const [groupEditingId, setGroupEditingId] = useState<string | null>(null);
  const [pendingMemberSync, setPendingMemberSync] = useState<string[] | null>(null);
  const groupEditDetailRef = useRef<AgentGroupDetail | null>(null);
  const [groupSaving, setGroupSaving] = useState(false);
  const [groupCreateError, setGroupCreateError] = useState<string | null>(null);
  const [groupUploadDialogOpen, setGroupUploadDialogOpen] = useState(false);
  const [groupUploadError, setGroupUploadError] = useState<string | null>(null);
  const [pendingUninstallGroup, setPendingUninstallGroup] = useState<{ id: string; name: string } | null>(null);
  const [pendingDeleteAgent, setPendingDeleteAgent] = useState<{ id: string; name: string } | null>(null);
  const [pendingUninstallAgent, setPendingUninstallAgent] = useState<{ id: string; name: string } | null>(null);
  const catalogRevisionRef = useRef(0);
  const skillsRevisionRef = useRef(0);
  const panelMountedRef = useRef(false);
  const panelPrevActiveRef = useRef(false);
  const detailRevisionRef = useRef(0);
  const filesRevisionRef = useRef(0);
  const fileRevisionRef = useRef(0);
  const groupCatalogRef = useRef<AgentGroupCatalogItem[]>([]);
  const groupMineRef = useRef<AgentGroupCatalogItem[]>([]);
  const groupCatalogRevisionRef = useRef(0);
  const groupMineRevisionRef = useRef(0);
  const catalogSearchActiveRef = useRef(false);
  const catalogQueryRef = useRef('');
  const groupCatalogSearchActiveRef = useRef(false);
  const groupDetailRevisionRef = useRef(0);
  const groupFilesRevisionRef = useRef(0);
  const groupFileRevisionRef = useRef(0);
  const lastNavigationRequestIdRef = useRef<number | null>(null);
  const actionNoticeTimerRef = useRef<number | null>(null);
  const pendingInstallQueueRef = useRef(pendingInstallQueue);
  const reconnectFlowTargetRef = useRef<string | null>(null);
  const connectorError = useConnectorStore((state) => state.error);
  const clearConnectorError = useConnectorStore((state) => state.clearError);
  useEffect(() => {
    const request = navigationRequest;
    if (!request || request.requestId === lastNavigationRequestIdRef.current) return;
    lastNavigationRequestIdRef.current = request.requestId;
    setCreateMenuOpen(false);
    setActionNotice(null);
    setView('mine');
    setMineKind(request.target);
    if (request.target === 'group') {
      setGroupMineQuery('');
    } else {
      setMineQuery('');
    }
  }, [navigationRequest]);
  const formatActionError = useCallback(
    (
      error: unknown,
      fallback: string,
      resolveAgentDisplayName?: (id: string) => string | undefined,
    ) => getFriendlyErrorMessage(error, fallback, t, resolveAgentDisplayName),
    [t],
  );
  const showActionNotice = useCallback((notice: string, isError = false) => {
    if (actionNoticeTimerRef.current !== null) {
      window.clearTimeout(actionNoticeTimerRef.current);
    }
    setActionNotice(notice);
    setActionNoticeError(isError);
    actionNoticeTimerRef.current = window.setTimeout(() => {
      setActionNotice(current => (current === notice ? null : current));
      actionNoticeTimerRef.current = null;
    }, 3000);
  }, []);
  const showActionError = useCallback((message: string, options: { inline?: boolean } = {}) => {
    // 与成功提示同角落（右上），报错不再出现在顶部居中/底部内联两处
    toast.open({ id: 'agent-management-action-error', content: message, variant: 'error', position: 'right' });
    if (options.inline !== false) {
      showActionNotice(message, true);
    }
  }, [showActionNotice]);
  const showActionSuccess = useCallback((message: string) => {
    toast.open({
      id: 'agent-management-action-success',
      content: message,
      variant: 'success',
      position: 'right',
      // Match the established resource-action success toast surface (skill
      // install/uninstall, settings save): light-green semantic background.
      style: { backgroundColor: 'var(--color-feedback-success-toast)' },
      testId: 'agent-management-action-notice',
      dataVariant: 'success',
    });
  }, []);
  const markBusy = useCallback((id: string) => {
    setBusyIds((current) => {
      if (current.has(id)) return current;
      const next = new Set(current);
      next.add(id);
      return next;
    });
  }, []);
  const clearBusy = useCallback((id: string) => {
    setBusyIds((current) => {
      if (!current.has(id)) return current;
      const next = new Set(current);
      next.delete(id);
      return next;
    });
  }, []);
  const updatePendingInstallQueue = useCallback(
    (update: (queue: PendingInstallQueue) => PendingInstallQueue) => {
      const next = update(pendingInstallQueueRef.current);
      if (next === pendingInstallQueueRef.current) return next;
      pendingInstallQueueRef.current = next;
      setPendingInstallQueue(next);
      return next;
    },
    [],
  );

  const [installationFilter, setInstallationFilter] = useState<InstallationFilter>('all');
  const [groupInstallationFilter, setGroupInstallationFilter] = useState<InstallationFilter>('all');
  // 分类页签从广场可见目录（builtin+hub）动态统计（对齐插件广场）：后端 category 是
  // manifest/Hub 自由字符串，写死枚举会导致大部分条目归不进任何页签（#5902）。
  // 统计集合必须与列表可见集合一致——state.catalog 还含"我的"（local）条目，
  // 否则本地专家的自定义分类会生成一个点进去为空的页签（#5902 回归）。
  // 市场有几个分类就出几个页签，不截断、不自建 "Other" 聚合类型。
  const plazaCatalog = useMemo(
    () => state.catalog.filter((item) => item.source === 'builtin' || item.source === 'hub'),
    [state.catalog],
  );
  const categories = useMemo(
    () => collectCategories(plazaCatalog.map((item) => item.category)),
    [plazaCatalog],
  );
  useEffect(() => {
    if (state.catalogStatus === 'success' && category && !categories.includes(category)) setCategory('');
  }, [categories, category, state.catalogStatus]);
  // 组目录侧 groupCatalog 已是 builtin+hub（buildGroupCatalogViewModel 在 catalog 作用域过滤），
  // 直接统计全部分类，保持与市场一致。
  const groupCategories = useMemo(
    () => collectCategories(groupCatalog.map((item) => item.category)),
    [groupCatalog],
  );
  const catalogView = useMemo(
    () =>
      buildCatalogViewModel(
        state.catalog.filter((item) => matchesInstallation(item.installed, installationFilter)),
        {
          scope: 'catalog',
          category,
          // Marketplace results are already filtered by Hub. Reapplying a
          // client-side substring filter would discard name/tag matches.
          query: '',
        },
      ),
    [state.catalog, category, installationFilter],

  );
  const mineView = useMemo(
    () =>
      buildCatalogViewModel(state.mineCatalog.filter(item => matchesInstallation(item.installed, installationFilter)), {
        scope: 'mine',
        category: '',
        query: mineQuery,
      }),
    [state.mineCatalog, mineQuery, installationFilter],
  );
  const groupCatalogView = useMemo(
    () =>
      buildGroupCatalogViewModel(groupCatalog, {
        scope: 'catalog',
        category: groupCategory,
        query: '',
        installation: groupInstallationFilter,
      }),
    [groupCatalog, groupCategory, groupInstallationFilter],
  );
  const groupMineView = useMemo(
    () => buildGroupCatalogViewModel(groupMine, {
      scope: 'mine',
      category: '',
      query: groupMineQuery,
      installation: groupInstallationFilter,
    }),
    [groupMine, groupMineQuery, groupInstallationFilter],
  );

  // An install may finish after the user has changed the search or opened a detail page.
  useEffect(() => {
    const inPlaza = view === 'catalog' || (view === 'detail' && detailOrigin === 'catalog');
    catalogQueryRef.current = inPlaza ? query.trim() : '';
  }, [detailOrigin, query, view]);

  const loadCatalog = useCallback(async (options: { includeTeamCompatibility?: boolean } = {}) => {
    const searchQuery = options.includeTeamCompatibility ? '' : catalogQueryRef.current;
    const revision = ++catalogRevisionRef.current;
    const requestScope = catalogScope();
    if (options.includeTeamCompatibility) dispatch({ type: 'catalog.compatibility.loading' });
    setCatalogPodStarting(false);
    dispatch({ type: 'catalog.loading' });
    try {
      const compatibilityOptions = options.includeTeamCompatibility
        ? { includeTeamCompatibility: true }
        : {};
      const onPodStarting = () => {
        if (revision === catalogRevisionRef.current) setCatalogPodStarting(true);
      };
      const [marketplaceCatalog, mineCatalog] = await Promise.all([
        client.listCatalog({
          filter: equipmentListFilter('agent', 'catalog'),
          ...compatibilityOptions,
          ...(searchQuery ? { query: searchQuery } : {}),
          onPodStarting,
        }),
        client.listCatalog({
          filter: equipmentListFilter('agent', 'mine'),
          ...compatibilityOptions,
          onPodStarting,
        }),
      ]);
      if (requestScope !== catalogScope() || revision !== catalogRevisionRef.current) return;
      const cache = scheduleCatalogRefresh('agent-catalog', marketplaceCatalog.cache, () => { void loadCatalog(options); }, () => catalogRevisionRef.current === revision);
      // Keep all installed experts for lookups, but trust server-side matches during a search.
      const lookupCatalog = Array.from(
        new Map([...mineCatalog, ...marketplaceCatalog].map(item => [item.id, item])).values(),
      );
      const catalog = withCatalogCache(searchQuery ? marketplaceCatalog : lookupCatalog, cache);
      catalogRef.current = lookupCatalog;
      setCatalogPodStarting(false);
      if (options.includeTeamCompatibility) dispatch({ type: 'catalog.compatibility.loaded' });
      // 回填共享目录缓存：聊天输入区的专家 tag 依赖它首帧解析 displayName/头像。
      if (!searchQuery) seedAgentCatalog(lookupCatalog);
      dispatch({ type: 'catalog.loaded', catalog, mineCatalog });
    } catch (error) {
      if (revision !== catalogRevisionRef.current) return;
      const message = formatActionError(error, t('agentManagement.states.loadError'));
      if (options.includeTeamCompatibility) dispatch({ type: 'catalog.compatibility.error', message });
      dispatch({ type: 'catalog.error', message });
    }
  }, [client, formatActionError, t]);

  const loadGroups = useCallback(async (scope: 'catalog' | 'mine', query = '') => {
    const revisionRef = scope === 'catalog' ? groupCatalogRevisionRef : groupMineRevisionRef;
    const setStatus = scope === 'catalog' ? setGroupCatalogStatus : setGroupMineStatus;
    const setError = scope === 'catalog' ? setGroupCatalogError : setGroupMineError;
    const setItems = scope === 'catalog' ? setGroupCatalog : setGroupMine;
    const listRef = scope === 'catalog' ? groupCatalogRef : groupMineRef;
    const revision = ++revisionRef.current;
    setStatus('loading');
    setError(null);
    try {
      const groups = await groupClient.listGroups({
        filter: scope === 'catalog' ? 'builtin+hub' : 'local',
        ...(scope === 'catalog' && !query ? { cache_mode: 'prefer_cache' } : {}),
        ...(scope === 'catalog' && query ? { query } : {}),
      });
      if (revision !== revisionRef.current) return;
      if (scope === 'catalog') {
        scheduleCatalogRefresh('agent-group-catalog', catalogCacheOf(groups),
          () => { void loadGroups('catalog', query); }, () => groupCatalogRevisionRef.current === revision);
      }
      listRef.current = groups;
      setItems(groups);
      setStatus('success');
    } catch (error) {
      if (revision !== revisionRef.current) return;
      setStatus('error');
      setError(formatActionError(error, t('agentManagement.group.states.loadError')));
    }
  }, [formatActionError, groupClient, t]);

  const loadSkills = useCallback(async (options: SkillListOptions = {}) => {
    const revision = ++skillsRevisionRef.current;
    dispatch({ type: 'skills.loading' });
    try {
      const skills = await client.listSkillOptions(
        options.includeTeamMarketplace
          ? {
              ...options,
              onTeamMarketplaceLoaded: (marketplaceSkills, cache) => {
                if (revision !== skillsRevisionRef.current) return;
                scheduleCatalogRefresh(
                  'agent-team-skill-marketplace',
                  cache,
                  () => { void loadSkills(options); },
                  () => skillsRevisionRef.current === revision,
                );
                dispatch({ type: 'skills.loaded', options: marketplaceSkills });
              },
            }
          : options,
      );
      if (revision !== skillsRevisionRef.current) return;
      dispatch({ type: 'skills.loaded', options: skills });
    } catch {
      if (revision !== skillsRevisionRef.current) return;
      dispatch({ type: 'skills.error' });
    }
  }, [client]);

  const loadMcps = useCallback(async () => {
    setMcpStatus('loading');
    try {
      const options = await client.listMcpOptions();
      setMcpOptions(options);
      setMcpStatus('success');
    } catch {
      setMcpStatus('error');
    }
  }, [client]);

  const handleInstallSkill = useCallback(
    async (skill: SkillOption, onError: (message: string) => void) => {
      setBusySkillId(skill.id);
      try {
        await client.installSkill(skill);
        await loadSkills(view === 'group-create' ? { includeTeamMarketplace: true } : {});
      } catch (error) {
        if (error && typeof error === 'object' && 'code' in error && error.code === 'skill_install_cancelled') return;
        onError(formatActionError(error, t('agentManagement.states.actionError')));
      } finally {
        setBusySkillId(null);
      }
    },
    [client, formatActionError, loadSkills, t, view],
  );

  // 切换到专家页面时刷新目录（面板常驻挂载、切走仅隐藏，聊天里新建的专家
  // 不会主动通知前端），沿用 SkillPanel 的激活转换检测；首次挂载也走此入口，
  // 避免与旧的 mount-only 请求重复。
  useEffect(() => {
    const prevIsActive = panelPrevActiveRef.current;
    const isInitialMount = !panelMountedRef.current;
    panelMountedRef.current = true;
    if (!isActive && prevIsActive && (view === 'create' || view === 'group-create')) {
      setView('mine');
      setMineKind(view === 'group-create' ? 'group' : 'agent');
      if (view === 'group-create') {
        setGroupEditingId(null);
        groupEditDetailRef.current = null;
        // 成员同步确认框一并关闭：groupEditingId 已清，陈旧确认会落进创建分支误报重名
        setPendingMemberSync(null);
      }
    }
    if (isActive && (!prevIsActive || isInitialMount)) {
      void loadCatalog(view === 'group-create' ? { includeTeamCompatibility: true } : {});
    }
    panelPrevActiveRef.current = isActive;
  }, [isActive, loadCatalog, view]);

  useEffect(() => {
    if (view === 'teams') void loadGroups('catalog');
    if (view === 'mine' && mineKind === 'group') void loadGroups('mine');
  }, [loadGroups, mineKind, view]);

  useEffect(() => {
    if (!isActive || view !== 'catalog') return;
    const searchQuery = query.trim();
    if (!searchQuery) {
      if (catalogSearchActiveRef.current) {
        catalogSearchActiveRef.current = false;
        void loadCatalog();
      }
      return;
    }
    catalogSearchActiveRef.current = true;
    const timer = window.setTimeout(() => {
      void loadCatalog();
    }, 500);
    return () => window.clearTimeout(timer);
  }, [isActive, loadCatalog, query, view]);

  useEffect(() => {
    if (!isActive || view !== 'teams') return;
    const searchQuery = groupCatalogQuery.trim();
    if (!searchQuery) {
      if (groupCatalogSearchActiveRef.current) {
        groupCatalogSearchActiveRef.current = false;
        void loadGroups('catalog');
      }
      return;
    }
    groupCatalogSearchActiveRef.current = true;
    const timer = window.setTimeout(() => {
      void loadGroups('catalog', searchQuery);
    }, 500);
    return () => window.clearTimeout(timer);
  }, [groupCatalogQuery, isActive, loadGroups, view]);

  useEffect(() => {
    return () => {
      catalogRevisionRef.current++;
      if (actionNoticeTimerRef.current !== null) {
        window.clearTimeout(actionNoticeTimerRef.current);
      }
    };
  }, []);

  const openDetail = useCallback(
    async (id: string) => {
      const revision = ++detailRevisionRef.current;
      if (view !== 'detail') {
        setDetailOrigin(view === 'mine' ? 'mine' : 'catalog');
      }
      setActionNotice(null);
      setSelectedId(id);
      setDetailTab('content');
      setView('detail');
      filesRevisionRef.current += 1;
      fileRevisionRef.current += 1;
      dispatch({ type: 'detail.loading' });
      try {
        const detail = await client.getDefinition(id);
        if (revision !== detailRevisionRef.current) return;
        dispatch({
          type: 'detail.loaded',
          detail: mergeAgentDetailWithCatalog(
            detail,
            catalogRef.current.find((item) => item.id === id),
          ),
        });
      } catch (error) {
        if (revision !== detailRevisionRef.current) return;
        const payload = error instanceof AgentManagementError ? error.payload as { code?: string } | undefined : undefined;
        if (payload?.code === 'HUB_ASSET_NOT_FOUND') {
          void loadCatalog();
          dispatch({ type: 'detail.error', message: t('agentManagement.states.hubAssetChanged') });
        } else {
          dispatch({ type: 'detail.error', message: formatActionError(error, t('agentManagement.states.detailError')) });
        }
      }
    },
    [client, formatActionError, loadCatalog, t, view],
  );

  const loadFiles = useCallback(
    async (id: string): Promise<DefinitionFileEntry[] | null> => {
      const revision = ++filesRevisionRef.current;
      dispatch({ type: 'files.loading' });
      try {
        const files = await client.getDefinitionFiles(id);
        if (revision !== filesRevisionRef.current) return null;
        dispatch({ type: 'files.loaded', files });
        return files;
      } catch (error) {
        if (revision !== filesRevisionRef.current) return null;
        dispatch({ type: 'files.error', message: formatActionError(error, t('agentManagement.files.loadError')) });
        return null;
      }
    },
    [client, formatActionError, t],
  );

  const handleTabChange = (tab: 'content' | 'files') => {
    setDetailTab(tab);
    if (tab === 'files' && selectedId && state.filesStatus === 'idle') {
      void loadFiles(selectedId).then((files) => {
        const defaultFile = files ? findDefaultDefinitionFile(files) : null;
        if (defaultFile) void handleSelectFile(defaultFile);
      });
    }
  };

  const handleSelectFile = async (relativePath: string) => {
    const revision = ++fileRevisionRef.current;
    if (!selectedId || !isPreviewableFile(relativePath)) {
      dispatch({ type: 'file.unsupported', relativePath });
      return;
    }
    dispatch({ type: 'file.loading', relativePath });
    try {
      const content = await client.getDefinitionFile(selectedId, relativePath);
      if (revision !== fileRevisionRef.current || content.relativePath !== relativePath) return;
      dispatch({ type: 'file.loaded', content });
    } catch (error) {
      if (revision !== fileRevisionRef.current) return;
      dispatch({ type: 'file.error', message: formatActionError(error, t('agentManagement.files.readError')) });
    }
  };

  const openGroupDetail = useCallback(
    async (id: string, originOverride?: 'teams' | 'mine') => {
      const revision = ++groupDetailRevisionRef.current;
      // 编辑保存后从 group-create 视图回来，view 推断不出真实来源，由调用方指定
      setGroupDetailOrigin(originOverride ?? (view === 'mine' ? 'mine' : 'teams'));
      setGroupSelectedId(id);
      setGroupDetailTab('content');
      setView('group-detail');
      setActionNotice(null);
      if (actionNoticeTimerRef.current !== null) {
        window.clearTimeout(actionNoticeTimerRef.current);
        actionNoticeTimerRef.current = null;
      }
      groupFilesRevisionRef.current += 1;
      groupFileRevisionRef.current += 1;
      setGroupDetail(null);
      setGroupDetailStatus('loading');
      setGroupDetailError(null);
      setGroupFiles([]);
      setGroupFilesStatus('idle');
      setGroupFilesError(null);
      setGroupSelectedFilePath(null);
      setGroupFileContent(null);
      setGroupFileStatus('idle');
      setGroupFileError(null);
      try {
        const detail = await groupClient.getGroup(id);
        if (revision !== groupDetailRevisionRef.current) return;
        const catalogItem = [...groupCatalogRef.current, ...groupMineRef.current].find(item => item.id === id);
        setGroupDetail(mergeAgentGroupDetailWithCatalog(detail, catalogItem));
        setGroupDetailStatus('success');
      } catch (error) {
        if (revision !== groupDetailRevisionRef.current) return;
        setGroupDetailStatus('error');
        setGroupDetailError(formatActionError(error, t('agentManagement.group.states.detailError')));
      }
    },
    [formatActionError, groupClient, t, view],
  );

  const loadGroupFiles = useCallback(
    async (id: string): Promise<DefinitionFileEntry[] | null> => {
      const revision = ++groupFilesRevisionRef.current;
      setGroupFilesStatus('loading');
      setGroupFilesError(null);
      setGroupFileContent(null);
      setGroupFileStatus('idle');
      try {
        const files = await groupClient.getGroupFiles(id);
        if (revision !== groupFilesRevisionRef.current) return null;
        setGroupFiles(files);
        setGroupFilesStatus('success');
        return files;
      } catch (error) {
        if (revision !== groupFilesRevisionRef.current) return null;
        setGroupFilesStatus('error');
        setGroupFilesError(formatActionError(error, t('agentManagement.group.files.loadError')));
        return null;
      }
    },
    [formatActionError, groupClient, t],
  );

  const handleGroupTabChange = (tab: 'content' | 'files') => {
    setGroupDetailTab(tab);
    if (tab === 'files' && groupSelectedId && groupFilesStatus === 'idle') {
      void loadGroupFiles(groupSelectedId).then(files => {
        const defaultFile = files ? findDefaultDefinitionFile(files) : null;
        if (defaultFile) void handleSelectGroupFile(defaultFile);
      });
    }
  };

  const handleSelectGroupFile = async (relativePath: string) => {
    const revision = ++groupFileRevisionRef.current;
    if (!groupSelectedId || !isPreviewableFile(relativePath)) {
      setGroupSelectedFilePath(relativePath);
      setGroupFileContent(null);
      setGroupFileStatus('success');
      return;
    }
    setGroupSelectedFilePath(relativePath);
    setGroupFileContent(null);
    setGroupFileStatus('loading');
    setGroupFileError(null);
    try {
      const content = await groupClient.getGroupFile(groupSelectedId, relativePath);
      if (revision !== groupFileRevisionRef.current || content.relativePath !== relativePath) return;
      setGroupFileContent(content);
      setGroupFileStatus('success');
    } catch (error) {
      if (revision !== groupFileRevisionRef.current) return;
      setGroupFileStatus('error');
      setGroupFileError(formatActionError(error, t('agentManagement.group.files.readError')));
    }
  };

  const refreshAfterAction = useCallback(
    async (id: string) => {
      await loadCatalog();
      if (selectedId === id && view === 'detail') await openDetail(id);
    },
    [loadCatalog, openDetail, selectedId, view],
  );

  /** 连接续跑装成后收口上传对话框：关窗 + 上传成功提示（与 handleUpload 直接装成同款；
   * 专家上传也可能从团上传窗切 tab 发起，两个窗要一起关）。 */
  const finishUploadSuccess = useCallback(
    (id: string) => {
      setUploadDialogOpen(false);
      setUploadError(null);
      setGroupUploadDialogOpen(false);
      setView('mine');
      showActionSuccess(t('agentManagement.states.uploadSuccess', { id }));
    },
    [showActionSuccess, t],
  );

  /**
   * 连接续跑中安装失败（连接失败或连成后重试安装失败）时收口上传对话框，
   * 窗口保持打开：确定失败回滚导入（#8103 预期），结果未知保留导入，
   * 精确原因写进对话框。
   */
  const failQueuedUploadInstall = useCallback(
    async (job: PendingInstallJob, message: string, uncertain: boolean) => {
      if (!uncertain) {
        try {
          await client.deleteDefinition(job.id);
        } catch { /* best-effort rollback; keep the import for a manual retry */ }
      }
      setUploadError(uncertain ? t('agentManagement.states.installOutcomeUnknown') : message);
      await loadCatalog();
    },
    [client, loadCatalog, t],
  );

  const retryInstallAfterConnect = useCallback(
    async (job: PendingInstallJob) => {
      try {
        await client.installDefinition(job.id);
        if (job.mode === 'group-picker') {
          await loadCatalog({ includeTeamCompatibility: true });
        } else {
          await refreshAfterAction(job.id);
        }
        if (job.origin === 'upload') finishUploadSuccess(job.id);
      } catch (error) {
        const friendly = formatActionError(error, t('agentManagement.states.actionError'));
        showActionError(friendly);
        // 连接成功但重试安装失败：与直接安装失败同款收口——确定失败回滚
        // 导入、结果未知保留，精确原因写进上传对话框（#8103）。
        if (job.origin === 'upload') await failQueuedUploadInstall(job, friendly, isUncertainInstallError(error));
      } finally {
        clearBusy(job.id);
      }
    },
    [
      clearBusy,
      client,
      failQueuedUploadInstall,
      finishUploadSuccess,
      formatActionError,
      loadCatalog,
      refreshAfterAction,
      showActionError,
      t,
    ],
  );

  const refreshAfterReconnect = useCallback(
    async (id: string) => {
      try {
        await refreshAfterAction(id);
      } catch (error) {
        showActionError(formatActionError(error, t('agentManagement.states.actionError')));
      } finally {
        clearBusy(id);
      }
    },
    [clearBusy, refreshAfterAction, showActionError, t],
  );

  const settlePendingInstall = useCallback(
    async (connected: boolean, reason?: 'failed' | 'cancelled') => {
      const job = pendingInstallQueueRef.current.active;
      if (!job) return;
      if (connected) {
        await retryInstallAfterConnect(job);
      } else {
        clearBusy(job.id);
        if (reason === 'failed') {
          // store.error is already the user-facing copy mapped by connectorStore;
          // re-filtering it through getFriendlyErrorMessage drops it back to the
          // generic fallback.
          const { error, errorCode } = useConnectorStore.getState();
          const friendly = error || t('agentManagement.states.actionError');
          // 传输层瞬断（超时/断连）时结果未知：按 installOutcome 策略保留导入、不回滚。
          const uncertain = isUncertainTransportCode(errorCode);
          // 上传流的错误由对话框承载（与 suppressInlineError、专家团
          // connectorsPending 一致）：留 toast，跳过模态窗背后的内联通知条。
          showActionError(friendly, { inline: job.origin !== 'upload' });
          // 确定失败回滚专家导入（#8103），结果未知保留导入；
          // 精确原因写进上传对话框，窗口不关。
          if (job.origin === 'upload') await failQueuedUploadInstall(job, friendly, uncertain);
        } else if (job.origin === 'upload') {
          // 用户主动取消连接/授权：关闭上传对话框（可能从团窗发起），保留已导入包供列表手动安装。
          setUploadDialogOpen(false);
          setGroupUploadDialogOpen(false);
          await loadCatalog();
        }
      }
      updatePendingInstallQueue((queue) => advancePendingInstallQueue(queue).queue);
    },
    [
      clearBusy,
      failQueuedUploadInstall,
      loadCatalog,
      retryInstallAfterConnect,
      showActionError,
      t,
      updatePendingInstallQueue,
    ],
  );

  const installFlow = usePendingConnectorFlow(
    () => { void settlePendingInstall(true); },
    (reason) => { void settlePendingInstall(false, reason); },
  );
  const installFlowStartRef = useRef(installFlow.start);
  installFlowStartRef.current = installFlow.start;

  useEffect(() => {
    const job = pendingInstallQueue.active;
    if (!job) {
      if (!reconnectFlowTargetRef.current) setConnectorFlowId(null);
      return;
    }
    setConnectorFlowId(job.id);
    installFlowStartRef.current(job.pendingConnectors);
  }, [pendingInstallQueue.active]);

  const reconnectFlow = usePendingConnectorFlow(() => {
    const id = reconnectFlowTargetRef.current;
    reconnectFlowTargetRef.current = null;
    setConnectorFlowId(null);
    if (id) void refreshAfterReconnect(id);
  });

  useEffect(() => {
    if (!connectorFlowId) return;
    if (pendingInstallQueueRef.current.active) return;
    const flowActive =
      reconnectFlow.active || Boolean(reconnectFlow.tokenTarget || reconnectFlow.authTarget);
    if (flowActive) return;

    const id = reconnectFlowTargetRef.current;
    // connectorError 已是 store 映射好的用户文案；再过 formatActionError
    // 的英文正则会被吞回通用兜底（同 settlePendingInstall 的教训）。
    if (connectorError) showActionError(connectorError);
    reconnectFlowTargetRef.current = null;
    setConnectorFlowId(null);
    if (id) clearBusy(id);
  }, [
    connectorError,
    connectorFlowId,
    clearBusy,
    reconnectFlow.active,
    reconnectFlow.authTarget,
    reconnectFlow.tokenTarget,
    showActionError,
    t,
  ]);

  const handleInstall = async (
    id: string,
    options: { includeTeamCompatibility?: boolean; suppressInlineError?: boolean; suppressSuccessToast?: boolean; origin?: 'upload'; onError?: (message: string) => void } = {},
  ): Promise<InstallOutcome> => {
    markBusy(id);
    setActionNotice(null);
    clearConnectorError();
    let queuedForConnect = false;
    try {
      const result = await client.installDefinition(id);
      if (result.kind === 'auth_required') {
        // The expert package is valid but needs authentication first. Keep
        // the imported package: returning 'queued' avoids rollback and lets
        // the user retry the install after authenticating.
        return 'queued';
      }
      if (options.includeTeamCompatibility) {
        await loadCatalog({ includeTeamCompatibility: true });
      } else {
        await refreshAfterAction(id);
      }
      // 安装成功反馈：右上角浅绿底成功 toast（与创建/删除成功提示同一风格）。
      // 创建/导入流程传入 suppressSuccessToast，避免与「已创建/已导入」提示重复；
      // failed/uncertain 走错误反馈，queued 为挂起状态，均不弹成功提示。
      if (!options.suppressSuccessToast) {
        const installedAgent = catalogRef.current.find(item => item.id === id);
        showActionSuccess(t('agentManagement.states.installSuccess', { name: installedAgent?.displayName ?? id }));
      }
      return 'installed';
    } catch (error) {
      if (error instanceof AgentInstallPendingError) {
        queuedForConnect = true;
        updatePendingInstallQueue((queue) =>
          enqueuePendingInstall(queue, {
            id,
            mode: options.includeTeamCompatibility ? 'group-picker' : 'catalog',
            origin: options.origin,
            pendingConnectors: error.pendingConnectors,
          }),
        );
        return 'queued';
      }
      // The upload flow owns the final presentation: it shows the raw
      // backend error in the notice slot, so hand the message over before
      // the generic fallback toast here (#5678 PR review).
      const friendly = formatActionError(error, t('agentManagement.states.actionError'));
      options.onError?.(error instanceof Error && error.message.trim() ? error.message : friendly);
      showActionError(friendly, {
        inline: !options.suppressInlineError,
      });
      return isUncertainInstallError(error) ? 'uncertain' : 'failed';
    } finally {
      if (!queuedForConnect) clearBusy(id);
    }
  };

  const requestUninstallAgent = (id: string) => {
    const before = state.detail?.id === id ? state.detail : catalogRef.current.find(item => item.id === id);
    setPendingUninstallAgent({ id, name: before?.displayName ?? id });
  };

  const confirmUninstallAgent = async () => {
    if (!pendingUninstallAgent) return;
    const { id, name } = pendingUninstallAgent;
    await handleUninstall(id, name);
    setPendingUninstallAgent(current => (current?.id === id ? null : current));
  };

  const handleUninstall = async (id: string, name: string) => {
    markBusy(id);
    setActionNotice(null);
    try {
      const fromDetail = view === 'detail' && selectedId === id;
      const result = await client.uninstallDefinition(id);
      // 卸载成功反馈：右上角浅绿底成功 toast（与安装/创建/删除成功提示同一风格）；
      // 卸载失败走 catch 的错误提示，不弹成功提示。
      // 名称直接取 pendingUninstallAgent.name（requestUninstallAgent 已含 detail 兜底），
      // 不再从 catalogRef 查找——详情页卸载不在 catalog 列表中的专家时不会退化为内部 id
      showActionSuccess(t('agentManagement.states.uninstallSuccess', { name }));
      if (fromDetail) {
        await loadCatalog();
        goBackToCatalog();
      } else {
        await refreshAfterAction(id);
      }
      if (result.notice) { setActionNoticeError(false); setActionNotice(result.notice); }
    } catch (error) {
      showActionError(formatActionError(error, t('agentManagement.states.actionError')));
    } finally {
      clearBusy(id);
    }
  };

  const handleUse = (id: string) => {
    const item = catalogRef.current.find((candidate) => candidate.id === id);
    if (!item?.installed || item.connectionState !== 'connected' || item.enabled === false) return;
    onUseAgent?.(item.runtimePackageName);
  };

  const refreshAfterGroupAction = useCallback(
    async (id: string) => {
      await Promise.all([loadGroups('catalog'), loadGroups('mine')]);
      if (groupSelectedId === id && view === 'group-detail') await openGroupDetail(id);
    },
    [groupSelectedId, loadGroups, openGroupDetail, view],
  );

  // A reinstall restores the AgentGroup for sessions that were blocked by
  // AGENT_GROUP_NOT_INSTALLED. The chat surface is unmounted on this page, so
  // release the store directly and then notify any mounted listeners.
  const announceAgentGroupAvailability = (id: string) => {
    clearAgentGroupUnavailable(id);
    window.dispatchEvent(new CustomEvent('agent-group-availability-changed', { detail: { id } }));
  };

  const getSelectableGroup = async (id: string) => {
    const item = [...groupCatalogRef.current, ...groupMineRef.current].find(candidate => candidate.id === id);
    if (!item?.installed || !item.capabilities.canUse) return null;
    try {
      const result = await webRequest<{ group?: { disabledRuntimes?: string[] } }>(
        'agent_groups.show', { id: item.id },
      );
      const disabled = result.group?.disabledRuntimes ?? [];
      if (disabled.length > 0) {
        setGroupRuntimeNotice(t('chat.agentGroupRuntimeDisabled', {
          agents: disabled.map((name) => {
            if (name === 'claude') return 'Claude';
            if (name === 'codex') return 'Codex';
            return name;
          }).join(', '),
        }));
        return null;
      }
    } catch (error) {
      setGroupRuntimeNotice(String(error));
      return null;
    }
    return item;
  };

  const handleUseGroup = async (id: string) => {
    const item = await getSelectableGroup(id);
    if (!item) return;
    seedSelectedAgentGroup(item);
    onUseAgentGroup?.(item.name);
  };

  const handleUseGroupPrompt = async (id: string, prompt: string) => {
    const item = await getSelectableGroup(id);
    if (!item) return;
    seedSelectedAgentGroup(item);
    onUseGroupPrompt?.(item.name, prompt);
  };

  const handleInstallGroup = async (id: string, displayName: string) => {
    markBusy(id);
    setActionNotice(null);
    try {
      await groupClient.installGroup(id);
      announceAgentGroupAvailability(id);
      await refreshAfterGroupAction(id);
      // 专家团安装成功反馈：右上角浅绿底成功 toast（与专家安装/创建/删除成功提示同一风格）。
      // 展示名由调用方（GroupCard/AgentGroupDetailPage）直接传入，不再从 refs 反查；
      // 安装失败或刷新抛错均走 catch 的错误提示，不会与成功提示同屏
      showActionSuccess(t('agentManagement.group.states.installSuccess', { name: displayName }));
    } catch (error) {
      showActionError(formatActionError(error, t('agentManagement.group.states.actionError')));
    } finally {
      clearBusy(id);
    }
  };

  const requestUninstallGroup = (id: string) => {
    const before = groupDetail?.id === id ? groupDetail : [...groupCatalogRef.current, ...groupMineRef.current].find(item => item.id === id);
    setPendingUninstallGroup({ id, name: before?.displayName ?? id });
  };

  const confirmUninstallGroup = async () => {
    if (!pendingUninstallGroup) return;
    const { id, name } = pendingUninstallGroup;
    markBusy(id);
    setActionNotice(null);
    try {
      const fromDetail = view === 'group-detail' && groupSelectedId === id;
      const result = await groupClient.uninstallGroup(id);
      await Promise.all([loadGroups('catalog'), loadGroups('mine')]);
      if (fromDetail) {
        setView(groupDetailOrigin);
        setMineKind('group');
        setGroupSelectedId(null);
        setGroupDetail(null);
      }
      // 专家团卸载成功反馈：右上角浅绿底成功 toast（与专家团安装/专家卸载成功提示同一风格）；
      // 卸载失败或刷新抛错均走 catch 的错误提示，不会与成功提示同屏
      showActionSuccess(t('agentManagement.group.states.uninstallSuccess', { name }));
      if (result.notice) { setActionNoticeError(false); setActionNotice(result.notice); }
    } catch (error) {
      showActionError(formatActionError(error, t('agentManagement.group.states.actionError')));
    } finally {
      clearBusy(id);
      setPendingUninstallGroup(null);
    }
  };

  const handleReconnect = async (id: string) => {
    markBusy(id);
    setActionNotice(null);
    clearConnectorError();
    try {
      const detail = state.detail?.id === id ? state.detail : await client.getDefinition(id);
      if (detail.pendingConnectors.length === 0) {
        showActionError(t('agentManagement.states.connectionUnavailable'));
        return;
      }
      // 请求指针只在 start 被单飞守卫接受后写入（2026-12-09 修指针残留）：被拒绝的点击
      // 不得残留 reconnectFlowTargetRef/connectorFlowId，否则在途链的收尾回调会把它当成
      // 这次请求消费（refreshAfterReconnect 刷错专家、finally 的 busy 判定失准卡死 busy）。
      if (!reconnectFlow.start(detail.pendingConnectors)) return;
      reconnectFlowTargetRef.current = id;
      setConnectorFlowId(id);
    } catch (error) {
      showActionError(formatActionError(error, t('agentManagement.states.actionError')));
    } finally {
      if (reconnectFlowTargetRef.current !== id) clearBusy(id);
    }
  };

  const openCreate = () => {
    setCreateMenuOpen(false);
    setMineKind('agent');
    setDraft(EMPTY_DRAFT);
    initialAgentDraft.current = EMPTY_DRAFT;
    setEditingId(null);
    setCreateError(null);
    setActionNotice(null);
    setView('create');
    if (state.skillsStatus === 'idle') void loadSkills();
    void loadMcps();
  };

  const openGroupCreate = () => {
    setCreateMenuOpen(false);
    setMineKind('group');
    // Retire any in-flight group detail/edit fetch: a late response must not
    // drag the view back after the user chose "create".
    groupDetailRevisionRef.current += 1;
    setGroupDraft(EMPTY_GROUP_DRAFT);
    setGroupEditingId(null);
    groupEditDetailRef.current = null;
    setGroupCreateError(null);
    setActionNotice(null);
    setView('group-create');
    void loadCatalog({ includeTeamCompatibility: true });
    void loadSkills({ includeTeamMarketplace: true });
  };

  // 编辑入口：总是拉最新详情回填（列表项没有 persona/quickInputs/members 完整数据）
  const handleGroupEdit = async (id: string) => {
    const revision = ++groupDetailRevisionRef.current;
    setActionNotice(null);
    setGroupCreateError(null);
    try {
      const detail = await groupClient.getGroup(id);
      if (revision !== groupDetailRevisionRef.current) return;
      setGroupDraft(groupDetailToDraft(detail));
      groupEditDetailRef.current = detail;
      setGroupEditingId(id);
      setMineKind('group');
      setView('group-create');
      void loadCatalog({ includeTeamCompatibility: true });
      void loadSkills({ includeTeamMarketplace: true });
    } catch (error) {
      if (revision !== groupDetailRevisionRef.current) return;
      showActionError(formatActionError(error, t('agentManagement.group.states.detailError')));
    }
  };

  // Compare against the values actually loaded into the editor. A rejected
  // confirmation leaves the current editor and its draft in place.
  const confirmEditorSwitch = (dirty: boolean, proceed: () => void) => {
    if (!dirty || window.confirm(t('agentManagement.form.unsavedTabConfirm'))) proceed();
  };

  const handleEdit = async (id: string) => {
    setActionNotice(null);
    setCreateError(null);
    try {
      // 编辑入口强制拉最新详情（§3.7⑦），不复用可能陈旧的详情缓存。
      const detail = await client.getDefinition(id);
      const loadedDraft = detailToDraft(detail);
      initialAgentDraft.current = loadedDraft;
      setDraft(loadedDraft);
      setEditingId(id);
      setView('create');
      if (state.skillsStatus === 'idle') void loadSkills();
      void loadMcps();
    } catch (error) {
      showActionError(formatActionError(error, t('agentManagement.states.detailError')));
    }
  };

  const handleCreate = async () => {
    setSaving(true);
    setCreateError(null);
    setActionNotice(null);
    const isEdit = Boolean(editingId);
    let installOutcome: InstallOutcome | undefined;
    try {
      if (editingId) {
        // 历史兼容：已创建的超长自定义领域标签在展示与数据中继续保留，
        // 但再次编辑保存时必须满足长度限制（需缩短或删除超长标签）；
        // 新建表单的标签已由 AgentTagPicker 输入框 maxLength 限制
        const overlongTags = draft.customTags.filter(tag => tag.length > AGENT_CUSTOM_TAG_MAX_LENGTH);
        if (overlongTags.length > 0) {
          setCreateError(t('agentManagement.form.customTagTooLong', {
            tags: overlongTags.join('、'),
            max: AGENT_CUSTOM_TAG_MAX_LENGTH,
          }));
          return;
        }
        await client.updateAgent({ ...draft, id: editingId });
      } else {
        const existingAgents = await client.listCatalog({ filter: 'mine' });
        const normalizedName = draft.name.trim().toLocaleLowerCase();
        if (existingAgents.some(agent => agent.displayName.trim().toLocaleLowerCase() === normalizedName)) {
          showActionError(t('agentManagement.states.duplicateName'), { inline: false });
          return;
        }
        const id = draft.id || deriveAgentId(draft.name);
        await client.createAgent({ ...draft, id });
        installOutcome = await handleInstall(id, { suppressSuccessToast: true });
      }
      await loadCatalog();
      setEditingId(null);
      setMineQuery('');
      setView('mine');
      // handleInstall 内部捕获安装异常并以 failed/uncertain 返回（不抛出）；
      // 这两种结果下不弹「已创建」成功提示，避免与错误 toast/内联错误同屏矛盾。
      // 仅安装成功（installed）或排队挂起（queued）才提示创建成功。
      // 编辑保存成功同样给右上角反馈（与专家团保存一致）。
      if (isEdit) {
        showActionSuccess(t('agentManagement.states.updateSuccess', { name: draft.name.trim() }));
      } else if (installOutcome !== 'failed' && installOutcome !== 'uncertain') {
        showActionSuccess(t('agentManagement.states.createSuccess', { name: draft.name.trim() }));
      }
    } catch (error) {
      showActionError(formatActionError(error, t('agentManagement.form.saveError')), { inline: false });
    } finally {
      setSaving(false);
    }
  };

  const handleGroupSave = async (options: { forceMemberSync?: boolean } = {}) => {
    setGroupSaving(true);
    setGroupCreateError(null);
    setActionNotice(null);
    try {
      if (groupEditingId) {
        const editedId = groupEditingId;
        const outcome = await groupClient.updateGroup(
          { ...groupDraft, id: editedId },
          { forceMemberSync: options.forceMemberSync },
        );
        if ('needsMemberSync' in outcome) {
          // 成员漂移未确认：后端不落盘，弹确认框后带 forceMemberSync 重试
          setPendingMemberSync(outcome.needsMemberSync);
          return;
        }
        announceAgentGroupAvailability(editedId);
        setGroupEditingId(null);
        groupEditDetailRef.current = null;
        await loadGroups('mine');
        showActionSuccess(t('agentManagement.group.states.updateSuccess'));
        await openGroupDetail(editedId, 'mine');
        return;
      }
      const existingGroups = await groupClient.listGroups({ filter: 'local' });
      const normalizedName = groupDraft.name.trim().toLocaleLowerCase();
      if (existingGroups.some(group => group.displayName.trim().toLocaleLowerCase() === normalizedName)) {
        showActionError(t('agentManagement.group.states.duplicateName'), { inline: false });
        return;
      }
      const displayName = groupDraft.name.trim();
      const result = await groupClient.createGroup({
        ...groupDraft,
        id: groupDraft.id || deriveAgentGroupId(groupDraft.name),
      });
      let pending: string[] | undefined;
      try {
        await groupClient.installGroup(result.id);
      } catch (error) {
        pending = extractPendingConnectors(error);
        if (!pending) throw error;
      }
      if (!pending) announceAgentGroupAvailability(result.id);
      await loadGroups('mine');
      setGroupMineQuery('');
      if (pending) setGroupInstallationFilter('all');
      setMineKind('group');
      setView('mine');
      if (pending) {
        showActionNotice(t('agentManagement.group.states.createdPending', {
          name: displayName || result.id,
          connectors: pending.join(', '),
        }));
        return;
      }
      // Toast must use the user-facing display name, not package id (#5470).
      showActionNotice(
        t('agentManagement.group.states.createSuccess', {
          name: displayName || result.id,
        }),
      );
    } catch (error) {
      // 被删专家报错要点名道姓：团内快照优先（源已删也有名字），其次当前目录
      const resolveAgentName = (id: string): string | undefined => {
        const snapshot = groupEditDetailRef.current?.members.find(
          (member) => member.agentTemplateId === id || member.id === id,
        );
        if (snapshot?.displayName) return snapshot.displayName;
        const agent = catalogRef.current.find(
          (entry) => entry.id === id || entry.runtimePackageName === id,
        );
        return agent?.displayName || undefined;
      };
      showActionError(
        formatActionError(error, t('agentManagement.group.form.saveError'), resolveAgentName),
        { inline: false },
      );
    } finally {
      setGroupSaving(false);
    }
  };

  // 成员同步确认后带 forceMemberSync 重试保存
  const confirmMemberSync = () => {
    setPendingMemberSync(null);
    void handleGroupSave({ forceMemberSync: true });
  };

  const memberSyncTargets = pendingMemberSync
    ? describeMemberSyncTargets(
        pendingMemberSync,
        groupEditDetailRef.current ?? { members: [] },
        catalogRef.current,
      )
    : [];

  const requestDeleteAgent = (id: string, name: string) => {
    setPendingDeleteAgent({ id, name });
  };

  const confirmDeleteAgent = async () => {
    if (!pendingDeleteAgent) return;
    const { id, name } = pendingDeleteAgent;
    markBusy(id);
    setActionNotice(null);
    try {
      await client.deleteDefinition(id);
      // 会话页可能还选着这个专家：不清的话输入栏会一直挂着已删除的专家，发消息也会
      // 因为携带不存在的专家 id 而报错。「使用/快捷输入」入口写入的是
      // runtimePackageName，所以按定义 id + runtimePackageName 双标识匹配。
      // 放在 loadCatalog 之前：删除成功即生效，不依赖目录刷新结果。
      const deletedItem = catalogRef.current.find(
        (entry) => entry.id === id || entry.runtimePackageName === id,
      );
      const identities = [...new Set(
        [id, deletedItem?.runtimePackageName].filter(
          (value): value is string => typeof value === 'string' && value.trim().length > 0,
        ),
      )];
      useSessionStore.getState().clearAgentSelectionForAgent(identities);
      await loadCatalog();
      setView('mine');
      showActionSuccess(t('agentManagement.states.deleteSuccess', { name }));
    } catch (error) {
      showActionError(formatActionError(error, t('agentManagement.states.actionError')));
    } finally {
      clearBusy(id);
      setPendingDeleteAgent(null);
    }
  };

  const openUpload = () => {
    setCreateMenuOpen(false);
    setActionNotice(null);
    setUploadError(null);
    setUploadDialogOpen(true);
  };

  const openGroupUpload = () => {
    setCreateMenuOpen(false);
    setActionNotice(null);
    setGroupUploadError(null);
    setGroupUploadDialogOpen(true);
  };

  const handleUpload = async (path: string, kind: 'agent' | 'group') => {
    if (actionNoticeTimerRef.current !== null) {
      window.clearTimeout(actionNoticeTimerRef.current);
      actionNoticeTimerRef.current = null;
    }
    setActionNotice(null);
    setUploadError(null);
    setGroupUploadError(null);
    // 仅在 assets.import 收到明确响应（成功或业务失败）后才释放暂存包；
    // 传输层不确定码意味着 RPC 未必到达终态：服务端可能仍在按路径读取
    // 暂存 zip，立即 discard 会把可能成功的导入变成必败，此时交给服务端
    // 终态清理与 TTL 兜底（与 SkillPanel rpcSettled 判定同构，#8399）。
    let importSettled = false;
    try {
      // Unified import entry (design contract: two-step import = staged path,
      // then assets.import). Both dialog channels hand over a staged path:
      // browser files via upload-temp, desktop local picks via
      // assets.stage_local. Import saves a definition. Installation is separate.
      const result = await importAssetFromPath(path, kind === 'group' ? 'agent_group' : 'agent_template');
      // 收到响应即确认 import 终态，此后暂存包不再被导入链路使用；后续
      // install/回滚/刷新无论成败均可安全释放。
      importSettled = true;
      let installFailed = false;
      let installOutcomeUnknown = false;
      let installQueued = false;
      let installErrorMessage = '';
      if (kind === 'group') {
        if (result.pending_connectors?.length) {
          installFailed = true;
          installErrorMessage = t('agentManagement.group.states.connectorsPending', {
            connectors: result.pending_connectors.join(', '),
          });
        } else {
          try {
            await groupClient.installGroup(result.id);
            announceAgentGroupAvailability(result.id);
          } catch (installError) {
            // Keep the imported group visible for a retry from its detail page.
            installFailed = true;
            installErrorMessage = formatActionError(installError, t('agentManagement.states.actionError'));
          }
        }
        if (installFailed) {
          setGroupInstallationFilter('all');
          showActionError(installErrorMessage, { inline: false });
        }
        await loadGroups('mine');
        setMineKind('group');
        setGroupMineQuery('');
      } else {
        const outcome = await handleInstall(result.id, {
          suppressInlineError: true,
          suppressSuccessToast: true,
          origin: 'upload',
          onError: (message) => { installErrorMessage = message; },
        });
        installFailed = outcome === 'failed';
        installOutcomeUnknown = outcome === 'uncertain';
        installQueued = outcome === 'queued';
        if (installFailed) {
          // A definite install failure must fail the whole upload: roll back
          // the just-imported package so no half-imported expert is left
          // behind. An uncertain outcome (timeout/disconnect) keeps the
          // import: the backend may still be installing, so deleting here
          // could remove a working expert.
          try {
            await client.deleteDefinition(result.id);
          } catch { /* best-effort rollback; keep the import for a manual retry */ }
        }
        // queued 时不立即刷新列表：导入的专家等连接续跑落定再出现——
        // 失败回滚就不在背景闪现；三条落定路径各自都带 loadCatalog。
        if (!installQueued) await loadCatalog();
        setMineKind('agent');
        setMineQuery('');
      }
      if (installQueued) {
        // 连接器未就绪：上传窗不关、暂不提示，等连接续跑落定——成功关窗并弹
        // 「上传成功」（finishUploadSuccess）；失败把精确原因写进窗内并回滚
        // 专家导入（failQueuedUploadInstall）；用户取消则仅关窗保留导入
        //（均见 settlePendingInstall / retryInstallAfterConnect）。
      } else if (installFailed) {
        // Keep the dialog open and show the error inside it so the user can
        // see what went wrong without losing the upload context (#5431).
        if (kind === 'group') setGroupUploadError(installErrorMessage || t('agentManagement.states.actionError'));
        else setUploadError(installErrorMessage || t('agentManagement.states.actionError'));
      } else if (installOutcomeUnknown) {
        if (kind === 'group') setGroupUploadError(t('agentManagement.states.installOutcomeUnknown'));
        else setUploadError(t('agentManagement.states.installOutcomeUnknown'));
      } else {
        setUploadDialogOpen(false);
        setUploadError(null);
        setGroupUploadDialogOpen(false);
        setView('mine');
        showActionSuccess(t(kind === 'group' ? 'agentManagement.group.states.uploadSuccess' : 'agentManagement.states.uploadSuccess', { id: result.id }));
      }
    } catch (error) {
      // Import failures carrying an ASSET_* contract code map to precise i18n
      // guidance (e.g. ASSET_ALREADY_EXISTS tells the user to delete or rename
      // first); anything else keeps the legacy generic fallback with details.
      const code = (error as { code?: string } | null)?.code;
      // 传输层与网关层不确定码（前端超时 REQUEST_*、WS 断连 WS_*、上下文切换
      // CONTEXT_CHANGED_*、网关等待 Agent 响应超时/断连 AGENT_SERVER_*）下
      // import 未必到达终态，暂存包不释放；其余错误（含服务端错误响应）视为
      // 已终态。判定口径与 SkillPanel rpcSettled / commitSessionMode
      // UNCERTAIN_CODES 对齐。
      if (!/^(REQUEST_|WS_|CONTEXT_CHANGED|AGENT_SERVER_)/.test(code ?? '')) importSettled = true;
      const issueKey = assetIssueKeyForKind(error, kind);
      const message = issueKey === 'assetTransfer.errors.requestFailed'
        ? formatActionError(error, t(kind === 'group' ? 'agentManagement.group.states.uploadError' : 'agentManagement.states.uploadError'))
        : t(issueKey);
      if (kind === 'group') setGroupUploadError(message);
      else setUploadError(message);
    } finally {
      // best-effort：非 2xx 与网络异常静默（assetTransfer 内部吞掉），不拖住 UI。
      if (importSettled) void discardAssetPackage(path);
    }
  };

  const goBackToCatalog = () => {
    setActionNotice(null);
    setView(detailOrigin);
  };

  const goBackToGroupCatalog = () => {
    setActionNotice(null);
    setView(groupDetailOrigin);
  };

  const pendingConnectorModals = (
    <>
      <PendingConnectorModals flow={installFlow} />
      <PendingConnectorModals flow={reconnectFlow} />
    </>
  );

  const uploadDialog = uploadDialogOpen ? (
    <DefinitionUploadDialog
      initialKind="agent"
      error={uploadError || groupUploadError}
      onCancel={() => {
        setUploadDialogOpen(false);
        setUploadError(null);
        setGroupUploadError(null);
      }}
      onConfirm={handleUpload}
    />
  ) : null;

  const groupUploadDialog = groupUploadDialogOpen ? (
    <DefinitionUploadDialog
      initialKind="group"
      error={groupUploadError || uploadError}
      onCancel={() => {
        setGroupUploadDialogOpen(false);
        setGroupUploadError(null);
        setUploadError(null);
      }}
      onConfirm={handleUpload}
    />
  ) : null;

  const isMine = view === 'mine';
  const isGroupView = view === 'teams' || (isMine && mineKind === 'group');
  const panelViewClass = view === 'detail' || view === 'group-detail'
    ? 'detail'
    : view === 'create' || view === 'group-create'
      ? 'create'
      : isMine
        ? 'mine'
        : view === 'teams'
          ? 'teams'
          : 'catalog';
  return (
    <div className="app-page-body">
      <main
        className={`page-content agent-management-panel agent-management-panel--${panelViewClass}`}
        data-source={client.source}
        data-testid="agent-management-panel"
        data-variant={panelViewClass}
        data-definition-kind={isGroupView || view === 'group-detail' || view === 'group-create' ? 'group' : 'agent'}
      >
      {(view === 'mine' || view === 'catalog' || view === 'teams') && (
        <>
        <div className="page-shell flex-none">
          <PageHeader title={t('agentManagement.title')} subtitle={t('agentManagement.subtitle')} />
          <div className="page-toolbar" data-testid="page-toolbar">
            <Tabs
              role="tablist"
              ariaLabel={t('agentManagement.tabsLabel')}
              wrapperTestId="agent-management-primary-tabs"
              itemTestId="agent-management-primary-tab"
              className="page-tabs"
              value={isMine ? 'mine' : view}
              onChange={(nextView) => {
                setCreateMenuOpen(false);
                setActionNotice(null);
                if (nextView === 'teams') setGroupCategory('');
                setView(nextView as 'catalog' | 'teams' | 'mine');
              }}
              items={[
                { value: 'catalog', label: t('agentManagement.tabs.catalog') },
                { value: 'teams', label: t('agentManagement.tabs.teams') },
                { value: 'mine', label: t('agentManagement.tabs.mine') },
              ]}

            />
            {isMine ? (
              <CategoryTabs
                wrapperTestId="agent-management-secondary-tabs"
                itemTestId="agent-management-secondary-tab"
                className="agent-management-secondary-tabs"
                value={mineKind}
                onChange={(nextKind) => setMineKind(nextKind as 'agent' | 'group')}
                items={[
                  { value: 'agent', label: t('agentManagement.tabs.mineAgent') },
                  { value: 'group', label: t('agentManagement.tabs.mineGroup') },
                ]}
              />
            ) : null}
            <div className="agent-management-primary-actions" data-testid="agent-management-primary-actions">
              {!isGroupView && <InstallationFilterSelect value={installationFilter} onChange={value => setInstallationFilter(value)} />}
              {isGroupView && <InstallationFilterSelect value={groupInstallationFilter} onChange={value => setGroupInstallationFilter(value)} />}
              <PageToolbarSearch
                wrapperTestId="agent-management-search"
                inputTestId="agent-management-search-input"
                name="agent-management-search"
                aria-label={t(view === 'teams' ? 'agentManagement.searchTeams' : isGroupView || isMine ? 'common.searchName' : 'agentManagement.searchCatalog')}
                autoComplete="off"
                disabled={connectorFlowId !== null}
                value={view === 'teams' ? groupCatalogQuery : isGroupView ? groupMineQuery : isMine ? mineQuery : query}
                onChange={(e) => {
                  const nextValue = e.target.value;
                  if (view === 'teams') {
                    setGroupCatalogQuery(nextValue);
                  } else if (isGroupView) {
                    setGroupMineQuery(nextValue);
                  } else if (isMine) {
                    setMineQuery(nextValue);
                  } else {
                    setQuery(nextValue);
                  }
                }}
                onClear={() => {
                  if (view === 'teams') {
                    setGroupCatalogQuery('');
                  } else if (isGroupView) {
                    setGroupMineQuery('');
                  } else if (isMine) {
                    setMineQuery('');
                  } else {
                    setQuery('');
                  }
                }}
                placeholder={t(view === 'teams' ? 'agentManagement.searchTeams' : isGroupView || isMine ? 'common.searchName' : 'agentManagement.searchCatalog')}
              />
              {isMine ? (
                <div className="agent-management-create-menu" data-testid="agent-management-create-menu">
                  <button
                    type="button"
                    className="agent-management-button agent-management-button--primary agent-management-create"
                    aria-haspopup="menu"
                    aria-expanded={createMenuOpen}
                    data-testid="agent-management-create-button"
                    onClick={() => setCreateMenuOpen((open) => !open)}
                  >
                    {t('agentManagement.actions.create')}
                    <ChevronDown size={15} aria-hidden="true" />
                  </button>
                  {createMenuOpen ? (
                    <div className="dropdown-menu" role="menu" data-testid="agent-management-create-menu-popover">
                      <button
                        type="button"
                        role="menuitem"
                        className="dropdown-menu-item"
                        data-testid="agent-management-create-menu-item"
                        data-variant="create-first"
                        onClick={isGroupView ? openGroupCreate : openCreate}
                      >
                        {t(isGroupView ? 'agentManagement.group.actions.createFirst' : 'agentManagement.actions.createFirst')}
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="dropdown-menu-item"
                        data-testid="agent-management-create-menu-item"
                        data-variant="create-by-chat"
                        onClick={() => {
                          setCreateMenuOpen(false);
                          (isGroupView ? onCreateGroupViaChat : onCreateViaChat)?.();
                        }}
                      >
                        {t(isGroupView ? 'agentManagement.group.actions.createByChat' : 'agentManagement.actions.createByChat')}
                      </button>
                      {showUploadCreate ? (
                        <button type="button" role="menuitem" className="dropdown-menu-item" data-testid="agent-management-create-menu-item" data-variant="create-by-upload" onClick={isGroupView ? openGroupUpload : openUpload}>
                          {t(isGroupView ? 'agentManagement.group.actions.createByUpload' : 'agentManagement.actions.createByUpload')}
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          </div>
          {actionNotice ? (
            <div
              className={`agent-management-inline-notice${actionNoticeError ? ' agent-management-inline-notice--error' : ''}`}
              role="status"
              data-testid="agent-management-inline-notice"
            >
              {actionNotice}
            </div>
          ) : null}
          </div>
          <CatalogCacheNotice cache={isGroupView ? catalogCacheOf(groupCatalog) : catalogCacheOf(state.catalog)} />
          {isGroupView ? (
            <GroupCatalogPage
              scope={view === 'teams' ? 'catalog' : 'mine'}
              items={view === 'teams' ? groupCatalogView.items : groupMineView.items}
              query={view === 'teams' ? groupCatalogQuery : groupMineQuery}
              category={view === 'teams' ? groupCategory : ''}
              categories={view === 'teams' ? groupCategories : []}
              installation={groupInstallationFilter}
              status={view === 'teams' ? groupCatalogStatus : groupMineStatus}
              error={view === 'teams' ? groupCatalogError : groupMineError}
              busyIds={busyIds}
              onCategoryChange={setGroupCategory}
              onRetry={() =>
                void loadGroups(
                  view === 'teams' ? 'catalog' : 'mine',
                  view === 'teams' ? groupCatalogQuery.trim() : '',
                )
              }
              onOpen={openGroupDetail}
              onUse={handleUseGroup}
              onInstall={handleInstallGroup}
              onEdit={handleGroupEdit}
              onUninstall={requestUninstallGroup}
              onCreate={openGroupCreate}
            />
          ) : (
            <CatalogPage
              scope={isMine ? 'mine' : 'catalog'}
              items={isMine ? mineView.items : catalogView.items}
              totalItems={isMine ? mineView.totalItems : catalogView.totalItems}
              query={isMine ? mineQuery : query}
              category={category}
              categories={isMine ? [] : categories}
              installation={installationFilter}
              status={
                !isMine &&
                !state.catalogError &&
                catalogAwaitingItems(catalogView.totalItems, catalogCacheOf(state.catalog))
                  ? 'loading'
                  : state.catalogStatus
              }
              error={state.catalogError}
              loadingText={catalogPodStarting ? t('experts.podStarting') : undefined}
              busyIds={busyIds}
              onCategoryChange={setCategory}
              onRetry={() => void loadCatalog()}
              onOpen={openDetail}
              onUse={handleUse}
              onReconnect={handleReconnect}
              onInstall={handleInstall}
              onCreate={openCreate}
              onEdit={handleEdit}
              onDelete={requestDeleteAgent}
              onUninstall={requestUninstallAgent}
            />
          )}
        </>
      )}
      {view === 'detail' && (
        <DefinitionDetailPage
          detail={state.detail}
          detailStatus={state.detailStatus}
          detailError={state.detailError}
          detailTab={detailTab}
          files={state.files}
          filesStatus={state.filesStatus}
          filesError={state.filesError}
          selectedFilePath={state.selectedFilePath}
          fileContent={state.fileContent}
          fileStatus={state.fileStatus}
          fileError={state.fileError}
          actionNotice={actionNotice}
          actionNoticeError={actionNoticeError}
          busy={Boolean(selectedId && busyIds.has(selectedId))}
          onBack={goBackToCatalog}
          onRetry={() => selectedId && void openDetail(selectedId)}
          onTabChange={handleTabChange}
          onRetryFiles={() =>
            selectedId &&
            void loadFiles(selectedId).then(files => {
              const defaultFile = files ? findDefaultDefinitionFile(files) : null;
              if (defaultFile) void handleSelectFile(defaultFile);
            })
          }
          onSelectFile={handleSelectFile}

          onUse={handleUse}
          onUsePrompt={onUsePrompt}
          onReconnect={handleReconnect}
          onInstall={handleInstall}
          onUninstall={requestUninstallAgent}
          onDelete={requestDeleteAgent}
          onEdit={handleEdit}
        />
      )}
      {view === 'create' && (
        <AgentEditor
          draft={draft}
          mode={editingId ? 'edit' : 'create'}
          skillOptions={state.skillOptions}
          skillsStatus={state.skillsStatus}
          mcpOptions={mcpOptions}
          mcpStatus={mcpStatus}
          saving={saving}
          error={createError}
          onChange={setDraft}
          onReloadSkills={loadSkills}
          onReloadMcps={loadMcps}
          onInstallSkill={(skill) => handleInstallSkill(skill, showActionError)}
          installingSkillId={busySkillId}
          onCreateGroup={editingId ? undefined : () => confirmEditorSwitch(
            JSON.stringify(draft) !== JSON.stringify(initialAgentDraft.current),
            openGroupCreate,
          )}
          onCancel={() => {
            setEditingId(null);
            setDraft(EMPTY_DRAFT);
            setActionNotice(null);
            setView('mine');
          }}
          onSave={handleCreate}
        />
      )}
      {view === 'group-detail' && (
        <AgentGroupDetailPage
          detail={groupDetail}
          loadingSummary={
            [...groupCatalogRef.current, ...groupMineRef.current].find(item => item.id === groupSelectedId) ?? null
          }
          detailStatus={groupDetailStatus}
          detailError={groupDetailError}
          detailTab={groupDetailTab}
          files={groupFiles}
          filesStatus={groupFilesStatus}
          filesError={groupFilesError}
          selectedFilePath={groupSelectedFilePath}
          fileContent={groupFileContent}
          fileStatus={groupFileStatus}
          fileError={groupFileError}
          actionNotice={actionNotice}
          actionNoticeError={actionNoticeError}
          busy={Boolean(groupSelectedId && busyIds.has(groupSelectedId))}
          onBack={goBackToGroupCatalog}
          onRetry={() => groupSelectedId && void openGroupDetail(groupSelectedId)}
          onTabChange={handleGroupTabChange}
          onRetryFiles={() => groupSelectedId && void loadGroupFiles(groupSelectedId).then(files => { const defaultFile = files ? findDefaultDefinitionFile(files) : null; if (defaultFile) void handleSelectGroupFile(defaultFile); })}
          onSelectFile={handleSelectGroupFile}
          onUse={handleUseGroup}
          onUsePrompt={handleUseGroupPrompt}
          onInstall={handleInstallGroup}
          onUninstall={requestUninstallGroup}
          onEdit={handleGroupEdit}
        />
      )}
      {view === 'group-create' && (
        <AgentGroupEditor
          mode={groupEditingId ? 'edit' : 'create'}
          draft={groupDraft}
          agentOptions={catalogRef.current}
          memberSnapshots={groupEditDetailRef.current?.members ?? EMPTY_GROUP_MEMBERS}
          agentsStatus={state.catalogCompatibilityStatus}
          agentsError={state.catalogCompatibilityError}
          skillOptions={state.skillOptions}
          skillsStatus={state.skillsStatus}
          saving={groupSaving}
          error={groupCreateError}
          onChange={setGroupDraft}
          onReloadAgents={() => { void loadCatalog({ includeTeamCompatibility: true }); }}
          onReloadSkills={() => { void loadSkills({ includeTeamMarketplace: true }); }}
          onInstallSkill={(skill) => handleInstallSkill(skill, showActionError)}
          installingSkillId={busySkillId}
          onInstallAgent={(id) => { void handleInstall(id, { includeTeamCompatibility: true }); }}
          installingAgentIds={busyIds}
          onCreateAgent={groupEditingId ? undefined : () => confirmEditorSwitch(
            JSON.stringify(groupDraft) !== JSON.stringify(EMPTY_GROUP_DRAFT),
            openCreate,
          )}
          onCancel={() => {
            setActionNotice(null);
            setGroupEditingId(null);
            groupEditDetailRef.current = null;
            setView('mine');
            setMineKind('group');
          }}
          onSave={() => { void handleGroupSave(); }}
        />
      )}
      <Dialog
        open={groupRuntimeNotice !== null}
        titleId="agent-management-group-runtime-notice-title"
        className="agent-management-group-runtime-dialog"
        onCancel={() => setGroupRuntimeNotice(null)}
        onBackdropClick={() => setGroupRuntimeNotice(null)}
      >
        <header data-testid="agent-management-group-runtime-notice-header">
          <h2 id="agent-management-group-runtime-notice-title"
            data-testid="agent-management-group-runtime-notice-title">
            {t('chat.agentGroupRuntimeDisabledTitle')}
          </h2>
          <CloseButton
            testId="agent-management-group-runtime-notice-close"
            ariaLabel={t('common.close')}
            onClick={() => setGroupRuntimeNotice(null)}
          />
        </header>
        <p data-testid="agent-management-group-runtime-notice">{groupRuntimeNotice}</p>
        <footer data-testid="agent-management-group-runtime-notice-actions">
          <Button variant="primary" data-testid="agent-management-group-runtime-notice-confirm"
            onClick={() => setGroupRuntimeNotice(null)}>
            {t('chat.agentGroupRuntimeDisabledConfirm')}
          </Button>
        </footer>
      </Dialog>
      <Dialog
        open={pendingMemberSync !== null}
        titleId="agent-management-member-sync-title"
        className="agent-management-group-runtime-dialog"
        onCancel={() => { if (!groupSaving) setPendingMemberSync(null); }}
        onBackdropClick={() => { if (!groupSaving) setPendingMemberSync(null); }}
      >
        <header data-testid="agent-management-member-sync-header">
          <h2 id="agent-management-member-sync-title" data-testid="agent-management-member-sync-title">
            {t('agentManagement.group.memberSync.title')}
          </h2>
          <CloseButton
            testId="agent-management-member-sync-close"
            ariaLabel={t('common.close')}
            onClick={() => { if (!groupSaving) setPendingMemberSync(null); }}
          />
        </header>
        <p data-testid="agent-management-member-sync-message">
          {t('agentManagement.group.memberSync.message')}
        </p>
        <ul data-testid="agent-management-member-sync-list">
          {memberSyncTargets.map((target) => (
            <li key={target.key}>
              {target.isLeader
                ? t('agentManagement.group.memberSync.leaderItem', { name: target.displayName })
                : target.displayName}
            </li>
          ))}
        </ul>
        <p data-testid="agent-management-member-sync-hint">
          {t('agentManagement.group.memberSync.hint')}
        </p>
        <footer data-testid="agent-management-member-sync-actions">
          <Button
            variant="secondary"
            data-testid="agent-management-member-sync-cancel"
            disabled={groupSaving}
            onClick={() => setPendingMemberSync(null)}
          >
            {t('common.cancel')}
          </Button>
          <Button
            variant="primary"
            data-testid="agent-management-member-sync-confirm"
            disabled={groupSaving}
            onClick={confirmMemberSync}
          >
            {t('agentManagement.group.memberSync.confirm')}
          </Button>
        </footer>
      </Dialog>
      {pendingUninstallGroup ? (
        <ConfirmDialog
          title={t('agentManagement.confirm.uninstallGroupTitle', { name: pendingUninstallGroup.name })}
          message={t('agentManagement.confirm.uninstallGroupMessage', { name: pendingUninstallGroup.name })}
          confirmLabel={t('agentManagement.group.actions.uninstall')}
          loading={busyIds.has(pendingUninstallGroup.id)}
          onCancel={() => {
            if (!busyIds.has(pendingUninstallGroup.id)) setPendingUninstallGroup(null);
          }}
          onConfirm={() => {
            void confirmUninstallGroup();
          }}
        />
      ) : null}
      {pendingDeleteAgent ? (
        <ConfirmDialog
          title={t('agentManagement.confirm.deleteTitle', { name: pendingDeleteAgent.name })}
          message={t('agentManagement.confirm.deleteMessage', { name: pendingDeleteAgent.name })}
          confirmLabel={t('agentManagement.actions.delete')}
          loading={busyIds.has(pendingDeleteAgent.id)}
          onCancel={() => {
            if (!busyIds.has(pendingDeleteAgent.id)) setPendingDeleteAgent(null);
          }}
          onConfirm={() => {
            void confirmDeleteAgent();
          }}
        />
      ) : null}
      {pendingUninstallAgent ? (
        <ConfirmDialog
          title={t('agentManagement.confirm.uninstallTitle', { name: pendingUninstallAgent.name })}
          message={t('agentManagement.confirm.uninstallMessage', { name: pendingUninstallAgent.name })}
          confirmLabel={t('agentManagement.actions.uninstall')}
          loading={busyIds.has(pendingUninstallAgent.id)}
          loadingLabel={t('agentManagement.actions.uninstalling')}
          onCancel={() => {
            if (!busyIds.has(pendingUninstallAgent.id)) setPendingUninstallAgent(null);
          }}
          onConfirm={() => {
            void confirmUninstallAgent();
          }}
        />
      ) : null}
      {pendingConnectorModals}
      {uploadDialog}
      {groupUploadDialog}
    </main>
    </div>
  );
}
