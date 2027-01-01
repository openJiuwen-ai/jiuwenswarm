/**
 * 类型导出
 */

export * from './goal';
export * from './message';
export * from './skillTree';
export * from './beamSearch';
export * from './todo';
export * from './websocket';
export * from './askUserDisposition';
export * from './subagent';
export * from './contextUsage';
export * from './sessionTokenUsage';
export * from '../features/workspace/projectTypes';

// 会话类型
/** Stable selection DTO used by session/cron/runtime APIs. */
export type ModelSelection =
  { type: 'model'; id: string; route_id?: never } | { type: 'model_group'; id: string; route_id?: string | null };

/**
 * session.permission.get({session_id}) returns this selection with ready/read_only.
 * set({session_id, profile, revision}) saves a Single choice by CAS while idle.
 * session.create permissions_profile/create_token carry initial intent; chat never changes it.
 * ACK confirms persistence; execution admission installs it or fails closed.
 * Team final-spec binding confirms the effective choice and makes it read-only.
 */
export interface PermissionSelection {
  profile: Permission;
  revision: number;
  bound_team_name?: string;
}

export interface Session {
  permission_selection?: PermissionSelection;
  type?: 'chat' | 'group_chat';
  /** Application NPC conversations are read-only in the Swarm chat surface. */
  npc_session?: boolean;
  session_id: string;
  title: string;
  project_id: string;
  project_dir: string;
  /** Session 创建时锁定；true 表示启用 Persist Session，创建后不可修改。 */
  persist_session?: boolean;
  work_mode?: import('../features/workspace/projectTypes').WorkMode;
  pinned?: boolean;
  pin_order?: number;
  renamed_at?: string | null;
  display_title?: string | null;
  is_custom_title?: boolean;
  title_source?: 'auto' | 'user';
  /** Direct parent session when this conversation was created by fork. */
  forked_from?: string;
  model?: string;
  /** Stable selection persisted via session.selection.set / metadata. */
  model_selection?: ModelSelection | null;
  /** Legacy server metadata; collaboration is derived from feature settings and model_selection. */
  moa_enabled?: boolean;
  /** Persisted user intent for a single-agent model group: true = MoA, false = failover. */
  moa_model_enabled?: boolean;
  mode: AgentMode;
  /** WebSocket metadata can omit activity when execution recovery has no current snapshot. */
  status?: SessionStatus;
  message_count: number;
  created_at: string;
  updated_at: string;
  is_active?: boolean;
  is_processing?: boolean;
  /** Front-persisted failure, retained across Worker and browser restarts. */
  last_turn_error?: { request_id: string; error: string; code: string; timestamp: number } | null;
  organization_owner_stopped?: boolean;
  /** Team runtime parked in Runner pool (RuntimeState.PAUSED); enterprise HTTP refresh source. */
  is_paused?: boolean;
  queued_session_messages?: Array<{
    message_id: string;
    target_session_id: string;
    source_session_id: string;
    source_title: string;
    content: string;
    status: string;
  }>;
  can_continue_queued_session_messages?: boolean;
  current_task?: string;
  tools?: string[];
  team_name?: string;
  /** 首条团队消息成功绑定的 AgentGroup id；后端 metadata 读回后成为只读绑定。 */
  agent_group_name?: string | null;
  /** 首次 AgentGroup 绑定时锁定的 leader 身份；旧 session 可能没有该字段。 */
  team_leader_identity?: unknown;
  /** 首次 AgentGroup 绑定时锁定的展示身份；旧 session 会在包仍存在时补齐。 */
  team_group_identity?: unknown;
  // ---- session.list 扩展字段 ----
  channel_id?: string; // 渠道ID
  user_id?: string; // 创建人ID
  last_message_at?: number; // 最近对话时间(Unix时间戳)
  last_user_message_at?: number; // 最后一条用户消息时间(Unix时间戳)
  cron_id?: string; // 定时任务ID；非空表示 cron 触发的会话，侧栏仅归属定时任务分组
  /** 后端保存的会话级装备快照，用于刷新页面后恢复插件/MCP选择。 */
  session_equipment?: {
    agent_template_name?: string;
    plugin_names?: string[];
    mcp?: string[];
    preset_mcp_applied?: string[];
  };
}

export type AgentMode =
  // 旧 UI 基础模式（localStorage 兼容期保留）
  | 'agent'
  | 'team'
  | 'ptc'
  | 'auto_harness'
  // 新三段命名 canonical（与 TUI ClientMode 对齐，前端 normalizeAgentMode 仍归一到基础态）
  | 'agent.work.normal'
  | 'agent.work.plan'
  | 'agent.code.normal'
  | 'agent.code.plan'
  | 'team.work.normal'
  | 'team.work.plan'
  | 'team.code.normal'
  | 'team.code.plan'
  | 'ptc.work.normal'
  | 'ptc.work.plan'
  | 'ptc.code.normal'
  | 'ptc.code.plan';
export type SessionStatus = 'active' | 'paused' | 'completed' | 'interrupted' | 'processing' | 'idle';
export type Permission = 'default' | 'automatic' | 'full_access';

export type ModelPlan = 'token_plan' | 'coding_plan' | 'custom_api';

export type ModelReasoningCapability = {
  options: string[];
  recommended: string | null;
};

export type ModelReasoningProtocols = {
  openai: ModelReasoningCapability;
  anthropic?: ModelReasoningCapability;
};

export type ModelReasoningRule = {
  patterns: string[];
  capabilities: Required<ModelReasoningProtocols>;
};

export type ModelReasoningCatalog = {
  protocol_defaults: Required<ModelReasoningProtocols>;
  model_fallbacks: ModelReasoningRule[];
};

export interface ChatInputProvenance {
  input_origin: 'manual_free_text' | 'starter_click' | 'default_reply' | 'tab_suggestion' | 'prompt_suggestion' | 'pasted_or_unknown';
  assistance_origin: 'none' | 'starter_click' | 'default_reply' | 'tab_suggestion' | 'prompt_suggestion' | 'unknown';
  topic_starter?: {
    manifest_id: string;
    generation_batch_id: string;
    exposure_id: string;
    card_revision_id: string;
    context_scope: string;
    project_id: string | null;
  };
  // The in-conversation suggestion the user accepted, sent as it was or edited.
  prompt_suggestion?: {
    suggestion_id: string;
    edited: boolean;
  };
}

export interface ModelReasoningProfile {
  template: string;
  level: string;
  value: string;
}

export interface ModelEntry {
  extensions?: {
    kv_cache?: { mode?: string; [key: string]: unknown };
    /** Omit to preserve, or set to null to clear the saved mapping. */
    reasoning_profile?: ModelReasoningProfile | null;
    [key: string]: unknown;
  };
  /** Backend stable model ID. Zen free models may omit this field. */
  model_id?: string;
  model_name: string;
  api_base: string;
  api_key: string;
  /** The backend has a stored credential but intentionally does not return it. */
  has_api_key?: boolean;
  model_provider: string;
  timeout?: number;
  temperature?: number;
  reasoning_level?: string;
  context_window_tokens?: number;
  /** Per-request maximum output tokens; null explicitly clears an existing limit. */
  max_tokens?: number | null;
  /** 同 model_name 组内的默认勾选标识 */
  is_default?: boolean;
  /** 可选别名，用于快捷切换模型（如 "gpt" → "gpt-4o"） */
  alias?: string;
  /** 用于原子性重命名操作，指定原模型名 */
  original_model_name?: string;
  /**
   * 持久化条目在 models.defaults 中的索引；由 models.list 透传。
   * replace_all 据此识别"未编辑字段"并保留 YAML 占位符（如 ${API_KEY}）。
   * 新增条目不带此字段。
   */
  origin_index?: number;
  /** 服务端厂商预设标识；与 plan 共同定位一次加载周期内的预设。 */
  vendor_key?: string;
  /** 服务端返回的套餐分组。前端只透传，不自行推断或持久化生成。 */
  plan?: ModelPlan;
  /** OpenAI 兼容接口的端点方言；Anthropic 协议不携带此字段。 */
  endpoint_profile?: string;
  /** AgentOS 备份模型只读标识；此类条目不参与 models.replace_all。 */
  is_agentos?: boolean;
  /** RSI 模型目录中的免费模型标识；仅用于前端展示分组。 */
  is_free?: boolean;
  /** 模型来源。登录后自动获得的模型为 "huawei-maas-login"；用户自配的不带此字段。 */
  source?: string;
  /** 登录来源的模型是只读的：改了也不会写进 config.yaml（服务端会过滤）。 */
  read_only?: boolean;
  /** 服务端判定该连接不可用的原因（占位值 / 配置不完整 / 连接配置无效）；可用时缺省。 */
  unusable_reason?: 'placeholder' | 'incomplete' | 'invalid';
}

export type ModelRoute = {
  route_id?: string;
  model_id: string;
  enabled?: boolean;
  request_overrides?: Record<string, unknown>;
  tpm?: number;
  rpm?: number;
  timeout?: number;
};

export type ModelGroup = {
  model_group_id?: string;
  display_name?: string | null;
  enabled?: boolean | null;
  is_default?: boolean | null;
  routes: ModelRoute[];
  request_config?: Record<string, unknown> | null;
};

export type ModelSelectionReference = {
  scope: string;
  scope_id?: string;
  /** User-facing label when the backend resolved a display name (#5477). */
  label?: string;
};

export interface VendorPreset {
  vendor_key: string;
  display_name: string;
  plan: ModelPlan;
  client_provider: string;
  api_base: string;
  endpoint_profile?: string | null;
  default_model: string;
  model_options: string[];
  icon_key: string;
  models_endpoint: string | null;
  models_needs_key: boolean;
  /** 仅用于图片/视频生成的厂商（如自部署 vLLM-Omni），不出现在对话 / 理解类模型选择中。 */
  generation_only?: boolean;
  supports_anthropic: boolean;
  anthropic_base: string | null;
  anthropic_client_provider: string | null;
  reasoning_capabilities: Record<string, ModelReasoningProtocols>;
  reasoning_rules: ModelReasoningRule[];
}

export type VendorPresetMap = Record<ModelPlan, VendorPreset[]> & {
  /** Null only while the server catalog has not loaded successfully. */
  reasoning: ModelReasoningCatalog | null;
};

export interface VendorFetchModelsResult {
  models: string[];
  source: 'remote' | 'preset' | 'unavailable';
  reason?: string;
}

export interface OffloadFileListResponse {
  session_id: string;
  files: string[];
  path: string;
  total: number;
}

export interface OffloadFileContentResponse {
  session_id: string;
  filename: string;
  content: string;
  path: string;
}
