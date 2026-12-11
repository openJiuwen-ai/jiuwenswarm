import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { EditableCombobox } from './EditableCombobox';
import { isClickOutside } from './clickOutside';
import {
  agentContextKey,
  formatAgentContextLabel,
  useEnterpriseContext,
} from '../../services/enterpriseContext';

type ContextMode = 'select' | 'custom';

export function EnterpriseContextSwitcher() {
  const { t } = useTranslation();
  const enterprise = useEnterpriseContext();
  const [contextOpen, setContextOpen] = useState(false);
  const [contextMode, setContextMode] = useState<ContextMode>('select');
  const [listSelectionKey, setListSelectionKey] = useState('');
  const [customBotId, setCustomBotId] = useState('');
  const [customGroupId, setCustomGroupId] = useState('');
  const [customUserId, setCustomUserId] = useState('');
  const [customClusterId, setCustomClusterId] = useState('');
  const contextButtonRef = useRef<HTMLButtonElement>(null);
  const contextPanelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!contextOpen) return;
    const handleClickOutside = (event: MouseEvent) => {
      if (isClickOutside(event.target as Node | null, [contextPanelRef.current, contextButtonRef.current])) {
        setContextOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, [contextOpen]);

  // 只依赖选中上下文的字段值：父级 contextError/contextSwitching/语言变化
  // 会重建 enterprise 对象，若依赖整个对象会用旧值覆盖用户正在填写的输入。
  const selectedBotId = enterprise?.selected.bot_id;
  const selectedGroupId = enterprise?.selected.group_id;
  const selectedUserId = enterprise?.selected.user_id;
  const selectedClusterId = enterprise?.selected.cluster_id;

  useEffect(() => {
    if (!contextOpen) return;
    setCustomBotId(selectedBotId ?? '');
    setCustomGroupId(selectedGroupId ?? '');
    setCustomUserId(selectedUserId ?? '');
    setCustomClusterId(selectedClusterId ?? '');
  }, [contextOpen, selectedBotId, selectedGroupId, selectedUserId, selectedClusterId]);

  const activeMode: ContextMode = useMemo(() => {
    if (!enterprise) return 'select';
    const selectedKey = agentContextKey(enterprise.selected);
    return enterprise.contexts.some(item => agentContextKey(item) === selectedKey) ? 'select' : 'custom';
  }, [enterprise]);

  useLayoutEffect(() => {
    setContextMode(activeMode);
  }, [activeMode]);

  useEffect(() => {
    if (!enterprise?.contexts.length) return;
    const selectedKey = agentContextKey(enterprise.selected);
    if (enterprise.contexts.some(item => agentContextKey(item) === selectedKey)) {
      setListSelectionKey(selectedKey);
      return;
    }
    setListSelectionKey('');
  }, [enterprise]);

  const agentContextOptions = useMemo(
    () =>
      (enterprise?.contexts ?? []).map(item => ({
        value: agentContextKey(item),
        label: formatAgentContextLabel(item),
      })),
    [enterprise?.contexts],
  );

  if (!enterprise) return null;
  const displayName = enterprise.user.display_name || enterprise.user.user_id;

  return (
    <>
      <button
        ref={contextButtonRef}
        type="button"
        className={`icon-rail-nav-item${contextOpen ? ' icon-rail-nav-item--active' : ''}`}
        onClick={() => setContextOpen(open => !open)}
        aria-label={t('sessionSidebar.enterpriseContext.userContext')}
        title={t('sessionSidebar.enterpriseContext.userContext')}
        data-testid="session-sidebar-enterprise-context-button"
      >
        <span className="icon-rail-nav-item__icon">{displayName.slice(0, 1).toUpperCase()}</span>
        <span className="icon-rail-nav-item__label">{t('sessionSidebar.enterpriseContext.user')}</span>
      </button>
      {contextOpen && (
        <div ref={contextPanelRef} className="enterprise-context-popover" data-testid="session-sidebar-enterprise-context-popover">
          <div className="enterprise-context-popover__user">
            {displayName}
            <small>{enterprise.user.user_id}</small>
          </div>
          <div
            className="enterprise-context-popover__modes"
            role="tablist"
            aria-label={t('sessionSidebar.enterpriseContext.modeAria')}
            data-testid="session-sidebar-enterprise-context-modes"
          >
            <button
              type="button"
              role="tab"
              aria-selected={contextMode === 'select'}
              className={`enterprise-context-popover__mode${contextMode === 'select' ? ' enterprise-context-popover__mode--active' : ''}`}
              data-testid="session-sidebar-enterprise-context-mode-select"
              disabled={enterprise.contextSwitching}
              onClick={() => {
                if (activeMode === 'custom') setListSelectionKey('');
                setContextMode('select');
              }}
            >
              {t('sessionSidebar.enterpriseContext.selectAgent')}
              {activeMode === 'select' && (
                <span className="enterprise-context-popover__mode-check" aria-hidden>✓</span>
              )}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={contextMode === 'custom'}
              className={`enterprise-context-popover__mode${contextMode === 'custom' ? ' enterprise-context-popover__mode--active' : ''}`}
              data-testid="session-sidebar-enterprise-context-mode-custom"
              disabled={enterprise.contextSwitching}
              onClick={() => setContextMode('custom')}
            >
              {t('sessionSidebar.enterpriseContext.custom')}
              {activeMode === 'custom' && (
                <span className="enterprise-context-popover__mode-check" aria-hidden>✓</span>
              )}
            </button>
          </div>
          {contextMode === 'select' ? (
            <label>
              {t('sessionSidebar.enterpriseContext.agentOrgLabel')}
              <EditableCombobox
                ariaLabel={t('sessionSidebar.enterpriseContext.agentOrgLabel')}
                emptyText={t('sessionSidebar.enterpriseContext.noMatch')}
                placeholder={t('sessionSidebar.enterpriseContext.pleaseSelect')}
                value={listSelectionKey}
                disabled={enterprise.contextSwitching}
                options={agentContextOptions}
                onOpen={enterprise.refreshContexts}
                onChange={key => {
                  // 选择模式只接受列表中的完整上下文；自由输入交给自定义模式。
                  if (!agentContextOptions.some(option => option.value === key)) return;
                  setListSelectionKey(key);
                  enterprise.onContextChange(key);
                }}
              />
            </label>
          ) : (
            <>
              <label>
                {t('sessionSidebar.enterpriseContext.botId')}
                <input
                  className="enterprise-context-popover__input"
                  data-testid="session-sidebar-enterprise-context-bot-id"
                  value={customBotId}
                  disabled={enterprise.contextSwitching}
                  onChange={event => setCustomBotId(event.target.value)}
                  aria-label={t('sessionSidebar.enterpriseContext.botId')}
                />
              </label>
              <label>
                {t('sessionSidebar.enterpriseContext.groupId')}
                <input
                  className="enterprise-context-popover__input"
                  data-testid="session-sidebar-enterprise-context-group-id"
                  value={customGroupId}
                  disabled={enterprise.contextSwitching}
                  onChange={event => setCustomGroupId(event.target.value)}
                  aria-label={t('sessionSidebar.enterpriseContext.groupId')}
                />
              </label>
              <label>
                {t('sessionSidebar.enterpriseContext.userId')}
                <input
                  className="enterprise-context-popover__input"
                  data-testid="session-sidebar-enterprise-context-user-id"
                  value={customUserId}
                  disabled={enterprise.contextSwitching}
                  onChange={event => setCustomUserId(event.target.value)}
                  aria-label={t('sessionSidebar.enterpriseContext.userId')}
                />
              </label>
              <label>
                {t('sessionSidebar.enterpriseContext.clusterId')}
                <input
                  className="enterprise-context-popover__input"
                  data-testid="session-sidebar-enterprise-context-cluster-id"
                  value={customClusterId}
                  disabled={enterprise.contextSwitching}
                  onChange={event => setCustomClusterId(event.target.value)}
                  aria-label={t('sessionSidebar.enterpriseContext.clusterId')}
                />
              </label>
              <button
                type="button"
                className="enterprise-context-popover__apply"
                data-testid="session-sidebar-enterprise-context-apply"
                disabled={enterprise.contextSwitching}
                onClick={() => enterprise.onCustomContextApply({
                  botId: customBotId,
                  groupId: customGroupId,
                  userId: customUserId,
                  clusterId: customClusterId,
                })}
              >
                {t('sessionSidebar.enterpriseContext.apply')}
              </button>
            </>
          )}
          {enterprise.contextSwitching && (
            <div
              className="enterprise-context-popover__status"
              data-testid="session-sidebar-enterprise-context-status"
            >
              {t('sessionSidebar.enterpriseContext.switching')}
            </div>
          )}
          {enterprise.contextError && (
            <div
              className="enterprise-context-popover__error"
              data-testid="session-sidebar-enterprise-context-error"
            >
              {enterprise.contextError}
            </div>
          )}
          <button
            type="button"
            className="enterprise-context-popover__logout"
            onClick={enterprise.onLogout}
            data-testid="session-sidebar-enterprise-context-logout"
          >
            {t('sessionSidebar.enterpriseContext.logout')}
          </button>
        </div>
      )}
    </>
  );
}
