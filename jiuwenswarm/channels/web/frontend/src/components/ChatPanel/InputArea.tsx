
import { isEnterprise } from '../../edition';
import {
  PRESENTATION_LAUNCHER_AVOID_ATTRIBUTE,
  usePresentationLauncherObstacle,
} from '../../utils/presentationLauncherObstacle';
import {
  useState,
  useRef,
  useCallback,
  KeyboardEvent,
  useEffect,
  useLayoutEffect,
  ClipboardEvent,
  DragEvent,
  ChangeEvent,
  useMemo,
  useSyncExternalStore,
  forwardRef,
  useImperativeHandle,
  FormEvent,
  Fragment,
  type CSSProperties,
  type ReactNode,
  type RefObject,
  type SVGProps,
} from 'react';
import { create } from 'zustand';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { AtSign, ChevronRight, CircleQuestionMark, CircleX, Infinity as InfinityIcon, ListChecks, Loader2, Lock, Mic, Pencil, Plus, Rocket, Settings, Square, SquarePlay, UserRound, Workflow, X } from 'lucide-react';

// import { stopAllTts } from '../../utils';
import {
  useChatStore,
  useGoalStore,
  usePlanStore,
  useSessionStore,
  useWorkspaceStore,
  usePersonalContextStore,
} from '../../stores';
import { seedAgentCatalog, useAgentCatalogStore } from '../../stores/agentCatalogStore';
import { getSelectedAgentGroup } from '../../stores/agentGroupCatalogSeed';
import { ExpertTeamBatchPicker } from './ExpertTeamBatchPicker';
import { PersonalContextAgentUseSwitch } from '../PersonalContext/AgentUseSwitch';
import { LeaderHarnessOption } from './LeaderHarnessOption';
import {
  resolveTeamLeaderHarness,
  useTeamLeaderHarnessConfig,
  type TeamLeaderHarness,
} from '../../features/teamDispatch/leaderHarness';
import { supportsPlanMode } from '../../features/planMode/wireMode';
import { isModelGroupMoaToggleVisible } from '../../multi-session/state/conversationModelSelection';
import { setConversationMoaModelEnabled } from '../../multi-session/state/modelSelectionActions';
import { isReachableTeamMemberStatus } from '../../features/teamMemberDeparture';
import { isTeamExecuting } from '../../features/teamAgentActivity';
import { applyPlanToggle, evaluatePlanToggle } from '../../features/planMode/planModeGate';
import { applyGoalArm, evaluateGoalArm } from '../../features/goalMode/goalModeGate';
import { queueOrAddGoalObjectiveMessage } from '../../features/goalPendingObjectiveBubble';
import { OverwriteGoalConfirmModal } from '../GoalBar/OverwriteGoalConfirmModal';
import { AgentMode, MediaItem, Permission, type ProjectInfo } from '../../types';
import { NEW_CONVERSATION_ID } from '../../multi-session/state/newConversationLifecycle';
import { attachmentDraftsBySession, clearAttachmentDrafts, useAttachmentDraftClearNonce } from '../../features/sessionAssets/attachmentDraftRegistry';
import { ProjectDirectoryList, ProjectNameField, useProjectDirectories } from '../../multi-session/sidebar/ProjectDirectoryList';
import { projectCreateErrorKey } from '../../multi-session/sidebar/projectCreateErrors';
import {
  DEFAULT_PTC_ENABLED,
  ENTERPRISE_PERMISSION_OPTIONS,
  PERMISSION_OPTIONS,
  type ChatOptionDef,
} from '../../config/chatConfig';
import { chatModeOptions, type ChatModeEntry, type ChatModeMenu, type SwitchChatMode } from './useChatModeMenu';
import {
  effectivePermissionProfile,
  permissionOptionsForMode,
  supportsSessionPermissionControl,
} from '../../config/permissionProfiles';
import clsx from 'clsx';
import { PermissionWarningDialog } from './PermissionWarningDialog';
import ChatModelSelector from './ChatModelSelector';
import DesignerModelSelector from '../../features/designer/components/DesignerModelSelector';
import { getTeamSessionLive, subscribeTeamSessionLive, teamFollowUpLiveReady } from '../../services/sessionLive';
import { getTeamQuota, TEAM_QUOTA_INT32_MAX } from '../../services/teamApi';
import { ENTERPRISE_ATTACHMENT_MAX_BYTES } from '../../services/obsUpload';
import { designLandingModelProblem } from '../../features/designer/designLandingDraft';
import { FileIcon } from '../FileIcon';
import { getEvolutionPillLabel } from './evolution-status';
import { webRequest } from '../../services/webClient';
import { GitIdentityOption } from './GitIdentityOption';
import {
  markUploadDispatched,
  unmarkUploadDispatched,
  selectSessionAssets,
  useSessionAssetsStore,
} from '../../features/sessionAssets/sessionAssets';
import {
  assetKindFromMime,
  findReferencedAssets,
  normalizePath,
  samePath,
  stemFilename,
  validateAssetName,
} from '../../features/sessionAssets/assetReferences';
import { useSessionArtifacts } from '../ArtifactsPanel';
import {
  parseSlashLine,
  parseGoalSlashArgs,
  findSlashCommand,
  type GoalSlashAction,
  type GoalSlashSnapshot,
  type SlashCommand,
  type SlashCommandContext,
} from './slashCommands/registry';
import {
  createComposerSkillRange,
  materializeComposerSkills,
  readComposerSkillPositions,
  readComposerText,
  readComposerTextBefore,
  replaceComposerDraftText,
  setComposerRangeStartByTextOffset,
  splitComposerSlashChip,
} from './composerDraftHydrate';
import {
  canUseSlashCommand,
  getWebSlashCommandsForMode,
  hasUnfinishedGoal as isUnfinishedGoal,
  isSlashCommandDisabledByGoal,
  resolveSlashCommandDescription,
  shouldExecuteRegisteredSlashCommand,
} from './slashCommands/semantics';
import {
  getSkillArgumentSuggestion,
  getSkillArgumentReplacement,
  filterSkillSuggestions,
  type SkillSuggestion,
} from './slashCommands/skillArgumentCompletion';
import {
  filterSlashArgumentSuggestions,
  getSlashArgumentReplacement,
  getSlashCommandArgSuggestion,
  type SlashArgSuggestion,
} from './slashCommands/slashArgumentCompletion';
import { withUploadDocumentBlock } from '../../utils/documentMessage';
import { normalizePreferenceLanguage } from '../../utils/queryLanguage';
import { planUnsentImageDiscard, type UnsentImageDraft } from './unsentImageDiscard';
import { ExtensionPickerPanel } from './ExtensionPickerPanel';
import { SkillPickerPanel } from './SkillPickerPanel';
import { PickerPanel } from './PickerPanel';
import { PickerSearchInput } from './PickerSearchInput';
import { Switch } from '../Switch';
import { Button, CloseButton, Dialog, Input } from '../ui';
import { Select } from '../ui/Select/Select';
import { ExtensionIcon } from '../ConnectorMarket/icons';
import {
  isLikelyAbsolutePath,
} from '../../features/workspace/projectDirectoryPicker';
import {
  getClipboardFilePicks,
  isDesktopLocalFilePicker,
  isDesktopShell,
  selectLocalFiles,
  type LocalFilePick,
} from '../../features/workspace/localFilePicker';
import { useDesktopLocalFilePickerReady } from '../../hooks';
import { useAdaptiveTooltip } from '../../hooks/useAdaptiveTooltip';
import { findSessionProject } from '../../features/workspace/projectTypes';
import { getInputProjectOptions, isDefaultInputProject } from './projectSelection';
import {
  canRetryAttachmentDraft,
  DESKTOP_CLIPBOARD_IMAGES_EVENT,
  getClipboardImageFiles,
  inspectClipboardImageFiles,
  IMAGE_INPUT_DISABLED_ALERT_KEY,
  isImageInputDisabled,
  resolveImageMimeType,
  shouldAlertImagePasteDisabled,
  type DesktopClipboardImagesEventDetail,
} from './clipboardImagePaste';
import AgentPickerIcon from '../../assets/agent-management/智能体选择.svg?react';
import AttachmentIcon from '../../assets/agent-management/attachment.svg?react';
import GoalIcon from '../../assets/agent-management/goal.svg?react';
import PlanIcon from '../../assets/agent-management/planned-events.svg?react';
import SkillIcon from '../../assets/agent-management/agent-skill.svg?react';
import CommandIcon from '../../assets/chat/command.svg?react';
import closeSvg from '../../assets/work-mode/close.svg?raw';
import { insertPlainText } from '../../utils/textEditCommands';
import { WebUIHost, type WebUIStyleOverrides } from '../../features/webui';

const pluginModelBeforeStyles: WebUIStyleOverrides = {
  Button: {
    className: 'chat-input-actions__plugin-btn',
    iconClassName: 'chat-input-actions__plugin-btn-icon',
    labelClassName: 'chat-input-actions__plugin-btn-label',
  },
  Dropdown: { className: 'chat-input-actions__plugin-dropdown' },
  Box: { unstyled: true, className: 'flex min-w-0 items-center gap-1.5' },
  Icon: { className: 'chat-input-actions__plugin-media' },
  Avatar: { className: 'chat-input-actions__plugin-media' },
  Image: { className: 'chat-input-actions__plugin-media' },
  Text: { className: 'chat-input-actions__plugin-text' },
};
// 个人上下文图标——文档/知识库隐喻，与 SessionSidebar 的 personalContextNavIcon 同源内联 SVG。
function PersonalContextIcon(props: SVGProps<SVGSVGElement>) {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" fill="none" {...props}>
      <path
        fillRule="evenodd"
        d="M12 3C13.1046 3 14 3.89543 14 5C14 6.10457 13.1046 7 12 7L2 7C2 7 2.99999 6 2.99999 5C2.99999 4 2 3 2 3L12 3Z"
        stroke="currentColor"
        strokeLinejoin="round"
        strokeWidth={1}
      />
      <path
        fillRule="evenodd"
        d="M10 0C11.1046 0 12 0.89543 12 2C12 3.10457 11.1046 4 10 4L0 4C0 4 0.999991 3 0.999991 2C0.999992 1 0 0 0 0L10 0Z"
        stroke="currentColor"
        strokeLinejoin="round"
        strokeWidth={1}
        transform="matrix(-1,0,0,1,14,9)"
      />
    </svg>
  );
}
import { TeamSelector } from './TeamSelector';
import { resolveOrganizationTeamIdentity } from '../../features/teamOrganization/teamIdentity';
import { useTeamSelectorStore } from '../../stores/teamSelectorStore';
import { useTeamOrganizationUiEnabled } from '../../features/teamOrganization/featureConfig';
import { useOrganizationProcessing } from '../../features/teamOrganization/processing';
import { useOrganizationConversationKey, useQuestionConversation } from '../../features/teamOrganization/conversation';
import { resolveTeamGroupDisplayName } from '../../features/teamGroupIdentity';
import {
  resolveTeamBootstrapMode,
  resolveTeamDispatchMode,
  resolveTeamEnableHitt,
  useTeamScheduledDispatchEnabled,
} from '../../features/teamDispatch/featureConfig';
import { useTeamSessionOptionEnabled } from '../../features/teamDispatch/sessionControl';

const MENU_GAP = 10;
/** 智能体选择列表单行高度（与 ChatPanel.css 的 .chat-agent-picker__item min-height 一致） */
const AGENT_PICKER_ROW_HEIGHT = 40;
const GROUP_PICKER_ROW_HEIGHT = 40;

/**
 * 专家选择 id 既可能是目录项 id（chat 面板 picker 路径），也可能是 runtimePackageName
 * （AgentManagementPanel"使用/快捷输入"路径，见 AgentManagementPanel/index.tsx 的
 * onUseAgent 与 DefinitionDetailPage 的 onUsePrompt）。两条入口必须等价——否则从详情页
 * 跳转后，下面按 id 查找的守卫会把刚选上的专家 tag 立刻清掉。后端
 * resolve_equipment_runtime_id 对两种标识都能解析，wire 层不受影响。
 */
function isSameAgentOption(item: AgentCatalogItem, selectedId: string | null): boolean {
  return selectedId !== null && (item.id === selectedId || item.runtimePackageName === selectedId);
}
/** 「+」菜单含文件/技能/计划/目标/设计。欢迎页若按 200px 判断向下展开，底部「设计」会被视口裁掉。 */
const ATTACH_MENU_ESTIMATED_HEIGHT = 360;

function resolveMenuDirection(anchorBottom: number, menuHeight: number) {
  const spaceBelow = window.innerHeight - anchorBottom - MENU_GAP;
  if (spaceBelow >= menuHeight) return 'down' as const;
  return 'up' as const;
}
import sendIcon from '../../assets/send.svg';
import sendActiveIcon from '../../assets/send_active.svg';
import { TeamMemberAvatar } from '../TeamMemberAvatar';
import { CodeBranchSelector } from '../../features/code-mode/CodeBranchSelector';
import { generateUuidV4 } from '../../utils/uuid';
import { buildInstalledSkillNames, filterEnabledMySkills } from '../../utils/mySkills';
import { contextCompressionElapsedText, resolveCompactStartedAt } from '../../utils/contextCompression';
import { useElapsedSeconds } from '../../hooks/useCompressionElapsed';
import {
  createAgentManagementClient,
  createAgentGroupManagementClient,
  getAgentAvatarUrl,
  isAgentGroupSelected,
  isExternalHarnessCatalogItem,
  type AgentCatalogItem,
  type AgentGroupCatalogItem,
  type AgentGroupIdentity,
} from '../../features/agentManagement';
import { DESIGNER_REF_MAX_INLINE_BYTES } from '../../features/designer/designerReferences';
import { ContextUsageIndicator } from './ContextUsageIndicator';
import { isImeCompositionKey } from './imeComposition';
import { useTaskAsr } from '../../features/taskAsr/useTaskAsr';
import { RecordingWaveform } from '../../features/taskAsr/RecordingWaveform';
import { useTaskAsrEnabled } from '../../features/taskAsr/featureFlag';
import { allowsInPlaceModeSwitch } from '../../features/sessionMode/inPlaceModeSwitch';
import { isPromptSubmitInFlight, promptWaitsForModeSwitch } from '../../features/sessionMode/modeSwitchGate';
import { getWebTransport } from '../../utils/env';
import { ApplicationPluginTaskInputActions } from '../../applicationPlugins/ApplicationPluginOutlet';

/** 输入栏下拉所需的最小技能数据结构（与 SkillPanel 中的 SkillItem 保持一致） */
type InputAreaSkillItem = {
  name: string;
  /** 展示名（保留安装来源的原始大小写，如 ClawHub 的 Weather）；缺省回退到 name */
  display_name?: string;
  description: string;
  source: string;
  is_builtin?: boolean;
  is_builtin_source?: boolean;
  enabled?: boolean;
  installed?: boolean;
  tags?: string[];
  skill_type?: 'skill' | 'skillpack' | 'swarm_skill' | 'multimodal_skill';
};

type SlashCommandMeta = {
  name: string;
  description: string;
  description_i18n?: Record<string, string>;
  usage?: string;
  takesArgs?: boolean;
  execution?: string;
  req_method?: string;
  mode?: string;
  plan_entry_source?: string;
  requires_session?: boolean;
  /** 企业版命令目录返回的已勾选参数；compact 为 []（无参数），缺省按不管控处理。 */
  allowed_args?: string[];
};

/** 已安装插件信息（用于判定技能是否已安装） */
type InputAreaInstalledPlugin = {
  plugin_name: string;
  marketplace: string;
  spec: string;
  version: string;
  installed_at: string;
  git_commit?: string | null;
  skills: Array<string | { name: string; version?: string | null }>;
};

type InputAreaTeamMember = {
  member_id: string;
  name?: string;
  status?: string;
};

const EMPTY_SKILLS: string[] = [];
const EMPTY_TEAM_MEMBERS: InputAreaTeamMember[] = [];

type ComposerSuggestionKind = 'member' | 'role' | 'slash' | 'skill' | 'slashArg';
type WorkIconName = 'add' | 'arrow' | 'check' | 'close' | 'collapse' | 'expand' | 'folder' | 'search';

type ComposerSuggestionState =
  | {
      kind: Exclude<ComposerSuggestionKind, 'skill' | 'slashArg'>;
      query: string;
    }
  | SkillSuggestion
  | SlashArgSuggestion;

type ComposerSuggestionItem = {
  id: string;
  label: string;
  status?: string;
  description?: string;
  itemKind?: 'command' | 'skill' | 'asset' | 'arg';
  takesArgs?: boolean;
  disabled?: boolean;
  disabledReason?: string;
  /** 素材候选项的真实缩略图（本地 blob URL）；没有时列表退回按文件类型显示通用图标，
   *  不再借团队成员那套"按 id 生成"的头像（那套头像和上传的文件内容毫无关系）。 */
  previewUrl?: string;
  /** 素材在磁盘上的绝对路径。图标兜底时要用它判类型：素材名常常没有扩展名
   *  （如 `serum`、`Scene1_Shot1-1_OS10s`），只看名字会退回"未知类型"的灰色问号图标。 */
  assetPath?: string;
};

function getComposerSuggestionItems(
  suggestion: ComposerSuggestionState | null,
  members: ComposerSuggestionItem[],
  slashCommands: SlashCommandMeta[],
  slashSkills: InputAreaSkillItem[],
  isTeamMode: boolean,
  describeSlashArg?: (commandName: string, arg: string) => string,
): ComposerSuggestionItem[] {
  if (!suggestion) return [];
  if (suggestion.kind === 'slashArg') {
    return filterSlashArgumentSuggestions(suggestion.commandName, slashCommands, suggestion.query).map((arg) => ({
      id: arg,
      label: arg,
      description: describeSlashArg?.(suggestion.commandName, arg) ?? '',
      itemKind: 'arg' as const,
    }));
  }
  if (suggestion.kind === 'slash' || suggestion.kind === 'skill') {
    const query = suggestion.query.trim().toLowerCase();
    const commands = (suggestion.kind === 'skill' ? [] : slashCommands)
      .filter((command) => !query || command.name.toLowerCase().includes(query))
      .map((command) => ({
        id: command.name,
        label: `/${command.name}`,
        description: command.description,
        itemKind: 'command' as const,
        takesArgs: command.takesArgs,
      }));
    const skills = filterSkillSuggestions(slashSkills, query, isTeamMode, suggestion.kind === 'skill')
      .map((skill) => ({
        id: skill.name,
        label: skill.display_name || skill.name,
        description: skill.description,
        itemKind: 'skill' as const,
      }));
    return [...commands, ...skills];
  }
  const query = suggestion.query.trim().toLowerCase();
  // @ 候选同时含成员与会话素材（素材可被 @ 引用，见 assetSuggestionItems 注释）；
  // $ 候选只该是成员（角色路由），排除素材避免前一轮的 AI 产物出现在 $ 候选里。
  const pool =
    suggestion.kind === 'role'
      ? members.filter((item) => item.itemKind !== 'asset')
      : members;
  return pool
    .filter((item) => {
      if (!query) return true;
      return `${item.label} ${item.id}`.toLowerCase().includes(query);
    })
    .slice(0, 8);
}

function getProjectLabel(project: ProjectInfo | null, fallback: string): string {
  return project ? project.name : fallback;
}

function WorkIcon({ name, className }: { name: WorkIconName; className?: string }) {
  return <span className={cx('chat-work-icon', `chat-work-icon--${name}`, className)} aria-hidden="true" />;
}

function isDefaultProject(project: ProjectInfo): boolean {
  return project.is_default || project.project_id === 'default' || project.project_id === 'default_code';
}

interface InputAreaProps {
  onSubmit: (content: string, mediaItems?: MediaItem[]) => void | boolean | Promise<void | boolean>;
  onEnsureSession: (initialTitle?: string) => Promise<string | null>;
  onForkSession: (sourceSessionId: string) => Promise<void>;
  /** Signals that the user is editing an existing real Session. */
  onInputIntent?: (sessionId: string) => void;
  /** Tab or → in the empty composer; returns true when it filled the composer, which then keeps focus. */
  onEmptyComposerTab?: () => boolean;
    /** The next question shown in the empty composer after an answer, independent of timeline visibility. */
  suggestionPlaceholder?: string | null;
  onPersistMedia: (content: string, mediaItems: MediaItem[]) => Promise<PersistMediaResponse>;
  onPersistDocuments: (content: string, mediaItems: MediaItem[]) => Promise<PersistMediaResponse>;
  /** Delete an unsent image copy under the session uploads directory. */
  onDiscardMedia?: (sessionId: string, path: string) => Promise<unknown>;
  onInterrupt: (newInput?: string) => void;
  onCancel: () => void;
  chatModeMenu?: ChatModeMenu;
  onSwitchMode: SwitchChatMode;
  isProcessing: boolean;
  startingFirstConversation?: boolean;
  autoFocusKey?: string | null;
  /** 跳转到技能管理页 */
  onNavigateToSkills?: () => void;
  /** 跳转到专家管理页，可指定“我的专家”下的资产类型 */
  onNavigateToAgents?: (target?: 'agent' | 'group') => void;
  /** Keeps the selected Expert Team identity available to the conversation surface. */
  onAgentGroupIdentityChange?: (identity: AgentGroupIdentity | null) => void;
  permissionProfile: Permission | null;
  boundTeamPermission?: Permission;
  pendingPermissionChange?: boolean;
  permissionControlPending?: boolean;
  /** 企业版：当前会话的授权模式（default / full_access），由 App 以后端为准维护。 */
  enterprisePermission?: Permission;
  /** 企业版：当前会话的授权模式未能从后端获取（显示“未知”并提供重试） */
  enterprisePermissionUnknown?: boolean;
  onEnterprisePermissionChange?: (permission: Permission) => void;
  /** 企业版：重新拉取当前会话的授权模式 */
  onRetryEnterprisePermission?: () => void;
  onSavePermission: (updates: Record<string, string>) => Promise<void>;
  ptcEnabled?: boolean;
  ptcRequiresFullAccess?: boolean;
  /** 目标待设置态（"+"菜单选了「目标」）下发送时调用，取代普通 onSubmit/排队逻辑 */
  onSetGoal?: (sessionId: string, objective: string) => void | Promise<void>;
  onPauseGoal?: (sessionId: string) => void | Promise<void>;
  onResumeGoal?: (sessionId: string) => void | Promise<void>;
  onRefreshGoal?: (sessionId: string) => void | Promise<void>;
  /** 工具栏"目标"标签的 × 按钮：目标已存在时点击等同删除目标 */
  onClearGoal?: (sessionId: string) => void | Promise<void>;
  /**
   * 目标 active 时消息按设计走排队（见下方 isGoalActive 注释），但如果入队那一刻当前没有
   * 任何任务在处理，现有的自动排空触发点（chat.processing_status/interrupt_result）都要求
   * "之前在 processing"，不会命中，消息会永久卡住。入队后调用它兜底：内部会判断当前是否
   * 真的空闲，空闲才会真正发送，不会重复触发。
   */
  onDrainTaskQueueIfIdle?: (sessionId: string) => void;
  workContextActions?: ReactNode;
  /** True once the welcome page has switched to the bottom-docked conversation layout. */
  hasConversation?: boolean;
}

export type InputAreaHandle = {
  replaceDraft: (text: string) => void;
  appendLocalFilePicks: (picks: LocalFilePick[]) => void;
};

function clipboardHasFileItems(clipboardData: DataTransfer | null | undefined): boolean {
  if (!clipboardData) return false;
  if (Array.from(clipboardData.items || []).some((item) => item.kind === 'file')) return true;
  return Array.from(clipboardData.types || []).includes('Files');
}

const ACCEPTED_IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);
/**
 * Keep in sync with gateway/document_attachments.py
 * FORBIDDEN_DOCUMENT_EXTENSIONS.
 */
const FORBIDDEN_DOCUMENT_EXTENSIONS = new Set([
  '.exe',
  '.dll',
  '.msi',
  '.scr',
  '.bat',
  '.cmd',
  '.ps1',
  '.vbs',
  '.wsf',
  '.hta',
  '.jar',
  '.lnk',
  '.bin',
  '.so',
  '.dylib',
  '.app',
  '.dmg',
  '.pkg',
  '.command',
  '.scpt',
  '.scptd',
  '.workflow',
  '.xpc',
  '.bundle',
  '.framework',
  '.kext',
  '.prefpane',
  '.saver',
  '.component',
]);
/**
 * Dialog filter only (not a security boundary). Intentionally omits blacklist
 * extensions. Do NOT append star-slash-star (all MIME); Windows then collapses
 * to image-only. Final allow/deny still uses FORBIDDEN_DOCUMENT_EXTENSIONS in JS.
 */
const ATTACHMENT_ACCEPT = [
  'image/*',
  '.png',
  '.jpg',
  '.jpeg',
  '.webp',
  '.gif',
  '.bmp',
  '.svg',
  '.ico',
  '.pdf',
  '.doc',
  '.docx',
  '.xls',
  '.xlsx',
  '.ppt',
  '.pptx',
  '.txt',
  '.md',
  '.markdown',
  '.csv',
  '.tsv',
  '.rtf',
  '.odt',
  '.ods',
  '.odp',
  '.json',
  '.xml',
  '.yaml',
  '.yml',
  '.html',
  '.htm',
  '.css',
  '.js',
  '.ts',
  '.tsx',
  '.jsx',
  '.py',
  '.java',
  '.c',
  '.cpp',
  '.h',
  '.go',
  '.rs',
  '.rb',
  '.php',
  '.sql',
  '.ipynb',
  '.toml',
  '.ini',
  '.log',
  '.zip',
  '.rar',
  '.7z',
  '.tar',
  '.gz',
  'audio/*',
  'video/*',
]
  .filter((item) => !FORBIDDEN_DOCUMENT_EXTENSIONS.has(item.toLowerCase()))
  .join(',');
const IMAGE_EXTENSIONS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif']);
const VIDEO_EXTENSIONS = new Set(['.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v']);
const AUDIO_EXTENSIONS = new Set(['.mp3', '.wav', '.aac', '.flac', '.ogg', '.m4a']);
const MAX_FILE_BYTES = 100 * 1024 * 1024;
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const MAX_ATTACHMENT_COUNT = 20;
const ATTACHMENT_ALERT_DURATION_MS = 3000;

type AttachmentKind = 'image' | 'video' | 'audio' | 'document';
type AttachmentStatus = 'uploading' | 'ready' | 'error';

interface AttachmentDraft {
  id: string;
  kind: AttachmentKind;
  filename: string;
  mimeType: string;
  size: number;
  status: AttachmentStatus;
  base64Data?: string;
  previewUrl?: string;
  persistedMediaItem?: Record<string, unknown>;
  error?: string;
  file?: File;
  /** Absolute local path from desktop native picker (WebView2 has no File.path). */
  localPath?: string;
  /** 用户在卡片上给这个文件起的素材名（之后可用 @名称 引用）；没改过就用文件名。 */
  assetName?: string;
}

// ChatPanel/InputArea is unmounted when navigating between some conversation
// surfaces (notably an existing session and the new-conversation page). Keep
// unsent attachment drafts at module scope so that navigation does not discard
// a session's composer state. The persisted image itself already lives under
// that session's uploads directory; this map preserves only the pending UI draft.
// Lives in a shared module (not declared here) so multi-session/state/newConversationLifecycle.ts
// can clear the 'new' entry when a genuinely fresh new conversation starts, without
// an import cycle (that module is itself imported below for NEW_CONVERSATION_ID).

// Session-asset registration bookkeeping for composer attachment drafts and agent-
// generated artifacts. Module scope, NOT useRef: InputArea unmounts and remounts
// across the same surfaces that make attachmentDraftsBySession module-level (see
// above) -- a useRef would reset to empty on every remount, while a restored draft
// keeps its id (attachmentDraftsBySession) and a restored artifact keeps its path
// (useSessionArtifacts), so the registration effect below would read them as "never
// attempted" and register a duplicate session asset every time. Backend registration
// is deliberately not idempotent per path (session_assets.py), so there is no safety
// net underneath this -- these four structures are it. They live for the page's whole
// lifetime, independent of which component instance or session is currently mounted.
const attemptedAssetPaths = new Set<string>();
const attemptedDraftIds = new Set<string>();
// draftId -> the asset_id the registration effect recorded for it; releaseUnsentUploads
// (cancel) looks this up by draft id to delete exactly that draft's own asset, never by
// path (the same path can legitimately back more than one asset).
const draftAssetIdByDraftId = new Map<string, string>();
// draftIds canceled while their registration request was still in flight: when the
// response lands, the asset it created is deleted immediately instead of being kept
// as an orphan.
const canceledDraftIds = new Set<string>();

interface AttachmentAlert {
  id: string;
  message: string;
}

interface PersistMediaResponse {
  content?: string;
  query?: string;
  media_items?: Record<string, unknown>[];
  files?: Record<string, unknown>;
}

function formatAttachmentSize(size: number): string {
  if (size < 1024) return `${size} B`;
  // 按取整后的数值判断进位：1048575B 按 KB 取一位小数是 1024.0，应显示为 1.0 MB。
  if (size < 1024 * 1024 && Number((size / 1024).toFixed(1)) < 1024) {
    return `${(size / 1024).toFixed(1)} KB`;
  }
  if (size < 1024 * 1024 * 1024 && Number((size / 1024 / 1024).toFixed(1)) < 1024) {
    return `${(size / 1024 / 1024).toFixed(1)} MB`;
  }
  return `${(size / 1024 / 1024 / 1024).toFixed(1)} GB`;
}

function makeAttachmentId(file: File): string {
  return `${file.name || 'attachment'}-${file.size}-${generateUuidV4()}`;
}

function getFileExtension(filename: string): string {
  const idx = filename.lastIndexOf('.');
  if (idx < 0) return '';
  return filename.slice(idx).toLowerCase();
}

function attachmentToMediaItem(attachment: AttachmentDraft): MediaItem {
  const persisted = attachment.persistedMediaItem;
  const filename = pickString(persisted?.filename) || attachment.filename;
  const mimeType = pickString(persisted?.mime_type, persisted?.mimeType) || attachment.mimeType;
  const sizeBytes = pickNumber(persisted?.size_bytes, persisted?.sizeBytes) ?? attachment.size;
  const path = pickString(persisted?.path);
  // After persist, only send path metadata — never re-send base64 on chat.send.
  return {
    type: attachment.kind,
    mimeType,
    mime_type: mimeType,
    filename,
    // 卡片上重命名过的话，历史消息里的这张卡片也要显示新名字，而不是落盘时用的存储文件名
    // （大图走 HTTP bridge 落盘后，文件名是服务端生成的随机 id，和用户看到的完全对不上）。
    ...(attachment.assetName ? { displayName: attachment.assetName } : {}),
    // session.assets.register 的 client_id：见 types/message.ts 的字段注释。
    clientId: attachment.id,
    ...(path ? { path } : { base64Data: attachment.base64Data }),
    sizeBytes,
    size_bytes: sizeBytes,
  };
}

function toUnsentImageDraft(draft: AttachmentDraft): UnsentImageDraft {
  return {
    id: draft.id,
    kind: draft.kind,
    status: draft.status,
    persistedPath: pickString(draft.persistedMediaItem?.path),
  };
}

function buildUploadMediaItem(attachment: AttachmentDraft, payload: Pick<AttachmentDraft, 'base64Data'>): MediaItem {
  return {
    type: attachment.kind,
    mimeType: attachment.mimeType,
    filename: attachment.filename,
    base64Data: payload.base64Data,
  };
}

function pickString(...values: unknown[]): string | undefined {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) {
      return value;
    }
  }
  return undefined;
}

function pickNumber(...values: unknown[]): number | undefined {
  for (const value of values) {
    if (typeof value === 'number' && Number.isFinite(value)) {
      return value;
    }
  }
  return undefined;
}

function isImageFile(file: File): boolean {
  if (ACCEPTED_IMAGE_TYPES.has(file.type)) return true;
  return IMAGE_EXTENSIONS.has(getFileExtension(file.name || ''));
}

function isForbiddenDocumentFile(file: File): boolean {
  const ext = getFileExtension(file.name || '');
  return Boolean(ext) && FORBIDDEN_DOCUMENT_EXTENSIONS.has(ext);
}

function isDocumentFile(file: File): boolean {
  if (isImageFile(file)) return false;
  return !isForbiddenDocumentFile(file);
}

/** Local absolute path when available (desktop native picker / Electron File.path). */
function getLocalFilePath(file: File | undefined, explicitPath?: string): string | undefined {
  if (typeof explicitPath === 'string' && explicitPath.trim()) {
    return explicitPath.trim();
  }
  if (!file) return undefined;
  const maybePath = (file as File & { path?: string }).path;
  if (typeof maybePath === 'string' && maybePath.trim()) {
    return maybePath.trim();
  }
  return undefined;
}

function isVideoFile(file: File): boolean {
  if (file.type.startsWith('video/')) return true;
  return VIDEO_EXTENSIONS.has(getFileExtension(file.name || ''));
}

function isAudioFile(file: File): boolean {
  if (file.type.startsWith('audio/')) return true;
  return AUDIO_EXTENSIONS.has(getFileExtension(file.name || ''));
}

/** Classify a picked file for routing to media.persist vs document.persist. */
function resolveAttachmentKind(file: File, designMode: boolean): AttachmentKind | null {
  if (isImageFile(file)) return 'image';
  if (designMode && isVideoFile(file)) return 'video';
  if (designMode && isAudioFile(file)) return 'audio';
  if (isForbiddenDocumentFile(file)) return null;
  return 'document';
}

function getMediaValidationError(file: File, t: TFunction, maxBytes: number): string | null {
  if (file.size > maxBytes) {
    return t('chat.inputAttachment.fileSizeExceeded', {
      name: file.name || t('chat.inputAttachment.unnamedFile'),
      limit: formatAttachmentSize(maxBytes),
    });
  }
  return null;
}

function getImageValidationError(file: File, t: TFunction): string | null {
  if (!isImageFile(file)) {
    return t('chat.inputAttachment.unsupportedFileType', { name: file.name || t('chat.inputAttachment.unnamedFile') });
  }
  return getMediaValidationError(file, t, MAX_IMAGE_BYTES);
}

function getAvValidationError(file: File, t: TFunction): string | null {
  if (!isVideoFile(file) && !isAudioFile(file)) {
    return t('chat.inputAttachment.unsupportedFileType', { name: file.name || t('chat.inputAttachment.unnamedFile') });
  }
  return getMediaValidationError(file, t, MAX_FILE_BYTES);
}

function clearAttachmentAlertTimers(timers: Map<string, number>): void {
  timers.forEach((timeoutId) => window.clearTimeout(timeoutId));
  timers.clear();
}

function getDocumentValidationError(
  file: File | undefined,
  t: TFunction,
  options?: { filename?: string; localPath?: string },
): string | null {
  const filename = options?.filename || file?.name || t('chat.inputAttachment.unnamedFile');
  const enterprise = isEnterprise();
  const maxBytes = enterprise ? ENTERPRISE_ATTACHMENT_MAX_BYTES : MAX_FILE_BYTES;
  if (file && !getLocalFilePath(file, options?.localPath) && file.size > maxBytes) {
    const limit = enterprise ? `${maxBytes / (1024 * 1024)} MiB` : formatAttachmentSize(maxBytes);
    return t('chat.inputAttachment.fileSizeExceeded', { name: filename, limit });
  }
  if (file && isForbiddenDocumentFile(file)) {
    return t('chat.inputAttachment.forbiddenFileType', { name: filename });
  }
  if (file && !isDocumentFile(file)) {
    return t('chat.inputAttachment.unsupportedFileType', { name: filename });
  }
  // 桌面端依赖本机绝对路径；浏览器端（Docker/远程，无服务器侧路径）由 base64 内容上传，
  // 因此没有本地路径时只要携带浏览器 File 即视为可上传。
  if (!getLocalFilePath(file, options?.localPath) && !file) {
    return t('chat.inputAttachment.localPathUnavailable', { name: filename });
  }
  return null;
}

function readBinaryFileAsBase64(file: File): Promise<Pick<AttachmentDraft, 'base64Data' | 'previewUrl'> | null> {
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === 'string' ? reader.result : '';
      const base64Data = result.includes(',') ? result.split(',')[1] : '';
      if (!base64Data) {
        resolve(null);
        return;
      }
      resolve({
        base64Data,
        previewUrl: ACCEPTED_IMAGE_TYPES.has(file.type) ? result : undefined,
      });
    };
    reader.onerror = () => resolve(null);
    reader.readAsDataURL(file);
  });
}

function readImageFile(file: File, t: TFunction): Promise<Pick<AttachmentDraft, 'base64Data' | 'previewUrl'> | null> {
  if (getImageValidationError(file, t)) {
    return Promise.resolve(null);
  }
  return readBinaryFileAsBase64(file);
}

function buildSubmitContent(
  text: string,
  attachments: AttachmentDraft[],
  language?: 'zh' | 'en',
): string {
  const docs = attachments.filter((item) => item.kind === 'document' && item.status === 'ready');
  if (!docs.length) {
    return text;
  }
  // Agent-facing @path refs only (stripped from chat bubble). No parse / no sidecar.
  // Paths may be missing on a brand-new session before persist; useWebSocket
  // rewrites this block after document.persist returns real paths.
  return withUploadDocumentBlock(
    text,
    docs.map((doc) => ({
      filename: doc.filename,
      path: pickString(doc.persistedMediaItem?.path),
      originalPath: pickString(doc.persistedMediaItem?.original_path, doc.persistedMediaItem?.path),
    })),
    language,
  );
}

// Switching to the welcome page unmounts InputArea, but the command keeps running.
// A single timestamp per session tracks both the input lock and elapsed time.
const useCompactStarts = create<ReadonlyMap<string, number>>(() => new Map());

export const InputArea = forwardRef<InputAreaHandle, InputAreaProps>(function InputArea(
  {
    onSubmit,
    onEnsureSession,
    onForkSession,
    onInputIntent,
    onEmptyComposerTab,
    suggestionPlaceholder,
    onPersistMedia,
    onPersistDocuments,
    onDiscardMedia,
    onInterrupt,
    onCancel,
    onSwitchMode,
    chatModeMenu,
    isProcessing,
    startingFirstConversation = false,
    autoFocusKey = null,
    onNavigateToSkills,
    onNavigateToAgents,
    onAgentGroupIdentityChange,
    permissionProfile,
    boundTeamPermission,
    pendingPermissionChange = false,
    permissionControlPending = false,
    enterprisePermission,
    enterprisePermissionUnknown = false,
    onEnterprisePermissionChange,
    onRetryEnterprisePermission,
    onSavePermission,
    ptcEnabled = DEFAULT_PTC_ENABLED,
    ptcRequiresFullAccess = true,
    onSetGoal,
    onPauseGoal,
    onResumeGoal,
    onRefreshGoal,
    onClearGoal,
    onDrainTaskQueueIfIdle,
    workContextActions,
    hasConversation = false,
  },
  ref,
) {
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const [speechError, setSpeechError] = useState('');
  const [isModeMenuOpen, setIsModeMenuOpen] = useState(false);
  const [attachments, setAttachments] = useState<AttachmentDraft[]>(() =>
    activeSessionId ? ((attachmentDraftsBySession.get(activeSessionId) as AttachmentDraft[] | undefined) ?? []) : [],
  );
  // 当前 `attachments` state 实际对应的 session（和 activeSessionId 分开追踪）：切换会话时
  // activeSessionId 在本次渲染就已经更新，但 attachments 还要等切换 session 的 effect 跑完
  // 才会重置成目标会话的草稿。切会话瞬间两者短暂不一致，谁依赖 attachments 做跨会话操作
  // （比如把它们注册成任务素材）都要先核对这个 ref，否则会把上一个会话的草稿误登记到新会话。
  const attachmentSessionIdRef = useRef(activeSessionId);
  // 系统文件选择器把文件交给浏览器之前不会触发 change；先展示准备态，
  // 避免选择确认后输入框长时间没有任何反馈（issue #6493）。
  const [isPreparingFiles, setIsPreparingFiles] = useState(false);
  const [attachmentAlerts, setAttachmentAlerts] = useState<AttachmentAlert[]>([]);
  const attachmentAlertTimersRef = useRef<Map<string, number>>(new Map());
  const [attachmentMenuId, setAttachmentMenuId] = useState<string | null>(null);
  const [attachmentMenuAnchor, setAttachmentMenuAnchor] = useState<DOMRect | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [workMenuOpen, setWorkMenuOpen] = useState<'project' | null>(null);
  const [workDialogOpen, setWorkDialogOpen] = useState(false);
  const [projectNameDraft, setProjectNameDraft] = useState('');
  const projectFolders = useProjectDirectories();
  const [projectDirError, setProjectDirError] = useState<string | null>(null);
  const [projectSearch, setProjectSearch] = useState('');
  const [menuDirection, setMenuDirection] = useState<'up' | 'down'>('up');
  const [agentPickerOpen, setAgentPickerOpen] = useState(false);
  const [groupRuntimeNotice, setGroupRuntimeNotice] = useState<string | null>(null);
  const [externalAgentSwitchNotice, setExternalAgentSwitchNotice] = useState<string | null>(null);
  const [agentPickerQuery, setAgentPickerQuery] = useState('');
  const [pickerTab, setPickerTab] = useState<'agent' | 'group'>('agent');
  const { tooltip: agentTooltipNode, handlers: agentTooltipHandlers } = useAdaptiveTooltip({ offsetX: -50 });
  const { tooltip: attachTooltipNode, handlers: attachTooltipHandlers } = useAdaptiveTooltip({ placement: 'top' });
  const { tooltip: uploadLimitsTooltipNode, handlers: uploadLimitsTooltipHandlers } = useAdaptiveTooltip({
    placement: 'right',
    multiline: true,
  });
  const { tooltip: micTooltipNode, handlers: micTooltipHandlers } = useAdaptiveTooltip();
  const { tooltip: sendTooltipNode, handlers: sendTooltipHandlers } = useAdaptiveTooltip();
  const { tooltip: workClearTooltipNode, handlers: workClearTooltipHandlers } = useAdaptiveTooltip({
    placement: 'top',
  });
  const workTriggerRef = useRef<HTMLButtonElement>(null);
  const { tooltip: workTriggerTooltipNode, handlers: workTriggerTooltipHandlers } = useAdaptiveTooltip({
    placement: 'top',
  });
  const [hoveredOptionDesc, setHoveredOptionDesc] = useState<string | null>(null);
  const [hoveredOptionRect, setHoveredOptionRect] = useState<DOMRect | null>(null);
  // 初始值从共享目录缓存播种：详情页"使用/快捷输入"跳转过来时，tag 首帧就能解析出
  // displayName/头像，而不是先显示原始 runtimePackageName、等目录请求回来再跳变。
  const [agentOptions, setAgentOptions] = useState<AgentCatalogItem[]>(
    () => useAgentCatalogStore.getState().catalog ?? [],
  );
  const [agentOptionsStatus, setAgentOptionsStatus] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');
  const [agentPodNotice, setAgentPodNotice] = useState<'starting' | 'timeout' | null>(null);
  const agentManagementClient = useMemo(() => createAgentManagementClient(), []);
  const [groupOptions, setGroupOptions] = useState<AgentGroupCatalogItem[]>(
    () => [getSelectedAgentGroup()].filter((group): group is AgentGroupCatalogItem => group !== null),
  );
  const [groupOptionsStatus, setGroupOptionsStatus] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');
  const [failedGroupAvatarIds, setFailedGroupAvatarIds] = useState<ReadonlySet<string>>(() => new Set());
  const groupManagementClient = useMemo(() => createAgentGroupManagementClient(), []);

  useEffect(() => {
    if (!projectDirError || workDialogOpen) return;
    const timeoutId = window.setTimeout(() => setProjectDirError(null), 3000);
    return () => window.clearTimeout(timeoutId);
  }, [projectDirError, workDialogOpen]);

  // bugfix 2026092201 bug001 子问题 1：覆盖已有目标时改用自定义弹窗（OverwriteGoalConfirmModal）
  // 取代 window.confirm。confirmGoalOverwrite 把参数存进这个 state、返回一个等按钮点击才
  // resolve 的 Promise；两处需要"确认覆盖"的调用点（handleSubmit 整行提交 / 建议菜单选中后
  // 立即执行）都改用同一个 useCallback，不再各自内联 window.confirm。
  const [goalOverwriteRequest, setGoalOverwriteRequest] = useState<{
    currentObjective: string;
    requestedObjective: string;
    resolve: (confirmed: boolean) => void;
  } | null>(null);
  const confirmGoalOverwrite = useCallback(
    (currentObjective: string, requestedObjective: string) =>
      new Promise<boolean>((resolve) => {
        setGoalOverwriteRequest({ currentObjective, requestedObjective, resolve });
      }),
    [],
  );

  const [composerSuggestion, setComposerSuggestion] = useState<ComposerSuggestionState | null>(null);
  const [composerSuggestionIndex, setComposerSuggestionIndex] = useState(0);
  const [composerSuggestionNavigationMode, setComposerSuggestionNavigationMode] = useState<'keyboard' | 'pointer'>(
    'pointer',
  );
  const [slashCommands, setSlashCommands] = useState<SlashCommandMeta[]>([]);
  const [slashSkills, setSlashSkills] = useState<InputAreaSkillItem[]>([]);
  const [slashCatalogLoading, setSlashCatalogLoading] = useState(false);
  const [slashCatalogLoaded, setSlashCatalogLoaded] = useState(false);
  const slashCatalogRequestIdRef = useRef(0);
  const slashCatalogAbortRef = useRef<AbortController | null>(null);
  const slashCatalogInFlightRef = useRef(false);
  const [modeMenuAnchor, setModeMenuAnchor] = useState<DOMRect | null>(null);
  const [attachMenuOpen, setAttachMenuOpen] = useState(false);
  const [attachMenuAnchor, setAttachMenuAnchor] = useState<DOMRect | null>(null);
  // 默认下弹（这是本轮"扩展"需求里明确要的方向），但会话有消息、输入框沉到视口底部时，"+"按钮
  // 本身已经贴近视口下边缘，下弹会把整个菜单渲染到可视区域外面、用户点了完全没反应——2026-08-18
  // 用户报告的严重 bug。这里补上跟同文件里 modeMenu/model-selector 菜单一致的"空间不够就翻上去"
  // 兜底逻辑，只在下方空间不够时才翻上，正常情况仍然默认下弹。
  const [attachMenuDirection, setAttachMenuDirection] = useState<'up' | 'down'>('down');
  const [extensionPanelOpen, setExtensionPanelOpen] = useState(false);
  const [skillPanelOpen, setSkillPanelOpen] = useState(false);
  const [swarmflowConfigPanelOpen, setSwarmflowConfigPanelOpen] = useState(false);
  const [swarmflowConfigAnchor, setSwarmflowConfigAnchor] = useState<DOMRect | null>(null);
  const inputRef = useRef<HTMLDivElement>(null);
  const insertSkillChipRef = useRef<(skillName: string) => void>(() => undefined);
  /** 保存技能插入前的光标位置，用于在光标处插入 chip */
  const savedRangeRef = useRef<Range | null>(null);
  const modeMenuRef = useRef<HTMLDivElement>(null);
  const workMenuRef = useRef<HTMLDivElement>(null);
  const modeMenuPortalRef = useRef<HTMLDivElement>(null);
  const attachMenuRef = useRef<HTMLDivElement>(null);
  const attachMenuPortalRef = useRef<HTMLDivElement>(null);
  const extensionPanelRef = useRef<HTMLDivElement>(null);
  const composerFrameRef = useRef<HTMLDivElement>(null);
  const composerSuggestionMenuRef = useRef<HTMLDivElement>(null);
  // Floating presentation launchers anchored to the bottom-right corner must
  // move before they cover the send button and model picker.
  usePresentationLauncherObstacle(composerFrameRef);
  const designLandingGateRef = useRef(false);
  const [checkingDesignModels, setCheckingDesignModels] = useState(false);
  const skillPanelRef = useRef<HTMLDivElement>(null);
  const swarmflowConfigBtnRef = useRef<HTMLButtonElement>(null);
  const swarmflowConfigPanelRef = useRef<HTMLDivElement>(null);
  const attachmentMenuTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const attachmentMenuOpenedByLongPressRef = useRef(false);
  const isComposingRef = useRef(false);
  const { t, i18n } = useTranslation();
  const organizationEnabled = useTeamOrganizationUiEnabled();
  const organizationTeamUnavailable = useTeamSelectorStore((s) => {
    if (!organizationEnabled || !activeSessionId) return false;
    const runtime = s.runtimes[activeSessionId];
    return runtime?.teams.find((team) => team.team_id === runtime.selectedTeamId)?.available === false;
  });
  const agentGroupUnavailable = useChatStore(
    (s) => s.runtimes[activeSessionId ?? '']?.agentGroupUnavailable ?? false,
  );
  const conversationId = useOrganizationConversationKey(activeSessionId);
  const hasPendingQuestion = Boolean(useQuestionConversation(activeSessionId, conversationId).pending);
  const compactStartedAt = useCompactStarts((starts) => resolveCompactStartedAt(starts, activeSessionId));
  const isCompactRunning = compactStartedAt !== undefined;
  const compactElapsedSeconds = useElapsedSeconds(compactStartedAt, isCompactRunning);
  // 并行场景：一个 agent 等人工、其它 agent 还在跑时开放输入以便 supplement，故要
  // pendingQuestion 且无 running agent 才锁（而不是有 pendingQuestion 即锁）。
  const hasRunningAgent = useSessionStore((s) => {
    const runs = s.runtimes[activeSessionId ?? '']?.workflowRuns ?? [];
    return runs.some((run) => run.phases?.some((phase) => phase.agents?.some((agent) => agent.status === 'running')));
  });
  const workMode = useWorkspaceStore((state) => state.workMode);
  // Design mode uses the shared landing composer. The first
  // prompt is a one-shot compose: no abort, and no second prompt while it runs.
  const isDesignLanding = workMode === 'design' && activeSessionId === NEW_CONVERSATION_ID;
  const landingSubmitting = (isDesignLanding && (checkingDesignModels || isProcessing)) || startingFirstConversation;
  const submittingSessionsRef = useRef(new Set<string>());
  const [submittingSessions, setSubmittingSessions] = useState<ReadonlySet<string>>(new Set());
  const composerDisabled =
    submittingSessions.has(activeSessionId ?? NEW_CONVERSATION_ID) ||
    agentGroupUnavailable ||
    organizationTeamUnavailable ||
    isCompactRunning ||
    (hasPendingQuestion && !hasRunningAgent) ||
    landingSubmitting;

  useEffect(() => {
    if (!landingSubmitting) return;
    setAttachMenuOpen(false);
    setAgentPickerOpen(false);
    setExtensionPanelOpen(false);
    setSkillPanelOpen(false);
  }, [landingSubmitting]);
  const mode = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.mode ?? 'agent');
  const selectedAgentId = useSessionStore((s) => {
    const runtime = s.runtimes[activeSessionId ?? ''];
    if (runtime?.mode !== 'agent') return null;
    const intent = runtime.agentSelectionIntent;
    return intent?.kind === 'select' ? intent.id : null;
  });
  const setAgentSelectionIntent = useSessionStore((s) => s.setAgentSelectionIntent);
  const setAgentGroupSelectionIntent = useSessionStore((s) => s.setAgentGroupSelectionIntent);
  const clearAgentGroupSelectionIntent = useSessionStore((s) => s.clearAgentGroupSelectionIntent);
  const clearSelectedSkills = useSessionStore((s) => s.clearSelectedSkills);
  const selectedAgent = agentOptions.find((item) => isSameAgentOption(item, selectedAgentId)) ?? null;
  const installedAgentOptions = useMemo(
    () =>
      agentOptions.filter((item) => item.installed && item.connectionState === 'connected' && item.enabled !== false),
    [agentOptions],
  );
  const filteredAgentOptions = useMemo(() => {
    const query = agentPickerQuery.trim().toLocaleLowerCase();
    if (!query) return installedAgentOptions;
    return installedAgentOptions.filter((item) =>
      `${item.displayName} ${item.description} ${item.category}`.toLocaleLowerCase().includes(query),
    );
  }, [agentPickerQuery, installedAgentOptions]);
  const selectedGroupId = useSessionStore((s) => {
    const runtime = s.runtimes[activeSessionId ?? ''];
    if (runtime?.mode !== 'team') return null;
    if (runtime.agentGroupBinding?.trim()) return runtime.agentGroupBinding.trim();
    if (activeSessionId !== NEW_CONVERSATION_ID && !runtime.agentGroupBindingPending?.trim()) return null;
    const intent = runtime.agentGroupSelectionIntent;
    return intent?.kind === 'select' ? intent.id : null;
  });
  const organizationUiEnabled = useTeamOrganizationUiEnabled();
  const organizationTeam = useTeamSelectorStore((s) => {
    if (!organizationUiEnabled || !activeSessionId) return undefined;
    const runtime = s.runtimes[activeSessionId];
    return runtime?.teams.find((team) => team.team_id === runtime.selectedTeamId && team.organization_id);
  });
  const agentGroupBinding = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.agentGroupBinding ?? null);
  const agentGroupBindingPending = useSessionStore(
    (s) => s.runtimes[activeSessionId ?? '']?.agentGroupBindingPending ?? null,
  );
  const agentGroupLocked = Boolean(agentGroupBinding || agentGroupBindingPending);
  const selectedGroup = groupOptions.find((item) => item.name === selectedGroupId || item.id === selectedGroupId) ?? null;
  const displayedGroupId = organizationTeam ? organizationTeam.agent_group_name?.trim() || null : selectedGroupId;
  const groupSnapshot = useSessionStore((s) => s.runtimes[conversationId]?.teamGroupIdentity ?? null);
  const catalogGroup = useMemo(
    () => (organizationTeam ? resolveOrganizationTeamIdentity(organizationTeam, groupOptions) : selectedGroup),
    [organizationTeam, groupOptions, selectedGroup],
  );
  const displayedGroup = catalogGroup ?? (
    groupSnapshot && (groupSnapshot.name === displayedGroupId || groupSnapshot.id === displayedGroupId)
      ? groupSnapshot
      : null
  );
  const displayedGroupName = resolveTeamGroupDisplayName(displayedGroup, i18n.language) || displayedGroupId;
  const organizationGroupCatalogNeeded = Boolean(organizationTeam?.agent_group_name);
  const installedGroupOptions = useMemo(
    () => groupOptions.filter((item) => item.installed && item.capabilities.canUse),
    [groupOptions],
  );
  const filteredGroupOptions = useMemo(() => {
    const query = agentPickerQuery.trim().toLocaleLowerCase();
    if (!query) return installedGroupOptions;
    return installedGroupOptions.filter((item) =>
      `${item.displayName} ${item.description} ${item.category} ${item.tags.map((tag) => tag.label).join(' ')}`
        .toLocaleLowerCase()
        .includes(query),
    );
  }, [agentPickerQuery, installedGroupOptions]);

  useEffect(() => {
    if (!onAgentGroupIdentityChange) return;
    // 卸载后的已绑定专家团不再出现在本地目录，但历史消息仍需要使用
    // 原来的本地化展示名；只有确实没有选中专家团时才清空会话身份。
    if (displayedGroup) {
      onAgentGroupIdentityChange(displayedGroup);
    } else if (!displayedGroupId) {
      onAgentGroupIdentityChange(null);
    }
  }, [onAgentGroupIdentityChange, displayedGroup, displayedGroupId]);

  useEffect(() => {
    if (!activeSessionId || (pickerTab !== 'agent' && !selectedAgentId) || (!agentPickerOpen && !selectedAgentId))
      return;
    let cancelled = false;
    setAgentOptionsStatus('loading');
    setAgentPodNotice(null);
    void agentManagementClient
      .listCatalog({
        filter: 'mine',
        onPodStarting: () => {
          if (!cancelled) setAgentPodNotice('starting');
        },
      })
      .then((items) => {
        if (cancelled) return;
        const selectedItem = selectedAgentId ? items.find((item) => isSameAgentOption(item, selectedAgentId)) : null;
        // 'connecting' 是连接器建立中的瞬态，随后大概率回到 'connected'；用它清空选择
        // 会造成刚选上的专家 tag 过一会儿自己消失。filter:'mine' 下已选专家可能不在
        // 列表内，查不到时保留选择；仅在明确禁用或已断连（含连接失败）时清。
        if (
          selectedItem &&
          (selectedItem.enabled === false ||
            (selectedItem.connectionState !== 'connected' && selectedItem.connectionState !== 'connecting'))
        ) {
          setAgentSelectionIntent(activeSessionId, { kind: 'clear' });
        }
        setAgentOptions(items);
        seedAgentCatalog(items);
        setAgentPodNotice(null);
        setAgentOptionsStatus('success');
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        const code = error && typeof error === 'object' && 'code' in error ? String((error as { code?: unknown }).code ?? '') : '';
        setAgentPodNotice(code === 'pod_start_timeout' ? 'timeout' : null);
        setAgentOptionsStatus('error');
      });
    return () => {
      cancelled = true;
    };
  }, [activeSessionId, agentManagementClient, agentPickerOpen, pickerTab, selectedAgentId]);

  useEffect(() => {
    if (
      !activeSessionId ||
      (!agentPickerOpen && !selectedGroupId && !organizationGroupCatalogNeeded) ||
      (pickerTab !== 'group' && !selectedGroupId && !organizationGroupCatalogNeeded)
    )
      return;
    let cancelled = false;
    setGroupOptionsStatus('loading');
    void groupManagementClient
      .listGroups(organizationUiEnabled && mode === 'team'
        ? { filter: 'local', purpose: 'organization', session_id: activeSessionId }
        : { filter: 'local' })
      .then((items) => {
        if (cancelled) return;
        setGroupOptions(items);
        setGroupOptionsStatus('success');
      })
      .catch(() => {
        if (!cancelled) setGroupOptionsStatus('error');
      });
    return () => {
      cancelled = true;
    };
  }, [activeSessionId, agentPickerOpen, groupManagementClient, pickerTab, selectedGroupId,
    organizationGroupCatalogNeeded, organizationUiEnabled, mode]);

  useEffect(() => {
    if (attachMenuOpen) return;
    setAgentPickerOpen(false);
    setAgentPickerQuery('');
    setPickerTab('agent');
  }, [attachMenuOpen]);
  const conversationIsPaused = useChatStore((s) => s.runtimes[conversationId]?.isPaused ?? false);
  const organizationIsProcessing = useOrganizationProcessing(activeSessionId);
  const isPaused = conversationIsPaused;
  const ownerOrganizationIsProcessing = conversationId === activeSessionId && organizationIsProcessing;
  const queuePaused = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.queuePaused ?? false);
  const modeSwitchPending = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.modeSwitchPending ?? false);
  const isLoadingHistory = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.isLoadingHistory ?? false);
  const inputValue = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.inputValue ?? '');
  const evolutionStatus = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.evolutionStatus ?? null);
  const selectedSkills = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.selectedSkills ?? EMPTY_SKILLS);
  const teamMembers = useSessionStore(
    (s) => s.runtimes[conversationId]?.teamMembers ?? EMPTY_TEAM_MEMBERS,
  ) as InputAreaTeamMember[];
  const currentSession = useSessionStore((s) => s.currentSession);
  const activeSession = useSessionStore((s) => {
    if (!activeSessionId || activeSessionId === NEW_CONVERSATION_ID) return null;
    if (s.currentSession?.session_id === activeSessionId) return s.currentSession;
    return s.sessions.find((session) => session.session_id === activeSessionId) ?? null;
  });
  const canPersistAttachments = Boolean(activeSessionId && activeSessionId !== NEW_CONVERSATION_ID);
  const { projects, selectedProject, setSelectedProject, createProject } = useWorkspaceStore();
  const loadedMsgLen = useChatStore((s) => s.runtimes[activeSessionId ?? '']?.messages?.length ?? 0);
  const hasHistory = (currentSession?.message_count ?? 0) > 0 || loadedMsgLen > 0;
  const externalAgentSwitchBlocked = Boolean(
    activeSessionId && activeSessionId !== NEW_CONVERSATION_ID && hasHistory,
  );

  useEffect(() => {
    if (!externalAgentSwitchNotice) return;
    const timer = window.setTimeout(() => setExternalAgentSwitchNotice(null), 4000);
    return () => window.clearTimeout(timer);
  }, [externalAgentSwitchNotice]);
  const goalArmed = useGoalStore((s) => s.runtimes[activeSessionId ?? '']?.armed ?? false);
  const currentGoal = useGoalStore((s) => s.runtimes[activeSessionId ?? '']?.goal ?? null);
  // 目标 active 时普通发送改走排队，而不是文档 §5.1 原定的 input_mode:'steer' 实时插话——
  // 用户明确要求改成这个语义（steer 目前收不到任何反馈，体验上等同于消息发出去石沉大海，
  // 见 backend-requests.md #1）。走排队后消息复用现有的通用队列机制，行为和普通排队一致。
  const isGoalActive = currentGoal?.status === 'active';
  // 未完成目标：active/paused/blocked 都算，只有 completed（或没有目标）才能再设新目标
  const hasUnfinishedGoal = isUnfinishedGoal(currentGoal);
  const isInterruptible = isProcessing || isPaused || isGoalActive;
  const permissionChangeWaitsForIdle = pendingPermissionChange && (isInterruptible || queuePaused || goalArmed);
  const isAgentMode = mode === 'agent';
  const isTeamMode = mode === 'team';
  // App editing creates a real session before the first prompt builds the team.
  const canConfigureTeam = activeSessionId === NEW_CONVERSATION_ID || (
    isTeamMode && activeSession?.message_count === 0 && loadedMsgLen === 0 &&
    !activeSession.team_name && !activeSession.cron_id && !activeSession.agent_group_name &&
    !organizationTeam && !isProcessing && !boundTeamPermission
  );
  // 空闲的集群会话（含定时任务的执行会话）可以为下一轮选择模型。
  const teamModelSwitchable = Boolean(
    isTeamMode && hasHistory && (!organizationTeam || organizationTeam.is_owner),
  );
  // 集群模式下 leader 或任一成员在执行时不能切换模型。只看 isProcessing 不够：
  // leader 重试耗尽后它就是 false，而成员可能还在执行。
  const teamAgentsExecuting = useSessionStore((s) => {
    // Acknowledged pause can arrive before the final member status events.
    if (isPaused) return false;
    const teamRuntime = s.runtimes[activeSessionId ?? ''];
    return teamRuntime?.mode === 'team' && isTeamExecuting(teamRuntime.teamLeader, teamRuntime.teamMembers);
  });
  const supportsChatModelSelection = isAgentMode || canConfigureTeam || teamModelSwitchable;
  const chatModelSelectorDisabled =
    !supportsChatModelSelection || isProcessing || composerDisabled || teamAgentsExecuting;
  const showTeamPermissionStatus = isTeamMode && (workMode === 'work' || workMode === 'code') && !organizationTeam;
  const isPtcMode = mode === 'ptc';
  const { choices: modeOptions, current: currentMode } = chatModeOptions(
    mode,
    ptcEnabled,
    chatModeMenu,
    t,
    i18n.resolvedLanguage ?? i18n.language,
  );
  const ptcDisabledReadOnly = isPtcMode && !ptcEnabled;
  const ptcNeedsFullAccess =
    isPtcMode && ptcEnabled && ptcRequiresFullAccess && permissionProfile !== 'full_access';
  const enterprise = isEnterprise();
  const teamSessionLive = useSyncExternalStore(
    subscribeTeamSessionLive,
    getTeamSessionLive,
    getTeamSessionLive,
  );
  const teamLiveReady = !isTeamMode || teamFollowUpLiveReady(
    enterprise,
    activeSessionId,
    teamSessionLive,
    NEW_CONVERSATION_ID,
  );
  // A conversation with history changes mode in place via mode.set (personal edition over WebSocket).
  const transport = getWebTransport();
  const inPlaceModeSwitchAllowed = allowsInPlaceModeSwitch({ enterprise, transport });
  const httpReadOnly = activeSessionId !== NEW_CONVERSATION_ID && !supportsSessionPermissionControl(enterprise, transport);
  // Upstream no longer locks enterprise outright: a conversation without history picks its mode
  // locally. In-place switching stays personal-only, so enterprise locks as soon as history exists.
  const modeLocked = isProcessing || modeSwitchPending || (hasHistory && !inPlaceModeSwitchAllowed);
  const [teamQuotaHint, setTeamQuotaHint] = useState('');
  const [teamCreateBlocked, setTeamCreateBlocked] = useState(false);

  useEffect(() => {
    if (!enterprise || !isTeamMode || activeSessionId !== NEW_CONVERSATION_ID) {
      setTeamQuotaHint('');
      setTeamCreateBlocked(false);
      return;
    }
    let cancelled = false;
    void getTeamQuota()
      .then((quota) => {
        if (cancelled) return;
        const orgLimit = quota.org?.limit ?? 0;
        const orgUsed = quota.org?.used ?? 0;
        if (orgLimit > 0 && orgUsed >= orgLimit) {
          setTeamQuotaHint(t('teams.createOrgFull', { limit: orgLimit }));
          setTeamCreateBlocked(true);
          return;
        }
        const userLimit = quota.teams.limit;
        const userUsed = quota.teams.used;
        if (userLimit > 0 && userUsed >= userLimit) {
          setTeamQuotaHint(t('teams.createUserFull', { limit: userLimit }));
          setTeamCreateBlocked(true);
          return;
        }
        // 用户面仅展示用户配额用量；组织配额只保留拦截行为，不做常驻展示（D-20261225-1743）。
        setTeamQuotaHint(
          t('teams.quota', {
            used: userUsed,
            // INT32_MAX = 不限制：用户面显示文案而非数字（D-20261225-1743）。
            limit: userLimit === TEAM_QUOTA_INT32_MAX ? t('teams.unlimited') : userLimit,
          }),
        );
        setTeamCreateBlocked(false);
      })
      .catch(() => {
        if (cancelled) return;
        setTeamQuotaHint(t('teams.quotaUnavailable'));
        setTeamCreateBlocked(false);
      });
    return () => {
      cancelled = true;
    };
  }, [enterprise, isTeamMode, activeSessionId, t]);
  const isAutoHarnessMode = mode === 'auto_harness';
  const existingTeamGroupSelectionDisabled = Boolean(
    isTeamMode && activeSessionId !== NEW_CONVERSATION_ID && !agentGroupBinding && !agentGroupBindingPending,
  );
  const agentGroupPickerLocked = agentGroupLocked || existingTeamGroupSelectionDisabled;
  const teamGroupSelectionActive = isTeamMode && Boolean(selectedGroupId);
  const teamSkillSelectionActive = isTeamMode && selectedSkills.length > 0;
  const agentSelectionDisabled = isTeamMode;
  const agentGroupSelectionDisabled = isAgentMode || (!organizationUiEnabled && agentGroupPickerLocked) || teamSkillSelectionActive;

  useEffect(() => {
    if (!isTeamMode && !isAgentMode) return;
    setAgentPickerOpen(false);
    setAgentPickerQuery('');
    setPickerTab(isTeamMode ? 'group' : 'agent');
  }, [isAgentMode, isTeamMode]);

  const isWorkContextLocked = Boolean(activeSessionId && activeSessionId !== NEW_CONVERSATION_ID);
  const showWorkContextRow = !enterprise && activeSessionId === NEW_CONVERSATION_ID;
  /** Goal 入口是否适用于当前上下文（agent 模式 + 已接入 onSetGoal，如欢迎页新会话就不适用） */
  const canUseGoalMenu = !enterprise && isAgentMode && Boolean(onSetGoal);
  // bugfix 2026092201 bug001 第2轮修订：原来只跟 armed 挂钩（发送后 armed 变 false 就消失，
  // 理由是"目标是否存在"已由 GoalBar 覆盖，工具栏不需要重复常驻）。但这样一来目标在真正执行
  // 期间（armed 已经变 false、hasUnfinishedGoal 才是 true）这个 tag 会凭空消失，跟 Plan 的
  // tag（跟 planActive 走、整个执行期间常驻）体验不一致，用户测试后明确要求对齐 Plan——所以
  // 改成跟"+"菜单开关的 `goalChecked` 同一个公式：武装中或者真有未完成目标都要显示，关闭按钮
  // 会在下面按 evaluateGoalArm 的"关闭方向"结果做忙态保护，不会出现"tag 一直在、点了却把执行
  // 中的目标误关掉"的问题。
  const goalTagVisible = canUseGoalMenu && (goalArmed || hasUnfinishedGoal);
  // Plan 是持续开关（不是 Goal 那种"下一条消息生效"的过渡态）：打开后一直用
  // agent.plan 发送，直到用户点叉或后端推 plan.mode_exited。
  // 和 Goal 一样只对单 agent 开放，集群模式不提供 Plan 入口。
  const planActive = usePlanStore((s) => s.runtimes[activeSessionId ?? '']?.active ?? false);
  // 个人上下文：agent 加载开关（总开关联动）。总开关关闭时整个菜单项隐藏；开启时默认打开，可单独控制。
  const isConnected = useSessionStore((s) => s.isConnected);
  const selectedModelSelection = useSessionStore(
    (s) => s.runtimes[activeSessionId ?? '']?.selectedModelSelection ?? null,
  );
  const switchingSingleTeamModel =
    teamModelSwitchable && !canConfigureTeam && selectedModelSelection?.type !== 'model_group';
  const moaModelEnabled = useSessionStore(
    (s) => s.runtimes[activeSessionId ?? '']?.moaModelEnabled ?? true,
  );
  const modelGroupMoaVisible = isModelGroupMoaToggleVisible({
    mode,
    selectedModelSelection,
    cronId: activeSession?.cron_id,
  });
  const moaModelToggleDisabled = isProcessing || modeSwitchPending;
  const toggleMoaModel = (next: boolean) => {
    if (!activeSessionId || moaModelToggleDisabled || !selectedModelSelection
      || selectedModelSelection.type !== 'model_group') return;
    void setConversationMoaModelEnabled(activeSessionId, selectedModelSelection, next).catch((error) => {
      console.warn('Failed to update MoA model setting:', error);
    });
  };
  const personalContextMasterEnabled = usePersonalContextStore(
    (s) => s.config.master_enabled ?? (s.config.collection_enabled || s.config.agent_use_enabled),
  );
  // Reactive selectors for swarmflow state. Using getState() inside render IIFEs
  // does not subscribe the component to store changes, leaving the Switch/UI stale
  // when swarmflow is toggled off.
  const swarmflowActive = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.enableSwarmflow ?? false);
  const swarmflowBudget = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.swarmflowBudget ?? null);
  const swarmflowBudgetCap = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.swarmflowBudgetCap ?? null);
  // 企业门禁：企业禁止（未下发策略）时整个入口不渲染（见附件菜单项条件）。
  // !swarmflowAllowed 同时保留在置灰锁里：预算配置浮层的写入点全部经
  // swarmflowToggleDisabled 检查，浮层在门禁翻转前已打开的窗口仍要挡写入，
  // 否则用户可在 denied 态把 enable 拨成 true 并固化 touched（前后端撕裂）。
  // allowed 缺省放行保证个人版入口不变。
  const swarmflowAllowed = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.swarmflowAllowed ?? true);
  // 进入真实会话后开关只读：仅新建对话页可修改，真实会话可查看不可改
  const swarmflowSessionFrozen = activeSessionId !== NEW_CONVERSATION_ID && hasHistory;
  const swarmflowToggleDisabled = isProcessing || swarmflowSessionFrozen || !swarmflowAllowed;
  // 会话级调度模式：实验开关「调度模式」打开才展示；团队按首条消息建好后不可再改，
  // 与 swarmflow 开关同一把锁（仅新建对话页可拨）。
  const teamScheduledDispatchEnabled = useTeamScheduledDispatchEnabled();
  // 集群模式「会话控制」：决定“+”菜单里各会话级团队选项是否出现。
  const gitIdentityOptionEnabled = useTeamSessionOptionEnabled('gitIdentity');
  const leaderHarnessOptionEnabled = useTeamSessionOptionEnabled('leaderHarness');
  const hittOptionEnabled = useTeamSessionOptionEnabled('hitt');
  const sessionTeamDispatchMode = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamDispatchMode);
  const teamDispatchScheduled = resolveTeamDispatchMode(sessionTeamDispatchMode) === 'scheduled';
  // Metadata can count the first user message before team.runtime_ready binds the profile.
  // Only a binding locks the editor, so keep this display fallback separate.
  const firstTeamPermission = useSessionStore((s) => {
    if (
      !showTeamPermissionStatus || httpReadOnly || !isProcessing || teamDispatchScheduled || planActive ||
      !activeSession || (activeSession.message_count !== 0 && activeSession.message_count !== 1) ||
      activeSession.team_name || activeSession.cron_id || activeSession.agent_group_name
    ) return null;
    const selection = s.runtimes[activeSession.session_id]?.permissionSelection;
    return selection && !selection.bound_team_name ? selection.profile : null;
  });
  // 调度模式/启动即建队与 swarmflow 相互独立（后端解析也无耦合），只共享
  // 「忙态 + 建队后冻结」这把锁；swarmflow 的企业门禁走入口隐藏（菜单项
  // 渲染条件），不通过置灰锁表达，也不外溢到这两个开关。
  const teamDispatchToggleDisabled = isProcessing || swarmflowSessionFrozen;
  // 置灰原因二分，冻结优先：建队冻结是永久的，会话进行中只是暂时的，两者同时
  // 成立时报忙态会骗用户白等（团队活着期间常驻忙态，几乎永远轮不到冻结文案）。
  // 与调度模式的 readonlyHint 同一做法，也与计划开关取 planModeGate 的 reason 对齐。
  // 企业门禁不在这里报禁用原因：allowed=false 时入口整个隐藏，轮不到文案。
  const swarmflowDisabledHint = swarmflowSessionFrozen
    ? 'swarmflow.readonlyHint'
    : 'swarmflow.closeTagDisabled';
  // 调度模式的子开关「启动即建队」（F_122）：只在调度模式打开时展示，同一把锁。
  const sessionTeamBootstrapMode = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamBootstrapMode);
  const teamBootstrapFramework = resolveTeamBootstrapMode(sessionTeamBootstrapMode) === 'framework';
  const setTeamDispatchScheduled = (next: boolean) => {
    if (!activeSessionId || teamDispatchToggleDisabled) return;
    const store = useSessionStore.getState();
    store.setTeamDispatchMode(activeSessionId, next ? 'scheduled' : 'autonomous');
    // 关掉调度模式时子开关一并复位：framework 只在 scheduled 下合法。
    if (!next) store.setTeamBootstrapMode(activeSessionId, 'leader');
  };
  const setTeamBootstrapFramework = (next: boolean) => {
    if (!activeSessionId || teamDispatchToggleDisabled) return;
    useSessionStore.getState().setTeamBootstrapMode(activeSessionId, next ? 'framework' : 'leader');
  };
  // 人类成员（HITT）开关：团队按首条消息建好后不可再改，与调度模式同一把锁。
  const sessionTeamEnableHitt = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamEnableHitt);
  const teamEnableHitt = resolveTeamEnableHitt(sessionTeamEnableHitt);
  const setTeamEnableHitt = (next: boolean) => {
    if (!activeSessionId || teamDispatchToggleDisabled) return;
    useSessionStore.getState().setTeamEnableHitt(activeSessionId, next);
  };
  // Leader harness（Jiuwen / Claude / Codex）：团队按首条消息建好后固定，与调度模式同一把锁。
  // 运行中的 Leader 不会被换到另一个 harness，要换需新建对话。
  const teamLeaderHarnessConfig = useTeamLeaderHarnessConfig();
  const sessionTeamLeaderHarness = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamLeaderHarness);
  const teamLeaderHarness = resolveTeamLeaderHarness(sessionTeamLeaderHarness, teamLeaderHarnessConfig);
  const setTeamLeaderHarness = (next: TeamLeaderHarness) => {
    if (!activeSessionId || teamDispatchToggleDisabled) return;
    useSessionStore.getState().setTeamLeaderHarness(activeSessionId, next);
  };
  const canUsePlanMenu = !enterprise && supportsPlanMode(mode);
  const planTagVisible = canUsePlanMenu && planActive;
  // 永续会话标记：只对真实会话展示（/persist 创建或后端会话列表带 persist_session 的会话），
  // 欢迎页在 session.create 之前没有可展示的持久化状态。
  const persistSessionActive = useSessionStore(
    (s) => s.runtimes[activeSessionId ?? '']?.persistSession ?? false,
  );
  const persistTagVisible = Boolean(
    activeSessionId && activeSessionId !== NEW_CONVERSATION_ID && persistSessionActive,
  );

  const mentionableMembers = useMemo(() => {
    return teamMembers
      .filter((member) => {
        const id = member.member_id?.trim();
        // 离队 / 退役中的成员接不到消息，@ 出去也没人接。
        return id && id !== 'user' && isReachableTeamMemberStatus(member.status);
      })
      .map((member) => ({
        id: member.member_id,
        label: member.name || member.member_id,
        status: member.status || '',
      }));
  }, [teamMembers]);

  // 任务素材：和团队成员一起出现在 @ 候选里（名称就是引用名）。已经登记到后端的（sessionAssets）
  // 之外，这条消息里刚选好、还没来得及走完"落盘 -> 注册"往返的附件（欢迎页第一条消息尤其如此，
  // 那时候还没有 session_id，注册无从谈起）也按同样的默认命名规则加进候选，不用等注册完才能 @。
  const commandDescriptionLanguage = i18n.resolvedLanguage ?? i18n.language;
  const sessionAssets = useSessionAssetsStore(selectSessionAssets(activeSessionId));
  const sessionAssetsRef = useRef(sessionAssets);
  sessionAssetsRef.current = sessionAssets;
  // 已经登记到后端的素材只有文件系统绝对路径，浏览器没法直接当图片 src 加载；如果这个素材
  // 恰好还挂在本地的附件卡片上（刚上传完，最常见的情况），就借它现成的本地预览图，而不是干脆
  // 不显示缩略图——不能不假思索地借团队成员那套"按 id 生成"的头像，那和文件内容毫无关系。
  const previewUrlByPath = useMemo(() => {
    const map = new Map<string, string>();
    for (const attachment of attachments) {
      const path = pickString(attachment.persistedMediaItem?.path);
      if (path && attachment.previewUrl) map.set(normalizePath(path), attachment.previewUrl);
    }
    return map;
  }, [attachments]);
  const assetSuggestionItems = useMemo(
    () =>
      sessionAssets.map((asset) => ({
        id: asset.name,
        label: asset.name,
        status: asset.kind,
        itemKind: 'asset' as const,
        // 已经落盘的素材没有本地预览图可用，直接用 file-api 读绝对路径（生成产物在
        // agent 工作区，Web 端可读）。图片和视频都给 previewUrl：图片直接当缩略图用，
        // 视频用它当第一帧的来源；音频/文档仍然走文件图标。
        previewUrl:
          previewUrlByPath.get(normalizePath(asset.path)) ??
          (asset.kind === 'image' || asset.kind === 'video'
            ? `/file-api/raw-file?path=${encodeURIComponent(asset.path)}`
            : undefined),
        assetPath: asset.path,
      })),
    [previewUrlByPath, sessionAssets],
  );
  const pendingAssetSuggestionItems = useMemo(() => {
    const known = new Set(sessionAssets.map((asset) => asset.name.toLowerCase()));
    const seen = new Set<string>();
    return attachments
      .filter((attachment) => attachment.status === 'ready')
      .flatMap((attachment) => {
        const name = attachment.assetName ?? stemFilename(attachment.filename);
        const key = name.toLowerCase();
        if (known.has(key) || seen.has(key)) return [];
        seen.add(key);
        return [
          {
            id: name,
            label: name,
            status: assetKindFromMime(attachment.mimeType),
            itemKind: 'asset' as const,
            previewUrl: attachment.previewUrl,
            assetPath: attachment.filename,
          },
        ];
      });
  }, [attachments, sessionAssets]);
  // @ 引用的素材直接预览在输入框上方：用 @ 选中图片素材后立刻能看到是哪一张。
  // 引用是从当前草稿文本里解析出来的，所以把 @名称 从文本里删掉，卡片就跟着消失；
  // 已经有真实附件卡片的路径（刚上传的那份）不重复显示。
  const referencedAssetCards = useMemo(() => {
    if (!inputValue.includes('@')) return [];
    const attachedPaths = new Set(
      attachments.flatMap((attachment) => {
        const path = pickString(attachment.persistedMediaItem?.path);
        return path ? [normalizePath(path)] : [];
      }),
    );
    return findReferencedAssets(inputValue, sessionAssets)
      .filter((asset) => asset.kind === 'image')
      .filter((asset) => !attachedPaths.has(normalizePath(asset.path)))
      .map((asset) => ({
        key: `ref-${asset.asset_id}`,
        name: asset.name,
        // 刚上传的素材借本地预览图；已经落盘的生成图用 file-api 直接读（这些路径 Web 端可读）。
        previewUrl:
          previewUrlByPath.get(normalizePath(asset.path)) ??
          `/file-api/raw-file?path=${encodeURIComponent(asset.path)}`,
      }));
  }, [attachments, inputValue, previewUrlByPath, sessionAssets]);
  const mentionCandidates = useMemo(
    () => [...mentionableMembers, ...assetSuggestionItems, ...pendingAssetSuggestionItems],
    [assetSuggestionItems, mentionableMembers, pendingAssetSuggestionItems],
  );

  // 任务素材同步：进入会话时拉取；agent 产出的文件按路径登记去重（没有"重新附上"这个概念，
  // sessionArtifacts 每次渲染都会把同一批路径再报一遍，所以用 attemptedAssetPaths 按路径
  // 避免重复请求）。附件草稿则按草稿 id 去重——不按路径：故意再次附上同一个文件，必须和
  // 重新附上一张图片一样各自拿到自己的素材条目，不能被当成对同一条路径的重复请求吞掉。
  //
  // attemptedAssetPaths / attemptedDraftIds / draftAssetIdByDraftId / canceledDraftIds 都是
  // 模块级状态（见文件顶部），不是 useRef：既不按会话切换重置，也不随这个组件卸载/重新挂载
  // 重置——ChatPanel/index.tsx 有两处 <InputArea>（欢迎页 / 正常会话），在它们之间切换会
  // 卸载再挂载出一个全新的组件实例，useRef 会被清空，而草稿（attachmentDraftsBySession）和
  // 产出文件路径（useSessionArtifacts）都不会跟着清空，这里就会把它们当成"没登记过"再注册
  // 一遍；后端现在不会再按路径去重吞掉这种重复注册（故意的，见 session_assets.py），于是
  // 每次卸载重挂载都会多出一条重复素材。
  const sessionArtifacts = useSessionArtifacts();
  useEffect(() => {
    if (!canPersistAttachments || !activeSessionId) return;
    void useSessionAssetsStore
      .getState()
      .refresh(activeSessionId)
      .catch((error) => console.error('Failed to load session assets:', error));
  }, [activeSessionId, canPersistAttachments]);
  useEffect(() => {
    if (!canPersistAttachments || !activeSessionId) return;
    // 切换会话那一次渲染里，activeSessionId 已经是新会话，但 attachments 还是上一个会话的草稿
    // （要等下面"切会话"那个 effect 跑完才会重置）。这一轮先跳过，避免把上一个会话还没发送的
    // 附件误登记成这个新会话的素材；下一轮渲染 attachments 跟 activeSessionId 对齐后会重新触发。
    if (attachmentSessionIdRef.current !== activeSessionId) return;
    const sessionId = activeSessionId;
    const pending: Array<{ path: string; source: 'upload' | 'generated'; name?: string; client_id?: string }> = [];
    // 和 pending 严格同序：第 i 个待注册项若来自某个附件草稿，这里记它的草稿 id；
    // 来自 agent 产出文件（没有草稿）的记 null。响应里 created[i] 对应 pending[i]，
    // 靠这个数组把 asset_id 精确地分还给对应的草稿。
    const pendingDraftIds: Array<string | null> = [];
    attachments.forEach((attachment) => {
      if (attachment.status !== 'ready' || attemptedDraftIds.has(attachment.id)) return;
      const path = pickString(attachment.persistedMediaItem?.path);
      if (!path) return;
      attemptedDraftIds.add(attachment.id);
      markUploadDispatched(sessionId, path);
      pending.push({
        path,
        source: 'upload',
        ...(attachment.assetName ? { name: attachment.assetName } : {}),
        client_id: attachment.id,
      });
      pendingDraftIds.push(attachment.id);
    });
    sessionArtifacts.forEach((artifact) => {
      const value = artifact.path?.trim();
      if (!value || attemptedAssetPaths.has(value)) return;
      attemptedAssetPaths.add(value);
      pending.push({ path: value, source: 'generated' });
      pendingDraftIds.push(null);
    });
    if (pending.length === 0) return;
    // 乐观标记（attemptedDraftIds / attemptedAssetPaths / markUploadDispatched）发生在
    // 请求发出之前——如果这条请求本身失败（网络抖动 / RPC 报错），或者单个 item 虽然请求
    // 成功但没真的建出素材（created[i] 为空），这些标记必须撤回：否则这条路径/草稿会被
    // 永久当成"已经登记过"，既不会被这个 effect 重试，也会让发送时 registerUploads 那个
    // 兜底（见 useWebSocket.ts）误以为已经登记过而跳过，素材就再也建不出来了。
    const rollbackPendingItem = (index: number) => {
      const draftId = pendingDraftIds[index];
      if (draftId) {
        attemptedDraftIds.delete(draftId);
        canceledDraftIds.delete(draftId);
      }
      const item = pending[index];
      if (item.source === 'upload') unmarkUploadDispatched(sessionId, item.path);
      else attemptedAssetPaths.delete(item.path);
    };
    void useSessionAssetsStore
      .getState()
      .register(sessionId, pending)
      .then((response) => {
        const created = response.created ?? [];
        pending.forEach((_item, index) => {
          const asset = created[index];
          const draftId = pendingDraftIds[index];
          if (!asset) {
            rollbackPendingItem(index);
            return;
          }
          if (!draftId) return;
          if (canceledDraftIds.has(draftId)) {
            // 响应回来之前这个草稿已经被取消/清空了——没人会再去删它，现在直接删，
            // 不留孤儿素材。
            canceledDraftIds.delete(draftId);
            void useSessionAssetsStore
              .getState()
              .remove(sessionId, asset.asset_id)
              .catch((error) => console.error('Failed to remove orphaned session asset:', error));
            return;
          }
          draftAssetIdByDraftId.set(draftId, asset.asset_id);
        });
      })
      .catch((error) => {
        console.error('Failed to register session assets:', error);
        pending.forEach((_, index) => rollbackPendingItem(index));
      });
  }, [activeSessionId, attachments, canPersistAttachments, sessionArtifacts]);

  const composerSuggestionItems = useMemo(() => {
    const items = getComposerSuggestionItems(
      composerSuggestion,
      mentionCandidates,
      getWebSlashCommandsForMode(slashCommands, mode, enterprise)
        .filter((command) =>
          canUseSlashCommand(
            findSlashCommand(command.name),
            Boolean(activeSessionId && activeSessionId !== NEW_CONVERSATION_ID),
          ),
        )
        .map((command) => ({
          ...command,
          description: resolveSlashCommandDescription(command, commandDescriptionLanguage),
        })),
      slashSkills,
      isTeamMode,
      (commandName, arg) => t(`chat.slashArgs.${commandName}.${arg}`, { defaultValue: '' }),
    );
    return items.map((item) =>
      item.itemKind === 'skill' && composerSuggestion?.kind !== 'skill' && teamGroupSelectionActive
        ? { ...item, disabled: true, disabledReason: t('chat.teamSkillsGroupLocked') }
        : item.itemKind === 'command' && isSlashCommandDisabledByGoal(item.id, hasUnfinishedGoal)
          ? { ...item, disabled: true, disabledReason: t('plan.toolbarUnavailableGoal') }
          : item,
    );
  }, [
    activeSessionId,
    commandDescriptionLanguage,
    composerSuggestion,
    enterprise,
    hasUnfinishedGoal,
    isTeamMode,
    mentionCandidates,
    mode,
    slashCommands,
    slashSkills,
    teamGroupSelectionActive,
    t,
  ]);

  const selectableComposerSuggestionIndices = useMemo(
    () =>
      composerSuggestionItems.reduce<number[]>((indices, item, index) => {
        if (!item.disabled) indices.push(index);
        return indices;
      }, []),
    [composerSuggestionItems],
  );

  // 切换 Agent 时重置已加载标记并中止在飞请求，避免旧目录迟到响应覆盖新 Agent。
  useEffect(() => {
    slashCatalogRequestIdRef.current += 1;
    slashCatalogInFlightRef.current = false;
    slashCatalogAbortRef.current?.abort();
    slashCatalogAbortRef.current = null;
    setSlashCatalogLoaded(false);
    setSlashCatalogLoading(false);
    setSlashCommands([]);
    return () => {
      slashCatalogRequestIdRef.current += 1;
      slashCatalogInFlightRef.current = false;
      slashCatalogAbortRef.current?.abort();
      slashCatalogAbortRef.current = null;
    };
  }, [selectedAgentId]);

  useEffect(() => {
    if (
      !composerSuggestion ||
      (composerSuggestion.kind !== 'slash' &&
        composerSuggestion.kind !== 'skill' &&
        composerSuggestion.kind !== 'slashArg') ||
      slashCatalogLoaded || slashCatalogInFlightRef.current
    ) {
      return;
    }
    const requestId = ++slashCatalogRequestIdRef.current;
    const controller = new AbortController();
    slashCatalogAbortRef.current = controller;
    slashCatalogInFlightRef.current = true;
    setSlashCatalogLoading(true);
    const isCurrent = () => slashCatalogRequestIdRef.current === requestId && !controller.signal.aborted;
    let commandsOk = false;
    let skillsOk = false;
    // 命令目录与技能目录独立加载、独立兜底：一侧失败不影响另一侧；
    // 任一失败都保持 loaded=false，下次打开建议面板时重试。
    const commandCatalog = webRequest<{ commands?: SlashCommandMeta[] }>(
      'commands.list',
      { work_mode: activeSession?.work_mode ?? workMode },
      { signal: controller.signal },
    )
      .then((commandData) => {
        if (!isCurrent()) return;
        commandsOk = true;
        setSlashCommands(commandData.commands ?? []);
      })
      .catch((error) => {
        if (!isCurrent()) return;
        console.error('Failed to load slash command catalog:', error);
        setSlashCommands([]);
      });
    const skillCatalog = webRequest<{ skills?: InputAreaSkillItem[]; plugins?: InputAreaInstalledPlugin[] }>(
      'skills.list',
      { with_installed: true },
      { timeoutMs: 30_000, signal: controller.signal },
    )
      .then((skillData) => {
        if (!isCurrent()) return;
        skillsOk = true;
        const installedNames = buildInstalledSkillNames(skillData.plugins ?? []);
        // skills.list 的 frontmatter 标量字段可能被 YAML 写成 mapping/list（如坏数据技能），
        // 渲染与搜索过滤双重兜底：先规整类型再过滤，避免非字符串字段触发 React #31。
        const availableSkills = filterEnabledMySkills(
          (skillData.skills ?? []).map((skill) => ({
            ...skill,
            name: typeof skill.name === 'string' ? skill.name : String(skill.name ?? ''),
            display_name: typeof skill.display_name === 'string' ? skill.display_name : undefined,
            description: typeof skill.description === 'string' ? skill.description : '',
            source: typeof skill.source === 'string' ? skill.source : '',
          })),
          installedNames,
        );
        setSlashSkills(availableSkills);
      })
      .catch((error) => {
        if (!isCurrent()) return;
        console.error('Failed to load slash skill catalog:', error);
      });
    void Promise.allSettled([commandCatalog, skillCatalog]).then(() => {
      if (!isCurrent()) return;
      slashCatalogInFlightRef.current = false;
      if (slashCatalogAbortRef.current === controller) slashCatalogAbortRef.current = null;
      setSlashCatalogLoading(false);
      if (commandsOk && skillsOk) setSlashCatalogLoaded(true);
    });
  }, [activeSession?.work_mode, composerSuggestion?.kind, selectedAgentId, slashCatalogLoaded, workMode]);

  useEffect(() => {
    setComposerSuggestionIndex(selectableComposerSuggestionIndices[0] ?? -1);
  }, [composerSuggestion?.kind, composerSuggestion?.query, selectableComposerSuggestionIndices]);

  useEffect(() => {
    setComposerSuggestionNavigationMode('pointer');
  }, [composerSuggestion?.kind]);

  const moveComposerSuggestionHighlight = useCallback(
    (delta: 1 | -1) => {
      if (selectableComposerSuggestionIndices.length === 0) return;
      setComposerSuggestionIndex((current) => {
        const position = selectableComposerSuggestionIndices.indexOf(current);
        if (position === -1) {
          return delta > 0
            ? selectableComposerSuggestionIndices[0]
            : selectableComposerSuggestionIndices[selectableComposerSuggestionIndices.length - 1];
        }
        const nextPosition =
          (position + delta + selectableComposerSuggestionIndices.length) % selectableComposerSuggestionIndices.length;
        return selectableComposerSuggestionIndices[nextPosition];
      });
    },
    [selectableComposerSuggestionIndices],
  );

  const inputProjectOptions = useMemo(() => getInputProjectOptions(projects, projectSearch), [projectSearch, projects]);
  const hasInputProjectOptions = useMemo(() => getInputProjectOptions(projects).length > 0, [projects]);

  const displayedProject = useMemo<ProjectInfo | null>(() => {
    const matched = activeSession ? findSessionProject(projects, activeSession) : undefined;
    if (matched && !isDefaultProject(matched)) return matched;
    if (activeSession?.project_dir) {
      const path = activeSession.project_dir || '';
      return {
        project_id: activeSession.project_id || path,
        project_dir: path,
        name: path.split('/').filter(Boolean).pop() || t('multiSession.project.projects'),
        pinned: false,
        pin_order: 0,
        is_default: path === '',
        hidden: false,
        work_mode: activeSession.work_mode ?? workMode,
        git: {
          enabled: false,
          repo_root: '',
          initialized_by_jiuwenswarm: false,
          detected_at: 0,
          status: 'disabled',
          branch: '',
          error: '',
          is_dirty: false,
        },
        session_count: 0,
        last_message_at: null,
        last_user_message_at: null,
        created_at: 0,
      };
    }
    return selectedProject && !isDefaultInputProject(selectedProject) ? selectedProject : null;
  }, [activeSession, projects, selectedProject, t, workMode]);

  const independentGitIdentity = useSessionStore(
    (s) => s.runtimes[activeSessionId ?? '']?.independentGitIdentity ?? false,
  );
  // 开关只改本地会话状态，随下一条 team chat.send 的 execution_settings 下发并由后端提交。
  const toggleIndependentGitIdentity = (next: boolean) => {
    if (!activeSessionId) return;
    useSessionStore.getState().setIndependentGitIdentity(activeSessionId, next);
  };

  const appendTaskAsrTranscript = useCallback(
    (transcript: string) => {
      const text = transcript.trim();
      const sid = useChatStore.getState().activeSessionId;
      const editor = inputRef.current;
      if (!text || !sid || !editor) return;

      const current = useChatStore.getState().runtimes[sid]?.inputValue ?? '';
      const separator = current && !/\s$/.test(current) ? ' ' : '';
      editor.appendChild(document.createTextNode(`${separator}${text}`));
      useChatStore.getState().setInputValue(sid, `${current}${separator}${text}`);
      onInputIntent?.(sid);

      editor.focus();
      const range = document.createRange();
      range.selectNodeContents(editor);
      range.collapse(false);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
    },
    [onInputIntent],
  );

  const {
    isRecording: isListening,
    isTranscribing,
    audioLevel,
    isSupported: taskAsrSupported,
    toggleRecording,
  } = useTaskAsr({
    onTranscript: appendTaskAsrTranscript,
    onError: setSpeechError,
  });
  const taskAsrEnabled = useTaskAsrEnabled();

  const imageInputDisabled =
    landingSubmitting ||
    isImageInputDisabled({
      isListening: isListening || isTranscribing,
      isCompactRunning,
      isInterruptible,
      isTeamMode,
      isAgentMode,
    });
  const isDesktopBridgeReady = useDesktopLocalFilePickerReady();
  const uploadLimitsTooltip = [
    t('chat.inputAttachment.imageLimitTooltip', { limit: MAX_IMAGE_BYTES / (1024 * 1024) }),
    ...(!isDesktopBridgeReady
      ? [
          enterprise
            ? t('chat.inputAttachment.enterpriseDocumentLimitTooltip', {
                limit: ENTERPRISE_ATTACHMENT_MAX_BYTES / (1024 * 1024),
              })
            : t('chat.inputAttachment.fileLimitTooltip', { limit: MAX_FILE_BYTES / (1024 * 1024) }),
        ]
      : []),
    t('chat.inputAttachment.countLimitTooltip', { limit: MAX_ATTACHMENT_COUNT }),
  ].join('\n');
  // "+" 触发按钮本身不跟图片/目标的可用性挂钩：菜单以后可能挂其他跟图片/目标无关的功能，
  // 触发按钮只要不在录音就该能点开；具体某一项能不能选，交给菜单里每一项各自的禁用态处理。
  const attachTriggerDisabled = isListening || isTranscribing || composerDisabled;
  const readyAttachments = useMemo(
    () =>
      attachments.filter(
        (attachment) =>
          attachment.status === 'ready' &&
          (Boolean(pickString(attachment.persistedMediaItem?.path)) || Boolean(attachment.base64Data)),
      ),
    [attachments],
  );
  const hasUploadingAttachments = attachments.some((attachment) => attachment.status === 'uploading');
  const hasAttachmentErrors = attachments.some((attachment) => attachment.status === 'error');
  const readyMediaItems = useMemo(() => readyAttachments.map(attachmentToMediaItem), [readyAttachments]);

  useEffect(() => {
    return () => {
      if (attachmentMenuTimerRef.current) {
        clearTimeout(attachmentMenuTimerRef.current);
      }
      clearAttachmentAlertTimers(attachmentAlertTimersRef.current);
    };
  }, []);

  // 取消选择时现代浏览器会派发 cancel；老版本浏览器由准备卡片上的关闭按钮兜底。
  useEffect(() => {
    const input = fileInputRef.current;
    if (!input) return;
    const handleCancel = () => setIsPreparingFiles(false);
    input.addEventListener('cancel', handleCancel);
    return () => input.removeEventListener('cancel', handleCancel);
  }, []);

  const pushAttachmentAlert = useCallback((message: string) => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const timers = attachmentAlertTimersRef.current;
    while (timers.size >= 3) {
      const oldestId = timers.keys().next().value;
      if (oldestId === undefined) break;
      const oldestTimeoutId = timers.get(oldestId);
      if (oldestTimeoutId !== undefined) {
        window.clearTimeout(oldestTimeoutId);
      }
      timers.delete(oldestId);
    }
    const timeoutId = window.setTimeout(() => {
      timers.delete(id);
      setAttachmentAlerts((prev) => prev.filter((item) => item.id !== id));
    }, ATTACHMENT_ALERT_DURATION_MS);
    timers.set(id, timeoutId);
    setAttachmentAlerts((prev) => [...prev.filter((item) => timers.has(item.id)), { id, message }].slice(-3));
  }, []);

  useEffect(() => {
    if (!speechError) return;
    pushAttachmentAlert(speechError);
    setSpeechError('');
  }, [pushAttachmentAlert, speechError]);

  const dismissAttachmentAlert = useCallback((id: string) => {
    const timeoutId = attachmentAlertTimersRef.current.get(id);
    if (timeoutId !== undefined) {
      window.clearTimeout(timeoutId);
      attachmentAlertTimersRef.current.delete(id);
    }
    setAttachmentAlerts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const attachmentsRef = useRef(attachments);
  attachmentsRef.current = attachments;
  const discardedImageUploadsRef = useRef(new Map<string, string>());
  const onDiscardMediaRef = useRef(onDiscardMedia);
  onDiscardMediaRef.current = onDiscardMedia;

  const requestImageDiscard = useCallback((sessionId: string, path: string) => {
    const discard = onDiscardMediaRef.current;
    if (!discard || !sessionId || sessionId === NEW_CONVERSATION_ID || !path) return;
    void discard(sessionId, path).catch((error) => {
      console.error('Failed to discard unsent image:', error);
    });
  }, []);

  const releaseUnsentUploads = useCallback((drafts: AttachmentDraft[]) => {
    const removingIds = new Set(drafts.map((draft) => draft.id));
    const remaining = attachmentsRef.current.filter((draft) => !removingIds.has(draft.id));
    const registeredPaths = new Set(sessionAssetsRef.current.map((asset) => normalizePath(asset.path)));
    const plan = planUnsentImageDiscard(
      drafts.map(toUnsentImageDraft),
      remaining.map(toUnsentImageDraft),
      registeredPaths,
      normalizePath,
    );
    const sessionId = activeSessionId || '';
    for (const id of plan.pendingIds) {
      discardedImageUploadsRef.current.set(id, sessionId);
    }
    for (const path of plan.paths) {
      requestImageDiscard(sessionId, path);
    }
    // A removed chip that had already been auto-registered as a session material
    // (session.assets.register fires as soon as the upload completes, well before
    // send) must drop that material too. Each draft owns exactly the asset_id the
    // registration effect recorded for it (draftAssetIdByDraftId) -- never matched by
    // path, since the same path can now legitimately back more than one asset
    // (a deliberate re-attach of an already-registered file gets its own new
    // entry, the same as re-attaching an image always did). Agent-generated
    // ('generated') materials are not tied to any composer draft and are never
    // touched here.
    for (const draft of drafts) {
      const assetId = draftAssetIdByDraftId.get(draft.id);
      // Only worth remembering as "canceled" when a registration request for this
      // draft is genuinely in flight (attempted, response not back yet): that is the
      // one case where the response handler still needs to find this id later to
      // delete the orphaned asset. A draft that was never attempted at all (removed
      // before reaching 'ready', or never had a path) has no pending response ever
      // coming for it -- adding it here would leave a permanent, unconsumed entry.
      if (!assetId && attemptedDraftIds.has(draft.id)) canceledDraftIds.add(draft.id);
      if (!assetId) continue;
      draftAssetIdByDraftId.delete(draft.id);
      canceledDraftIds.delete(draft.id);
      // This draft's path was marked dispatched (sessionAssets.ts) so send-time
      // registerUploads would not double-register it -- now that the draft and its
      // asset are both gone, clear that mark too, or a fresh re-attach of the same
      // path could send before the live registration effect dispatches it and have
      // registerUploads silently skip it as "already handled". Only clear it when no
      // OTHER still-attached draft shares this exact path: that one may already rely
      // on the mark to avoid being registered a second time by registerUploads.
      const draftPath = pickString(draft.persistedMediaItem?.path);
      if (draftPath) {
        const normalizedDraftPath = normalizePath(draftPath);
        const stillShared = remaining.some((other) => {
          const otherPath = pickString(other.persistedMediaItem?.path);
          return Boolean(otherPath) && normalizePath(otherPath!) === normalizedDraftPath;
        });
        if (!stillShared && sessionId) unmarkUploadDispatched(sessionId, draftPath);
      }
      if (!sessionId || sessionId === NEW_CONVERSATION_ID) continue;
      void useSessionAssetsStore
        .getState()
        .remove(sessionId, assetId)
        .catch((error) => console.error('Failed to remove session asset:', error));
    }
  }, [activeSessionId, requestImageDiscard]);

  const updateAttachment = useCallback((id: string, update: Partial<AttachmentDraft>) => {
    if (discardedImageUploadsRef.current.has(id)) {
      const persistedPath = pickString(update.persistedMediaItem?.path);
      const terminal = Boolean(persistedPath) || update.status === 'error' || update.status === 'ready';
      if (!terminal) return;
      const uploadSessionId = discardedImageUploadsRef.current.get(id) ?? '';
      discardedImageUploadsRef.current.delete(id);
      if (persistedPath) requestImageDiscard(uploadSessionId, persistedPath);
      return;
    }
    setAttachments((prev) => {
      if (prev.some((item) => item.id === id)) {
        return prev.map((item) => (item.id === id ? { ...item, ...update } : item));
      }
      for (const [sessionId, drafts] of attachmentDraftsBySession) {
        if (!drafts.some((item) => item.id === id)) continue;
        attachmentDraftsBySession.set(
          sessionId,
          drafts.map((item) => (item.id === id ? { ...item, ...update } : item)),
        );
        break;
      }
      return prev;
    });
  }, [requestImageDiscard]);

  const removeAttachment = useCallback((id: string) => {
    const target = attachmentsRef.current.find((item) => item.id === id);
    if (target) releaseUnsentUploads([target]);
    setAttachments((prev) => prev.filter((item) => item.id !== id));
    setAttachmentMenuId((current) => (current === id ? null : current));
  }, [releaseUnsentUploads]);

  // 附件卡片上重命名：记在草稿上（登记素材时用），也记到按文件名的待用名字里（欢迎页第一条消息
  // 发出时才建会话、落盘）；文件已经登记过的话，直接改后端里的素材名。
  const [renamingAttachmentId, setRenamingAttachmentId] = useState<string | null>(null);
  const [attachmentRenameDraft, setAttachmentRenameDraft] = useState('');
  const commitAttachmentRename = useCallback(
    async (attachment: AttachmentDraft) => {
      setRenamingAttachmentId(null);
      const checked = validateAssetName(attachmentRenameDraft);
      if ('error' in checked) {
        pushAttachmentAlert(t('sessionAssets.invalidName'));
        return;
      }
      const previous = attachment.assetName ?? attachment.filename;
      if (checked.name === previous) return;
      updateAttachment(attachment.id, { assetName: checked.name });
      const path = pickString(attachment.persistedMediaItem?.path);
      if (path) useSessionAssetsStore.getState().setPendingName(path, checked.name);
      // Prefer the asset the registration effect recorded for THIS draft (draftAssetIdByDraftId)
      // over a path lookup: the same path can now legitimately back more than one asset (a
      // deliberate re-attach, or a desktop local-path video/audio/document draft, none of which
      // get a unique path on disk) -- sessionAssetsRef.current.find(samePath) would silently
      // grab whichever asset happens to match first, renaming a DIFFERENT card's material. Only
      // fall back to the path lookup when this draft hasn't been registered yet (no entry to find).
      const draftAssetId = draftAssetIdByDraftId.get(attachment.id);
      const registeredAssetId =
        draftAssetId ?? (path ? sessionAssetsRef.current.find((asset) => samePath(asset.path, path))?.asset_id : undefined);
      if (!registeredAssetId || !activeSessionId) return;
      try {
        await useSessionAssetsStore.getState().rename(activeSessionId, registeredAssetId, checked.name);
      } catch (error) {
        updateAttachment(attachment.id, { assetName: attachment.assetName });
        pushAttachmentAlert(error instanceof Error ? error.message : String(error));
      }
    },
    [activeSessionId, attachmentRenameDraft, pushAttachmentAlert, t, updateAttachment],
  );

  const clearAttachments = useCallback(() => {
    releaseUnsentUploads(attachmentsRef.current);
    setAttachments([]);
    setAttachmentAlerts([]);
    setAttachmentMenuId(null);
    clearAttachmentAlertTimers(attachmentAlertTimersRef.current);
  }, [releaseUnsentUploads]);

  useEffect(() => {
    const sessionId = attachmentSessionIdRef.current;
    if (sessionId) attachmentDraftsBySession.set(sessionId, attachments);
  }, [attachments]);

  // 外部清空（目前只有 App.tsx enterNewConversation 对 'new' 调用 clearAttachmentDrafts）
  // 只改了 Map，不会让 activeSessionId 变化——如果这时候本来就停留在被清的那个会话上
  // （典型：已经在 'new' 欢迎页带着未发送附件，又点了一次"新建对话"），下面"切换会话"
  // 那个 effect 不会跑，本地 attachments state 就不会跟着清空，残留的附件之后一发送
  // 还是会被注册成新会话自己的素材——清空形同虚设。这个 effect 专门补上这种"没有发生
  // 会话切换"的清空场景。
  const attachmentDraftClearNonce = useAttachmentDraftClearNonce(activeSessionId);
  const attachmentDraftClearNonceRef = useRef(attachmentDraftClearNonce);
  useEffect(() => {
    if (attachmentDraftClearNonce === attachmentDraftClearNonceRef.current) return;
    attachmentDraftClearNonceRef.current = attachmentDraftClearNonce;
    // ref 还没等于 activeSessionId 说明一次真正的会话切换正在进行中，下面那个 effect
    // 本来就会用（已经清空的）Map 内容重新同步本地 state，这里不用重复处理。
    if (attachmentSessionIdRef.current !== activeSessionId) return;
    releaseUnsentUploads(attachmentsRef.current);
    setAttachments([]);
    setAttachmentAlerts([]);
    setAttachmentMenuId(null);
    clearAttachmentAlertTimers(attachmentAlertTimersRef.current);
  }, [attachmentDraftClearNonce, activeSessionId, releaseUnsentUploads]);

  useEffect(() => {
    if (attachmentSessionIdRef.current === activeSessionId) return;
    const previousSessionId = attachmentSessionIdRef.current;
    if (previousSessionId) attachmentDraftsBySession.set(previousSessionId, attachments);
    attachmentSessionIdRef.current = activeSessionId;
    setAttachments(
      activeSessionId ? ((attachmentDraftsBySession.get(activeSessionId) as AttachmentDraft[] | undefined) ?? []) : [],
    );
    setAttachmentAlerts([]);
    setAttachmentMenuId(null);
    clearAttachmentAlertTimers(attachmentAlertTimersRef.current);
  }, [activeSessionId, attachments]);

  const stopAttachmentMenuTimer = useCallback(() => {
    if (attachmentMenuTimerRef.current) {
      clearTimeout(attachmentMenuTimerRef.current);
      attachmentMenuTimerRef.current = null;
    }
  }, []);

  const startAttachmentMenuTimer = useCallback(
    (id: string, el: HTMLElement) => {
      stopAttachmentMenuTimer();
      attachmentMenuOpenedByLongPressRef.current = false;
      attachmentMenuTimerRef.current = setTimeout(() => {
        attachmentMenuOpenedByLongPressRef.current = true;
        setAttachmentMenuAnchor(el.getBoundingClientRect());
        setAttachmentMenuId(id);
      }, 520);
    },
    [stopAttachmentMenuTimer],
  );

  const handleAttachmentRemoveClick = useCallback(
    (id: string) => {
      if (attachmentMenuOpenedByLongPressRef.current || attachmentMenuId === id) {
        attachmentMenuOpenedByLongPressRef.current = false;
        return;
      }
      removeAttachment(id);
    },
    [attachmentMenuId, removeAttachment],
  );

  const uploadAttachment = useCallback(
    (attachment: AttachmentDraft) => {
      const validationError =
        attachment.kind === 'document'
          ? getDocumentValidationError(attachment.file, t, {
              filename: attachment.filename,
              localPath: attachment.localPath,
            })
          : attachment.kind === 'video' || attachment.kind === 'audio'
            ? (attachment.file ? getAvValidationError(attachment.file, t) : null)
          : attachment.file
            ? getImageValidationError(attachment.file, t)
            : attachment.base64Data
              ? null
              : t('chat.inputAttachment.unsupportedFileType', {
                  name: attachment.filename || t('chat.inputAttachment.unnamedFile'),
                });
      if (validationError) {
        pushAttachmentAlert(validationError);
        updateAttachment(attachment.id, { status: 'error', error: validationError });
        return;
      }
      updateAttachment(attachment.id, { status: 'uploading', error: undefined });

      // Documents: desktop native picks carry base64 content (the server no
      // longer trusts arbitrary host paths); browsers read File objects as base64.
      if (attachment.kind === 'document') {
        const localPath = getLocalFilePath(attachment.file, attachment.localPath);
        const readableFile = attachment.file;
        if (!localPath && !readableFile && !attachment.base64Data) {
          const error = t('chat.inputAttachment.localPathUnavailable', {
            name: attachment.filename || t('chat.inputAttachment.unnamedFile'),
          });
          pushAttachmentAlert(error);
          updateAttachment(attachment.id, { status: 'error', error });
          return;
        }
        void (async () => {
          const base64Payload = attachment.base64Data
            ? { base64Data: attachment.base64Data }
            : readableFile
              ? await readBinaryFileAsBase64(readableFile)
              : null;
          const base64Data = base64Payload?.base64Data;
          if (readableFile && !base64Data) {
            updateAttachment(attachment.id, {
              status: 'error',
              error: t('chat.inputAttachment.uploadFailed'),
            });
            return;
          }
          if (!base64Data && !localPath) {
            updateAttachment(attachment.id, {
              status: 'error',
              error: t('chat.inputAttachment.localPathUnavailable', {
                name: attachment.filename || t('chat.inputAttachment.unnamedFile'),
              }),
            });
            return;
          }
          if (!canPersistAttachments) {
            updateAttachment(attachment.id, {
              persistedMediaItem: {
                type: 'document',
                filename: attachment.filename,
                mime_type: attachment.mimeType,
                ...(!base64Data && localPath ? { path: localPath, original_path: localPath } : {}),
                size_bytes: attachment.size,
              },
              ...(base64Data ? { base64Data } : {}),
              status: 'ready',
              error: undefined,
            });
            return;
          }
          try {
            const persisted = await onPersistDocuments('', [
              {
                type: 'document',
                mimeType: attachment.mimeType,
                filename: attachment.filename,
                sizeBytes: attachment.size,
                size_bytes: attachment.size,
                ...(base64Data ? { base64Data } : { path: localPath }),
              },
            ]);
            const persistedMediaItem = persisted.media_items?.[0];
            if (!persistedMediaItem || !pickString(persistedMediaItem.path)) {
              throw new Error('document.persist did not return document path');
            }
            updateAttachment(attachment.id, {
              base64Data: undefined,
              persistedMediaItem,
              status: 'ready',
              error: undefined,
            });
          } catch (error) {
            console.error('Document upload failed:', error);
            updateAttachment(attachment.id, {
              status: 'error',
              error: t('chat.inputAttachment.uploadFailed'),
            });
          }
        })();
        return;
      }

      if (attachment.kind === 'video' || attachment.kind === 'audio') {
        const localPath = getLocalFilePath(attachment.file, attachment.localPath);
        if (localPath) {
          updateAttachment(attachment.id, {
            persistedMediaItem: {
              type: attachment.kind,
              filename: attachment.filename,
              mime_type: attachment.mimeType,
              path: localPath,
              size_bytes: attachment.size,
            },
            status: 'ready',
            error: undefined,
          });
          return;
        }
        if (!attachment.file) {
          const error = t('chat.inputAttachment.uploadFailed');
          pushAttachmentAlert(error);
          updateAttachment(attachment.id, { status: 'error', error });
          return;
        }
        if (attachment.file.size > DESIGNER_REF_MAX_INLINE_BYTES) {
          const error = t('designer.chat.tooLarge');
          pushAttachmentAlert(error);
          updateAttachment(attachment.id, { status: 'error', error });
          return;
        }
        void readBinaryFileAsBase64(attachment.file).then((payload) => {
          if (!payload?.base64Data) {
            updateAttachment(attachment.id, {
              status: 'error',
              error: t('chat.inputAttachment.uploadFailed'),
            });
            return;
          }
          updateAttachment(attachment.id, {
            base64Data: payload.base64Data,
            status: 'ready',
            error: undefined,
          });
        });
        return;
      }

      // Desktop native picker may already include base64 for images.
      if (attachment.base64Data) {
        void (async () => {
          const payload = {
            base64Data: attachment.base64Data,
            previewUrl: attachment.previewUrl,
          };
          if (!canPersistAttachments) {
            updateAttachment(attachment.id, {
              ...payload,
              status: 'ready',
              error: undefined,
            });
            return;
          }
          try {
            const persisted = await onPersistMedia('', [buildUploadMediaItem(attachment, payload)]);
            const persistedMediaItem = persisted.media_items?.[0];
            if (!persistedMediaItem || !pickString(persistedMediaItem.path)) {
              throw new Error('media.persist did not return image path');
            }
            updateAttachment(attachment.id, {
              ...payload,
              base64Data: undefined,
              persistedMediaItem,
              status: 'ready',
              error: undefined,
            });
          } catch (error) {
            console.error('Image upload failed:', error);
            updateAttachment(attachment.id, {
              ...payload,
              status: 'error',
              error: t('chat.inputAttachment.uploadFailed'),
            });
          }
        })();
        return;
      }

      if (!attachment.file) {
        const error = t('chat.inputAttachment.uploadFailed');
        pushAttachmentAlert(error);
        updateAttachment(attachment.id, { status: 'error', error });
        return;
      }
      void readImageFile(attachment.file, t).then(async (payload) => {
        if (!payload) {
          updateAttachment(attachment.id, {
            status: 'error',
            error: t('chat.inputAttachment.uploadFailed'),
          });
          return;
        }
        if (!canPersistAttachments) {
          updateAttachment(attachment.id, {
            ...payload,
            status: 'ready',
            error: undefined,
          });
          return;
        }
        try {
          const persisted = await onPersistMedia('', [buildUploadMediaItem(attachment, payload)]);
          const persistedMediaItem = persisted.media_items?.[0];
          if (!persistedMediaItem || !pickString(persistedMediaItem.path)) {
            throw new Error('media.persist did not return image path');
          }
          updateAttachment(attachment.id, {
            ...payload,
            base64Data: undefined,
            persistedMediaItem,
            status: 'ready',
            error: undefined,
          });
        } catch (error) {
          console.error('Image upload failed:', error);
          updateAttachment(attachment.id, {
            ...payload,
            status: 'error',
            error: t('chat.inputAttachment.uploadFailed'),
          });
        }
      });
    },
    [canPersistAttachments, onPersistDocuments, onPersistMedia, pushAttachmentAlert, updateAttachment, t],
  );

  const retryAttachment = useCallback(
    (attachment: AttachmentDraft) => {
      if (attachment.kind !== 'image') {
        uploadAttachment(attachment);
        return;
      }
      const mimeType = resolveImageMimeType(attachment.filename, attachment.mimeType);
      const previewUrl = attachment.base64Data
        ? `data:${mimeType};base64,${attachment.base64Data}`
        : attachment.previewUrl;
      uploadAttachment({ ...attachment, mimeType, previewUrl });
    },
    [uploadAttachment],
  );

  const appendAttachmentFiles = useCallback(
    (files: FileList | File[]) => {
      const selectedFiles = Array.from(files);
      if (!selectedFiles.length) return;

      const remaining = MAX_ATTACHMENT_COUNT - attachments.length;
      if (remaining <= 0) {
        pushAttachmentAlert(t('chat.inputAttachment.attachmentCountExceeded', { limit: MAX_ATTACHMENT_COUNT }));
        return;
      }

      const filesToAdd = selectedFiles.slice(0, remaining);
      if (selectedFiles.length > remaining) {
        pushAttachmentAlert(
          t('chat.inputAttachment.attachmentCountPartialAdd', { limit: MAX_ATTACHMENT_COUNT, count: remaining }),
        );
      }

      const drafts = filesToAdd.reduce<AttachmentDraft[]>((items, file) => {
        const kind = resolveAttachmentKind(file, workMode === 'design');
        if (!kind) {
          const message = isForbiddenDocumentFile(file)
            ? t('chat.inputAttachment.forbiddenFileType', { name: file.name || t('chat.inputAttachment.unnamedFile') })
            : t('chat.inputAttachment.unsupportedFileType', {
                name: file.name || t('chat.inputAttachment.unnamedFile'),
              });
          pushAttachmentAlert(message);
          return items;
        }
        const localPath = getLocalFilePath(file);
        const base = {
          id: makeAttachmentId(file),
          kind,
          filename: file.name || (kind === 'document' ? `document-${Date.now()}` : `image-${Date.now()}`),
          mimeType:
            kind === 'image'
              ? resolveImageMimeType(file.name || '', file.type)
              : file.type || 'application/octet-stream',
          size: file.size,
          file,
          ...(localPath ? { localPath } : {}),
        };
        const validationError =
          kind === 'document'
            ? getDocumentValidationError(file, t, { filename: base.filename, localPath })
            : kind === 'video' || kind === 'audio'
              ? getAvValidationError(file, t)
              : getImageValidationError(file, t);
        if (validationError) {
          pushAttachmentAlert(validationError);
          items.push({
            ...base,
            status: 'error',
            error: validationError,
          });
          return items;
        }
        items.push({
          ...base,
          status: 'uploading',
        });
        return items;
      }, []);

      if (!drafts.length) return;

      setAttachments((prev) => [...prev, ...drafts]);
      drafts.forEach((draft) => {
        if (draft.status !== 'uploading') return;
        uploadAttachment(draft);
      });
    },
    [attachments, pushAttachmentAlert, uploadAttachment, t, workMode],
  );

  const appendLocalFilePicks = useCallback(
    (picks: LocalFilePick[]) => {
      if (!picks.length) return;

      const remaining = MAX_ATTACHMENT_COUNT - attachments.length;
      if (remaining <= 0) {
        pushAttachmentAlert(t('chat.inputAttachment.attachmentCountExceeded', { limit: MAX_ATTACHMENT_COUNT }));
        return;
      }

      const picksToAdd = picks.slice(0, remaining);
      if (picks.length > remaining) {
        pushAttachmentAlert(
          t('chat.inputAttachment.attachmentCountPartialAdd', { limit: MAX_ATTACHMENT_COUNT, count: remaining }),
        );
      }

      const drafts = picksToAdd.reduce<AttachmentDraft[]>((items, pick) => {
        if (pick.error === 'forbidden') {
          pushAttachmentAlert(t('chat.inputAttachment.forbiddenFileType', { name: pick.filename }));
          return items;
        }
        if (pick.error === 'image_too_large') {
          pushAttachmentAlert(
            t('chat.inputAttachment.imageSizeExceeded', {
              name: pick.filename,
              limit: formatAttachmentSize(MAX_IMAGE_BYTES),
            }),
          );
          return items;
        }
        if (pick.error === 'read_failed') {
          pushAttachmentAlert(t('chat.inputAttachment.readFileFailed', { name: pick.filename }));
          return items;
        }
        if (pick.error === 'too_large') {
          pushAttachmentAlert(
            t('chat.inputAttachment.fileSizeExceeded', {
              name: pick.filename,
              limit: formatAttachmentSize(MAX_FILE_BYTES),
            }),
          );
          return items;
        }
        if (pick.kind === 'image' && !pick.base64) {
          pushAttachmentAlert(t('chat.inputAttachment.readImageFailed', { name: pick.filename }));
          return items;
        }
        if (pick.kind === 'image' && pick.size > MAX_IMAGE_BYTES) {
          pushAttachmentAlert(
            t('chat.inputAttachment.imageSizeExceeded', {
              name: pick.filename,
              limit: formatAttachmentSize(MAX_IMAGE_BYTES),
            }),
          );
          return items;
        }

        const mimeType =
          pick.kind === 'image'
            ? resolveImageMimeType(pick.filename, pick.mime_type)
            : pick.mime_type || 'application/octet-stream';
        const draft: AttachmentDraft = {
          id: `${pick.filename}-${pick.size}-${generateUuidV4()}`,
          kind: pick.kind,
          filename: pick.filename,
          mimeType,
          size: pick.size,
          localPath: pick.path,
          status: 'uploading',
          ...(pick.kind === 'image' && pick.base64
            ? {
                base64Data: pick.base64,
                previewUrl: `data:${mimeType};base64,${pick.base64}`,
              }
            : {}),
          ...(pick.kind === 'document' && pick.base64 ? { base64Data: pick.base64 } : {}),
        };
        items.push(draft);
        return items;
      }, []);

      if (!drafts.length) return;
      setAttachments((prev) => [...prev, ...drafts]);
      drafts.forEach((draft) => {
        uploadAttachment(draft);
      });
    },
    [attachments, pushAttachmentAlert, uploadAttachment, t],
  );

  const openAttachmentPicker = useCallback(async () => {
    if (imageInputDisabled) return;
    setAttachMenuOpen(false);
    // Web 直接选择访问者电脑上的文件；桌面端通过原生桥接保留本机路径引用。
    if (!isDesktopBridgeReady && !isDesktopLocalFilePicker()) {
      if (fileInputRef.current) {
        setIsPreparingFiles(true);
        fileInputRef.current.click();
      } else {
        pushAttachmentAlert(t('chat.inputAttachment.filePickerFailed'));
      }
      return;
    }
    if (!isDesktopLocalFilePicker()) {
      pushAttachmentAlert(t('chat.inputAttachment.filePickerFailed'));
      return;
    }
    setIsPreparingFiles(true);
    const result = await selectLocalFiles(true);
    setIsPreparingFiles(false);
    if (result.ok) {
      appendLocalFilePicks(result.files);
      return;
    }
    if (result.reason === 'cancelled') {
      return;
    }
    pushAttachmentAlert(t('chat.inputAttachment.filePickerFailed'));
  }, [appendLocalFilePicks, imageInputDisabled, isDesktopBridgeReady, pushAttachmentAlert, t]);

  const acceptExternalLocalFilePicks = useCallback(
    (picks: LocalFilePick[]) => {
      if (!picks.length) return;
      if (imageInputDisabled) {
        pushAttachmentAlert(t('chat.addFileDisabled'));
        return;
      }
      appendLocalFilePicks(picks);
    },
    [appendLocalFilePicks, imageInputDisabled, pushAttachmentAlert, t],
  );

  const replaceDraftText = useCallback((text: string) => {
    const editor = inputRef.current;
    if (!editor) return;
    replaceComposerDraftText(editor, text);
    clearSelectedSkills(NEW_CONVERSATION_ID);
    useChatStore.getState().setInputValue(NEW_CONVERSATION_ID, readComposerText(editor), []);
    setComposerSuggestion(null);
    savedRangeRef.current = null;
    editor.focus();
    const selection = editor.ownerDocument.getSelection();
    selection?.selectAllChildren(editor);
    selection?.collapseToEnd();
  }, [clearSelectedSkills]);

  useImperativeHandle(
    ref,
    () => ({
      appendLocalFilePicks: acceptExternalLocalFilePicks,
      replaceDraft: replaceDraftText,
    }),
    [acceptExternalLocalFilePicks, replaceDraftText],
  );

  useEffect(() => {
    if (!isModeMenuOpen) return;

    const handlePointerDown = (event: PointerEvent) => {
      if (
        !modeMenuRef.current?.contains(event.target as Node) &&
        !modeMenuPortalRef.current?.contains(event.target as Node)
      ) {
        setIsModeMenuOpen(false);
      }
    };

    document.addEventListener('pointerdown', handlePointerDown);

    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
    };
  }, [isModeMenuOpen]);

  useLayoutEffect(() => {
    if (!isModeMenuOpen) return;
    function updateModeMenuPosition() {
      if (!modeMenuRef.current) return;
      const rect = modeMenuRef.current.getBoundingClientRect();
      setModeMenuAnchor(rect);
      const height = modeMenuPortalRef.current?.scrollHeight ?? 0;
      const below = window.innerHeight - rect.bottom;
      setMenuDirection(below >= height + MENU_GAP || below >= rect.top ? 'down' : 'up');
    }
    updateModeMenuPosition();
    window.addEventListener('resize', updateModeMenuPosition);
    window.addEventListener('scroll', updateModeMenuPosition, true);
    return () => {
      window.removeEventListener('resize', updateModeMenuPosition);
      window.removeEventListener('scroll', updateModeMenuPosition, true);
    };
  }, [isModeMenuOpen, modeOptions.length]);

  useEffect(() => {
    if (!attachMenuOpen) return;

    const handlePointerDown = (event: PointerEvent) => {
      // 授权/连接弹窗（ConnectTokenModal/CliAuthModal）现在 createPortal 到 document.body，不在
      // 下面任何 ref 的子树内——靠 data-connector-auth-modal 识别“点的是弹窗内部”，跳过关闭（与
      // ExtensionPickerPanel.tsx 的同款监听一致；bug 2026091001-001 portal 化后的回归修复）。
      if ((event.target as HTMLElement | null)?.closest?.('[data-connector-auth-modal]')) return;
      // Select 下拉面板同样门户挂到 body（data-select-panel），点选单位等选项时不视为外部点击，
      // 否则配置面板先于选项 click 卸载，选择丢失
      if ((event.target as HTMLElement | null)?.closest?.('[data-select-panel]')) return;
      if (
        !attachMenuRef.current?.contains(event.target as Node) &&
        !attachMenuPortalRef.current?.contains(event.target as Node) &&
        !extensionPanelRef.current?.contains(event.target as Node) &&
        !skillPanelRef.current?.contains(event.target as Node) &&
        !swarmflowConfigPanelRef.current?.contains(event.target as Node) &&
        !swarmflowConfigBtnRef.current?.contains(event.target as Node)
      ) {
        setAttachMenuOpen(false);
        setExtensionPanelOpen(false);
        setSkillPanelOpen(false);
        setSwarmflowConfigPanelOpen(false);
      }
    };

    document.addEventListener('pointerdown', handlePointerDown);

    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
    };
  }, [attachMenuOpen]);

  useLayoutEffect(() => {
    if (!attachMenuOpen) return;
    function updateAttachMenuPosition() {
      if (!attachMenuRef.current) return;
      const rect = attachMenuRef.current.getBoundingClientRect();
      setAttachMenuAnchor(rect);
      setAttachMenuDirection(resolveMenuDirection(rect.bottom, ATTACH_MENU_ESTIMATED_HEIGHT));
    }
    window.addEventListener('resize', updateAttachMenuPosition);
    window.addEventListener('scroll', updateAttachMenuPosition, true);
    return () => {
      window.removeEventListener('resize', updateAttachMenuPosition);
      window.removeEventListener('scroll', updateAttachMenuPosition, true);
    };
  }, [attachMenuOpen]);

  useEffect(() => {
    if (!attachmentMenuId) return;
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Element | null;
      if (target?.closest('.chat-input-attachment-menu') || target?.closest('.chat-input-attachment-remove')) {
        return;
      }
      setAttachmentMenuId(null);
    };

    document.addEventListener('pointerdown', handlePointerDown);

    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
    };
  }, [attachmentMenuId]);

  useEffect(() => {
    if (!composerSuggestion) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (composerFrameRef.current?.contains(target) || composerSuggestionMenuRef.current?.contains(target)) {
        return;
      }
      setComposerSuggestion(null);
    };

    document.addEventListener('pointerdown', handlePointerDown);
    return () => document.removeEventListener('pointerdown', handlePointerDown);
  }, [composerSuggestion]);

  useEffect(() => {
    if (!workMenuOpen) return;

    const handlePointerDown = (event: PointerEvent) => {
      if (!workMenuRef.current?.contains(event.target as Node)) {
        setWorkMenuOpen(null);
      }
    };
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') {
        setWorkMenuOpen(null);
      }
    };

    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);

    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [workMenuOpen]);

  useEffect(() => {
    if (autoFocusKey) {
      inputRef.current?.focus();
    }
  }, [autoFocusKey]);

  // 监听外部设置 inputValue 的事件（如编辑排队任务）
  useEffect(() => {
    const handler = (e: Event) => {
      const detail = (e as CustomEvent).detail as { sessionId: string; value: string };
      const sid = useChatStore.getState().activeSessionId;
      if (detail.sessionId === sid && inputRef.current) {
        inputRef.current.textContent = detail.value;
        inputRef.current.focus();
        // 将光标移到末尾
        const range = document.createRange();
        range.selectNodeContents(inputRef.current);
        range.collapse(false);
        const sel = window.getSelection();
        sel?.removeAllRanges();
        sel?.addRange(range);
      }
    };
    window.addEventListener('chat-input-sync', handler);
    return () => window.removeEventListener('chat-input-sync', handler);
  }, []);

  /** 从 contenteditable 提取纯文本（技能 chip 不进入纯文本，其它 token 展开为可提交文本） */
  const extractPlainText = useCallback((): string => {
    const el = inputRef.current;
    return el ? readComposerText(el) : '';
  }, []);

  // Capture before the next session's passive hydration replaces the editor DOM.
  useLayoutEffect(() => {
    const editor = inputRef.current;
    const sid = activeSessionId;
    if (!editor || !sid) return;
    return () => {
      const runtime = useChatStore.getState().runtimes[sid];
      const text = readComposerText(editor);
      // Sending or an external edit may already have replaced the stored draft.
      if (runtime && runtime.inputValue === text) {
        useChatStore.getState().setInputValue(sid, text, readComposerSkillPositions(editor));
      }
    };
  }, [activeSessionId]);

  // 切会话时用 inputValue 填充 contenteditable。技能 chip 由 selectedSkills 同步效果重建；
  // 有参斜杠 chip（如 /persist）写在纯文本里，这里还原成蓝色标签，避免切回后"标签消失"（#5771）。
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    const sid = useChatStore.getState().activeSessionId;
    if (!sid) return;
    const text = useChatStore.getState().runtimes[sid]?.inputValue ?? '';
    el.replaceChildren();
    const { command, rest } = splitComposerSlashChip(text);
    if (command) {
      const chip = document.createElement('span');
      chip.className = 'chat-input-chip-inline chat-input-chip-inline--slash-command';
      chip.setAttribute('contenteditable', 'false');
      chip.dataset.slashCommand = command;

      const prefix = document.createElement('span');
      prefix.className = 'chat-input-chip-inline__prefix';
      prefix.textContent = '/';

      const labelEl = document.createElement('span');
      labelEl.className = 'chat-input-chip-inline__label';
      labelEl.textContent = command;

      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'chat-input-chip-inline__remove';
      removeBtn.setAttribute('aria-label', 'remove slash command');
      removeBtn.innerHTML = closeSvg;
      removeBtn.addEventListener('click', (event) => {
        event.preventDefault();
        event.stopPropagation();
        const next = chip.nextSibling;
        if (next && next.nodeType === Node.TEXT_NODE) {
          const nextText = next.textContent || '';
          if (nextText.startsWith(' ')) {
            next.textContent = nextText.slice(1);
          }
        }
        chip.remove();
        const activeSid = useChatStore.getState().activeSessionId;
        if (activeSid) useChatStore.getState().setInputValue(activeSid, extractPlainText());
      });

      chip.append(prefix, labelEl, removeBtn);
      el.append(chip);
      el.append(document.createTextNode(rest || '\u200B'));
    } else {
      el.textContent = text;
    }
    const selection = window.getSelection();
    if (selection) {
      const range = document.createRange();
      range.selectNodeContents(el);
      range.collapse(false);
      selection.removeAllRanges();
      selection.addRange(range);
    }
  }, [activeSessionId, extractPlainText]);

  const composerConversationRef = useRef(conversationId);
  useEffect(() => {
    if (composerConversationRef.current === conversationId) return;
    composerConversationRef.current = conversationId;
    setComposerSuggestion(null);
    // Member IDs are scoped to a Team, even when two Teams use the same ID.
    // Preserve the draft but remove the old Team's member addressing tokens.
    const editor = inputRef.current;
    if (!editor) return;
    const tokens = editor.querySelectorAll<HTMLElement>(
      '[data-composer-token="member"]:not([data-composer-item-kind="asset"])',
    );
    if (!tokens.length) return;
    tokens.forEach((token) => token.remove());
    const sid = useChatStore.getState().activeSessionId;
    if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
  }, [conversationId, extractPlainText]);

  /** 从 contenteditable 提取富文本（chip 转成 {{skill:名称}} 标记，保留位置用于气泡交织渲染） */
  const extractRichContent = useCallback((): string => {
    const el = inputRef.current;
    if (!el) return '';
    let text = '';
    el.childNodes.forEach((node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        text += node.textContent || '';
      } else if (node.nodeType === Node.ELEMENT_NODE) {
        const elem = node as HTMLElement;
        if (elem.getAttribute('contenteditable') === 'false' && elem.dataset.slashCommand) {
          text += `/${elem.dataset.slashCommand}`;
        } else if (elem.getAttribute('contenteditable') === 'false' && elem.hasAttribute('data-skill')) {
          text += `{{skill:${elem.getAttribute('data-skill')}}}`;
        } else if (elem.getAttribute('contenteditable') === 'false' && elem.dataset.composerToken) {
          const prefix = elem.dataset.composerToken === 'role' ? '$' : '@';
          text += `${prefix}${elem.dataset.value || elem.textContent || ''}`;
        } else {
          text += elem.textContent || '';
        }
      }
    });
    return text.replace(/\u200B/g, '');
  }, []);

  const runGoalSlashAction = useCallback(
    async (sessionId: string, action: GoalSlashAction, objective?: string): Promise<GoalSlashSnapshot> => {
      if (action === 'get' && sessionId === NEW_CONVERSATION_ID) return null;

      if (action === 'set') {
        const normalizedObjective = objective?.trim() ?? '';
        if (!onSetGoal || !normalizedObjective) throw new Error('Goal setting is unavailable');
        if (sessionId === NEW_CONVERSATION_ID) {
          // 欢迎页没有真实 session：复用工具栏 Goal 的懒创建路径，
          // 由 App 在 session.create 成功后迁移 armed 状态并发出 command.goal set。
          useGoalStore.getState().setArmed(sessionId, true);
          onSubmit(normalizedObjective);
          return null;
        }
        queueOrAddGoalObjectiveMessage(sessionId, normalizedObjective);
        useGoalStore.getState().setArmed(sessionId, false);
        await onSetGoal(sessionId, normalizedObjective);
      } else {
        const handler =
          action === 'pause'
            ? onPauseGoal
            : action === 'resume'
              ? onResumeGoal
              : action === 'clear'
                ? onClearGoal
                : onRefreshGoal;
        if (!handler) throw new Error(`Goal ${action} is unavailable`);
        await handler(sessionId);
      }

      const goal = useGoalStore.getState().getRuntime(sessionId)?.goal;
      return goal ? { objective: goal.objective, status: goal.status } : null;
    },
    [onClearGoal, onPauseGoal, onRefreshGoal, onResumeGoal, onSetGoal, onSubmit],
  );

  // 企业版执行判断按命令目录的勾选结果：未勾选的命令或参数不执行，按普通文本发送。
  const slashExecutionOptions = useCallback(
    (name: string) => {
      if (!enterprise) return {};
      const meta = slashCommands.find((command) => command.name.toLowerCase() === name.toLowerCase());
      return { enterprise: true, allowedArgs: meta ? meta.allowed_args : null };
    },
    [enterprise, slashCommands],
  );

  const executeSlashCommand = useCallback(
    async (command: SlashCommand, context: SlashCommandContext, args: string) => {
      // /plan 是计划开关的命令入口。两条调用路径都汇聚到这里：
      //   1) handleSubmit 里精确输入 `/plan` 回车
      //   2) insertComposerToken 里在建议菜单选中 /plan（回车或点击）
      // 能否切换由 planModeGate 统一判断，与输入框旁的 Plan 开关、下拉菜单项、
      // 「计划」chip 关闭按钮同一套限制（会话进行中 / 等待 ask_user 回答 /
      // 有未完成目标）。命中就弹轻量提示条、消费掉这次输入，不翻转开关、
      // 不入会话历史、不发消息。
      if (command.name === 'plan') {
        const decision = evaluatePlanToggle(activeSessionId, !planActive);
        if (!decision.ok) {
          if (decision.reason) pushAttachmentAlert(t(decision.reason));
          return;
        }
      }
      // bugfix 2026092201 bug001 子问题 3：`/goal`（不带目标正文——handleSubmit 精确输入
      // `/goal` 回车，或 insertComposerToken 在建议菜单选中后立即走到这里）与 `/plan` 对齐，
      // 选中/回车即"武装"、立刻显示"目标"tag，不再只插入一个占位 chip、什么状态都不改。
      // 带目标正文的 `/goal set <objective>`、`/goal <objective>` 一次性单发用法不受影响，
      // args 非空会跳过这里、继续走下面 command.execute 的正常解析。互斥判断统一走
      // goalModeGate，和"+"菜单的目标开关共用同一套决策层，不再各自定制。
      if (command.name === 'goal' && args.trim() === '') {
        const decision = evaluateGoalArm(activeSessionId, true);
        if (!decision.ok) {
          if (decision.reason) pushAttachmentAlert(t(decision.reason));
          return;
        }
        applyGoalArm(activeSessionId, true);
        return;
      }
      if (command.name !== 'compact') {
        await command.execute(context, args);
        return;
      }

      const sessionId = context.sessionId;
      if (useCompactStarts.getState().has(sessionId)) return;

      useCompactStarts.setState((starts) => new Map(starts).set(sessionId, Date.now()), true);
      try {
        await command.execute(context, args);
      } finally {
        useCompactStarts.setState((starts) => {
          const next = new Map(starts);
          next.delete(sessionId);
          return next;
        }, true);
      }
    },
    [activeSessionId, planActive, pushAttachmentAlert, t],
  );

  const handleSubmit = useCallback(async () => {
    if (composerDisabled || isListening || isTranscribing
      || submittingSessionsRef.current.has(useChatStore.getState().activeSessionId ?? NEW_CONVERSATION_ID)) return;
    if (
      enterprise &&
      isTeamMode &&
      (useChatStore.getState().activeSessionId ?? NEW_CONVERSATION_ID) === NEW_CONVERSATION_ID &&
      teamCreateBlocked
    ) {
      if (teamQuotaHint) pushAttachmentAlert(teamQuotaHint);
      return;
    }

    // 用富文本（含 chip 标记）作为发送内容，气泡可交织渲染技能
    const richContent = extractRichContent();
    const trimmedBase = richContent.trim();

    // 拦截当前模式支持的斜杠命令：控制命令不走 chat.send / 队列 / 中断逻辑。
    // Team 模式下注册命令仍以普通文本发送。
    if (trimmedBase.startsWith('/')) {
      const { name, args } = parseSlashLine(trimmedBase);
      const cmd = findSlashCommand(name);
      const slashSid = useChatStore.getState().activeSessionId;
      const slashMode = useSessionStore.getState().getRuntime(slashSid)?.mode ?? mode;
      if (cmd && shouldExecuteRegisteredSlashCommand(name, args, slashMode, slashExecutionOptions(name))) {
        if (!canUseSlashCommand(cmd, Boolean(slashSid && slashSid !== NEW_CONVERSATION_ID))) {
          pushAttachmentAlert(t('chat.commandRequiresSession'));
          return;
        }
        if (cmd.name === 'goal' && parseGoalSlashArgs(args).action === 'set' && readyMediaItems.length > 0) {
          pushAttachmentAlert(t('chat.goalAttachmentsBlocked'));
          return;
        }
        if (slashSid) useChatStore.getState().setInputValue(slashSid, '');
        releaseUnsentUploads(attachmentsRef.current);
        setAttachments([]);
        setAttachmentAlerts([]);
        if (inputRef.current) inputRef.current.innerHTML = '';
        setComposerSuggestion(null);
        void executeSlashCommand(
          cmd,
          {
            sessionId: slashSid ?? NEW_CONVERSATION_ID,
            mode: slashMode,
            inputLine: trimmedBase,
            addMessage: useChatStore.getState().addMessage,
            updateMessage: useChatStore.getState().updateMessage,
            submitMessage: onSubmit,
            forkConversation: onForkSession,
            runGoalAction: runGoalSlashAction,
            confirmGoalOverwrite,
          },
          args,
        );
        return;
      }
    }
    const readyDrafts = attachments.filter(
      (attachment) =>
        attachment.status === 'ready' &&
        (Boolean(pickString(attachment.persistedMediaItem?.path)) || Boolean(attachment.base64Data)),
    );
    // @名称 -> 文件路径的引用笔记不在这里加：这条消息可能还在往后端落盘（欢迎页第一条消息甚至
    // 连 session 都还没建），此刻能查到的已登记素材是不完整的。真正的笔记在 useWebSocket.sendMessage
    // 里、落盘拿到路径之后统一补，同时也覆盖本会话之前已经登记过的素材。
    const trimmed = buildSubmitContent(
      trimmedBase,
      readyDrafts,
      normalizePreferenceLanguage(i18n.resolvedLanguage ?? i18n.language),
    );
    // Materialize skill markers when the store holds a selection that the
    // editor DOM does not reflect (e.g. insertSkillChip skipped during IME
    // composition). Without this, a skill-only send produces an empty
    // `trimmed`, which the team onSubmit / plain-text onInterrupt channels
    // silently drop, and the post-send clear below swallows the selection.
    const submitContent = materializeComposerSkills(trimmed, selectedSkills);
    const editor = inputRef.current;
    const skillDraft = selectedSkills.length > 0 && editor
      ? { text: readComposerText(editor), selectedSkills: [...selectedSkills], positions: readComposerSkillPositions(editor) }
      : undefined;
    const hasReadyMedia = readyMediaItems.length > 0;
    // Block only when there is neither text, a ready attachment, nor a
    // selected skill to send.
    if ((!trimmedBase && !hasReadyMedia && selectedSkills.length === 0) || hasUploadingAttachments || hasAttachmentErrors || isPreparingFiles) return;
    if (ptcDisabledReadOnly) {
      pushAttachmentAlert(t('chat.ptc.disabledNotice'));
      return;
    }
    if (ptcNeedsFullAccess) {
      pushAttachmentAlert(t('chat.ptc.requiresFullAccessNotice'));
      return;
    }
    if (permissionChangeWaitsForIdle) {
      pushAttachmentAlert(t('chat.sessionModeSwitch.busy'));
      return;
    }

    // In agent mode attachments queue with the task (taskQueue carries mediaItems).
    // Other non-team modes still go through the text-only onInterrupt channel where
    // attachments would be lost, so keep blocking there.
    if (isInterruptible && !isTeamMode && !isAgentMode && hasReadyMedia) return;

    // Design landing validates models after the click. The composer used to
    // clear before that check finished, so a missing model wiped the prompt.
    if (isDesignLanding) {
      if (designLandingGateRef.current) return;
      designLandingGateRef.current = true;
      setCheckingDesignModels(true);
      let modelProblem: string | null = null;
      try {
        modelProblem = await designLandingModelProblem();
      } finally {
        designLandingGateRef.current = false;
        setCheckingDesignModels(false);
      }
      if (modelProblem) return;
      // Navigation or an external draft update can still happen while the editor is locked.
      const stillOnDesignLanding = useChatStore.getState().activeSessionId === NEW_CONVERSATION_ID
        && useWorkspaceStore.getState().workMode === 'design';
      if (!stillOnDesignLanding || !inputRef.current || extractRichContent() !== richContent) return;
      const currentAttachments = attachmentsRef.current;
      if (currentAttachments.length !== attachments.length
        || currentAttachments.some((item, index) => item !== attachments[index])) return;
    }

    const sid = useChatStore.getState().activeSessionId;
    const submitCurrent = async () => {
      const submittedId = sid ?? NEW_CONVERSATION_ID;
      submittingSessionsRef.current.add(submittedId);
      setSubmittingSessions(new Set(submittingSessionsRef.current));
      try {
        const accepted = (await onSubmit(submitContent, readyMediaItems)) !== false;
        if (!accepted && useSessionStore.getState().getRuntime(submittedId)) {
          for (const skill of selectedSkills) useSessionStore.getState().addSelectedSkill(submittedId, skill);
        }
        return accepted;
      } catch {
        if (useSessionStore.getState().getRuntime(submittedId)) {
          for (const skill of selectedSkills) useSessionStore.getState().addSelectedSkill(submittedId, skill);
        }
        pushAttachmentAlert(t('network.requestFailed'));
        return false;
      } finally {
        submittingSessionsRef.current.delete(submittedId);
        setSubmittingSessions(new Set(submittingSessionsRef.current));
      }
    };
    let sentViaTaskQueue = false;
    if (sid && promptWaitsForModeSwitch(sid, useChatStore.getState().getRuntime(sid)?.modeSwitchPending)) {
      // The user switched mode before this prompt: it waits in the queue and is
      // sent in the committed mode. A goal cannot wait there, so its draft stays.
      if ((goalArmed && trimmedBase) || pendingPermissionChange) {
        pushAttachmentAlert(t('chat.sessionModeSwitch.busy'));
        return;
      }
      useChatStore.getState().addToTaskQueue(sid, submitContent, readyMediaItems, skillDraft);
      sentViaTaskQueue = true;
    } else if (goalArmed && trimmedBase && sid && onSetGoal && sid !== NEW_CONVERSATION_ID) {
      // command.goal carries a text objective only; silently dropping attachments
      // would make users believe they were sent, so block explicitly with an alert.
      if (readyMediaItems.length > 0) {
        pushAttachmentAlert(t('chat.goalAttachmentsBlocked'));
        return;
      }
      // command.goal 立刻发出（GoalBar「已设置」）；忙碌时用户气泡暂存，答完再入列。
      queueOrAddGoalObjectiveMessage(sid, trimmedBase);
      useGoalStore.getState().setArmed(sid, false);
      onSetGoal(sid, trimmedBase);
    } else if (goalArmed && trimmedBase && sid === NEW_CONVERSATION_ID) {
      // 欢迎页尚无真实 session，armed 状态先保留，交给 App.tsx 的 handleSendMessage
      // 在 session.create 成功、拿到真实 session id 后再落地消息 + 调 onSetGoal
      if (!(await submitCurrent())) return;
    } else if (isTeamMode) {
      if (!teamFollowUpLiveReady(enterprise, sid, getTeamSessionLive(), NEW_CONVERSATION_ID)) return;
      if (!(await submitCurrent())) return;
    } else if (queuePaused && isAgentMode && sid) {
      // 队列已暂停时，弹窗提示用户选择
      const queueLen = useChatStore.getState().getRuntime(sid)?.taskQueue.length ?? 0;
      const shouldClear = window.confirm(t('chat.queuePausedConfirm', { count: queueLen }));
      if (shouldClear) {
        // 清空队列并发送
        useChatStore.getState().clearTaskQueue(sid);
        useChatStore.getState().setQueuePaused(sid, false);
        if (!(await submitCurrent())) return;
      } else {
        // 保持队列，新消息加入队列
        useChatStore.getState().addToTaskQueue(sid, submitContent, readyMediaItems, skillDraft);
        sentViaTaskQueue = true;
      }
    } else if (isInterruptible) {
      if (isAgentMode) {
        if (sid) {
          useChatStore.getState().addToTaskQueue(sid, submitContent, readyMediaItems, skillDraft);
          sentViaTaskQueue = true;
          // 目标 active 但当前没有任务在处理时，常规的自动排空触发点不会命中，主动兜底一次
          onDrainTaskQueueIfIdle?.(sid);
        }
      } else {
        onInterrupt(submitContent);
      }
    } else {
      if (!(await submitCurrent())) return;
    }
    if (sid) {
      useChatStore.getState().setInputValue(sid, '');
    }
    if (sid && useChatStore.getState().activeSessionId !== sid) {
      clearAttachmentDrafts(sid);
      if (!sentViaTaskQueue) clearSelectedSkills(sid);
      return;
    }
    setAttachments([]);
    setAttachmentAlerts([]);

    // 清空 contenteditable 内容
    if (inputRef.current) {
      inputRef.current.innerHTML = '';
    }
    // Direct submission has now confirmed handoff; queued skills remain for their later drain.
    const queuedToNewConversation = sid === NEW_CONVERSATION_ID;
    if (sid && !queuedToNewConversation && !sentViaTaskQueue) {
      clearSelectedSkills(sid);
    }
    setComposerSuggestion(null);
  }, [
    attachments,
    clearSelectedSkills,
    executeSlashCommand,
    slashExecutionOptions,
    extractRichContent,
    readyMediaItems,
    hasUploadingAttachments,
    hasAttachmentErrors,
    isPreparingFiles,
    composerDisabled,
    isDesignLanding,
    isListening,
    isTranscribing,
    isInterruptible,
    onSubmit,
    onForkSession,
    runGoalSlashAction,
    onInterrupt,
    mode,
    isAgentMode,
    isTeamMode,
    enterprise,
    teamCreateBlocked,
    teamQuotaHint,
    queuePaused,
    goalArmed,
    onSetGoal,
    onDrainTaskQueueIfIdle,
    pushAttachmentAlert,
    releaseUnsentUploads,
    selectedSkills,
    pendingPermissionChange,
    permissionChangeWaitsForIdle,
    t,
  ]);

  const trimmedDraft = inputValue.trim();
  const hasTextDraft = trimmedDraft.length > 0;
  // Attachments / listening count as "composer busy" so Stop stays hidden while
  // preparing a follow-up. A pending approval keeps Stop available and blocks Send.
  const hasDraft = hasTextDraft || attachments.length > 0 || isListening || isTranscribing;
  const isImageInterruptBlocked = isInterruptible && !isTeamMode && !isAgentMode && readyMediaItems.length > 0;
  const hasRunningWork = (isProcessing && !isPaused) || ownerOrganizationIsProcessing;
  const showStop = !landingSubmitting && hasRunningWork && (!hasDraft || hasPendingQuestion);
  const hasReadyMedia = readyMediaItems.length > 0;
  const canSubmit =
    showStop ||
    (!composerDisabled &&
      !isListening &&
      !isTranscribing &&
      teamLiveReady &&
      (hasTextDraft || hasReadyMedia || selectedSkills.length > 0) &&
      !isLoadingHistory &&
      !isImageInterruptBlocked &&
      !hasUploadingAttachments &&
      !hasAttachmentErrors &&
      !isPreparingFiles);

  const handleSendButtonClick = useCallback(() => {
    if (landingSubmitting) return;
    if (showStop) {
      onCancel();
      return;
    }

    handleSubmit();
  }, [landingSubmitting, handleSubmit, showStop, onCancel]);

  const fullDuplexActionEligible =
    !showStop &&
    !composerDisabled &&
    attachments.length === 0 &&
    !isListening &&
    !isTranscribing &&
    !isLoadingHistory;

  const getCurrentComposerTrigger = useCallback((): ComposerSuggestionState | null => {
    const el = inputRef.current;
    const selection = window.getSelection();
    if (!el || !selection || selection.rangeCount === 0) return null;
    const range = selection.getRangeAt(0);
    if (!range.collapsed || !el.contains(range.commonAncestorContainer)) return null;

    const beforeText = readComposerTextBefore(el, range).replace(/\u00A0/g, ' ');
    const skillSuggestion = getSkillArgumentSuggestion(beforeText);
    if (skillSuggestion) return skillSuggestion;
    const slashArgSuggestion = getSlashCommandArgSuggestion(
      beforeText,
      getWebSlashCommandsForMode(slashCommands, mode, enterprise),
    );
    if (slashArgSuggestion) return slashArgSuggestion;
    const slashMatch = beforeText.match(/(?:^|\s)(\/)([a-zA-Z][\w-]*)?$/);
    if (slashMatch) {
      return { kind: 'slash', query: slashMatch[2] ?? '' };
    }
    const match = beforeText.match(/([@$])([\p{L}\p{N}_\-\u4e00-\u9fa5]*)$/u);
    if (!match) return null;

    return {
      kind: match[1] === '@' ? 'member' : 'role',
      query: match[2] || '',
    };
  }, [enterprise, mode, slashCommands]);

  const updateComposerSuggestion = useCallback(() => {
    const trigger = getCurrentComposerTrigger();
    if (!trigger) {
      setComposerSuggestion(null);
      return;
    }
    // slash 指令不依赖团队成员，即便没有可 @ 的成员也照常弹出
    if (
      trigger.kind !== 'slash' &&
      trigger.kind !== 'skill' &&
      trigger.kind !== 'slashArg' &&
      mentionCandidates.length === 0
    ) {
      setComposerSuggestion(null);
      return;
    }
    setComposerSuggestion(trigger);
  }, [getCurrentComposerTrigger, mentionCandidates.length]);

  const setRangeStartByTextOffset = useCallback((range: Range, root: HTMLElement, offset: number) => {
    setComposerRangeStartByTextOffset(range, root, offset);
  }, []);

  const insertComposerToken = useCallback(
    (
      kind: ComposerSuggestionKind,
      value: string,
      label: string,
      slashItemKind?: 'command' | 'skill' | 'asset' | 'arg',
      slashTakesArgs?: boolean,
    ) => {
      const el = inputRef.current;
      const selection = window.getSelection();
      if (!el || !selection || selection.rangeCount === 0) return;
      const range = selection.getRangeAt(0);
      if (!el.contains(range.commonAncestorContainer)) return;

      if (kind === 'slashArg') {
        const trigger = getCurrentComposerTrigger();
        if (trigger?.kind !== 'slashArg') return;
        const caret = readComposerTextBefore(el, range).length;
        const edit = getSlashArgumentReplacement(extractPlainText(), caret, trigger, value);
        const endRange = range.cloneRange();
        setRangeStartByTextOffset(endRange, el, edit.end);
        range.setEnd(endRange.startContainer, endRange.startOffset);
        setRangeStartByTextOffset(range, el, edit.start);
        range.deleteContents();
        const textNode = document.createTextNode(edit.text);
        range.insertNode(textNode);
        range.setStartAfter(textNode);
        range.collapse(true);
        selection.removeAllRanges();
        selection.addRange(range);
        const sid = useChatStore.getState().activeSessionId;
        if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
        setComposerSuggestion(null);
        el.focus();
        return;
      }

      if (kind === 'skill') {
        const trigger = getCurrentComposerTrigger();
        if (trigger?.kind !== 'skill') return;
        const caret = readComposerTextBefore(el, range).length;
        const edit = getSkillArgumentReplacement(extractPlainText(), caret, trigger, value);
        const endRange = range.cloneRange();
        setRangeStartByTextOffset(endRange, el, edit.end);
        range.setEnd(endRange.startContainer, endRange.startOffset);
        setRangeStartByTextOffset(range, el, edit.start);
        range.deleteContents();
        const text = document.createTextNode(edit.text);
        range.insertNode(text);
        range.setStartAfter(text);
        range.collapse(true);
        selection.removeAllRanges();
        selection.addRange(range);
        const sid = useChatStore.getState().activeSessionId;
        if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
        setComposerSuggestion(null);
        el.focus();
        return;
      }

      // slash 选中
      if (kind === 'slash') {
        if (slashItemKind === 'skill') {
          const slashSid = useChatStore.getState().activeSessionId;
          const slashRuntime = slashSid ? useSessionStore.getState().getRuntime(slashSid) : undefined;
          if (
            slashSid &&
            isAgentGroupSelected(
              slashRuntime?.mode,
              slashRuntime?.agentGroupSelectionIntent,
              slashRuntime?.agentGroupBinding,
              slashRuntime?.agentGroupBindingPending,
            )
          ) {
            setComposerSuggestion(null);
            return;
          }
          const trigger = getCurrentComposerTrigger();
          if (trigger) {
            const beforeTextLength = readComposerTextBefore(el, range).length;
            const triggerLength = trigger.query.length + 1;
            setRangeStartByTextOffset(range, el, Math.max(0, beforeTextLength - triggerLength));
            range.deleteContents();
          }
          savedRangeRef.current = range.cloneRange();
          if (slashSid) useSessionStore.getState().addSelectedSkill(slashSid, value);
          insertSkillChipRef.current(value);
          setComposerSuggestion(null);
          return;
        }
        const slashSid = useChatStore.getState().activeSessionId;
        const slashMode = useSessionStore.getState().getRuntime(slashSid)?.mode ?? mode;
        const slashCmd = findSlashCommand(value);
        if (!slashCmd || !shouldExecuteRegisteredSlashCommand(value, '', slashMode, slashExecutionOptions(value))) {
          setComposerSuggestion(null);
          return;
        }
        if (!canUseSlashCommand(slashCmd, Boolean(slashSid && slashSid !== NEW_CONVERSATION_ID))) {
          pushAttachmentAlert(t('chat.commandRequiresSession'));
          return;
        }
        // 无参命令（/fork、/plan、/compact）：选中即执行，不插入文本、不再等回车。
        // `/fork title`、`/plan hi` 这类手工输入不走此选中路径，提交时会被当作普通消息。
        // `/goal` 后端元数据是 takesArgs:true（要支持 `/goal <objective>` 一次性单发），但
        // "不带正文、从建议菜单选中"这一种情况要跟 /plan 对齐——选中即武装、清空输入框，不再
        // 插入占位 chip（bugfix 2026092201 bug001 子问题 3），所以这里单独把 'goal' 也纳入
        // 这条"选中即执行"分支；executeSlashCommand 内部会按 args 是否为空区分"武装"还是
        // 走 goalCommand 正常解析。
        if (slashCmd && (slashTakesArgs === false || slashCmd.name === 'goal')) {
          const trigger = getCurrentComposerTrigger();
          if (trigger) {
            const beforeTextLength = readComposerTextBefore(el, range).length;
            const triggerLength = trigger.query.length + 1; // '/' + query
            setRangeStartByTextOffset(range, el, Math.max(0, beforeTextLength - triggerLength));
            range.deleteContents();
          }
          if (slashSid) {
            useChatStore.getState().setInputValue(slashSid, extractPlainText());
          }
          setComposerSuggestion(null);
          el.focus();
          void executeSlashCommand(
            slashCmd,
            {
              sessionId: slashSid ?? NEW_CONVERSATION_ID,
              mode: slashMode,
              inputLine: `/${value}`,
              addMessage: useChatStore.getState().addMessage,
              updateMessage: useChatStore.getState().updateMessage,
              submitMessage: onSubmit,
              forkConversation: onForkSession,
              runGoalAction: runGoalSlashAction,
              confirmGoalOverwrite,
            },
            '',
          );
          return;
        }
        // 有参命令（如 /persist）：把 "/query" 替换成蓝色原子 chip。提取文本时再还原为
        // "/<name>"，因此视觉表现和技能一致，同时保留既有命令解析/提交语义。
        const trigger = getCurrentComposerTrigger();
        if (trigger) {
          const beforeTextLength = readComposerTextBefore(el, range).length;
          const triggerLength = trigger.query.length + 1; // '/' + query
          setRangeStartByTextOffset(range, el, Math.max(0, beforeTextLength - triggerLength));
          range.deleteContents();
        }
        const chip = document.createElement('span');
        chip.className = 'chat-input-chip-inline chat-input-chip-inline--slash-command';
        chip.setAttribute('contenteditable', 'false');
        chip.dataset.slashCommand = value;

        const prefix = document.createElement('span');
        prefix.className = 'chat-input-chip-inline__prefix';
        prefix.textContent = '/';

        const labelEl = document.createElement('span');
        labelEl.className = 'chat-input-chip-inline__label';
        labelEl.textContent = label.replace(/^\/+/, '');

        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'chat-input-chip-inline__remove';
        removeBtn.setAttribute('aria-label', 'remove slash command');
        removeBtn.innerHTML = closeSvg;
        removeBtn.addEventListener('click', (event) => {
          event.preventDefault();
          event.stopPropagation();
          const next = chip.nextSibling;
          if (next && next.nodeType === Node.TEXT_NODE) {
            const nextText = next.textContent || '';
            if (nextText.startsWith(' ')) {
              next.textContent = nextText.slice(1);
            }
          }
          chip.remove();
          const sid = useChatStore.getState().activeSessionId;
          if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
        });

        chip.append(prefix, labelEl, removeBtn);
        range.insertNode(chip);
        const spacer = document.createTextNode(' ');
        chip.after(spacer);
        range.setStartAfter(spacer);
        range.setEndAfter(spacer);
        selection.removeAllRanges();
        selection.addRange(range);
        const sid = useChatStore.getState().activeSessionId;
        if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
        setComposerSuggestion(null);
        el.focus();
        // Keep the argument picker flowing after selecting a command chip.
        updateComposerSuggestion();
        return;
      }

      const trigger = getCurrentComposerTrigger();
      if (trigger) {
        const beforeTextLength = readComposerTextBefore(el, range).length;
        const triggerLength = trigger.query.length + 1;
        setRangeStartByTextOffset(range, el, Math.max(0, beforeTextLength - triggerLength));
        range.deleteContents();
      }

      const chip = document.createElement('span');
      chip.className = `chat-input-chip-inline chat-input-chip-inline--${kind}`;
      chip.setAttribute('contenteditable', 'false');
      chip.dataset.composerToken = kind;
      chip.dataset.composerItemKind = slashItemKind ?? kind;
      chip.dataset.value = value;
      chip.setAttribute('data-testid', 'chat-panel-composer-token');
      chip.dataset.variant = value;

      const prefix = document.createElement('span');
      prefix.className = 'chat-input-chip-inline__prefix';
      prefix.textContent = kind === 'role' ? '$' : '@';

      const labelEl = document.createElement('span');
      labelEl.className = 'chat-input-chip-inline__label';
      labelEl.textContent = label;

      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'chat-input-chip-inline__remove';
      removeBtn.setAttribute('aria-label', kind === 'role' ? 'remove role' : 'remove member');
      removeBtn.innerHTML = closeSvg;
      removeBtn.addEventListener('click', (event) => {
        event.preventDefault();
        event.stopPropagation();
        const next = chip.nextSibling;
        if (next && next.nodeType === Node.TEXT_NODE) {
          const nextText = next.textContent || '';
          if (nextText === '\u200B') {
            next.remove();
          } else if (nextText.startsWith(' ')) {
            next.textContent = nextText.slice(1);
          }
        }
        chip.remove();
        const sid = useChatStore.getState().activeSessionId;
        if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
      });

      chip.append(prefix, labelEl, removeBtn);
      range.insertNode(chip);

      const spacer = document.createTextNode(' ');
      chip.after(spacer);
      range.setStartAfter(spacer);
      range.setEndAfter(spacer);
      selection.removeAllRanges();
      selection.addRange(range);

      const sid = useChatStore.getState().activeSessionId;
      if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
      setComposerSuggestion(null);
      el.focus();
    },
    [
      executeSlashCommand,
      slashExecutionOptions,
      extractPlainText,
      getCurrentComposerTrigger,
      releaseUnsentUploads,
      mode,
      onForkSession,
      onSubmit,
      runGoalSlashAction,
      pushAttachmentAlert,
      setRangeStartByTextOffset,
      t,
      updateComposerSuggestion,
    ],
  );

  const notifyKVCInputIntent = useCallback(() => {
    if (!activeSessionId) return;
    onInputIntent?.(activeSessionId);
  }, [activeSessionId, onInputIntent]);

  const handleKeyDown = useCallback(
    (e: KeyboardEvent<HTMLDivElement>) => {
      // keydown is the most reliable signal in the current Web frontend. Keep
      // beforeinput/input/paste below as IME and WebView compatibility paths.
      const isPrintableKey = e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey;
      const isPasteShortcut = (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v';
      if (isPrintableKey || isPasteShortcut) {
        notifyKVCInputIntent();
      }
      if (composerSuggestion) {
        if (e.key === 'Escape') {
          e.preventDefault();
          setComposerSuggestion(null);
          return;
        }

        if (e.key === 'ArrowDown') {
          e.preventDefault();
          setComposerSuggestionNavigationMode('keyboard');
          moveComposerSuggestionHighlight(1);
          return;
        }

        if (e.key === 'ArrowUp') {
          e.preventDefault();
          setComposerSuggestionNavigationMode('keyboard');
          moveComposerSuggestionHighlight(-1);
          return;
        }

        if ((e.key === 'Enter' || e.key === 'Tab') && !e.shiftKey) {
          if (isImeCompositionKey(e.nativeEvent, isComposingRef.current)) return;
          const item = composerSuggestionItems[composerSuggestionIndex];
          if (!item && composerSuggestion.kind !== 'slash') {
            // 无匹配候选（未匹配的 @/$、无参数候选的技能命令等）时不再吞掉 Enter：
            // 关闭浮层并回退到普通提交；slash 保留下方自身的提交守卫逻辑。
            setComposerSuggestion(null);
            if (e.key === 'Enter') {
              e.preventDefault();
              handleSubmit();
            }
            return;
          }
          e.preventDefault();
          if (e.key === 'Enter' && composerSuggestion.kind === 'slash') {
            // 完整受限命令优先走提交守卫，避免过滤后误选名称/描述匹配的技能。
            const content = extractRichContent();
            const { name, args } = parseSlashLine(content);
            const command = findSlashCommand(name);
            const slashSid = useChatStore.getState().activeSessionId;
            const slashMode = useSessionStore.getState().getRuntime(slashSid)?.mode ?? mode;
            if (
              command &&
              shouldExecuteRegisteredSlashCommand(name, args, slashMode, slashExecutionOptions(name)) &&
              (!item || !canUseSlashCommand(command, Boolean(slashSid && slashSid !== NEW_CONVERSATION_ID)))
            ) {
              handleSubmit();
              return;
            }
            if (!item && !content.trimStart().startsWith('/')) {
              handleSubmit();
              return;
            }
          }
          if (item && !item.disabled) {
            insertComposerToken(composerSuggestion.kind, item.id, item.label, item.itemKind, item.takesArgs);
          }
          return;
        }
      }

      if ((e.key === 'Tab' || e.key === 'ArrowRight') && !e.shiftKey && !isImeCompositionKey(e.nativeEvent, isComposingRef.current)
          && !extractPlainText().trim() && onEmptyComposerTab?.()) {
        e.preventDefault();
        return;
      }

      if (e.key !== 'Enter' || e.shiftKey) return;
      if (isImeCompositionKey(e.nativeEvent, isComposingRef.current)) return;
      e.preventDefault();
      handleSubmit();
    },
    [
      composerSuggestion,
      composerSuggestionIndex,
      composerSuggestionItems,
      extractRichContent,
      handleSubmit,
      insertComposerToken,
      mode,
      moveComposerSuggestionHighlight,
      notifyKVCInputIntent,
      onEmptyComposerTab,
      slashExecutionOptions,
    ],
  );

  /**
   * Start KVC preparation on the leading edge of a real editor insertion.
   * `onInput` remains below as a compatibility fallback for WebViews that do
   * not expose a useful beforeinput event.
   */
  const handleEditorBeforeInput = useCallback(
    (event: FormEvent<HTMLDivElement>) => {
      const nativeEvent = event.nativeEvent as InputEvent;
      if (String(nativeEvent.inputType || '').startsWith('insert')) {
        notifyKVCInputIntent();
      }
    },
    [notifyKVCInputIntent],
  );

  /** contenteditable 输入时同步纯文本到 store + 联动 selectedSkills */
  const handleEditorInput = useCallback(() => {
    const sid = useChatStore.getState().activeSessionId;
    if (!sid) return;
    // 提取纯文本
    let text = extractPlainText();
    const editor = inputRef.current;
    // Browsers leave empty line-break wrappers after deletion, preventing :empty placeholders.
    if (editor && !isComposingRef.current && !text.trim()
      && !editor.querySelector('[contenteditable="false"], img')) {
      editor.replaceChildren();
      text = '';
    }
    useChatStore.getState().setInputValue(sid, text);
    if (text.trim() && sid !== NEW_CONVERSATION_ID) {
      notifyKVCInputIntent();
    }
    // 联动 selectedSkills：扫描 contenteditable 现有 chip，移除已不在的技能（backspace 删除等情况）
    const el = inputRef.current;
    if (el) {
      const existingSkills = new Set<string>();
      el.querySelectorAll('[data-skill]').forEach((chip) => {
        const name = chip.getAttribute('data-skill');
        if (name) existingSkills.add(name);
      });
      const store = useSessionStore.getState();
      const current = store.runtimes[sid]?.selectedSkills ?? [];
      current.forEach((skill) => {
        if (!existingSkills.has(skill)) {
          store.removeSelectedSkill(sid, skill);
        }
      });
    }
    updateComposerSuggestion();
  }, [extractPlainText, notifyKVCInputIntent, updateComposerSuggestion]);

  /** 保存当前光标位置（用于技能插入时定位） */
  const saveSelection = useCallback(() => {
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0) return;
    const range = sel.getRangeAt(0);
    // 仅当光标在 contenteditable 内时保存
    if (inputRef.current && inputRef.current.contains(range.commonAncestorContainer)) {
      savedRangeRef.current = range.cloneRange();
    }
  }, []);

  const handleFileInputChange = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      setIsPreparingFiles(false);
      const files = event.target.files;
      if (files) {
        void appendAttachmentFiles(files);
      }
      event.target.value = '';
    },
    [appendAttachmentFiles],
  );

  const handleDesktopFilePaste = useCallback(
    (event: ClipboardEvent | globalThis.ClipboardEvent) => {
      if (!isDesktopBridgeReady && !isDesktopLocalFilePicker()) return false;

      const target = event.target as Node | null;
      const shell = inputRef.current?.closest('.chat-panel-shell');
      if (!shell || !target || !shell.contains(target)) return false;

      const hasBrowserFiles = clipboardHasFileItems(event.clipboardData);
      // Capture File blobs before any await; clipboardData can become unavailable.
      const imageFiles = hasBrowserFiles ? getClipboardImageFiles(event.clipboardData) : [];

      if (hasBrowserFiles) {
        event.preventDefault();
        if (imageInputDisabled) {
          if (shouldAlertImagePasteDisabled(true, imageFiles.length > 0)) {
            pushAttachmentAlert(t(IMAGE_INPUT_DISABLED_ALERT_KEY));
          }
          return true;
        }
        void (async () => {
          const clipboardPicks = await getClipboardFilePicks();
          if (clipboardPicks.length) {
            appendLocalFilePicks(clipboardPicks);
            return;
          }
          if (imageFiles.length) {
            appendAttachmentFiles(imageFiles);
          }
        })();
        return true;
      }

      // Explorer-copied files may only expose CF_HDROP to the native bridge.
      // Do not block text paste; append native file picks if any are found.
      if (!imageInputDisabled) {
        void (async () => {
          const clipboardPicks = await getClipboardFilePicks();
          if (clipboardPicks.length) {
            appendLocalFilePicks(clipboardPicks);
          }
        })();
      }
      return false;
    },
    [appendAttachmentFiles, appendLocalFilePicks, imageInputDisabled, isDesktopBridgeReady, pushAttachmentAlert, t],
  );

  const handlePaste = useCallback(
    (event: ClipboardEvent<HTMLDivElement>) => {
      const text = event.clipboardData.getData('text/plain');
      const hasText = text.length > 0;
      if (hasText) {
        notifyKVCInputIntent();
      }
      if (handleDesktopFilePaste(event)) return;

      const { files: imageFiles, hasUnsupportedFiles } = inspectClipboardImageFiles(event.clipboardData);
      if (hasUnsupportedFiles) {
        event.preventDefault();
        pushAttachmentAlert(t('chat.unsupportedImagePaste'));
      }
      if (imageFiles.length) {
        event.preventDefault();
        if (shouldAlertImagePasteDisabled(imageInputDisabled, true)) {
          pushAttachmentAlert(t(IMAGE_INPUT_DISABLED_ALERT_KEY));
          return;
        }
        appendAttachmentFiles(imageFiles);
        return;
      }

      if (clipboardHasFileItems(event.clipboardData) && !hasText) {
        event.preventDefault();
        return;
      }
      if (hasText) {
        event.preventDefault();
        insertPlainText(event.currentTarget, text);
      }
    },
    [appendAttachmentFiles, handleDesktopFilePaste, imageInputDisabled, notifyKVCInputIntent, pushAttachmentAlert, t],
  );

  useEffect(() => {
    if (!isDesktopBridgeReady) return undefined;

    const onDocumentPaste = (event: globalThis.ClipboardEvent) => {
      // contenteditable onPaste already covers the composer; this covers the rest of the shell.
      if (inputRef.current?.contains(event.target as Node)) return;
      handleDesktopFilePaste(event);
    };

    document.addEventListener('paste', onDocumentPaste);
    return () => document.removeEventListener('paste', onDocumentPaste);
  }, [handleDesktopFilePaste, isDesktopBridgeReady]);

  useEffect(() => {
    // Context-menu Paste has no ClipboardEvent; desktop menu dispatches image blobs here.
    const onDesktopClipboardImages = (event: Event) => {
      const files = (event as CustomEvent<DesktopClipboardImagesEventDetail>).detail?.files;
      if (!files?.length) return;
      if (shouldAlertImagePasteDisabled(imageInputDisabled, true)) {
        pushAttachmentAlert(t(IMAGE_INPUT_DISABLED_ALERT_KEY));
        return;
      }
      if (imageInputDisabled) return;
      appendAttachmentFiles(files);
    };

    window.addEventListener(DESKTOP_CLIPBOARD_IMAGES_EVENT, onDesktopClipboardImages as EventListener);
    return () => {
      window.removeEventListener(DESKTOP_CLIPBOARD_IMAGES_EVENT, onDesktopClipboardImages as EventListener);
    };
  }, [appendAttachmentFiles, imageInputDisabled, pushAttachmentAlert, t]);

  const handleFileDragOver = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      if (!Array.from(event.dataTransfer.types).includes('Files')) return;
      event.preventDefault();
      // Never set dropEffect='none'/'move' inside the desktop shell — WebView2
      // rejects those for Explorer file drags and shows the forbidden cursor.
      const desktop = isDesktopBridgeReady || isDesktopShell() || isDesktopLocalFilePicker();
      if (desktop) {
        event.dataTransfer.dropEffect = 'copy';
        return;
      }
      // Browser / whl: reject OS file drops (no absolute path bridge).
      event.dataTransfer.dropEffect = 'none';
    },
    [isDesktopBridgeReady],
  );

  const handleFileDrop = useCallback((event: DragEvent<HTMLDivElement>) => {
    if (!Array.from(event.dataTransfer.types).includes('Files')) return;
    event.preventDefault();
    // Desktop paths arrive via jiuwen-desktop-local-files from pywebview.
  }, []);

  /** 在光标处插入技能 chip（不可编辑原子节点） */
  const insertSkillChip = useCallback(
    (skillName: string, textOffset?: number) => {
      const el = inputRef.current;
      if (!el) return;
      // 输入法合成中不插入
      if (isComposingRef.current) return;

      el.focus();
      const sel = window.getSelection();
      if (!sel) return;

      // 恢复保存的光标，否则用当前光标
      let range: Range;
      if (textOffset !== undefined) {
        range = createComposerSkillRange(el, textOffset);
      } else if (savedRangeRef.current && el.contains(savedRangeRef.current.commonAncestorContainer)) {
        range = savedRangeRef.current;
        sel.removeAllRanges();
        sel.addRange(range);
      } else if (sel.rangeCount > 0 && el.contains(sel.getRangeAt(0).commonAncestorContainer)) {
        range = sel.getRangeAt(0);
      } else {
        // 无光标，追加到末尾
        range = document.createRange();
        range.selectNodeContents(el);
        range.collapse(false);
      }

      // 删除选中的内容（如有）
      range.deleteContents();

      // 创建 chip 节点
      const chip = document.createElement('span');
      chip.className = 'chat-input-chip-inline';
      chip.setAttribute('contenteditable', 'false');
      chip.setAttribute('data-skill', skillName);
      chip.innerHTML = `
      <span class="chat-input-chip-inline__icon" aria-hidden="true"></span>
      <span class="chat-input-chip-inline__label">${skillName}</span>
    `;
      // 删除按钮（覆盖在 icon 位置，悬浮时替换闪电）
      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'chat-input-chip-inline__remove';
      removeBtn.setAttribute('aria-label', 'remove skill');
      removeBtn.innerHTML = closeSvg;
      removeBtn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const sid = useChatStore.getState().activeSessionId;
        // 从 DOM 移除 chip
        chip.remove();
        // 同步 selectedSkills
        if (sid) useSessionStore.getState().removeSelectedSkill(sid, skillName);
        // 同步纯文本
        if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
      });
      // 把 remove 按钮插入到 icon 容器内（覆盖闪电位置）
      const iconEl = chip.querySelector('.chat-input-chip-inline__icon');
      if (iconEl) {
        iconEl.appendChild(removeBtn);
      } else {
        chip.appendChild(removeBtn);
      }

      // 插入 chip
      range.insertNode(chip);

      // 在 chip 后插入零宽空格，方便光标定位
      const spacer = document.createTextNode('\u200B');
      chip.after(spacer);

      // 光标移到 spacer 后
      range.setStartAfter(spacer);
      range.setEndAfter(spacer);
      sel.removeAllRanges();
      sel.addRange(range);

      // 清除保存的光标
      savedRangeRef.current = null;

      // 同步纯文本到 store
      const sid = useChatStore.getState().activeSessionId;
      if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
    },
    [extractPlainText],
  );

  useEffect(() => {
    insertSkillChipRef.current = insertSkillChip;
  }, [insertSkillChip]);

  /** 从 contenteditable 中移除指定技能的 chip 节点 */
  const removeSkillChip = useCallback(
    (skillName: string) => {
      const el = inputRef.current;
      if (!el) return;
      const chips = el.querySelectorAll('[data-skill]');
      chips.forEach((chip) => {
        if (chip.getAttribute('data-skill') === skillName) {
          // 同时移除后面的零宽空格 spacer
          const next = chip.nextSibling;
          if (next && next.nodeType === Node.TEXT_NODE && next.textContent === '\u200B') {
            next.remove();
          }
          chip.remove();
        }
      });
      // 同步纯文本
      const sid = useChatStore.getState().activeSessionId;
      if (sid) useChatStore.getState().setInputValue(sid, extractPlainText());
    },
    [extractPlainText],
  );

  // 监听从 SkillPanel 发来的"跳转到聊天并插入技能"事件
  const handleInsertSkillFromPage = useCallback((e: Event) => {
    const detail = (e as CustomEvent).detail as {
      skillName: string;
      prefixText?: string;
      suffixText?: string;
      secondSkillName?: string;
      preserveDraft?: boolean;
    };
    const sid = useChatStore.getState().activeSessionId;
    if (!sid || !inputRef.current) return;
    const runtime = useSessionStore.getState().getRuntime(sid);
    if (
      isAgentGroupSelected(
        runtime?.mode,
        runtime?.agentGroupSelectionIntent,
        runtime?.agentGroupBinding,
        runtime?.agentGroupBindingPending,
      )
    ) return;

    if (detail.preserveDraft) {
      const editor = inputRef.current;
      const alreadyInserted = Array.from(editor.querySelectorAll<HTMLElement>('[data-skill]'))
        .some((chip) => chip.dataset.skill === detail.skillName);
      useSessionStore.getState().addSelectedSkill(sid, detail.skillName);
      // A saved selection from before navigation must not replace draft text.
      if (!alreadyInserted) insertSkillChip(detail.skillName, readComposerText(editor).length);
      return;
    }

    // 清空输入框并插入前缀文本（如"帮我修改这个技能"）
    inputRef.current.textContent = detail.prefixText || '';
    inputRef.current.focus();

    // 将光标移到末尾，确保技能 chip 插入在前缀文本之后
    const range = document.createRange();
    range.selectNodeContents(inputRef.current);
    range.collapse(false);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);

    // 先更新 store 中的 selectedSkills，再插入 chip DOM
    useSessionStore.getState().addSelectedSkill(sid, detail.skillName);
    insertSkillChip(detail.skillName);

    // 如果有后缀文本（如"帮我修改这个技能"），追加到 chip 之后
    if (detail.suffixText) {
      inputRef.current.appendChild(document.createTextNode(detail.suffixText));
      // 光标移到末尾
      const r = document.createRange();
      r.selectNodeContents(inputRef.current);
      r.collapse(false);
      const s = window.getSelection();
      s?.removeAllRanges();
      s?.addRange(r);
    }

    // 如果有第二个技能（如被编辑的技能），追加 chip
    if (detail.secondSkillName) {
      useSessionStore.getState().addSelectedSkill(sid, detail.secondSkillName);
      insertSkillChip(detail.secondSkillName);
    }

    // 同步纯文本到 store（chip 不进入纯文本，前缀/后缀文本会保留）
    useChatStore.getState().setInputValue(sid, extractPlainText());
  }, [extractPlainText, insertSkillChip]);
  useEffect(() => {
    window.addEventListener('chat-input-insert-skill', handleInsertSkillFromPage);
    return () => window.removeEventListener('chat-input-insert-skill', handleInsertSkillFromPage);
  }, [handleInsertSkillFromPage]);
  // 外部进入新会话时可以预选技能。把 canonical session state 同步成输入框
  // 中的 chip，避免用户开始编辑后被 handleEditorInput 误判为手动移除。
  useEffect(() => {
    const el = inputRef.current;
    if (!el || !activeSessionId || selectedSkills.length === 0) return;
    const existing = new Set(
      Array.from(el.querySelectorAll('[data-skill]'))
        .map((node) => node.getAttribute('data-skill'))
        .filter((name): name is string => Boolean(name)),
    );
    const positions = useChatStore.getState().runtimes[activeSessionId]?.inputSkillPositions ?? [];
    // Restore in DOM order, including multiple skills at the same text offset.
    for (const { name, offset } of positions) {
      if (selectedSkills.includes(name) && !existing.has(name)) {
        insertSkillChip(name, offset);
        existing.add(name);
      }
    }
    selectedSkills.forEach((skill) => {
      if (!existing.has(skill)) insertSkillChip(skill);
    });
  }, [activeSessionId, insertSkillChip, selectedSkills]);

  // const handleVoiceStart = useCallback(() => {
  //   if (isListening) return;
  //   stopAllTts();
  //   startListening();
  // }, [isListening, startListening]);

  // const handleVoiceEnd = useCallback(() => {
  //   if (!isListening) return;
  //   stopListening();
  // }, [isListening, stopListening]);

  // const handleVoicePointerDown = useCallback(
  //   (e: ReactPointerEvent<HTMLButtonElement>) => {
  //     // 仅响应主按钮按压，避免右键/多指导致状态抖动
  //     if (e.pointerType === 'mouse' && e.button !== 0) return;
  //     if (activePointerIdRef.current !== null) return;
  //     e.preventDefault();
  //     activePointerIdRef.current = e.pointerId;
  //     isVoicePressingRef.current = true;
  //     e.currentTarget.setPointerCapture(e.pointerId);
  //     handleVoiceStart();
  //   },
  //   [handleVoiceStart]
  // );

  // const handleVoicePointerUp = useCallback(
  //   (e: ReactPointerEvent<HTMLButtonElement>) => {
  //     if (activePointerIdRef.current !== e.pointerId) return;
  //     e.preventDefault();
  //     activePointerIdRef.current = null;
  //     isVoicePressingRef.current = false;
  //     if (e.currentTarget.hasPointerCapture(e.pointerId)) {
  //       e.currentTarget.releasePointerCapture(e.pointerId);
  //     }
  //     handleVoiceEnd();
  //   },
  //   [handleVoiceEnd]
  // );

  // const handleVoicePointerCancel = useCallback(
  //   (e: ReactPointerEvent<HTMLButtonElement>) => {
  //     if (activePointerIdRef.current !== e.pointerId) return;
  //     activePointerIdRef.current = null;
  //     isVoicePressingRef.current = false;
  //     if (e.currentTarget.hasPointerCapture(e.pointerId)) {
  //       e.currentTarget.releasePointerCapture(e.pointerId);
  //     }
  //     handleVoiceEnd();
  //   },
  //   [handleVoiceEnd]
  // );

  const handleModeSwitch = useCallback(
    async (entry: ChatModeEntry) => {
      if (modeLocked || entry.disabled) return;
      // Read the latest state too: a prompt sent or a switch started since the
      // last render must not lose the selected skills below to a refused switch.
      const current = activeSessionId ? useChatStore.getState().getRuntime(activeSessionId) : undefined;
      if (current?.isProcessing || current?.modeSwitchPending || isPromptSubmitInFlight(activeSessionId)) return;
      const acceptSelection = chatModeMenu?.prepareSelection(entry);
      if (!entry.native || mode === entry.native) {
        acceptSelection?.();
        return;
      }
      const sid = activeSessionId;
      // Once this Session has switched in place (a draft, or a saved session
      // whose mode.set committed), skills picked for the previous mode no
      // longer apply: drop them from the store and remove their inline chips
      // from the editor. A refused switch keeps the draft as it was; switching
      // a real session that cannot change in place enters a fresh conversation,
      // whose rebuilt runtime starts without skills, so the old session keeps
      // its picks.
      if (!sid || !(await onSwitchMode(entry.native, acceptSelection))) return;
      clearSelectedSkills(sid);
      // mode.set can take a while; the editor may show another Session by now.
      if (useChatStore.getState().activeSessionId !== sid) return;
      const el = inputRef.current;
      if (el) {
        el.querySelectorAll('[data-skill]').forEach((chip) => {
          // Also drop the zero-width-space spacer after the chip.
          const next = chip.nextSibling;
          if (next && next.nodeType === Node.TEXT_NODE && next.textContent === '\u200B') {
            next.remove();
          }
          chip.remove();
        });
        useChatStore.getState().setInputValue(sid, extractPlainText());
      }
    },
    [activeSessionId, clearSelectedSkills, extractPlainText, modeLocked, mode, chatModeMenu, onSwitchMode],
  );

  const handleModeSelect = useCallback(
    async (entry: ChatModeEntry) => {
      setIsModeMenuOpen(false);
      setHoveredOptionDesc(null);
      setHoveredOptionRect(null);
      await handleModeSwitch(entry);
    },
    [handleModeSwitch],
  );

  useEffect(() => {
    setIsModeMenuOpen(false);
  }, [isProcessing, mode]);

  useEffect(() => {
    if (!isModeMenuOpen) {
      setHoveredOptionDesc(null);
      setHoveredOptionRect(null);
    }
  }, [isModeMenuOpen]);

  const openProjectCreateDialog = () => {
    setProjectDirError(null);
    projectFolders.reset();
    setWorkMenuOpen(null);
    setProjectNameDraft('');
    setWorkDialogOpen(true);
  };

  const handleAddProjectDir = async () => {
    const name = projectNameDraft.trim();
    if (!name || projectFolders.busy) return;
    const next = await projectFolders.resolve();
    if (!next) return;
    const { primary: projectDir, directories: additionalDirs } = next;
    setProjectDirError(null);
    if ([projectDir, ...additionalDirs].some((path) => path.trim() && !isLikelyAbsolutePath(path))) {
      setProjectDirError(t('multiSession.project.absolutePathError'));
      return;
    }
    try {
      await createProject(name, projectDir, additionalDirs.filter((path) => path.trim()));
      setProjectNameDraft('');
      setWorkDialogOpen(false);
    } catch (error) {
      const errorKey = projectCreateErrorKey(error);
      setProjectDirError(errorKey ? t(errorKey) : error instanceof Error ? error.message : String(error));
    }
  };

  const evolutionLabel = getEvolutionPillLabel(mode, evolutionStatus, t);
  const attachmentAlertPortalTarget = inputRef.current?.closest<HTMLElement>('.chat-panel-shell');
  const showSlashSuggestionBelow =
    showWorkContextRow &&
    !hasConversation &&
    (composerSuggestion?.kind === 'slash' ||
      composerSuggestion?.kind === 'skill' ||
      composerSuggestion?.kind === 'slashArg');

  return (
    <>
      {attachmentAlerts.length > 0 &&
        attachmentAlertPortalTarget &&
        createPortal(
          <div
            className="chat-input-local-alerts"
            role="status"
            aria-live="polite"
            data-testid="chat-panel-input-local-alerts"
          >
            {attachmentAlerts.map((alert) => (
              <div
                className="chat-input-local-alert"
                key={alert.id}
                data-testid="chat-panel-input-local-alert"
                data-variant={alert.id}
              >
                <CircleX size={16} strokeWidth={2.2} aria-hidden="true" />
                <span>{alert.message}</span>
                <button
                  type="button"
                  data-testid="chat-panel-input-local-alert-dismiss"
                  onClick={() => dismissAttachmentAlert(alert.id)}
                  aria-label={t('common.close')}
                >
                  <X size={15} strokeWidth={2} aria-hidden="true" />
                </button>
              </div>
            ))}
          </div>,
          attachmentAlertPortalTarget,
        )}
      <div ref={composerFrameRef} className="chat-input-frame" data-testid="chat-panel-input-frame">
        {(ptcDisabledReadOnly || ptcNeedsFullAccess) && (
          <div
            className="chat-input-ptc-notice"
            role="status"
            aria-live="polite"
            data-testid="chat-panel-ptc-gate-notice"
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
              padding: '8px 12px',
              marginBottom: '6px',
              borderRadius: '8px',
              fontSize: '12px',
              lineHeight: '1.45',
              background: 'var(--color-warn-subtle, var(--color-bg-subtle))',
              border: '1px solid var(--color-warn-border, var(--color-border))',
              color: 'var(--color-warn, var(--color-text-primary))',
            }}
          >
            <span>
              {ptcDisabledReadOnly
                ? t('chat.ptc.disabledBanner')
                : t('chat.ptc.requiresFullAccessBanner')}
            </span>
          </div>
        )}
        {isCompactRunning && (
          <div
            className="chat-input-compact-progress"
            role="status"
            aria-live="polite"
            data-testid="chat-panel-input-compact-progress"
          >
            <Loader2 className="chat-input-compact-progress__spinner" size={16} strokeWidth={1.8} aria-hidden="true" />
            <span>{t('chat.contextCompressionCommandRunning')}</span>
            {compactElapsedSeconds !== undefined && (
              <span
                className="chat-input-compact-progress__elapsed context-compression-elapsed"
                data-testid="chat-panel-input-compact-elapsed"
              >
                {contextCompressionElapsedText(t, compactElapsedSeconds)}
              </span>
            )}
          </div>
        )}
        <div
          className={cx(
            'chat-input-container',
            enterprise && 'chat-input-container--enterprise',
            showWorkContextRow && 'chat-input-container--work-home',
            (isModeMenuOpen || workMenuOpen) && 'chat-input-container--menu-open',
            composerSuggestion && 'chat-input-container--suggestion-open',
            isListening && 'chat-input-container--recording',
            isCompactRunning && 'chat-input-container--command-pending',
          )}
          data-testid="chat-panel-input-container"
          {...{ [PRESENTATION_LAUNCHER_AVOID_ATTRIBUTE]: '' }}
          onDragOver={handleFileDragOver}
          onDrop={handleFileDrop}
        >
          {isListening && (
            <div className="chat-input-recording-bar" data-testid="chat-panel-input-recording-bar">
              <span className="chat-input-recording-dot" />
              <span>{t('chat.recording')}</span>
            </div>
          )}
          {isTranscribing && (
            <div className="chat-input-recording-bar" role="status" data-testid="chat-panel-input-transcribing-bar">
              <Loader2 className="chat-input-attachment-spin" size={14} strokeWidth={2} aria-hidden="true" />
              <span>{t('chat.transcribing')}</span>
            </div>
          )}

          <div className="chat-input-body" data-testid="chat-panel-input-body">
            {(attachments.length > 0 || referencedAssetCards.length > 0 || isPreparingFiles) && (
              <div className="chat-input-attachment-panel" data-testid="chat-panel-input-attachment-panel">
                <div
                  className={cx(
                    'chat-input-attachment-grid',
                    attachmentMenuId && 'chat-input-attachment-grid--menu-open',
                  )}
                  data-testid="chat-panel-input-attachment-grid"
                >
                  {isPreparingFiles && (
                    <div
                      className="chat-input-attachment-card chat-input-attachment-card--uploading"
                      data-testid="chat-panel-input-attachment-preparing"
                      role="status"
                      aria-live="polite"
                    >
                      <div
                        className="chat-input-attachment-preview"
                        aria-hidden="true"
                        data-testid="chat-panel-input-attachment-preparing-preview"
                      >
                        <Loader2 className="chat-input-attachment-spin" size={20} strokeWidth={2} />
                      </div>
                      <div
                        className="chat-input-attachment-main"
                        data-testid="chat-panel-input-attachment-preparing-main"
                      >
                        <div
                          className="chat-input-attachment-name"
                          data-testid="chat-panel-input-attachment-preparing-name"
                        >
                          <span className="chat-input-attachment-name-text">
                            {t('chat.inputAttachment.preparingFiles')}
                          </span>
                        </div>
                        <div
                          className="chat-input-attachment-meta"
                          data-testid="chat-panel-input-attachment-preparing-meta"
                        >
                          <span>{t('chat.inputAttachment.preparingFilesHint')}</span>
                        </div>
                      </div>
                      <button
                        type="button"
                        className="chat-input-attachment-remove"
                        data-testid="chat-panel-input-attachment-preparing-dismiss"
                        title={t('chat.inputAttachment.cancelPreparing')}
                        aria-label={t('chat.inputAttachment.cancelPreparing')}
                        onClick={() => setIsPreparingFiles(false)}
                      >
                        <X size={12} strokeWidth={2} />
                      </button>
                    </div>
                  )}
                  {attachments.map((attachment) => (
                    <div
                      className={cx(
                        'chat-input-attachment-card',
                        attachment.status === 'error' && 'chat-input-attachment-card--error',
                        attachment.status === 'uploading' && 'chat-input-attachment-card--uploading',
                      )}
                      key={attachment.id}
                      data-testid="chat-panel-input-attachment-card"
                      data-variant={attachment.id}
                    >
                      <div
                        className={cx(
                          'chat-input-attachment-preview',
                          attachment.previewUrl && 'chat-input-attachment-preview--image',
                        )}
                        aria-hidden="true"
                        data-testid="chat-panel-input-attachment-preview"
                      >
                        {attachment.previewUrl ? (
                          <img src={attachment.previewUrl} alt="" />
                        ) : (
                          <FileIcon fileName={attachment.filename} size={32} />
                        )}
                      </div>
                      <div className="chat-input-attachment-main" data-testid="chat-panel-input-attachment-main">
                        {renamingAttachmentId === attachment.id ? (
                          <input
                            autoFocus
                            className="chat-input-attachment-name-input"
                            value={attachmentRenameDraft}
                            maxLength={60}
                            aria-label={t('sessionAssets.rename')}
                            data-testid="chat-panel-input-attachment-rename-input"
                            onChange={(event) => setAttachmentRenameDraft(event.target.value)}
                            onKeyDown={(event) => {
                              event.stopPropagation();
                              if (event.key === 'Enter') void commitAttachmentRename(attachment);
                              if (event.key === 'Escape') setRenamingAttachmentId(null);
                            }}
                            onBlur={() => void commitAttachmentRename(attachment)}
                          />
                        ) : (
                          <div
                            className="chat-input-attachment-name"
                            data-testid="chat-panel-input-attachment-name"
                            onDoubleClick={() => {
                              setAttachmentRenameDraft(attachment.assetName ?? attachment.filename);
                              setRenamingAttachmentId(attachment.id);
                            }}
                          >
                            {/* 文件名单独放一个可截断的 span：名字和"编辑"按钮各占各的，名字再长
                                也不会把按钮挤到 overflow:hidden 的裁切区之外而看不见。 */}
                            <span className="chat-input-attachment-name-text" title={attachment.assetName ?? attachment.filename}>
                              {attachment.assetName ?? attachment.filename}
                            </span>
                            {attachment.status === 'ready' ? (
                              <button
                                type="button"
                                className="chat-input-attachment-rename"
                                title={t('sessionAssets.rename')}
                                aria-label={t('sessionAssets.rename')}
                                data-testid="chat-panel-input-attachment-rename"
                                onMouseDown={(event) => event.preventDefault()}
                                onClick={() => {
                                  setAttachmentRenameDraft(attachment.assetName ?? attachment.filename);
                                  setRenamingAttachmentId(attachment.id);
                                }}
                              >
                                <Pencil size={12} strokeWidth={2} />
                              </button>
                            ) : null}
                          </div>
                        )}
                        <div className="chat-input-attachment-meta" data-testid="chat-panel-input-attachment-meta">
                          {attachment.status === 'uploading' ? (
                            <>
                              <Loader2 className="chat-input-attachment-spin" size={12} strokeWidth={2} />
                              <span data-testid="chat-panel-input-attachment-status" data-variant="uploading">
                                {t('chat.uploading')}
                              </span>
                            </>
                          ) : attachment.status === 'error' ? (
                            <>
                              <span
                                className="chat-input-attachment-status-error"
                                data-testid="chat-panel-input-attachment-status"
                                data-variant="error"
                                title={attachment.error || t('chat.uploadFailed')}
                              >
                                {t('chat.uploadFailed')}
                              </span>
                              {canRetryAttachmentDraft(attachment) && (
                                <button
                                  type="button"
                                  className="chat-input-attachment-retry"
                                  data-testid="chat-panel-input-attachment-retry"
                                  onClick={() => retryAttachment(attachment)}
                                >
                                  {t('chat.retry')}
                                </button>
                              )}
                            </>
                          ) : (
                            <>
                              <span>
                                {attachment.kind === 'document'
                                  ? getFileExtension(attachment.filename).replace('.', '').toUpperCase() || 'FILE'
                                  : attachment.mimeType.split('/')[1]?.toUpperCase() || 'IMAGE'}
                              </span>
                              <span>{formatAttachmentSize(attachment.size)}</span>
                            </>
                          )}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="chat-input-attachment-remove"
                        data-testid="chat-panel-input-attachment-remove"
                        onPointerDown={(e) => startAttachmentMenuTimer(attachment.id, e.currentTarget)}
                        onPointerUp={stopAttachmentMenuTimer}
                        onPointerCancel={stopAttachmentMenuTimer}
                        onPointerLeave={stopAttachmentMenuTimer}
                        onContextMenu={(event) => {
                          event.preventDefault();
                          stopAttachmentMenuTimer();
                          setAttachmentMenuAnchor(event.currentTarget.getBoundingClientRect());
                          setAttachmentMenuId(attachment.id);
                        }}
                        onClick={() => handleAttachmentRemoveClick(attachment.id)}
                        title={t('chat.deleteLongPress')}
                        aria-label={t('chat.deleteAttachment')}
                      >
                        <X size={12} strokeWidth={2} />
                      </button>
                      {attachmentMenuId === attachment.id &&
                        attachmentMenuAnchor &&
                        createPortal(
                          <div
                            className="chat-input-attachment-menu"
                            role="menu"
                            data-testid="chat-panel-input-attachment-menu"
                            style={{
                              position: 'fixed',
                              top: attachmentMenuAnchor.top,
                              left: attachmentMenuAnchor.right + 4,
                              zIndex: 9999,
                            }}
                          >
                            <button
                              type="button"
                              role="menuitem"
                              data-testid="chat-panel-input-attachment-menu-delete"
                              onClick={() => removeAttachment(attachment.id)}
                            >
                              {t('chat.delete')}
                            </button>
                            <button
                              type="button"
                              role="menuitem"
                              data-testid="chat-panel-input-attachment-menu-clear"
                              onClick={clearAttachments}
                            >
                              {t('chat.clearAttachments')}
                            </button>
                          </div>,
                          document.body,
                        )}
                    </div>
                  ))}
                  {referencedAssetCards.map((card) => (
                    <div
                      className="chat-input-attachment-card chat-input-attachment-card--reference"
                      key={card.key}
                      data-testid="chat-panel-input-reference-card"
                      data-variant={card.key}
                    >
                      <div
                        className="chat-input-attachment-preview chat-input-attachment-preview--image"
                        aria-hidden="true"
                        data-testid="chat-panel-input-reference-preview"
                      >
                        {card.previewUrl ? <img src={card.previewUrl} alt="" /> : <FileIcon fileName={card.name} size={32} />}
                      </div>
                      <div className="chat-input-attachment-main" data-testid="chat-panel-input-reference-main">
                        <div className="chat-input-attachment-name" data-testid="chat-panel-input-reference-name">
                          <span className="chat-input-attachment-name-text" title={`@${card.name}`}>
                            {card.name}
                          </span>
                        </div>
                        <div className="chat-input-attachment-meta" data-testid="chat-panel-input-reference-meta">
                          <span>{t('sessionAssets.reference')}</span>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
            <div
              ref={inputRef}
              contentEditable={!composerDisabled}
              autoCorrect="off"
              autoCapitalize="off"
              spellCheck={false}
              aria-disabled={composerDisabled}
              suppressContentEditableWarning
              onBeforeInput={handleEditorBeforeInput}
              onInput={handleEditorInput}
              onKeyDown={handleKeyDown}
              onCompositionStart={() => {
                isComposingRef.current = true;
              }}
              onCompositionEnd={() => {
                isComposingRef.current = false;
              }}
              onBlur={saveSelection}
              onPaste={handlePaste}
              data-placeholder={
                organizationTeamUnavailable
                  ? t('chat.teamSelect.unavailableHint')
                  : agentGroupUnavailable
                  ? t('chat.placeholderAgentGroupDeleted')
                  : isCompactRunning
                  ? t('chat.placeholderCompacting')
                  : hasPendingQuestion
                    ? t('chat.placeholderAwaitingApproval')
                    : isListening
                      ? t('chat.placeholderVoice')
                      : landingSubmitting
                        ? t('chat.placeholder')
                        : suggestionPlaceholder
                          ? suggestionPlaceholder
                        : isTeamMode
                          ? (isInterruptible || ownerOrganizationIsProcessing) && !isPaused
                            ? t('chat.placeholderTeamModeProcessing')
                            : t('chat.placeholderTeamMode')
                        : isAutoHarnessMode
                          ? t('autoHarness.inputPlaceholder')
                          : isAgentMode && isInterruptible
                            ? t('chat.placeholderProcessingQueue')
                            : isInterruptible
                              ? t('chat.placeholderProcessing')
                              : t('chat.placeholder')
              }
              className={cx('chat-input-editor', composerDisabled && 'chat-input-editor--disabled')}
              data-testid="chat-panel-input"
            />

            <div className="chat-input-toolbar" data-testid="chat-panel-input-toolbar">
              <div className="chat-input-toolbar-left" data-testid="chat-panel-input-toolbar-left">
                {isTeamMode && organizationUiEnabled && (
                  <TeamSelector sessionId={activeSessionId} isProcessing={isProcessing} groups={groupOptions} />
                )}
                <input
                  ref={fileInputRef}
                  type="file"
                  accept={ATTACHMENT_ACCEPT}
                  multiple
                  className="hidden"
                  data-testid="chat-panel-input-file-input"
                  onChange={handleFileInputChange}
                />
                <div
                  ref={attachMenuRef}
                  className="chat-input-attach-menu-anchor"
                  data-testid="chat-panel-input-attach-menu-anchor"
                >
                  <button
                    type="button"
                    data-testid="chat-panel-input-attach-trigger"
                    onClick={() => {
                      if (attachTriggerDisabled) return;
                      if (!attachMenuOpen && attachMenuRef.current) {
                        const rect = attachMenuRef.current.getBoundingClientRect();
                        setAttachMenuAnchor(rect);
                        setAttachMenuDirection(resolveMenuDirection(rect.bottom, ATTACH_MENU_ESTIMATED_HEIGHT));
                      }
                      setAttachMenuOpen((open) => !open);
                      setExtensionPanelOpen(false);
                      setSkillPanelOpen(false);
                    }}
                    disabled={attachTriggerDisabled}
                    className={cx(
                      'chat-input-btn chat-input-btn--add-file',
                      attachTriggerDisabled && 'chat-input-btn--disabled',
                      attachMenuOpen && 'chat-input-btn--menu-open',
                    )}
                    aria-label={attachTriggerDisabled ? t('chat.addFileDisabled') : t('chat.addFile')}
                    aria-haspopup="menu"
                    aria-expanded={attachMenuOpen}
                    data-tooltip={
                      attachTriggerDisabled
                        ? t('chat.addFileDisabled')
                        : isDesignLanding
                          ? t('chat.addFile')
                          : t('chat.addFileTooltip')
                    }
                    {...attachTooltipHandlers}
                  >
                    <Plus className="chat-input-btn-icon" strokeWidth={1.8} />
                  </button>
                  {attachTooltipNode}
                  {uploadLimitsTooltipNode}
                  {attachMenuOpen &&
                    attachMenuAnchor &&
                    createPortal(
                      <div
                        ref={attachMenuPortalRef}
                        className="chat-mode-select__menu chat-input-attach-menu"
                        role="menu"
                        data-testid="chat-panel-input-attach-menu"
                        style={
                          attachMenuDirection === 'up'
                            ? {
                                position: 'fixed',
                                bottom: window.innerHeight - attachMenuAnchor.top + 10,
                                left: attachMenuAnchor.left,
                                zIndex: 9999,
                              }
                            : {
                                position: 'fixed',
                                top: attachMenuAnchor.bottom + 10,
                                left: attachMenuAnchor.left,
                                zIndex: 9999,
                              }
                        }
                      >
                        <button
                          type="button"
                          className="chat-mode-select__option"
                          role="menuitem"
                          data-testid="chat-panel-input-attach-menu-file"
                          disabled={imageInputDisabled}
                          data-tooltip={imageInputDisabled ? t('chat.addFileDisabled') : uploadLimitsTooltip}
                          {...uploadLimitsTooltipHandlers}
                          onClick={() => {
                            void openAttachmentPicker();
                          }}
                        >
                          <span className="chat-mode-select__option-main">
                            <span className="chat-mode-select__icon chat-mode-select__icon--asset" aria-hidden="true">
                              <AttachmentIcon aria-hidden="true" />
                            </span>
                            <span className="chat-mode-select__label">{t('chat.addFile')}</span>
                          </span>
                        </button>
                        {!isDesignLanding && (
                        <>
                        <div className="chat-attach-menu-item-anchor">
                          <button
                            type="button"
                            className={clsx(
                              'chat-mode-select__option chat-agent-picker-trigger',
                              agentPickerOpen && 'chat-mode-select__option--panel-open',
                            )}
                            role="menuitem"
                            aria-haspopup="menu"
                            aria-expanded={agentPickerOpen}
                            data-testid="chat-panel-input-attach-menu-agent"
                            onClick={() => {
                              if (!agentPickerOpen) setPickerTab(isTeamMode ? 'group' : 'agent');
                              setAgentPickerOpen((open) => !open);
                              setExtensionPanelOpen(false);
                              setSkillPanelOpen(false);
                            }}
                          >
                                  <span className="chat-mode-select__option-main">
                                    <span
                                      className="chat-mode-select__icon chat-mode-select__icon--asset"
                                      aria-hidden="true"
                                    >
                                      <AgentPickerIcon aria-hidden="true" />
                                    </span>
                                  <span className="chat-mode-select__label">
                                    {t(isTeamMode ? 'chat.agentGroup' : 'chat.agent')}
                                  </span>
                                </span>
                                <ChevronRight
                                  className="chat-agent-picker-trigger__chevron"
                                  size={15}
                                  aria-hidden="true"
                                />
                              </button>
                              {agentPickerOpen && (
                                <PickerPanel
                                  className="chat-agent-picker"
                                  direction={attachMenuDirection}
                                  ariaLabel={t(isTeamMode ? 'chat.agentGroup' : 'chat.agent')}
                                  testId="chat-panel-agent-picker-panel"
                                  onMouseEnter={() => setAgentPickerOpen(true)}
                                  rowHeight={pickerTab === 'group' ? GROUP_PICKER_ROW_HEIGHT : AGENT_PICKER_ROW_HEIGHT}
                                  itemCount={pickerTab === 'group' ? filteredGroupOptions.length : filteredAgentOptions.length}
                                  tabs={
                                    !isAgentMode && !isTeamMode ? (
                                      <div className="chat-picker-panel__tabs" role="tablist" aria-label={t('agentManagement.tabsLabel')}>
                                        {!isTeamMode ? (
                                          <button type="button" role="tab" aria-selected={pickerTab === 'agent'} aria-disabled={agentSelectionDisabled} className={pickerTab === 'agent' ? 'is-active' : ''} disabled={agentSelectionDisabled} data-testid="chat-panel-agent-picker-agent-tab" title={agentSelectionDisabled ? t('chat.agentOnlyInSingleAgentMode') : undefined} onClick={() => { setPickerTab('agent'); setAgentPickerQuery(''); }}>{t('chat.agent')}</button>
                                        ) : null}
                                        {!isAgentMode ? (
                                          <button type="button" role="tab" aria-selected={pickerTab === 'group'} aria-disabled={agentGroupSelectionDisabled} className={pickerTab === 'group' ? 'is-active' : ''} disabled={agentGroupSelectionDisabled} data-testid="chat-panel-agent-picker-agent-group-tab" title={organizationUiEnabled && isTeamMode ? undefined : isAgentMode ? t('chat.agentGroupOnlyInTeamMode') : teamSkillSelectionActive ? t('chat.teamSkillsGroupLocked') : existingTeamGroupSelectionDisabled ? t('chat.agentGroupFirstBuildOnly') : agentGroupLocked ? t('chat.agentGroupBinding') : undefined} onClick={() => { setPickerTab('group'); setAgentPickerQuery(''); }}>{t('chat.agentGroup')}</button>
                                        ) : null}
                                      </div>
                                    ) : null
                                  }
                                  search={
                                    <PickerSearchInput
                                      value={agentPickerQuery}
                                      onChange={setAgentPickerQuery}
                                      placeholder={t(
                                        pickerTab === 'group'
                                          ? 'chat.agentGroupSearchPlaceholder'
                                          : 'chat.agentSearchPlaceholder',
                                      )}
                                      inputTestId="chat-panel-agent-picker-search-input"
                                    />
                                  }
                                  footer={{
                                    label: t('chat.agentMore'),
                                    onClick: () => {
                                      setAttachMenuOpen(false);
                                      onNavigateToAgents?.(isTeamMode ? 'group' : 'agent');
                                    },
                                  }}
                                >
                                  {pickerTab === 'agent' && agentOptionsStatus === 'loading' ? (
                                    <div
                                      className="chat-agent-picker__state"
                                      data-testid="chat-panel-agent-picker-state"
                                      data-variant="loading"
                                    >
                                      {agentPodNotice === 'starting' ? t('experts.podStarting') : t('common.loading')}
                                    </div>
                                  ) : pickerTab === 'agent' && agentOptionsStatus === 'error' ? (
                                <div
                                  className="chat-agent-picker__state"
                                  data-testid="chat-panel-agent-picker-state"
                                  data-variant="error"
                                >
                                  {agentPodNotice === 'timeout' ? t('experts.podStartTimeout') : t('agentManagement.states.loadError')}
                                </div>
                              ) : pickerTab === 'agent' && filteredAgentOptions.length === 0 ? (
                                <div
                                  className="chat-agent-picker__state"
                                  data-testid="chat-panel-agent-picker-state"
                                  data-variant={installedAgentOptions.length === 0 ? 'no-installed' : 'no-matches'}
                                >
                                  {installedAgentOptions.length === 0
                                    ? t('chat.agentNoInstalled')
                                    : t('chat.agentNoMatches')}
                                </div>
                              ) : pickerTab === 'agent' ? (
                                filteredAgentOptions.map((item) => {
                                  const avatarUrl = getAgentAvatarUrl(item);
                                  const isSelected = isSameAgentOption(item, selectedAgentId);
                                  const externalSwitchBlocked =
                                    externalAgentSwitchBlocked && isExternalHarnessCatalogItem(item);
                                  return (
                                    <button
                                      key={item.id}
                                      type="button"
                                      className={clsx(
                                        'chat-agent-picker__item',
                                        isSelected && 'is-selected',
                                        (agentSelectionDisabled || externalSwitchBlocked) && 'is-locked',
                                      )}
                                      role="menuitemradio"
                                      aria-checked={isSelected}
                                      aria-disabled={agentSelectionDisabled || externalSwitchBlocked}
                                      data-testid="chat-panel-agent-picker-item"
                                      data-variant={item.id}
                                      data-tooltip={
                                        agentSelectionDisabled
                                          ? t('chat.agentOnlyInSingleAgentMode')
                                          : externalSwitchBlocked
                                            ? t('chat.externalAgentRequiresNewSession')
                                            : item.description || undefined
                                      }
                                      {...agentTooltipHandlers}
                                      onClick={() => {
                                        if (!activeSessionId || agentSelectionDisabled) return;
                                        if (externalSwitchBlocked) {
                                          setExternalAgentSwitchNotice(t('chat.externalAgentRequiresNewSession'));
                                          return;
                                        }
                                        useSessionStore.getState().setMode(activeSessionId, 'agent');
                                        setAgentSelectionIntent(activeSessionId, { kind: 'select', id: item.id });
                                        setAttachMenuOpen(false);
                                      }}
                                    >
                                      <span className="chat-agent-picker__avatar" aria-hidden="true">
                                        {avatarUrl ? (
                                          <img src={avatarUrl} alt="" />
                                        ) : (
                                          item.displayName.trim().slice(0, 1).toUpperCase() || '?'
                                        )}
                                      </span>
                                      <span className="chat-agent-picker__item-name">{item.displayName}</span>
                                      {isSelected && (
                                        <svg
                                          className="chat-mode-select__check"
                                          viewBox="0 0 20 20"
                                          fill="none"
                                          stroke="currentColor"
                                          strokeWidth={2}
                                          aria-hidden="true"
                                        >
                                          <path strokeLinecap="round" strokeLinejoin="round" d="M5 10.5l3 3L15 6.5" />
                                        </svg>
                                      )}
                                    </button>
                                  );
                                })
                              ) : organizationUiEnabled && isTeamMode && activeSessionId ? (
                                <ExpertTeamBatchPicker
                                  sessionId={activeSessionId}
                                  groups={filteredGroupOptions}
                                  loading={groupOptionsStatus === 'loading'}
                                  loadError={groupOptionsStatus === 'error'}
                                  ensureSession={() => onEnsureSession(t('chat.expertBatchTitle'))}
                                  onCancel={() => setAttachMenuOpen(false)}
                                />
                              ) : groupOptionsStatus === 'loading' ? (
                                <div
                                  className="chat-agent-picker__state"
                                  data-testid="chat-panel-agent-group-picker-state"
                                  data-variant="loading"
                                >
                                  {t('common.loading')}
                                </div>
                              ) : groupOptionsStatus === 'error' ? (
                                <div
                                  className="chat-agent-picker__state"
                                  data-testid="chat-panel-agent-group-picker-state"
                                  data-variant="error"
                                >
                                  {t('agentManagement.group.states.loadError')}
                                </div>
                              ) : filteredGroupOptions.length === 0 ? (
                                <div
                                  className="chat-agent-picker__state"
                                  data-testid="chat-panel-agent-group-picker-state"
                                  data-variant={installedGroupOptions.length === 0 ? 'no-installed' : 'no-matches'}
                                >
                                  {installedGroupOptions.length === 0
                                    ? t('chat.agentGroupNoInstalled')
                                    : t('chat.agentGroupNoMatches')}
                                </div>
                              ) : (
                                filteredGroupOptions.map((item) => {
                                  const isSelected = selectedGroupId === item.name;
                                  const groupAvatarUrl =
                                    item.avatarUrl && !failedGroupAvatarIds.has(item.id) ? item.avatarUrl : null;
                                  return (
                                    <button
                                      key={item.id}
                                      type="button"
                                      className={clsx(
                                        'chat-agent-picker__item',
                                        isSelected && 'is-selected',
                                        agentGroupSelectionDisabled && 'is-locked',
                                      )}
                                      role="menuitemradio"
                                      aria-checked={isSelected}
                                      aria-disabled={agentGroupSelectionDisabled}
                                      data-testid="chat-panel-agent-group-picker-item"
                                      data-variant={item.id}
                                      data-tooltip={
                                        isAgentMode
                                          ? t('chat.agentGroupOnlyInTeamMode')
                                          : teamSkillSelectionActive
                                            ? t('chat.teamSkillsGroupLocked')
                                            : existingTeamGroupSelectionDisabled
                                            ? t('chat.agentGroupFirstBuildOnly')
                                            : item.description || t('chat.agentGroupNoDescription')
                                      }
                                      {...agentTooltipHandlers}
                                      onClick={async () => {
                                        if (agentGroupSelectionDisabled || !activeSessionId) return;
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
                                            return;
                                          }
                                        } catch (error) {
                                          setGroupRuntimeNotice(String(error));
                                          return;
                                        }
                                        useSessionStore.getState().setMode(activeSessionId, 'team');
                                        setAgentGroupSelectionIntent(activeSessionId, { kind: 'select', id: item.name });
                                        setAgentSelectionIntent(activeSessionId, { kind: 'clear' });
                                        clearSelectedSkills(activeSessionId);
                                        setAttachMenuOpen(false);
                                      }}
                                    >
                                      <span className="chat-agent-picker__avatar" aria-hidden="true">
                                        {groupAvatarUrl ? (
                                          <img
                                            src={groupAvatarUrl}
                                            alt=""
                                            onError={() =>
                                              setFailedGroupAvatarIds((current) =>
                                                current.has(item.id) ? current : new Set([...current, item.id]),
                                              )
                                            }
                                          />
                                        ) : (
                                          item.displayName.trim().slice(0, 1).toUpperCase() || '?'
                                        )}
                                      </span>
                                      <span className="chat-agent-picker__item-name">{item.displayName}</span>
                                      {isSelected ? (
                                        <svg
                                          className="chat-mode-select__check"
                                          viewBox="0 0 20 20"
                                          fill="none"
                                          stroke="currentColor"
                                          strokeWidth={2}
                                          aria-hidden="true"
                                        >
                                          <path strokeLinecap="round" strokeLinejoin="round" d="M5 10.5l3 3L15 6.5" />
                                        </svg>
                                      ) : null}
                                    </button>
                                  );
                                })
                              )}
                            </PickerPanel>
                          )}
                          {externalAgentSwitchNotice ? (
                            <div className="app-toast-wrapper app-toast-wrapper--top-center">
                              <div
                                className="app-session-toast"
                                role="status"
                                aria-live="polite"
                                data-testid="chat-panel-external-agent-switch-notice"
                              >
                                {externalAgentSwitchNotice}
                              </div>
                            </div>
                          ) : null}
                          {agentTooltipNode}
                        </div>
                        {/* 插件/MCP 装备：team 模式下后端 _ensure_chat_extensions 直接短路，
                    展示入口会误导用户；agent 模式（含企业版）正常展示。 */}
                        <div className="chat-attach-menu-item-anchor">
                          <button
                            type="button"
                            className={clsx(
                              'chat-mode-select__option',
                              skillPanelOpen && 'chat-mode-select__option--panel-open',
                            )}
                            role="menuitem"
                            aria-haspopup="menu"
                            aria-expanded={skillPanelOpen}
                            data-testid="chat-panel-input-attach-menu-skill"
                            onClick={() => {
                              setSkillPanelOpen((open) => !open);
                              setAgentPickerOpen(false);
                              setExtensionPanelOpen(false);
                            }}
                          >
                            <span className="chat-mode-select__option-main">
                              <span className="chat-mode-select__icon chat-mode-select__icon--asset" aria-hidden="true">
                                <SkillIcon aria-hidden="true" />
                              </span>
                              <span className="chat-mode-select__label">
                                {t(isTeamMode ? 'chat.swarmSkills' : 'chat.skills')}
                              </span>
                            </span>
                            <ChevronRight className="chat-mode-select__chevron" size={16} aria-hidden="true" />
                          </button>
                          {skillPanelOpen && (
                            <SkillPickerPanel
                              panelRef={skillPanelRef}
                              direction={attachMenuDirection}
                              isTeamMode={isTeamMode}
                              selectionLocked={Boolean(selectedGroupId)}
                              onClose={() => setSkillPanelOpen(false)}
                              onNavigateToSkills={onNavigateToSkills}
                              onInsertSkill={insertSkillChip}
                              onRemoveSkill={removeSkillChip}
                            />
                          )}
                        </div>
                        {!isTeamMode && (
                          <div className="chat-attach-menu-item-anchor">
                            <button
                              type="button"
                              className={clsx(
                                'chat-mode-select__option',
                                extensionPanelOpen && 'chat-mode-select__option--panel-open',
                              )}
                              role="menuitem"
                              aria-haspopup="menu"
                              aria-expanded={extensionPanelOpen}
                              data-testid="chat-panel-input-attach-menu-extension"
                              onClick={() => {
                                setExtensionPanelOpen((open) => !open);
                                setAgentPickerOpen(false);
                                setSkillPanelOpen(false);
                              }}
                            >
                              <span className="chat-mode-select__option-main">
                                <span
                                  className="chat-mode-select__icon chat-mode-select__icon--asset"
                                  aria-hidden="true"
                                >
                                  <ExtensionIcon />
                                </span>
                                <span className="chat-mode-select__label">{t('chat.extension')}</span>
                              </span>
                              <ChevronRight className="chat-mode-select__chevron" size={16} aria-hidden="true" />
                            </button>
                            {extensionPanelOpen && (
                              <ExtensionPickerPanel
                                panelRef={extensionPanelRef}
                                direction={attachMenuDirection}
                                onClose={() => setExtensionPanelOpen(false)}
                              />
                            )}
                          </div>
                        )}
                        <div className="chat-mode-select__divider" role="separator" />
                        {canUsePlanMenu &&
                          (() => {
                            // 能否切换计划模式由 planModeGate 统一判断，与 `/plan` 命令、
                            // 「计划」chip 关闭按钮共用同一套限制：打开方向受「有未完成目标 /
                            // 会话忙」限制，关闭方向受「会话忙」限制。「会话忙」= 对话进行中 /
                            // 暂停中 / 等待 ask_user 回答（后者 isProcessing 已回到 false，
                            // 但会话没结束，必须一并算忙）。
                            const planToggleDecision = evaluatePlanToggle(activeSessionId, !planActive);
                            const planDisabled = !planToggleDecision.ok;
                            const planTitle = planToggleDecision.reason ? t(planToggleDecision.reason) : undefined;
                            const togglePlan = (next: boolean) => {
                              if (!activeSessionId) return;
                              // 命中限制直接返回（UI 靠 disabled 视觉，无需额外提示条）；
                              // 通过后再跑「打开方向」的互斥副作用，最后由 applyPlanToggle 落状态。
                              if (!evaluatePlanToggle(activeSessionId, next).ok) return;
                              if (next) {
                                // Plan 与 Swarmflow 互斥：开启 Plan 前先关掉 Swarmflow。
                                if (useSessionStore.getState().getRuntime(activeSessionId)?.enableSwarmflow) {
                                  // 互斥关是用户可见的开关变化，必须置 touched 固化：
                                  // default_enabled=true 镜像态（enable=true、touched 未
                                  // 置）下不固化的话，chat.send 省略字段、后端仍按
                                  // default_enabled 开——plan 与 swarmflow 并存撕裂。
                                  useSessionStore.getState().setSwarmflowActive(activeSessionId, false, undefined, true);
                                  setSwarmflowConfigPanelOpen(false);
                                }
                                // goalArmed 为 true 时只可能是"刚选了目标、还没发消息"的
                                // 未提交态，顶掉换成 Plan。
                                useGoalStore.getState().setArmed(activeSessionId, false);
                              }
                              applyPlanToggle(activeSessionId, next, { entrySource: 'plan_toggle' });
                              // 不关闭菜单：用户拨动开关后保持菜单打开，便于看到开关状态变化并继续操作。
                            };
                            return (
                              <div
                                className={cx(
                                  'chat-mode-select__option',
                                  planDisabled && 'chat-mode-select__option--disabled',
                                )}
                                role="menuitem"
                                data-testid="chat-panel-input-attach-menu-plan"
                                title={planTitle}
                                onClick={() => {
                                  if (planDisabled) return;
                                  togglePlan(!planActive);
                                }}
                              >
                                <span className="chat-mode-select__option-main">
                                  <span
                                    className="chat-mode-select__icon chat-mode-select__icon--asset"
                                    aria-hidden="true"
                                  >
                                    <PlanIcon aria-hidden="true" />
                                  </span>
                                  <span className="chat-mode-select__label">{t('plan.toggleLabel')}</span>
                                </span>
                                <Switch checked={planActive} disabled={planDisabled} onChange={togglePlan} />
                              </div>
                            );
                          })()}
                        <GitIdentityOption
                          visible={isTeamMode && workMode === 'code' && gitIdentityOptionEnabled}
                          checked={independentGitIdentity}
                          label={t('gitIdentity.label')}
                          hint={t('gitIdentity.hint')}
                          onChange={toggleIndependentGitIdentity}
                        />
                        {isTeamMode && teamScheduledDispatchEnabled && (
                          <div
                            className={cx(
                              'chat-mode-select__option',
                              teamDispatchToggleDisabled && 'chat-mode-select__option--disabled',
                            )}
                            role="menuitem"
                            data-testid="chat-panel-input-attach-menu-team-dispatch"
                            title={t(teamDispatchToggleDisabled ? 'teamDispatch.readonlyHint' : 'teamDispatch.toggleHint')}
                            onClick={() => setTeamDispatchScheduled(!teamDispatchScheduled)}
                          >
                            <span className="chat-mode-select__option-main">
                              <span className="chat-mode-select__icon" aria-hidden="true">
                                <ListChecks className="w-4 h-4" />
                              </span>
                              <span className="chat-mode-select__label">{t('teamDispatch.toggleLabel')}</span>
                            </span>
                            <Switch
                              checked={teamDispatchScheduled}
                              disabled={teamDispatchToggleDisabled}
                              onChange={setTeamDispatchScheduled}
                            />
                          </div>
                        )}
                        {isTeamMode && teamScheduledDispatchEnabled && teamDispatchScheduled && (
                          <div
                            className={cx(
                              'chat-mode-select__option',
                              'chat-mode-select__option--sub',
                              teamDispatchToggleDisabled && 'chat-mode-select__option--disabled',
                            )}
                            role="menuitem"
                            data-testid="chat-panel-input-attach-menu-team-bootstrap"
                            title={t(teamDispatchToggleDisabled ? 'teamBootstrap.readonlyHint' : 'teamBootstrap.toggleHint')}
                            onClick={() => setTeamBootstrapFramework(!teamBootstrapFramework)}
                          >
                            <span className="chat-mode-select__option-main">
                              <span className="chat-mode-select__icon" aria-hidden="true">
                                <Rocket className="w-4 h-4" />
                              </span>
                              <span className="chat-mode-select__label">{t('teamBootstrap.toggleLabel')}</span>
                            </span>
                            <Switch
                              checked={teamBootstrapFramework}
                              disabled={teamDispatchToggleDisabled}
                              onChange={setTeamBootstrapFramework}
                            />
                          </div>
                        )}
                        <LeaderHarnessOption
                          visible={isTeamMode && !enterprise && leaderHarnessOptionEnabled}
                          value={teamLeaderHarness}
                          config={teamLeaderHarnessConfig}
                          disabled={teamDispatchToggleDisabled}
                          onChange={setTeamLeaderHarness}
                        />
                        {isTeamMode && !enterprise && hittOptionEnabled && (
                          <div
                            className={cx(
                              'chat-mode-select__option',
                              teamDispatchToggleDisabled && 'chat-mode-select__option--disabled',
                            )}
                            role="menuitem"
                            data-testid="chat-panel-input-attach-menu-team-hitt"
                            title={t(teamDispatchToggleDisabled ? 'teamHitt.readonlyHint' : 'teamHitt.toggleHint')}
                            onClick={() => setTeamEnableHitt(!teamEnableHitt)}
                          >
                            <span className="chat-mode-select__option-main">
                              <span className="chat-mode-select__icon" aria-hidden="true">
                                <UserRound className="w-4 h-4" />
                              </span>
                              <span className="chat-mode-select__label">{t('teamHitt.toggleLabel')}</span>
                            </span>
                            <Switch
                              checked={teamEnableHitt}
                              disabled={teamDispatchToggleDisabled}
                              onChange={setTeamEnableHitt}
                            />
                          </div>
                        )}
                        {/* 企业门禁 fail-closed：未下发企业策略时整个入口隐藏，
                            而非置灰——未允许 = 功能不可见。allowed 缺省放行
                            （个人版/无快照），入口渲染不变。 */}
                        {isTeamMode && swarmflowAllowed &&
                          (() => {
                            const toggleSwarmflow = (next: boolean) => {
                              if (!activeSessionId || swarmflowToggleDisabled) return;
                              // Swarmflow 与 Plan 互斥：开启 Swarmflow 前先关掉 Plan。
                              // 这是内部互斥复位（只在 Plan 未提交且会话空闲时可达），不是
                              // 用户主动退出计划模式，故直接 setActive、不过 planModeGate。
                              if (next && planActive) {
                                usePlanStore.getState().setActive(activeSessionId, false);
                              }
                              // 用户直接拨动开关：标记表态，chat.send 此后携带
                              // enable_swarmflow 显式值（未表态时省略走后端兜底）。
                              useSessionStore.getState().setSwarmflowActive(activeSessionId, next, undefined, true);
                            };
                            return (
                              <div
                                className={cx(
                                  'chat-mode-select__option',
                                  swarmflowToggleDisabled && 'chat-mode-select__option--disabled',
                                )}
                                role="menuitem"
                                data-testid="chat-panel-input-attach-menu-swarmflow"
                                title={swarmflowToggleDisabled ? t(swarmflowDisabledHint) : undefined}
                              >
                                <span
                                  className="chat-mode-select__option-main"
                                  onClick={() => {
                                    if (swarmflowToggleDisabled) return;
                                    toggleSwarmflow(!swarmflowActive);
                                  }}
                                >
                                  <span className="chat-mode-select__icon" aria-hidden="true">
                                    <Workflow className="w-4 h-4" />
                                  </span>
                                  <span className="chat-mode-select__label">{t('swarmflow.toggleLabel')}</span>
                                </span>
                                <div className="chat-mode-select__option-actions">
                                  {/* 企业版隐藏配置入口：配置面板只有 token 预算一项，
                                      而企业部署的会话内预算上限由管理面
                                      （team_swarmflow_policy.swarmflow_budget）下发，
                                      用户面不配置——隐藏按钮而非面板内留白。 */}
                                  {!enterprise && (
                                    <button
                                      ref={swarmflowConfigBtnRef}
                                      type="button"
                                      className={cx(
                                        'chat-mode-select__config-btn',
                                        !swarmflowActive && 'chat-mode-select__config-btn--disabled',
                                      )}
                                      aria-haspopup="menu"
                                      aria-expanded={swarmflowConfigPanelOpen}
                                      data-testid="chat-panel-input-attach-menu-swarmflow-config"
                                      title={t('swarmflow.configTitle')}
                                      disabled={!swarmflowActive}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        if (!swarmflowActive) return;
                                        if (!swarmflowConfigPanelOpen) {
                                          if (swarmflowConfigBtnRef.current) {
                                            setSwarmflowConfigAnchor(
                                              swarmflowConfigBtnRef.current.getBoundingClientRect(),
                                            );
                                          }
                                        }
                                        setSwarmflowConfigPanelOpen((open) => !open);
                                      }}
                                    >
                                      <Settings className="w-3.5 h-3.5" aria-hidden="true" />
                                    </button>
                                  )}
                                  <Switch
                                    checked={swarmflowActive}
                                    disabled={swarmflowToggleDisabled}
                                    onChange={toggleSwarmflow}
                                  />
                                </div>
                              </div>
                            );
                          })()}
                        {canUseGoalMenu &&
                          (() => {
                            // Goal 和 Plan 互斥：已有真正生效的计划时不能再选目标。能否武装/解除武装统一走
                            // goalModeGate（evaluateGoalArm/applyGoalArm）——`/goal` 斜杠命令选中即武装、
                            // 目标 tag 关闭按钮也调同一套决策层，不再各自定制一份判断（bugfix 2026092201
                            // bug001；第2轮补上关闭方向的会话忙态保护）。
                            const goalChecked = goalArmed || hasUnfinishedGoal;
                            // bugfix 2026092201 bug001 第2轮：开、关两个方向分别求 evaluateGoalArm 的决策——
                            // 之前"已勾选就永远不 disabled"会导致目标真正执行期间（goalChecked 恒为 true）
                            // 这个开关完全没有保护，随手一点 `next=false` 就会把执行中的目标清掉、会话跟着
                            // 停摆。现在关闭方向也要过 evaluateGoalArm 的忙态检查，跟"计划"开关关闭时受
                            // planModeGate 保护的做法对齐。
                            const goalOffDecision = evaluateGoalArm(activeSessionId, false);
                            const goalOnDecision = evaluateGoalArm(activeSessionId, true);
                            const goalDisabled = goalChecked ? !goalOffDecision.ok : !goalOnDecision.ok;
                            const goalActiveDecision = goalChecked ? goalOffDecision : goalOnDecision;
                            const goalTitle = goalActiveDecision.reason ? t(goalActiveDecision.reason) : undefined;
                            const toggleGoal = (next: boolean) => {
                              if (!activeSessionId) return;
                              if (next) {
                                applyGoalArm(activeSessionId, true);
                                return;
                              }
                              const applied = applyGoalArm(activeSessionId, false);
                              if (!applied) return;
                              if (currentGoal) {
                                onClearGoal?.(activeSessionId);
                              }
                              // 不关闭菜单：用户拨动开关后保持菜单打开，便于看到开关状态变化并继续操作。
                            };
                            return (
                              <div
                                className={cx(
                                  'chat-mode-select__option',
                                  goalDisabled && 'chat-mode-select__option--disabled',
                                )}
                                role="menuitem"
                                data-testid="chat-panel-input-attach-menu-goal"
                                title={goalTitle}
                                onClick={() => {
                                  if (goalDisabled) return;
                                  toggleGoal(!goalChecked);
                                }}
                              >
                                <span className="chat-mode-select__option-main">
                                  <span
                                    className="chat-mode-select__icon chat-mode-select__icon--asset"
                                    aria-hidden="true"
                                  >
                                    <GoalIcon aria-hidden="true" />
                                  </span>
                                  <span className="chat-mode-select__label">{t('goal.toggleLabel')}</span>
                                </span>
                                <Switch checked={goalChecked} disabled={goalDisabled} onChange={toggleGoal} />
                              </div>
                            );
                          })()}
                          {modelGroupMoaVisible && (
                            <div
                              className={cx(
                                'chat-mode-select__option',
                                moaModelToggleDisabled && 'chat-mode-select__option--disabled',
                              )}
                              role="menuitem"
                              data-testid="chat-panel-input-attach-menu-moa-model"
                              title={moaModelToggleDisabled ? t('moaModel.busyHint') : undefined}
                              onClick={() => {
                                if (moaModelToggleDisabled) return;
                                toggleMoaModel(!moaModelEnabled);
                              }}
                            >
                              <span className="chat-mode-select__option-main">
                                <span className="chat-mode-select__icon" aria-hidden="true">
                                  <Workflow className="w-4 h-4" />
                                </span>
                                <span className="chat-mode-select__label">{t('moaModel.toggleLabel')}</span>
                              </span>
                              <Switch
                                checked={moaModelEnabled}
                                disabled={moaModelToggleDisabled}
                                onChange={toggleMoaModel}
                              />
                            </div>
                          )}
                          {!enterprise && !isPtcMode && personalContextMasterEnabled && (
                          <div
                            className="chat-mode-select__option"
                            role="menuitem"
                            data-testid="chat-panel-input-attach-menu-personal-context"
                          >
                            <span className="chat-mode-select__option-main">
                              <span className="chat-mode-select__icon chat-mode-select__icon--asset" aria-hidden="true">
                                <PersonalContextIcon aria-hidden="true" />
                              </span>
                              <span className="chat-mode-select__label">{t('settingsPanel.fields.agent_use_enabled.title')}</span>
                            </span>
                            <PersonalContextAgentUseSwitch
                              isConnected={isConnected}
                              testId="chat-panel-personal-context-use-switch"
                            />
                          </div>
                        )}
                        </>
                        )}
                      </div>,
                      document.body,
                    )}
                </div>
                {workMode === 'design' && showWorkContextRow && (
                  <div className="chat-mode-select" data-testid="chat-panel-video-generation">
                    <div
                      className="chat-mode-select__trigger chat-mode-select__trigger--feature-on chat-mode-select__trigger--current"
                      data-testid="chat-panel-video-generation-trigger"
                    >
                      <span className="chat-mode-select__value">
                        <span className="chat-mode-select__icon" aria-hidden="true">
                          <SquarePlay className="w-4 h-4" />
                        </span>
                        <span className="chat-mode-select__label">{t('chat.videoGeneration')}</span>
                      </span>
                    </div>
                  </div>
                )}
                {workMode !== 'design' && (
                <>
                <div
                  ref={modeMenuRef}
                  className={clsx('chat-mode-select', isModeMenuOpen && 'chat-mode-select--open')}
                  data-testid="chat-panel-mode-select"
                >
                  <button
                    type="button"
                    className="chat-mode-select__trigger"
                    data-testid="chat-panel-mode-select-trigger"
                    data-variant={currentMode.key}
                    onClick={() => {
                      if (modeLocked) return;
                      if (!isModeMenuOpen && modeMenuRef.current) {
                        const rect = modeMenuRef.current.getBoundingClientRect();
                        setModeMenuAnchor(rect);
                      }
                      setIsModeMenuOpen((open) => !open);
                    }}
                    aria-haspopup="menu"
                    aria-expanded={isModeMenuOpen}
                    style={modeLocked ? { cursor: 'default' } : undefined}
                  >
                    <span className="chat-mode-select__value" data-testid="chat-panel-mode-select-value">
                      <span className="chat-mode-select__icon" aria-hidden="true">
                        <currentMode.icon className="w-4 h-4" />
                      </span>
                      <span className="chat-mode-select__label">{currentMode.label}</span>
                    </span>
                    {!modeLocked && (
                      <svg
                        className="chat-mode-select__chevron"
                        viewBox="0 0 20 20"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth={1.8}
                        aria-hidden="true"
                      >
                        <path strokeLinecap="round" strokeLinejoin="round" d="M6 8l4 4 4-4" />
                      </svg>
                    )}
                  </button>

                  {isModeMenuOpen &&
                    modeMenuAnchor &&
                    createPortal(
                      <div
                        ref={modeMenuPortalRef}
                        className="chat-mode-select__menu chat-mode-select__menu--agent-modes"
                        role="menu"
                        data-testid="chat-panel-mode-select-menu"
                        style={{
                          position: 'fixed',
                          left: modeMenuAnchor.left,
                          maxWidth: window.innerWidth - modeMenuAnchor.left - MENU_GAP,
                          zIndex: 9999,
                          ...(menuDirection === 'up'
                            ? {
                                bottom: window.innerHeight - modeMenuAnchor.top + MENU_GAP,
                                maxHeight: modeMenuAnchor.top - MENU_GAP,
                              }
                            : {
                                top: modeMenuAnchor.bottom + MENU_GAP,
                                maxHeight: window.innerHeight - modeMenuAnchor.bottom - MENU_GAP,
                              }),
                        }}
                      >
                        {modeOptions.map((m) => (
                          <button
                            type="button"
                            key={m.key}
                            disabled={m.disabled}
                            onClick={() => void handleModeSelect(m)}
                            onMouseEnter={(e) => {
                              const desc = m.description ?? null;
                              setHoveredOptionDesc(desc);
                              setHoveredOptionRect(desc ? e.currentTarget.getBoundingClientRect() : null);
                            }}
                            onMouseLeave={() => {
                              setHoveredOptionDesc(null);
                              setHoveredOptionRect(null);
                            }}
                            className={clsx(
                              'chat-mode-select__option',
                              currentMode.key === m.key && 'chat-mode-select__option--active',
                            )}
                            role="menuitemradio"
                            aria-checked={currentMode.key === m.key}
                            data-testid="chat-panel-mode-select-option"
                            data-variant={m.key}
                          >
                            <span className="chat-mode-select__option-main">
                              <span className="chat-mode-select__icon" aria-hidden="true">
                                <m.icon className="w-4 h-4" />
                              </span>
                              <span className="chat-mode-select__label">{m.label}</span>
                            </span>
                            {currentMode.key === m.key && (
                              <svg
                                className="chat-mode-select__check"
                                viewBox="0 0 20 20"
                                fill="none"
                                stroke="currentColor"
                                strokeWidth={2}
                                aria-hidden="true"
                              >
                                <path strokeLinecap="round" strokeLinejoin="round" d="M5 10.5l3 3L15 6.5" />
                              </svg>
                            )}
                          </button>
                        ))}
                      </div>,
                      document.body,
                    )}
                  {isModeMenuOpen &&
                    hoveredOptionDesc &&
                    hoveredOptionRect &&
                    createPortal(
                      <div
                        className="adaptive-tooltip"
                        data-testid="chat-panel-mode-select-tooltip"
                        style={{
                          position: 'fixed',
                          top: hoveredOptionRect.top + hoveredOptionRect.height / 2 - 17,
                          left: hoveredOptionRect.right + 11,
                          zIndex: 10000,
                        }}
                      >
                        {hoveredOptionDesc}
                      </div>,
                      document.body,
                    )}
                </div>
                {enterprise && isTeamMode && activeSessionId === NEW_CONVERSATION_ID && teamQuotaHint ? (
                  <span
                    className={clsx('chat-team-quota-hint', teamCreateBlocked && 'chat-team-quota-hint--blocked')}
                    data-testid="chat-panel-team-quota"
                  >
                    {teamQuotaHint}
                  </span>
                ) : null}
                {/* 企业版展示会话授权模式；个人版沿用团队状态只读 / 可配置团队会话的权限选择规则。 */}
                {(enterprise
                  ? enterprisePermission !== undefined
                  : !isTeamMode ||
                    showTeamPermissionStatus ||
                    (canConfigureTeam && !teamDispatchScheduled && !planActive)) && (
                  <PermissionSelector
                    key={activeSessionId}
                    mode={mode}
                    httpReadOnly={httpReadOnly}
                    teamStatusOnly={
                      !enterprise && (
                        !!boundTeamPermission ||
                        (showTeamPermissionStatus && (
                          !canConfigureTeam || teamDispatchScheduled || planActive
                        ))
                      )
                    }
                    teamSmartSupported={isTeamMode}
                    permissionProfile={permissionProfile}
                    selectedTeamPermission={boundTeamPermission ?? firstTeamPermission}
                    enterprisePermission={enterprise ? enterprisePermission : undefined}
                    enterprisePermissionUnknown={enterprisePermissionUnknown}
                    onEnterprisePermissionChange={onEnterprisePermissionChange}
                    onRetryEnterprisePermission={onRetryEnterprisePermission}
                    onSavePermission={onSavePermission}
                    controlPending={permissionControlPending}
                    retryNeeded={(activeSessionId === NEW_CONVERSATION_ID || pendingPermissionChange) && !permissionControlPending}
                  />
                )}
                </>
                )}

                {selectedAgentId && (
                  <div className="chat-agent-tag">
                    <span className="chat-agent-tag__avatar" aria-hidden="true">
                      {selectedAgent && getAgentAvatarUrl(selectedAgent) ? (
                        <img src={getAgentAvatarUrl(selectedAgent) || ''} alt="" />
                      ) : (
                        (selectedAgent?.displayName || selectedAgentId).trim().slice(0, 1).toUpperCase() || '?'
                      )}
                    </span>
                    <span className="chat-agent-tag__label">{selectedAgent?.displayName || selectedAgentId}</span>
                    <button
                      type="button"
                      className="chat-agent-tag__close"
                      aria-label={t('chat.agentRemove')}
                      onClick={() => {
                        if (activeSessionId) setAgentSelectionIntent(activeSessionId, { kind: 'clear' });
                      }}
                    >
                      <WorkIcon name="close" />
                    </button>
                  </div>
                )}
                {displayedGroupId && isTeamMode && (
                  <div
                    className={clsx(
                      'chat-agent-tag chat-agent-group-tag',
                      (agentGroupLocked || existingTeamGroupSelectionDisabled) && 'chat-agent-tag--locked',
                    )}
                    data-testid="chat-panel-agent-group-tag"
                    title={
                      agentGroupLocked
                        ? t('chat.agentGroupBinding')
                        : existingTeamGroupSelectionDisabled
                          ? t('chat.agentGroupFirstBuildOnly')
                          : undefined
                    }
                  >
                    <span className="chat-agent-tag__avatar" aria-hidden="true">
                      {displayedGroup?.avatarUrl && !failedGroupAvatarIds.has(displayedGroup.id) ? (
                        <img
                          src={displayedGroup.avatarUrl}
                          alt=""
                          onError={() =>
                            setFailedGroupAvatarIds((current) =>
                              current.has(displayedGroup.id) ? current : new Set([...current, displayedGroup.id]),
                            )
                          }
                        />
                      ) : (
                        displayedGroupName?.trim().slice(0, 1).toUpperCase() || '?'
                      )}
                    </span>
                    <span className="chat-agent-tag__label" data-testid="chat-panel-agent-group-tag-label">
                      {displayedGroupName}
                    </span>
                    {agentGroupLocked || existingTeamGroupSelectionDisabled ? (
                      <Lock className="chat-agent-tag__lock" size={12} strokeWidth={2} aria-hidden="true" />
                    ) : null}
                    {!(agentGroupLocked || existingTeamGroupSelectionDisabled) && (
                      <button
                        type="button"
                        className="chat-agent-tag__close"
                        aria-label={t('chat.agentGroupRemove')}
                        data-testid="chat-panel-agent-group-tag-close"
                          onClick={() => {
                            if (activeSessionId) clearAgentGroupSelectionIntent(activeSessionId);
                          }}
                        >
                          <WorkIcon name="close" />
                        </button>
                    )}
                  </div>
                )}
                {goalTagVisible &&
                  (() => {
                    // 关闭「目标」tag 与"+"菜单目标开关、evaluateGoalArm 共用同一套忙态保护
                    // （bugfix 2026092201 bug001 第2轮）：目标真正执行期间不能被随手关掉/清除，
                    // 跟「计划」chip 关闭按钮受 planModeGate 保护的做法对齐。
                    const goalCloseBlocked = !evaluateGoalArm(activeSessionId, false).ok;
                    return (
                      <div className="chat-agent-tag" data-testid="chat-panel-goal-tag">
                        <span className="chat-agent-tag__avatar chat-agent-tag__avatar--plain" aria-hidden="true">
                          <GoalIcon aria-hidden="true" />
                        </span>
                        <span className="chat-agent-tag__label" data-testid="chat-panel-goal-tag-label">
                          {t('goal.toolbarTag')}
                        </span>
                        <button
                          type="button"
                          className="chat-agent-tag__close"
                          data-testid="chat-panel-goal-tag-close"
                          disabled={goalCloseBlocked}
                          aria-label={goalCloseBlocked ? t('goal.closeTagDisabled') : t('goal.closeTag')}
                          onClick={() => {
                            if (!activeSessionId) return;
                            const applied = applyGoalArm(activeSessionId, false);
                            if (!applied) return;
                            if (currentGoal) {
                              onClearGoal?.(activeSessionId);
                            }
                          }}
                        >
                          <WorkIcon name="close" />
                        </button>
                      </div>
                    );
                  })()}

                {planTagVisible && (
                  <div className="chat-agent-tag" data-testid="chat-panel-plan-tag">
                    <span className="chat-agent-tag__avatar chat-agent-tag__avatar--plain" aria-hidden="true">
                      <PlanIcon aria-hidden="true" />
                    </span>
                    <span className="chat-agent-tag__label" data-testid="chat-panel-plan-tag-label">
                      {t('plan.toolbarTag')}
                    </span>
                    {(() => {
                      // 关闭「计划」chip 与输入框旁 Plan 开关、`/plan` 命令共用同一套限制
                      // （planModeGate）：会话进行中 / 暂停 / 等待 ask_user 回答时不可退出，
                      // 集群会话建队后永久只读。提示语取闸门给的 reason，别写死忙态文案。
                      const closeDecision = evaluatePlanToggle(activeSessionId, false);
                      const closeBlocked = !closeDecision.ok;
                      return (
                        <button
                          type="button"
                          className="chat-agent-tag__close"
                          data-testid="chat-panel-plan-tag-close"
                          disabled={closeBlocked}
                          aria-label={
                            closeDecision.reason ? t(closeDecision.reason) : t('plan.closeTag')
                          }
                          onClick={() => {
                            applyPlanToggle(activeSessionId, false);
                          }}
                        >
                          <WorkIcon name="close" />
                        </button>
                      );
                    })()}
                  </div>
                )}

                {persistTagVisible && (
                  // 永续会话标记：persist_session 是 session.create 的一次性参数，会话存续期间
                  // 后端没有关闭入口。会话还没有任何消息时展示 ×、点击仅本地隐藏（切走再切回
                  // 会随会话记录回灌回来），hover 沿用 agent-tag「图标换 ×」的交换交互；一旦
                  // 发过消息（hasHistory）直接不渲染 ×，并加 --static 修饰让图标 hover 常显，
                  // 避免悬停时图标消失又没有 × 补位、标签视觉上缺一块。
                  <div
                    className={hasHistory ? 'chat-agent-tag chat-agent-tag--static' : 'chat-agent-tag'}
                    data-testid="chat-panel-persist-tag"
                  >
                    <span className="chat-agent-tag__avatar chat-agent-tag__avatar--plain" aria-hidden="true">
                      <InfinityIcon size={16} aria-hidden="true" />
                    </span>
                    <span className="chat-agent-tag__label" data-testid="chat-panel-persist-tag-label">
                      {t('persistSession.toolbarTag')}
                    </span>
                    {!hasHistory && (
                      <button
                        type="button"
                        className="chat-agent-tag__close"
                        data-testid="chat-panel-persist-tag-close"
                        aria-label={t('persistSession.closeTag')}
                        title={t('persistSession.closeTag')}
                        onClick={() => {
                          if (!activeSessionId) return;
                          useSessionStore.getState().setPersistSession(activeSessionId, false);
                        }}
                      >
                        <WorkIcon name="close" />
                      </button>
                    )}
                  </div>
                )}

                {/* 防御性门卫：swarmflow 是团队能力，开关入口（isTeamMode）之外
                    不应出现标签——镜像/搬运链路漏守卫时这里兜底隐藏。 */}
                {isTeamMode && swarmflowActive && (
                  <div className="chat-goal-tag" data-testid="chat-panel-swarmflow-tag">
                    <button
                      type="button"
                      className="chat-mode-select__trigger"
                      data-testid="chat-panel-swarmflow-tag-label"
                      title={t('swarmflow.tagHint')}
                    >
                      <span className="chat-mode-select__value">
                        <span className="chat-mode-select__icon" aria-hidden="true">
                          <Workflow className="w-3.5 h-3.5" />
                        </span>
                        <span className="chat-mode-select__label">{t('swarmflow.toggleLabel')}</span>
                      </span>
                    </button>
                    <button
                      type="button"
                      className="chat-goal-tag__close"
                      data-testid="chat-panel-swarmflow-tag-close"
                      disabled={swarmflowToggleDisabled}
                      title={swarmflowToggleDisabled ? t(swarmflowDisabledHint) : t('swarmflow.closeTag')}
                      onClick={() => {
                        if (swarmflowToggleDisabled) return;
                        if (!activeSessionId) return;
                        // 用户点 tag 关闭：显式表态关，chat.send 携带 false。
                        useSessionStore.getState().setSwarmflowActive(activeSessionId, false, undefined, true);
                        setSwarmflowConfigPanelOpen(false);
                      }}
                    >
                      <X size={11} strokeWidth={2.5} />
                    </button>
                  </div>
                )}

                {evolutionLabel && (
                  <div
                    className="chat-input-evolution-pill"
                    data-testid="chat-panel-input-evolution-pill"
                    title={evolutionLabel}
                  >
                    <span className="chat-input-evolution-pill__dot" />
                    <span className="chat-input-evolution-pill__label">{evolutionLabel}</span>
                  </div>
                )}
              </div>

              <div className="chat-input-actions" data-testid="chat-panel-input-actions">
                {startingFirstConversation && (
                  <span className="text-xs text-text-muted" role="status" data-testid="chat-panel-first-message-status">
                    {t('chatUi.turnStarting')}
                  </span>
                )}
                {/* {speechSupported && (
            <button
              type="button"
              onPointerDown={handleVoicePointerDown}
              onPointerUp={handleVoicePointerUp}
              onPointerCancel={handleVoicePointerCancel}
              className={cx(
                'chat-input-btn',
                isListening && 'chat-input-btn--recording',
              )}
              title={t('chat.holdToSpeak')}
            >
              {isListening ? (
                <svg className="chat-input-btn-icon" fill="currentColor" viewBox="0 0 24 24">
                  <rect x="6" y="6" width="12" height="12" rx="2" />
                </svg>
              ) : (
                <svg className="chat-input-btn-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.8}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M12 18.75a6 6 0 006-6v-1.5m-6 7.5a6 6 0 01-6-6v-1.5m6 7.5v3.75m-3.75 0h7.5M12 15.75a3 3 0 01-3-3V4.5a3 3 0 116 0v8.25a3 3 0 01-3 3z" />
                </svg>
              )}
            </button>
          )} */}

                {(isAgentMode || isTeamMode) && <ContextUsageIndicator />}

                <WebUIHost
                  key={activeSessionId === NEW_CONVERSATION_ID ? workMode : undefined}
                  slotId="conversation.input.model.before"
                  layout="row"
                  className={cx('chat-input-actions__plugin-slot', isListening && 'chat-input-actions__plugin-slot--hidden')}
                  instanceClassName="flex min-w-0 items-center gap-1.5"
                  styles={pluginModelBeforeStyles}
                  workMode={workMode}
                  {...(activeSessionId === NEW_CONVERSATION_ID
                    ? { scope: 'draft' as const, setDraft: replaceDraftText }
                    : undefined)}
                />

                {isListening ? <RecordingWaveform level={audioLevel} /> : workMode === 'design' ? (
                  <DesignerModelSelector sessionId={activeSessionId ?? undefined}
                    disabled={isProcessing || composerDisabled} readOnly={!isDesignLanding} />
                ) : <ChatModelSelector
                  disabled={chatModelSelectorDisabled}
                  includeModelGroups={!isDesignLanding && !switchingSingleTeamModel}
                />}

                {taskAsrEnabled && <button
                  type="button"
                  onClick={toggleRecording}
                  disabled={composerDisabled || isTranscribing || !taskAsrSupported}
                  className={cx(
                    'chat-input-btn chat-input-btn--microphone',
                    isListening && 'chat-input-btn--recording',
                    (composerDisabled || isTranscribing || !taskAsrSupported) && 'chat-input-btn--disabled',
                  )}
                  aria-label={isTranscribing ? t('chat.transcribing') : isListening ? t('chat.stopRecording') : t('chat.startRecording')}
                  aria-pressed={isListening}
                  data-tooltip={
                    isTranscribing
                      ? t('chat.transcribing')
                      : isListening
                        ? t('chat.stopRecording')
                        : taskAsrSupported
                          ? t('chat.startRecording')
                          : t('speech.recordingUnsupported')
                  }
                  {...micTooltipHandlers}
                  data-testid="chat-panel-input-microphone"
                >
                  {isTranscribing ? (
                    <Loader2
                      className="chat-input-btn-icon chat-input-btn-icon--spin"
                      strokeWidth={1.8}
                      aria-hidden="true"
                    />
                  ) : isListening ? (
                    <Square className="chat-input-btn-icon" fill="currentColor" strokeWidth={1.8} aria-hidden="true" />
                  ) : (
                    <Mic className="chat-input-btn-icon" strokeWidth={1.8} aria-hidden="true" />
                  )}
                </button>}
                {micTooltipNode}

                <ApplicationPluginTaskInputActions
                  eligible={fullDuplexActionEligible && (!isTeamMode || isDesignLanding)}
                  hasTextDraft={hasTextDraft}
                  sessionId={activeSessionId}
                  ensureSession={onEnsureSession}
                  labels={{
                    start: t('chat.taskFullDuplexStart'),
                    starting: t('chat.taskFullDuplexStarting'),
                    stop: t('chat.taskFullDuplexStop'),
                  }}
                  fallback={
                    <>
                      <button
                        type="button"
                        onClick={handleSendButtonClick}
                        disabled={!canSubmit}
                        className={cx(
                          'chat-input-btn chat-input-btn--send',
                          showStop && 'chat-input-btn--stop',
                          canSubmit ? 'chat-input-btn--send-active' : 'chat-input-btn--disabled',
                        )}
                        data-tooltip={landingSubmitting ? undefined : showStop ? t('chat.stop') : t('chat.send')}
                        aria-label={showStop ? t('chat.stop') : t('chat.send')}
                        {...sendTooltipHandlers}
                        data-testid="chat-panel-input-send"
                        data-variant={landingSubmitting ? 'submitting' : showStop ? 'stop' : 'send'}
                      >
                        {landingSubmitting ? (
                          <Loader2
                            className="chat-input-btn-icon chat-input-btn-icon--spin"
                            strokeWidth={1.8}
                            aria-hidden="true"
                          />
                        ) : showStop ? (
                          <Square
                            className="chat-input-btn-icon"
                            fill="currentColor"
                            strokeWidth={1.8}
                            aria-hidden="true"
                          />
                        ) : (
                          <img
                            className="chat-input-btn-icon chat-input-btn-icon--image"
                            src={canSubmit ? sendActiveIcon : sendIcon}
                            alt=""
                            aria-hidden="true"
                          />
                        )}
                      </button>
                      {sendTooltipNode}
                    </>
                  }
                />
              </div>
            </div>
          </div>

          {/* 向上展开的面板必须挂在输入容器下，不能放进 chat-input-body：work-home 的 body 是 position: relative + overflow: hidden，会把面板整体裁掉。 */}
          {composerSuggestion && !showSlashSuggestionBelow && (
            <ComposerSuggestionMenu
              suggestion={composerSuggestion}
              items={composerSuggestionItems}
              highlightedIndex={composerSuggestionIndex}
              navigationMode={composerSuggestionNavigationMode}
              containerRef={composerSuggestionMenuRef}
              onPointerHighlight={(index) => {
                setComposerSuggestionNavigationMode('pointer');
                setComposerSuggestionIndex(index);
              }}
              onPick={insertComposerToken}
              loading={slashCatalogLoading}
              slashSkillsOnly={(isTeamMode && !enterprise) || composerSuggestion.kind === 'skill'}
            />
          )}

          {showWorkContextRow ? (
            <div className="chat-work-context-wrapper" data-testid="chat-panel-work-context-wrapper">
              {showSlashSuggestionBelow && composerSuggestion && (
                <ComposerSuggestionMenu
                  suggestion={composerSuggestion}
                  items={composerSuggestionItems}
                  highlightedIndex={composerSuggestionIndex}
                  navigationMode={composerSuggestionNavigationMode}
                  containerRef={composerSuggestionMenuRef}
                  onPointerHighlight={(index) => {
                    setComposerSuggestionNavigationMode('pointer');
                    setComposerSuggestionIndex(index);
                  }}
                  onPick={insertComposerToken}
                  loading={slashCatalogLoading}
                  slashSkillsOnly={(isTeamMode && !enterprise) || composerSuggestion.kind === 'skill'}
                  placement="below"
                />
              )}
              <div ref={workMenuRef} className="chat-work-context-row" data-testid="chat-panel-work-context-row">
                <div
                  className={clsx('chat-work-select', workMenuOpen === 'project' && 'chat-work-select--open')}
                  data-testid="chat-panel-work-select"
                >
                  <button
                    ref={workTriggerRef}
                    type="button"
                    className={clsx(
                      'chat-work-select__trigger',
                      displayedProject && 'chat-work-select__trigger--selected',
                    )}
                    data-testid="chat-panel-work-select-trigger"
                    onClick={() =>
                      !isWorkContextLocked && setWorkMenuOpen((open) => (open === 'project' ? null : 'project'))
                    }
                    disabled={isWorkContextLocked}
                    data-tooltip={
                      activeSession?.project_dir || displayedProject?.project_dir ||
                      (isWorkContextLocked
                        ? t('multiSession.project.lockedProjectTitle')
                        : t('multiSession.project.chooseProjectDirectory'))
                    }
                    {...workTriggerTooltipHandlers}
                  >
                    <WorkIcon name="folder" className="chat-work-select__root-icon" />
                    <span>{getProjectLabel(displayedProject, t('multiSession.project.chooseProjectDirectory'))}</span>
                    {displayedProject && !isWorkContextLocked ? (
                      <span className="chat-work-select__trigger-action">
                        <svg
                          className="chat-work-select__chevron"
                          width="12"
                          height="12"
                          viewBox="0 0 20 20"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth={1.8}
                          aria-hidden="true"
                        >
                          <path strokeLinecap="round" strokeLinejoin="round" d="M6 8l4 4 4-4" />
                        </svg>
                        <button
                          type="button"
                          className="chat-work-select__clear"
                          data-testid="chat-panel-work-select-clear"
                          aria-label={t('multiSession.project.clearProject')}
                          data-tooltip={t('multiSession.project.clearProject')}
                          {...workClearTooltipHandlers}
                          onMouseEnter={(event) => {
                            workTriggerTooltipHandlers.onMouseLeave();
                            workClearTooltipHandlers.onMouseEnter(event);
                          }}
                          onMouseLeave={() => {
                            workClearTooltipHandlers.onMouseLeave();
                            if (workTriggerRef.current) {
                              workTriggerTooltipHandlers.onMouseEnter({ currentTarget: workTriggerRef.current });
                            }
                          }}
                          onClick={(e) => {
                            e.stopPropagation();
                            setSelectedProject(null);
                            setWorkMenuOpen(null);
                          }}
                        >
                          <WorkIcon name="close" />
                        </button>
                        {workClearTooltipNode}
                      </span>
                    ) : (
                      <svg
                        className="chat-work-select__chevron"
                        width="12"
                        height="12"
                        viewBox="0 0 20 20"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth={1.8}
                        aria-hidden="true"
                      >
                        <path strokeLinecap="round" strokeLinejoin="round" d="M6 8l4 4 4-4" />
                      </svg>
                    )}
                  </button>
                  {workTriggerTooltipNode}
                  {workMenuOpen === 'project' && !isWorkContextLocked ? (
                    <div
                      className={clsx(
                        'chat-work-select__menu',
                        hasInputProjectOptions && 'chat-work-select__menu--projects',
                      )}
                      role="menu"
                      data-testid="chat-panel-work-select-menu"
                    >
                      {!hasInputProjectOptions ? (
                        <ProjectCreateOption onCreate={openProjectCreateDialog} />
                      ) : (
                        <>
                          <label className="chat-work-select__search-wrap">
                            <WorkIcon name="search" />
                            <input
                              className="chat-work-select__search"
                              data-testid="chat-panel-work-select-search"
                              value={projectSearch}
                              onChange={(event) => setProjectSearch(event.target.value)}
                              placeholder={t('multiSession.project.searchProject')}
                            />
                          </label>
                          <div className="chat-work-select__options" data-testid="chat-panel-work-select-options">
                            {inputProjectOptions.map((project) => {
                              const active = selectedProject?.project_id === project.project_id;
                              return (
                                <button
                                  type="button"
                                  key={project.project_id}
                                  className={clsx('chat-work-select__option', active && 'is-active')}
                                  data-testid="chat-panel-work-select-option"
                                  data-variant={project.project_id}
                                  onClick={() => {
                                    setSelectedProject(project);
                                    setWorkMenuOpen(null);
                                  }}
                                  role="menuitemradio"
                                  aria-checked={active}
                                  title={project.project_dir}
                                >
                                  <WorkIcon name="folder" />
                                  <span>{project.name}</span>
                                  {active ? <WorkIcon name="check" className="chat-work-select__check" /> : null}
                                </button>
                              );
                            })}
                            {inputProjectOptions.length === 0 ? (
                              <div className="chat-work-select__empty" data-testid="chat-panel-work-select-empty">
                                {t('multiSession.project.noProjectMatches')}
                              </div>
                            ) : null}
                          </div>
                          <ProjectCreateOption onCreate={openProjectCreateDialog} />
                        </>
                      )}
                    </div>
                  ) : null}
                </div>
                {workMode === 'code' ? (
                  <CodeBranchSelector project={displayedProject} disabled={isProcessing} compact />
                ) : null}
                {workContextActions}
                {projectDirError && !workDialogOpen ? (
                  <div className="app-toast-wrapper app-toast-wrapper--top-center">
                    <div
                      className="app-session-toast"
                      role="status"
                      aria-live="polite"
                      data-testid="chat-panel-work-select-error-toast"
                    >
                      {projectDirError}
                    </div>
                  </div>
                ) : null}
              </div>
            </div>
          ) : null}

          {workDialogOpen ? (
            <div className="chat-work-dialog-backdrop" role="presentation" data-testid="chat-panel-work-dialog">
              <form
                className="chat-work-dialog project-editor"
                data-testid="chat-panel-work-dialog-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  void handleAddProjectDir();
                }}
              >
                <button
                  type="button"
                  className="chat-work-dialog__close"
                  data-testid="chat-panel-work-dialog-close"
                  aria-label={t('common.close')}
                  onClick={() => {
                    setProjectNameDraft('');
                    setProjectDirError(null);
                    setWorkDialogOpen(false);
                  }}
                >
                  <WorkIcon name="close" />
                </button>
                <div className="chat-work-dialog__title" data-testid="chat-panel-work-dialog-title">
                  {t('multiSession.project.createBlank')}
                </div>
                <ProjectNameField id="chat-panel-work-dialog-name-input"
                  className="chat-work-dialog__input"
                  data-testid="chat-panel-work-dialog-name-input"
                  readOnly={projectFolders.checking}
                  value={projectNameDraft}
                  onChange={(event) => setProjectNameDraft(event.target.value)}
                  placeholder={t('multiSession.project.namePlaceholder')}
                  autoFocus
                />
                <ProjectDirectoryList draft={projectFolders} primaryTestId="chat-panel-work-dialog-path-input" />
                {projectDirError ? (
                  <div className="chat-work-dialog__error" data-testid="chat-panel-work-dialog-error">
                    {projectDirError}
                  </div>
                ) : null}
                <div className="chat-work-dialog__actions" data-testid="chat-panel-work-dialog-actions">
                  <button
                    type="button"
                    data-testid="chat-panel-work-dialog-cancel"
                    onClick={() => {
                      setProjectNameDraft('');
                      setProjectDirError(null);
                      setWorkDialogOpen(false);
                    }}
                  >
                    {t('multiSession.project.cancel')}
                  </button>
                  <button
                    type="submit"
                    data-testid="chat-panel-work-dialog-confirm"
                    disabled={!projectNameDraft.trim() || projectFolders.busy}
                  >
                    {t('multiSession.project.createBlank')}
                  </button>
                </div>
              </form>
            </div>
          ) : null}
          {/* 企业版不配置会话内预算：配置按钮已隐藏，面板渲染再加一道
              兜底，防止状态残留导致空面板打开。 */}
          {swarmflowConfigPanelOpen &&
            !enterprise &&
            swarmflowConfigAnchor &&
            activeSessionId &&
            swarmflowAllowed &&
            swarmflowActive &&
            (() => {
              // 方向自适应：齿轮下方空间不足时向上展开，避免卡片被视口底部截断
              const panelHeight = 180;
              const spaceBelow = window.innerHeight - swarmflowConfigAnchor.bottom;
              const openUpward = spaceBelow < panelHeight + 16;
              const panelStyle: CSSProperties = {
                position: 'fixed',
                ...(openUpward
                  ? { bottom: window.innerHeight - swarmflowConfigAnchor.top + 8 }
                  : { top: swarmflowConfigAnchor.top }),
                left: swarmflowConfigAnchor.right + 8,
                zIndex: 9999,
              };
              return createPortal(
                <div
                  ref={swarmflowConfigPanelRef}
                  className="chat-swarmflow-config-panel"
                  data-testid="chat-panel-swarmflow-config-panel"
                  style={panelStyle}
                  onClick={(e) => e.stopPropagation()}
                >
                  <div className="chat-swarmflow-config-panel__header">
                    <span className="chat-swarmflow-config-panel__title">{t('swarmflow.configTitle')}</span>
                    <button
                      type="button"
                      onClick={() => setSwarmflowConfigPanelOpen(false)}
                      className="chat-swarmflow-config-panel__close"
                      aria-label={t('common.close')}
                      data-testid="chat-panel-swarmflow-config-close"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <div className="chat-swarmflow-config-panel__field">
                    <label className="chat-swarmflow-config-panel__label">{t('swarmflow.budgetPanelHint')}</label>
                    {(() => {
                      // 从 store 的 swarmflowBudget（实际 token 数）反推输入框值 + 单位
                      const budgetVal = swarmflowBudget;
                      const isUnlimited = budgetVal == null;
                      let inputValue = '';
                      let inputUnit: 'token' | 'K' | 'M' = 'K';
                      if (!isUnlimited && budgetVal > 0) {
                        if (budgetVal >= 1_000_000 && budgetVal % 1_000_000 === 0) {
                          inputValue = String(budgetVal / 1_000_000);
                          inputUnit = 'M';
                        } else if (budgetVal >= 1000 && budgetVal % 1000 === 0) {
                          inputValue = String(budgetVal / 1000);
                          inputUnit = 'K';
                        } else {
                          inputValue = String(budgetVal);
                          inputUnit = 'token';
                        }
                      }
                      const computeBudget = (val: string, unit: 'token' | 'K' | 'M') => {
                        if (!val.trim()) return null;
                        const n = Number(val.trim());
                        // token 是最小计费单位,后端 int() 截断浮点会丢精度,
                        // 故前端只接受正整数;浮点 / 非数字 / ≤0 一律视作无效。
                        if (!Number.isInteger(n) || n <= 0) return null;
                        const multiplier = unit === 'M' ? 1_000_000 : unit === 'K' ? 1000 : 1;
                        return n * multiplier;
                      };
                      return (
                        <>
                          <div className="chat-swarmflow-config-panel__budget-row">
                            <Input
                              type="number"
                              step={1}
                              min={1}
                              value={inputValue}
                              placeholder={isUnlimited ? '' : t('swarmflow.budgetPlaceholder')}
                              readOnly={swarmflowToggleDisabled}
                              onChange={(v) => {
                                if (swarmflowToggleDisabled) return;
                                const unit = inputUnit;
                                const actual = computeBudget(v, unit);
                                // 输入有效数字→设置上限（自动取消"无限制"）；
                                // 输入空/非数字→回退无限制。用户主动配置，标记表态。
                                useSessionStore.getState().setSwarmflowActive(activeSessionId, true, actual, true);
                              }}
                            />
                            <Select
                              value={inputUnit}
                              disabled={swarmflowToggleDisabled}
                              options={[
                                { value: 'token', label: 'token' },
                                { value: 'K', label: 'K (×1,000)' },
                                { value: 'M', label: 'M (×1,000,000)' },
                              ]}
                              onChange={(val) => {
                                if (swarmflowToggleDisabled) return;
                                const unit = val as 'token' | 'K' | 'M';
                                const actual = computeBudget(inputValue || '500', unit);
                                useSessionStore.getState().setSwarmflowActive(activeSessionId, true, actual, true);
                              }}
                            />
                          </div>
                          {swarmflowBudgetCap != null && (
                            <div className="chat-swarmflow-config-panel__actual-hint">
                              {t('swarmflow.budgetCapHint', { cap: swarmflowBudgetCap.toLocaleString() })}
                            </div>
                          )}
                          <label className="chat-swarmflow-config-panel__unlimited-row">
                            <input
                              type="checkbox"
                              checked={isUnlimited}
                              disabled={swarmflowToggleDisabled}
                              onChange={(e) => {
                                if (swarmflowToggleDisabled) return;
                                if (e.target.checked) {
                                  // 勾选"无限制"→ budget=null，数字自动清空（反推时 inputValue=''）
                                  useSessionStore.getState().setSwarmflowActive(activeSessionId, true, null, true);
                                } else {
                                  // 取消勾选→给默认值 500K
                                  useSessionStore.getState().setSwarmflowActive(activeSessionId, true, 500000, true);
                                }
                              }}
                            />
                            <span className="text-xs text-text-muted">{t('swarmflow.budgetUnlimited')}</span>
                          </label>
                          {!isUnlimited &&
                            (() => {
                              const actual = computeBudget(inputValue, inputUnit);
                              return actual != null ? (
                                <div className="chat-swarmflow-config-panel__actual-hint">
                                  {t('swarmflow.budgetActualHint', { count: actual.toLocaleString() })}
                                </div>
                              ) : null;
                            })()}
                        </>
                      );
                    })()}
                  </div>
                  {swarmflowToggleDisabled && (
                    <span className="chat-swarmflow-config-panel__readonly-hint">
                      {t('swarmflow.configReadonlyHint')}
                    </span>
                  )}
                </div>,
                document.body,
              );
            })()}
        </div>
      </div>

      <Dialog
        open={groupRuntimeNotice !== null}
        titleId="group-runtime-notice-title"
        className="chat-group-runtime-dialog"
        onCancel={() => setGroupRuntimeNotice(null)}
        onBackdropClick={() => setGroupRuntimeNotice(null)}
      >
        <div className="chat-group-runtime-dialog__header" data-testid="chat-panel-group-runtime-notice-header">
          <h2 id="group-runtime-notice-title">{t('chat.agentGroupRuntimeDisabledTitle')}</h2>
          <CloseButton
            testId="chat-panel-group-runtime-notice-close"
            ariaLabel={t('common.close')}
            onClick={() => setGroupRuntimeNotice(null)}
          />
        </div>
        <p className="chat-group-runtime-dialog__message" data-testid="chat-panel-group-runtime-notice">
          {groupRuntimeNotice}
        </p>
        <div className="chat-group-runtime-dialog__actions" data-testid="chat-panel-group-runtime-notice-actions">
          <Button variant="primary" data-testid="chat-panel-group-runtime-notice-confirm"
            onClick={() => setGroupRuntimeNotice(null)}>
            {t('chat.agentGroupRuntimeDisabledConfirm')}
          </Button>
        </div>
      </Dialog>
      {goalOverwriteRequest && (
        <OverwriteGoalConfirmModal
          currentObjective={goalOverwriteRequest.currentObjective}
          requestedObjective={goalOverwriteRequest.requestedObjective}
          onConfirm={() => {
            goalOverwriteRequest.resolve(true);
            setGoalOverwriteRequest(null);
          }}
          onCancel={() => {
            goalOverwriteRequest.resolve(false);
            setGoalOverwriteRequest(null);
          }}
        />
      )}
    </>
  );
});

function ProjectCreateOption({ onCreate }: { onCreate: () => void }) {
  const { t } = useTranslation();
  return (
    <button
      type="button"
      className="chat-work-select__option chat-work-select__option--compact"
      role="menuitem"
      aria-haspopup="dialog"
      data-testid="chat-panel-work-select-add-trigger"
      onClick={onCreate}
    >
      <WorkIcon name="add" />
      <span>{t('multiSession.project.createBlank')}</span>
    </button>
  );
}

/**
 * @ 素材候选里的缩略图。
 *
 * - 图片：直接显示真图；
 * - 视频：没有现成缩略图，用 `<video preload="metadata">` + `#t=` 让浏览器解出第一帧。
 *   先摆类型图标占位，解出帧再换成真帧——服务端不支持 Range，拿不到帧时会一直是图标，
 *   不会出现一个黑方块。
 * - 其余情况（读不到图、不是媒体）退回文件图标；图标按**路径**判类型，因为素材名常常
 *   没有扩展名，只看名字会退成灰向号。
 */
function AssetSuggestionThumb({ src, label, kind, path }: {
  src?: string;
  label: string;
  kind?: string;
  path?: string;
}) {
  const [failed, setFailed] = useState(false);
  const [frameReady, setFrameReady] = useState(false);
  useEffect(() => {
    setFailed(false);
    setFrameReady(false);
  }, [src]);

  const fallback = <FileIcon fileName={path || label} size={18} />;

  if (!src || failed) return fallback;

  if (kind === 'video') {
    return (
      <>
        <video
          className="chat-composer-suggestion__asset-thumb"
          src={`${src}#t=0.1`}
          preload="metadata"
          muted
          playsInline
          onLoadedData={() => setFrameReady(true)}
          onError={() => setFailed(true)}
          style={frameReady ? undefined : { display: 'none' }}
        />
        {frameReady ? null : fallback}
      </>
    );
  }

  if (kind === 'image') {
    return (
      <img
        src={src}
        alt=""
        className="chat-composer-suggestion__asset-thumb"
        onError={() => setFailed(true)}
      />
    );
  }

  return fallback;
}

function ComposerSuggestionMenu({
  suggestion,
  items,
  highlightedIndex,
  navigationMode,
  containerRef,
  onPointerHighlight,
  onPick,
  loading,
  slashSkillsOnly,
  placement = 'above',
}: {
  suggestion: ComposerSuggestionState;
  items: ComposerSuggestionItem[];
  highlightedIndex: number;
  navigationMode: 'keyboard' | 'pointer';
  containerRef?: RefObject<HTMLDivElement>;
  onPointerHighlight: (index: number) => void;
  onPick: (
    kind: ComposerSuggestionKind,
    value: string,
    label: string,
    slashItemKind?: 'command' | 'skill' | 'asset' | 'arg',
    slashTakesArgs?: boolean,
  ) => void;
  loading: boolean;
  slashSkillsOnly: boolean;
  placement?: 'above' | 'below';
}) {
  const isSlashArg = suggestion.kind === 'slashArg';
  const isSlash = suggestion.kind === 'slash' || suggestion.kind === 'skill' || isSlashArg;
  const tokenPrefix = suggestion.kind === 'role' ? '$' : '@';
  const { t } = useTranslation();
  const commandCount = items.filter((item) => item.itemKind === 'command').length;
  const skillCount = items.filter((item) => item.itemKind === 'skill').length;
  const argCount = items.filter((item) => item.itemKind === 'arg').length;
  const listRef = useRef<HTMLDivElement>(null);
  const activeItemRef = useRef<HTMLButtonElement>(null);
  const [slashListMaxHeight, setSlashListMaxHeight] = useState<number>();

  useEffect(() => {
    if (!isSlash || placement === 'below') {
      setSlashListMaxHeight(undefined);
      return;
    }
    const updateMaxHeight = () => {
      const list = listRef.current;
      const frameTop = list?.closest('.chat-input-container')?.getBoundingClientRect().top;
      if (frameTop == null) return;
      const headerBottom =
        list?.closest('.chat-panel-shell')?.querySelector<HTMLElement>('.chat-panel-header')?.getBoundingClientRect()
          .bottom ?? 16;
      // Existing conversations open the picker above the composer. Cap it to
      // the actual free space so a long skill list cannot cover the header.
      setSlashListMaxHeight(Math.max(0, Math.min(320, Math.floor(frameTop - headerBottom - 16))));
    };
    updateMaxHeight();
    window.addEventListener('resize', updateMaxHeight);
    return () => window.removeEventListener('resize', updateMaxHeight);
  }, [isSlash, placement]);

  useEffect(() => {
    const list = listRef.current;
    const activeItem = activeItemRef.current;
    if (!list || !activeItem) return;
    if (highlightedIndex === 0) {
      list.scrollTop = 0;
      return;
    }
    const listRect = list.getBoundingClientRect();
    const itemRect = activeItem.getBoundingClientRect();
    if (itemRect.top < listRect.top) {
      list.scrollTop -= listRect.top - itemRect.top;
    } else if (itemRect.bottom > listRect.bottom) {
      list.scrollTop += itemRect.bottom - listRect.bottom;
    }
  }, [highlightedIndex, items.length]);

  return (
    <div
      ref={containerRef}
      className={clsx(
        'chat-composer-suggestion',
        isSlash && 'chat-composer-suggestion--slash',
        isSlash && placement === 'below' && 'chat-composer-suggestion--below',
        navigationMode === 'keyboard' && 'chat-composer-suggestion--keyboard-nav',
      )}
      role="listbox"
      data-testid="chat-panel-composer-suggestion"
    >
      {!isSlash && (
        <div className="chat-composer-suggestion__header" data-testid="chat-panel-composer-suggestion-header">
          <AtSign size={14} />
          <span>{items.length > 0 && items.every((item) => item.itemKind === 'asset') ? t('sessionAssets.pickTitle') : t('chat.selectTeamMembers')}</span>
        </div>
      )}
      <div
        ref={listRef}
        className="chat-composer-suggestion__list"
        data-testid="chat-panel-composer-suggestion-list"
        style={isSlash && slashListMaxHeight != null ? { maxHeight: slashListMaxHeight } : undefined}
      >
        {items.length === 0 ? (
          <div className="chat-composer-suggestion__empty" data-testid="chat-panel-composer-suggestion-empty">
            {isSlash
              ? loading
                ? slashSkillsOnly
                  ? t('chat.slashPicker.loadingSkills')
                  : t('chat.slashPicker.loadingCommandsAndSkills')
                : slashSkillsOnly
                  ? t('chat.slashPicker.noMatchingSkills')
                  : t('chat.slashPicker.noMatchingCommandsOrSkills')
              : t('chat.noTeamMembersAvailable')}
          </div>
        ) : (
          items.map((item, index) => {
            const showSectionTitle = isSlash && (index === 0 || items[index - 1]?.itemKind !== item.itemKind);
            const sectionCount =
              item.itemKind === 'command' ? commandCount : item.itemKind === 'arg' ? argCount : skillCount;
            return (
              <Fragment key={`${suggestion.kind}:${item.itemKind}:${item.id}`}>
                {showSectionTitle && (
                  <div className="chat-composer-suggestion__section-title">
                    <span data-testid="chat-panel-composer-suggestion-section-label" data-variant={item.itemKind}>
                      {item.itemKind === 'arg'
                        ? t('chat.slashArgs.section', {
                            command:
                              suggestion.kind === 'slashArg' ? `/${suggestion.commandName}` : '',
                          })
                        : item.itemKind === 'command'
                          ? t('chat.slashPicker.commands')
                          : t('chat.slashPicker.skills')}
                    </span>
                    <span>({sectionCount})</span>
                  </div>
                )}
                <button
                  ref={highlightedIndex === index ? activeItemRef : undefined}
                  type="button"
                  className={clsx(
                    'chat-composer-suggestion__item',
                    !item.disabled && highlightedIndex === index && 'chat-composer-suggestion__item--active',
                    item.disabled && 'chat-composer-suggestion__item--disabled',
                  )}
                  role="option"
                  aria-selected={!item.disabled && highlightedIndex === index}
                  aria-disabled={item.disabled || undefined}
                  disabled={item.disabled}
                  title={item.disabledReason}
                  data-testid="chat-panel-composer-suggestion-item"
                  data-variant={item.id}
                  onMouseDown={(event) => event.preventDefault()}
                  onPointerMove={() => {
                    if (!item.disabled) onPointerHighlight(index);
                  }}
                  onClick={() => {
                    if (!item.disabled) {
                      onPick(suggestion.kind, item.id, item.label, item.itemKind, item.takesArgs);
                    }
                  }}
                >
                  {isSlash ? (
                    <>
                      <span
                        className={clsx(
                          'chat-composer-suggestion__slash-icon',
                          item.itemKind === 'skill' && 'chat-composer-suggestion__slash-icon--skill',
                          item.itemKind === 'arg' && 'chat-composer-suggestion__slash-icon--arg',
                        )}
                        aria-hidden="true"
                      >
                        {item.itemKind === 'command' ? <CommandIcon /> : null}
                      </span>
                      <span className="chat-composer-suggestion__text">
                        <span className="chat-composer-suggestion__label">{item.label}</span>
                        {item.description ? (
                          <span
                            className="chat-composer-suggestion__meta"
                            title={item.description}
                            data-testid="chat-panel-composer-suggestion-description"
                            data-variant={item.id}
                          >
                            {item.description}
                          </span>
                        ) : null}
                      </span>
                    </>
                  ) : item.itemKind === 'asset' ? (
                    <>
                      <span className="chat-composer-suggestion__avatar" aria-hidden="true">
                        <AssetSuggestionThumb
                          src={item.previewUrl}
                          label={item.label}
                          kind={item.status}
                          path={item.assetPath}
                        />
                      </span>
                      <span className="chat-composer-suggestion__text">
                        <span className="chat-composer-suggestion__label">{item.label}</span>
                        <span className="chat-composer-suggestion__meta">{`${tokenPrefix}${item.id}`}</span>
                      </span>
                    </>
                  ) : (
                    <>
                      <span className="chat-composer-suggestion__avatar" aria-hidden="true">
                        <TeamMemberAvatar member={item.id} className="chat-composer-suggestion__team-avatar" />
                      </span>
                      <span className="chat-composer-suggestion__text">
                        <span className="chat-composer-suggestion__label">{item.label}</span>
                        <span className="chat-composer-suggestion__meta">{`${tokenPrefix}${item.id}`}</span>
                      </span>
                    </>
                  )}
                </button>
              </Fragment>
            );
          })
        )}
      </div>
    </div>
  );
}

function PermissionSelector({
  teamSmartSupported = false,
  teamStatusOnly = false,
  httpReadOnly = false,
  selectedTeamPermission = null,
  mode,
  permissionProfile,
  enterprisePermission,
  enterprisePermissionUnknown = false,
  onEnterprisePermissionChange,
  onRetryEnterprisePermission,
  onSavePermission,
  controlPending = false,
  retryNeeded = false,
}: {
  teamSmartSupported?: boolean;
  controlPending?: boolean;
  retryNeeded?: boolean;
  teamStatusOnly?: boolean;
  httpReadOnly?: boolean;
  selectedTeamPermission?: Permission | null;
  mode: AgentMode;
  permissionProfile: Permission | null;
  /** 企业版：当前会话的授权模式（以后端为准维护）；undefined 表示开源版。 */
  enterprisePermission?: Permission;
  /** 企业版：当前会话的授权模式未能从后端获取。此时不展示具体档位，点击即重试拉取。 */
  enterprisePermissionUnknown?: boolean;
  onEnterprisePermissionChange?: (permission: Permission) => void;
  onRetryEnterprisePermission?: () => void;
  onSavePermission: (updates: Record<string, string>) => Promise<void>;
  ptcEnabled?: boolean;
  ptcRequiresFullAccess?: boolean;
}) {
  const { t } = useTranslation();
  const enterprise = enterprisePermission !== undefined;
  // 企业版后端状态未知时不静默显示为“默认权限”，避免 UI 与实际会话授权模式不一致。
  const unknown = enterprise && enterprisePermissionUnknown;
  // 企业版会话授权选择器保持可交互；个人版才走团队只读 / HTTP 只读。
  const readOnly = !enterprise && (teamStatusOnly || httpReadOnly);
  const permission: Permission | null = enterprise
    ? enterprisePermission
    : teamStatusOnly
      ? selectedTeamPermission
      : permissionProfile === null && mode === 'agent'
        ? null
        : effectivePermissionProfile(permissionProfile ?? 'default', mode, teamSmartSupported);
  const unavailableReason = controlPending
    ? t('chat.sessionModeSwitch.uncertain')
    : !enterprise && httpReadOnly
      ? t('chat.config.permission.httpReadOnly')
      : !enterprise && teamStatusOnly
        ? t('chat.config.permission.teamStatusOnly')
        : undefined;

  const [isOpen, setIsOpen] = useState(false);
  const [menuDirection, setMenuDirection] = useState<'up' | 'down'>('up');
  const [menuAnchor, setMenuAnchor] = useState<DOMRect | null>(null);
  const [pendingPermission, setPendingPermission] = useState<Permission | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuPortalRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!isOpen) return;
    const handler = (e: PointerEvent) => {
      if (!menuRef.current?.contains(e.target as Node) && !menuPortalRef.current?.contains(e.target as Node))
        setIsOpen(false);
    };
    document.addEventListener('pointerdown', handler);
    return () => document.removeEventListener('pointerdown', handler);
  }, [isOpen]);

  const handleSelect = useCallback(
    (value: Permission) => {
      setIsOpen(false);
      if (readOnly || controlPending || (value === permission && !retryNeeded)) return;
      if (enterprise) {
        if (value === 'full_access') setPendingPermission(value);
        else onEnterprisePermissionChange?.(value);
        return;
      }
      if (value === 'full_access') {
        setPendingPermission('full_access');
      } else {
        onSavePermission({ permissions_profile: value });
      }
    },
    [
      controlPending,
      enterprise,
      onEnterprisePermissionChange,
      permission,
      onSavePermission,
      readOnly,
      retryNeeded,
    ],
  );

  const handleConfirm = useCallback(() => {
    if (pendingPermission && !readOnly && !controlPending) {
      if (enterprise) onEnterprisePermissionChange?.('full_access');
      else onSavePermission({ permissions_profile: pendingPermission });
    }
    setPendingPermission(null);
  }, [
    controlPending,
    enterprise,
    onEnterprisePermissionChange,
    pendingPermission,
    onSavePermission,
    readOnly,
  ]);

  // 企业版只有「默认权限 / 会话级全量授权」两档，不按 mode 过滤；
  // 开源版沿用按 mode 的档位集合，PTC 模式仅完全访问。
  const allowedProfiles: Permission[] = mode === 'ptc'
    ? ['full_access']
    : permissionOptionsForMode(mode, teamSmartSupported || teamStatusOnly);
  const permissionOptions: ChatOptionDef<Permission>[] = enterprise
    ? ENTERPRISE_PERMISSION_OPTIONS
    : PERMISSION_OPTIONS.filter((opt) => allowedProfiles.includes(opt.value));
  const currentPerm = permissionOptions.find((o) => o.value === permission) ?? permissionOptions[0];

  return (
    <>
      <div
        ref={menuRef}
        className={clsx('chat-mode-select', isOpen && 'chat-mode-select--open')}
        data-testid="chat-panel-permission-selector-root"
      >
        <button
          type="button"
          className={clsx(
            'chat-mode-select__trigger',
            !unknown && permission === 'full_access' && 'chat-mode-select__trigger--danger',
          )}
          data-testid="chat-panel-permission-selector-trigger"
          data-variant={unknown ? 'unknown' : permission ?? 'unknown'}
          title={
            unknown
              ? t('chat.config.permission.enterpriseUnknownRetry')
              : enterprise
                ? undefined
                : unavailableReason
          }
          disabled={controlPending}
          aria-busy={controlPending}
          onClick={() => {
            // 未知态不打开档位菜单：点击即重新向后端拉取当前会话的授权模式。
            if (unknown) {
              setIsOpen(false);
              onRetryEnterprisePermission?.();
              return;
            }
            if (!isOpen && menuRef.current) {
              const rect = menuRef.current.getBoundingClientRect();
              setMenuDirection(resolveMenuDirection(rect.bottom, 358));
              setMenuAnchor(rect);
            }
            setIsOpen((v) => !v);
          }}
          aria-haspopup={unknown ? undefined : 'menu'}
          aria-expanded={unknown ? undefined : isOpen}
        >
          <span className="chat-mode-select__value">
            <span className="chat-mode-select__icon" aria-hidden="true">
              {unknown ? <CircleQuestionMark className="w-4 h-4" /> : <currentPerm.icon className="w-4 h-4" />}
            </span>
            <span className="chat-mode-select__label">
              {unknown
                ? t('chat.config.permission.enterpriseUnknown')
                : permission
                  ? t(currentPerm.i18nKey)
                  : t(readOnly ? 'chat.config.permission.teamProfileLabel' : 'common.loading')}
            </span>
          </span>
          {!unknown && (
            <svg
              className="chat-mode-select__chevron"
              viewBox="0 0 20 20"
              fill="none"
              stroke="currentColor"
              strokeWidth={1.8}
              aria-hidden="true"
            >
              <path strokeLinecap="round" strokeLinejoin="round" d="M6 8l4 4 4-4" />
            </svg>
          )}
        </button>

        {isOpen &&
          menuAnchor &&
          createPortal(
            <div
              ref={menuPortalRef}
              className="chat-mode-select__menu perm-select__menu"
              role="menu"
              data-testid="chat-panel-permission-selector-menu"
              style={
                menuDirection === 'up'
                  ? {
                      position: 'fixed',
                      bottom: window.innerHeight - menuAnchor.top + 10,
                      left: menuAnchor.left,
                      zIndex: 9999,
                    }
                  : { position: 'fixed', top: menuAnchor.bottom + 10, left: menuAnchor.left, zIndex: 9999 }
              }
            >
              {permissionOptions.map((opt) => (
                <button
                  type="button"
                  key={opt.value}
                  onClick={() => handleSelect(opt.value)}
                  className={clsx(
                    'chat-mode-select__option',
                    'perm-select__option',
                    permission === opt.value && 'chat-mode-select__option--active',
                  )}
                  role="menuitemradio"
                  aria-checked={permission === opt.value}
                  disabled={readOnly}
                  data-testid="chat-panel-permission-selector-option"
                  data-variant={opt.value}
                >
                  <span className="perm-select__option-main">
                    <span className="chat-mode-select__icon" aria-hidden="true">
                      <opt.icon className="w-4 h-4" />
                    </span>
                    <span className="perm-select__text">
                      <span className="chat-mode-select__label">{t(opt.i18nKey)}</span>
                      {unavailableReason ? (
                        <span className="perm-select__desc">{unavailableReason}</span>
                      ) : opt.descriptionI18nKey && (
                        <span className="perm-select__desc">{t(opt.descriptionI18nKey)}</span>
                      )}
                    </span>
                  </span>
                  {permission === opt.value && (
                    <svg
                      className="chat-mode-select__check"
                      viewBox="0 0 20 20"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth={2}
                      aria-hidden="true"
                    >
                      <path strokeLinecap="round" strokeLinejoin="round" d="M5 10.5l3 3L15 6.5" />
                    </svg>
                  )}
                </button>
              ))}
            </div>,
            document.body,
          )}
      </div>

      {pendingPermission === 'full_access' && !readOnly && (
        <PermissionWarningDialog
          enterprise={enterprise}
          onConfirm={handleConfirm}
          onCancel={() => setPendingPermission(null)}
        />
      )}
    </>
  );
}

function cx(...classes: (string | boolean | undefined | null)[]) {
  return classes.filter(Boolean).join(' ');
}
