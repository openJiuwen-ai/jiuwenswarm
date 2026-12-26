import { gatewayFetch } from '../../services/gatewayFetch';
import { matchesAssetName } from '../../features/assetNameSearch';
import {
  AssetTransferError,
  assetIssueKey,
  exportAssetToLocalFile,
} from '../../features/assetTransfer';
import { CatalogCacheNotice } from '../marketplace/CatalogCacheNotice';
/**
 * SkillPanel 组件
 *
 * Skills 管理面板（编排层）：
 * - 类型见 ./types.ts；纯函数工具见 ./skillPanelUtils.ts；小组件见 ./SkillPanelWidgets.tsx
 * - 数据域 hooks：useHubMarketplace / useSkillFilesTab / useSymphonyGraph / useRetrievalIndexBuild /
 *   useEvolution / useSkillToasts；发布与登录由公共 AssetPublishHost 承载
 * - 视图：SkillGraphTab / MarketplaceView / SkillDetailView；弹窗：UploadSkillModal / DocToSkillModal /
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Upload } from 'lucide-react';
import MoreIcon from '../../assets/work-mode/more-rimless.svg?react';
import NewConversationIcon from '../../assets/new_conversation.svg?react';
import SourceManagerIcon from '../../assets/skill-panel/source-manager.svg?react';
import RefreshIcon from '../../assets/skill-panel/refresh.svg?react';
import { PageCard, PageHeader, PageToolbar, PageToolbarSearch, Tabs, LoadingSpinner, EmptyState } from '../ui';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { webRequest } from '../../services/webClient';
import { installSkillWithPlan } from './SkillPackInstallPlan';
import { SourceManagerModal } from '../../features/SourceManagerModal';
import { SkillNetSearchModal } from '../../features/SkillNetSearchModal';
import { ClawHubSearchModal } from '../../features/ClawHubSearchModal';
import { TeamSkillsHubModal } from '../../features/TeamSkillsHubModal';
import {
  builtinCapabilityForMarketplaceSkill,
  normalizeSkillNetUrl,
  resolveMarketplaceInstalledLocalName,
} from '../../utils/skillNetUrl';
import { computeMySkills, filterEnabledMySkills } from '../../utils/mySkills';
import { Switch } from '../Switch';
import {
  MARKETPLACE_CATEGORIES,
  SKILLS_FETCH_TIMEOUT_REFRESH_MS,
  SKILLS_FETCH_TIMEOUT_NORMAL_MS,
  canUploadLocalSkill,
  canPublishSkill,
  coerceStringList,
  getSourceLabel,
  isAdminManagedSkill,
  isBuiltinSkill,
  isLocalSkill,
  isPrebuiltSkill,
  normalizeSkillItem,
  shouldShowEnableSwitch,
  transformSkillContentImages,
} from './skillPanelUtils';
import {
  BATCH_UNINSTALL_LIMIT,
  BATCH_UNINSTALL_TIMEOUT_MS,
  batchUninstallErrorKey,
  buildBatchUninstallItems,
  canSubmitBatchUninstall,
  isBatchUninstallableSkill,
  retainFailedBatchSkills,
  skillBatchListKey,
  visibleBatchUninstallableSkills,
  type BatchUninstallResultItem,
} from './skillBatchUninstall';
import { FilterDropdown, MySkillGoTryButton } from './SkillPanelWidgets';
import { SkillToasts } from './SkillToasts';
import { SkillGraphTab } from './SkillGraphTab';
import { MarketplaceView } from './MarketplaceView';
import { SkillDetailView } from './SkillDetailView';
import { UploadSkillModal } from './UploadSkillModal';
import { SkillOverwriteConfirmModal } from './SkillOverwriteConfirmModal';
import { DocToSkillModal } from './DocToSkillModal';
import { useSkillToasts } from './useSkillToasts';
import { useHubMarketplace, type MarketplaceSubView } from './useHubMarketplace';
import { isEnterprise } from '../../edition';
import { useEnterpriseContext } from '../../services/enterpriseContext';
import { uploadEnterpriseAssetZipDirect } from '../../features/workspaceAssets/controlPlaneBridge';
import { managerAuthenticatedFetch } from '../../auth/manager/authSession';
import {
  SKILL_UPLOAD_TIMEOUT_MS,
  uploadWithProgress,
  type SkillUploadProgress,
} from '../../services/skillUploadTransport';
import {
  EnterpriseSkillSourcePanel,
  fetchEnterpriseSkillSources,
  type SourceDescriptor,
} from '../../features/EnterpriseSkillSourcePanel';
import { useSymphonyGraph } from './useSymphonyGraph';
import { useRetrievalIndexBuild } from './useRetrievalIndexBuild';
import { useEvolution } from './useEvolution';
import { useSkillFilesTab } from './useSkillFilesTab';
import { errorToMessage, resolveUploadErrorMessage } from './skillUploadErrors';
import type {
  InstalledPluginItem,
  LoadState,
  MarketplacePluginItem,
  SkillDetail,
  SkillItem,
  SkillPanelProps,
  SkillVersion,
  SkillVersionsListResponse,
  SkillRebuildResponse,
} from './types';
import { SequenceGuard, applyToggleToSelection } from './skillPanelGuards';
import { waitForSkillRebuild } from './skillRebuildWait';

const REBUILD_POLL_MS = 3000;
const REBUILD_WAIT_MS = 30 * 60 * 1000;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

async function requestRebuildStatus(
  name: string,
  rebuildId: string,
  withSession: (params: { name: string; rebuild_id: string }) => Record<string, unknown>,
): Promise<SkillRebuildResponse> {
  const params = withSession({ name, rebuild_id: rebuildId });
  try {
    return await webRequest<SkillRebuildResponse>('skills.rebuild_status', params, { timeoutMs: 30_000 });
  } catch {
    // 当前 Gateway 转发名单可能还没有 skills.rebuild_status。
    // skills.rebuild 带上 rebuild_id 时只查状态，不会再开一次重建。
    return await webRequest<SkillRebuildResponse>('skills.rebuild', params, { timeoutMs: 30_000 });
  }
}

type MySkillsSubTab = 'all' | 'enabled' | 'disabled' | 'builtin' | 'prebuilt' | 'user' | 'local';
// 「我的技能」类型胶囊：与技能广场的口径一致（技能 / 团队技能 / 多模态 / 技能包）。
// 不选中任何胶囊 = 全部。
type MySkillsKindTab = 'skill' | 'team' | 'multimodal' | 'packs';

const MY_SKILLS_KIND_LABEL_KEYS: Record<MySkillsKindTab, string> = {
  skill: 'skills.mySkillsKindTabs.skill',
  team: 'skills.mySkillsKindTabs.team',
  multimodal: 'skills.mySkillsKindTabs.multimodal',
  packs: 'skills.mySkillsKindTabs.packs',
};

// 选中的类型胶囊下整组为空时的空态文案（分组标题本身不渲染）。
const MY_SKILLS_KIND_EMPTY_KEY: Record<MySkillsKindTab, string> = {
  skill: 'skills.mySkillsKindEmpty.skill',
  team: 'skills.mySkillsKindEmpty.team',
  multimodal: 'skills.mySkillsKindEmpty.multimodal',
  packs: 'skills.mySkillsKindEmpty.packs',
};

const MY_SKILLS_EMPTY_KEY: Record<MySkillsSubTab, string> = {
  all: 'skills.noMatches',
  enabled: 'skills.noEnabledSkills',
  disabled: 'skills.noDisabledSkills',
  builtin: 'skills.noBuiltinSkills',
  prebuilt: 'skills.noPrebuiltSkills',
  user: 'skills.noUserSkills',
  local: 'skills.noLocalSkills',
};

function MySkillsGroupHeader({ label }: { label: string }) {
  return (
    <div className="flex items-center justify-between mb-3">
      <span className="font-bold text-text-strong text-[16px]">{label}</span>
    </div>
  );
}

function CreateSkillMenu({
  open,
  onToggle,
  uploadDisabled,
  onUploadLocal,
  onDocToSkill,
  onCreateViaChat,
}: {
  open: boolean;
  onToggle: (open: boolean) => void;
  uploadDisabled: boolean;
  onUploadLocal: () => void;
  onDocToSkill: () => void;
  onCreateViaChat: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="relative">
      <button
        onClick={() => onToggle(!open)}
        className="flex items-center justify-center gap-1 h-8 w-[96px] rounded-[16px] text-sm text-text-inverse bg-control-emphasis hover:opacity-80"
        data-testid="skill-panel-create-btn"
      >
        {t('skills.actions.create')}
        <svg
          className={`w-3.5 h-3.5 transition-transform ${open ? 'rotate-180' : ''}`}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
          strokeWidth={2}
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
        </svg>
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => onToggle(false)} />
          <div className="dropdown-menu">
            <button
              onClick={onUploadLocal}
              disabled={uploadDisabled}
              className="flex items-center w-full px-3 py-2 text-sm text-left text-text hover:bg-secondary disabled:opacity-60 disabled:cursor-not-allowed"
              data-testid="skill-panel-create-menu-item"
              data-variant="upload-local"
            >
              {t('skills.actions.uploadLocalSkill')}
            </button>
            <button
              onClick={onDocToSkill}
              className="flex items-center w-full px-3 py-2 text-sm text-left text-text hover:bg-secondary"
              data-testid="skill-panel-create-menu-item"
              data-variant="doc-to-skill"
            >
              {t('skills.actions.documentToSkill')}
            </button>
            <button
              onClick={onCreateViaChat}
              className="flex items-center w-full px-3 py-2 text-sm text-left text-text hover:bg-secondary"
              data-testid="skill-panel-create-menu-item"
              data-variant="via-chat"
            >
              {t('skills.actions.createViaChat')}
            </button>
          </div>
        </>
      )}
    </div>
  );
}

export function SkillPanel({
  sessionId,
  isConnected,
  symphonyEnabled,
  onSymphonyEnabledChange,
  onNavigateToSettings,
  isActive = false,
}: SkillPanelProps) {
  const { t } = useTranslation();
  // 导航与页签
  const enterpriseEdition = isEnterprise();
  const enterpriseContext = useEnterpriseContext();
  const canUploadSkill = canUploadLocalSkill(
    enterpriseEdition,
    enterpriseContext?.selected?.allow_local_skill_upload,
  );
  const allowSkillPublish = canPublishSkill(
    enterpriseEdition,
    enterpriseContext?.selected?.allow_skill_publish,
  );
  const [activeTab, setActiveTab] = useState<'my' | 'marketplace' | 'graph'>('marketplace');
  const [marketplaceSubView, setMarketplaceSubView] = useState<MarketplaceSubView>('list');
  const [mySkillsSubTab, setMySkillsSubTab] = useState<MySkillsSubTab>('all');
  const [mySkillsKindFilter, setMySkillsKindFilter] = useState<MySkillsKindTab | null>(null);
  const [batchSelecting, setBatchSelecting] = useState(false);
  const [batchSelectedKeys, setBatchSelectedKeys] = useState<Set<string>>(() => new Set());
  const [batchFailureReasons, setBatchFailureReasons] = useState<Record<string, string>>({});
  const [batchConfirmOpen, setBatchConfirmOpen] = useState(false);
  const [batchSubmitting, setBatchSubmitting] = useState(false);
  const batchSubmitLock = useRef(false);
  const [marketplaceCategory, setMarketplaceCategory] = useState<(typeof MARKETPLACE_CATEGORIES)[number]>('all');
  const [detailTab, setDetailTab] = useState<'content' | 'files' | 'experience' | 'members'>('content');
  /** 企业版技能广场：按已接入技能源动态生成页签 */
  const [enterpriseSources, setEnterpriseSources] = useState<SourceDescriptor[]>([]);
  const [marketplaceSourceId, setMarketplaceSourceId] = useState('');
  const [debouncedMarketplaceSearch, setDebouncedMarketplaceSearch] = useState('');
  const marketplaceSearchDebounceRef = useRef<number | null>(null);

  // 列表与详情数据（含搜索筛选）
  const [skills, setSkills] = useState<SkillItem[]>([]);
  const [plugins, setPlugins] = useState<InstalledPluginItem[]>([]);
  const [search, setSearch] = useState('');
  const [selectedSkill, setSelectedSkill] = useState<SkillDetail | null>(null);
  const [listState, setListState] = useState<LoadState>('idle');
  const [detailState, setDetailState] = useState<LoadState>('idle');
  // 详情页导航栈：从技能包进入成员时记录包名，返回时逐层回退
  const [detailNavStack, setDetailNavStack] = useState<string[]>([]);
  const [skillVersions, setSkillVersions] = useState<SkillVersion[]>([]);
  const [skillVersionsDefault, setSkillVersionsDefault] = useState<string | null>(null);
  const [versionsLoadState, setVersionsLoadState] = useState<LoadState>('idle');

  // 进行中的动作（按钮禁用/loading 依据）
  const [actionTarget, setActionTarget] = useState<string | null>(null);
  const [rebuildLoading, setRebuildLoading] = useState(false);
  const [knowledgeTaskCount, setKnowledgeTaskCount] = useState(0);
  // 大包上传进度横幅与取消（#8133）：安装阶段不可取消，后端仍在继续。
  const [uploadProgress, setUploadProgress] = useState<SkillUploadProgress | null>(null);
  const [uploadMeta, setUploadMeta] = useState<{ fileName: string; sizeMb: string } | null>(null);
  const uploadAbortRef = useRef<AbortController | null>(null);

  // 弹窗与浮层开关
  const [sourceModalOpen, setSourceModalOpen] = useState(false);
  const [skillNetModalOpen, setSkillNetModalOpen] = useState(false);
  const [clawHubModalOpen, setClawHubModalOpen] = useState(false);
  const [teamSkillsHubModalOpen, setTeamSkillsHubModalOpen] = useState(false);
  const [uploadSkillModalOpen, setUploadSkillModalOpen] = useState(false);
  const [overwritePrompt, setOverwritePrompt] = useState<string | null>(null);
  const overwriteResolverRef = useRef<((confirmed: boolean) => void) | null>(null);
  const [docToSkillModalOpen, setDocToSkillModalOpen] = useState(false);
  const [enableFilterOpen, setEnableFilterOpen] = useState(false);
  const [createMenuOpen, setCreateMenuOpen] = useState(false);
  const [detailMenuOpen, setDetailMenuOpen] = useState(false);
  const [exportingSkill, setExportingSkill] = useState(false);

  // 企业版：模板未开启「上传本地Skill」时关闭已打开的上传弹窗。
  useEffect(() => {
    if (enterpriseEdition && !canUploadSkill) {
      setUploadSkillModalOpen(false);
    }
  }, [canUploadSkill, enterpriseEdition]);

  // 卸载时结算未决的覆盖确认，避免上传流程在 await 处挂起、finally 清理不执行。
  useEffect(
    () => () => {
      const resolve = overwriteResolverRef.current;
      overwriteResolverRef.current = null;
      resolve?.(false);
    },
    [],
  );

  // 挂载/激活时序标记
  const prevIsActiveRef = useRef(isActive);
  const mountedRef = useRef(false);

  // 详情请求序号守卫：晚到的 skills.get 响应不再回写状态（先开 A 再开 B，
  // A 的慢响应到达时已被 B 的请求作废）
  const detailGuardRef = useRef(new SequenceGuard());
  // 当前选中技能的镜像：await 之后用“此刻的选中”而非点击时闭包做判断
  const selectedSkillRef = useRef<SkillDetail | null>(null);
  useLayoutEffect(() => {
    selectedSkillRef.current = selectedSkill;
  }, [selectedSkill]);
  // 卸载标记 + 重建代次：等待重建的轮询循环据此退出，不再做无主的后台 RPC
  const aliveRef = useRef(true);
  const rebuildSeqRef = useRef(0);
  useEffect(
    () => () => {
      aliveRef.current = false;
    },
    [],
  );

  const { message, messageType, setMessage, setMessageType, showMessage, cleanMessage } = useSkillToasts();
  const searchKeyword = search.trim();
  const withSession = useCallback(
    <T extends Record<string, unknown> = Record<string, unknown>>(params?: T): T & { session_id: string } => ({
      ...(params || ({} as T)),
      session_id: sessionId,
    }),
    [sessionId],
  );

  const showErrorToast = useCallback(
    (error: unknown, fallbackKey: string) => {
      showMessage('error', errorToMessage(error, t) || t(fallbackKey));
    },
    [showMessage, t],
  );

  const fetchSkills = useCallback(async (refreshMarketplaces = false) => {
    setListState('loading');
    try {
      const data = await webRequest<{
        skills?: SkillItem[];
        plugins?: InstalledPluginItem[];
      }>(
        'skills.list',
        {
          with_installed: true,
          ...(refreshMarketplaces ? { refresh_marketplaces: true } : {}),
        },
        {
          timeoutMs: refreshMarketplaces ? SKILLS_FETCH_TIMEOUT_REFRESH_MS : SKILLS_FETCH_TIMEOUT_NORMAL_MS,
        },
      );
      setSkills((data.skills || []).map(normalizeSkillItem));
      setPlugins(data.plugins || []);
      setListState('success');
    } catch (error) {
      console.error(error);
      setListState('error');
    }
  }, []);

  const handleSkillsInstalled = useCallback(async () => {
    await fetchSkills();
  }, [fetchSkills]);

  const {
    hubSkills,
    hubLoading,
    hubCache,
    hubMoreLoading,
    hubTeamMore,
    hubSkillMore,
    teamSkills,
    featuredSkills,
    selectedHubSkill,
    hubDetail,
    hubDetailState,
    hubDetailTab,
    setHubDetailTab,
    setSelectedHubSkill,
    setHubDetail,
    setHubDetailState,
    fetchHubSkillDetail,
    invalidateHubDetail,
    openHubMore,
    invalidateHubFetch,
    pauseHubFetching,
  } = useHubMarketplace({
    activeTab,
    searchKeyword,
    marketplaceCategory,
    marketplaceSubView,
    setMarketplaceSubView,
    skipHubFetch: enterpriseEdition,
  });

  const {
    skillGraphPanelRef,
    graphReading,
    symphonyEnabledDraft,
    symphonySaving,
    updateSymphonyEnabled,
    updateGraphReading,
  } = useSymphonyGraph({ isConnected, symphonyEnabled, onSymphonyEnabledChange });

  const { startRetrievalIndexBuild } = useRetrievalIndexBuild({ isConnected, withSession, showMessage });

  const {
    filesLoadState,
    filePreview,
    filePreviewPath,
    filePreviewStatus,
    previewTreeNodes,
    fetchSkillFiles,
    fetchFilePreview,
    resetFilesTab,
  } = useSkillFilesTab({ withSession });

  const {
    sortedEvolutionEntries,
    evolutionListState,
    evolutionMessage,
    evolutionMessageType,
    evolutionFormatError,
    handleEvolutionContentChange,
    handleEvolutionDeleteEntry,
  } = useEvolution({ selectedSkill, detailTab, withSession, fetchSkills });

  const installedSkillMap = useMemo(() => {
    const map = new Map<string, InstalledPluginItem>();
    plugins.forEach((plugin) => {
      plugin.skills.forEach((skill) => {
        const skillName = typeof skill === 'string' ? skill : skill.name;
        if (!map.has(skillName)) {
          map.set(skillName, plugin);
        }
      });
    });
    return map;
  }, [plugins]);

  const installedSkillNames = useMemo(() => new Set(installedSkillMap.keys()), [installedSkillMap]);

  /** 已安装技能的来源 URL（规范化），与 SkillNet 搜索结果的 skill_url 匹配 */
  const installedSkillOrigins = useMemo(() => {
    const set = new Set<string>();
    for (const s of skills) {
      const o = s.origin?.trim();
      if (o) {
        set.add(normalizeSkillNetUrl(o));
      }
    }
    return set;
  }, [skills]);

  const filteredSkills = useMemo(() => {
    const result = skills;
    if (activeTab === 'my') {
      // 2026-08-21：抽成 utils/mySkills.ts 的 computeMySkills，跟"手动创建插件"的"添加技能"
      // 弹窗共用同一份"我的技能"判定规则，见该文件头注释。这里原本是"候选集过滤+排除内置未装"
      // 两步（第二步挪到了下面 visibleSkills 里），computeMySkills 已经把两步合并，语义不变
      // （排除条件不依赖搜索关键字，跟下面的关键字过滤谁先谁后结果一样）。
      return computeMySkills(result, installedSkillNames).filter(skill =>
        matchesAssetName(searchKeyword, [skill.display_name || skill.name, skill.name]),
      );
    }
    const keyword = searchKeyword.toLowerCase();
    if (!keyword) return result;
    return result.filter((skill) => {
      const haystack = [
        skill.name,
        skill.display_name,
        skill.description,
        skill.author,
        coerceStringList(skill.tags).join(' '),
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(keyword);
    });
  }, [skills, searchKeyword, activeTab, installedSkillNames]);

  const visibleSkills = useMemo(() => {
    return [...filteredSkills].sort((a, b) => {
      const aSkillNet = a.source === 'skillnet' ? 1 : 0;
      const bSkillNet = b.source === 'skillnet' ? 1 : 0;
      if (aSkillNet !== bSkillNet) {
        return bSkillNet - aSkillNet;
      }
      return a.name.localeCompare(b.name);
    });
  }, [filteredSkills]);

  const fetchSkillDetail = useCallback(
    async (skillName: string, version?: string) => {
      const seq = detailGuardRef.current.begin();
      setDetailState('loading');
      try {
        const data = await webRequest<SkillDetail>(
          'skills.get',
          withSession({ name: skillName, ...(version ? { version } : {}) }),
        );
        // 序号已过期：期间用户切换了别的技能或关闭了详情，晚到的响应不再回写
        if (!detailGuardRef.current.isCurrent(seq)) return;
        const detail = normalizeSkillItem(data);
        // skills.get 若未带回 source_type，用列表缓存补齐（编辑/卸载/启停展示依赖来源类型）
        const listed = skills.find((s) => s.name === skillName);
        if (listed && !detail.source_type && listed.source_type) {
          detail.source_type = listed.source_type;
        }
        if (listed && !detail.origin && listed.origin) {
          detail.origin = listed.origin;
        }
        setSelectedSkill(detail);
        setDetailTab('content');
        setDetailState('success');
        resetFilesTab();
      } catch (error) {
        if (!detailGuardRef.current.isCurrent(seq)) return;
        console.error(error);
        setDetailState('error');
      }
    },
    [withSession, resetFilesTab, skills],
  );

  const handleInstallHubSkill = useCallback(
    async (skill: MarketplacePluginItem) => {
      const installKey = skill.identifier || skill.asset_id;
      setActionTarget(`install:${installKey}`);
      try {
        type InstallPayload = {
          success: boolean;
          cancelled?: boolean;
          pending?: boolean;
          skill?: { name: string; display_name?: string };
          detail?: string;
          detail_key?: string;
          message?: string;
        };

        const buildParams = (force: boolean) =>
          withSession({
            source: skill.source || 'teamskillshub',
            identifier: skill.identifier || skill.asset_id,
            force,
            ...(skill.owner_handle ? { owner_handle: skill.owner_handle } : {}),
            ...(skill.display_name || skill.name ? { display_name: skill.display_name || skill.name } : {}),
          });

        const alreadyInstalledKeys = new Set([
          'skills.clawhub.errors.skillAlreadyInstalled',
          'skills.skillNet.errors.skillAlreadyInstalled',
        ]);

        let force = false;
        let data: InstallPayload;
        while (true) {
          data = await installSkillWithPlan<InstallPayload>('skills.online_search.install', buildParams(force), {
            timeoutMs: 60000,
          });
          if (data.cancelled) return;
          if (!data.success && !force && data.detail_key && alreadyInstalledKeys.has(data.detail_key)) {
            const confirmText =
              data.detail_key === 'skills.clawhub.errors.skillAlreadyInstalled'
                ? t('skills.clawhub.replaceConfirm', {
                    name: skill.display_name || skill.name,
                  })
                : `${data.detail || t('skills.errors.installFailed')}\n${t('skills.overwriteConfirm')}`;
            const overwrite = window.confirm(confirmText);
            if (!overwrite) {
              // 同上：confirm 被浏览器拦截时静默返回 false，这里补可见反馈。
              showMessage('info', t('skills.messages.overwriteCancelled'));
              return;
            }
            force = true;
            continue;
          }
          break;
        }

        if (!data.success) {
          throw new Error(
            (data.detail_key ? t(data.detail_key) : null) ||
              data.detail ||
              data.message ||
              t('skills.errors.installFailed'),
          );
        }
        if (data.pending) {
          throw new Error(t('skills.errors.installFailedHint'));
        }
        showMessage(
          'success',
          t('skills.messages.installed', {
            name: skill.display_name || data.skill?.display_name || data.skill?.name || skill.name,
          }),
        );
        await fetchSkills();
      } catch (error) {
        console.error(error);
        showErrorToast(error, 'skills.errors.installFailedHint');
      } finally {
        setActionTarget(null);
      }
    },
    [withSession, fetchSkills, t, showMessage, showErrorToast],
  );

  const versionsRequestSeqRef = useRef(0);

  const fetchSkillVersions = useCallback(
    async (skillName: string) => {
      const seq = ++versionsRequestSeqRef.current;
      setVersionsLoadState('loading');
      try {
        const data = await webRequest<SkillVersionsListResponse>(
          'skills.versions.list',
          withSession({ name: skillName }),
        );
        if (seq !== versionsRequestSeqRef.current) return;
        setSkillVersions(data.versions || []);
        setSkillVersionsDefault(data.default_version);
        setVersionsLoadState('success');
      } catch (error) {
        console.error(error);
        if (seq !== versionsRequestSeqRef.current) return;
        setVersionsLoadState('error');
      }
    },
    [withSession],
  );

  // 进入“我的技能”详情时自动加载版本列表（原刷新按钮已移除），切换技能时先清空旧数据再重新拉取。
  // 企业版详情只展示当前版本，不拉历史版本列表。
  useEffect(() => {
    if (!selectedSkill) return;
    setSkillVersions([]);
    setSkillVersionsDefault(null);
    if (enterpriseEdition) {
      setVersionsLoadState('idle');
      return;
    }
    fetchSkillVersions(selectedSkill.name);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedSkill?.name, enterpriseEdition]);

  const handleRebuild = useCallback(
    async (skillName: string, version: string | null) => {
      // 代次 + 卸载标记构成取消谓词：新一轮重建开始或组件卸载时，
      // 旧的等待循环退出且不再回写任何状态
      const generation = ++rebuildSeqRef.current;
      const isCancelled = () => generation !== rebuildSeqRef.current || !aliveRef.current;
      setRebuildLoading(true);
      showMessage('loading', t('skills.messages.rebuilding'));
      try {
        const data = await webRequest<SkillRebuildResponse>(
          'skills.rebuild',
          withSession({ name: skillName, version }),
          // 这次只做校验和准备。静默改写在后台跑，不再占用 600 秒的非流式等待。
          { timeoutMs: 120_000 },
        );
        if (isCancelled()) return;
        if (data.pending && data.rebuild_id) {
          const outcome = await waitForSkillRebuild(skillName, data.rebuild_id, {
            pollMs: REBUILD_POLL_MS,
            waitMs: REBUILD_WAIT_MS,
            sleep,
            requestStatus: (name, rebuildId) => requestRebuildStatus(name, rebuildId, withSession),
            isCancelled,
          });
          if (outcome === 'cancelled') return;
          if (outcome === 'timeout') {
            showMessage('loading', t('skills.messages.rebuildStillRunning'));
            return;
          }
        } else if (!data.success) {
          throw new Error(data.detail || t('skills.messages.rebuildFailed', { detail: '' }));
        }
        if (isCancelled()) return;
        showMessage('success', t('skills.messages.rebuildCompleted'));
        // 重建的技能仍是当前选中时才刷新详情与版本；用户已切走时不回写，
        // 避免把正在看的其他技能详情覆盖回旧技能
        if (selectedSkillRef.current?.name === skillName) {
          fetchSkillDetail(skillName);
          fetchSkillVersions(skillName);
        }
      } catch (error) {
        console.error(error);
        if (isCancelled()) return;
        const detail = error instanceof Error ? error.message : String(error);
        showMessage('error', t('skills.messages.rebuildFailed', { detail }));
      } finally {
        // 只有最新一轮重建负责解锁 loading，避免被取消的旧轮次提前复位
        if (generation === rebuildSeqRef.current) {
          setRebuildLoading(false);
        }
      }
    },
    [withSession, fetchSkillDetail, fetchSkillVersions, showMessage, t],
  );

  // 当左边栏切换到技能页面时，或切换到"我的技能"页签时，调用 list 接口
  useEffect(() => {
    const prevIsActive = prevIsActiveRef.current;
    const isInitialMount = !mountedRef.current;
    mountedRef.current = true;

    // 场景1：从其他页面切换到技能页面（isActive 变为 true），或首次挂载且已激活
    if (isActive && (!prevIsActive || isInitialMount)) {
      fetchSkills();
    }

    // 场景2：在技能页面内切换到"我的技能"页签（isActive 保持 true，activeTab 变化）
    if (isActive && prevIsActive && activeTab === 'my') {
      fetchSkills();
    }

    // 更新 ref
    prevIsActiveRef.current = isActive;
  }, [isActive, activeTab, fetchSkills]);

  const handleOpenSkill = useCallback(
    (skillName: string) => {
      // 从列表/其他入口打开详情：清空导航栈，回到根层级
      setDetailNavStack([]);
      fetchSkillDetail(skillName);
    },
    [fetchSkillDetail],
  );

  // 技能包详情内打开成员：记录当前包名，供返回上一层使用
  const handleOpenPackMember = useCallback(
    (memberName: string) => {
      setDetailNavStack((stack) =>
        selectedSkill && selectedSkill.name !== memberName ? [...stack, selectedSkill.name] : stack,
      );
      fetchSkillDetail(memberName);
    },
    [selectedSkill, fetchSkillDetail],
  );

  // 返回上一层：成员详情 → 所属技能包详情；无上级时回到列表
  const handleBackOneLevel = useCallback(() => {
    const parent = detailNavStack[detailNavStack.length - 1];
    if (parent) {
      setDetailNavStack((stack) => stack.slice(0, -1));
      fetchSkillDetail(parent);
      return;
    }
    setSelectedSkill(null);
    detailGuardRef.current.invalidate();
    setDetailState('idle');
  }, [detailNavStack, fetchSkillDetail]);

  // 直接回到列表（卸载等场景）：同时清空导航栈
  const handleBackToList = useCallback(() => {
    setDetailNavStack([]);
    setSelectedSkill(null);
    detailGuardRef.current.invalidate();
    setDetailState('idle');
  }, []);

  // 新建会话并将技能选中到输入框：只有集群技能进集群模式，其余（普通技能、技能包等）固定单 agent
  const handleGoToChat = useCallback((
    skillName: string,
    skillType?: string,
    resetAttachmentDrafts = false,
    capability?: string,
  ) => {
    window.dispatchEvent(
      new CustomEvent('jiuwen:new-conversation', {
        detail: {
          skillName,
          mode: skillType === 'swarm_skill' ? ('team' as const) : ('agent' as const),
          preserveDraft: true,
          resetAttachmentDrafts,
          ...(capability
            ? { metadata: { scene: 'use_builtin_capability', capability } }
            : {}),
        },
      }),
    );
  }, []);

  const renderHubSkillAction = useCallback(
    (skill: MarketplacePluginItem) => {
      const localName = resolveMarketplaceInstalledLocalName(skill, skills, installedSkillNames);
      if (localName) {
        const capability = builtinCapabilityForMarketplaceSkill(skill, localName);
        return {
          icon: <NewConversationIcon aria-hidden />,
          onClick: () => handleGoToChat(
            localName,
            skill.plugin_type === 'swarmskill' ? 'swarm_skill' : undefined,
            false,
            capability,
          ),
          tooltip: t('skills.actions.goTry'),
        };
      }
      const isInstalling = actionTarget === `install:${skill.identifier || skill.asset_id}`;
      return {
        icon: isInstalling ? (
          <LoadingSpinner />
        ) : (
          <svg fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M12 5v14M5 12h14" />
          </svg>
        ),
        onClick: () => handleInstallHubSkill(skill),
        disabled: isInstalling,
        tooltip: isInstalling ? undefined : t('skills.actions.install'),
      };
    },
    [skills, installedSkillNames, handleGoToChat, handleInstallHubSkill, actionTarget, t],
  );

  // 新建会话：skill-creator（所有 Skill Creator 统一入口）chip + "帮我修改这个技能" + 该技能 chip
  const handleEditSkill = useCallback(
    (skillName: string, skillType?: string) => {
      window.dispatchEvent(
        new CustomEvent('jiuwen:new-conversation', {
          detail: {
            skillName: 'workswarm-builtin',
            suffixText: t('skills.chatPrompts.editSkill'),
            secondSkillName: skillName,
            ...(skillType === 'swarm_skill' ? { mode: 'team' as const } : {}),
            metadata: {
              scene: 'edit_skill',
              target_skill: skillName,
              ...(skillType ? { target_skill_type: skillType } : {}),
            },
          },
        }),
      );
    },
    [t],
  );

  // 通过聊天创建：新建会话，选中 skill-creator（统一入口）并在 chip 后追加创建提示文字。
  // skill-creator 走单 Agent；显式 mode，避免仍停在集群模式或未发送的 team 草稿。
  const handleCreateViaChat = useCallback(() => {
    window.dispatchEvent(
      new CustomEvent('jiuwen:new-conversation', {
        detail: {
          skillName: 'workswarm-builtin',
          suffixText: t('skills.chatPrompts.createSkill'),
          mode: 'agent' as const,
          metadata: { scene: 'create_skill' },
        },
      }),
    );
  }, [t]);

  const createUploadError = useCallback(
    (
      code: string | undefined,
      status: number,
      detailKey?: string,
      detailParams?: Record<string, unknown>,
    ) => {
      const message = resolveUploadErrorMessage(code, status, detailKey, detailParams, t);
      return Object.assign(new Error(message), {
        code,
        status,
        detailKey: detailKey?.trim() || undefined,
        detailParams,
      });
    },
    [t],
  );

  const uploadTempFile = useCallback(
    async (
      file: File,
      options?: { onProgress?: (progress: SkillUploadProgress) => void; signal?: AbortSignal },
    ): Promise<string> => {
      const form = new FormData();
      form.append('file', file);
      // XHR 直传 multipart：上传百分比 + 显式超时 + 可中止（#8133）。
      options?.onProgress?.({ stage: 'uploading', percent: 0 });
      const { status, json } = await uploadWithProgress('/file-api/skills/upload-temp', form, {}, {
        onProgress: (percent) => options?.onProgress?.({ stage: 'uploading', percent }),
        signal: options?.signal,
        timeoutMs: SKILL_UPLOAD_TIMEOUT_MS,
      });
      const uploadData = (json ?? {}) as {
        path?: string;
        code?: string;
        detail_key?: string;
        detail_params?: Record<string, unknown>;
      };
      if (status < 200 || status >= 300 || !uploadData.path) {
        throw createUploadError(
          uploadData.code,
          status,
          uploadData.detail_key,
          uploadData.detail_params,
        );
      }
      return uploadData.path;
    },
    [createUploadError],
  );

  /** 释放两阶段上传的临时文件；失败由服务端 TTL 兜底，不打断用户流程 */
  const discardTempFile = useCallback(async (path: string) => {
    try {
      const response = await gatewayFetch('/file-api/skills/upload-discard', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      if (!response.ok) {
        console.warn(`discard skill upload failed: HTTP ${response.status}`);
      }
    } catch (error) {
      console.warn('discard skill upload failed', error);
    }
  }, []);

  const resolveOverwritePrompt = useCallback((confirmed: boolean) => {
    const resolve = overwriteResolverRef.current;
    overwriteResolverRef.current = null;
    setOverwritePrompt(null);
    resolve?.(confirmed);
  }, []);

  /** 取消进行中的读取/上传；落盘与安装阶段卡片不提供取消按钮。 */
  const cancelSkillUpload = useCallback(() => {
    uploadAbortRef.current?.abort();
  }, []);

  /** 把已落到 Pod 的 ZIP 安装到 workspace；prepare 负责把文件送到 Pod。 */
  const importSkillPackage = useCallback(
    async (
      file: File,
      prepare: (file: File) => Promise<{ path: string; cleanup?: () => Promise<void> }>,
      confirmOverwrite?: (message: string) => boolean | Promise<boolean>,
    ) => {
      const controller = new AbortController();
      uploadAbortRef.current = controller;
      setActionTarget('import_local');
      setMessage(null);
      setMessageType(null);
      setUploadMeta({ fileName: file.name, sizeMb: (file.size / (1024 * 1024)).toFixed(1) });
      setUploadProgress({ stage: 'uploading', percent: 0 });
      let cleanup: (() => Promise<void>) | undefined;
      try {
        const prepared = await prepare(file);
        cleanup = prepared.cleanup;
        const path = prepared.path;

        // Step 2: 通过 WebSocket / HTTP 调用 skills.import_upload
        const doImport = async (overwrite: boolean) => {
          setUploadProgress({ stage: 'installing' });
          const data = await webRequest<{
            success: boolean;
            detail?: string;
            message?: string;
            skill?: { name?: string };
            code?: string;
            detail_key?: string;
            detail_params?: Record<string, unknown>;
          }>(
            'skills.import_upload',
            withSession({
              path,
              overwrite,
            }),
            // 大包解包安装可能超过默认 15s；与 file.import_url 同量级（#8133）。
            { timeoutMs: 120_000 },
          );
          if (!data.success) {
            const err = new Error(data.detail || data.message || t('skills.errors.importFailed')) as Error & {
              code?: string;
              detailKey?: string;
              detailParams?: Record<string, unknown>;
            };
            err.code = data.code;
            err.detailKey = data.detail_key;
            err.detailParams = data.detail_params;
            throw err;
          }
          return data;
        };

        let data;
        try {
          data = await doImport(false);
        } catch (error) {
          const code = (error as Error & { code?: string }).code;
          if (code === 'SKILL_ALREADY_EXISTS' || code === 'SKILL_IMPORT_OVERWRITE_REQUIRED') {
            const msg = error instanceof Error ? error.message : String(error);
            const localized = errorToMessage(error, t) || msg;
            const confirmMessage = confirmOverwrite
              ? localized
              : `${localized}\n${t('skills.overwriteConfirm')}`;
            const overwrite = confirmOverwrite
              ? await confirmOverwrite(confirmMessage)
              : window.confirm(confirmMessage);
            if (!overwrite) {
              // 浏览器拦截重复 confirm 时会静默返回 false，必须给出可见反馈，
              // 避免“无成功也无失败”的静默卡死（改自真实故障复盘）。
              showMessage('info', t('skills.messages.overwriteCancelled'));
              return;
            }
            data = await doImport(true);
          } else {
            throw error;
          }
        }

        setUploadProgress(null);
        setUploadMeta(null);
        showMessage('success', t('skills.messages.imported', { name: data.skill?.name || file.name }));
        await fetchSkills();
        if (data.skill?.name) {
          await fetchSkillDetail(data.skill.name);
        }
      } catch (error) {
        // 用户主动取消：静默，进度卡片随 finally 清除。
        // REQUEST_ABORTED 在 WS 通道仅来自用户 signal；AbortError 还需确认是自己的 controller 被 abort，
        // 以排除上下文换代（重连/登录回跳/声明刷新）——后者给本地化提示，避免落回「无反应」。
        const err = error as { name?: string; code?: string };
        if (err?.name === 'AbortError' || err?.code === 'REQUEST_ABORTED') {
          if (controller.signal.aborted) return;
          showMessage('error', t('skills.errors.uploadInterrupted'));
          return;
        }
        const code = (error as Error & { code?: string }).code;
        if (code === 'SKILL_UPLOAD_LOCAL_SKILL_DISABLED') {
          showMessage('error', t('skills.errors.localSkillUploadDisabled'));
        } else if (code === 'SKILL_UPLOAD_POLICY_UNAVAILABLE') {
          showMessage('error', t('skills.errors.localSkillUploadUnavailable'));
        } else {
          console.error(error);
          showErrorToast(error, 'skills.errors.importFailedHint');
        }
      } finally {
        if (cleanup) {
          try {
            await cleanup();
          } catch (error) {
            console.error('[skill-upload] cleanup failed', error);
          }
        }
        setUploadProgress(null);
        setUploadMeta(null);
        uploadAbortRef.current = null;
        setActionTarget(null);
      }
    },
    [fetchSkills, fetchSkillDetail, t, withSession, showMessage, setMessage, setMessageType],
  );

  /** 上传技能 .zip 包：先上传到临时目录，再通过 WebSocket 调用 skills.import_upload */
  const handleSkillUpload = useCallback(
    (file: File) =>
      importSkillPackage(file, async (picked) => {
        const path = await uploadTempFile(picked, {
          onProgress: setUploadProgress,
          signal: uploadAbortRef.current?.signal,
        });
        return {
          path,
          cleanup: () => {
            // 不等待释放请求，避免网络异常时把上传按钮的 loading 态拖住
            void discardTempFile(path);
            return Promise.resolve();
          },
        };
      }),
    [discardTempFile, importSkillPackage, uploadTempFile],
  );

  /** 企业版：直传控制面 /manager-api/v1/workspace-assets/upload，绕过 agent-gateway。 */
  const handleEnterpriseSkillUpload = useCallback(
    async (file: File) => {
      if (actionTarget) return;
      uploadAbortRef.current?.abort();
      const controller = new AbortController();
      uploadAbortRef.current = controller;
      setActionTarget('upload');
      setMessage(null);
      setMessageType(null);
      setUploadMeta({ fileName: file.name, sizeMb: (file.size / (1024 * 1024)).toFixed(1) });
      setUploadProgress({ stage: 'uploading', percent: 0 });
      try {
        setUploadProgress({ stage: 'installing' });
        const result = await uploadEnterpriseAssetZipDirect({
          assetType: 'skill',
          file,
          filename: file.name,
          fetcher: (input, init) =>
            managerAuthenticatedFetch(input, { ...init, signal: controller.signal }),
        });
        const uploadedName =
          typeof result.asset_id === 'string' && result.asset_id
            ? result.asset_id
            : file.name;
        setUploadProgress(null);
        setUploadMeta(null);
        showMessage('success', t('skills.messages.imported', { name: uploadedName }));
        await fetchSkills();
      } catch (error) {
        const err = error as { name?: string; code?: string };
        if (err?.name === 'AbortError' || err?.code === 'REQUEST_ABORTED') {
          if (controller.signal.aborted) return;
          showMessage('error', t('skills.errors.uploadInterrupted'));
          return;
        }
        console.error(error);
        showErrorToast(error, 'skills.errors.importFailedHint');
      } finally {
        if (uploadAbortRef.current === controller) {
          uploadAbortRef.current = null;
        }
        setUploadProgress(null);
        setUploadMeta(null);
        setActionTarget(null);
      }
    },
    [actionTarget, fetchSkills, showErrorToast, showMessage, t],
  );

  /** 知识转技能：先上传文件到临时目录（如有），再通过 WebSocket 调用 skills.create_from_knowledge */
  const handleCreateFromKnowledge = useCallback(
    async (params: { file?: File | null; link?: string; skillDescription?: string }) => {
      setActionTarget('import_local');
      setKnowledgeTaskCount((prev) => prev + 1);
      // 进度由常驻 knowledge banner 展示，避免被广场安装等其它 toast 覆盖。
      setMessage(null);
      setMessageType(null);
      let filePath = '';
      // 仅在 RPC 确认终态后才由前端释放临时文档；超时/断连等未确认终态交给 Agent 侧与 TTL。
      let rpcSettled = false;
      try {
        let link = '';

        if (params.file) {
          filePath = await uploadTempFile(params.file);
        } else if (params.link) {
          link = params.link;
        } else {
          showMessage('error', t('skills.errors.importFailed'));
          return;
        }

        type KnowledgeResult = {
          success: boolean;
          detail?: string;
          message?: string;
          code?: string;
          skill_name?: string;
          skill?: { name?: string };
        };

        const doCreate = async () => {
          const data = await webRequest<KnowledgeResult>(
            'skills.create_from_knowledge',
            withSession({
              ...(filePath ? { file_path: filePath } : { link }),
              skill_description: params.skillDescription || '',
            }),
            // 知识转技能可能较久，给足前端等待窗口（与 Gateway 默认 unary 600s 同量级）。
            { timeoutMs: 600000 },
          );
          return data;
        };

        let data = await doCreate();
        // 收到响应（成功或失败）即确认终态，此后源文档不再被本链路使用。
        rpcSettled = true;
        if (!data.success) {
          const skillName = data.skill_name || data.skill?.name || '';
          if (data.code === 'SKILL_ALREADY_EXISTS' || data.code === 'SKILL_IMPORT_OVERWRITE_REQUIRED') {
            showMessage(
              'error',
              skillName
                ? t('skills.errors.knowledgeSkillExists', { name: skillName })
                : data.detail || data.message || t('skills.errors.knowledgeSkillExistsGeneric'),
            );
            return;
          }
          throw new Error(data.detail || data.message || t('skills.errors.importFailed'));
        }

        showMessage('success', t('skills.messages.knowledgeSkillCreated'));
        await fetchSkills();
      } catch (error) {
        console.error(error);
        const code = (error as { code?: string } | null)?.code;
        // 传输层与网关层不确定码意味着 RPC 未必到达终态：前端超时（REQUEST_*）、
        // WS 断连（WS_*）、上下文切换（CONTEXT_CHANGED_*），以及网关等待 Agent
        // 响应超时/断连下发的 AGENT_SERVER_TIMEOUT / AGENT_SERVER_CONNECTION_CLOSED
        // （对齐 commitSessionMode UNCERTAIN_CODES 与 office-addin conversationModel
        // 先例）。此时 Agent 静默任务可能仍在按路径读取源文档，不在前端释放，交给
        // Agent 侧终态清理与 24h TTL 兜底；其余错误（含服务端错误响应、上传失败）视为已终态。
        if (!/^(REQUEST_|WS_|CONTEXT_CHANGED|AGENT_SERVER_)/.test(code ?? '')) rpcSettled = true;
        const payload = (error as { payload?: { skill_name?: string; code?: string } } | null)?.payload;
        const skillName = payload?.skill_name || '';
        if (
          code === 'SKILL_ALREADY_EXISTS' ||
          code === 'SKILL_IMPORT_OVERWRITE_REQUIRED' ||
          payload?.code === 'SKILL_ALREADY_EXISTS'
        ) {
          showMessage(
            'error',
            skillName
              ? t('skills.errors.knowledgeSkillExists', { name: skillName })
              : errorToMessage(error, t) || t('skills.errors.knowledgeSkillExistsGeneric'),
          );
          return;
        }
        showErrorToast(error, 'skills.errors.importFailedHint');
      } finally {
        // RPC 确认终态（收到响应，无论成败）后临时文档不再有保留价值；不等待释放请求，避免拖住 loading 态。
        // 知识转技能没有“同名覆盖确认后复用同一路径重试”的流程，可安全释放；
        // 超时/断连未确认终态时不在前端释放，避免删掉 Agent 静默任务仍在读取的源文档。
        if (filePath && rpcSettled) void discardTempFile(filePath);
        let remaining = 0;
        setKnowledgeTaskCount((prev) => {
          remaining = Math.max(0, prev - 1);
          return remaining;
        });
        if (remaining <= 0) {
          setActionTarget(null);
        }
      }
    },
    [uploadTempFile, discardTempFile, fetchSkills, t, withSession, showMessage, setMessage, setMessageType],
  );

  const handleMarketplaceCategoryChange = useCallback(
    (nextCategory: (typeof MARKETPLACE_CATEGORIES)[number]) => {
      if (nextCategory === marketplaceCategory) return;

      invalidateHubFetch();
      setSearch('');
      setMarketplaceSubView('list');
      setMarketplaceCategory(nextCategory);
    },
    [marketplaceCategory, invalidateHubFetch, setMarketplaceSubView],
  );

  const handleSearchChange = useCallback(
    (nextSearch: string) => {
      const nextKeyword = nextSearch.trim();

      if (
        !enterpriseEdition &&
        activeTab === 'marketplace' &&
        nextKeyword !== search.trim()
      ) {
        invalidateHubFetch();
        setMarketplaceSubView('list');
      }
      if (activeTab === 'my' && nextKeyword !== search.trim()) {
        setBatchSelectedKeys(new Set());
        setBatchFailureReasons({});
      }

      setSearch(nextSearch);
    },
    [activeTab, enterpriseEdition, search, invalidateHubFetch, setMarketplaceSubView],
  );

  // 统一资产导出：assets.export → 短效链接下载保存；错误按 ASSET_* 契约码映射 i18n。
  const handleExportSkill = useCallback(
    async (skillName: string, skillType?: string) => {
      if (!skillName || exportingSkill) return;
      setExportingSkill(true);
      showMessage('loading', t('skills.actions.exportingSkill', { name: skillName }));
      try {
        const result = await exportAssetToLocalFile({
          kind: skillType === 'skillpack' ? 'skillpack' : 'skill',
          local_id: skillName,
        });
        if (result.outcome === 'cancelled') {
          showMessage('success', t('skills.actions.exportCancelled'));
        } else {
          showMessage('success', t('skills.actions.exportSuccess', { name: skillName }));
        }
      } catch (error) {
        const key =
          error instanceof AssetTransferError ? assetIssueKey(error.code) : assetIssueKey(error);
        showMessage('error', t(key, { name: skillName }));
      } finally {
        setExportingSkill(false);
      }
    },
    [exportingSkill, showMessage, t],
  );

  const handleUninstall = useCallback(
    async (pluginName: string) => {
      if (!pluginName || batchSubmitting || batchSelecting) return;
      const confirmed = window.confirm(t('skills.uninstallConfirm', { pluginName }));
      if (!confirmed) return;

      setActionTarget(`uninstall:${pluginName}`);
      setMessage(null);
      setMessageType(null);
      try {
        const data = await webRequest<{
          success: boolean;
          detail?: string;
          message?: string;
          detail_key?: string;
        }>(
          'skills.uninstall',
          withSession({
            name: pluginName,
          }),
        );
        if (!data.success) {
          throw new Error((data.detail_key ? t(data.detail_key) : '') || data.detail || data.message || t('skills.errors.uninstallFailed'));
        }
        showMessage('success', t('skills.messages.uninstalled', { pluginName }));
        await fetchSkills();
        handleBackToList();
      } catch (error) {
        console.error(error);
        showErrorToast(error, 'skills.errors.uninstallFailedHint');
      } finally {
        setActionTarget(null);
      }
    },
    [fetchSkills, handleBackToList, t, withSession, showMessage, setMessage, setMessageType, showErrorToast, batchSubmitting, batchSelecting],
  );

  const exitBatchSelection = useCallback(() => {
    setBatchSelecting(false);
    setBatchConfirmOpen(false);
    setBatchSelectedKeys(new Set());
    setBatchFailureReasons({});
  }, []);

  useEffect(() => {
    if (!batchSelecting) return;
    if (activeTab !== 'my' || selectedSkill) {
      exitBatchSelection();
    }
  }, [activeTab, batchSelecting, selectedSkill, exitBatchSelection]);

  // 2026-08-25：改用 utils/mySkills.ts 的共享 isSkillInstalled/filterEnabledMySkills，跟"手动创建
  // 插件"的"添加技能"弹窗（CreatePluginPage.tsx）共用同一份"已启用"判定规则，见该文件头注释。
  const mySkillsFiltered = useMemo(() => {
    let filtered = visibleSkills;
    switch (mySkillsSubTab) {
      case 'enabled':
        filtered = filterEnabledMySkills(visibleSkills, installedSkillNames);
        break;
      case 'disabled':
        filtered = filtered.filter((s) => s.enabled === false);
        break;
      case 'builtin':
        filtered = filtered.filter((s) => s.source === 'builtin' || s.source_type === 'builtin');
        break;
      case 'prebuilt':
        filtered = filtered.filter((s) => s.source_type === 'prebuilt');
        break;
      case 'local':
        filtered = filtered.filter((s) => isLocalSkill(s));
        break;
      case 'user':
        // 广场：从技能广场安装的 source_type=user；本地扫描/导入单独进「本地」页签
        filtered = filtered.filter((s) => s.source_type === 'user' && !isLocalSkill(s));
        break;
      default:
        // 企业版「全部」：本地 > 广场 > 预置 > 内置
        if (enterpriseEdition) {
          const priority = (s: SkillItem) => {
            if (isLocalSkill(s)) return 0;
            if (s.source_type === 'user') return 1;
            if (s.source_type === 'prebuilt') return 2;
            if (s.source_type === 'builtin' || s.source === 'builtin') return 3;
            return 4;
          };
          filtered = [...visibleSkills].sort((a, b) => priority(a) - priority(b));
        }
        break;
    }
    return filtered;
  }, [visibleSkills, mySkillsSubTab, installedSkillNames, enterpriseEdition]);

  /**
   * 企业技能源面板安装态对照：只传带 origin 的已装技能 + 需名称回退的 builtin/prebuilt。
   * 不能传 skills 全量，否则同名广场自装/本地技能会把未装企业源条目误判为已安装。
   */
  const enterpriseSourceLocalSkills = useMemo(
    () =>
      skills
        .filter(
          (s) =>
            Boolean(String(s.origin || '').trim()) || isBuiltinSkill(s) || isPrebuiltSkill(s),
        )
        .map((s) => ({
          name: s.name,
          display_name: s.display_name,
          origin: s.origin,
          skill_type: s.skill_type,
          source_type: s.source_type,
        })),
    [skills],
  );

  // 类型页签切分（口径与技能广场一致）：团队技能 = swarm_skill，多模态技能 =
  // multimodal_skill，技能包 = skillpack；「技能」页签只留普通技能。
  // 每个页签下的卡片都按「已添加技能 / 内置技能」两组呈现。
  const teamMySkills = useMemo(
    () => mySkillsFiltered.filter((s) => s.skill_type === 'swarm_skill'),
    [mySkillsFiltered],
  );
  const multimodalMySkills = useMemo(
    () => mySkillsFiltered.filter((s) => s.skill_type === 'multimodal_skill'),
    [mySkillsFiltered],
  );
  const packMySkills = useMemo(
    () => mySkillsFiltered.filter((s) => s.skill_type === 'skillpack'),
    [mySkillsFiltered],
  );
  const kindSkills = useMemo(() => {
    switch (mySkillsKindFilter) {
      case 'skill':
        return mySkillsFiltered.filter(
          (s) =>
            s.skill_type !== 'skillpack' &&
            s.skill_type !== 'swarm_skill' &&
            s.skill_type !== 'multimodal_skill',
        );
      case 'team':
        return teamMySkills;
      case 'multimodal':
        return multimodalMySkills;
      case 'packs':
        return packMySkills;
      default:
        return mySkillsFiltered;
    }
  }, [mySkillsKindFilter, mySkillsFiltered, teamMySkills, multimodalMySkills, packMySkills]);
  const kindAddedSkills = useMemo(
    () => kindSkills.filter((s) => !isBuiltinSkill(s)),
    [kindSkills],
  );
  const kindBuiltinSkills = useMemo(
    () => kindSkills.filter((s) => isBuiltinSkill(s)),
    [kindSkills],
  );
  const batchVisibleSkills = useMemo(
    () => [...kindAddedSkills, ...kindBuiltinSkills],
    [kindAddedSkills, kindBuiltinSkills],
  );
  const batchSelectableSkills = useMemo(
    () => visibleBatchUninstallableSkills(batchVisibleSkills, enterpriseEdition),
    [batchVisibleSkills, enterpriseEdition],
  );
  const batchSelectedSkills = useMemo(
    () => batchSelectableSkills.filter((skill) => batchSelectedKeys.has(skillBatchListKey(skill))),
    [batchSelectableSkills, batchSelectedKeys],
  );
  const batchAllVisibleSelected =
    batchSelectableSkills.length > 0 &&
    batchSelectableSkills.every((skill) => batchSelectedKeys.has(skillBatchListKey(skill)));

  const toggleBatchSkill = useCallback((skill: SkillItem) => {
    if (batchSubmitting || !isBatchUninstallableSkill(skill, enterpriseEdition)) return;
    const key = skillBatchListKey(skill);
    setBatchFailureReasons((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    setBatchSelectedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, [batchSubmitting, enterpriseEdition]);

  const toggleBatchSelectAll = useCallback(() => {
    if (batchSubmitting) return;
    setBatchFailureReasons({});
    if (batchAllVisibleSelected) {
      setBatchSelectedKeys(new Set());
      return;
    }
    setBatchSelectedKeys(new Set(batchSelectableSkills.map((skill) => skillBatchListKey(skill))));
  }, [batchAllVisibleSelected, batchSelectableSkills, batchSubmitting]);

  const handleBatchUninstall = useCallback(async () => {
    if (batchSubmitLock.current || !canSubmitBatchUninstall(batchSelectedSkills.length)) return;
    const selected = batchSelectedSkills;
    const items = buildBatchUninstallItems(selected, installedSkillMap);
    batchSubmitLock.current = true;
    setBatchSubmitting(true);
    try {
      const data = await webRequest<{
        success: boolean;
        succeeded_count?: number;
        failed_count?: number;
        error_code?: string;
        error_message?: string;
        results?: BatchUninstallResultItem[];
      }>(
        'skills.uninstall_batch',
        withSession({ items }),
        { timeoutMs: BATCH_UNINSTALL_TIMEOUT_MS },
      );
      const results = Array.isArray(data.results) ? data.results : [];
      if (results.length === 0) {
        const key = batchUninstallErrorKey(data.error_code);
        showMessage('error', t(key));
        return;
      }
      await fetchSkills();
      if (data.success) {
        showMessage('success', t('skills.batchUninstall.success', { count: data.succeeded_count ?? results.length }));
        exitBatchSelection();
        return;
      }
      const failedSkills = retainFailedBatchSkills(selected, results, installedSkillMap);
      const reasons: Record<string, string> = {};
      for (const skill of failedSkills) {
        const name = installedSkillMap.get(skill.name)?.plugin_name || skill.name;
        const origin = String(skill.origin || '').trim();
        const result = results.find(
          (item) => item.name === name && String(item.origin || '').trim() === origin && !item.success,
        );
        const key = result?.detail_key || batchUninstallErrorKey(result?.error_code);
        const translated = t(key);
        reasons[skillBatchListKey(skill)] =
          translated && translated !== key ? translated : result?.error_message || t('skills.batchUninstall.errors.failed');
      }
      setBatchSelecting(true);
      setBatchSelectedKeys(new Set(failedSkills.map((skill) => skillBatchListKey(skill))));
      setBatchFailureReasons(reasons);
      showMessage('error', t('skills.batchUninstall.partial', {
        succeeded: data.succeeded_count ?? 0,
        failed: data.failed_count ?? failedSkills.length,
      }));
    } catch (error) {
      console.error(error);
      showMessage('error', t('skills.batchUninstall.unknown'));
      await fetchSkills();
      exitBatchSelection();
    } finally {
      batchSubmitLock.current = false;
      setBatchSubmitting(false);
      setBatchConfirmOpen(false);
    }
  }, [batchSelectedSkills, exitBatchSelection, fetchSkills, installedSkillMap, showMessage, t, withSession]);

  /** 判断技能是否为技能包（接口标记 skillpack，或技能名与所属插件名一致） */
  const isSkillPackage = useCallback(
    (skill: SkillItem): boolean => {
      if (skill.skill_type === 'skillpack') return true;
      const plugin = installedSkillMap.get(skill.name);
      return Boolean(plugin && plugin.plugin_name === skill.name && plugin.skills.length > 1);
    },
    [installedSkillMap],
  );

  const toggleOneSkill = useCallback(
    async (skillName: string) => {
      setActionTarget(`toggle:${skillName}`);
      try {
        // 当前目标状态：优先取详情页状态（成员技能不在顶层列表中，
        // 从列表取会恒判为 false，导致禁用后无法再启用）
        const isSelfDetail = selectedSkill?.name === skillName;
        const listSkill = skills.find((s) => s.name === skillName);
        const currentEnabled = isSelfDetail ? selectedSkill?.enabled !== false : listSkill?.enabled !== false;
        const newEnabled = !currentEnabled;

        // 二次确认以服务端实时探测为准：skills.toggle(dry_run) 返回该技能
        // 当前关联的技能包列表，不依赖页面缓存的列表数据。
        // 成员技能启用/禁用都会影响所属技能包的可用性，两个方向都确认
        let parentPacks: string[] = [];
        try {
          const probe = await webRequest<{ success: boolean; parent_skillpacks?: string[] }>(
            'skills.toggle',
            withSession({ name: skillName, enabled: newEnabled, dry_run: true }),
          );
          if (probe.success) parentPacks = probe.parent_skillpacks ?? [];
        } catch {
          // 探测失败不阻塞切换：保持与旧行为一致（直接切换，不弹窗）
        }
        if (parentPacks.length > 0) {
          const confirmed = window.confirm(t('skills.packMemberToggleConfirm', { packs: parentPacks.join('、') }));
          if (!confirmed) return;
        }

        const result = await webRequest<{
          success: boolean;
          name: string;
          enabled: boolean;
          detail?: string;
          detail_key?: string;
        }>('skills.toggle', withSession({ name: skillName, enabled: newEnabled }));

        if (!result.success) {
          throw new Error((result.detail_key ? t(result.detail_key) : '') || result.detail || 'Failed to toggle skill');
        }

        setSkills((prev) => prev.map((s) => (s.name === skillName ? { ...s, enabled: newEnabled } : s)));

        // 详情回写按“此刻的选中”判断（applyToggleToSelection 纯函数）：
        // await 期间用户切到别的技能时不写，避免旧技能把已切换的详情页拉回来
        setSelectedSkill((prev) => applyToggleToSelection(prev, skillName, newEnabled));

        // 仅成员技能影响技能包聚合状态，确认后才刷新列表与技能包详情；
        // 无技能包关联的技能保持轻量更新，不重新拉取列表
        if (parentPacks.length > 0) {
          await fetchSkills();
          // 用选中镜像判断“当前是否仍在看一个不含被切技能的技能包”，
          // 不再依赖点击时的旧 selectedSkill 闭包
          const current = selectedSkillRef.current;
          if (current && isSkillPackage(current) && current.name !== skillName) {
            const data = await webRequest<SkillDetail>('skills.get', withSession({ name: current.name }));
            // 拉取期间选中又变了就放弃回写
            if (selectedSkillRef.current?.name === current.name) {
              setSelectedSkill(normalizeSkillItem(data));
            }
          }
        }
      } catch (error) {
        console.error('Failed to toggle skill enabled:', error);
        const detail = error instanceof Error ? error.message.trim() : '';
        showMessage('error', detail || t('skills.setEnabledError'));
      } finally {
        setActionTarget(null);
      }
    },
    [skills, selectedSkill, isSkillPackage, fetchSkills, withSession, showMessage, t],
  );
  const toggleChainRef = useRef<Promise<void>>(Promise.resolve());
  const toggleSkillDisabled = useCallback(
    (skillName: string) => {
      const previous = toggleChainRef.current.catch(() => undefined);
      let release = () => {};
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      toggleChainRef.current = previous.then(() => gate);
      return previous.then(() => toggleOneSkill(skillName)).finally(release);
    },
    [toggleOneSkill],
  );

  const renderMySkillCard = (skill: SkillItem) => {
    const displayName = skill.display_name || skill.name;
    const isDisabled = skill.enabled === false;
    const isToggling = actionTarget?.startsWith('toggle:') ?? false;
    const isUninstalling = actionTarget === `uninstall:${installedSkillMap.get(skill.name)?.plugin_name || skill.name}`;
    const isPackage = isSkillPackage(skill);
    // 技能包含有已卸载成员时整包被禁用，不允许直接启用（需重新下载完整技能包）
    const isPackBlocked = isPackage && (skill.blocked_members?.length ?? 0) > 0;
    const listKey = skill.path || `${skill.source || 'local'}:${skill.name}`;

    const titleEndContent = skill.has_evolutions ? (
      <button
        onClick={(e) => {
          e.stopPropagation();
          handleOpenSkill(skill.name);
          setDetailTab('experience');
        }}
        className="relative shrink-0 w-5 h-5 flex items-center justify-center text-text-muted hover:text-text"
        title={t('skills.actions.viewEvolution')}
        data-testid="skill-panel-my-skill-card-evolution-btn"
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="lucide lucide-bell-dot-icon lucide-bell-dot"
        >
          <path d="M10.268 21a2 2 0 0 0 3.464 0" />
          <path d="M11.68 2.009A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673c-.824-.85-1.678-1.731-2.21-3.348" />
          <circle cx="18" cy="5" r="3" />
        </svg>
      </button>
    ) : undefined;

    const labelTags: string[] = [];
    const builtinCard = isBuiltinSkill(skill);
    const prebuiltCard = isPrebuiltSkill(skill);
    const localCard = isLocalSkill(skill);
    // 内置/预置/本地已有类型标签，不再重复写「来源：…」
    if (!builtinCard && !prebuiltCard && !localCard) {
      labelTags.push(
        `${t('skills.sourceLabel')}: ${getSourceLabel(skill.source, t, skill.is_builtin_source, skill.source_type)}`,
      );
    }
    if (skill.skill_type === 'swarm_skill') {
      labelTags.push(t('skills.skillTypes.team'));
    } else if (skill.skill_type === 'multimodal_skill') {
      labelTags.push(t('skills.skillTypes.multimodal'));
    }
    // 技能包标签 + 成员数量（与"内置"标签同风格）
    if (isPackage) {
      labelTags.push(t('skills.skillPackTag'));
      if (typeof skill.member_count === 'number') {
        labelTags.push(t('skills.memberCountSuffix', { count: skill.member_count }));
      }
    }
    // 仅真正的内置/预置/本地打标签；广场安装即使与内置同名也不标「内置」
    if (prebuiltCard) {
      labelTags.push(t('skills.mySkillsTabs.prebuilt'));
    } else if (builtinCard) {
      labelTags.push(t('skills.mySkillsTabs.builtin'));
    } else if (localCard) {
      labelTags.push(t('skills.mySkillsTabs.local'));
    }

    const adminManaged = isAdminManagedSkill(skill, enterpriseEdition);
    const showEnableSwitch = shouldShowEnableSwitch(skill, enterpriseEdition);
    const actionContent = (
      <div className="flex items-center gap-1.5 shrink-0" onClick={(e) => e.stopPropagation()}>
        <div className="page-card-actions-hover flex items-center gap-1.5">
          {!adminManaged && !batchSelecting ? (
            <div className="relative group">
              <button
                type="button"
                className="w-7 h-7 flex items-center justify-center rounded-md hover:bg-secondary text-text-muted hover:text-text"
                data-testid="skill-panel-my-skill-card-menu"
              >
                <MoreIcon aria-hidden />
              </button>
              <div className="hidden group-hover:block">
                <div className="dropdown-menu">
                  {/* Keep parity with the detail menu: skillpack export is not supported by the asset adapter. */}
                  {skill.skill_type !== 'skillpack' ? (
                    <button
                      onClick={
                        exportingSkill
                          ? undefined
                          : (e: React.MouseEvent) => {
                              e.stopPropagation();
                              void handleExportSkill(skill.name, skill.skill_type);
                            }
                      }
                      disabled={exportingSkill}
                      className="flex items-center w-full px-3 py-2 text-xs text-left text-text hover:bg-secondary disabled:opacity-40 disabled:cursor-not-allowed"
                      data-testid="skill-panel-my-skill-card-menu-export"
                    >
                      {t('skills.actions.exportSkill')}
                    </button>
                  ) : null}
                  <button
                    onClick={
                      isDisabled
                        ? undefined
                        : (e: React.MouseEvent) => {
                            e.stopPropagation();
                            handleEditSkill(skill.name, skill.skill_type);
                          }
                    }
                    disabled={isDisabled}
                    className="flex items-center w-full px-3 py-2 text-xs text-left text-text hover:bg-secondary disabled:opacity-40 disabled:cursor-not-allowed"
                    data-testid="skill-panel-my-skill-card-menu-edit"
                  >
                    {t('skills.actions.edit')}
                  </button>
                  <button
                    onClick={
                      isUninstalling
                        ? undefined
                        : (e) => {
                            e.stopPropagation();
                            const plugin = installedSkillMap.get(skill.name);
                            handleUninstall(plugin?.plugin_name || skill.name);
                          }
                    }
                    disabled={isUninstalling}
                    className="flex items-center w-full px-3 py-2 text-xs text-left text-text hover:bg-secondary disabled:opacity-40 disabled:cursor-not-allowed"
                    data-testid="skill-panel-my-skill-card-menu-uninstall"
                  >
                    {t(isUninstalling ? 'skills.actions.uninstalling' : 'skills.actions.uninstall')}
                  </button>
                </div>
              </div>
            </div>
          ) : null}
          <MySkillGoTryButton
            disabled={isDisabled}
            onGo={() => handleGoToChat(skill.name, skill.skill_type)}
            tooltip={t('skills.actions.goTry')}
          />
        </div>
        {showEnableSwitch ? (
          <span title={isPackBlocked ? t('skills.packBlockedHint') : undefined} className="flex items-center">
            <Switch
              checked={!isDisabled}
              onChange={() => toggleSkillDisabled(skill.name)}
              disabled={isToggling || isPackBlocked}
            />
          </span>
        ) : null}
      </div>
    );

    const batchSelectable = isBatchUninstallableSkill(skill, enterpriseEdition);
    const batchChecked = batchSelectedKeys.has(listKey);
    return (
      <div key={listKey} className="min-w-0">
        <div className="flex items-start gap-2">
          {batchSelecting ? (
            <input
              type="checkbox"
              className="mt-4 h-4 w-4 shrink-0"
              checked={batchChecked}
              disabled={!batchSelectable || batchSubmitting}
              aria-label={displayName}
              title={batchSelectable ? batchFailureReasons[listKey] : t('skills.batchUninstall.protectedHint')}
              data-testid="skill-panel-my-skill-card-batch-checkbox"
              data-variant={listKey}
              onClick={(event) => event.stopPropagation()}
              onChange={() => toggleBatchSkill(skill)}
            />
          ) : null}
          <div className="min-w-0 flex-1">
            <PageCard
              onClick={() => {
                if (batchSelecting) {
                  toggleBatchSkill(skill);
                  return;
                }
                handleOpenSkill(skill.name);
              }}
              selected={batchSelecting ? batchChecked : undefined}
              testId="skill-panel-my-skill-card"
              variant={listKey}
              avatar={{ name: displayName }}
              title={displayName}
              titleEnd={titleEndContent}
              label={labelTags}
              actionSlot={actionContent}
              description={skill.description || t('skills.noDescription')}
            />
          </div>
        </div>
        {batchFailureReasons[listKey] ? (
          <p
            className="mt-1 text-xs text-warn"
            data-testid="skill-panel-my-batch-failure"
            data-variant={listKey}
          >
            {batchFailureReasons[listKey]}
          </p>
        ) : null}
      </div>
    );
  };

  const detailContent = useMemo(
    () => (selectedSkill?.content ? transformSkillContentImages(selectedSkill.content, selectedSkill.file_path) : ''),
    [selectedSkill],
  );

  const handleSelectHubSkill = useCallback(
    (skill: MarketplacePluginItem) => {
      setSelectedHubSkill(skill);
      fetchHubSkillDetail(skill);
    },
    [setSelectedHubSkill, fetchHubSkillDetail],
  );

  const handleBackToHubDetail = useCallback(() => {
    setMarketplaceSubView('list');
    setSelectedHubSkill(null);
    setHubDetail(null);
    setHubDetailState('idle');
    // 退出详情视图时作废在途的广场详情请求
    invalidateHubDetail();
  }, [setMarketplaceSubView, setSelectedHubSkill, setHubDetail, setHubDetailState, invalidateHubDetail]);

  const handleMainTabChange = useCallback(
    (tab: 'my' | 'marketplace' | 'graph') => {
      if (tab === 'marketplace') {
        // 与 setActiveTab 同批清空搜索，避免广场首帧沿用「我的技能」关键词
        if (activeTab === 'my') {
          setSearch('');
        }
        setActiveTab('marketplace');
      } else if (tab === 'my') {
        // 进入“我的技能”时始终清除其他页面遗留的搜索词
        if (activeTab !== 'my') {
          setSearch('');
        }

        // 只有从技能广场离开时才需要终止广场请求
        if (activeTab === 'marketplace' && !enterpriseEdition) {
          pauseHubFetching();
          setMarketplaceSubView('list');
        }
        setActiveTab('my');
      } else {
        // 企业版不展示技能图谱
        if (enterpriseEdition) return;
        if (activeTab === 'marketplace') {
          pauseHubFetching();
          setMarketplaceSubView('list');
        }
        setActiveTab('graph');
      }
    },
    [activeTab, enterpriseEdition, pauseHubFetching, setMarketplaceSubView],
  );

  // 企业版页签收敛后，若残留 graph 状态则回落到广场
  useEffect(() => {
    if (enterpriseEdition && activeTab === 'graph') {
      setActiveTab('marketplace');
    }
  }, [enterpriseEdition, activeTab]);

  // 企业版：拉取可搜索技能源，生成广场子页签（SwarmSkills / 其他源）
  useEffect(() => {
    if (!enterpriseEdition) return;
    let cancelled = false;
    void fetchEnterpriseSkillSources(sessionId).then((sources) => {
      if (cancelled) return;
      const enabled = sources ?? [];
      // null = 探测失败，保留旧列表，避免瞬态故障清空页签
      if (sources === null) return;
      setEnterpriseSources(enabled);
      setMarketplaceSourceId((current) => {
        if (current && enabled.some((s) => s.source_id === current)) return current;
        return enabled[0]?.source_id || '';
      });
    });
    return () => {
      cancelled = true;
    };
  }, [enterpriseEdition, sessionId]);

  // 企业广场搜索防抖（交给 EnterpriseSkillSourcePanel 的 externalSearchQuery）
  useEffect(() => {
    if (!enterpriseEdition || activeTab !== 'marketplace') return;
    if (marketplaceSearchDebounceRef.current !== null) {
      window.clearTimeout(marketplaceSearchDebounceRef.current);
    }
    marketplaceSearchDebounceRef.current = window.setTimeout(() => {
      setDebouncedMarketplaceSearch(search);
      marketplaceSearchDebounceRef.current = null;
    }, 300);
    return () => {
      if (marketplaceSearchDebounceRef.current !== null) {
        window.clearTimeout(marketplaceSearchDebounceRef.current);
        marketplaceSearchDebounceRef.current = null;
      }
    };
  }, [activeTab, enterpriseEdition, search]);

  const enterpriseSourceTabLabel = useCallback(
    (source: SourceDescriptor) => {
      const configured = (source.display_name || '').trim();
      // 工厂在未下发 display_name 时回落成 SwarmSkillHub，这时仍用产品文案。
      const builtinFallback =
        source.source_id === 'swarmskillhub' && configured === 'SwarmSkillHub';
      if (configured && !builtinFallback) return configured;
      if (source.source_id === 'swarmskillhub') return t('skills.swarmskills.title');
      return source.source_id;
    },
    [t],
  );

  const enterpriseSourceSearchPlaceholder = useCallback(
    (sourceId: string) => {
      if (sourceId === 'swarmskillhub') return t('skills.swarmskills.searchPlaceholder');
      return t('skills.source.searchPlaceholder');
    },
    [t],
  );

  const graphRefreshDisabled = activeTab === 'graph' && (!isConnected || !symphonyEnabled || graphReading);
  const renderFixedHeader = () => (
    // 固定区（header/toolbar）：page-shell 限宽 1400px 居中，与下方滚动列共用内容线
    <div className="page-shell flex-none">
      <PageHeader title={t('skills.title')} subtitle={t('skills.subtitle')}>
        {/* 企业版技能源由管理端/企业技能源接入，不暴露个人版源管理入口 */}
        {!enterpriseEdition && (
          <button
            onClick={() => setSourceModalOpen(true)}
            className="flex items-center gap-2 py-1.5 rounded-lg text-sm text-text-weak hover:text-text"
            data-testid="skill-panel-source-manager-btn"
          >
            <SourceManagerIcon className="w-4 h-4" />
            {t('skills.actions.sourceManager')}
          </button>
        )}
        <button
          onClick={() => {
            if (activeTab === 'graph') {
              const started = skillGraphPanelRef.current?.refresh() ?? false;
              if (started) {
                updateGraphReading(true);
              }
            } else if (activeTab === 'my' || activeTab === 'marketplace') {
              setSearch('');
              fetchSkills(true);
            }
          }}
          className={`flex items-center gap-2 py-1.5 rounded-lg text-sm text-text-weak ${
            graphRefreshDisabled ? 'cursor-not-allowed opacity-70' : 'hover:text-text'
          }`}
          disabled={graphRefreshDisabled}
          data-testid="skill-panel-refresh-btn"
        >
          <RefreshIcon className={`w-4 h-4 ${activeTab === 'graph' && graphReading ? 'animate-spin' : ''}`} />
          {activeTab === 'graph' && graphReading ? t('skills.graph.status.reading') : t('common.refresh')}
        </button>
      </PageHeader>

      <PageToolbar testId="skill-panel-toolbar">
        <Tabs
          wrapperTestId="skill-panel-toolbar-tabs"
          itemTestId="skill-panel-tab"
          className="page-tabs"
          value={activeTab}
          onChange={handleMainTabChange}
          items={[
            { value: 'marketplace', label: t('skills.tabs.marketplace') },
            { value: 'my', label: t('skills.tabs.mySkills') },
            ...(!enterpriseEdition
              ? [{ value: 'graph' as const, label: t('skills.tabs.skillGraph') }]
              : []),
          ]}
        />
        <div className="flex items-center gap-3" data-testid="skill-panel-toolbar-actions">
          {activeTab === 'my' && (
            <>
              {/* 企业版：全部 / 本地 / 广场 / 预置 / 内置；个人版：全部 / 启用 / 禁用 / 内置 */}
              <FilterDropdown
                open={enableFilterOpen}
                onToggle={(v) => {
                  setEnableFilterOpen(v);
                }}
                onClose={() => setEnableFilterOpen(false)}
                value={mySkillsSubTab}
                onChange={(v) => {
                  setMySkillsSubTab(v as MySkillsSubTab);
                  setEnableFilterOpen(false);
                  setBatchSelectedKeys(new Set());
                  setBatchFailureReasons({});
                }}
                options={
                  enterpriseEdition
                    ? [
                        { value: 'all', label: t('skills.mySkillsTabs.all') },
                        { value: 'local', label: t('skills.mySkillsTabs.local') },
                        { value: 'user', label: t('skills.mySkillsTabs.user') },
                        { value: 'prebuilt', label: t('skills.mySkillsTabs.prebuilt') },
                        { value: 'builtin', label: t('skills.mySkillsTabs.builtin') },
                      ]
                    : [
                        { value: 'all', label: t('skills.mySkillsTabs.all') },
                        { value: 'enabled', label: t('skills.mySkillsTabs.enabled') },
                        { value: 'disabled', label: t('skills.mySkillsTabs.disabled') },
                        { value: 'builtin', label: t('skills.mySkillsTabs.builtin') },
                      ]
                }
                testId="skill-panel-filter-enable"
              />
            </>
          )}
          {/* 企业广场自带搜索框；顶栏搜索只服务「我的技能」与个人版 Hub 广场 */}
          {(activeTab === 'my' || (activeTab === 'marketplace' && !enterpriseEdition)) && (
            <PageToolbarSearch
              value={search}
              onChange={(e) => handleSearchChange(e.target.value)}
              onClear={() => handleSearchChange('')}
              placeholder={t(activeTab === 'my' ? 'common.searchName' : 'skills.searchPlaceholder')}
              inputTestId="skill-panel-search-input"
              className="focus-visible:border-[color:var(--color-control-emphasis)]"
            />
          )}
          {/* 企业版不提供个人创建入口（上传 / 知识转技能 / 聊天创建） */}
          {activeTab === 'my' && !batchSelecting && (
            <button
              type="button"
              onClick={() => {
                setBatchSelecting(true);
                setBatchSelectedKeys(new Set());
                setBatchFailureReasons({});
              }}
              disabled={listState !== 'success' || batchSubmitting}
              className="inline-flex h-8 shrink-0 items-center justify-center rounded-[16px] border border-border px-3.5 text-sm text-text hover:border-border-hover disabled:cursor-not-allowed disabled:opacity-60"
              data-testid="skill-panel-my-batch-enter"
            >
              {t('skills.batchUninstall.enter')}
            </button>
          )}
          {activeTab === 'my' && !enterpriseEdition && (
            <CreateSkillMenu
              open={createMenuOpen}
              onToggle={setCreateMenuOpen}
              uploadDisabled={actionTarget === 'import_local'}
              onUploadLocal={() => {
                setCreateMenuOpen(false);
                setUploadSkillModalOpen(true);
              }}
              onDocToSkill={() => {
                setCreateMenuOpen(false);
                setDocToSkillModalOpen(true);
              }}
              onCreateViaChat={() => {
                setCreateMenuOpen(false);
                handleCreateViaChat();
              }}
            />
          )}
          {activeTab === 'my' && canUploadSkill && (
            <button
              type="button"
              onClick={() => setUploadSkillModalOpen(true)}
              className="inline-flex h-8 shrink-0 items-center justify-center gap-1.5 rounded-[16px] bg-control-emphasis px-3.5 text-sm font-medium text-text-inverse transition-opacity hover:opacity-85"
              data-testid="skill-panel-upload-skill-btn"
            >
              <Upload className="h-4 w-4" aria-hidden="true" />
              {t('skills.actions.uploadLocalSkill')}
            </button>
          )}
        </div>
      </PageToolbar>
    </div>
  );

  const renderModals = () => (
    <>
      {!enterpriseEdition && (
        <SourceManagerModal
          open={sourceModalOpen}
          sessionId={sessionId}
          onClose={() => setSourceModalOpen(false)}
          onNavigateToSettings={() => {
            setSourceModalOpen(false);
            onNavigateToSettings?.();
          }}
        />
      )}
      <SkillNetSearchModal
        open={skillNetModalOpen}
        sessionId={sessionId}
        installedSkillNames={installedSkillNames}
        installedSkillOrigins={installedSkillOrigins}
        onClose={() => setSkillNetModalOpen(false)}
        onInstalled={handleSkillsInstalled}
        onNavigateToSettings={() => {
          setSkillNetModalOpen(false);
          onNavigateToSettings?.();
        }}
      />
      <ClawHubSearchModal
        open={clawHubModalOpen}
        sessionId={sessionId}
        installedSkillNames={installedSkillNames}
        installedSkillOrigins={installedSkillOrigins}
        onClose={() => setClawHubModalOpen(false)}
        onInstalled={handleSkillsInstalled}
      />
      <TeamSkillsHubModal
        open={teamSkillsHubModalOpen}
        sessionId={sessionId}
        installedSkillNames={installedSkillNames}
        onClose={() => setTeamSkillsHubModalOpen(false)}
        onInstalled={handleSkillsInstalled}
      />
      {/* 上传技能弹窗 */}
      {uploadSkillModalOpen && (
        <UploadSkillModal
          actionTarget={actionTarget}
          onUpload={enterpriseEdition ? handleEnterpriseSkillUpload : handleSkillUpload}
          onClose={() => setUploadSkillModalOpen(false)}
          onRejectFile={(reasonKey, params) => showMessage('error', t(reasonKey, params))}
        />
      )}
      {overwritePrompt && (
        <SkillOverwriteConfirmModal
          message={overwritePrompt}
          onCancel={() => resolveOverwritePrompt(false)}
          onConfirm={() => resolveOverwritePrompt(true)}
        />
      )}
      {/* 知识转技能弹窗 */}
      {docToSkillModalOpen && (
        <DocToSkillModal
          onCreateFromKnowledge={handleCreateFromKnowledge}
          onClose={() => setDocToSkillModalOpen(false)}
        />
      )}
      {batchConfirmOpen ? (
        <ConfirmDialog
          title={t('skills.batchUninstall.confirmTitle')}
          message={t('skills.batchUninstall.confirmMessage', {
            count: batchSelectedSkills.length,
            preview:
              batchSelectedSkills.length > 5
                ? t('skills.batchUninstall.previewMore', {
                    names: batchSelectedSkills
                      .slice(0, 5)
                      .map((skill) => skill.display_name || skill.name)
                      .join(t('skills.batchUninstall.nameSeparator')),
                    count: batchSelectedSkills.length,
                  })
                : batchSelectedSkills
                    .map((skill) => skill.display_name || skill.name)
                    .join(t('skills.batchUninstall.nameSeparator')),
          })}
          confirmLabel={t('skills.batchUninstall.delete')}
          loading={batchSubmitting}
          loadingLabel={t('skills.batchUninstall.deleting')}
          onConfirm={() => {
            void handleBatchUninstall();
          }}
          onCancel={() => {
            if (!batchSubmitting) setBatchConfirmOpen(false);
          }}
        />
      ) : null}
    </>
  );

  // 全局提示：操作结果 toast + 知识任务进行中横幅
  const renderToasts = () => (
    <SkillToasts
      knowledgeTaskCount={knowledgeTaskCount}
      message={message}
      messageType={messageType}
      cleanMessage={cleanMessage}
      onCloseMessage={() => setMessage(null)}
      uploadProgress={uploadProgress}
      uploadMeta={uploadMeta}
      onCancelUpload={cancelSkillUpload}
    />
  );

  // 技能总谱页签：图谱画布 + 总谱设置
  const renderGraphTab = () => (
    <SkillGraphTab
      isActive={isActive}
      isConnected={isConnected}
      symphonyEnabled={symphonyEnabled}
      symphonySaving={symphonySaving}
      symphonyEnabledDraft={symphonyEnabledDraft}
      onUpdateSymphonyEnabled={(enabled) => void updateSymphonyEnabled(enabled)}
      skillGraphPanelRef={skillGraphPanelRef}
      onGraphReadingChange={updateGraphReading}
      onStartRetrievalIndexBuild={startRetrievalIndexBuild}
    />
  );

  // 技能广场页签：hub 技能详情或列表视图
  const renderMarketplace = () =>
    marketplaceSubView === 'detail' && selectedHubSkill ? (
      <SkillDetailView
        mode="hub"
        detailState={hubDetailState}
        installedSkillMap={installedSkillMap}
        localSkills={skills}
        installedSkillNames={installedSkillNames}
        hubSkill={selectedHubSkill}
        hubDetail={hubDetail}
        hubDetailTab={hubDetailTab}
        setHubDetailTab={setHubDetailTab}
        actionTarget={actionTarget}
        onInstallHubSkill={handleInstallHubSkill}
        onGoToChat={handleGoToChat}
        onBackToHubDetail={handleBackToHubDetail}
      />
    ) : (
      <>
        <CatalogCacheNotice cache={hubCache} />
        <MarketplaceView
          hubCache={hubCache}
          marketplaceSubView={marketplaceSubView}
          teamSkills={teamSkills}
          featuredSkills={featuredSkills}
          hubTeamMore={hubTeamMore}
          hubSkillMore={hubSkillMore}
          hubSkills={hubSkills}
          hubLoading={hubLoading}
          hubMoreLoading={hubMoreLoading}
          searchKeyword={searchKeyword}
          marketplaceCategory={marketplaceCategory}
          onSelectHubSkill={handleSelectHubSkill}
          renderHubSkillAction={renderHubSkillAction}
          onCategoryChange={handleMarketplaceCategoryChange}
          onOpenPacks={() => setMarketplaceSubView('packs')}
          onOpenMore={openHubMore}
          onBackFromMore={handleBackToHubDetail}
        />
      </>
    );

  // 我的技能页签：已安装技能详情 / 技能列表（空态 + 内置分组）
  const renderMySkills = () => (
    <>
      {selectedSkill ? (
        <SkillDetailView
          mode="installed"
          allowSkillPublish={allowSkillPublish}
          selectedSkill={selectedSkill}
          detailState={detailState}
          detailContent={detailContent}
          detailTab={detailTab}
          setDetailTab={setDetailTab}
          detailMenuOpen={detailMenuOpen}
          setDetailMenuOpen={setDetailMenuOpen}
          installedSkillMap={installedSkillMap}
          actionTarget={actionTarget}
          skillVersions={skillVersions}
          skillVersionsDefault={skillVersionsDefault}
          versionsLoadState={versionsLoadState}
          onFetchSkillDetail={fetchSkillDetail}
          filesLoadState={filesLoadState}
          filePreviewPath={filePreviewPath}
          filePreviewStatus={filePreviewStatus}
          previewTreeNodes={previewTreeNodes}
          filePreview={filePreview}
          onSelectSkillFile={(filePath) => {
            if (selectedSkill) fetchFilePreview(selectedSkill.name, filePath);
          }}
          onFetchSkillFiles={fetchSkillFiles}
          evolutionMessage={evolutionMessage}
          evolutionMessageType={evolutionMessageType}
          evolutionFormatError={evolutionFormatError}
          evolutionListState={evolutionListState}
          sortedEvolutionEntries={sortedEvolutionEntries}
          onEvolutionContentChange={handleEvolutionContentChange}
          onEvolutionDeleteEntry={handleEvolutionDeleteEntry}
          rebuildLoading={rebuildLoading}
          onRebuild={handleRebuild}
          onBack={handleBackOneLevel}
          onEditSkill={handleEditSkill}
          onUninstall={handleUninstall}
          onExportSkill={handleExportSkill}
          exportingSkill={exportingSkill}
          onToggleSkillDisabled={toggleSkillDisabled}
          onGoToChat={handleGoToChat}
          onOpenPackMember={handleOpenPackMember}
        />
      ) : (
        <>
          {/* 类型胶囊固定在列表区上方，不随内容滚动；不选中任何胶囊 = 全部 */}
          <div className="page-shell flex flex-wrap items-center gap-2">
            {(Object.keys(MY_SKILLS_KIND_LABEL_KEYS) as MySkillsKindTab[]).map((kind) => {
              const selected = mySkillsKindFilter === kind;
              return (
                <button
                  key={kind}
                  type="button"
                  aria-pressed={selected}
                  data-testid="skill-panel-my-kind-pill"
                  data-variant={kind}
                  onClick={() => {
                    setMySkillsKindFilter(selected ? null : kind);
                    setBatchSelectedKeys(new Set());
                    setBatchFailureReasons({});
                  }}
                  className={`h-8 rounded-[8px] inline-flex items-center px-3 text-sm transition-colors cursor-pointer ${
                    selected
                      ? 'bg-accent/10 font-medium text-accent'
                      : 'bg-secondary text-text-muted hover:text-text'
                  }`}
                >
                  {t(MY_SKILLS_KIND_LABEL_KEYS[kind])}
                </button>
              );
            })}
          </div>
          {listState === 'success' && mySkillsKindFilter !== null && kindSkills.length === 0 ? (
            <EmptyState
              id="skill-panel-my-kind-empty"
              className="page-shell mt-4"
              text={t(MY_SKILLS_KIND_EMPTY_KEY[mySkillsKindFilter])}
            />
          ) : listState === 'success' && mySkillsFiltered.length === 0 ? (
            <EmptyState id="skill-panel-my-list-empty" className="page-shell mt-4" text={t(MY_SKILLS_EMPTY_KEY[mySkillsSubTab])} />
          ) : (
            <div className="page-scroll flex-1 min-h-0 overflow-y-auto">
              {listState === 'loading' && (
                <div
                  className="flex h-full items-center justify-center"
                  role="status"
                  aria-label={t('common.loading')}
                  data-testid="skill-panel-my-list-loading"
                >
                  <LoadingSpinner size={28} />
                </div>
              )}
              {listState === 'error' && (
                <div data-testid="skill-panel-my-list-error" className="col-span-3 text-sm text-text-muted">
                  {t('skills.listError')}
                </div>
              )}
              {listState === 'success' && (
                <>
                  {/* 分组只在有技能时展示：已添加技能 / 内置技能 */}
                  {kindAddedSkills.length > 0 && (
                    <>
                      <MySkillsGroupHeader label={t('skills.mySkillsGroups.added')} />
                      <div className="card-grid-auto mb-6">{kindAddedSkills.map(renderMySkillCard)}</div>
                    </>
                  )}
                  {kindBuiltinSkills.length > 0 && (
                    <>
                      <MySkillsGroupHeader label={t('skills.mySkillsGroups.builtin')} />
                      <div className="card-grid-auto">{kindBuiltinSkills.map(renderMySkillCard)}</div>
                    </>
                  )}
                </>
              )}
            </div>
          )}
          {batchSelecting && !selectedSkill ? (
            <div
              className="page-shell sticky bottom-0 z-10 mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card px-4 py-3"
              data-testid="skill-panel-my-batch-bar"
            >
              <div className="flex min-w-0 flex-col gap-1">
                <span className="text-sm text-text">
                  {t('skills.batchUninstall.selected', { count: batchSelectedSkills.length })}
                </span>
                {batchSelectableSkills.length === 0 ? (
                  <span className="text-xs text-text-muted">{t('skills.batchUninstall.emptySelectable')}</span>
                ) : null}
                {batchSelectedSkills.length > BATCH_UNINSTALL_LIMIT ? (
                  <span className="text-xs text-warn">{t('skills.batchUninstall.limitHint')}</span>
                ) : null}
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={toggleBatchSelectAll}
                  disabled={batchSubmitting || batchSelectableSkills.length === 0}
                  aria-pressed={batchAllVisibleSelected}
                  className="inline-flex h-8 items-center justify-center rounded-lg border border-border px-3 text-sm text-text hover:border-border-hover disabled:cursor-not-allowed disabled:opacity-60"
                  data-testid="skill-panel-my-batch-select-all"
                >
                  {t('skills.batchUninstall.selectAll')}
                </button>
                <button
                  type="button"
                  onClick={exitBatchSelection}
                  disabled={batchSubmitting}
                  className="inline-flex h-8 items-center justify-center rounded-lg border border-border px-3 text-sm text-text hover:border-border-hover disabled:cursor-not-allowed disabled:opacity-60"
                  data-testid="skill-panel-my-batch-cancel"
                >
                  {t('skills.batchUninstall.cancel')}
                </button>
                <button
                  type="button"
                  onClick={() => setBatchConfirmOpen(true)}
                  disabled={batchSubmitting || !canSubmitBatchUninstall(batchSelectedSkills.length)}
                  className="inline-flex h-8 items-center justify-center rounded-lg bg-danger px-3 text-sm text-text-inverse hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
                  data-testid="skill-panel-my-batch-delete"
                >
                  {t('skills.batchUninstall.delete')}
                </button>
              </div>
            </div>
          ) : null}
        </>
      )}
    </>
  );

  // 是否处于详情视图（我的技能详情 / 广场详情）：为真时隐藏顶部固定区
  const inDetailView =
    (activeTab === 'my' && !!selectedSkill) || (activeTab === 'marketplace' && marketplaceSubView === 'detail');

  return (
    <>
      {/* 全局提示：操作结果 toast + 知识任务进行中横幅 */}
      {renderToasts()}
      <div className="app-page-body">
        <div className="page-content" data-testid="skill-panel-content">
          {/* 固定区：页面标题 + 页签工具栏（进入详情视图时隐藏） */}
          {!inDetailView && renderFixedHeader()}
          {/* 技能总谱页签（个人版） */}
          {activeTab === 'graph' && !enterpriseEdition && renderGraphTab()}
          {/* 技能广场：企业版按技能源动态页签；个人版为 Hub 广场 */}
          {activeTab === 'marketplace' &&
            (enterpriseEdition ? (
              <div className="mt-4 flex flex-1 min-h-0 flex-col">
                <div className="page-shell flex-none">
                  <div className="flex items-center justify-between gap-4">
                    <div className="flex items-center gap-2 flex-wrap min-w-0">
                      {enterpriseSources.map((source) => (
                        <button
                          key={source.source_id}
                          type="button"
                          onClick={() => {
                            setMarketplaceSourceId(source.source_id);
                            setSearch('');
                            setDebouncedMarketplaceSearch('');
                          }}
                          className={`px-4 text-sm font-medium ${
                            marketplaceSourceId === source.source_id
                              ? 'rounded-[8px] bg-secondary h-8 text-text'
                              : 'text-text-muted hover:text-text'
                          }`}
                          data-testid="skill-panel-marketplace-source-tab"
                          data-source-id={source.source_id}
                        >
                          {enterpriseSourceTabLabel(source)}
                        </button>
                      ))}
                      {enterpriseSources.length === 0 && (
                        <span className="text-sm text-text-muted">{t('skills.source.noSources')}</span>
                      )}
                    </div>
                    {marketplaceSourceId ? (
                      <div className="flex-1 min-w-[200px] max-w-md">
                        <PageToolbarSearch
                          value={search}
                          onChange={(e) => handleSearchChange(e.target.value)}
                          onClear={() => handleSearchChange('')}
                          placeholder={enterpriseSourceSearchPlaceholder(marketplaceSourceId)}
                          inputTestId="skill-panel-marketplace-source-search"
                          className="focus-visible:border-[color:var(--color-control-emphasis)]"
                        />
                      </div>
                    ) : null}
                  </div>
                </div>
                <div className="page-scroll mt-4 flex-1 min-h-0 overflow-y-auto">
                  {marketplaceSourceId ? (
                    <EnterpriseSkillSourcePanel
                      key={marketplaceSourceId}
                      sessionId={sessionId}
                      lockedSourceId={marketplaceSourceId}
                      installedSkillOrigins={installedSkillOrigins}
                      installedStateLoaded
                      localSkills={enterpriseSourceLocalSkills}
                      externalSearchQuery={debouncedMarketplaceSearch}
                      onInstalled={() => fetchSkills()}
                      onGoToChat={handleGoToChat}
                    />
                  ) : null}
                </div>
              </div>
            ) : (
              renderMarketplace()
            ))}
          {/* 我的技能页签：错误提示 / 已安装技能详情 / 技能列表 */}
          {activeTab === 'my' && renderMySkills()}
        </div>
        {/* 弹窗与浮层：来源管理/SkillNet/ClawHub/团队技能中心/上传/知识转技能/合成提示 */}
        {renderModals()}
      </div>
    </>
  );
}
