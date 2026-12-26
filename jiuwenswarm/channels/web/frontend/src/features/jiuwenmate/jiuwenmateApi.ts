import { avatarHueToken, readAvatarHue } from './avatarHue';
import { createGroupSharingApi } from './groupSharingApi';
import { isColleagueTeamSkill } from './colleagueCapabilities';
import type { Schedule, ScheduleDraft, ScheduleRun } from './schedules/types';
import type {
  JiuwenMateActivity,
  JiuwenMateActivityChannel,
  JiuwenMateActivityDay,
  JiuwenMateActivityGroup,
  JiuwenMateActivityHistoryItem,
  JiuwenMateActivityHour,
  JiuwenMateActivityKindDay,
  JiuwenMateActivityMember,
  JiuwenMateCategory,
  JiuwenMateChannel,
  JiuwenMateChannelMessage,
  JiuwenMateChannelMessagePage,
  JiuwenMateColleague,
  JiuwenMateColleagueDraft,
  JiuwenMateConnection,
  JiuwenMateImPlatform,
  JiuwenMateModelOption,
  JiuwenMateTraceRow,
} from './types';

/** Server RPCs handled by the AgentServer JiuwenMate adapter; the server fixes the namespace. */
export const JIUWENMATE_METHODS = {
  ensureDefault: 'jiuwenmate.colleague.ensure_default',
  list: 'jiuwenmate.colleague.list',
  get: 'jiuwenmate.colleague.get',
  create: 'jiuwenmate.colleague.create',
  settingsGet: 'jiuwenmate.colleague.settings.get',
  settingsUpdate: 'jiuwenmate.colleague.settings.update',
  publish: 'jiuwenmate.colleague.publish',
  setEnabled: 'jiuwenmate.colleague.set_enabled',
  delete: 'jiuwenmate.colleague.delete',
  modelsList: 'jiuwenmate.models.list',
  chatSend: 'jiuwenmate.chat.send',
  chatHistory: 'jiuwenmate.chat.history',
  artifactList: 'jiuwenmate.artifact.list',
  requestGet: 'jiuwenmate.request.get',
  requestAbort: 'jiuwenmate.request.abort',
  permissionDecide: 'jiuwenmate.permission.decide',
  conversationList: 'jiuwenmate.conversation.list',
  conversationRename: 'jiuwenmate.conversation.rename',
  conversationPin: 'jiuwenmate.conversation.pin',
  conversationDelete: 'jiuwenmate.conversation.delete',
  activityGet: 'jiuwenmate.activity.get',
  scheduleList: 'jiuwenmate.schedule.list',
  scheduleCreate: 'jiuwenmate.schedule.create',
  scheduleSetEnabled: 'jiuwenmate.schedule.set_enabled',
  scheduleDelete: 'jiuwenmate.schedule.delete',
  scheduleUpdate: 'jiuwenmate.schedule.update',
  scheduleRun: 'jiuwenmate.schedule.run',
  scheduleHistory: 'jiuwenmate.schedule.history',
  channelList: 'jiuwenmate.channel.list',
  channelMessages: 'jiuwenmate.channel.messages',
  channelTrace: 'jiuwenmate.channel.trace',
  welinkOfficeStatus: 'jiuwenmate.welink_office.status',
  welinkOfficeConnect: 'jiuwenmate.welink_office.connect',
  welinkOfficeDisconnect: 'jiuwenmate.welink_office.disconnect',
  agentMailStatus: 'jiuwenmate.agent_mail.status',
  agentMailAuthBegin: 'jiuwenmate.agent_mail.auth.begin',
  agentMailAuthPoll: 'jiuwenmate.agent_mail.auth.poll',
  agentMailAuthCancel: 'jiuwenmate.agent_mail.auth.cancel',
  agentMailDisconnect: 'jiuwenmate.agent_mail.disconnect',
  dingtalkAuthStatus: 'jiuwenmate.dingtalk_auth.status',
  dingtalkAuthBegin: 'jiuwenmate.dingtalk_auth.begin',
  dingtalkAuthPoll: 'jiuwenmate.dingtalk_auth.poll',
  dingtalkAuthCancel: 'jiuwenmate.dingtalk_auth.cancel',
  dingtalkAuthDisconnect: 'jiuwenmate.dingtalk_auth.disconnect',
} as const;

export interface JiuwenMateDingTalkAuthStatus {
  status: 'unavailable' | 'not_connected' | 'authorizing' | 'connected' | 'error';
  cli_version: string | null;
  error_code?:
    | 'org_access_denied'
    | 'authorization_expired'
    | 'authorization_failed'
    | 'authorization_process_unverified'
    | 'authorization_cleanup_failed';
  operation_id?: string;
  auth_url?: string;
  user_code?: string;
  account?: string;
  organization?: string;
  group_monitor?: {
    status: 'discovering' | 'listening' | 'no_groups' | 'error' | 'disabled' | 'mentions_only' | 'unavailable';
    group_count: number;
  };
}

export interface JiuwenMateWelinkOfficeStatus {
  status: 'connected' | 'not_connected' | 'unavailable';
  email?: string;
  account?: string;
  reason?: string;
}

export interface JiuwenMateAgentMailStatus {
  status: 'unavailable' | 'not_connected' | 'authorizing' | 'connected' | 'error';
  cli_version: string | null;
  email?: string;
  operation_id?: string;
}

export interface JiuwenMateAgentMailAuthorization extends JiuwenMateAgentMailStatus {
  operation_id?: string;
  auth_url?: string;
  frontend_opens_auth?: boolean;
}

export type JiuwenMateSchedule = Schedule;

/** Server push carrying reply fragments of a running private message. */
export const JIUWENMATE_STREAM_EVENT = 'jiuwenmate.chat.stream';

const CATEGORIES: readonly JiuwenMateCategory[] = [
  'education',
  'development',
  'data',
  'document',
  'finance',
  'legal',
  'commerce',
  'content',
  'custom',
];

/** The server stores at most this many characters of an avatar URL; uploaded images are not stored. */
const MAX_AVATAR_URL = 2048;

export type JiuwenMateRequest = (method: string, params?: Record<string, unknown>) => Promise<unknown>;
export type JiuwenMateDeleteMode = 'unbind' | 'purge';
export type JiuwenMateSubscribe = (event: string, handler: (payload: unknown) => void) => () => void;

export interface JiuwenMateWireCapabilities {
  model: string | null;
  skills: string[];
  connectors: string[];
  plugins: string[];
  knowledge: string[];
  starter_prompts: string[];
}

export interface JiuwenMateWireSettings {
  name: string;
  description: string;
  persona?: string;
  tags: string[];
  category: string;
  avatar_url: string;
  group_reply_mode?: 'passive' | 'adaptive';
  permission_profile?: 'default' | 'automatic' | 'full_access';
  capabilities: JiuwenMateWireCapabilities;
}

export interface JiuwenMatePlaceholderModel {
  alias: string;
  index: number;
  reasonKey: 'placeholder' | 'incomplete' | 'invalid';
}

export interface JiuwenMateModelCatalog {
  models: JiuwenMateModelOption[];
  defaultModelId: string;
  defaultModelLabel: string;
  placeholderModels?: JiuwenMatePlaceholderModel[];
}

export interface JiuwenMatePublishedVersion {
  agentId: string;
  configVersion: string;
  publishedAt: string;
}

/** A Web private conversation with a colleague; it is listed once its first message is accepted. */
export interface JiuwenMateConversation {
  id: string;
  title: string;
  updatedAt: string;
  lastMessage?: string;
  pinned?: boolean;
  unread?: boolean;
}

/** A private message and what became of it; replies are only the outputs the colleague's final answer adopted. */
export interface JiuwenMateChatRequest {
  requestId: string;
  conversationId: string;
  messageId: string;
  text: string;
  receivedAt: string;
  status: 'queued' | 'dispatched' | 'ended';
  outcome: string | null;
  running: boolean;
  replies: string[];
  files: JiuwenMateSharedFile[];
  reason: string | null;
  draft: JiuwenMateChatDraft | null;
  reasoning?: JiuwenMateReasoningSegment[];
  tools?: JiuwenMateToolExecution[];
  control: JiuwenMateRequestControl | null;
  recovery: JiuwenMateRequestRecovery | null;
  approval: JiuwenMatePermissionApproval | null;
}

export interface JiuwenMatePermissionApproval {
  approvalId: string;
  requestId: string;
  expiresAt: string;
  status: 'pending' | 'approved' | 'rejected' | 'expired' | 'consumed';
  intercepted: { toolCallId: string; toolName: string; arguments: string; argumentsTruncated: boolean }[];
}

/** A file the colleague handed off with its answer; ``downloadUrl`` is null while its copy is unavailable. */
export interface JiuwenMateSharedFile {
  outputId: string;
  name: string;
  /** Office-relative path. Later handoffs of this path replace earlier ones in the artifact list. */
  path: string | null;
  size: number;
  caption: string | null;
  downloadUrl: string | null;
}

/** How a message left unfinished by a server restart was closed; ``unverifiedToolCalls`` may have run. */
export interface JiuwenMateRequestRecovery {
  decision: 'closed_from_log' | 'closed_by_control' | 'awaiting_continuation';
  unverifiedToolCalls: string[];
}

export type JiuwenMateControlReason = 'stop' | 'cancel';

/** The sender's stop or cancel of a message; ``failed`` means interrupting it raised and ``detail`` says why. */
export interface JiuwenMateRequestControl {
  reason: JiuwenMateControlReason;
  status: 'accepted' | 'failed';
  detail: string | null;
}

/**
 * Text the model is writing for a running message, up to event ``seq`` of its execution. Each model
 * call starts new text; ``closed`` means the call that wrote ``text`` has completed.
 */
export interface JiuwenMateChatDraft {
  executionId: string;
  seq: number;
  text: string;
  closed: boolean;
}

export interface JiuwenMateReasoningSegment {
  executionId: string;
  segmentId: string;
  seq: number;
  text: string;
  closed: boolean;
  startedAt: number;
  updatedAt: number;
}

export interface JiuwenMateToolExecution {
  executionId: string;
  toolCallId: string;
  seq: number;
  toolName: string;
  argsSummary: string;
  status: 'pending' | 'succeeded' | 'failed' | 'unknown';
  resultSummary: string;
  startedAt: number;
  updatedAt: number;
}

/** One pushed step: model text, private reasoning, or a call/execution boundary. */
export interface JiuwenMateStreamEvent {
  kind: 'delta' | 'segment' | 'ended' | 'reasoning' | 'reasoning_end' | 'tool';
  agentId: string;
  requestId: string;
  executionId: string;
  seq: number;
  text: string;
  segmentId?: string;
  offset?: number;
  startedAt?: number;
  updatedAt?: number;
  tool?: JiuwenMateToolExecution;
}

/** How a message is shown: waiting, running, interrupted by a server restart, or its recorded outcome. */
export type JiuwenMateChatPhase =
  | 'queued'
  | 'running'
  | 'interrupted'
  | 'completed'
  | 'ignored'
  | 'paused'
  | 'stopped'
  | 'cancelled'
  | 'failed';

const OUTCOMES: readonly JiuwenMateChatPhase[] = ['completed', 'ignored', 'paused', 'stopped', 'cancelled', 'failed'];

type Wire = Record<string, unknown>;

function record(value: unknown): Wire {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? (value as Wire) : {};
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function count(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0;
}

function texts(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
}

function rows(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function filled(values: readonly string[]): string[] {
  return values.map((item) => item.trim()).filter(Boolean);
}

/** A skill directory or MCP record the colleague publish step can resolve. */
export interface ColleagueResourceOption {
  name: string;
  label: string;
  description: string;
  source?: string;
  updatedAt?: string;
  /** Marketplace asset id, when the saved name must stay the package directory. */
  alias?: string;
  /** Local skill classification. Team skills stay out of single-employee recommendations. */
  skillType?: string;
}

const SELECTABLE_SKILL_TYPES = new Set(['skill', 'swarm_skill', 'multimodal_skill']);

function resourceOption(
  name: string,
  label: string,
  description = '',
  skillType = '',
): ColleagueResourceOption | null {
  const trimmed = name.trim();
  if (!trimmed) return null;
  const type = skillType.trim();
  return {
    name: trimmed,
    label: label.trim() || trimmed,
    description: description.trim(),
    ...(type ? { skillType: type } : {}),
  };
}

function uniqueOptions(options: readonly ColleagueResourceOption[]): ColleagueResourceOption[] {
  const seen = new Set<string>();
  return options.filter((option) => {
    if (seen.has(option.name)) return false;
    seen.add(option.name);
    return true;
  });
}

/**
 * Names publish can copy from the local skill library and the connected MCP state.
 * Marketplace-only skills, disabled skills, skill packs and disconnected connectors are omitted.
 */
export function selectableColleagueResources(
  skillsPayload: unknown,
  connectorsPayload: unknown,
): { skills: ColleagueResourceOption[]; connectors: ColleagueResourceOption[]; plugins: ColleagueResourceOption[] } {
  const skills = uniqueOptions(
    rows(record(skillsPayload).skills).flatMap((item: unknown) => {
      const row = record(item);
      const skillType = text(row.skill_type);
      const kind = text(row.kind);
      if (row.source === 'mcp' || row.installed === false || row.enabled === false) return [];
      if (skillType && !SELECTABLE_SKILL_TYPES.has(skillType)) return [];
      const recordedType = isColleagueTeamSkill({ skillType, kind }) ? skillType || kind : skillType;
      const option = resourceOption(text(row.name), text(row.display_name), text(row.description), recordedType);
      return option ? [option] : [];
    }),
  );
  const connectors = uniqueOptions(
    rows(record(connectorsPayload).items).flatMap((item: unknown) => {
      const row = record(item);
      if (text(row.connection_state) !== 'connected') return [];
      const option = resourceOption(text(row.name), text(row.display_name), text(row.description));
      return option ? [option] : [];
    }),
  );
  const plugins = uniqueOptions(
    rows(record(skillsPayload).plugins).flatMap((item: unknown) => {
      const row = record(item);
      const option = resourceOption(
        text(row.plugin_name) || text(row.name),
        text(row.display_name),
        text(row.description),
      );
      return option ? [option] : [];
    }),
  );
  return { skills, connectors, plugins };
}

function localizedLabel(value: unknown, fallback: string): string {
  if (typeof value === 'string' && value.trim()) return value.trim();
  const row = record(value);
  return text(row.zh) || text(row.en) || fallback;
}

/** Installed plugin packages. Skill-marketplace records are not plugins. */
export function selectablePluginPackages(payload: unknown): ColleagueResourceOption[] {
  return uniqueOptions(
    rows(record(payload).packages).flatMap((item: unknown) => {
      const row = record(item);
      if (row.installed !== true) return [];
      const directory = text(row.packageName) || text(row.id);
      const option = resourceOption(
        directory,
        localizedLabel(row.displayName, directory),
        localizedLabel(row.displayDescription, ''),
      );
      if (!option) return [];
      const assetId = text(row.id);
      return [assetId && assetId !== option.name ? { ...option, alias: assetId } : option];
    }),
  );
}

/** Published personal-context pages an employee can be assigned. */
export function selectableKnowledgePages(payload: unknown): ColleagueResourceOption[] {
  return uniqueOptions(
    rows(record(payload).pages).flatMap((item: unknown) => {
      const row = record(item);
      const option = resourceOption(text(row.name), text(row.label), text(row.description));
      return option
        ? [{
            ...option,
            source: text(row.source) || text(row.source_type) || text(row.origin),
            updatedAt: text(row.updated_at) || text(row.updatedAt) || text(row.updated_time),
          }]
        : [];
    }),
  );
}

/** Settings update that changes only the selected skills and connectors. */
export function withResourceSelection(
  colleague: JiuwenMateColleague,
  models: readonly JiuwenMateModelOption[],
  skills: readonly string[],
  connectors: readonly string[],
): JiuwenMateWireSettings {
  return withColleagueEdit(colleague, models, { skills, connectors });
}

/** One settings update. Omitted fields keep the colleague's current values. */
export function withColleagueEdit(
  colleague: JiuwenMateColleague,
  models: readonly JiuwenMateModelOption[],
  edit: {
    name?: string;
    description?: string;
    persona?: string;
    groupReplyMode?: 'passive' | 'adaptive';
    permissionProfile?: 'default' | 'automatic' | 'full_access';
    tags?: readonly string[];
    model?: string;
    skills?: readonly string[];
    connectors?: readonly string[];
    plugins?: readonly string[];
    knowledge?: readonly string[];
    starterPrompts?: readonly string[];
  },
): JiuwenMateWireSettings {
  const settings = toWireSettings(
    {
      ...colleague,
      name: edit.name ?? colleague.name,
      description: edit.description ?? colleague.description,
      persona: edit.persona ?? colleague.persona,
      groupReplyMode: edit.groupReplyMode ?? colleague.groupReplyMode,
      permissionProfile: edit.permissionProfile ?? colleague.permissionProfile,
      tags: [...(edit.tags ?? colleague.tags)],
      capabilities: {
        ...colleague.capabilities,
        model: edit.model ?? colleague.capabilities.model,
        skills: [...(edit.skills ?? colleague.capabilities.skills)],
        connectors: [...(edit.connectors ?? colleague.capabilities.connectors)],
        plugins: [...(edit.plugins ?? colleague.capabilities.plugins)],
        knowledge: [...(edit.knowledge ?? colleague.capabilities.knowledge)],
        starterPrompts: [...(edit.starterPrompts ?? colleague.capabilities.starterPrompts)],
      },
    },
    models,
  );
  // An editing client's catalog may be stale; the server validates the stored selection.
  settings.capabilities.model = (edit.model ?? colleague.capabilities.model).trim() || null;
  return settings;
}

export type JiuwenMateSettingsEdit = Parameters<typeof withColleagueEdit>[2];

function toConnections(value: unknown, agentId: string, workspaceDir: string | null): JiuwenMateConnection[] {
  const connections = rows(value).flatMap((item): JiuwenMateConnection[] => {
    const wire = record(item);
    const channel = wire.channel;
    if ((channel !== 'web' && channel !== 'feishu' && channel !== 'dingtalk') || !text(wire.agent_id)) return [];
    return [{
      channel,
      connectionKey: text(wire.connection_key),
      agentId: text(wire.agent_id),
      workspaceDir: text(wire.workspace_dir) || null,
    }];
  });
  // Every colleague works on the Web page through its own agent.
  return connections.some((item) => item.channel === 'web')
    ? connections
    : [{ channel: 'web', connectionKey: 'web', agentId, workspaceDir }, ...connections];
}

export function toColleague(value: unknown): JiuwenMateColleague {
  const wire = record(value);
  const capabilities = record(wire.capabilities);
  const category = text(wire.category) as JiuwenMateCategory;
  const avatarUrl = text(wire.avatar_url);
  const avatarHue = readAvatarHue(avatarUrl);
  const id = text(wire.agent_id);
  const workspaceDir = text(wire.workspace_dir) || null;
  return {
    id,
    configId: text(wire.config_id) || id,
    connections: toConnections(wire.connections, id, workspaceDir),
    name: text(wire.name),
    description: text(wire.description),
    groupReplyMode: wire.group_reply_mode === 'passive' ? 'passive' : 'adaptive',
    permissionProfile: wire.permission_profile === 'automatic' || wire.permission_profile === 'full_access'
      ? wire.permission_profile
      : 'default',
    ...(typeof wire.persona === 'string' ? { persona: wire.persona } : {}),
    tags: texts(wire.tags),
    category: CATEGORIES.includes(category) ? category : 'custom',
    ...(text(wire.source_template_id) ? { sourceTemplateId: text(wire.source_template_id) } : {}),
    ...(avatarHue !== null ? { avatarHue } : {}),
    ...(avatarHue === null && avatarUrl ? { avatarUrl } : {}),
    capabilities: {
      model: text(capabilities.model),
      skills: texts(capabilities.skills),
      connectors: texts(capabilities.connectors),
      plugins: texts(capabilities.plugins),
      knowledge: texts(capabilities.knowledge),
      starterPrompts: texts(capabilities.starter_prompts),
    },
    imConfigured: wire.im_configured === true,
    disabled: wire.enabled === false,
    joinedAt: text(wire.created_at),
    isDefault: wire.is_default === true,
    currentVersion: typeof wire.current_version === 'string' ? wire.current_version : null,
    hasUnpublishedChanges: wire.has_unpublished_changes === true,
    hasUnpublishedModelChanges: wire.has_unpublished_model_changes === true,
    workspaceDir,
  };
}

/** Settings to create a colleague from a draft; a model missing from the list falls back to the server default. */
export function toWireSettings(
  draft: JiuwenMateColleagueDraft,
  models: readonly JiuwenMateModelOption[],
): JiuwenMateWireSettings {
  const { capabilities } = draft;
  const avatarUrl = draft.avatarUrl ?? '';
  const hueToken = avatarHueToken(draft.avatarHue ?? -1);
  const persistable = avatarUrl && !avatarUrl.startsWith('data:') && avatarUrl.length <= MAX_AVATAR_URL;
  return {
    name: draft.name.trim(),
    description: draft.description.trim(),
    group_reply_mode: draft.groupReplyMode ?? 'adaptive',
    permission_profile: draft.permissionProfile ?? 'default',
    ...(draft.persona !== undefined ? { persona: draft.persona.trim() } : {}),
    tags: filled(draft.tags),
    category: draft.category,
    avatar_url: persistable ? avatarUrl : hueToken,
    capabilities: {
      model: models.some((item) => item.id === capabilities.model) ? capabilities.model : null,
      skills: filled(capabilities.skills),
      connectors: filled(capabilities.connectors),
      plugins: filled(capabilities.plugins),
      knowledge: filled(capabilities.knowledge),
      starter_prompts: filled(capabilities.starterPrompts),
    },
  };
}

export function toModelCatalog(value: unknown): JiuwenMateModelCatalog {
  const wire = record(value);
  const models = (Array.isArray(wire.models) ? wire.models : []).flatMap((item) => {
    const model = record(item);
    const id = text(model.selection_key);
    if (!id) return [];
    return [{
      id,
      label: text(model.display_name) || text(model.model_name) || id,
      provider: text(model.provider),
      ...(text(model.vendor_key) ? { vendorKey: text(model.vendor_key) } : {}),
    }];
  });
  const placeholderModels = (Array.isArray(wire.placeholder_models) ? wire.placeholder_models : []).flatMap((item) => {
    const row = record(item);
    const alias = text(row.alias);
    const reasonKey = text(row.reason_key);
    if (!alias || !['placeholder', 'incomplete', 'invalid'].includes(reasonKey)) return [];
    return [{ alias, index: Number(row.index) || 0, reasonKey } as JiuwenMatePlaceholderModel];
  });
  return {
    models,
    placeholderModels,
    defaultModelId: text(wire.current_selection),
    defaultModelLabel: text(wire.current_display_name),
  };
}

function toDraft(value: unknown): JiuwenMateChatDraft | null {
  const wire = record(value);
  const executionId = text(wire.execution_id);
  if (!executionId || typeof wire.seq !== 'number') return null;
  return { executionId, seq: wire.seq, text: text(wire.text), closed: wire.closed === true };
}

function toPrivateTool(value: unknown): JiuwenMateToolExecution | null {
  const wire = record(value);
  const executionId = text(wire.execution_id);
  const toolCallId = text(wire.tool_call_id);
  const toolName = text(wire.tool_name);
  const status = text(wire.status) as JiuwenMateToolExecution['status'];
  if (!executionId || !toolCallId || !toolName || count(wire.seq) <= 0
    || !['pending', 'succeeded', 'failed', 'unknown'].includes(status)) return null;
  return {
    executionId, toolCallId, toolName, status, seq: count(wire.seq),
    argsSummary: text(wire.args_summary), resultSummary: text(wire.result_summary),
    startedAt: count(wire.started_at), updatedAt: count(wire.updated_at),
  };
}

export function toStreamEvent(value: unknown): JiuwenMateStreamEvent | null {
  const wire = record(value);
  const kind = text(wire.kind);
  if (!['delta', 'segment', 'ended', 'reasoning', 'reasoning_end', 'tool'].includes(kind)) return null;
  if ((kind === 'reasoning' || kind === 'reasoning_end') && !text(wire.segment_id)) return null;
  const tool = kind === 'tool' ? toPrivateTool(wire.tool) : null;
  if (kind === 'tool' && (!tool || tool.executionId !== wire.execution_id || tool.seq !== wire.seq)) return null;
  const event = {
    kind,
    agentId: text(wire.agent_id),
    requestId: text(wire.request_id),
    executionId: text(wire.execution_id),
    seq: typeof wire.seq === 'number' ? wire.seq : 0,
    text: text(wire.text),
    ...(tool ? { tool } : {}),
    ...((kind === 'reasoning' || kind === 'reasoning_end') ? {
      segmentId: text(wire.segment_id), offset: count(wire.offset),
      startedAt: count(wire.started_at), updatedAt: count(wire.updated_at),
    } : {}),
  } as JiuwenMateStreamEvent;
  return event.agentId && event.requestId && event.executionId && event.seq > 0 ? event : null;
}

export function toConversation(value: unknown): JiuwenMateConversation {
  const wire = record(value);
  const lastMessage = text(wire.last_message);
  return {
    id: text(wire.conversation_id),
    title: text(wire.title),
    updatedAt: text(wire.updated_at),
    ...(lastMessage ? { lastMessage } : {}),
    ...(typeof wire.pinned === 'boolean' ? { pinned: wire.pinned } : {}),
    ...(typeof wire.unread === 'boolean' ? { unread: wire.unread } : {}),
  };
}

/** Puts a conversation that just received a message at the top of the list, replacing its old entry. */
export function upsertConversation(
  conversations: readonly JiuwenMateConversation[],
  conversation: JiuwenMateConversation,
): JiuwenMateConversation[] {
  return [conversation, ...conversations.filter((item) => item.id !== conversation.id)];
}

export function toChatRequest(value: unknown): JiuwenMateChatRequest {
  const wire = record(value);
  const status = text(wire.status);
  return {
    requestId: text(wire.request_id),
    conversationId: text(wire.conversation_id),
    messageId: text(wire.message_id),
    text: text(wire.text),
    receivedAt: text(wire.received_at),
    status: status === 'queued' || status === 'ended' ? status : 'dispatched',
    outcome: typeof wire.outcome === 'string' ? wire.outcome : null,
    running: wire.running === true,
    replies: texts(wire.replies),
    files: toSharedFiles(wire.files),
    reason: typeof wire.reason === 'string' && wire.reason ? wire.reason : null,
    draft: status === 'ended' ? null : toDraft(wire.draft),
    reasoning: rows(wire.reasoning).flatMap((value) => {
      const segment = record(value);
      const executionId = text(segment.execution_id);
      const segmentId = text(segment.segment_id);
      if (!executionId || !segmentId || !text(segment.text)) return [];
      return [{ executionId, segmentId, seq: count(segment.seq), text: text(segment.text),
        closed: status === 'ended' || segment.closed === true,
        startedAt: count(segment.started_at), updatedAt: count(segment.updated_at) }];
    }),
    tools: rows(wire.tools).flatMap((value) => {
      const tool = toPrivateTool(value);
      return tool ? [{ ...tool, status: tool.status === 'pending' && !wire.running ? 'unknown' as const : tool.status }] : [];
    }),
    control: toControl(wire.control),
    recovery: toRecovery(wire.recovery),
    approval: toPermissionApproval(wire.approval),
  };
}

function toPermissionApproval(value: unknown): JiuwenMatePermissionApproval | null {
  const wire = record(value);
  const approvalId = text(wire.approval_id);
  const status = text(wire.status);
  if (!approvalId || !['pending', 'approved', 'rejected', 'expired', 'consumed'].includes(status)) return null;
  const intercepted = rows(wire.intercepted).flatMap((item) => {
    const call = record(item);
    const toolCallId = text(call.tool_call_id);
    const toolName = text(call.tool_name);
    return toolCallId && toolName
      ? [{ toolCallId, toolName, arguments: text(call.arguments), argumentsTruncated: call.arguments_truncated === true }]
      : [];
  });
  return {
    approvalId,
    requestId: text(wire.request_id),
    expiresAt: text(wire.expires_at),
    status: status as JiuwenMatePermissionApproval['status'],
    intercepted,
  };
}

export function sharedFileKey(file: JiuwenMateSharedFile): string {
  return file.path || file.outputId;
}

/** Later handoffs of the same office path replace earlier copies in the artifact list. */
export function latestSharedFiles(requests: readonly { files: readonly JiuwenMateSharedFile[] }[]): JiuwenMateSharedFile[] {
  const latest = new Map<string, JiuwenMateSharedFile>();
  for (const request of requests) {
    for (const file of request.files) latest.set(sharedFileKey(file), file);
  }
  return [...latest.values()];
}

export function formatSharedFileSize(size: number): string {
  if (!Number.isFinite(size) || size < 0) return '0 B';
  if (size < 1024) return `${size} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  const digits = (value: number): number => (value < 10 ? 1 : 0);
  let value = size / 1024;
  let unit = 0;
  // 按取整后的显示值判断进位：1023.99 KB 四舍五入后是 1024 KB，应显示为 1 MB。
  let display = Number(value.toFixed(digits(value)));
  while (unit < units.length - 1 && display >= 1024) {
    value /= 1024;
    unit += 1;
    display = Number(value.toFixed(digits(value)));
  }
  return `${display} ${units[unit]}`;
}

function toSharedFiles(value: unknown): JiuwenMateSharedFile[] {
  return (Array.isArray(value) ? value : []).flatMap((item) => {
    const wire = record(item);
    const outputId = text(wire.output_id);
    const name = text(wire.name);
    if (!outputId || !name) return [];
    const downloadUrl = text(wire.download_url);
    return [
      {
        outputId,
        name,
        path: text(wire.path) || null,
        size: typeof wire.size === 'number' ? wire.size : 0,
        caption: text(wire.caption) || null,
        downloadUrl: downloadUrl.startsWith('/file-api/download?') ? downloadUrl : null,
      },
    ];
  });
}

const DECISIONS: readonly JiuwenMateRequestRecovery['decision'][] = [
  'closed_from_log',
  'closed_by_control',
  'awaiting_continuation',
];

function toRecovery(value: unknown): JiuwenMateRequestRecovery | null {
  const wire = record(value);
  const decision = DECISIONS.find((item) => item === wire.decision);
  return decision ? { decision, unverifiedToolCalls: texts(wire.unverified_tool_calls) } : null;
}

function toControl(value: unknown): JiuwenMateRequestControl | null {
  const wire = record(value);
  if (wire.reason !== 'stop' && wire.reason !== 'cancel') return null;
  return {
    reason: wire.reason,
    status: wire.status === 'failed' ? 'failed' : 'accepted',
    detail: typeof wire.detail === 'string' && wire.detail ? wire.detail : null,
  };
}

export function chatPhase(request: JiuwenMateChatRequest): JiuwenMateChatPhase {
  if (request.status === 'queued') return 'queued';
  if (request.status === 'dispatched') return request.running ? 'running' : 'interrupted';
  const outcome = request.outcome as JiuwenMateChatPhase;
  return OUTCOMES.includes(outcome) ? outcome : 'failed';
}

/** Whether the page should ask again: the message is still waiting or running on the server. */
export function isPending(request: JiuwenMateChatRequest): boolean {
  const phase = chatPhase(request);
  return phase === 'queued' || phase === 'running';
}

function isNewer(draft: JiuwenMateChatDraft | null, than: JiuwenMateChatDraft | null): boolean {
  if (!draft) return false;
  return !than || (draft.executionId === than.executionId && draft.seq > than.seq);
}

function mergePrivateTools(
  current: readonly JiuwenMateToolExecution[] = [],
  incoming: readonly JiuwenMateToolExecution[] = [],
): JiuwenMateToolExecution[] {
  const tools = new Map(current.map((tool) => [`${tool.executionId}:${tool.toolCallId}`, tool]));
  for (const tool of incoming) {
    const key = `${tool.executionId}:${tool.toolCallId}`;
    const previous = tools.get(key);
    if (previous && (previous.seq > tool.seq
      || (previous.seq === tool.seq && previous.status !== 'pending' && tool.status === 'pending'))) continue;
    tools.set(key, { ...tool, startedAt: previous ? Math.min(previous.startedAt, tool.startedAt) : tool.startedAt });
  }
  return [...tools.values()];
}

/**
 * Replaces a request with its newer state, or appends it if the list does not have it yet.
 * Pushed text can be ahead of a query, because the server writes fragments in the background,
 * so a running request keeps the draft it already has when the queried one is older.
 */
export function mergeChatRequest(
  requests: readonly JiuwenMateChatRequest[],
  request: JiuwenMateChatRequest,
): JiuwenMateChatRequest[] {
  const index = requests.findIndex((item) => item.requestId === request.requestId);
  if (index < 0) return [...requests, request];
  const current = requests[index];
  const segments = new Map((current.reasoning ?? []).map((segment) => [segment.segmentId, segment]));
  for (const segment of request.reasoning ?? []) {
    const previous = segments.get(segment.segmentId);
    if (!previous || segment.seq > previous.seq || (segment.seq === previous.seq && segment.closed)) {
      segments.set(segment.segmentId, segment);
    }
  }
  const reasoning = [...segments.values()].map((segment) => ({
    ...segment, closed: segment.closed || request.status === 'ended' || !request.running,
  }));
  const merged = {
    ...request, reasoning,
    tools: mergePrivateTools(current.tools, request.tools).map((tool) => ({
      ...tool, status: tool.status === 'pending' && !request.running ? 'unknown' as const : tool.status,
    })),
    ...(request.status !== 'ended' && isNewer(current.draft, request.draft) ? { draft: current.draft } : {}),
  };
  return requests.map((item, position) => (position === index ? merged : item));
}

/** Applies a pushed step to its request; returns null when the list does not have the request yet. */
export function applyStreamEvent(
  requests: JiuwenMateChatRequest[],
  event: JiuwenMateStreamEvent,
): JiuwenMateChatRequest[] | null {
  const index = requests.findIndex((item) => item.requestId === event.requestId);
  if (index < 0) return null;
  const current = requests[index];
  const draft = current.draft;
  if (current.status === 'ended') return requests;
  if (event.kind === 'tool') {
    const tool = event.tool;
    if (!tool) return requests;
    return requests.map((item, position) => position === index
      ? { ...item, tools: mergePrivateTools(item.tools, [tool]) } : item);
  }
  if (event.kind === 'reasoning' || event.kind === 'reasoning_end') {
    if (!event.segmentId) return requests;
    const reasoning = current.reasoning ?? [];
    const previous = reasoning.find((segment) => segment.segmentId === event.segmentId);
    if (previous && (previous.executionId !== event.executionId || previous.seq >= event.seq)) return requests;
    const offset = event.offset ?? previous?.text.length ?? 0;
    // Missing earlier fragments are recovered by the existing request poll.
    if (event.kind === 'reasoning' && offset > (previous?.text.length ?? 0)) return requests;
    const segment: JiuwenMateReasoningSegment = {
      executionId: event.executionId, segmentId: event.segmentId, seq: event.seq,
      text: event.kind === 'reasoning' ? (previous?.text ?? '').slice(0, offset) + event.text : previous?.text ?? '',
      closed: event.kind === 'reasoning_end',
      startedAt: previous?.startedAt || event.startedAt || Date.now(),
      updatedAt: event.updatedAt || previous?.updatedAt || Date.now(),
    };
    const next = previous ? reasoning.map((item) => item.segmentId === segment.segmentId ? segment : item) : [...reasoning, segment];
    return requests.map((item, position) => position === index ? { ...item, reasoning: next } : item);
  }
  if (event.kind === 'ended') {
    if (!current.reasoning?.some((segment) => segment.executionId === event.executionId && !segment.closed)
      && !current.tools?.some((tool) => tool.executionId === event.executionId && tool.status === 'pending')) return requests;
    return requests.map((item, position) => position === index ? {
      ...item, reasoning: item.reasoning?.map((segment) => segment.executionId === event.executionId
        ? { ...segment, closed: true } : segment),
      tools: item.tools?.map((tool) => tool.executionId === event.executionId && tool.status === 'pending'
        ? { ...tool, status: 'unknown' } : tool),
    } : item);
  }
  if (draft && draft.executionId === event.executionId && draft.seq >= event.seq) return requests;
  const continues = draft !== null && draft.executionId === event.executionId && !draft.closed;
  const next: JiuwenMateChatDraft =
    event.kind === 'delta'
      ? { executionId: event.executionId, seq: event.seq, text: (continues ? draft.text : '') + event.text, closed: false }
      : { executionId: event.executionId, seq: event.seq, text: draft?.executionId === event.executionId ? draft.text : '', closed: true };
  return requests.map((item, position) => (position === index ? {
    ...item, draft: next,
    ...(item.reasoning?.length ? {
      reasoning: item.reasoning.map((segment) => segment.executionId === event.executionId
        ? { ...segment, closed: true } : segment),
    } : {}),
  } : item));
}

export function findModel(catalog: JiuwenMateModelCatalog, id: string): JiuwenMateModelOption | null {
  return catalog.models.find((item) => item.id === (id || catalog.defaultModelId)) ?? null;
}

function toActivityKind(value: unknown): JiuwenMateActivityKindDay | null {
  const row = record(value);
  const date = text(row.date);
  if (!date) return null;
  return {
    date,
    conversation: count(row.conversation),
    channel: count(row.channel),
    schedule: count(row.schedule),
  };
}

function toActivityHistory(value: unknown): JiuwenMateActivityHistoryItem | null {
  const row = record(value);
  const requestId = text(row.request_id);
  const startedAt = text(row.started_at);
  if (!requestId || !startedAt) return null;
  const kind = text(row.kind);
  return {
    requestId,
    title: text(row.title),
    kind: kind === 'channel' || kind === 'schedule' ? kind : 'conversation',
    channel: text(row.channel),
    status: text(row.status),
    tokens: count(row.tokens),
    updatedAt: text(row.updated_at) || null,
    startedAt,
  };
}

function toActivityDay(value: unknown): JiuwenMateActivityDay | null {
  const row = record(value);
  const date = text(row.date);
  if (!date) return null;
  return {
    date,
    tasks: count(row.tasks),
    ...(row.finished_tasks !== undefined ? { finishedTasks: count(row.finished_tasks) } : {}),
    ...(row.failures !== undefined ? { failures: count(row.failures) } : {}),
    ...(row.replies !== undefined ? { replies: count(row.replies) } : {}),
    minutes: count(row.minutes),
    calls: count(row.calls),
    tokens: count(row.tokens),
  };
}

function toActivityHour(value: unknown): JiuwenMateActivityHour | null {
  const row = record(value);
  const date = text(row.date);
  if (!date) return null;
  return { date, hour: count(row.hour), minutes: count(row.minutes), tasks: count(row.tasks), tokens: count(row.tokens) };
}

function toActivityChannel(value: unknown): JiuwenMateActivityChannel | null {
  const row = record(value);
  const channel = text(row.channel);
  if (!channel) return null;
  return {
    channel,
    calls: count(row.calls),
    tokens: count(row.tokens),
    tasks: count(row.tasks),
    replies: count(row.replies),
    failures: count(row.failures),
  };
}

function toActivityGroup(value: unknown): JiuwenMateActivityGroup | null {
  const row = record(value);
  const id = text(row.group_chat_id);
  if (!id) return null;
  return {
    id,
    name: text(row.name) || id,
    platform: text(row.platform),
    artifacts: count(row.artifacts),
    tokens: count(row.tokens),
    tasks: count(row.tasks),
    lastResponseAt: text(row.last_response_at) || null,
  };
}

function toActivityMember(value: unknown): JiuwenMateActivityMember | null {
  const row = record(value);
  const agentId = text(row.agent_id);
  if (!agentId) return null;
  return {
    agentId,
    calls: count(row.calls),
    tokens: count(row.tokens),
    tasks: count(row.tasks),
    replies: count(row.replies),
    failures: count(row.failures),
    companionDays: count(row.companion_days),
    lastResponseAt: text(row.last_response_at) || null,
    days: (Array.isArray(row.days) ? row.days : []).flatMap((item) => {
      const day = toActivityDay(item);
      return day ? [day] : [];
    }),
    kinds: (Array.isArray(row.kinds) ? row.kinds : []).flatMap((item) => {
      const kind = toActivityKind(item);
      return kind ? [kind] : [];
    }),
    history: (Array.isArray(row.history) ? row.history : []).flatMap((item) => {
      const entry = toActivityHistory(item);
      return entry ? [entry] : [];
    }),
    ...(Array.isArray(row.running_task_started_ats)
      ? { runningTaskStartedAts: row.running_task_started_ats.map(text).filter(Boolean) }
      : {}),
    hours: (Array.isArray(row.hours) ? row.hours : []).flatMap((item) => {
      const hour = toActivityHour(item);
      return hour ? [hour] : [];
    }),
    channels: (Array.isArray(row.channels) ? row.channels : []).flatMap((item) => {
      const channel = toActivityChannel(item);
      return channel ? [channel] : [];
    }),
    groups: (Array.isArray(row.groups) ? row.groups : []).flatMap((item) => {
      const group = toActivityGroup(item);
      return group ? [group] : [];
    }),
  };
}

export function toActivity(value: unknown): JiuwenMateActivity {
  const row = record(value);
  return {
    generatedAt: text(row.generated_at),
    members: (Array.isArray(row.members) ? row.members : []).flatMap((item) => {
      const member = toActivityMember(item);
      return member ? [member] : [];
    }),
  };
}

export function toSchedule(value: unknown): JiuwenMateSchedule {
  const plan = record(value);
  return {
    id: text(plan.plan_id),
    agentId: text(plan.agent_id),
    createdAt: text(plan.created_at),
    name: text(plan.name),
    prompt: text(plan.prompt),
    cronExpr: text(plan.cron_expr),
    timezone: text(plan.timezone),
    enabled: plan.enabled === true,
    nextFireAt: text(plan.next_fire_at) || null,
    scheduleKind: plan.schedule_kind === 'interval' || plan.schedule_kind === 'once' ? plan.schedule_kind : 'cron',
    intervalSeconds: typeof plan.interval_seconds === 'number' ? plan.interval_seconds : null,
    runAt: text(plan.run_at) || null,
    startsAt: text(plan.starts_at) || null,
    endsAt: text(plan.ends_at) || null,
    conversationId: text(plan.conversation_id) || `schedule:${text(plan.plan_id)}`,
    runCount: typeof plan.run_count === 'number' ? plan.run_count : 0,
    // Trust server last_status including running: a finished once/ends_at plan can be
    // enabled=false while its latest fire is still in flight; remapping that to paused
    // flashes "已暂停" before "已完成" on the next refresh.
    lastStatus: plan.last_status === 'failed'
      || plan.last_status === 'completed'
      || plan.last_status === 'paused'
      || plan.last_status === 'running'
      ? plan.last_status
      : plan.enabled === true ? 'running' : 'paused',
  };
}

function scheduleParams(draft: ScheduleDraft): Record<string, unknown> {
  return {
    name: draft.name,
    prompt: draft.prompt,
    cron_expr: draft.cronExpr,
    timezone: draft.timezone,
    schedule_kind: draft.scheduleKind,
    interval_seconds: draft.intervalSeconds,
    run_at: draft.runAt,
    starts_at: draft.startsAt,
    ends_at: draft.endsAt,
  };
}

const TRACE_ROLES = ['system', 'context', 'user', 'assistant', 'tool'] as const;
const TRACE_LANES = ['input', 'model', 'tools'] as const;

export function toChannel(value: unknown): JiuwenMateChannel {
  const wire = record(value);
  const platform = text(wire.platform);
  return {
    id: text(wire.id),
    name: text(wire.name) || text(wire.id),
    platform,
    coverage: text(wire.coverage),
    artifacts: Number(wire.artifacts) || 0,
    tokenUsage: Number(wire.token_usage) || 0,
    lastResponseMinutes: Number(wire.last_response_minutes) || 0,
  };
}

export function toChannelMessage(value: unknown): JiuwenMateChannelMessage {
  const wire = record(value);
  const attachments = Array.isArray(wire.attachments)
    ? wire.attachments.flatMap((item) => {
        const attachment = record(item);
        return [{
          title: text(attachment.name) || text(attachment.kind) || 'file',
          kind: text(attachment.kind) || 'file',
        }];
      })
    : Array.from({ length: Number(wire.attachments) || 0 }, () => ({ title: '', kind: 'file' }));
  return {
    id: text(wire.id),
    sender: text(wire.sender),
    fromColleague: wire.own === true,
    mentionColleague: false,
    content: text(wire.text),
    receivedAt: text(wire.received_at),
    status: text(wire.status) || 'normal',
    ...(attachments.length > 0 ? { attachments } : {}),
  };
}

export function toChannelTrace(value: unknown): { startedAt: string; rows: JiuwenMateTraceRow[] } {
  const wire = record(value);
  const rows = (Array.isArray(wire.rows) ? wire.rows : []).map((item) => {
    const row = record(item);
    const role = text(row.role);
    const lane = text(row.lane);
    return {
      id: text(row.id),
      traceId: text(row.trace_id) || text(row.id),
      turn: Number(row.turn) || 1,
      role: TRACE_ROLES.includes(role as (typeof TRACE_ROLES)[number]) ? (role as JiuwenMateTraceRow['role']) : 'system',
      lane: TRACE_LANES.includes(lane as (typeof TRACE_LANES)[number]) ? (lane as JiuwenMateTraceRow['lane']) : 'input',
      content: text(row.content),
      startMs: Number(row.start_ms) || 0,
      durationMs: Number(row.duration_ms) || 0,
      inputTokens: Number(row.input_tokens) || 0,
      outputTokens: Number(row.output_tokens) || 0,
    };
  });
  return { startedAt: text(wire.started_at), rows };
}

export function createJiuwenMateApi(request: JiuwenMateRequest, subscribe?: JiuwenMateSubscribe) {
  const colleague = async (method: string, params?: Record<string, unknown>) =>
    toColleague(record(await request(method, params)).colleague);

  return {
    sharing: createGroupSharingApi(request),
    /** Ensures 小九 exists, then lists every colleague. */
    async loadColleagues(): Promise<JiuwenMateColleague[]> {
      await request(JIUWENMATE_METHODS.ensureDefault);
      const listed = record(await request(JIUWENMATE_METHODS.list));
      return (Array.isArray(listed.colleagues) ? listed.colleagues : []).map(toColleague);
    },
    getColleague: (agentId: string) => colleague(JIUWENMATE_METHODS.get, { agent_id: agentId }),
    createColleague: (draft: JiuwenMateColleagueDraft, models: readonly JiuwenMateModelOption[]) =>
      colleague(JIUWENMATE_METHODS.create, {
        settings: toWireSettings(draft, models),
        ...(draft.sourceTemplateId
          ? {
              source_template_id: draft.sourceTemplateId,
              unique_source: true,
              ...(draft.installedPackageName ? { template_id: draft.installedPackageName } : {}),
            }
          : {}),
      }),
    async readSettings(agentId: string): Promise<JiuwenMateWireSettings> {
      return record(await request(JIUWENMATE_METHODS.settingsGet, { agent_id: agentId })).settings as JiuwenMateWireSettings;
    },
    async saveSettings(
      agentId: string, models: readonly JiuwenMateModelOption[], edit: JiuwenMateSettingsEdit,
    ): Promise<JiuwenMateColleague> {
      const current = record(await request(JIUWENMATE_METHODS.settingsGet, { agent_id: agentId }));
      const source = toColleague({ ...record(current.settings), agent_id: agentId });
      const settings = withColleagueEdit(source, models, edit);
      await request(JIUWENMATE_METHODS.settingsUpdate, {
        agent_id: agentId, settings,
      });
      const replyModeOnly = edit.groupReplyMode !== undefined && Object.keys(edit).every((key) => key === 'groupReplyMode');
      if (settings.capabilities.model && !replyModeOnly) await request(JIUWENMATE_METHODS.publish, { agent_id: agentId });
      return colleague(JIUWENMATE_METHODS.get, { agent_id: agentId });
    },
    updateSettings: (agentId: string, settings: JiuwenMateWireSettings) =>
      colleague(JIUWENMATE_METHODS.settingsUpdate, { agent_id: agentId, settings }),
    async publish(agentId: string): Promise<JiuwenMatePublishedVersion> {
      const version = record(record(await request(JIUWENMATE_METHODS.publish, { agent_id: agentId })).version);
      return {
        agentId: text(version.agent_id),
        configVersion: text(version.config_version),
        publishedAt: text(version.published_at),
      };
    },
    setColleagueEnabled: (agentId: string, enabled: boolean) =>
      colleague(JIUWENMATE_METHODS.setEnabled, { agent_id: agentId, enabled }),
    /** ``unbind`` hides the colleague and keeps every connection's data; ``purge`` deletes all of it. */
    async deleteColleague(agentId: string, mode: JiuwenMateDeleteMode): Promise<void> {
      await request(JIUWENMATE_METHODS.delete, { agent_id: agentId, mode });
    },
    /** Binds an IM app to the colleague; the server keeps one agent per app. */
    async bindConnection(colleague: JiuwenMateColleague, platform: JiuwenMateImPlatform, credentials: {
      appId: string;
      appSecret: string;
      robotCode?: string;
    }): Promise<void> {
      await request(`channel.${platform}.bind_agent`, platform === 'dingtalk'
        ? {
            config_id: colleague.configId,
            client_id: credentials.appId,
            client_secret: credentials.appSecret,
            ...(credentials.robotCode !== undefined ? { robot_code: credentials.robotCode } : {}),
          }
        : { config_id: colleague.configId, app_id: credentials.appId, app_secret: credentials.appSecret });
    },
    /** Removes the IM app; its agent keeps its data and returns if the same app is bound again. */
    async unbindConnection(connection: JiuwenMateConnection): Promise<void> {
      if (connection.channel === 'web') return;
      const idKey = connection.channel === 'dingtalk' ? 'client_id' : 'app_id';
      await request(
        `channel.${connection.channel}.unbind_agent`,
        { [idKey]: connection.connectionKey, persistent_agent_id: connection.agentId },
      );
    },
    async listModels(): Promise<JiuwenMateModelCatalog> {
      return toModelCatalog(await request(JIUWENMATE_METHODS.modelsList));
    },
    async loadActivity(): Promise<JiuwenMateActivity> {
      const viewer = {
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || '',
        utc_offset_minutes: -new Date().getTimezoneOffset(),
      };
      return toActivity(record(await request(JIUWENMATE_METHODS.activityGet, viewer)).activity);
    },
    async listSchedules(agentId?: string): Promise<JiuwenMateSchedule[]> {
      const listed = record(await request(JIUWENMATE_METHODS.scheduleList, agentId ? { agent_id: agentId } : {}));
      return (Array.isArray(listed.plans) ? listed.plans : []).map(toSchedule);
    },
    async createSchedule(agentId: string, draft: ScheduleDraft): Promise<JiuwenMateSchedule> {
      const created = record(
        await request(JIUWENMATE_METHODS.scheduleCreate, {
          agent_id: agentId,
          ...scheduleParams(draft),
        }),
      );
      return toSchedule(created.plan);
    },
    async updateSchedule(planId: string, draft: ScheduleDraft): Promise<JiuwenMateSchedule> {
      const updated = record(await request(JIUWENMATE_METHODS.scheduleUpdate, {
        plan_id: planId, ...scheduleParams(draft),
      }));
      return toSchedule(updated.plan);
    },
    async runSchedule(planId: string): Promise<string> {
      return text(record(await request(JIUWENMATE_METHODS.scheduleRun, { plan_id: planId })).request_id);
    },
    async scheduleHistory(planId: string): Promise<{ plan: JiuwenMateSchedule; runs: ScheduleRun[] }> {
      const result = record(await request(JIUWENMATE_METHODS.scheduleHistory, { plan_id: planId }));
      return {
        plan: toSchedule(result.plan),
        runs: (Array.isArray(result.runs) ? result.runs : []).map((item) => {
          const run = record(item);
          return {
            requestId: text(run.request_id), scheduledFor: text(run.scheduled_for),
            status: text(run.status), description: text(run.description),
          };
        }),
      };
    },
    async setScheduleEnabled(planId: string, enabled: boolean): Promise<JiuwenMateSchedule> {
      const updated = record(
        await request(JIUWENMATE_METHODS.scheduleSetEnabled, { plan_id: planId, enabled }),
      );
      return toSchedule(updated.plan);
    },
    async deleteSchedule(planId: string): Promise<void> {
      await request(JIUWENMATE_METHODS.scheduleDelete, { plan_id: planId });
    },
    async listChannels(agentId: string): Promise<JiuwenMateChannel[]> {
      const listed = record(await request(JIUWENMATE_METHODS.channelList, { agent_id: agentId }));
      return (Array.isArray(listed.channels) ? listed.channels : []).map(toChannel);
    },
    async channelMessages(agentId: string, groupId: string, cursor?: string): Promise<JiuwenMateChannelMessagePage> {
      const listed = record(await request(JIUWENMATE_METHODS.channelMessages, {
        agent_id: agentId,
        group_id: groupId,
        ...(cursor ? { cursor } : {}),
      }));
      return {
        messages: (Array.isArray(listed.messages) ? listed.messages : []).map(toChannelMessage),
        nextCursor: text(listed.next_cursor) || null,
        status: text(listed.status) || 'empty',
        coverage: text(listed.coverage) || 'archive',
      };
    },
    async channelTrace(agentId: string, groupId: string): Promise<{ startedAt: string; rows: JiuwenMateTraceRow[] }> {
      return toChannelTrace(await request(JIUWENMATE_METHODS.channelTrace, { agent_id: agentId, group_id: groupId }));
    },
    async welinkOfficeStatus(agentId: string): Promise<JiuwenMateWelinkOfficeStatus> {
      return record(await request(JIUWENMATE_METHODS.welinkOfficeStatus, { agent_id: agentId })).welink_office as JiuwenMateWelinkOfficeStatus;
    },
    async connectWelinkOffice(agentId: string, email: string): Promise<JiuwenMateWelinkOfficeStatus> {
      return record(await request(JIUWENMATE_METHODS.welinkOfficeConnect, { agent_id: agentId, email })).welink_office as JiuwenMateWelinkOfficeStatus;
    },
    async disconnectWelinkOffice(agentId: string): Promise<JiuwenMateWelinkOfficeStatus> {
      return record(await request(JIUWENMATE_METHODS.welinkOfficeDisconnect, { agent_id: agentId })).welink_office as JiuwenMateWelinkOfficeStatus;
    },
    async agentMailStatus(agentId: string): Promise<JiuwenMateAgentMailStatus> {
      return record(await request(JIUWENMATE_METHODS.agentMailStatus, { agent_id: agentId })).agent_mail as JiuwenMateAgentMailStatus;
    },
    async beginAgentMailAuth(agentId: string): Promise<JiuwenMateAgentMailAuthorization> {
      return record(await request(JIUWENMATE_METHODS.agentMailAuthBegin, { agent_id: agentId })).authorization as JiuwenMateAgentMailAuthorization;
    },
    async pollAgentMailAuth(agentId: string, operationId: string): Promise<JiuwenMateAgentMailStatus> {
      return record(await request(JIUWENMATE_METHODS.agentMailAuthPoll, { agent_id: agentId, operation_id: operationId })).agent_mail as JiuwenMateAgentMailStatus;
    },
    async cancelAgentMailAuth(agentId: string, operationId: string): Promise<JiuwenMateAgentMailStatus> {
      return record(await request(JIUWENMATE_METHODS.agentMailAuthCancel, { agent_id: agentId, operation_id: operationId })).agent_mail as JiuwenMateAgentMailStatus;
    },
    async disconnectAgentMail(agentId: string): Promise<JiuwenMateAgentMailStatus> {
      return record(await request(JIUWENMATE_METHODS.agentMailDisconnect, { agent_id: agentId })).agent_mail as JiuwenMateAgentMailStatus;
    },
    async dingtalkAuthStatus(agentId: string, connectionKey: string): Promise<JiuwenMateDingTalkAuthStatus> {
      return record(await request(JIUWENMATE_METHODS.dingtalkAuthStatus, { agent_id: agentId, connection_key: connectionKey })).dingtalk_auth as JiuwenMateDingTalkAuthStatus;
    },
    async beginDingTalkAuth(agentId: string, connectionKey: string): Promise<JiuwenMateDingTalkAuthStatus> {
      return record(await request(JIUWENMATE_METHODS.dingtalkAuthBegin, { agent_id: agentId, connection_key: connectionKey })).authorization as JiuwenMateDingTalkAuthStatus;
    },
    async pollDingTalkAuth(agentId: string, connectionKey: string, operationId: string): Promise<JiuwenMateDingTalkAuthStatus> {
      return record(await request(JIUWENMATE_METHODS.dingtalkAuthPoll, { agent_id: agentId, connection_key: connectionKey, operation_id: operationId })).dingtalk_auth as JiuwenMateDingTalkAuthStatus;
    },
    async cancelDingTalkAuth(agentId: string, connectionKey: string, operationId: string): Promise<JiuwenMateDingTalkAuthStatus> {
      return record(await request(JIUWENMATE_METHODS.dingtalkAuthCancel, { agent_id: agentId, connection_key: connectionKey, operation_id: operationId })).dingtalk_auth as JiuwenMateDingTalkAuthStatus;
    },
    async disconnectDingTalkAuth(agentId: string, connectionKey: string): Promise<JiuwenMateDingTalkAuthStatus> {
      return record(await request(JIUWENMATE_METHODS.dingtalkAuthDisconnect, { agent_id: agentId, connection_key: connectionKey })).dingtalk_auth as JiuwenMateDingTalkAuthStatus;
    },
    /** Sends a private message; resending the same message id returns the request it already created. */
    async sendMessage(
      agentId: string,
      conversationId: string,
      message: string,
      messageId: string,
    ): Promise<{ request: JiuwenMateChatRequest; conversation: JiuwenMateConversation }> {
      const sent = record(
        await request(JIUWENMATE_METHODS.chatSend, {
          agent_id: agentId,
          conversation_id: conversationId,
          text: message,
          message_id: messageId,
        }),
      );
      return { request: toChatRequest(sent.request), conversation: toConversation(sent.conversation) };
    },
    async history(agentId: string, conversationId: string): Promise<JiuwenMateChatRequest[]> {
      const listed = record(
        await request(JIUWENMATE_METHODS.chatHistory, { agent_id: agentId, conversation_id: conversationId }),
      );
      return (Array.isArray(listed.requests) ? listed.requests : []).map(toChatRequest);
    },
    async listArtifacts(agentId: string): Promise<JiuwenMateSharedFile[]> {
      const listed = record(await request(JIUWENMATE_METHODS.artifactList, { agent_id: agentId }));
      return toSharedFiles(listed.files);
    },
    /** The colleague's conversations, latest message first. */
    async listConversations(agentId: string): Promise<JiuwenMateConversation[]> {
      const listed = record(await request(JIUWENMATE_METHODS.conversationList, { agent_id: agentId }));
      return (Array.isArray(listed.conversations) ? listed.conversations : []).map(toConversation);
    },
    async renameConversation(agentId: string, conversationId: string, title: string): Promise<JiuwenMateConversation> {
      const renamed = record(
        await request(JIUWENMATE_METHODS.conversationRename, { agent_id: agentId, conversation_id: conversationId, title }),
      );
      return toConversation(renamed.conversation);
    },
    async setConversationPinned(
      agentId: string,
      conversationId: string,
      pinned: boolean,
    ): Promise<JiuwenMateConversation> {
      const updated = record(
        await request(JIUWENMATE_METHODS.conversationPin, {
          agent_id: agentId,
          conversation_id: conversationId,
          pinned,
        }),
      );
      return toConversation(updated.conversation);
    },
    async deleteConversation(agentId: string, conversationId: string): Promise<void> {
      await request(JIUWENMATE_METHODS.conversationDelete, { agent_id: agentId, conversation_id: conversationId });
    },
    /** Stops a running message or cancels a queued one; a repeated control returns the first one. */
    async abortRequest(requestId: string, reason: JiuwenMateControlReason): Promise<JiuwenMateChatRequest> {
      return toChatRequest(record(await request(JIUWENMATE_METHODS.requestAbort, { request_id: requestId, reason })).request);
    },
    async getRequest(requestId: string): Promise<JiuwenMateChatRequest> {
      return toChatRequest(record(await request(JIUWENMATE_METHODS.requestGet, { request_id: requestId })).request);
    },
    async decidePermission(
      approvalId: string,
      conversationId: string,
      decision: 'approve' | 'reject',
      toolCallId?: string,
    ): Promise<JiuwenMateChatRequest> {
      return toChatRequest(record(await request(JIUWENMATE_METHODS.permissionDecide, {
        approval_id: approvalId,
        conversation_id: conversationId,
        decision,
        ...(toolCallId ? { tool_call_id: toolCallId } : {}),
      })).request);
    },
    /** Receives pushed reply steps; without a push connection nothing arrives and querying still works. */
    onStream(handler: (event: JiuwenMateStreamEvent) => void): () => void {
      if (!subscribe) return () => undefined;
      return subscribe(JIUWENMATE_STREAM_EVENT, (payload) => {
        const event = toStreamEvent(payload);
        if (event) handler(event);
      });
    },
  };
}

export type JiuwenMateApi = ReturnType<typeof createJiuwenMateApi>;

export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return typeof error === 'string' ? error : '';
}
