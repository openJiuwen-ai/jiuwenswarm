import { getManagerAccessToken } from './auth/manager/authSession';
import { maintainBrowserSession } from './auth/manager/federation';
import { tokenSchedule } from './auth/manager/federationExpiry';
import { startUserPlaneKeepAlive } from './services/userPlaneAccess';
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronRight, Search } from 'lucide-react';
import { Button } from './components/ui/Button/Button';
import { Input } from './components/ui/Input/Input';
import { isEnterprise } from './edition';
import { isLoginAuthSimulateEnabled } from './auth/config';
import { resolveEnterpriseAuthProvider } from './auth/providerRegistry';
import { EnterpriseAuthError, type EnterpriseAuthProvider } from './auth/types';
import {
  agentContextKey,
  formatAgentContextLabel,
  EnterpriseContext,
  type EnterpriseAgentContext,
  type EnterpriseContextSnapshot,
  type EnterpriseContextValue,
} from './services/enterpriseContext';
import {
  parseRuntimeScope,
  requestExtEntries,
  setRuntimeScope,
  type RuntimeScope,
} from './services/runtimeScope';
import { chatRoutePath, parseChatRoute } from './multi-session/routing/route';

const CLUSTER_KEY = 'jiuwenclaw_active_cluster';

function normalizeContext(raw: Partial<EnterpriseAgentContext> | null | undefined): EnterpriseAgentContext | null {
  const botId = String(raw?.bot_id || '').trim();
  const groupId = String(raw?.group_id || '').trim();
  const userId = String(raw?.user_id || '').trim();
  if (!botId || !groupId || !userId) return null;
  return {
    bot_id: botId,
    group_id: groupId,
    user_id: userId,
    cluster_id: String(raw?.cluster_id || '').trim(),
    cluster_name: String(raw?.cluster_name || '').trim(),
    agent_name: String(raw?.agent_name || '').trim(),
    runtime_template_id: String(raw?.runtime_template_id || '').trim() || undefined,
    agent_template_id: String(raw?.agent_template_id || '').trim() || undefined,
    allow_local_skill_upload: raw?.allow_local_skill_upload === true,
    allow_skill_publish: raw?.allow_skill_publish === true,
    allow_custom_connector: raw?.allow_custom_connector === true,
    allow_local_expert_upload: raw?.allow_local_expert_upload === true,
    group_name: String(raw?.group_name || '').trim(),
  };
}

async function loadAgentContexts(
  provider: EnterpriseAuthProvider,
  signal?: AbortSignal,
): Promise<EnterpriseAgentContext[]> {
  const listed = await provider.listAgentContexts(signal);
  const rawContexts = Array.isArray(listed) ? listed : listed.contexts;
  return rawContexts.map(normalizeContext).filter((item): item is EnterpriseAgentContext => item !== null);
}

type ChoiceReason = 'ambiguous' | 'unavailable';

function chooseAgentContext(
  contexts: EnterpriseAgentContext[],
  preferred: { botId?: string; groupId?: string; userId?: string; clusterId?: string },
  restoringSession: boolean,
): EnterpriseAgentContext | ChoiceReason {
  if (restoringSession) {
    // A legacy link may omit the Agent. Never send its session ID to a guessed context.
    const matches = contexts.filter(item =>
      (!preferred.botId || item.bot_id === preferred.botId) &&
      (!preferred.groupId || item.group_id === preferred.groupId) &&
      (!preferred.userId || item.user_id === preferred.userId) &&
      (!preferred.clusterId || item.cluster_id === preferred.clusterId),
    );
    if (matches.length > 1) return 'ambiguous';
    return matches[0] ?? 'unavailable';
  }
  const exact = contexts.find(
    (item) =>
      item.bot_id === preferred.botId &&
      item.group_id === preferred.groupId &&
      item.user_id === preferred.userId &&
      (!preferred.clusterId || item.cluster_id === preferred.clusterId),
  );
  if (exact) return exact;
  return contexts.find((item) => item.bot_id === preferred.botId) ?? contexts[0] ?? 'unavailable';
}

function contextUrl(
  selected: EnterpriseAgentContext,
  debugContext: boolean,
  pathname = window.location.pathname,
  launchScope?: RuntimeScope,
): string {
  const query = new URLSearchParams({
    user_id: selected.user_id,
    group_id: selected.group_id,
    bot_id: selected.bot_id,
  });
  for (const [key, value] of requestExtEntries(launchScope)) {
    query.set(key, value);
  }
  if (selected.cluster_id) query.set('cluster_id', selected.cluster_id);
  if (debugContext) query.set('debug_context', '1');
  return `${pathname}?${query.toString()}${window.location.hash}`;
}

function applyScope(selected: EnterpriseAgentContext, launchScope?: RuntimeScope): void {
  setRuntimeScope({
    userId: selected.user_id,
    groupId: selected.group_id,
    botId: selected.bot_id,
    runtimeTemplateId: selected.runtime_template_id,
    agentTemplateId: selected.agent_template_id,
    ext: launchScope?.ext ?? {},
  });
}

async function ensureActiveCluster(provider: EnterpriseAuthProvider, clusterId: string): Promise<void> {
  const next = clusterId.trim();
  if (!next || !provider.setActiveCluster) return;
  await provider.setActiveCluster(next);
  sessionStorage.setItem(CLUSTER_KEY, next);
}

export function EnterpriseEntry({ children }: { children: ReactNode }) {
  const { t, i18n } = useTranslation();
  const enterprise = isEnterprise();
  const simulateLogin = enterprise && isLoginAuthSimulateEnabled();
  const provider = useMemo(
    () => enterprise ? resolveEnterpriseAuthProvider(simulateLogin) : null,
    [enterprise, simulateLogin],
  );
  const [phase, setPhase] = useState<'loading' | 'ready' | ChoiceReason | 'error'>(enterprise ? 'loading' : 'ready');
  const [error, setError] = useState<
    string | { key: 'enterpriseEntry.invalidIdentity' | 'enterpriseEntry.loadFailed' }
  >('');
  const [context, setContext] = useState<EnterpriseContextSnapshot | null>(null);
  const [choices, setChoices] = useState<Array<{ item: EnterpriseAgentContext; url: string }>>([]);
  const [search, setSearch] = useState('');
  const listRef = useRef<HTMLDivElement>(null);
  const [contextError, setContextError] = useState('');
  const [contextSwitching, setContextSwitching] = useState(false);

  const logout = useCallback(() => {
    if (provider) void provider.logout();
  }, [provider]);

  useEffect(() => {
    if (!enterprise || !provider) return;
    if (!provider.isAuthenticated()) {
      provider.redirectToLogin();
      return;
    }
    let cancelled = false;
    let currentAccess = simulateLogin ? null : getManagerAccessToken();
    const reloadOnAccountChange = (event: StorageEvent) => {
      if (event.storageArea !== localStorage) return;
      const next = getManagerAccessToken();
      if (next === currentAccess) return;
      const previousSubject = currentAccess && tokenSchedule(currentAccess)?.subject;
      const nextSubject = next && tokenSchedule(next)?.subject;
      currentAccess = next;
      if (!next || previousSubject !== nextSubject) window.location.reload();
    };
    if (!simulateLogin) window.addEventListener('storage', reloadOnAccountChange);
    const bootstrap = async () => {
      try {
        const preferred = parseRuntimeScope(window.location.search);
        const query = new URLSearchParams(window.location.search);
        const restoringSession = parseChatRoute(window.location.pathname)?.kind === 'chat-session';
        const urlCluster = query.get('cluster_id')?.trim();
        const preferredCluster = urlCluster ||
          (restoringSession ? '' : sessionStorage.getItem(CLUSTER_KEY) || '');
        const debug = query.get('debug_context') === '1';
        const user = await provider.getCurrentUser();
        if (cancelled) return;
        if (!user.user_id) {
          setError({ key: 'enterpriseEntry.invalidIdentity' });
          setPhase('error');
          return;
        }
        const contexts = await loadAgentContexts(provider);
        if (cancelled) return;
        const debugSelection = debug
          ? normalizeContext({
              bot_id: preferred.botId,
              group_id: preferred.groupId,
              user_id: preferred.userId || user.user_id,
              cluster_id: preferredCluster,
            })
          : null;
        const selected = debugSelection ?? chooseAgentContext(contexts, {
          botId: preferred.botId,
          groupId: preferred.groupId,
          userId: preferred.userId,
          clusterId: preferredCluster,
        }, restoringSession);
        // An embedded link may carry only extension fields. Never forward them across identities.
        const launchScopeFor = (item: EnterpriseAgentContext) => {
          if (urlCluster && urlCluster !== item.cluster_id) return undefined;
          if (!preferred.userId && !preferred.groupId && !preferred.botId) return preferred;
          return preferred.userId === item.user_id &&
            preferred.groupId === item.group_id &&
            preferred.botId === item.bot_id ? preferred : undefined;
        };
        if (typeof selected === 'string') {
          setChoices(contexts.map(item => ({
            item,
            url: contextUrl(item, false, window.location.pathname, launchScopeFor(item)),
          })));
          setPhase(selected);
          return;
        }
        const launchScope = launchScopeFor(selected);
        await ensureActiveCluster(provider, selected.cluster_id);
        if (cancelled) return;
        applyScope(selected, launchScope);
        window.history.replaceState(
          {},
          '',
          contextUrl(
            selected,
            debug && !contexts.some((item) => agentContextKey(item) === agentContextKey(selected)),
            window.location.pathname,
            launchScope,
          ),
        );
        setContext({ user, contexts, selected });
        setPhase('ready');
      } catch (bootstrapError) {
        if (cancelled) return;
        if (bootstrapError instanceof EnterpriseAuthError && bootstrapError.status === 401) {
          provider.redirectToLogin();
          return;
        }
        setError(
          bootstrapError instanceof Error ? bootstrapError.message : { key: 'enterpriseEntry.loadFailed' },
        );
        setPhase('error');
      }
    };
    void bootstrap();
    return () => {
      cancelled = true;
      if (!simulateLogin) window.removeEventListener('storage', reloadOnAccountChange);
    };
  }, [enterprise, provider, simulateLogin]);

  useEffect(() => {
    if (!enterprise || simulateLogin) return;
    return maintainBrowserSession();
  }, [enterprise, simulateLogin]);

  // Native user-plane links (downloads, media) only carry the login cookie:
  // keep that cookie renewed for the lifetime of the page.
  useEffect(() => {
    if (!enterprise || simulateLogin) return;
    return startUserPlaneKeepAlive();
  }, [enterprise, simulateLogin]);

  const selectedKey = context && agentContextKey(context.selected);
  const refreshContexts = useCallback(async (signal: AbortSignal) => {
    if (!provider || !selectedKey || contextSwitching) return;
    try {
      const contexts = await loadAgentContexts(provider, signal);
      if (signal.aborted) return;
      const selected = contexts.find(item => agentContextKey(item) === selectedKey);
      if (!selected) {
        if (new URLSearchParams(window.location.search).get('debug_context') === '1') {
          setContext(current => current && { ...current, contexts });
          return;
        }
        setContext(null);
        if (contexts.length) {
          setPhase('loading');
          window.location.replace(contextUrl(contexts[0], false, chatRoutePath({ kind: 'chat-new' })));
        } else {
          setPhase('empty');
        }
        return;
      }
      applyScope(selected);
      setContext(current => current && { ...current, contexts, selected });
      setContextError('');
    } catch (refreshError) {
      if (!signal.aborted) {
        setContextError(refreshError instanceof Error ? refreshError.message : t('auth.manager.contextFailed'));
      }
    }
  }, [contextSwitching, provider, selectedKey, t]);

  useEffect(() => {
    if (!selectedKey) return;
    let controller: AbortController | undefined;
    const refresh = () => {
      if (controller) return;
      controller = new AbortController();
      void refreshContexts(controller.signal).finally(() => { controller = undefined; });
    };
    window.addEventListener('focus', refresh);
    return () => {
      window.removeEventListener('focus', refresh);
      controller?.abort();
    };
  }, [refreshContexts, selectedKey]);

  // Manager uses a reserved group ID for users without an organization.
  const localizeGroupName = useCallback(
    (item: EnterpriseAgentContext) =>
      item.group_id === '__none__' ? { ...item, group_name: t('enterpriseEntry.noOrganization') } : item,
    [t],
  );

  const contextValue = useMemo<EnterpriseContextValue | null>(() => {
    if (!context || !provider) return null;
    const selected = localizeGroupName(context.selected);
    return {
      user: context.user,
      contexts: context.contexts.map((item) => item === context.selected ? selected : localizeGroupName(item)),
      selected,
      contextError,
      contextSwitching,
      refreshContexts,
      onContextChange: (key) => {
        if (contextSwitching) return;
        const selected = context.contexts.find((item) => agentContextKey(item) === key);
        if (!selected || agentContextKey(selected) === agentContextKey(context.selected)) return;
        setContextSwitching(true);
        setContextError('');
        void ensureActiveCluster(provider, selected.cluster_id)
          .then(() => {
            window.location.replace(contextUrl(selected, false, chatRoutePath({ kind: 'chat-new' })));
          })
          .catch((switchError) => {
            setContextSwitching(false);
            setContextError(switchError instanceof Error ? switchError.message : t('enterpriseEntry.switchFailed'));
          });
      },
      onCustomContextApply: (input) => {
        if (contextSwitching) return;
        const botId = input.botId.trim();
        const groupId = input.groupId.trim();
        const userId = input.userId.trim();
        const clusterId = input.clusterId.trim();
        if (!botId || !groupId || !userId || !clusterId) {
          setContextError(t('sessionSidebar.enterpriseContext.customRequired'));
          return;
        }
        const matched = context.contexts.find((item) => item.cluster_id === clusterId);
        setContextSwitching(true);
        setContextError('');
        const selected: EnterpriseAgentContext = {
          bot_id: botId,
          group_id: groupId,
          user_id: userId,
          cluster_id: clusterId,
          cluster_name: matched?.cluster_name || clusterId,
          agent_name: botId,
          group_name: groupId,
        };
        void ensureActiveCluster(provider, clusterId)
          .then(() => {
            window.location.replace(contextUrl(selected, true, chatRoutePath({ kind: 'chat-new' })));
          })
          .catch((switchError) => {
            setContextSwitching(false);
            setContextError(switchError instanceof Error ? switchError.message : t('enterpriseEntry.switchFailed'));
          });
      },
      onLogout: logout,
    };
  }, [context, contextError, contextSwitching, localizeGroupName, logout, provider, refreshContexts, t]);

  if (!enterprise) return <>{children}</>;
  if (phase === 'ready' && contextValue) {
    return <EnterpriseContext.Provider value={contextValue}>{children}</EnterpriseContext.Provider>;
  }
  if (phase === 'ambiguous' || phase === 'unavailable') {
    const isZh = i18n.language.startsWith('zh');
    const query = search.trim().toLowerCase();
    const results = choices.filter(({ item }) => (item.agent_name || item.bot_id).toLowerCase().includes(query));
    return (
      <main
        className="enterprise-entry-empty"
        data-testid="enterprise-entry"
        aria-labelledby="enterprise-entry-empty-title"
        lang={isZh ? 'zh' : 'en'}
      >
        <div className="enterprise-entry-empty__card">
          <div className="enterprise-entry-empty__header">
            <div className="enterprise-entry-empty__brand">
              JIUWEN<span>SWARM</span>
            </div>
            <div
              className="enterprise-entry-empty__language"
              role="group"
              aria-label={t('enterpriseEntry.language')}
            >
              <Button
                data-testid="enterprise-entry-language-zh"
                size="sm"
                variant={isZh ? 'primary' : 'quiet'}
                aria-pressed={isZh}
                lang="zh"
                onClick={() => void i18n.changeLanguage('zh')}
              >
                中
              </Button>
              <Button
                data-testid="enterprise-entry-language-en"
                size="sm"
                variant={isZh ? 'quiet' : 'primary'}
                aria-pressed={!isZh}
                lang="en"
                onClick={() => void i18n.changeLanguage('en')}
              >
                En
              </Button>
            </div>
          </div>
          <div className="enterprise-entry-empty__eyebrow" data-testid="enterprise-entry-workspace">
            {t('enterpriseEntry.workspace')}
          </div>
          <h1 id="enterprise-entry-empty-title" data-testid="enterprise-entry-title">
            {t(choices.length ? 'enterpriseEntry.chooseAgent' : 'enterpriseEntry.emptyTitle')}
          </h1>
          {choices.length ? (
            <>
              <p data-testid="enterprise-entry-reason">
                {t(phase === 'ambiguous' ? 'enterpriseEntry.ambiguous' : 'enterpriseEntry.unavailable')}
              </p>
              <Input
                type="search"
                data-testid="enterprise-entry-search"
                aria-label={t('enterpriseEntry.search')}
                placeholder={t('enterpriseEntry.search')}
                prefix={<Search size={16} aria-hidden />}
                allowClear
                clearLabel={t('enterpriseEntry.clearSearch')}
                value={search}
                onChange={(value) => {
                  setSearch(value);
                  if (listRef.current) listRef.current.scrollTop = 0;
                }}
              />
              <div
                ref={listRef}
                className="enterprise-entry-empty__list"
                data-testid="enterprise-entry-list"
                data-long-list={choices.length > 5}
              >
                {results.map(({ item, url }) => (
                  <Button
                    key={agentContextKey(item)}
                    data-testid="enterprise-entry-agent"
                    data-variant={item.bot_id}
                    onClick={() => window.location.replace(url)}
                  >
                    {formatAgentContextLabel(localizeGroupName(item))}
                    <ChevronRight size={16} aria-hidden />
                  </Button>
                ))}
                {!results.length && (
                  <p role="status" data-testid="enterprise-entry-no-results">
                    {t('enterpriseEntry.noResults')}
                  </p>
                )}
              </div>
            </>
          ) : <p data-testid="enterprise-entry-status">{t('enterpriseEntry.noContext')}</p>}
          <div className={choices.length ? 'enterprise-entry-empty__actions' : undefined} data-testid="enterprise-entry-actions">
            <button
              className="enterprise-entry-empty__login"
              type="button"
              data-testid="enterprise-entry-login"
              onClick={() => provider?.redirectToLogin()}
            >
              {t('enterpriseEntry.backToLogin')}
            </button>
            <button
              className="enterprise-entry-empty__retry"
              type="button"
              data-testid="enterprise-entry-retry"
              onClick={() => window.location.reload()}
            >
              {t('enterpriseEntry.retry')}
            </button>
          </div>
        </div>
      </main>
    );
  }
  const errorMessage = typeof error === 'string' ? error : t(error.key);
  return (
    <div
      data-testid="enterprise-entry"
      style={{
        minHeight: '100vh',
        display: 'grid',
        placeItems: 'center',
        background: 'var(--color-bg-primary)',
        color: 'var(--color-text-primary)',
      }}
    >
      <div style={{ width: 'min(100%, 420px)', padding: 32 }}>
        <h1 data-testid="enterprise-entry-title" style={{ margin: '0 0 12px', fontSize: 28 }}>
          {t(phase === 'error' ? 'enterpriseEntry.errorTitle' : 'enterpriseEntry.loadingTitle')}
        </h1>
        <p data-testid="enterprise-entry-status" style={{ margin: 0, lineHeight: 1.6 }}>
          {phase === 'error' ? errorMessage : t('enterpriseEntry.loading')}
        </p>
        {phase === 'error' && (
          <>
            <button data-testid="enterprise-entry-retry" onClick={() => window.location.reload()}>
              {t('enterpriseEntry.retry')}
            </button>
            <button data-testid="enterprise-entry-login" onClick={() => provider?.redirectToLogin()}>
              {t('enterpriseEntry.login')}
            </button>
          </>
        )}
      </div>
    </div>
  );
}
