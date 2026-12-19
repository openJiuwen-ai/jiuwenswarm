import { openAssetPublish } from '../../features/assetPublishEvents';
import { canShowAssetPublish } from '../../features/assetPublishState';
import { formatUpdateTime } from '../../features/equipmentMarketplace';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Wrench, Link2, Plug, X, ExternalLink, Pencil } from 'lucide-react';
import { usePluginPackageStore } from '../../stores/pluginPackageStore';
import { localizedText } from '../../types/pluginPackage';
import { DetailPromptChip, DetailSection, EntityHeader, PageCard } from '../ui';
import { IconAvatar } from './Buttons';
import { ConfirmDialog } from './ConfirmDialog';
import { usePendingConnectorFlow, PendingConnectorModals } from './usePendingConnectorFlow';
import PromptSendIcon from '../../assets/agent-management/prompt-send.svg?react';
import UninstallIcon from '../../assets/agent-management/uninstall.svg?react';
import BackIcon from '../../assets/work-mode/arrow-left.svg?react';

interface PluginDetailPageProps {
  id: string;
  onBack: () => void;
  /** 从"我的扩展"里点进来的，还是从插件广场点进来的——面包屑和返回落点不一样。 */
  fromMy?: boolean;
  /** 从“我的扩展”卸载成功后调用，退出到“我的扩展 / 插件”列表页。 */
  onDeleted?: () => void;
  /** "会话使用"点击——真正入口是 ChatPanel 输入框的"+"面板，这里没有真实目的地。 */
  onUse?: (runtimePackageName: string) => void;
  /**
   * 点"试试这样用"下面的某个示例——跳新会话并把示例文案填进输入框，同时打开这个插件的会话内
   * 启用开关。跟 McpDetailPage.tsx 的 onUseExample 是同一条设计（App.tsx 那边对称接了
   * onUsePluginExample，走同一个 requestSessionNavigation('new', {initialInputValue,
   * initialEnabledPlugins:[id]})），只是插件这边不复用 MCP 那个 prop——两者的第二个参数语义
   * 不同（mcpName vs pluginId），且各自的"能不能点"门控条件也不共享一个 onUseExample 引用更
   * 清楚。不传就退化成纯展示（同款可选 prop 处理见 onUse）。
   */
  onUseExample?: (text: string, pluginId: string) => void;
  /** Edit entry for local packages (item.editable=true). */
  onEdit?: () => void;
}

// 2026-08-15 按钮矩阵再整改（去除全局启用/禁用，见
// state-model-rectification-v2-remove-global-toggle.md）：原来的"卸载"（可逆，广场视角，不需
// 确认）和"删除"（我的视角，需确认）合并成一个统一的"卸载"按钮，广场/我的两处都需要弹框确认
// （新方案文案明确写了）。插件还有一个状态轴——依赖的 connector 是否就绪（`connectionState`，
// 字段名和后端接口 `connection_state` 对齐，见 pluginPackageStore.ts 头注释）：已安装但未就绪
// 时展示断联 banner。
//
// 2026-08-17 对齐 专家与插件装备-前端接口_v2.md §1.6：占位字段 `connected` 换成真实
// `connectionState` 之后，"未就绪"不再是永远不触发的占位分支——现在有真实的 `pendingConnectors`
// 名单可用，"使用"按钮和断联 banner 的"连接MCP"都改成真正驱动连接续跑（复用
// usePendingConnectorFlow，和 McpDetailPage.tsx 的 handleUse/pendingUseAfterConnect 是同一个
// 设计意图，但这里用 ref 而不是 state 存"要不要连完自动跳转"这个标记——handleUse 里
// setState 和触发连接续跑是在同一个事件处理函数内同步发生的，若用 state，串行连接第一步的
// 回调闭包会读到这次渲染里 setState 生效前的旧值，导致连完误判"不需要跳转"；ref 没有这个
// 陈旧闭包问题）。
//
// 卸载会删除插件的本地文件。从“我的扩展”进入时，成功后返回“我的扩展 / 插件”；从广场进入时
// 保持原来的详情页行为，由广场资产定义继续展示未安装状态。
export function PluginDetailPage({ id, onBack, fromMy, onDeleted, onUse, onUseExample, onEdit }: PluginDetailPageProps) {
  const { t, i18n } = useTranslation();
  const detail = usePluginPackageStore((s) => s.detailCache[id]);
  const loadDetail = usePluginPackageStore((s) => s.loadDetail);
  const storeBusy = usePluginPackageStore(s => s.busyId === id || !!s.installingIds[id]);
  const installed = usePluginPackageStore((s) => s.installed[id] ?? false);
  const connectionState = usePluginPackageStore((s) => s.connectionStateMap[id] ?? 'disconnected');
  const installPending = usePluginPackageStore((s) => s.installPendingMap[id]);
  const clearInstallPending = usePluginPackageStore((s) => s.clearInstallPending);
  const install = usePluginPackageStore((s) => s.install);
  const uninstall = usePluginPackageStore((s) => s.uninstall);
  const deletePackage = usePluginPackageStore((s) => s.deletePackage);
  const [installing, setInstalling] = useState(false);
  const [confirmUninstall, setConfirmUninstall] = useState(false);
  const [uninstalling, setUninstalling] = useState(false);
  const [detailLoading, setDetailLoading] = useState(!detail);
  const [detailLoadFailed, setDetailLoadFailed] = useState(false);
  const detailRequestRef = useRef<{ seq: number; activeId: string | null }>({ seq: 0, activeId: null });
  const hadDetailRef = useRef(Boolean(detail));
  const deletedRef = useRef(false);

  const requestDetail = useCallback(() => {
    const seq = ++detailRequestRef.current.seq;
    detailRequestRef.current.activeId = id;
    setDetailLoading(true);
    setDetailLoadFailed(false);
    void loadDetail(id).then((loaded) => {
      if (detailRequestRef.current.seq !== seq) return;
      detailRequestRef.current.activeId = null;
      const populated = loaded && Boolean(usePluginPackageStore.getState().detailCache[id]);
      setDetailLoading(false);
      setDetailLoadFailed(!populated);
    });
  }, [id, loadDetail]);

  useEffect(() => {
    deletedRef.current = false;
    hadDetailRef.current = Boolean(usePluginPackageStore.getState().detailCache[id]);
    requestDetail();
    return () => {
      detailRequestRef.current.seq += 1;
      detailRequestRef.current.activeId = null;
    };
  }, [id, requestDetail]);

  // Reload once when detail transitions from populated to missing because a store
  // action (such as install or replacement confirmation) cleared detailCache.
  useEffect(() => {
    if (detail) {
      hadDetailRef.current = true;
      return;
    }
    if (
      hadDetailRef.current &&
      !detailLoading &&
      !detailLoadFailed &&
      !uninstalling &&
      !deletedRef.current &&
      detailRequestRef.current.activeId !== id
    ) {
      hadDetailRef.current = false;
      requestDetail();
    }
  }, [detail, detailLoading, detailLoadFailed, uninstalling, id, requestDetail]);

  // §1.6.3 首次安装：install() 半途失败会把 pending_connectors 记进 store（见
  // pluginPackageStore.ts install 注释），这里侦测到就自动起串行连接续跑；全部连完在
  // onAllConnected 里幂等重试 install（真正落盘，文档强调"再次调用同一个 install"）。
  const installFlow = usePendingConnectorFlow(
    () => {
      clearInstallPending(id, true);
      void install(id);
    },
    () => {
      // 依赖 connector 自动连接失败/被取消：清掉 pending 名单，否则下面这个 effect 会因为
      // installPending 仍非空而反复重启连接续跑。安装到此终止，用户处理好依赖 MCP 后可再点"安装"。
      // 失败原因 connectorStore 已写进自己的 error（顶层红色 Toast），这里不重复弹。
      clearInstallPending(id);
    },
  );

  useEffect(() => {
    if (installPending && installPending.length > 0 && !installFlow.active) {
      installFlow.start(installPending);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [installPending]);

  // §1.6.4 已装重连：直接用 detail.pendingConnectors 连，连完只刷新 detail（**不**再调
  // install——文档原文强调了两次"全程不调 install"）。连完不再自动跳转会话——"使用"按钮在
  // 未就绪时已 disabled（2026-08-29 用户要求待连接状态使用按钮不可用），连接由断联 banner
  // 触发，连完留在详情页让用户自己点"使用"。
  const reconnectFlow = usePendingConnectorFlow(() => {
    void loadDetail(id);
  });

  if (!detail) {
    const showLoading = !detailLoadFailed;
    return (
      <div className={`flex min-h-0 flex-1 flex-col${showLoading ? ' detail-loading-shell' : ''}`} data-testid="connector-market-plugin-detail-state">
        <button type="button" onClick={onBack} className="detail-back">
          <BackIcon aria-hidden="true" />
          {t('connectorMarket.common.back')}
        </button>
        <div
          className={showLoading ? 'detail-loading-center text-text-muted' : 'flex min-h-40 flex-col items-center justify-center gap-3 text-text-muted'}
          data-testid="connector-market-plugin-detail-state-body"
        >
          <p role={detailLoadFailed ? 'alert' : undefined}>
            {showLoading ? t('common.loading') : t('connectorMarket.common.loadFailed')}
          </p>
          {detailLoadFailed && (
            <button
              type="button"
              onClick={requestDetail}
              className="rounded-lg border border-border px-4 py-2 text-[14px] text-text hover:bg-hover"
            >
              {t('common.retry')}
            </button>
          )}
        </div>
      </div>
    );
  }

  const title = localizedText(detail.displayName, i18n.language);
  const updatedAt = formatUpdateTime(detail.updateTime, i18n.language);
  const memoryHttp = detail.memoryAccess?.managed_http;
  const localMemory = detail.memoryAccess?.mode === 'local' ? detail.memoryAccess : undefined;
  const linked = connectionState === 'connected';
  const installBusy = installing || storeBusy || installFlow.active;

  async function handleInstall() {
    setInstalling(true);
    await install(id);
    setInstalling(false);
  }

  // "使用"：仅在依赖 connector 已就绪（linked）时可点——按钮在 !linked 时 disabled（见下方
  // JSX），进来时必然已就绪，直接跳转。未就绪时的连接走断联 banner 的"连接MCP"，不再由
  // "使用"按钮承担触发连接续跑的职责（2026-08-29 用户要求：待连接状态使用按钮不可用）。
  function handleUse() {
    if (linked) onUse?.(detail.runtimePackageName);
  }

  async function handleUninstall() {
    setUninstalling(true);
    if (fromMy) {
      const removed = await deletePackage(id);
      if (removed) deletedRef.current = true;
      setUninstalling(false);
      if (!removed) return;
      setConfirmUninstall(false);
      onDeleted?.();
      return;
    }
    await uninstall(id);
    setConfirmUninstall(false);
    setUninstalling(false);
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="connector-market-plugin-detail">
      <button type="button" onClick={onBack} className="detail-back" data-testid="connector-market-plugin-detail-back">
        <BackIcon aria-hidden="true" />
        {t('connectorMarket.common.back')}
      </button>

      <div className="detail-body relative flex-1 min-h-0 overflow-y-auto pb-6">
        {/* 头部：与 skill/agent 详情共用的 EntityHeader（头像/标题 20px/30px/标签行/操作区） */}
        <EntityHeader
          testId="connector-market-plugin-detail-header"
          avatar={{ name: title, iconUrl: detail.avatar, testId: 'connector-market-plugin-detail-avatar' }}
          title={title}
          titleTestId="connector-market-plugin-detail-name"
          tags={detail.tags.length > 0 ? detail.tags.map((tag) => localizedText(tag, i18n.language)) : undefined}
          actions={
            /* 对齐 agent-management 详情页头部操作区：容器/按钮统一走共享类
            .detail-actions / .detail-action（见 index.css，规格源自
            .agent-management-detail__actions，发布/卸载为文字链接态、使用/安装为 28px 药丸） */
            <div className="detail-actions" data-testid="connector-market-plugin-detail-actions">
              {canShowAssetPublish(installed) && (
                <button
                  type="button"
                  className="detail-action"
                  data-testid="connector-market-plugin-publish"
                  onClick={() =>
                    openAssetPublish({ kind: 'plugin', local_id: id, avatar_url: detail.avatar || undefined })
                  }
                >
                  <PromptSendIcon aria-hidden="true" />
                  {t('skills.actions.publish')}
                </button>
              )}
              {/* Local packages are editable through plugin_packages.update: identity,
              skills and connector bindings may all change. */}
              {detail.source === 'local' && detail.editable !== false && onEdit && (
                <button
                  type="button"
                  className="detail-action"
                  onClick={onEdit}
                  data-testid="connector-market-plugin-detail-edit"
                >
                  <Pencil size={14} />
                  {t('connectorMarket.card.edit')}
                </button>
              )}
              {(installed || detail.source === 'local') && (
                <button
                  type="button"
                  className="detail-action"
                  disabled={uninstalling}
                  onClick={() => setConfirmUninstall(true)}
                  data-testid="connector-market-plugin-detail-uninstall"
                >
                  <UninstallIcon aria-hidden="true" />
                  {uninstalling ? t('connectorMarket.card.uninstalling') : t('connectorMarket.card.uninstall')}
                </button>
              )}
              {(fromMy || installed) && onUse && (
                <button
                  type="button"
                  className="detail-action detail-action--use"
                  onClick={handleUse}
                  disabled={!installed || !linked || reconnectFlow.active}
                  data-testid="connector-market-plugin-detail-use"
                >
                  {t('connectorMarket.card.use')}
                </button>
              )}
              {!fromMy && !installed && (
                <button
                  type="button"
                  className="detail-action detail-action--install"
                  disabled={installBusy}
                  aria-busy={installBusy}
                  onClick={handleInstall}
                  data-testid="connector-market-plugin-detail-install"
                >
                  {installBusy ? t('connectorMarket.card.installing') : t('connectorMarket.card.install')}
                </button>
              )}
            </div>
          }
        />

        {/* "已安装+依赖 connector 未就绪"断联提示（§1.6.4 已装重连）——"连接MCP"直接用
          detail.pendingConnectors 驱动真实连接续跑，不再是空目的地占位。
          2026-08-20 用户明确要求：文案不变，但图标/"连接MCP"文字颜色/整行底色直接抄
          McpDetailPage.tsx 断联 banner 那一版视觉（浅红底 --color-feedback-danger-banner +
          红圆底白X图标 + accent蓝链接文字），不用这里原来的纯文字+danger红。 */}
        {installed && !linked && (
          <div
            className="flex items-center gap-1.5 rounded-lg bg-[color:var(--color-feedback-danger-banner)] px-3 py-2 text-[13px] text-text-muted"
            data-testid="connector-market-plugin-detail-disconnect-banner"
          >
            <span className="flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full bg-danger">
              <X size={9} strokeWidth={3} className="text-text-inverse" />
            </span>
            <span>{t('connectorMarket.detail.mcpDisconnectedBanner')}</span>
            <button
              type="button"
              disabled={reconnectFlow.active}
              className="flex items-center gap-0.5 font-medium text-[color:var(--color-chat-accent)] hover:opacity-80 disabled:opacity-60"
              onClick={() => reconnectFlow.start(detail.pendingConnectors ?? [])}
              data-testid="connector-market-plugin-detail-connect-mcp"
            >
              {t('connectorMarket.detail.connectMcp')}
              <ExternalLink size={12} />
            </button>
          </div>
        )}

        {confirmUninstall && (
          <ConfirmDialog
            title={t('connectorMarket.confirmUninstall.title', { name: title })}
            message={t('connectorMarket.confirmUninstallPlugin.message')}
            confirmLabel={t('connectorMarket.card.uninstall')}
            busy={uninstalling}
            onCancel={() => setConfirmUninstall(false)}
            onConfirm={handleUninstall}
          />
        )}

        <DetailSection
          titleTestId="connector-market-plugin-detail-basic-info-title"
          title={t('connectorMarket.detail.sections.basicInfo')}
        >
          <p>{localizedText(detail.displayDescription, i18n.language)}</p>
          {memoryHttp && (
            <div className="flex flex-col gap-1" data-testid="connector-market-memory-service" data-variant="http">
              <strong>{t('connectorMarket.detail.memoryAccess.managedHttp')}</strong>
              <div>
                {t(memoryHttp.running
                  ? 'connectorMarket.detail.memoryAccess.serviceRunning'
                  : 'connectorMarket.detail.memoryAccess.serviceStopped')}
              </div>
              {memoryHttp.running && <div>{memoryHttp.base_url}</div>}
            </div>
          )}
          {localMemory && (
            <div className="flex flex-col gap-1" data-testid="connector-market-memory-service" data-variant="local">
              <strong>{t('connectorMarket.detail.memoryAccess.localService')}</strong>
              <div>
                {t(localMemory.supported === false
                  ? 'connectorMarket.detail.memoryAccess.localUnsupported'
                  : localMemory.configured
                  ? 'connectorMarket.detail.memoryAccess.localConfigured'
                  : 'connectorMarket.detail.memoryAccess.localUnconfigured')}
              </div>
            </div>
          )}
        </DetailSection>

        {updatedAt && (
          <DetailSection
            testId="connector-market-plugin-detail-update-time"
            titleTestId="connector-market-plugin-detail-update-time-title"
            title={t('connectorMarket.detail.updateTime')}
          >
            <p>{updatedAt}</p>
          </DetailSection>
        )}

        {/* "试试这样用"——照抄 McpDetailPage.tsx 同款示例区，2026-08-21 后端 show 接口新增
          quickInputs（双语对象数组，跟 MCP 的 examples: string[] 不同，要过 localizedText()）。
          未就绪（installed && !linked）时这个插件在会话里根本用不了，示例点了也没意义，跟 MCP
          那边"onUseExample && linked 才可点，否则渲染成不可点的纯展示 span"是同一个门控。
          药丸底样式与 icon/文案布局统一走共享组件 ui/DetailPromptChip（与专家详情快捷输入
          完全同款）；容器 .detail-prompt-list 每项独占一行、限宽 696px。 */}
        {detail.quickInputs && detail.quickInputs.length > 0 && (
          <DetailSection
            titleTestId="connector-market-plugin-detail-examples-title"
            title={t('connectorMarket.detail.sections.examples')}
          >
            <div className="detail-prompt-list" data-testid="connector-market-plugin-detail-examples">
              {detail.quickInputs.map((quickInput, index) => {
                const text = localizedText(quickInput, i18n.language);
                if (!text) return null;
                const key = `${text}-${index}`;
                return onUseExample && linked ? (
                  <DetailPromptChip
                    key={key}
                    text={text}
                    onClick={() => onUseExample(text, detail.runtimePackageName)}
                    testId="connector-market-plugin-detail-example"
                    variant={text}
                  />
                ) : (
                  <DetailPromptChip
                    key={key}
                    text={text}
                    testId="connector-market-plugin-detail-example"
                    variant={text}
                  />
                );
              })}
            </div>
          </DetailSection>
        )}

        {detail.skills.length > 0 && (
          <DetailSection
            titleTestId="connector-market-plugin-detail-skills-title"
            title={t('connectorMarket.detail.sections.skills')}
          >
            {/* 能力卡片统一复用 ui/PageCard（与 MCP 详情技能/工具区块同款），不改其任何样式 */}
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {detail.skills.map((skill) => {
                const title = localizedText(skill.displayName, i18n.language);
                return (
                  <PageCard
                    key={skill.id}
                    avatar={{ name: title }}
                    title={title}
                    description={localizedText(skill.displayDescription, i18n.language)}
                  />
                );
              })}
            </div>
          </DetailSection>
        )}

        {detail.tools.length > 0 && (
          <DetailSection
            titleTestId="connector-market-plugin-detail-tools-title"
            title={t('connectorMarket.detail.sections.tools')}
          >
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {detail.tools.map((tool) => {
                const title = localizedText(tool.displayName, i18n.language);
                return (
                  <PageCard
                    key={tool.id}
                    avatar={<IconAvatar icon={<Wrench size={21} />} />}
                    title={title}
                    description={localizedText(tool.displayDescription, i18n.language)}
                  />
                );
              })}
            </div>
          </DetailSection>
        )}

        {detail.rails.length > 0 && (
          <DetailSection
            titleTestId="connector-market-plugin-detail-rails-title"
            title={t('connectorMarket.detail.sections.rails')}
          >
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {detail.rails.map((rail) => {
                const title = localizedText(rail.displayName, i18n.language);
                return (
                  <PageCard
                    key={rail.id}
                    avatar={<IconAvatar icon={<Link2 size={21} />} />}
                    title={title}
                    description={localizedText(rail.displayDescription, i18n.language)}
                  />
                );
              })}
            </div>
          </DetailSection>
        )}

        {detail.mcps.length > 0 && (
          <DetailSection
            titleTestId="connector-market-plugin-detail-mcps-title"
            title={t('connectorMarket.detail.sections.mcps')}
          >
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {detail.mcps.map((mcp) => {
                const title = localizedText(mcp.displayName, i18n.language);
                return (
                  <PageCard
                    key={mcp.id}
                    avatar={<IconAvatar icon={<Plug size={21} />} />}
                    title={title}
                    description={localizedText(mcp.displayDescription, i18n.language)}
                  />
                );
              })}
            </div>
          </DetailSection>
        )}

        {/* 首次安装（installFlow）和已装重连（reconnectFlow）互斥——一个插件同一时刻只会处于
          "未安装"或"已装但未就绪"其中一种状态，不会两个 flow 同时 active，但保险起见两套弹窗
          都按各自的 active 状态独立渲染，不额外加互斥判断。 */}
        <PendingConnectorModals flow={installFlow} />
        <PendingConnectorModals flow={reconnectFlow} />
      </div>
    </div>
  );
}
