import { useEffect, useRef, useState } from 'react';
import { AppWindow, FileText, Loader2, HelpCircle, CircleCheck, Clock3, CircleAlert, RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { instructionErrorKey } from '../../features/appInstructionErrors';
import { FormDrawer, Input, Textarea } from '../ui';
import {
  beginHubOAuth,
  clearHubOAuthSession,
  getStoredOAuthProvider,
  getStoredOAuthUser,
  waitForHubOAuth,
  type OAuthProvider,
} from '../../utils/gitcodeOAuth';
import { PUBLISH_RESTORE_KEY, useAssetPublish } from '../../hooks/useAssetPublish';
import { useAssetPublishMode } from '../../hooks/useAssetPublishMode';
import { agentContextKey, useEnterpriseContext } from '../../services/enterpriseContext';
import { useChatStore } from '../../stores/chatStore';
import { useAdaptiveTooltip } from '../../hooks/useAdaptiveTooltip';
import { canRetrySkillPack, localRecordState, validateMetadata, publishTimestamp } from '../../features/assetPublishState';
import { publishIssueKey } from '../../features/assetPublishErrors';
import type { AssetPublishOpenRequest, AssetReference, PublishError, PublishMetadata } from '../../types/assetPublish';
import gitcodeIcon from '../../assets/settings/channels/gitcode.png';
import githubIcon from '../../assets/settings/channels/GitHub.svg';
import './style.css';

/** 字段提示问号：useAdaptiveTooltip 弹出说明（hook 不能在 map 内调用，抽为子组件） */
function FieldHint({
  text,
  field,
  testId = 'asset-publish-field-hint',
}: {
  text: string;
  field: string;
  testId?: string;
}) {
  const { tooltip, handlers } = useAdaptiveTooltip({ placement: 'top' });
  return (
    <>
      <span
        className="asset-publish-hint"
        tabIndex={0}
        aria-label={text}
        data-tooltip={text}
        {...handlers}
        onClick={(event) => {
          if (!event.currentTarget.closest('summary')) return;
          event.preventDefault();
          event.stopPropagation();
        }}
        onKeyDown={(event) => {
          if (event.currentTarget.closest('summary')) event.stopPropagation();
        }}
        data-testid={testId}
        data-variant={field}
      >
        <HelpCircle size={14} aria-hidden="true" />
      </span>
      {tooltip}
    </>
  );
}

const messages = {
  zh: {
    title: '发布资源',
    destination: '发布到',
    accountScope: '记录按当前登录隔离；重新登录后，可见记录可能改变。',
    close: '关闭',
    cancel: '取消',
    asset_name: '发布名称',
    display_name: '展示名称',
    version: '版本',
    description: '简介',
    tags: '标签',
    tagsPlaceholder: '输入多个标签时使用逗号分隔',
    version_desc: '版本说明',
    visibility: '可见范围',
    public: '公开',
    private: '私有',
    target: '更新目标 Hub ID（首次发布留空）',
    ownership: '只有你有更新权限的资源才能作为目标；安装来源不代表所有权。',
    force: '覆盖已有版本（明确确认后开启）',
    prepare: '检查发布内容',
    commit: '确认发布',
    retry: '找回此次提交',
    retryPack: '重试此操作',
    busy: '处理中…',
    login: '登录后检查并发布',
    check: '发布内容检查',
    files: '文件',
    excluded: '排除项',
    normalizations: '发布副本调整',
    dependencies: '依赖',
    packMembers: '成员发布计划',
    packConsent: '确认后将公开发布以下本地成员，待所有成员审核通过后再发布 SkillPack。',
    packReuse: '复用已发布版本',
    packPublish: '先发布成员',
    packBlocked: '需要处理',
    packStagePublishingMembers: '正在发布成员',
    packStageWaitingMembers: '等待成员审核',
    packStagePublishingPack: '正在发布 SkillPack',
    packStageWaitingPack: '等待 SkillPack 审核',
    packStageCompleted: 'SkillPack 已发布',
    packStageBlocked: '发布已停止，请处理原因',
    packStageReconcile: '上次上传结果未确认，请核实后重试此操作',
    packApproved: '审核通过',
    packReviewPending: '等待审核',
    packUnavailable: 'SkillPack 发布尚未启用，或当前市场未配置兼容客户端发布范围。',
    packChanged: 'Pack 或成员内容已变化，请重新检查并确认新的发布内容。',
    packMemberInvalid: '成员类型、来源或版本不符合要求，请查看成员计划。',
    packMemberUnavailable: '成员版本当前不可公开下载，请检查审核/上架状态后重新检查。',
    packConflict: 'Hub 已存在同名资产，或发布目标与本地记录不一致。请核对名称和版本。',
    packRejected: '成员或 SkillPack 未通过 Hub 审核。已发布的独立成员会保留。',
    packCheckFailed: '暂时无法核对 Hub 状态。任务已保存，恢复连接后请重试此操作。',
    packPublishedNote: '已核对各成员及 Pack 的公开版本；当前 Hub 分别审核每个 Skill。',
    warnings: '提示',
    errors: '需要修正',
    technical: '技术详情',
    records: '发布记录',
    refresh: '刷新本地已知结果',
    queued: '已排队',
    uploading: '上传中',
    failed: '发布失败',
    submitted: '已提交',
    unconfirmed: '提交结果未确认',
    observed: '这里只显示本地可确定的提交状态；远端发布状态请以 Hub 为准。',
    invalidParameters: '发布请求参数无效，请重新打开发布面板。若问题仍存在，请联系管理员。',
    requestFailed: '请求未完成，请重试或重新登录。',
    undefinedPlaceholder: '连接器配置包含未声明的参数。请检查凭证占位符：宿主 OAuth 仅自动提供 OAUTH_ACCESS_TOKEN，其他参数需声明凭证字段。此问题与 Hub 登录无关。',
    invalidAgentMcp: 'Hub 拒绝了连接器包校验（invalid_agent_mcp）。请检查清单及凭证声明；OAuth 认证头应由宿主提供，而非作为手填 Token 字段发布。请更新宿主后重新检查发布内容，不要反复重新登录。',
    invalidPackage: '发布内容不合法，请检查清单文件或版本号后重试。',
    appInvalidEntry: '无法将应用的 HTML 入口打包为 index.html，请检查应用入口文件。',
    appVersionMismatch: '发布版本必须与入口 HTML 中声明的 application-version 一致。',
    appEntryHeadTooLarge: '对齐版本后，入口 HTML 的 head 超过 64 KiB。请缩短 head（例如将内联脚本移到单独文件）后重试。',
    appConvertRequired: '请先将市场应用转为本地应用，再从该卡片发布。',
    fileTooLarge: '上传大小超出 Hub 限制，请缩小包体后重试。',
    packageLimitExceeded: '待发布文件的体积、数量或目录层级超出限制。',
    publishUnavailable: '发布服务暂时不可用，请稍后重试。',
    uploadOutcomeUnknown: '提交结果未确认。请到 Hub 的“我的上传”确认该版本是否存在，再决定是否重新提交。',
    invalidPluginStructure: '资源包结构不符合 Hub 要求，请检查清单文件和目录结构。',
    pluginNotFound: 'Hub 中找不到要更新的资源，请检查“更新目标 Hub ID”后重试。',
    sessionExchangeFailed: 'Hub 登录结果兑换失败，请重新授权；若仍失败请联系 Hub 管理员。',
    authRequired: '登录状态已失效，请重新登录。',
    resourceNotFound: '找不到本地资源，请确认资源仍然存在。',
    versionConflict: '该版本已提交过，请修改版本；确认需要覆盖时可在高级设置中开启覆盖。',
    appVersionConflict: '应用的登记版本已提交过。发布新版本前请先更新应用版本并重新登记；如需覆盖已有版本，请在高级设置中开启覆盖。',
    hubRequestFailed:
      'Hub 未接受本次发布请求，可能是版本已存在或发布信息不符合 Hub 要求。请检查版本和发布信息后重试；如仍失败，请联系 Hub 管理员。',
    statusFailed: '任务查询暂时失败；后台任务仍可能运行，可刷新恢复。',
    commitUncertain: '提交响应未收到。请找回此次提交或刷新记录，不要创建新提交。',
    commitRejected: '后台拒绝了此次提交。请返回修改并重新检查。',
    expired: '检查结果已过期，请重新检查。',
    invalid: '请检查发布名称、展示名称或版本（1.0.0 / 七位小写提交号）。',
    edit: '返回修改',
    identity: '远端更新权限由 Hub 最终校验。',
    versionHint: '例如 1.0.0 或 abcdef0',
    appVersionHint: '例如 1.2 或 1.2.3-beta.1',
    appVersionLocked: '应用版本取自本地登记；修改版本请先在应用市场重新登记应用。',
    loginAgain: '重新登录',
    unavailable: '此资源暂时无法发布，请查看检查原因。',
    empty: '无',
    draftExpiry: '检查结果有效期',
    localSource: '本地资源',
    basicInfo: '基本信息',
    publishSettings: '发布设置',
    advancedSettings: '高级设置',
    advancedHint: '更新已有资源或覆盖版本时使用',
    publicDescription: '审核通过后可在 Hub 中公开展示。',
    privateDescription: '仅对当前发布账号可见。',
    switchAccount: '切换账号',
    signOut: '退出授权',
    signOutConfirm: '退出后需要重新登录才能继续发布，已填写的内容会保留。是否继续？',
    loginWith: '使用',
    signedIn: '已登录',
    forceWarning: '将尝试覆盖 Hub 中的同版本内容，请确认你有更新权限。',
    history: '本地发布记录',
    historyHelp: '显示当前账号在本机发起的发布任务，用于查看提交结果或找回超时任务，不代表 Hub 最新审核状态。',
    historyEmpty: '暂无本地发布记录',
    assetId: 'Hub 资产 ID',
    resultVersion: '版本',
    resultTime: '更新时间',
    invalidAssetName: '仅支持小写字母、数字、下划线和连字符，最长 64 个字符。',
    invalidAssetNameSystemPlugin: '请以小写字母开头，仅使用小写字母、数字、点和连字符，最长 64 个字符。',
    invalidVersion: '请输入 1.0.0 格式版本号或七位小写提交号。',
    invalidAppName: '以小写字母开头，仅用小写字母、数字和连字符，最多 64 字符，避开系统保留名称。',
    invalidAppVersion: '本地登记的应用版本不合法，请先在应用市场重新登记应用后再发布。',
    invalidDisplayName: '请输入展示名称，最长 128 个字符。',
    assetNameHelp: '发布名称是 Hub 中资源包的技术标识，只支持小写字母、数字、下划线和连字符，最长 64 个字符。',
    assetNameHelpSystemPlugin: '系统插件名称以小写字母开头，可包含小写字母、数字、点与连字符，最长 64 个字符。',
    displayNameHelp: '展示名称用于 Hub 广场卡片和详情页展示，可以使用中文，最长 128 个字符。',
    descriptionHelp: '简介发布后显示在 Hub 广场卡片和详情页中，用于说明资源的主要能力。',
    tagsHelp: '标签用于 Hub 的分类、搜索和资源识别，多个标签使用逗号分隔。',
  },
  en: {
    title: 'Publish resource',
    destination: 'Publish to',
    accountScope: 'Records are scoped to this sign-in and may change after signing in again.',
    close: 'Close',
    cancel: 'Cancel',
    asset_name: 'Package name',
    display_name: 'Display name',
    version: 'Version',
    description: 'Description',
    tags: 'Tags',
    tagsPlaceholder: 'Separate multiple tags with commas',
    version_desc: 'Release notes',
    visibility: 'Visibility',
    public: 'Public',
    private: 'Private',
    target: 'Target Hub ID (leave empty for a new resource)',
    ownership: 'Only target a resource you can update. An installation source does not establish ownership.',
    force: 'Overwrite an existing version (explicit opt-in)',
    prepare: 'Check package',
    commit: 'Confirm publish',
    retry: 'Recover this submission',
    retryPack: 'Retry this operation',
    busy: 'Working…',
    login: 'Sign in to check and publish',
    check: 'Package review',
    files: 'Files',
    excluded: 'Excluded',
    normalizations: 'Snapshot adjustments',
    dependencies: 'Dependencies',
    packMembers: 'Member publishing plan',
    packConsent: 'Confirm to publish the listed local members publicly. The SkillPack is submitted after every member passes review.',
    packReuse: 'Reuse published version',
    packPublish: 'Publish member first',
    packBlocked: 'Action required',
    packStagePublishingMembers: 'Publishing members',
    packStageWaitingMembers: 'Waiting for member reviews',
    packStagePublishingPack: 'Publishing SkillPack',
    packStageWaitingPack: 'Waiting for SkillPack review',
    packStageCompleted: 'SkillPack published',
    packStageBlocked: 'Publication stopped; resolve the reported issue',
    packStageReconcile: 'Previous upload is unconfirmed. Verify it, then retry this operation.',
    packApproved: 'Approved',
    packReviewPending: 'Awaiting review',
    packUnavailable: 'SkillPack publishing is disabled or this market has no compatible-client audience configured.',
    packChanged: 'The Pack or a member changed. Check and confirm the new publishing content.',
    packMemberInvalid: 'A member type, origin or version is incompatible. Check the member plan.',
    packMemberUnavailable:
      'This member version is not publicly downloadable. Check its review and listing status, then check again.',
    packConflict: 'A Hub asset already uses this name, or the publication target differs from local records. Check the name and version.',
    packRejected: 'A member or SkillPack did not pass Hub review. Independently published members are retained.',
    packCheckFailed: 'Hub status could not be verified. Progress is saved. Restore the connection, then retry this operation.',
    packPublishedNote: 'Public member and Pack versions have been verified. The current Hub reviews each Skill separately.',
    warnings: 'Warnings',
    errors: 'Fix before publishing',
    technical: 'Technical details',
    records: 'Publishing records',
    refresh: 'Refresh known local result',
    queued: 'Queued',
    uploading: 'Uploading',
    failed: 'Publishing failed',
    submitted: 'Submitted',
    unconfirmed: 'Submission result unconfirmed',
    observed: 'Only locally confirmed submission states are shown here; check the Hub for remote publication status.',
    invalidParameters: 'Invalid publish request parameters. Reopen the publish panel. If the issue persists, contact your administrator.',
    requestFailed: 'The request did not complete. Retry or sign in again.',
    undefinedPlaceholder: 'The connector configuration contains an undeclared parameter. Host OAuth supplies only OAUTH_ACCESS_TOKEN; other parameters need credential schema fields. This is not a Hub sign-in error.',
    invalidAgentMcp: 'Hub rejected connector package validation (invalid_agent_mcp). Check the manifest and credentials declaration. The host must supply OAuth authorization headers, not publish them as manual token fields. Update the host and check the package again instead of repeatedly signing in.',
    invalidPackage: 'The package is not publishable. Check its manifest or version and retry.',
    appInvalidEntry: 'The app entry could not be packaged as index.html. Check the entry file.',
    appVersionMismatch: 'The version must match the application-version declared in the HTML entry.',
    appEntryHeadTooLarge:
      'After aligning the version, the HTML entry head exceeds 64 KiB. Shorten the head, for example by moving inline scripts to separate files, then try again.',
    appConvertRequired: 'Convert the marketplace app to a local app before publishing.',
    fileTooLarge: 'The upload exceeds the Hub size limit. Reduce the package size and try again.',
    packageLimitExceeded: 'The files exceed the package size, count, or directory depth limit.',
    publishUnavailable: 'The publishing service is unavailable right now. Retry later.',
    uploadOutcomeUnknown:
      'The submission result is unconfirmed. Check "My uploads" on the Hub before submitting again.',
    invalidPluginStructure: 'The package structure does not meet Hub requirements. Check its manifest and folders.',
    pluginNotFound: 'The Hub resource to update was not found. Check the target Hub ID and retry.',
    sessionExchangeFailed:
      'Hub could not exchange the sign-in result. Authorize again or contact the Hub administrator.',
    authRequired: 'Your sign-in has expired. Sign in again.',
    resourceNotFound: 'The local resource was not found. Confirm that it still exists.',
    versionConflict:
      'This version was already submitted. Change it, or explicitly enable overwrite in advanced settings.',
    appVersionConflict:
      'The registered app version was already submitted. Update the app version and re-register it before publishing a new version, or enable overwrite in advanced settings.',
    hubRequestFailed:
      'Hub did not accept this publishing request. The version may already exist, or the publishing information may not meet Hub requirements. Check the version and publishing information, then retry. If the problem continues, contact the Hub administrator.',
    statusFailed: 'Status is temporarily unavailable. The background task may still be running; refresh to recover.',
    commitUncertain:
      'No submission response was received. Recover this submission or refresh records before starting another.',
    commitRejected: 'The backend rejected this submission. Return to editing and check the package again.',
    expired: 'Package review expired. Check the package again.',
    invalid: 'Check the package name, display name and version (1.0.0 or seven lowercase hex characters).',
    edit: 'Back to editing',
    identity: 'Hub makes the final decision on update permissions.',
    versionHint: 'For example 1.0.0 or abcdef0',
    appVersionHint: 'For example 1.2 or 1.2.3-beta.1',
    appVersionLocked: 'The app version comes from its local registration; re-register the app to change it.',
    loginAgain: 'Sign in again',
    unavailable: 'This resource cannot be published yet. Review the reasons below.',
    empty: 'None',
    draftExpiry: 'Review expires',
    localSource: 'Local resource',
    basicInfo: 'Basic information',
    publishSettings: 'Publishing settings',
    advancedSettings: 'Advanced settings',
    advancedHint: 'For updating an existing resource or overwriting a version',
    publicDescription: 'Visible in Hub after moderation approval.',
    privateDescription: 'Visible only to the publishing account.',
    switchAccount: 'Switch account',
    signOut: 'Sign out',
    signOutConfirm: 'You will need to sign in again to publish. Your entered values are kept. Continue?',
    loginWith: 'Sign in with',
    signedIn: 'signed in',
    forceWarning: 'This will attempt to overwrite the same Hub version. Confirm that you have update permission.',
    history: 'Local publishing history',
    historyHelp:
      'Shows publishing tasks started by this account on this device, for checking results or recovering timed-out submissions. It does not represent the latest Hub moderation status.',
    historyEmpty: 'No local publishing records',
    assetId: 'Hub asset ID',
    resultVersion: 'Version',
    resultTime: 'Updated',
    invalidAssetName: 'Use lowercase letters, numbers, underscores, or hyphens; maximum 64 characters.',
    invalidAssetNameSystemPlugin:
      'Start with a lowercase letter and use only lowercase letters, numbers, dots, and hyphens; maximum 64 characters.',
    invalidVersion: 'Enter a version such as 1.0.0 or a seven-character lowercase revision.',
    invalidAppName: 'Start with a lowercase letter. Use up to 64 lowercase letters, digits, or hyphens. Avoid reserved names.',
    invalidAppVersion: 'The registered app version is invalid. Re-register the app in the app market before publishing.',
    invalidDisplayName: 'Enter a display name of at most 128 characters.',
    assetNameHelp:
      'The package identifier in Hub. Use lowercase letters, numbers, underscores, or hyphens; maximum 64 characters.',
    assetNameHelpSystemPlugin:
      'System plugin names start with a lowercase letter and may contain lowercase letters, numbers, dots, and hyphens; maximum 64 characters.',
    displayNameHelp: 'The user-facing name shown on Hub cards and detail pages; maximum 128 characters.',
    descriptionHelp: 'Shown on Hub cards and detail pages to explain the main capabilities of the resource.',
    tagsHelp: 'Used for Hub categories, search, and discovery. Separate multiple tags with commas.',
  },
};
type MessageKey = keyof typeof messages.en;
const isMessageKey = (key: string): key is MessageKey => Object.hasOwn(messages.en, key);
function hubHost(value?: string): string {
  if (!value) return '';
  try {
    return new URL(value).host;
  } catch {
    return value;
  }
}
const providerIcon = (provider: OAuthProvider) => (provider === 'github' ? githubIcon : gitcodeIcon);
function AssetPublishDrawer({
  reference,
  restored,
  onClose,
}: {
  reference: AssetPublishOpenRequest;
  restored?: PublishMetadata;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const text = (key: MessageKey) => messages[i18n.language.startsWith('zh') ? 'zh' : 'en'][key];
  const isApp = reference.kind === 'app';
  const publishReference: AssetReference = { kind: reference.kind, local_id: reference.local_id };
  const authMode = useAssetPublishMode();
  const enterprise = useEnterpriseContext();
  const workspace = enterprise ? agentContextKey(enterprise.selected) : undefined;
  const skillContext = enterprise && reference.kind === 'skill';
  const activeSession = useChatStore((s) => (skillContext ? s.activeSessionId : null));
  const [opened] = useState(() => ({ workspace, activeSession }));
  // Keep a draft on its original Agent and conversation, including during auth-mode resolution.
  const routeChanged = skillContext && authMode === 'keycloak' &&
    (enterprise.contextSwitching || opened.workspace !== workspace || opened.activeSession !== activeSession);
  useEffect(() => {
    if (routeChanged) onClose();
  }, [routeChanged, onClose]);
  const publishSessionId = authMode === 'keycloak' && activeSession?.startsWith('web_') && activeSession.length > 4
    ? activeSession : undefined;
  const state = useAssetPublish(
    publishReference, restored, routeChanged ? null : authMode ?? null, enterprise?.user.user_id,
    workspace, publishSessionId,
  );
  const canReview = authMode === 'keycloak' ? Boolean(enterprise?.user.user_id) : state.loggedIn;
  const instructionError = instructionErrorKey(state.error);
  const failureText = (key: string) =>
    key === 'swarmSkillExpertReference'
      ? t('assetPublish.errors.swarmSkillExpertReference')
      : text(isMessageKey(key) ? key : 'requestFailed');
  const authErrorText = (key: string) => {
    switch (key) {
      case 'authRequired':
        return authMode === 'keycloak' ? t('assetPublish.auth.signInRequired') : undefined;
      case 'publishCredentialRequired':
        return t('assetPublish.auth.signInRequired');
      case 'publishIdentityMismatch':
        return t('assetPublish.auth.identityMismatch');
      case 'publishForbidden':
        return t('assetPublish.auth.forbidden');
      case 'publishHubMisconfigured':
        return t('assetPublish.auth.hubMisconfigured');
      case 'publishAudienceMismatch':
        return t('assetPublish.auth.audienceMismatch');
      case 'publishModeUnsupported':
        return t('assetPublish.auth.modeUnsupported');
      case 'publishAuthUnavailable':
        return t('assetPublish.auth.unavailable');
      default:
        return undefined;
    }
  };
  const dateText = (value: string | number | undefined) => {
    const time = publishTimestamp(value);
    return Number.isFinite(time) ? new Date(time).toLocaleString(i18n.language) : '';
  };
  const issueText = (value: unknown) => {
    const issue = value as PublishError & { path?: string };
    const code = typeof value === 'string' ? value : issue?.code;
    if (isApp && typeof code === 'string' && code.toUpperCase() === 'VERSION_CONFLICT') {
      return text('appVersionConflict');
    }
    const zh = i18n.language.startsWith('zh');
    const known: Record<string, [string, string]> = {
      SOURCE_CHANGED: ['源文件已变化，请重新检查。', 'Source files changed. Check the package again.'],
      AUTH_REQUIRED: ['请先登录。', 'Sign in first.'],
      DRAFT_EXPIRED: ['检查结果已过期，请重新检查。', 'Package review expired. Check again.'],
      RESOURCE_NOT_FOUND: [
        '找不到本地资源，请检查是否已安装。',
        'Local resource was not found. Check its installation.',
      ],
      SECRET_DETECTED: [
        '包内检测到敏感信息，请移除后重新检查。',
        'Sensitive information was detected. Remove it and check again.',
      ],
      VERSION_CONFLICT: [
        '版本已存在，请修改版本或明确选择覆盖。',
        'This version exists. Change the version or explicitly enable overwrite.',
      ],
    };
    // Review lists (files, excluded, normalizations) carry plain strings: paths and notes.
    // Only map a string when it is one of the known codes; otherwise show it verbatim.
    if (typeof value === 'string') return known[value]?.[zh ? 0 : 1] ?? value;
    // Dependencies are descriptive objects ({kind, path, embedded, source}) with no error code.
    // Summarize them instead of falling through to the generic failure text.
    if (value && typeof value === 'object' && !issue?.code && !issue?.message) {
      const summary = Object.entries(value as Record<string, unknown>)
        .filter(([, item]) => item !== null && item !== undefined && item !== '')
        .map(([key, item]) => `${key}: ${typeof item === 'object' ? JSON.stringify(item) : String(item)}`);
      if (summary.length) return summary.join(', ');
    }
    const safeKey = publishIssueKey(code || value);
    const authError = authErrorText(safeKey);
    if (authError) return authError;
    if (code && known[code]) return known[code][zh ? 0 : 1] + (issue?.path ? ` (${issue.path})` : '');
    // Connector validation errors can contain credential details in the Hub message.
    if (safeKey === 'undefinedPlaceholder' || safeKey === 'invalidAgentMcp') return text(safeKey);
    // Resolve saved upload reasons in the current UI language, including after a language switch.
    for (const reason of [issue?.detail_key, code]) {
      if (!reason || !/^[a-zA-Z0-9_]+$/.test(reason)) continue;
      const key = `assetPublish.hubErrors.${reason}`;
      if (i18n.exists(key)) {
        const { field, limit, index, used } = issue.detail_params ?? {};
        return t(key, { field, limit, index, used });
      }
      if (reason === issue.detail_key) {
        const fallback = publishIssueKey(reason);
        if (fallback !== 'requestFailed') return failureText(fallback);
      }
    }
    // Custom OAuth Hubs may supply guidance without a translatable error code.
    const reported = typeof issue?.message === 'string' ? issue.message.trim() : '';
    if (reported && (safeKey !== 'hubRequestFailed' || zh === /[\u3400-\u9fff]/.test(reported))) return reported;
    return failureText(safeKey);
  };
  const panel = useRef<HTMLElement | null>(null);
  const [review, setReview] = useState(false);
  // Whether the user is looking at the result view. Only an explicit action opens it (picking a
  // history record, or a submission that starts), so opening the drawer still lands on the form.
  const [viewingResult, setViewingResult] = useState(false);
  // A submission in flight must stay visible, and must not shrink back to the form once the poll
  // settles, so take the result view as soon as one is locked.
  useEffect(() => {
    if (state.submissionLocked && state.record) setViewingResult(true);
  }, [state.submissionLocked, state.record]);
  // Leave the result view when the record goes away (a new package check, sign-out, ...), otherwise
  // the flag survives and the next record that arrives would cover the form unasked.
  useEffect(() => {
    if (!state.record) setViewingResult(false);
  }, [state.record]);
  const [switchingAccount, setSwitchingAccount] = useState(false);
  const [loginError, setLoginError] = useState('');
  const [loginBusy, setLoginBusy] = useState(false);
  const loginAbort = useRef<AbortController | null>(null);
  const loginWindow = useRef<Window | null>(null);
  const loginGeneration = useRef(0);
  useEffect(() => () => loginAbort.current?.abort(), []);
  const [avatarFailed, setAvatarFailed] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  useEffect(() => {
    if (state.targetAssetId || state.force) setAdvancedOpen(true);
  }, [state.targetAssetId, state.force]);
  useEffect(() => {
    if (state.submissionLocked || state.error === 'commitUncertain') setHistoryOpen(true);
  }, [state.submissionLocked, state.error]);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    panel.current?.focus();
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
      if (event.key !== 'Tab') return;
      const controls = panel.current?.querySelectorAll<HTMLElement>(
        'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), summary, [tabindex="0"]',
      );
      if (!controls?.length) return;
      const first = controls[0],
        last = controls[controls.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', keydown);
    return () => {
      document.removeEventListener('keydown', keydown);
      previous?.focus();
    };
  }, [onClose]);
  const login = async (provider: OAuthProvider) => {
    loginAbort.current?.abort();
    loginWindow.current?.close();
    const generation = ++loginGeneration.current;
    const desktopOpen = window.pywebview?.api?.open_external_url;
    const browserTab = desktopOpen || window.__JIUWEN_DESKTOP__ ? null : window.open('', '_blank');
    loginWindow.current = browserTab;
    const cancelled = () => {
      if (generation === loginGeneration.current) return false;
      browserTab?.close();
      return true;
    };
    try {
      setLoginError('');
      setLoginBusy(true);
      if (window.__JIUWEN_DESKTOP__ && !desktopOpen) throw new Error(t('assetPublish.errors.desktopNotReady'));
      if (!desktopOpen && !browserTab) throw new Error(t('assetPublish.errors.popupBlocked'));
      if (browserTab) browserTab.opener = null;
      const attempt = await beginHubOAuth(provider);
      if (cancelled()) return;
      if (desktopOpen) {
        const opened = await desktopOpen(attempt.authorize_url);
        if (cancelled()) return;
        if (!opened) throw new Error(t('assetPublish.errors.openBrowserFailed'));
      } else if (browserTab) browserTab.location.href = attempt.authorize_url;
      loginAbort.current?.abort();
      const controller = new AbortController();
      loginAbort.current = controller;
      await waitForHubOAuth(attempt, controller.signal, () => Boolean(browserTab?.closed));
      if (generation !== loginGeneration.current) return;
      setSwitchingAccount(false);
    } catch (failure) {
      browserTab?.close();
      if (failure instanceof DOMException && failure.name === 'AbortError') return;
      if (generation !== loginGeneration.current) return;
      setLoginError(failure instanceof Error ? failure.message : t('assetPublish.errors.oauthUnavailable'));
    } finally {
      if (generation === loginGeneration.current) {
        loginWindow.current = null;
        setLoginBusy(false);
      }
    }
  };
  const signOut = () => {
    if (!window.confirm(text('signOutConfirm'))) return;
    // Invalidate an authorization attempt that is still in flight, including the stage before
    // polling starts, otherwise it can resume and store a fresh token after signing out.
    loginGeneration.current++;
    loginAbort.current?.abort();
    loginWindow.current?.close();
    setLoginBusy(false);
    clearHubOAuthSession();
    setSwitchingAccount(false);
    setReview(false);
    setLoginError('');
    // The hook listens for this event to re-read the authorization scope.
    window.dispatchEvent(new CustomEvent('oauth-callback-complete'));
  };
  const isSystemPlugin = reference.kind === 'system_plugin';
  const invalidFields = new Set(validateMetadata(state.metadata, reference.kind));
  const invalid = invalidFields.size > 0;
  const fields = ['asset_name', 'version', 'display_name', 'description', 'tags', 'version_desc'] as const;
  const fieldHints: Partial<Record<(typeof fields)[number], MessageKey>> = {
    asset_name: isApp ? 'invalidAppName' : isSystemPlugin ? 'assetNameHelpSystemPlugin' : 'assetNameHelp',
    version: isApp ? 'appVersionLocked' : undefined,
    display_name: 'displayNameHelp',
    description: 'descriptionHelp',
    tags: 'tagsHelp',
  };
  const recordState = state.record ? localRecordState(state.record) : null;
  // The result view is shown when the user opened it, while a submission is in flight, or after a
  // submission this session started (`attempted` is reset by a definitive rejection, by
  // invalidate() (edit) and by prepare(), so a failed attempt cannot leave the card armed).
  const showResult =
    Boolean(state.record) && (viewingResult || state.submissionLocked || state.attempted);
  // Both "back to editing" buttons must leave the same way; when only one of them reset the state,
  // the card could pop back over the form on the next record update.
  const backToForm = () => {
    state.edit({});
    setViewingResult(false);
    setReview(false);
  };
  const ResultIcon =
    recordState === 'failed'
      ? CircleAlert
      : ['queued', 'uploading', 'unconfirmed'].includes(recordState || '')
        ? Clock3
        : CircleCheck;
  const zh = i18n.language.startsWith('zh');
  const provider = getStoredOAuthProvider();
  const oauthUser = getStoredOAuthUser();
  const providerName = provider === 'github' ? 'GitHub' : 'GitCode';
  const accountName = oauthUser?.name || oauthUser?.login || `${providerName} ${text('signedIn')}`;
  const assetType = {
    skill: 'Skill',
    skillpack: 'SkillPack',
    agent_template: zh ? '专家' : 'Expert',
    agent_group: zh ? '专家团' : 'Expert group',
    plugin: zh ? '插件' : 'Plugin',
    mcp: zh ? '连接器' : 'Connector',
    system_plugin: zh ? '系统插件' : 'System plugin',
    app: zh ? '应用' : 'App',
  }[reference.kind];
  const resourceName = state.metadata.display_name || (isApp ? assetType : reference.local_id);
  const appVersion = showResult
    ? state.record?.result?.version || state.record?.version || state.metadata.version
    : state.metadata.version;
  const appDescription = isApp ? state.metadata.description.trim() : '';
  const packStageLabels: Record<string, MessageKey> = {
    publishing_members: 'packStagePublishingMembers',
    waiting_member_review: 'packStageWaitingMembers',
    publishing_pack: 'packStagePublishingPack',
    waiting_pack_review: 'packStageWaitingPack',
    completed: 'packStageCompleted',
    blocked: 'packStageBlocked',
    reconcile_upload: 'packStageReconcile',
    reauth_required: 'authRequired',
  };
  const packMembers = state.record?.members || state.draft?.members;
  const renderPackMembers = () => packMembers && (
    <section className="asset-publish-pack-members" data-testid="asset-publish-pack-members">
      <h4 data-testid="asset-publish-pack-members-title">{text('packMembers')}</h4>
      {!state.record && <p data-testid="asset-publish-pack-consent">{text('packConsent')}</p>}
      <ul data-testid="asset-publish-pack-member-list">
        {packMembers.map((member) => (
          <li key={member.name} data-testid="asset-publish-pack-member" data-variant={member.name}>
            <strong>{member.name}</strong> · {member.version || text('empty')} · {text('public')}
            <p data-testid="asset-publish-pack-member-action" data-variant={member.action}>
              {text(member.action === 'reuse' ? 'packReuse' : member.action === 'publish' ? 'packPublish' : 'packBlocked')}
              {member.review && ` · ${text(member.review === 'approved' ? 'packApproved' : 'packReviewPending')}`}
            </p>
            {member.error && <p className="text-danger">{issueText(member.error)}</p>}
          </li>
        ))}
      </ul>
    </section>
  );
  const invalidText: Partial<Record<(typeof fields)[number], MessageKey>> = {
    asset_name: isApp ? 'invalidAppName' : isSystemPlugin ? 'invalidAssetNameSystemPlugin' : 'invalidAssetName',
    version: isApp ? 'invalidAppVersion' : 'invalidVersion',
    display_name: 'invalidDisplayName',
  };
  const renderField = (field: (typeof fields)[number], className = '') => (
    <label
      key={field}
      className={`asset-publish-field ${className}`.trim()}
      data-testid="asset-publish-field"
      data-variant={field}
    >
      <span>
        {text(field)}
        {['asset_name', 'display_name', 'version'].includes(field) && (
          <span className="asset-publish-required" aria-hidden="true">
            {' '}
            *
          </span>
        )}
        {fieldHints[field] && <FieldHint text={text(fieldHints[field])} field={field} />}
      </span>
      {field === 'description' || field === 'version_desc' ? (
        <Textarea
          data-testid={`asset-publish-${field.replaceAll('_', '-')}`}
          value={state.metadata[field]}
          onChange={(value) => state.edit({ [field]: value })}
          rows={3}
        />
      ) : (
        <Input
          data-testid={`asset-publish-${field.replaceAll('_', '-')}`}
          value={field === 'tags' ? state.metadata.tags.join(', ') : state.metadata[field]}
          onChange={(value) =>
            state.edit({
              [field]: field === 'tags' ? value.split(',').map((item) => item.trim()) : value,
            })
          }
          readOnly={isApp && field === 'version'}
          required={['asset_name', 'display_name', 'version'].includes(field)}
          placeholder={
            field === 'version'
              ? text(isApp ? 'appVersionHint' : 'versionHint')
              : field === 'tags' ? text('tagsPlaceholder') : undefined
          }
          invalid={invalidFields.has(field)}
        />
      )}
      {invalidFields.has(field) && invalidText[field] && (
        <span className="asset-publish-field-error" data-testid="asset-publish-field-error">
          {text(invalidText[field])}
        </span>
      )}
    </label>
  );
  return (
    <FormDrawer
      title={text('title')}
      onClose={onClose}
      testId="asset-publish-drawer"
      className="asset-publish-drawer"
      panelRef={panel}
      closeTestId="asset-publish-close"
      footer={
        <>
          {!review && !showResult && state.description && invalid && (
            <p className="asset-publish-footer-validation" data-testid="asset-publish-validation">
              {text('invalid')}
            </p>
          )}
          {!review && !showResult && (
            <>
              <button type="button" onClick={onClose} data-testid="asset-publish-cancel">
                {text('cancel')}
              </button>
              <button
                type="submit"
                form="asset-publish-form"
                className="asset-publish-primary"
                data-testid="asset-publish-prepare"
                disabled={invalid || state.busy || !canReview || !state.description?.can_publish}
              >
                {text(state.busy ? 'busy' : 'prepare')}
              </button>
            </>
          )}
          {review && !showResult && (
            <>
              <button
                type="button"
                data-testid="asset-publish-edit"
                disabled={state.busy || state.attempted}
                onClick={backToForm}
              >
                {text('edit')}
              </button>
              {state.pack ? (
                <button
                  type="button"
                  className="asset-publish-primary"
                  data-testid="asset-publish-run-pack"
                  disabled={state.busy || !canReview}
                  onClick={() => void state.prepare(true)}
                >
                  {t(state.busy ? 'assetPublish.packRunning' : 'assetPublish.packRun')}
                </button>
              ) : (
                <button
                  type="button"
                  className="asset-publish-primary"
                  data-testid="asset-publish-commit"
                  disabled={state.busy || !state.draft?.can_submit || !!state.draft?.errors?.length || !state.loggedIn}
                  onClick={() => {
                    void state.commit();
                  }}
                >
                  {text(state.busy ? 'busy' : state.attempted ? 'retry' : 'commit')}
                </button>
              )}
            </>
          )}
          {showResult && (
            <>
              {authMode === 'gitcode' && reference.kind === 'skillpack' && state.record && canRetrySkillPack(state.record) ? (
                <button
                  type="button"
                  data-testid="asset-publish-retry-pack"
                  disabled={!state.loggedIn || state.submissionLocked || state.busy}
                  onClick={() => void state.retrySkillPack()}
                >
                  {text(state.busy ? 'busy' : 'retryPack')}
                </button>
              ) : <button
                type="button"
                data-testid="asset-publish-result-edit"
                disabled={state.submissionLocked || state.busy}
                onClick={backToForm}
              >
                {text('edit')}
              </button>}
              <button type="button" onClick={onClose} data-testid="asset-publish-done">
                {text('close')}
              </button>
            </>
          )}
        </>
      }
    >
      <section
        className="asset-publish-resource-summary"
        data-testid="asset-publish-resource-summary"
        data-variant={reference.kind}
      >
        <span className="asset-publish-resource-avatar" aria-hidden="true">
          {reference.avatar_url && !avatarFailed ? (
            <img
              src={reference.avatar_url}
              alt=""
              data-testid="asset-publish-resource-avatar-image"
              onError={() => setAvatarFailed(true)}
            />
          ) : isApp ? (
            <AppWindow size={24} />
          ) : (
            resourceName.trim().charAt(0).toUpperCase()
          )}
        </span>
        <div className="asset-publish-resource-copy">
          <strong data-testid="asset-publish-resource-name">{resourceName}</strong>
          <div className="asset-publish-resource-meta">
            {(!isApp || state.metadata.display_name) && <span data-testid="asset-publish-resource-kind">{assetType}</span>}
            {isApp ? (
              appVersion && <span data-testid="asset-publish-resource-version">v{appVersion}</span>
            ) : (
              <span>{text('localSource')}</span>
            )}
          </div>
          {appDescription && (
            <p className="asset-publish-resource-description" data-testid="asset-publish-resource-description">
              {appDescription}
            </p>
          )}
          {!isApp && (
            <span
              className="asset-publish-resource-id"
              data-testid="asset-publish-resource-id"
              title={reference.local_id}
            >
              {reference.local_id}
            </span>
          )}
        </div>
      </section>
      {authMode === 'keycloak' ? (
        <section className="asset-publish-account-card" data-testid="asset-publish-account-card">
          <div className="asset-publish-account-copy">
            <strong className="asset-publish-provider-identity">{t('assetPublish.auth.portalAccount')}</strong>
            {enterprise?.user.display_name && <span>{enterprise.user.display_name}</span>}
            {state.description?.hub_url && (
              <span data-testid="asset-publish-destination">{hubHost(state.description.hub_url)}</span>
            )}
            {!state.loggedIn && (
              <span data-testid="asset-publish-portal-sign-in-required">{t('assetPublish.auth.signInRequired')}</span>
            )}
          </div>
        </section>
      ) : authMode === undefined ? (
        <p role="alert" className="text-danger">{t('assetPublish.auth.unavailable')}</p>
      ) : authMode === null ? (
        <section className="asset-publish-login" role="status">{t('assetPublish.auth.checking')}</section>
      ) : state.loggedIn ? (
        <section className="asset-publish-account-card" data-testid="asset-publish-account-card">
          <div className="asset-publish-account-copy">
            <strong className="asset-publish-provider-identity">
              <img
                src={providerIcon(provider)}
                alt=""
                aria-hidden="true"
                data-testid="asset-publish-provider-icon"
                data-variant={provider}
              />
              {providerName}
            </strong>
            <span>{accountName}</span>
            {state.description?.hub_url && (
              <span data-testid="asset-publish-destination">{hubHost(state.description.hub_url)}</span>
            )}
          </div>
          <div className="asset-publish-account-actions">
            <button
              type="button"
              className="asset-publish-text-button"
              data-testid="asset-publish-switch-account"
              aria-expanded={switchingAccount}
              onClick={() => setSwitchingAccount((value) => !value)}
            >
              {text('switchAccount')}
            </button>
            <button
              type="button"
              className="asset-publish-text-button"
              data-testid="asset-publish-sign-out"
              onClick={signOut}
              disabled={state.busy || state.submissionLocked}
            >
              {text('signOut')}
            </button>
          </div>
          {switchingAccount && (
            <div className="asset-publish-provider-options">
              {(['gitcode', 'github'] as const).map((nextProvider) => (
                <button
                  type="button"
                  key={nextProvider}
                  data-testid="asset-publish-provider"
                  data-variant={nextProvider}
                  aria-busy={loginBusy}
                  onClick={() => login(nextProvider)}
                  disabled={state.busy}
                >
                  <img src={providerIcon(nextProvider)} alt="" aria-hidden="true" />
                  {nextProvider === 'github' ? 'GitHub' : 'GitCode'}
                </button>
              ))}
            </div>
          )}
          {state.description?.identity_verified === false && (
            <span className="asset-publish-account-note" data-testid="asset-publish-account-scope">
              {text('accountScope')}
            </span>
          )}
        </section>
      ) : (
        <section className="asset-publish-login" data-testid="asset-publish-login">
          <span>{text('login')}</span>
          {(['gitcode', 'github'] as const).map((nextProvider) => (
            <button
              type="button"
              key={nextProvider}
              data-testid="asset-publish-provider"
              data-variant={nextProvider}
              aria-busy={loginBusy}
              onClick={() => login(nextProvider)}
              disabled={state.busy}
            >
              <img src={providerIcon(nextProvider)} alt="" aria-hidden="true" />
              {text('loginWith')} {nextProvider === 'github' ? 'GitHub' : 'GitCode'}
            </button>
          ))}
        </section>
      )}
      {loginError && (
        <p role="alert" className="text-danger">
          {loginError}
        </p>
      )}
      {state.error && (
        <p role="alert" className="text-danger" data-testid="asset-publish-error">
          {instructionError
            ? t(instructionError)
            : state.error === 'packFailed'
              ? t('assetPublish.packFailed')
              : authErrorText(state.error) ??
                failureText(isApp && state.error === 'versionConflict' ? 'appVersionConflict' : state.error)}
        </p>
      )}
      {!review && !showResult && (
        <form
          id="asset-publish-form"
          data-testid="asset-publish-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (!invalid) {
              setReview(true);
              void state.prepare();
            }
          }}
        >
          <fieldset
            className="asset-publish-form-fields"
            disabled={state.busy || !state.description}
          >
            <section
              className="asset-publish-form-section"
              data-testid="asset-publish-form-section"
              data-variant="basic"
            >
              <h3>{text('basicInfo')}</h3>
              <div className="asset-publish-field-row">
                {renderField('asset_name')}
                {renderField('version')}
              </div>
              {renderField('display_name')}
              {renderField('description')}
              {renderField('tags')}
            </section>
            <section
              className="asset-publish-form-section"
              data-testid="asset-publish-form-section"
              data-variant="publish"
            >
              <h3>{text('publishSettings')}</h3>
              <div className="asset-publish-field">
                <span data-testid="asset-publish-visibility-label">{text('visibility')}</span>
                <div className="asset-publish-visibility-options" role="radiogroup" aria-label={text('visibility')}>
                  {(reference.kind === 'skillpack' ? ['public'] as const : ['public', 'private'] as const).map((visibility) => (
                    <label
                      key={visibility}
                      className="asset-publish-visibility-option"
                      data-testid="asset-publish-visibility-option"
                      data-selected={state.metadata.visibility === visibility}
                    >
                      <input
                        type="radio"
                        name="asset-publish-visibility"
                        value={visibility}
                        checked={state.metadata.visibility === visibility}
                        onChange={() => state.edit({ visibility })}
                      />
                      <span>
                        <strong>{text(visibility)}</strong>
                        <small>{text(visibility === 'public' ? 'publicDescription' : 'privateDescription')}</small>
                      </span>
                    </label>
                  ))}
                </div>
              </div>
              {renderField('version_desc')}
            </section>
            <details
              className="asset-publish-advanced"
              data-testid="asset-publish-form-section"
              data-variant="advanced"
              open={advancedOpen}
              onToggle={(event) => setAdvancedOpen(event.currentTarget.open)}
            >
              <summary>
                <span>{text('advancedSettings')}</span>
                <FieldHint text={text('advancedHint')} field="advanced" testId="asset-publish-advanced-help" />
              </summary>
              <div className="asset-publish-advanced-content">
                <label className="asset-publish-field">
                  <span data-testid="asset-publish-target-label">{text('target')}</span>
                  <Input
                    data-testid="asset-publish-target"
                    value={state.targetAssetId}
                    onChange={(value) => state.setTargetAssetId(value)}
                  />
                </label>
                <p className="text-text-muted" data-testid="asset-publish-ownership-note">
                  {text('ownership')}
                </p>
                {reference.kind !== 'skillpack' && <label className="asset-publish-checkbox">
                  <input
                    type="checkbox"
                    role="switch"
                    data-testid="asset-publish-force"
                    checked={state.force}
                    onChange={(event) => state.setForce(event.target.checked)}
                  />
                  {text('force')}
                </label>}
                {state.force && <p className="asset-publish-force-warning">{text('forceWarning')}</p>}
              </div>
            </details>
          </fieldset>
          {state.description && !state.description.can_publish && (
            <p role="alert" data-testid="asset-publish-unavailable">
              {text('unavailable')}
            </p>
          )}
          {state.description?.errors?.map((issue, index) => (
            <pre className="text-danger" data-testid="asset-publish-description-error" data-variant={index} key={index}>
              {issueText(issue)}
            </pre>
          ))}
        </form>
      )}
      {review && !showResult && state.pack && (
        <section className="asset-publish-pack" data-testid="asset-publish-pack-instructions" aria-busy={state.busy}>
          <h3>
            {state.busy ? <Loader2 size={18} className="animate-spin" aria-hidden="true" /> : <FileText size={18} aria-hidden="true" />}
            {t('assetPublish.packTitle')}
          </h3>
          <p>{t('assetPublish.packNotice')}</p>
          <pre tabIndex={0}>{state.pack.text}</pre>
        </section>
      )}
      {review && !showResult && !state.pack && (
        <section className={isApp ? 'asset-publish-app-review' : undefined} data-testid="asset-publish-review">
          <h3 data-testid="asset-publish-review-title">{text('check')}</h3>
          <p data-testid="asset-publish-review-visibility">
            {text('visibility')}: {text(state.metadata.visibility)}
          </p>
          {state.draft && (
            <>
              {renderPackMembers()}
              <p className="asset-publish-package-summary" data-testid="asset-publish-package-summary">
                {state.draft.package_name} · {state.draft.version}
                {!state.draft.members && ` · ${state.draft.size_bytes} bytes`}
              </p>
              {(['files', 'excluded', 'normalizations', 'dependencies', 'warnings', 'errors'] as const).map((key) => (
                <details
                  key={key}
                  open={key === 'errors' || key === 'warnings'}
                  data-testid="asset-publish-review-section"
                  data-variant={key}
                >
                  <summary>
                    {text(key)} ({state.draft?.[key]?.length || 0})
                  </summary>
                  {(state.draft?.[key] || []).map((item, index) => (
                    <pre key={index} data-testid="asset-publish-review-item" data-variant={`${key}-${index}`}>
                      {issueText(item)}
                    </pre>
                  ))}
                </details>
              ))}
              <details data-testid="asset-publish-technical">
                <summary>{text('technical')}</summary>
                <pre>{state.draft.checksum_sha256 || state.draft.artifact_sha256}</pre>
                <p>
                  {text('draftExpiry')}: {dateText(state.draft.expires_at)}
                </p>
              </details>
            </>
          )}
        </section>
      )}
      {state.record && showResult && recordState && (
        <section
          aria-live="polite"
          className="asset-publish-result-card"
          data-testid="asset-publish-result"
          data-variant={recordState}
        >
          <header className="asset-publish-result-header" data-testid="asset-publish-result-header">
            <span className="asset-publish-result-icon" aria-hidden="true" data-testid="asset-publish-result-icon">
              <ResultIcon size={20} />
            </span>
            <h3 data-testid="asset-publish-result-status">
              {text(packStageLabels[state.record.stage || ''] || recordState as MessageKey)}
            </h3>
          </header>
          <dl className="asset-publish-result-metadata" data-testid="asset-publish-result-metadata">
            {state.record.result?.asset_id && (
              <div>
                <dt>{text('assetId')}</dt>
                <dd title={state.record.result.asset_id}>{state.record.result.asset_id}</dd>
              </div>
            )}
            <div>
              <dt>{text('resultVersion')}</dt>
              <dd>{state.record.result?.version || state.record.version || text('empty')}</dd>
            </div>
            {state.record.updated_at && (
              <div>
                <dt>{text('resultTime')}</dt>
                <dd>{dateText(state.record.updated_at)}</dd>
              </div>
            )}
          </dl>
          {renderPackMembers()}
          {state.record.error && (
            <p className="asset-publish-result-error text-danger">{issueText(state.record.error)}</p>
          )}
          <footer className="asset-publish-result-footer" data-testid="asset-publish-result-footer">
            <p data-testid="asset-publish-observed-note">
              {text(state.record.stage === 'completed' ? 'packPublishedNote' : 'observed')}
            </p>
          </footer>
        </section>
      )}
      {canReview && (
        <details
          className="asset-publish-records-fold"
          data-testid="asset-publish-records-fold"
          open={historyOpen}
          onToggle={(event) => setHistoryOpen(event.currentTarget.open)}
        >
          <summary>
            <span>{text('history')}</span>
            <FieldHint text={text('historyHelp')} field="records" testId="asset-publish-records-help" />
          </summary>
          <section data-testid="asset-publish-records">
            <div className="asset-publish-records-toolbar" data-testid="asset-publish-records-toolbar">
              <button
                type="button"
                data-testid="asset-publish-refresh"
                disabled={state.busy}
                onClick={() => void state.refresh()}
              >
                <RefreshCw size={13} aria-hidden="true" />
                {text('refresh')}
              </button>
            </div>
            {state.records.length === 0 && <p className="asset-publish-records-empty">{text('historyEmpty')}</p>}
            {state.records.map((record) => (
              <button
                className="asset-publish-record"
                type="button"
                key={record.operation_id}
                data-testid="asset-publish-record"
                disabled={state.submissionLocked || state.busy}
                data-variant={record.operation_id}
                onClick={() => {
                  state.setRecord(record);
                  setViewingResult(true);
                }}
              >
                <span className="asset-publish-record-main">
                  <strong>{record.result?.version || record.version || text('empty')}</strong>
                  {record.updated_at && <small>{dateText(record.updated_at)}</small>}
                </span>
                <span
                  className="asset-publish-record-status"
                  data-testid="asset-publish-record-status"
                  data-variant={localRecordState(record)}
                >
                  {text(localRecordState(record) as MessageKey)}
                </span>
              </button>
            ))}
          </section>
        </details>
      )}
    </FormDrawer>
  );
}
export function AssetPublishHost() {
  const [selection, setSelection] = useState<{ reference: AssetPublishOpenRequest; metadata?: PublishMetadata } | null>(
    null,
  );
  useEffect(() => {
    const open = (event: Event) => setSelection({ reference: (event as CustomEvent<AssetPublishOpenRequest>).detail });
    const restore = () => {
      try {
        const value = sessionStorage.getItem(PUBLISH_RESTORE_KEY);
        if (!value) return;
        const saved = JSON.parse(value);
        if (
          ['skill', 'skillpack', 'agent_template', 'agent_group', 'plugin', 'mcp', 'system_plugin', 'app']
            .includes(saved.reference?.kind) &&
          typeof saved.reference?.local_id === 'string'
        )
          setSelection(saved);
        sessionStorage.removeItem(PUBLISH_RESTORE_KEY);
      } catch {
        sessionStorage.removeItem(PUBLISH_RESTORE_KEY);
      }
    };
    restore();
    window.addEventListener('asset-publish-open', open);
    window.addEventListener('oauth-callback-complete', restore);
    return () => {
      window.removeEventListener('asset-publish-open', open);
      window.removeEventListener('oauth-callback-complete', restore);
    };
  }, []);
  return selection ? (
    <AssetPublishDrawer
      key={`${selection.reference.kind}:${selection.reference.local_id}`}
      reference={selection.reference}
      restored={selection.metadata}
      onClose={() => setSelection(null)}
    />
  ) : null;
}
