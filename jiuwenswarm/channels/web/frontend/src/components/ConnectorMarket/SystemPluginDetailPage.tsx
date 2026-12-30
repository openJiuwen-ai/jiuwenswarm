import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { RefreshCw, Zap } from 'lucide-react';
import { CloseButton, DetailSection, Dialog, EntityHeader, MarkdownPane, PageCard, PageToolbar, Select, Tabs } from '../ui';
import { MarkdownRenderer } from '../MarkdownRenderer';
import { IconAvatar } from './Buttons';
import { ConfirmDialog } from './ConfirmDialog';
import { DefinitionFilePreview, findDefaultDefinitionFile } from '../AgentManagementPanel/DefinitionFilePreview';
import type { AgentFileContent, DefinitionFileEntry, RequestStatus } from '../../features/agentManagement';
import { CONFLICT_INSTALL_CANCELLED, systemPluginApi } from '../../services/extensionsV2Api';
import { useSystemPluginStore } from '../../stores/systemPluginStore';
import { toast } from '../ui/Toast/toastStore';
import { localizedText } from '../../types/localized';
import { formatUpdateTime } from '../../features/equipmentMarketplace';
import type { SystemPluginDetail, SystemPluginMember, SystemPluginVersionState } from '../../types/systemPlugin';
import UninstallIcon from '../../assets/agent-management/uninstall.svg?react';
import PromptSendIcon from '../../assets/agent-management/prompt-send.svg?react';
import BackIcon from '../../assets/work-mode/arrow-left.svg?react';
import { SystemPluginSwitch } from './SystemPluginSwitch';
import { hasOtherEnabledSystemPlugin } from './systemPluginConflict';
import { systemPluginFailureText } from './systemPluginErrors';
import { openAssetPublish } from '../../features/assetPublishEvents';
import './ConnectorMarket.css';

const README_DIALOG_TITLE_ID = 'system-plugin-readme-dialog-title';
const PREVIEW_DIALOG_TITLE_ID = 'system-plugin-preview-dialog-title';
const MEMBER_DIALOG_TITLE_ID = 'system-plugin-member-dialog-title';
const UNINSTALL_FALLBACK_TITLE_ID = 'system-plugin-uninstall-fallback-title';

interface SystemPluginDetailPageProps {
  id: string;
  onBack: () => void;
  onDeleted?: () => void;
}

type DetailTab = 'content' | 'files';

function messageOf(error: unknown): string {
  return error instanceof Error && error.message ? error.message : String(error);
}

export function SystemPluginDetailPage({ id, onBack, onDeleted }: SystemPluginDetailPageProps) {
  const { t, i18n } = useTranslation();
  const detail = useSystemPluginStore((s) => s.detailCache[id]);
  const packageId = detail?.packageId || id;
  // Installed packages are addressed by package id; Hub cards open by asset id,
  // whose version files may not exist. Prefer the local copy once it is installed.
  const fileSourceId = detail?.installed && detail.packageId ? detail.packageId : id;
  const busy = useSystemPluginStore((s) => !!s.busyIds[id] || !!s.busyIds[packageId]);
  const installingIds = useSystemPluginStore((s) => s.installingIds);
  const loadDetail = useSystemPluginStore((s) => s.loadDetail);
  const install = useSystemPluginStore((s) => s.install);
  const uninstall = useSystemPluginStore((s) => s.uninstall);
  const reload = useSystemPluginStore((s) => s.reload);
  const setEnabled = useSystemPluginStore((s) => s.setEnabled);
  const [loading, setLoading] = useState(!detail);
  const [failed, setFailed] = useState(false);
  const [pendingDetail, setPendingDetail] = useState<SystemPluginDetail | null>(null);
  const [confirmUninstall, setConfirmUninstall] = useState(false);
  const [uninstallFallback, setUninstallFallback] = useState<string | null>(null);
  const [fallbackVersion, setFallbackVersion] = useState('');
  const [pendingVersion, setPendingVersion] = useState<string | null>(null);
  const [pendingInstallVersion, setPendingInstallVersion] = useState<string | null>(null);
  const [installCheckPending, setInstallCheckPending] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [tab, setTab] = useState<DetailTab>('content');
  const [files, setFiles] = useState<DefinitionFileEntry[]>([]);
  const [filesStatus, setFilesStatus] = useState<RequestStatus>('idle');
  const [filesError, setFilesError] = useState<string | null>(null);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [fileContent, setFileContent] = useState<AgentFileContent | null>(null);
  const [fileStatus, setFileStatus] = useState<RequestStatus>('idle');
  const [fileError, setFileError] = useState<string | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [readmeOpen, setReadmeOpen] = useState(false);
  const [readmeClipped, setReadmeClipped] = useState(false);
  const [memberTarget, setMemberTarget] = useState<SystemPluginMember | null>(null);
  const memberDetail = useSystemPluginStore((s) => (memberTarget ? s.detailCache[memberTarget.packageId] : undefined));
  const [selectedVersion, setSelectedVersion] = useState<string | null>(null);
  const [versionStates, setVersionStates] = useState<SystemPluginVersionState[]>([]);
  const [versionLoading, setVersionLoading] = useState(false);
  const readmeRef = useRef<HTMLDivElement>(null);
  const versionRef = useRef<string | undefined>(undefined);
  const filesRevisionRef = useRef(0);
  const fileRevisionRef = useRef(0);

  const selectFile = useCallback(
    async (path: string) => {
      const revision = ++fileRevisionRef.current;
      setSelectedPath(path);
      setFileStatus('loading');
      setFileError(null);
      try {
        const content = await systemPluginApi.file(fileSourceId, path, versionRef.current);
        if (revision !== fileRevisionRef.current) return;
        setFileContent(content);
        setFileStatus('success');
      } catch (error) {
        if (revision !== fileRevisionRef.current) return;
        setFileContent(null);
        setFileError(messageOf(error));
        setFileStatus('error');
      }
    },
    [fileSourceId],
  );

  const requestFiles = useCallback(async () => {
    const revision = ++filesRevisionRef.current;
    setFilesStatus('loading');
    setFilesError(null);
    try {
      const tree = await systemPluginApi.files(fileSourceId, versionRef.current);
      if (revision !== filesRevisionRef.current) return;
      setFiles(tree);
      setFilesStatus('success');
      const first = findDefaultDefinitionFile(tree);
      if (first) await selectFile(first);
    } catch (error) {
      if (revision !== filesRevisionRef.current) return;
      setFilesError(messageOf(error));
      setFilesStatus('error');
    }
  }, [fileSourceId, selectFile]);

  const requestDetail = () => {
    setLoading(true);
    setFailed(false);
    void loadDetail(id).then((ok) => {
      setLoading(false);
      setFailed(!ok);
    });
  };

  const resetPanes = useCallback(() => {
    filesRevisionRef.current += 1;
    fileRevisionRef.current += 1;
    setFiles([]);
    setFilesStatus('idle');
    setFilesError(null);
    setSelectedPath(null);
    setFileContent(null);
    setFileStatus('idle');
    setFileError(null);
  }, []);

  useEffect(() => {
    setTab('content');
    setReadmeOpen(false);
    setReadmeClipped(false);
    setSelectedVersion(null);
    setPendingVersion(null);
    setPendingInstallVersion(null);
    setInstallCheckPending(false);
    versionRef.current = undefined;
    resetPanes();
    requestDetail();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, loadDetail, resetPanes]);

  useEffect(() => {
    if (!pendingDetail || pendingDetail === detail) return;
    setPendingDetail(null);
    if (!detail) (onDeleted ?? onBack)();
  }, [pendingDetail, detail, onDeleted, onBack]);

  useEffect(() => {
    if (selectedVersion !== null || !detail) return;
    const installed = detail.installedVersion || (detail.installed ? detail.version : '');
    versionRef.current = installed && (detail.versions ?? []).includes(installed)
      ? installed
      : detail.version || undefined;
  }, [detail, selectedVersion]);

  useEffect(() => {
    if (tab === 'files' && filesStatus === 'idle') void requestFiles();
  }, [tab, filesStatus, requestFiles]);

  useEffect(() => {
    const node = readmeRef.current;
    if (!node || readmeOpen) return;
    setReadmeClipped(node.scrollHeight > node.clientHeight + 1);
  }, [id, detail?.readme, i18n.language, readmeOpen]);

  useEffect(() => {
    if (!detail) {
      setVersionStates([]);
      return;
    }
    const reported = detail.versionStates ?? [];
    // Hub 卡片以 asset id 打开，返回的是 Hub 投影，不带本地副本的加载状态；
    // 已安装时按 package id 补读一次，让版本切换和卸载的判定与「我的扩展」一致。
    if (
      reported.length > 0
      || !detail.installed
      || !detail.packageId
      || detail.packageId === detail.id
    ) {
      setVersionStates(reported);
      return;
    }
    let cancelled = false;
    void systemPluginApi.show(detail.packageId)
      .then((installed) => {
        if (!cancelled) setVersionStates(installed?.versionStates ?? []);
      })
      .catch(() => {
        if (!cancelled) setVersionStates([]);
      });
    return () => { cancelled = true; };
  }, [detail]);

  if (!detail) {
    return (
      <div className={`flex min-h-0 flex-1 flex-col${loading ? ' detail-loading-shell' : ''}`} data-testid="connector-market-system-plugin-detail-state">
        <button type="button" onClick={onBack} className="detail-back">
          <BackIcon aria-hidden="true" />
          {t('connectorMarket.common.back')}
        </button>
        <div
          className={loading ? 'detail-loading-center text-text-muted' : 'flex min-h-40 flex-col items-center justify-center gap-3 text-text-muted'}
          data-testid="connector-market-system-plugin-detail-state-body"
        >
          <p role={failed ? 'alert' : undefined}>
            {loading ? t('common.loading') : t('connectorMarket.common.loadFailed')}
          </p>
          {failed && (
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
  const description = localizedText(detail.displayDescription, i18n.language);
  const details = localizedText(detail.details, i18n.language);
  const readme = localizedText(detail.readme, i18n.language);
  const isBundle = detail.kind === 'bundle';
  const status = isBundle
    ? t(`connectorMarket.systemPlugin.overall.${detail.overallStatus ?? 'not-installed'}`)
    : !detail.installed
      ? t('connectorMarket.systemPlugin.statusAvailable')
      : !detail.enabled
        ? t('connectorMarket.systemPlugin.statusDisabled')
        : detail.active
          ? t('connectorMarket.systemPlugin.statusActive')
          : t('connectorMarket.systemPlugin.statusInstalled');
  const source = detail.source === 'hub'
    ? t('connectorMarket.systemPlugin.sourceHub')
    : detail.source === 'builtin'
      ? t('connectorMarket.sourceFilter.builtin')
      : detail.source === 'local'
        ? t('connectorMarket.systemPlugin.sourceLocal')
        : '';
  const busyBlocked = busy || loading || versionLoading || installCheckPending;
  // 与 agent 插件详情页一致：安装（含冲突预检）期间按钮显示“安装中…”。
  const installing = installCheckPending || !!installingIds[packageId] || !!installingIds[id];
  const versions = detail.versions ?? [];
  // 加载失败的版本留在存储里以便重装，但不能再次切换到它。
  const failedVersions = new Set(
    versionStates
      .filter((state) => state.status === 'failed')
      .map((state) => state.version),
  );
  const installedVersion = detail.installedVersion || (detail.installed ? detail.version : '');
  const applicationManaged = detail.installed && detail.source === 'builtin';
  const initialVersion = installedVersion && versions.includes(installedVersion)
    ? installedVersion
    : detail.version;
  const currentVersion = selectedVersion && versions.includes(selectedVersion)
    ? selectedVersion
    : initialVersion;
  const uninstallTarget = isBundle ? currentVersion : (installedVersion || currentVersion);
  // 当前真实生效的版本；切换版本时旧副本会被禁用，卸载生效版本前需要让用户决定是否继续启用其他版本。
  const activeVersion = versionStates.find((state) => state.status === 'active')?.version
    || (detail.active ? installedVersion : '');
  const fallbackVersions = [...versions]
    .reverse()
    .filter((version) => version !== uninstallTarget
      && versionStates.some((state) => state.version === version && state.status !== 'failed'));
  // 已安装但没有生效实例（被禁用，或切换版本后剩余的 standby 副本）时标记未生效。
  // 开关状态只认后端返回的 enabled，列表页与详情页共用同一判定。
  const notEffective = detail.installed && !detail.active && !detail.enabled;
  const effectiveEnabled = detail.enabled;
  // 卸载弹窗按钮取决于本地实际安装的版本数：Hub 上架多个版本但工作区只装一个时仍走单版本确认。
  const installedVersionCount = versionStates.length > 0
    ? new Set(versionStates.map((state) => state.version)).size
    : versions.length;
  const multiVersion = installedVersionCount > 1;
  const versionOptions = [...versions]
    .reverse()
    .map((version) => ({
      value: version,
      label: version,
      ...(failedVersions.has(version)
        ? { disabled: true, disabledReason: t('connectorMarket.systemPlugin.versionUnavailable') }
        : {}),
    }));

  const failureText = (failure: { error?: string; code?: string }) =>
    systemPluginFailureText(failure.code, failure.error, t);

  async function runAction(
    action: () => Promise<{ ok: boolean; error?: string; code?: string }>,
    onDone?: () => void,
  ): Promise<boolean> {
    setActionError(null);
    const result = await action();
    if (result.ok) {
      onDone?.();
      return true;
    }
    setActionError(failureText(result));
    return false;
  }

  async function handleInstall(version = currentVersion) {
    return runAction(async () => {
      const result = await install(id, version);
      if (result.ok) await loadDetail(id, version);
      return result;
    });
  }

  async function requestInstall(version = currentVersion) {
    setActionError(null);
    setInstallCheckPending(true);
    let hasConflict = false;
    try {
      hasConflict = await hasOtherEnabledSystemPlugin(packageId);
    } catch {
      // Conflict discovery is advisory; a transient catalog failure must not block installation.
    } finally {
      setInstallCheckPending(false);
    }
    if (hasConflict) {
      setPendingInstallVersion(version);
      return;
    }
    await handleInstall(version);
  }

  async function handleReload() {
    await runAction(async () => {
      const result = await reload(packageId, isBundle ? currentVersion : undefined);
      if (result.ok) await loadDetail(id, currentVersion);
      return result;
    });
  }

  function requestVersionUninstall(version: string) {
    setConfirmUninstall(false);
    setActionError(null);
    // 卸载的是当前生效版本且还有别的已安装版本：让用户决定卸载后由哪个版本继续生效。
    // 组合包卸载同样不会自动启用其余版本，沿用同一交互。
    if (version === activeVersion && fallbackVersions.length > 0) {
      setFallbackVersion(fallbackVersions[0]);
      setUninstallFallback(version);
      return;
    }
    void handleUninstall(version);
  }

  async function activateVersion(target: string, previous: string) {
    setVersionLoading(true);
    try {
      const result = await install(id, target, { reportError: false });
      if (!result.ok && result.code !== CONFLICT_INSTALL_CANCELLED) return result;

      // Installing a disabled copy is a success, but it cannot take over from a running version.
      // Query the local package ID because the Hub asset may omit the installed version states.
      const local = result.ok ? await systemPluginApi.show(packageId).catch(() => null) : null;
      const status = local?.versionStates?.find((item) => item.version === target)?.status;
      const selected = local?.active && local.installedVersion === target;
      if (selected && (status === 'active' || status === 'partial')) {
        return result;
      }

      setSelectedVersion(null);
      versionRef.current = undefined;
      resetPanes();
      await loadDetail(id);
      const unconfirmed = result.ok && status !== 'disabled' && status !== 'standby';
      toast.open({
        id: 'system-plugin-version-unchanged',
        content: t(unconfirmed
          ? 'connectorMarket.systemPlugin.versionNotConfirmed'
          : 'connectorMarket.systemPlugin.versionNotSwitched', { version: target, previous }),
        variant: unconfirmed ? 'warning' : 'info',
      });
      return null;
    } finally {
      setVersionLoading(false);
    }
  }

  async function handleUninstall(version?: string, fallback?: string) {
    setConfirmUninstall(false);
    setUninstallFallback(null);
    setActionError(null);
    if (fallback && version) {
      // 先切换用户选择的版本；切换失败时保持现状，不卸载当前生效版本。
      const switched = await activateVersion(fallback, version);
      if (!switched) return;
      if (!switched.ok) {
        setActionError(failureText(switched));
        return;
      }
    }
    const result = await uninstall(packageId, version, id);
    if (!result.ok) {
      setActionError(failureText(result));
      return;
    }
    if (result.detail === 'removed') {
      (onDeleted ?? onBack)();
      return;
    }
    if (result.detail === 'unavailable') {
      setFailed(true);
      setTab('content');
    }
    setSelectedVersion(null);
    resetPanes();
  }

  async function handleVersionChange(version: string) {
    if (!version || version === currentVersion) return;
    setActionError(null);
    setSelectedVersion(version);
    versionRef.current = version;
    resetPanes();
    setVersionLoading(true);
    const ok = await loadDetail(id, version);
    setVersionLoading(false);
    if (!ok) setActionError(t('connectorMarket.common.loadFailed'));
  }

  function handleVersionSelect(version: string) {
    if (!version || version === currentVersion || failedVersions.has(version)) return;
    if (detail.installed && installedVersion && version !== installedVersion) {
      setPendingVersion(version);
      return;
    }
    void handleVersionChange(version);
  }

  async function handleSwitchVersion() {
    const version = pendingVersion;
    if (!version) return;
    const previous = installedVersion || versionRef.current || currentVersion;
    setPendingVersion(null);
    setSelectedVersion(version);
    versionRef.current = version;
    resetPanes();
    setActionError(null);
    // 失败由下面的专用提示统一说明，不再让全局错误 Toast 重复弹一次。
    const result = await activateVersion(version, previous);
    if (!result) return;
    if (result.ok) {
      await loadDetail(id, version);
      return;
    }
    // 切换失败时后端仍停留在原版本：回到原版本内容并用提示说明失败原因。
    setSelectedVersion(previous);
    versionRef.current = previous;
    await loadDetail(id, previous);
    toast.open({
      id: 'system-plugin-version-switch-failed',
      content: t('connectorMarket.systemPlugin.versionLoadFailed', {
        version,
        previous,
        error: failureText(result),
      }),
      variant: 'error',
      duration: 6,
      testId: 'connector-market-system-plugin-version-toast',
    });
  }

  async function handleEnabledChange(enable: boolean) {
    await runAction(async () => {
      // 详情页的开关跟随当前查看的版本：多版本下不指定版本会命中“最新安装版本”，
      // 出现切到老版本后开关却操作新版本的问题。
      const result = await setEnabled(packageId, enable, isBundle ? currentVersion : undefined);
      if (result.ok && result.pendingConflict) setPendingDetail(detail);
      else if (result.ok) await loadDetail(id, currentVersion);
      return result;
    });
  }

  function openMember(member: SystemPluginMember) {
    setMemberTarget(member);
    if (!useSystemPluginStore.getState().detailCache[member.packageId]) {
      void loadDetail(member.packageId);
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="connector-market-system-plugin-detail">
      <button type="button" onClick={onBack} className="detail-back">
        <BackIcon aria-hidden="true" />
        {t('connectorMarket.common.back')}
      </button>

      <div className="detail-body relative flex-1 min-h-0 overflow-y-auto pb-6">
        <EntityHeader
          testId="connector-market-system-plugin-detail-header"
          avatar={{ name: title, iconUrl: detail.avatar ?? undefined, testId: 'connector-market-system-plugin-detail-avatar' }}
          title={title}
          titleTestId="connector-market-system-plugin-detail-name"
          tags={[
            {
              label: t('connectorMarket.systemPlugin.badge'),
              testId: 'connector-market-system-plugin-detail-integration-type',
            },
            ...(source
              ? [{ label: source, testId: 'connector-market-system-plugin-detail-source' }]
              : []),
            { label: status, testId: 'connector-market-system-plugin-detail-status' },
            ...detail.tags.map((tag) => localizedText(tag, i18n.language)),
          ]}
          actions={
            <div className="detail-actions" data-testid="connector-market-system-plugin-detail-actions">
              {versions.length > 0 && (
                <Select
                  value={currentVersion}
                  options={versionOptions}
                  onChange={handleVersionSelect}
                  disabled={busyBlocked}
                  aria-label={t('connectorMarket.systemPlugin.version')}
                  title={t('connectorMarket.systemPlugin.version')}
                  className="h-7 min-w-[112px] text-[13px]"
                  data-testid="connector-market-system-plugin-detail-versions"
                />
              )}
              {!detail.installed && (
                <button
                  type="button"
                  className="detail-action detail-action--install"
                  disabled={busyBlocked || installing}
                  aria-busy={installing || undefined}
                  onClick={() => { void requestInstall(); }}
                  data-testid="connector-market-system-plugin-detail-install"
                >
                  {installing
                    ? t('connectorMarket.card.installing')
                    : t('connectorMarket.systemPlugin.install')}
                </button>
              )}
              {installedVersion && !notEffective && (
                <span className="detail-action detail-action--installed" data-testid="connector-market-system-plugin-detail-installed">
                  {t('connectorMarket.systemPlugin.installedVersion', { version: installedVersion })}
                </span>
              )}
              {notEffective && (
                <span
                  className="inline-flex h-7 items-center rounded-full px-3 text-[12px] font-medium text-warn"
                  data-testid="connector-market-system-plugin-detail-not-effective"
                >
                  {t('connectorMarket.systemPlugin.statusNotEffective')}
                </span>
              )}
              {detail.installed && !applicationManaged && (
                <button
                  type="button"
                  className="detail-action"
                  disabled={busyBlocked}
                  onClick={() => { void handleReload(); }}
                >
                  <RefreshCw size={14} />
                  {t('connectorMarket.systemPlugin.reload')}
                </button>
              )}
              {detail.installed && !applicationManaged && (
                <button
                  type="button"
                  className="detail-action"
                  disabled={busyBlocked}
                  onClick={() => setConfirmUninstall(true)}
                  data-testid="connector-market-system-plugin-detail-uninstall"
                >
                  <UninstallIcon aria-hidden="true" />
                  {t('connectorMarket.systemPlugin.uninstall')}
                </button>
              )}
              {detail.installed && detail.origin === 'user' && (
                <button
                  type="button"
                  className="detail-action"
                  disabled={busyBlocked}
                  onClick={() => openAssetPublish({ kind: 'system_plugin', local_id: packageId })}
                  data-testid="connector-market-system-plugin-detail-publish"
                >
                  <PromptSendIcon aria-hidden="true" />
                  {t('connectorMarket.systemPlugin.publish')}
                </button>
              )}
              {detail.installed && (!applicationManaged || detail.canToggle === true) && (
                <span
                  data-testid="connector-market-system-plugin-detail-enabled"
                  title={t(effectiveEnabled ? 'connectorMarket.systemPlugin.disable' : 'connectorMarket.systemPlugin.enable')}
                >
                  <SystemPluginSwitch
                    packageId={packageId}
                    checked={effectiveEnabled}
                    disabled={busyBlocked}
                    onChange={handleEnabledChange}
                  />
                </span>
              )}
            </div>
          }
        />

        {actionError && (
          <p
            role="alert"
            className="mb-4 text-[13px] text-danger"
            data-testid="connector-market-system-plugin-detail-error"
          >
            {actionError}
          </p>
        )}

        {detail.preview && (
          <DetailSection
            testId="connector-market-system-plugin-detail-preview"
            titleTestId="connector-market-system-plugin-detail-preview-title"
            title={t('connectorMarket.systemPlugin.preview')}
          >
            <button
              type="button"
              className="group block w-full cursor-zoom-in rounded-xl border border-border p-2 transition-colors hover:border-accent"
              onClick={() => setPreviewOpen(true)}
              aria-label={t('connectorMarket.systemPlugin.previewHint')}
              title={t('connectorMarket.systemPlugin.previewHint')}
              data-testid="connector-market-system-plugin-detail-preview-open"
            >
              <img
                src={detail.preview}
                alt={title}
                className="mx-auto block max-h-[320px] max-w-full rounded-lg object-contain transition-transform duration-200 group-hover:scale-[1.01]"
                data-testid="connector-market-system-plugin-detail-preview-image"
              />
            </button>
          </DetailSection>
        )}

        <DetailSection
          testId="connector-market-system-plugin-detail-ability"
          titleTestId="connector-market-system-plugin-detail-ability-title"
          title={t('connectorMarket.systemPlugin.ability')}
        >
          <p>{description || '—'}</p>
        </DetailSection>

        {updatedAt && (
          <DetailSection
            testId="connector-market-system-plugin-detail-update-time"
            titleTestId="connector-market-system-plugin-detail-update-time-title"
            title={t('connectorMarket.detail.updateTime')}
          >
            <p>{updatedAt}</p>
          </DetailSection>
        )}

        {readme && (
          <DetailSection
            testId="connector-market-system-plugin-detail-mechanism"
            titleTestId="connector-market-system-plugin-detail-mechanism-title"
            title={t('connectorMarket.systemPlugin.howItWorks')}
          >
            <div className="overflow-hidden rounded-xl border border-border bg-card">
              <div className="relative">
                <div ref={readmeRef} className="max-h-[480px] overflow-hidden p-4">
                  <MarkdownRenderer
                    content={readme}
                    className="chat-text chat-markdown"
                    testId="connector-market-system-plugin-detail-readme"
                  />
                </div>
                {readmeClipped && (
                  <div
                    className="pointer-events-none absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-card to-transparent"
                    aria-hidden="true"
                  />
                )}
              </div>
              {readmeClipped && (
                <div className="flex justify-center border-t border-border px-4 py-2">
                  <button
                    type="button"
                    className="rounded-lg px-3 py-1 text-[13px] text-text-muted hover:bg-hover hover:text-text"
                    onClick={() => setReadmeOpen(true)}
                  >
                    {t('connectorMarket.systemPlugin.expandReadme')}
                  </button>
                </div>
              )}
            </div>
          </DetailSection>
        )}

        {isBundle && (
          <DetailSection
            testId="connector-market-system-plugin-detail-system-plugins"
            titleTestId="connector-market-system-plugin-detail-system-plugins-title"
            title={t('connectorMarket.systemPlugin.systemPlugins')}
          >
            {!detail.installed && (
              <p
                className="mb-3 text-[13px] text-text-muted"
                data-testid="connector-market-system-plugin-detail-system-plugins-hint"
              >
                {t('connectorMarket.systemPlugin.systemPluginsHint')}
              </p>
            )}
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {(detail.systemPlugins ?? []).map((member) => {
                const memberName = localizedText(member.displayName, i18n.language) || member.packageId;
                const clickable = detail.installed && Boolean(member.installedVersion);
                const memberStatusLabel =
                  member.status === 'standby'
                    ? t('connectorMarket.systemPlugin.memberStatusStandby')
                    : member.status === 'disabled'
                      ? t('connectorMarket.systemPlugin.memberStatusDisabled')
                      : member.status === 'pending'
                        ? t('connectorMarket.systemPlugin.memberStatusPending')
                        : member.status === 'failed'
                          ? t('connectorMarket.systemPlugin.memberStatusFailed')
                          : '';
                return (
                  <PageCard
                    key={member.packageId}
                    avatar={<IconAvatar icon={<Zap size={21} />} />}
                    title={memberName}
                    description={localizedText(member.displayDescription, i18n.language) || '—'}
                    label={[
                      member.version ? `v${member.version}` : '',
                      member.domain ? t('connectorMarket.systemPlugin.memberDomain', { domain: member.domain }) : '',
                      memberStatusLabel,
                    ].filter(Boolean)}
                    interactive={clickable}
                    disabled={!clickable}
                    onClick={clickable ? () => openMember(member) : undefined}
                    testId="connector-market-system-plugin-detail-system-plugin"
                  />
                );
              })}
            </div>
          </DetailSection>
        )}

        {detail.events.length > 0 && (
          <DetailSection
            testId="connector-market-system-plugin-detail-events"
            titleTestId="connector-market-system-plugin-detail-events-title"
            title={t('connectorMarket.systemPlugin.events')}
          >
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {detail.events.map((event, index) => (
                <PageCard
                  key={`${event.name}-${index}`}
                  avatar={<IconAvatar icon={<Zap size={21} />} />}
                  title={event.name}
                  description={localizedText(event.description, i18n.language) || '—'}
                  testId="connector-market-system-plugin-detail-event"
                />
              ))}
            </div>
          </DetailSection>
        )}

        <div data-testid="connector-market-system-plugin-detail-tabs-section" className="flex flex-col min-h-0">
          <PageToolbar style={{ marginTop: 0, flexShrink: 0 }}>
            <Tabs
              role="tablist"
              ariaLabel={t('connectorMarket.systemPlugin.tabsLabel')}
              wrapperTestId="connector-market-system-plugin-detail-tabs"
              itemTestId="connector-market-system-plugin-detail-tab"
              className="page-tabs"
              value={tab}
              onChange={setTab}
              items={[
                { value: 'content', label: t('connectorMarket.systemPlugin.contentTab') },
                { value: 'files', label: t('connectorMarket.systemPlugin.filesTab') },
              ]}
            />
          </PageToolbar>
          {tab === 'content' ? (
            <MarkdownPane
              testId="connector-market-system-plugin-detail-content"
              content={details || null}
              emptyText={t('connectorMarket.systemPlugin.noDetails')}
            />
          ) : (
            <DefinitionFilePreview
              files={files}
              filesStatus={filesStatus}
              filesError={filesError}
              selectedFilePath={selectedPath}
              fileContent={fileContent}
              fileStatus={fileStatus}
              fileError={fileError}
              onRetryFiles={() => { void requestFiles(); }}
              onSelectFile={(path) => { void selectFile(path); }}
            />
          )}
        </div>
      </div>

      {confirmUninstall && (!multiVersion && uninstallTarget ? (
        <ConfirmDialog
          title={t('connectorMarket.systemPlugin.uninstall')}
          message={t('connectorMarket.systemPlugin.uninstallSingleConfirm', {
            name: title,
            version: uninstallTarget,
          })}
          confirmLabel={t('connectorMarket.systemPlugin.uninstall')}
          onCancel={() => setConfirmUninstall(false)}
          onConfirm={() => { void handleUninstall(uninstallTarget); }}
        />
      ) : (
        <ConfirmDialog
          title={t('connectorMarket.systemPlugin.uninstall')}
          message={t('connectorMarket.systemPlugin.uninstallConfirm', {
            name: title,
            version: uninstallTarget,
          })}
          confirmLabel={t('connectorMarket.systemPlugin.uninstallAll')}
          secondaryLabel={t('connectorMarket.systemPlugin.uninstallVersion', {
            version: uninstallTarget,
          })}
          onSecondary={() => requestVersionUninstall(uninstallTarget)}
          onCancel={() => setConfirmUninstall(false)}
          onConfirm={() => { void handleUninstall(); }}
        />
      ))}

      {uninstallFallback && (
        <Dialog
          open
          titleId={UNINSTALL_FALLBACK_TITLE_ID}
          className="system-plugin-uninstall-fallback-dialog"
          onCancel={() => setUninstallFallback(null)}
          onBackdropClick={() => setUninstallFallback(null)}
        >
          <div className="system-plugin-dialog-body flex flex-col">
            <div className="flex flex-none items-center justify-between gap-4 border-b border-border px-5 py-3">
              <h2 id={UNINSTALL_FALLBACK_TITLE_ID} className="text-base font-semibold text-text">
                {t('connectorMarket.systemPlugin.uninstallFallbackTitle')}
              </h2>
              <CloseButton
                onClick={() => setUninstallFallback(null)}
                ariaLabel={t('common.close')}
                title={t('common.close')}
                testId="connector-market-system-plugin-uninstall-fallback-close"
              />
            </div>
            <div className="px-5 py-4">
              <p className="text-[13px] leading-5 text-text-muted">
                {t('connectorMarket.systemPlugin.uninstallFallbackMessage', {
                  version: uninstallFallback,
                })}
              </p>
              <div className="mt-3 flex items-center gap-3">
                <span className="text-[13px] text-text-muted">
                  {t('connectorMarket.systemPlugin.uninstallFallbackSelect')}
                </span>
                <Select
                  value={fallbackVersion}
                  options={fallbackVersions.map((version) => ({ value: version, label: version }))}
                  onChange={setFallbackVersion}
                  aria-label={t('connectorMarket.systemPlugin.uninstallFallbackSelect')}
                  className="h-8 min-w-[120px] text-[13px]"
                  data-testid="connector-market-system-plugin-uninstall-fallback-select"
                />
              </div>
            </div>
            <div className="flex items-center justify-end gap-2 px-5 py-3">
              <button
                type="button"
                onClick={() => setUninstallFallback(null)}
                className="flex h-8 items-center justify-center rounded-lg border border-border px-3 text-[13px] text-text hover:border-border-hover"
                data-testid="connector-market-system-plugin-uninstall-fallback-cancel"
              >
                {t('connectorMarket.common.cancel')}
              </button>
              <button
                type="button"
                onClick={() => {
                  const target = uninstallFallback;
                  setUninstallFallback(null);
                  void handleUninstall(target);
                }}
                className="flex h-8 items-center justify-center rounded-lg border border-border px-3 text-[13px] text-danger hover:border-danger/60"
                data-testid="connector-market-system-plugin-uninstall-fallback-only"
              >
                {t('connectorMarket.systemPlugin.uninstallFallbackNone')}
              </button>
              <button
                type="button"
                onClick={() => {
                  const target = uninstallFallback;
                  const next = fallbackVersion;
                  setUninstallFallback(null);
                  void handleUninstall(target, next);
                }}
                className="flex h-8 items-center justify-center rounded-lg bg-danger px-3 text-[13px] text-text-inverse hover:opacity-90"
                data-testid="connector-market-system-plugin-uninstall-fallback-enable"
              >
                {t('connectorMarket.systemPlugin.uninstallFallbackEnable', {
                  version: fallbackVersion,
                })}
              </button>
            </div>
          </div>
        </Dialog>
      )}

      {pendingInstallVersion && (
        <ConfirmDialog
          title={t('connectorMarket.systemPlugin.multiEnableTitle')}
          message={t('connectorMarket.systemPlugin.multiEnableMessage')}
          confirmLabel={t('connectorMarket.systemPlugin.multiEnableConfirm')}
          onCancel={() => setPendingInstallVersion(null)}
          onConfirm={() => {
            const version = pendingInstallVersion;
            setPendingInstallVersion(null);
            void handleInstall(version);
          }}
        />
      )}

      {pendingVersion && (
        <ConfirmDialog
          title={t('connectorMarket.systemPlugin.switchVersion')}
          message={t('connectorMarket.systemPlugin.switchVersionConfirm', {
            name: title,
            installed: installedVersion,
            target: pendingVersion,
          })}
          confirmLabel={t('connectorMarket.systemPlugin.switchVersion')}
          onCancel={() => setPendingVersion(null)}
          onConfirm={() => { void handleSwitchVersion(); }}
        />
      )}

      {previewOpen && detail.preview && (
        <Dialog
          open
          titleId={PREVIEW_DIALOG_TITLE_ID}
          className="system-plugin-preview-dialog"
          onCancel={() => setPreviewOpen(false)}
          onBackdropClick={() => setPreviewOpen(false)}
        >
          <div className="system-plugin-dialog-body flex flex-col">
            <div className="flex flex-none items-center justify-between gap-4 border-b border-border px-5 py-3">
              <h2 id={PREVIEW_DIALOG_TITLE_ID} className="text-base font-semibold text-text">
                {title}
              </h2>
              <CloseButton
                onClick={() => setPreviewOpen(false)}
                ariaLabel={t('common.close')}
                title={t('common.close')}
                testId="connector-market-system-plugin-preview-close"
              />
            </div>
            <div className="min-h-0 flex-1 overflow-auto p-4">
              <img
                src={detail.preview}
                alt={title}
                className="mx-auto block max-h-[70vh] max-w-full rounded-lg object-contain"
                data-testid="connector-market-system-plugin-detail-preview-large"
              />
            </div>
          </div>
        </Dialog>
      )}

      {readmeOpen && readme && (
        <Dialog
          open
          titleId={README_DIALOG_TITLE_ID}
          className="system-plugin-readme-dialog"
          onCancel={() => setReadmeOpen(false)}
          onBackdropClick={() => setReadmeOpen(false)}
        >
          <div className="system-plugin-dialog-body flex flex-col">
            <div className="flex flex-none items-center justify-between gap-4 border-b border-border px-5 py-3">
              <h2 id={README_DIALOG_TITLE_ID} className="text-base font-semibold text-text">
                {t('connectorMarket.systemPlugin.howItWorks')}
              </h2>
              <CloseButton
                onClick={() => setReadmeOpen(false)}
                ariaLabel={t('common.close')}
                title={t('common.close')}
                testId="connector-market-system-plugin-readme-close"
              />
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
              <MarkdownRenderer
                content={readme}
                className="chat-text chat-markdown"
                testId="connector-market-system-plugin-detail-readme-full"
              />
            </div>
          </div>
        </Dialog>
      )}
      {memberTarget && (
        <Dialog
          open
          titleId={MEMBER_DIALOG_TITLE_ID}
          className="system-plugin-readme-dialog"
          onCancel={() => setMemberTarget(null)}
          onBackdropClick={() => setMemberTarget(null)}
        >
          <div className="system-plugin-dialog-body flex flex-col" data-testid="connector-market-system-plugin-member-dialog">
            <div className="flex flex-none items-start justify-between gap-4 border-b border-border px-5 py-3">
              <div className="min-w-0">
                <h2 id={MEMBER_DIALOG_TITLE_ID} className="truncate text-base font-semibold text-text">
                  {localizedText(memberTarget.displayName, i18n.language) || memberTarget.packageId}
                </h2>
                <p className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[12px] text-text-muted">
                  {memberTarget.version && <span>v{memberTarget.version}</span>}
                  {memberTarget.domain && (
                    <span data-testid="connector-market-system-plugin-member-dialog-domain">
                      {t('connectorMarket.systemPlugin.memberDomain', { domain: memberTarget.domain })}
                    </span>
                  )}
                  <span data-testid="connector-market-system-plugin-member-dialog-status">
                    {t(
                      memberTarget.status === 'failed'
                        ? 'connectorMarket.systemPlugin.overall.failed'
                        : memberTarget.status === 'pending' || (memberTarget.enabled && !memberTarget.active)
                          ? 'connectorMarket.systemPlugin.overall.partial'
                          : memberTarget.enabled
                            ? 'connectorMarket.systemPlugin.statusActive'
                            : 'connectorMarket.systemPlugin.statusDisabled',
                    )}
                  </span>
                </p>
              </div>
              <CloseButton
                onClick={() => setMemberTarget(null)}
                ariaLabel={t('common.close')}
                title={t('common.close')}
                testId="connector-market-system-plugin-member-dialog-close"
              />
            </div>
            <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
              {memberDetail?.preview && (
                <img
                  src={memberDetail.preview}
                  alt={localizedText(memberTarget.displayName, i18n.language) || memberTarget.packageId}
                  className="mx-auto block max-h-[240px] max-w-full rounded-lg object-contain"
                  data-testid="connector-market-system-plugin-member-dialog-preview"
                />
              )}
              <p
                className="text-[14px] text-text"
                data-testid="connector-market-system-plugin-member-dialog-description"
              >
                {localizedText(memberTarget.displayDescription, i18n.language) || '—'}
              </p>
              {memberDetail?.readme && localizedText(memberDetail.readme, i18n.language) && (
                <div>
                  <h3 className="mb-2 text-[14px] font-semibold text-text">
                    {t('connectorMarket.systemPlugin.howItWorks')}
                  </h3>
                  <MarkdownRenderer
                    content={localizedText(memberDetail.readme, i18n.language)}
                    className="chat-text chat-markdown"
                    testId="connector-market-system-plugin-member-dialog-readme"
                  />
                </div>
              )}
              {memberDetail && memberDetail.events.length > 0 && (
                <div>
                  <h3 className="mb-2 text-[14px] font-semibold text-text">
                    {t('connectorMarket.systemPlugin.events')}
                  </h3>
                  <ul className="space-y-2">
                    {memberDetail.events.map((event, index) => (
                      <li
                        key={`${event.name}-${index}`}
                        className="rounded-lg border border-border px-3 py-2"
                        data-testid="connector-market-system-plugin-member-dialog-event"
                      >
                        <p className="text-[13px] font-medium text-text">{event.name}</p>
                        <p className="text-[12px] text-text-muted">
                          {localizedText(event.description, i18n.language) || '—'}
                        </p>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {!memberDetail && (
                <p className="text-[13px] text-text-muted">{t('common.loading')}</p>
              )}
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}
