/**
 * 企业技能源面板：企业版专用，浏览/搜索/安装/更新第三方技能源（SwarmSkillHub 等）。
 *
 * 与个人版 TeamSkillsHubModal 走同一套 skills.source.* / skills.updates.check /
 * skills.update 通用接口，仅 UI 与展示字段更贴合企业形态：补齐所属空间、作者、
 * 评分、下载量、更新时间、标签，以及分页。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { webRequest } from '../../services/webClient';
import { getSkillAvatar } from '../../utils/skillAvatar';
import { Pagination } from '../../components/common/Pagination';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { useToast } from '../../components/common/useToast';
import {
  buildSourcePresentationParams,
  sourceSkillIdentity,
  isEnterpriseSourceSkillInstalled,
  resolveSourceInstalledLocalSkill,
  type LocalSkillOriginRef,
} from './installMetadata';

const PAGE_SIZE_DEFAULT = 20;

type LoadState = 'idle' | 'loading' | 'success' | 'error' | 'empty';

export type SourceDescriptor = {
  source_id: string;
  display_name?: string;
  enabled: boolean;
  capabilities?: string[];
};

type SkillCandidate = {
  source_id: string;
  skill_id?: string;
  version_id: string;
  name: string;
  display_name?: string;
  short_description?: string;
  version?: string;
  namespace?: string;
  owner_display_name?: string;
  rating_avg?: number;
  rating_count?: number;
  download_count?: number;
  updated_at?: string | number;
  tags?: string[];
  accessible?: boolean;
};

type UpdateStatus = {
  source_id: string;
  name: string;
  skill_id?: string;
  current_version_id?: string;
  latest_version_id?: string;
  current_version?: string;
  latest_version?: string;
  has_update: boolean;
  remote_status?: string;
  accessible?: boolean;
};

interface EnterpriseSkillSourcePanelProps {
  sessionId: string;
  installedSkillOrigins?: ReadonlySet<string>;
  installedStateLoaded?: boolean;
  viewMode?: 'list' | 'grid';
  /** 外层搜索框传入的关键词；提供时隐藏面板内置搜索框，关键词变化自动搜索 */
  externalSearchQuery?: string;
  /**
   * 锁定到指定技能源（由外层页签切换）。
   * 提供时隐藏面板内源下拉，仅展示该源的技能列表。
   */
  lockedSourceId?: string;
  /**
   * 企业源安装态对照列表：带 origin 的已装技能 + builtin/prebuilt（名称回退用）。
   * 勿传入「我的技能」全量（含广场自装同名）以免误判已安装。
   */
  localSkills?: readonly LocalSkillOriginRef[];
  onInstalled?: (skillName: string) => void | Promise<void>;
  onGoToChat?: (skillName: string, skillType?: string) => void;
}

function normalizeUpdatedAt(value: SkillCandidate['updated_at']): string {
  if (value == null || value === '') return '';
  if (typeof value === 'number') {
    const millis = value > 10_000_000_000 ? value : value * 1000;
    const date = new Date(millis);
    if (!Number.isNaN(date.getTime())) return date.toLocaleDateString();
    return '';
  }
  return String(value).slice(0, 10);
}

/** 安装/更新中状态按产物唯一键判定：name 在 Hub 侧可重复或为空，直接用会让所有按钮一起转 */
function itemKey(item: SkillCandidate, fallbackSourceId: string): string {
  return `${item.source_id || fallbackSourceId}:${item.skill_id || item.name}:${item.version_id}`;
}

/**
 * 页签来回切换会卸载并重挂面板，挂载时的自动加载（providers/updates/search）
 * 用短 TTL 模块级缓存兜底：避免重复请求打满后端 scope 队列（SCOPE_FULL_TIMEOUT），
 * 也让瞬态失败时可回退到缓存快照而不是清空列表。用户主动操作（搜索/翻页/安装/更新）始终走实时请求。
 */
const MOUNT_CACHE_TTL_MS = 60_000;
const providersCache = new Map<string, { at: number; sources: SourceDescriptor[] }>();
const updatesCache = new Map<string, { at: number; items: UpdateStatus[] }>();
const searchCache = new Map<string, { at: number; items: SkillCandidate[]; total: number }>();

function isFresh(at: number): boolean {
  return Date.now() - at < MOUNT_CACHE_TTL_MS;
}

function cacheProviders(sessionId: string, sources: SourceDescriptor[]): void {
  // Empty lists are often a race with enterprise source_config load. Caching
  // them hides sources that become available on the next request.
  if (sources.length === 0) {
    providersCache.delete(sessionId);
    return;
  }
  providersCache.set(sessionId, { at: Date.now(), sources });
}

function searchCacheKey(sessionId: string, sourceId: string, q: string, page: number, pageSize: number): string {
  return `${sessionId}|${sourceId}|${q}|${page}|${pageSize}`;
}

/**
 * 拉取当前可用技能源（模块级缓存，供 SkillPanel 判断"无源时隐藏入口"）。
 * 请求失败时回退缓存快照；仍无缓存返回 null，避免把瞬态故障误判成“确认无源”。
 */
export async function fetchEnterpriseSkillSources(sessionId: string): Promise<SourceDescriptor[] | null> {
  const cached = providersCache.get(sessionId);
  if (cached && isFresh(cached.at)) return cached.sources;
  try {
    const data = await webRequest<{
      success: boolean;
      providers?: SourceDescriptor[];
    }>('skills.source.providers', { session_id: sessionId });
    if (!data.success) return providersCache.get(sessionId)?.sources ?? null;
    const enabled = (data.providers || []).filter(
      item => item.enabled !== false && (item.capabilities || []).includes('search'),
    );
    cacheProviders(sessionId, enabled);
    return enabled;
  } catch {
    return providersCache.get(sessionId)?.sources ?? null;
  }
}

export function EnterpriseSkillSourcePanel({
  sessionId,
  installedSkillOrigins,
  installedStateLoaded = false,
  viewMode = 'list',
  externalSearchQuery,
  lockedSourceId,
  localSkills = [],
  onInstalled,
  onGoToChat,
}: EnterpriseSkillSourcePanelProps) {
  const { t } = useTranslation();
  const [sources, setSources] = useState<SourceDescriptor[]>([]);
  const [sourceId, setSourceId] = useState(lockedSourceId || '');
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<SkillCandidate[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(PAGE_SIZE_DEFAULT);
  const [loadState, setLoadState] = useState<LoadState>('idle');
  // Latest-wins sequence: responses from superseded searches must not write state.
  const searchSeqRef = useRef(0);
  const { toast, showToast, clearToast } = useToast();
  const [installingId, setInstallingId] = useState<string | null>(null);
  const [updateStatuses, setUpdateStatuses] = useState<Map<string, UpdateStatus>>(new Map());
  const [pendingConfirm, setPendingConfirm] = useState<SkillCandidate | null>(null);

  const totalPages = useMemo(() => Math.max(1, Math.ceil(total / pageSize)), [total, pageSize]);
  const sourceSelectHidden = Boolean(lockedSourceId);

  const withSession = useCallback((params?: Record<string, unknown>) => ({ ...(params || {}), session_id: sessionId }), [sessionId]);

  // 外层页签切换锁定源时同步
  useEffect(() => {
    if (lockedSourceId) setSourceId(lockedSourceId);
  }, [lockedSourceId]);

  // 1) 拉取可用技能源，默认选中第一个可搜索的来源（挂载时优先用缓存，避免页签切换重复请求）
  useEffect(() => {
    let cancelled = false;
    const applySources = (enabled: SourceDescriptor[]) => {
      if (cancelled) return;
      setSources(enabled);
      if (enabled.length === 0) {
        setLoadState('empty');
        return;
      }
      if (lockedSourceId && enabled.some((s) => s.source_id === lockedSourceId)) {
        setSourceId(lockedSourceId);
      } else if (!lockedSourceId) {
        setSourceId(enabled[0].source_id);
      }
    };
    const cached = providersCache.get(sessionId);
    if (cached && isFresh(cached.at)) {
      applySources(cached.sources);
      return () => {
        cancelled = true;
      };
    }
    void (async () => {
      try {
        const data = await webRequest<{
          success: boolean;
          error_message?: string;
          providers?: SourceDescriptor[];
        }>('skills.source.providers', withSession());
        if (!data.success) throw new Error(data.error_message || t('skills.source.errors.loadFailed'));
        const enabled = (data.providers || []).filter(item => item.enabled !== false && (item.capabilities || []).includes('search'));
        cacheProviders(sessionId, enabled);
        applySources(enabled);
      } catch (error) {
        if (cancelled) return;
        const fallback = providersCache.get(sessionId);
        if (fallback) {
          applySources(fallback.sources);
          return;
        }
        setLoadState('error');
        showToast('error', error instanceof Error ? error.message : t('skills.source.errors.loadFailed'));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [lockedSourceId, sessionId, showToast, t, withSession]);

  // 2) 使用来源与技能 ID 匹配更新状态，市场名称与包内名称可以不同。
  const loadUpdates = useCallback(
    async (targetSourceId: string, force = false) => {
      if (!targetSourceId) return;
      const cacheKey = `${sessionId}|${targetSourceId}`;
      const applyItems = (items: UpdateStatus[]) => {
        setUpdateStatuses(new Map(items.map(item => [sourceSkillIdentity(item), item])));
      };
      const cached = updatesCache.get(cacheKey);
      if (!force && cached && isFresh(cached.at)) {
        applyItems(cached.items);
        return;
      }
      try {
        const data = await webRequest<{
          success: boolean;
          items?: UpdateStatus[];
        }>('skills.updates.check', withSession({ source_id: targetSourceId }));
        if (!data.success) return;
        const items = data.items || [];
        updatesCache.set(cacheKey, { at: Date.now(), items });
        applyItems(items);
      } catch {
        // 更新状态查询失败不阻断搜索展示
      }
    },
    [sessionId, withSession],
  );

  // 3) 搜索（preferCache 仅用于挂载/来源切换的自动加载；失败时回退缓存快照不清空列表）
  // pageSize 可通过 options 显式传入，避免 setPageSize 后立刻搜索仍读到旧闭包值。
  const runSearch = useCallback(
    async (targetPage: number, options?: { preferCache?: boolean; pageSize?: number }) => {
      if (!sourceId) return;
      const seq = ++searchSeqRef.current;
      const q = query.trim();
      const effectivePageSize = options?.pageSize ?? pageSize;
      const cacheKey = searchCacheKey(sessionId, sourceId, q, targetPage, effectivePageSize);
      if (options?.preferCache) {
        const cached = searchCache.get(cacheKey);
        if (cached && isFresh(cached.at)) {
          setResults(cached.items);
          setTotal(cached.total);
          setPage(targetPage);
          setLoadState('success');
          return;
        }
      }
      setLoadState('loading');
      clearToast();
      try {
        const data = await webRequest<{
          success: boolean;
          error_message?: string;
          items?: SkillCandidate[];
          total?: number;
        }>(
          'skills.source.search',
          withSession({
            source_id: sourceId,
            q,
            page: targetPage,
            page_size: effectivePageSize,
          }),
        );
        if (seq !== searchSeqRef.current) return;
        if (!data.success) throw new Error(data.error_message || t('skills.source.errors.searchFailed'));
        const items = data.items || [];
        const newTotal = data.total ?? items.length;
        searchCache.set(cacheKey, { at: Date.now(), items, total: newTotal });
        setResults(items);
        setTotal(newTotal);
        setPage(targetPage);
        setLoadState('success');
      } catch (error) {
        if (seq !== searchSeqRef.current) return;
        const cached = searchCache.get(cacheKey);
        if (cached) {
          setResults(cached.items);
          setTotal(cached.total);
          setPage(targetPage);
          setLoadState('success');
        } else {
          setResults([]);
          setTotal(0);
          setLoadState('error');
        }
        showToast('error', error instanceof Error ? error.message : t('skills.source.errors.searchFailed'));
      }
    },
    [pageSize, query, sessionId, showToast, sourceId, t, withSession],
  );

  useEffect(() => {
    if (!sourceId) return;
    let cancelled = false;
    setPage(1);
    void (async () => {
      // 串行：先主内容搜索，再补更新状态徽章，避免挂载/来源切换时 search 与
      // updates.check 并发请求，打满后端 scope 队列（SCOPE_FULL_TIMEOUT）。
      await runSearch(1, { preferCache: true });
      if (!cancelled) void loadUpdates(sourceId);
    })();
    return () => {
      cancelled = true;
    };
    // sourceId 变化时触发；内部模式 query 变化由搜索按钮/回车触发，外部模式由下面 query effect 触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sourceId]);

  const isExternalQuery = externalSearchQuery !== undefined;

  // 外层搜索框驱动：同步关键词（与个人版 TeamSkillsHubModal 嵌入模式一致）
  useEffect(() => {
    if (isExternalQuery) setQuery(externalSearchQuery);
  }, [externalSearchQuery, isExternalQuery]);

  // 外部模式下关键词变化自动搜索（外层输入已做防抖）
  useEffect(() => {
    if (!isExternalQuery || !sourceId) return;
    setPage(1);
    void runSearch(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, isExternalQuery]);

  const handlePageSizeChange = useCallback(
    (nextSize: number) => {
      setPageSize(nextSize);
      setPage(1);
      if (sourceId) void runSearch(1, { pageSize: nextSize });
    },
    [runSearch, sourceId],
  );

  const handleInstall = useCallback(
    async (item: SkillCandidate, force = false) => {
      if (installingId) return;
      setInstallingId(itemKey(item, sourceId));
      clearToast();
      try {
        const data = await webRequest<{
          success: boolean;
          error_code?: string;
          error_message?: string;
          skill?: { name: string; display_name?: string };
        }>(
          'skills.source.install',
          withSession({
            source_id: item.source_id || sourceId,
            skill_id: item.skill_id,
            version_id: item.version_id,
            ...buildSourcePresentationParams(item),
            force,
          }),
        );
        if (!data.success) {
          if (!force && data.error_code === 'skill_already_installed') {
            setInstallingId(null);
            setPendingConfirm(item);
            return;
          }
          throw new Error(data.error_message || t('skills.source.errors.installFailed'));
        }
        const skillName = data.skill?.name || item.name;
        showToast('success', t('skills.source.messages.installed', {
          name: data.skill?.display_name || item.display_name || skillName,
        }));
        await onInstalled?.(skillName);
        // 安装后刷新已装状态缓存，保证卡片徽章与下次挂载读取的缓存一致
        void loadUpdates(item.source_id || sourceId, true);
        void runSearch(page);
      } catch (error) {
        showToast('error', error instanceof Error ? error.message : t('skills.source.errors.installFailed'));
      } finally {
        setInstallingId(null);
      }
    },
    [installingId, loadUpdates, onInstalled, page, runSearch, showToast, sourceId, t, withSession],
  );

  const handleConfirmInstall = useCallback(() => {
    const item = pendingConfirm;
    setPendingConfirm(null);
    if (item) void handleInstall(item, true);
  }, [pendingConfirm, handleInstall]);

  const handleUpdate = useCallback(
    async (item: SkillCandidate, status: UpdateStatus) => {
      if (installingId) return;
      const targetVersionId = status.latest_version_id || item.version_id;
      setInstallingId(itemKey(item, sourceId));
      clearToast();
      try {
        const data = await webRequest<{
          success: boolean;
          error_message?: string;
          skill?: { name?: string };
        }>(
          'skills.update',
          withSession({
            source_id: item.source_id || sourceId,
            skill_id: item.skill_id,
            target_version_id: targetVersionId,
            expected_current_version_id: status.current_version_id,
            ...buildSourcePresentationParams(item, status.latest_version || item.version),
          }),
        );
        if (!data.success) throw new Error(data.error_message || t('skills.source.errors.updateFailed'));
        setUpdateStatuses(previous => {
          const next = new Map(previous);
          next.set(sourceSkillIdentity(item, sourceId), {
            ...status,
            current_version_id: targetVersionId,
            latest_version_id: targetVersionId,
            has_update: false,
          });
          return next;
        });
        // 同步缓存，避免下次挂载读到更新前的旧状态
        void loadUpdates(item.source_id || sourceId, true);
        showToast('success', t('skills.source.messages.updated', { name: data.skill?.name || item.name }));
        await onInstalled?.(data.skill?.name || item.name);
      } catch (error) {
        showToast('error', error instanceof Error ? error.message : t('skills.source.errors.updateFailed'));
      } finally {
        setInstallingId(null);
      }
    },
    [clearToast, installingId, loadUpdates, onInstalled, showToast, sourceId, t, withSession],
  );

  /** 列表操作：有更新 →「更新」；已安装无更新 →「去试试」；未安装 →「安装」 */
  const renderAction = (item: SkillCandidate) => {
    const identity = sourceSkillIdentity(item, sourceId);
    const status = updateStatuses.get(identity);
    const local = resolveSourceInstalledLocalSkill(item, sourceId, localSkills);
    const isInstalled = isEnterpriseSourceSkillInstalled(
      item,
      sourceId,
      localSkills,
      installedSkillOrigins,
      installedStateLoaded,
      Boolean(status),
    );
    const isInstalling = installingId === itemKey(item, sourceId);
    const btnClass =
      'min-w-[76px] h-[28px] px-3 rounded-[24px] text-sm border whitespace-nowrap disabled:text-text-muted disabled:cursor-not-allowed';

    if (isInstalled && status?.has_update) {
      return (
        <button
          type="button"
          onClick={() => void handleUpdate(item, status)}
          disabled={isInstalling}
          className={`${btnClass} text-text border-text hover:bg-secondary/50`}
          data-testid="skill-panel-enterprise-update-btn"
        >
          {isInstalling ? t('common.loading') : t('skills.actions.update')}
        </button>
      );
    }
    if (isInstalled) {
      return (
        <button
          type="button"
          onClick={() => onGoToChat?.(local?.name || item.name, local?.skill_type)}
          disabled={!onGoToChat}
          className={`${btnClass} border-[color:var(--color-border-success)] bg-ok-subtle text-ok hover:opacity-90`}
          data-testid="skill-panel-enterprise-go-try-btn"
        >
          {t('skills.actions.goTry')}
        </button>
      );
    }
    return (
      <button
        type="button"
        onClick={() => void handleInstall(item)}
        disabled={isInstalling}
        className={`${btnClass} text-text border-text hover:bg-secondary/50 ${
          isInstalling ? 'text-text-muted cursor-not-allowed' : ''
        }`}
        data-testid="skill-panel-enterprise-install-btn"
      >
        {isInstalling ? t('common.loading') : t('skills.actions.install')}
      </button>
    );
  };

  const renderCard = (item: SkillCandidate) => {
    const avatar = getSkillAvatar(item.name);
    const displayName = item.display_name || item.name;
    const tags = (item.tags || []).map((tag) => String(tag).trim()).filter(Boolean).slice(0, 4);
    const description = item.short_description || t('skills.noDescription');
    const status = updateStatuses.get(sourceSkillIdentity(item, sourceId));
    return (
      <div
        key={`${item.source_id}:${item.name}:${item.version_id}`}
        className={`p-4 rounded-lg border border-border bg-panel ${
          viewMode === 'grid' ? 'flex flex-col' : 'flex items-start justify-between gap-4'
        }`}
        style={viewMode === 'grid' ? { width: '496px', height: '220px', flexShrink: 0 } : undefined}
        data-testid="skill-panel-enterprise-skill-card"
      >
        <div className="flex items-start gap-3 min-w-0 flex-1">
          <div
            className="w-10 h-10 rounded-lg flex items-center justify-center flex-shrink-0 text-text-inverse font-semibold"
            style={avatar.style}
          >
            {avatar.firstChar}
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="text-base font-semibold text-text-strong truncate">{displayName}</span>
              {item.namespace && <span className="shrink-0 text-xs text-text-muted">{item.namespace}</span>}
            </div>
            <div className="text-sm text-text-muted mt-1 line-clamp-2">{description}</div>
            <div className="flex flex-wrap gap-x-3 gap-y-1 mt-2 text-xs text-text-muted">
              {item.owner_display_name && (
                <span>
                  {t('skills.source.author')}: {item.owner_display_name}
                </span>
              )}
              {item.rating_avg != null && (
                <span>
                  {t('skills.source.rating')}: {Number(item.rating_avg).toFixed(1)}
                  {item.rating_count != null ? ` (${item.rating_count})` : ''}
                </span>
              )}
              {item.download_count != null && (
                <span>
                  {t('skills.source.downloads')}: {item.download_count}
                </span>
              )}
              <span>
                {t('skills.versionLabel')}: {status?.latest_version || item.version || 'latest'}
              </span>
              {status?.current_version && (
                <span>
                  {t('skills.source.localVersion')}: {status.current_version}
                </span>
              )}
              {normalizeUpdatedAt(item.updated_at) && (
                <span>
                  {t('skills.source.updatedAt')}: {normalizeUpdatedAt(item.updated_at)}
                </span>
              )}
            </div>
            {tags.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mt-2">
                {tags.map(tag => (
                  <span key={tag} className="px-2 py-0.5 rounded-full bg-secondary border border-border text-xs text-text-muted">
                    {tag}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
        <div className="flex-shrink-0 self-end">{renderAction(item)}</div>
      </div>
    );
  };

  return (
    <div className="flex flex-col h-full">
      {toast && (
        <div
          className={`mb-3 px-3 py-2.5 rounded-lg text-sm leading-snug border ${
            toast.type === 'success' ? 'border-[color:var(--color-border-success)] bg-ok-subtle text-ok' : 'border-danger/40 bg-danger/10 text-danger'
          }`}
        >
          {toast.text.replace('√', '')}
        </div>
      )}

      {(!sourceSelectHidden && sources.length > 1) || !isExternalQuery ? (
        <div className="flex items-center gap-2">
          {!sourceSelectHidden && sources.length > 1 && (
            <select
              value={sourceId}
              onChange={e => setSourceId(e.target.value)}
              className="px-2 py-1.5 rounded-lg text-sm bg-secondary border border-border text-text"
            >
              {sources.map(s => (
                <option key={s.source_id} value={s.source_id}>
                  {s.display_name || s.source_id}
                </option>
              ))}
            </select>
          )}
          {!isExternalQuery && (
            <>
              <input
                value={query}
                onChange={e => setQuery(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && loadState !== 'loading' && void runSearch(1)}
                placeholder={t('skills.source.searchPlaceholder')}
                className="flex-1 min-w-0 px-3 py-1.5 rounded-lg text-sm bg-secondary border border-border text-text placeholder:text-text-muted"
              />
              <button
                type="button"
                onClick={() => void runSearch(1)}
                data-testid="skill-panel-enterprise-search-btn"
                disabled={loadState === 'loading' || !sourceId}
                className={`px-4 py-1.5 rounded-2xl text-sm border border-border-strong hover:border-border-hover-strong hover:bg-secondary/50 ${
                  loadState === 'loading' || !sourceId ? 'text-text-muted cursor-not-allowed' : 'text-text'
                }`}
              >
                {loadState === 'loading' ? t('common.loading') : t('skills.teamskillshub.search')}
              </button>
              <button
                type="button"
                onClick={() => sourceId && void loadUpdates(sourceId, true)}
                data-testid="skill-panel-enterprise-check-updates-btn"
                disabled={!sourceId}
                className={`px-4 py-1.5 rounded-2xl text-sm border border-border-strong hover:border-border-hover-strong hover:bg-secondary/50 ${
                  !sourceId ? 'text-text-muted cursor-not-allowed' : 'text-text'
                }`}
              >
                {t('skills.source.checkUpdates')}
              </button>
            </>
          )}
        </div>
      ) : null}

      {loadState === 'loading' && <div className="flex items-center justify-center flex-1 text-text-muted">{t('common.loading')}</div>}
      {loadState === 'empty' && <div className="mt-4 text-sm text-text-muted">{t('skills.source.noSources')}</div>}
      {loadState === 'error' && <div className="mt-4 text-sm text-text-muted">{t('skills.source.errors.searchFailed')}</div>}
      {loadState === 'success' && (
        <div className={`mt-4 flex-1 min-h-0 overflow-y-auto ${viewMode === 'grid' ? 'flex flex-wrap gap-4 content-start' : 'space-y-3'}`}>
          {results.length === 0 ? <div className="text-sm text-text-muted">{t('skills.source.noResults')}</div> : results.map(renderCard)}
        </div>
      )}

      {loadState === 'success' && (
        <Pagination
          page={page}
          totalPages={totalPages}
          total={total}
          pageSize={pageSize}
          onPageSizeChange={handlePageSizeChange}
          onPageChange={(p: number) => void runSearch(p)}
          className="mt-3"
        />
      )}
      {pendingConfirm && (
        <ConfirmDialog
          title={t('skills.source.replaceConfirmTitle')}
          message={t('skills.source.replaceConfirm', { name: pendingConfirm.name })}
          onConfirm={handleConfirmInstall}
          onCancel={() => setPendingConfirm(null)}
          loading={installingId === itemKey(pendingConfirm, sourceId)}
        />
      )}
    </div>
  );
}
