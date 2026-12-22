// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import type { ModelEntry } from '../../../types';

export const SETTINGS_CONFIG_CHANGED_EVENT = 'jiuwen:settings-config-changed';

export type SettingsCategory = 'memory' | 'general' | 'models' | 'agent' | 'browser' | 'channels' | 'recommendation' | 'security' | 'experimental';

export type SettingsRequest = <T = unknown>(
  method: string,
  params?: Record<string, unknown>,
  options?: { timeoutMs?: number },
) => Promise<T>;

export type ConfigValueKind = 'boolean' | 'text' | 'integer';

export type PermissionLevel = 'allow' | 'ask' | 'deny';

export type PermissionsMode = 'auto' | 'full_access' | 'strict';

export type ConfigFieldContract = {
  key: string;
  category: SettingsCategory;
  kind: ConfigValueKind;
  persistence: '.env' | 'config.yaml';
  path: string;
};

export type ModelValidationPayload = {
  api_base: string;
  api_key: string;
  model: string;
  model_provider: string;
  reasoning_level: string | undefined;
  /** Stable persisted model ID so sg:// references can be binding-checked. */
  model_id?: string;
  /** Output limit from the unsaved draft; null explicitly tests the unlimited setting. */
  max_tokens?: number | null;
  endpoint_profile?: string;
  /** 供应商预设标识（与模型条目同源，仅透传）。缺失表示自定义供应商；
   *  后端据此判断探测是否应回退持久化 endpoint_profile（与保存合并同口径）。 */
  vendor_key?: string;
};

const envField = (
  key: string,
  category: SettingsCategory,
  kind: ConfigValueKind,
  envName: string,
): ConfigFieldContract => ({
  key,
  category,
  kind,
  persistence: '.env',
  path: envName,
});

const yamlField = (
  key: string,
  category: SettingsCategory,
  kind: ConfigValueKind,
  path: string,
): ConfigFieldContract => ({
  key,
  category,
  kind,
  persistence: 'config.yaml',
  path,
});

/**
 * Authoritative flat backend-field contract used by Settings business modules.
 * Keep this list aligned with app_web_handlers._CONFIG_SET_ENV_MAP,
 * _CONFIG_YAML_KEYS and the Symphony-specific config specs.
 */
export const SETTINGS_CONFIG_FIELDS: readonly ConfigFieldContract[] = [
  yamlField('memory_portal_enabled', 'memory', 'boolean', 'memory.builtin.jiuwen.portal.enabled'),
  envField('embed_api_base', 'models', 'text', 'EMBED_API_BASE'),
  envField('embed_api_key', 'models', 'text', 'EMBED_API_KEY'),
  envField('embed_model', 'models', 'text', 'EMBED_MODEL'),

  yamlField('skill_evolution', 'agent', 'boolean', 'react.evolution.skill_evolution'),
  yamlField('skill_retrieval_enabled', 'agent', 'boolean', 'symphony.retrieval.enabled'),
  yamlField('ttse_enabled', 'agent', 'boolean', 'react.ttse.enabled'),
  envField('free_search_ddg_enabled', 'agent', 'boolean', 'FREE_SEARCH_DDG_ENABLED'),
  envField('free_search_bing_enabled', 'agent', 'boolean', 'FREE_SEARCH_BING_ENABLED'),
  envField('jina_api_key', 'agent', 'text', 'JINA_API_KEY'),
  envField('bocha_api_key', 'agent', 'text', 'BOCHA_API_KEY'),
  envField('perplexity_api_key', 'agent', 'text', 'PERPLEXITY_API_KEY'),
  envField('serper_api_key', 'agent', 'text', 'SERPER_API_KEY'),
  envField('jev_openrouter_api_key', 'browser', 'text', 'OPENROUTER_API_KEY'),
  envField('jev_typesafe_api_key', 'browser', 'text', 'TYPESAFE_API_KEY'),
  envField('jev_custom_api_key', 'browser', 'text', 'JEV_CUSTOM_API_KEY'),
  envField('github_token', 'agent', 'text', 'GITHUB_TOKEN'),
  envField('vision_api_base', 'agent', 'text', 'VISION_API_BASE'),
  envField('vision_api_key', 'agent', 'text', 'VISION_API_KEY'),
  envField('vision_model', 'agent', 'text', 'VISION_MODEL_NAME'),
  envField('vision_provider', 'agent', 'text', 'VISION_PROVIDER'),
  envField('vision_endpoint_profile', 'agent', 'text', 'VISION_ENDPOINT_PROFILE'),
  envField('vision_vendor_key', 'agent', 'text', 'VISION_VENDOR_KEY'),
  envField('vision_plan', 'agent', 'text', 'VISION_PLAN'),
  envField('vision_context_window_tokens', 'agent', 'text', 'VISION_CONTEXT_WINDOW_TOKENS'),
  envField('vision_enabled', 'agent', 'boolean', 'VISION_ENABLED'),
  envField('audio_api_base', 'agent', 'text', 'AUDIO_API_BASE'),
  envField('audio_api_key', 'agent', 'text', 'AUDIO_API_KEY'),
  envField('audio_model', 'agent', 'text', 'AUDIO_MODEL_NAME'),
  envField('audio_provider', 'agent', 'text', 'AUDIO_PROVIDER'),
  envField('audio_endpoint_profile', 'agent', 'text', 'AUDIO_ENDPOINT_PROFILE'),
  envField('audio_vendor_key', 'agent', 'text', 'AUDIO_VENDOR_KEY'),
  envField('audio_plan', 'agent', 'text', 'AUDIO_PLAN'),
  envField('audio_context_window_tokens', 'agent', 'text', 'AUDIO_CONTEXT_WINDOW_TOKENS'),
  envField('audio_enabled', 'agent', 'boolean', 'AUDIO_ENABLED'),
  envField('video_api_base', 'agent', 'text', 'VIDEO_API_BASE'),
  envField('video_api_key', 'agent', 'text', 'VIDEO_API_KEY'),
  envField('video_model', 'agent', 'text', 'VIDEO_MODEL_NAME'),
  envField('video_provider', 'agent', 'text', 'VIDEO_PROVIDER'),
  envField('video_endpoint_profile', 'agent', 'text', 'VIDEO_ENDPOINT_PROFILE'),
  envField('video_vendor_key', 'agent', 'text', 'VIDEO_VENDOR_KEY'),
  envField('video_plan', 'agent', 'text', 'VIDEO_PLAN'),
  envField('video_context_window_tokens', 'agent', 'text', 'VIDEO_CONTEXT_WINDOW_TOKENS'),
  envField('video_enabled', 'agent', 'boolean', 'VIDEO_ENABLED'),
  // Video processing (generation) - dedicated slot, separate from the video
  // understanding fields above.
  envField('video_gen_api_base', 'agent', 'text', 'VIDEO_GEN_API_BASE'),
  envField('video_gen_api_key', 'agent', 'text', 'VIDEO_GEN_API_KEY'),
  envField('video_gen_model', 'agent', 'text', 'VIDEO_GEN_MODEL_NAME'),
  envField('video_gen_provider', 'agent', 'text', 'VIDEO_GEN_PROVIDER'),
  envField('video_gen_protocol', 'agent', 'text', 'VIDEO_GEN_PROTOCOL'),
  envField('video_gen_context_window_tokens', 'agent', 'text', 'VIDEO_GEN_CONTEXT_WINDOW_TOKENS'),
  envField('video_gen_enabled', 'agent', 'boolean', 'VIDEO_GEN_ENABLED'),
  // Visual processing (image generation) - dedicated slot, independent of
  // both the Image processing (vision) fields above and image_tools.py's
  // DashScope-only generate_image (IMAGE_GEN_* - not exposed as a settings
  // field at all, since that tool cannot serve a non-DashScope model).
  envField('visual_gen_api_base', 'agent', 'text', 'VISUAL_GEN_API_BASE'),
  envField('visual_gen_api_key', 'agent', 'text', 'VISUAL_GEN_API_KEY'),
  envField('visual_gen_model', 'agent', 'text', 'VISUAL_GEN_MODEL_NAME'),
  envField('visual_gen_provider', 'agent', 'text', 'VISUAL_GEN_PROVIDER'),
  envField('visual_gen_protocol', 'agent', 'text', 'VISUAL_GEN_PROTOCOL'),
  envField('visual_gen_context_window_tokens', 'agent', 'text', 'VISUAL_GEN_CONTEXT_WINDOW_TOKENS'),
  envField('visual_gen_enabled', 'agent', 'boolean', 'VISUAL_GEN_ENABLED'),
  // Music generation - Design mode BGM slot (call_music_model).
  envField('music_gen_api_base', 'experimental', 'text', 'MUSIC_GEN_API_BASE'),
  envField('music_gen_api_key', 'experimental', 'text', 'MUSIC_GEN_API_KEY'),
  envField('music_gen_model', 'experimental', 'text', 'MUSIC_GEN_MODEL_NAME'),
  envField('music_gen_provider', 'experimental', 'text', 'MUSIC_GEN_PROVIDER'),
  envField('music_gen_protocol', 'experimental', 'text', 'MUSIC_GEN_PROTOCOL'),
  envField('music_gen_enabled', 'experimental', 'boolean', 'MUSIC_GEN_ENABLED'),

  yamlField('permissions_enabled', 'security', 'boolean', 'permissions.enabled'),

  yamlField(
    'moa_execution_score_threshold', 'experimental', 'text',
    'experimental.multi_model_collaboration.execution_score_threshold',
  ),
  yamlField(
    'moa_proposal_score_threshold', 'experimental', 'text',
    'experimental.multi_model_collaboration.proposal_score_threshold',
  ),
  yamlField(
    'moa_persist_reference_proposals', 'experimental', 'boolean',
    'experimental.multi_model_collaboration.persist_reference_proposals',
  ),
  yamlField(
    'moa_verifier_interval',
    'experimental',
    'integer',
    'experimental.multi_model_collaboration.verifier_interval',
  ),

  yamlField('a2ui_enabled', 'experimental', 'boolean', 'a2ui.enabled'),
  yamlField('rea_enabled', 'experimental', 'boolean', 'rea.enabled'),
  yamlField('rsi_enabled', 'experimental', 'boolean', 'rsi.enabled'),
  yamlField('cua_agent_enabled', 'experimental', 'boolean', 'react.subagents.cua_agent.enabled'),
  yamlField('trajectory_ui_enabled', 'experimental', 'boolean', 'trajectory_ui.enabled'),
  yamlField('progressive_tool_optimize', 'experimental', 'boolean', 'progressive_tool_optimize'),
  yamlField('trajectory_ui_diagnosis_enabled', 'experimental', 'boolean', 'trajectory_ui.diagnosis_enabled'),
  yamlField('team_message_delivery_enabled', 'experimental', 'boolean', 'experimental.team_message_delivery_enabled'),
  yamlField('acp_session_sidebar_enabled', 'experimental', 'boolean', 'experimental.acp_session_sidebar_enabled'),
  yamlField('team_organization_ui_enabled', 'experimental', 'boolean', 'experimental.team_organization_ui_enabled'),
  yamlField('comfyui_workflow_enabled', 'experimental', 'boolean', 'experimental.comfyui_workflow_enabled'),
  yamlField('team_leader_goal_enabled', 'experimental', 'boolean', 'modes.team.jiuwen_team.leader.goal'),
  yamlField('team_scheduled_dispatch_enabled', 'experimental', 'boolean', 'modes.team.jiuwen_team.dispatch_mode'),
  yamlField('team_session_control_enabled', 'experimental', 'boolean', 'experimental.team_session_control_enabled'),
  yamlField(
    'team_session_git_identity_enabled',
    'experimental',
    'boolean',
    'experimental.team_session_git_identity_enabled',
  ),
  yamlField(
    'team_session_leader_harness_enabled',
    'experimental',
    'boolean',
    'experimental.team_session_leader_harness_enabled',
  ),
  yamlField('team_session_hitt_enabled', 'experimental', 'boolean', 'experimental.team_session_hitt_enabled'),
  yamlField(
    'team_task_verification_enabled',
    'experimental',
    'boolean',
    'modes.team.jiuwen_team.enable_task_verification',
  ),
  yamlField(
    'team_member_messaging_enabled',
    'experimental',
    'boolean',
    'modes.team.jiuwen_team.enable_member_messaging',
  ),
  yamlField(
    'team_member_subtasks_enabled',
    'experimental',
    'boolean',
    'modes.team.jiuwen_team.max_subtask_depth',
  ),
  yamlField(
    'team_code_todo_reminder_disabled',
    'experimental',
    'boolean',
    'modes.team.jiuwen_team.disable_code_todo_reminder',
  ),
  yamlField('task_full_duplex_enabled', 'experimental', 'boolean', 'experimental.task_full_duplex_enabled'),
  yamlField('task_asr_enabled', 'experimental', 'boolean', 'experimental.task_asr_enabled'),
  yamlField('symphony_evolution_enabled', 'experimental', 'boolean', 'symphony.orchestration.experience.enabled'),
  envField('asr_api_base', 'experimental', 'text', 'ASR_API_BASE'),
  envField('asr_api_key', 'experimental', 'text', 'ASR_API_KEY'),
  envField('asr_model', 'experimental', 'text', 'ASR_MODEL_NAME'),
  yamlField(
    'kv_cache_affinity_enabled',
    'experimental',
    'boolean',
    'kv_cache_affinity_config.enable_kv_cache_affinity',
  ),
  yamlField(
    'external_cli_agent_claude_enabled',
    'experimental',
    'boolean',
    'modes.team.jiuwen_team.external_cli_agents',
  ),
  yamlField(
    'external_cli_agent_claude_use_builtin',
    'experimental',
    'boolean',
    'modes.team.jiuwen_team.external_cli_agents',
  ),
  yamlField('external_cli_agent_claude_cli_path', 'experimental', 'text', 'modes.team.jiuwen_team.external_cli_agents'),
  yamlField(
    'external_cli_agent_claude_path_histories',
    'experimental',
    'text',
    'modes.team.jiuwen_team.external_cli_path_histories',
  ),
  yamlField(
    'external_cli_agent_codex_enabled',
    'experimental',
    'boolean',
    'modes.team.jiuwen_team.external_cli_agents',
  ),
  yamlField(
    'external_cli_agent_codex_use_builtin',
    'experimental',
    'boolean',
    'modes.team.jiuwen_team.external_cli_agents',
  ),
  yamlField('external_cli_agent_codex_cli_path', 'experimental', 'text', 'modes.team.jiuwen_team.external_cli_agents'),
  yamlField(
    'external_cli_agent_codex_path_histories',
    'experimental',
    'text',
    'modes.team.jiuwen_team.external_cli_path_histories',
  ),
  yamlField('topic_recommendation_enabled', 'recommendation', 'boolean', 'recommendation.topic_enabled'),
  yamlField('prompt_suggestion_enabled', 'recommendation', 'boolean', 'recommendation.prompt_enabled'),
] as const;

export const SETTINGS_CONFIG_FIELD_BY_KEY = new Map(SETTINGS_CONFIG_FIELDS.map((field) => [field.key, field] as const));

export const SETTINGS_OTHER_PERSISTENCE = [
  // 个人版：写 config.yaml；企业版：Gateway 写 user_preference[user_id]（不写 yaml）。
  { id: 'language', method: 'locale.set_conf', persistence: 'config.yaml | gateway.user_preference', path: 'preferred_language' },
  {
    id: 'model-response-language',
    method: 'locale.set_conf',
    persistence: 'gateway.model_response_language_preference',
    path: 'model_response_language',
  },
  { id: 'models', method: 'models.replace_all', persistence: 'config.yaml', path: 'models.defaults' },
  {
    id: 'browser',
    method: 'path.set',
    persistence: 'config.yaml',
    path: 'browser.chrome_path, browser.headless, browser.decision.mode, browser.decision.provider',
  },
  {
    id: 'permissions.tools',
    method: 'permissions.tools.update',
    persistence: 'config.yaml',
    path: 'permissions.tools.<tool>',
  },
] as const;

export const OPENAI_ACCOUNT_RPC = {
  status: 'openai_account.auth.status',
  pendingLogin: 'openai_account.auth.pending_login',
  startLogin: 'openai_account.auth.start_login',
  pollLogin: 'openai_account.auth.poll_login',
  logout: 'openai_account.auth.logout',
  listModels: 'openai_account.models.list',
} as const;

export const OPEN_SOURCE_SETTINGS_REQUEST_METHODS = [
  'memory.portal.open',
  'personal_context.runtime.get_config',
  'personal_context.runtime.patch_config',
  'multimodal.models.list',
  'multimodal.models.get',
  'multimodal.models.upsert',
  'multimodal.models.delete',
  'multimodal.tools.update',
  'multimodal.config.apply',
  'config.get',
  'config.save_all',
  'config.validate_model',
  'locale.set_conf',
  'models.list',
  'models.replace_all',
  'vendors.list',
  'vendors.fetch_models',
  'path.get',
  'path.set',
  'permissions.tools.get',
  'permissions.tools.update',
  'permissions.tools.delete',
  ...Object.values(OPENAI_ACCOUNT_RPC),
  'channel.get',
  'channel.xiaoyi.get_conf',
  'channel.xiaoyi.set_conf',
  'channel.feishu.get_conf',
  'channel.feishu.set_conf',
  'channel.dingtalk.get_conf',
  'channel.dingtalk.set_conf',
  'channel.telegram.get_conf',
  'channel.telegram.set_conf',
  'channel.discord.get_conf',
  'channel.discord.set_conf',
  'channel.slack.get_conf',
  'channel.slack.set_conf',
  'channel.whatsapp.get_conf',
  'channel.whatsapp.set_conf',
] as const;

export function parseConfigBoolean(value: unknown): boolean {
  if (value === true || value === 1) return true;
  return ['true', '1', 'yes', 'on', 'enabled'].includes(
    String(value ?? '')
      .trim()
      .toLowerCase(),
  );
}

export function toConfigBoolean(value: boolean): string {
  return value ? 'true' : 'false';
}

export function normalizePermissionLevel(value: unknown): PermissionLevel | undefined {
  if (typeof value !== 'string') return undefined;
  const normalized = value.trim().toLowerCase();
  return normalized === 'allow' || normalized === 'ask' || normalized === 'deny' ? normalized : undefined;
}

export function normalizePermissionsMode(value: unknown): PermissionsMode | undefined {
  if (value === 'auto' || value === 'full_access' || value === 'strict') return value;
  return undefined;
}

// Switches of uploaded custom agents: `external_cli_agent_<name>_<suffix>`.
const CUSTOM_EXTERNAL_CLI_KEY_PATTERN =
  /^external_cli_agent_[a-z0-9][a-z0-9_-]*_(enabled|use_builtin|cli_path|path_histories)$/;

function settingsConfigField(key: string): ConfigFieldContract | undefined {
  const field = SETTINGS_CONFIG_FIELD_BY_KEY.get(key);
  if (field) return field;
  const match = CUSTOM_EXTERNAL_CLI_KEY_PATTERN.exec(key);
  if (!match) return undefined;
  const suffix = match[1];
  return yamlField(
    key,
    'experimental',
    suffix === 'cli_path' || suffix === 'path_histories' ? 'text' : 'boolean',
    suffix === 'path_histories'
      ? 'modes.team.jiuwen_team.external_cli_path_histories'
      : 'modes.team.jiuwen_team.external_cli_agents',
  );
}

export function normalizeSettingsConfigUpdates(updates: Record<string, string>): Record<string, string> {
  return Object.fromEntries(
    Object.entries(updates).map(([key, value]) => {
      const field = settingsConfigField(key);
      if (!field) throw new Error(`Unknown settings config key: ${key}`);
      return [key, field.kind === 'boolean' ? value : value.trim()];
    }),
  );
}

export function buildModelValidationPayload(model: ModelEntry): ModelValidationPayload {
  const payload: ModelValidationPayload = {
    api_base: model.api_base,
    api_key: model.api_key,
    model: model.model_name,
    model_provider: model.model_provider,
    reasoning_level: model.reasoning_level,
  };
  if (model.model_id) payload.model_id = model.model_id;
  if (model.max_tokens !== undefined) payload.max_tokens = model.max_tokens;
  if (model.endpoint_profile) payload.endpoint_profile = model.endpoint_profile;
  if (model.vendor_key) payload.vendor_key = model.vendor_key;
  return payload;
}

export async function addPermissionToolIfUnique(
  rawTool: string,
  permissionTools: Record<string, unknown>,
  addTool: (tool: string) => Promise<void>,
): Promise<'empty' | 'duplicate' | 'added'> {
  const tool = rawTool.trim();
  if (!tool) return 'empty';
  if (Object.keys(permissionTools).some((existingTool) => existingTool.trim() === tool)) return 'duplicate';
  await addTool(tool);
  return 'added';
}

// Credential semantics mirror jiuwenswarm/common/credentials/fields.py
// CONFIG_CREDENTIAL_FIELDS. Submitting the empty string for one of these
// fields is an explicit clear from this client and must carry the field-level
// ``<field>_action: 'clear'`` action; without it the backend old-client
// compatibility rules keep the stored declaration and silently drop the clear.
const CONFIG_CREDENTIAL_FIELDS: ReadonlySet<string> = new Set([
  'api_key',
  'video_api_key',
  'video_gen_api_key',
  'visual_gen_api_key',
  'music_gen_api_key',
  'audio_api_key',
  'vision_api_key',
  'asr_api_key',
  'embed_api_key',
  'jina_api_key',
  'bocha_api_key',
  'serper_api_key',
  'perplexity_api_key',
  'email_token',
  'github_token',
  'teamskills_user_token',
  'teamskills_system_token',
  'jev_openrouter_api_key',
  'jev_typesafe_api_key',
  'jev_custom_api_key',
  'auto_harness_gitcode_access_token',
]);

export function buildConfigSavePayload(updates: Record<string, string>): { config: Record<string, string> } {
  const config = normalizeSettingsConfigUpdates(updates);
  for (const [key, value] of Object.entries(config)) {
    if (value === '' && CONFIG_CREDENTIAL_FIELDS.has(key)) {
      config[`${key}_action`] = 'clear';
    }
  }
  return { config };
}

export function buildModelsSavePayload(models: ModelEntry[]): Record<string, unknown> {
  if (models.length === 0) {
    throw new Error('At least one model is required');
  }
  return {
    models: models.map(({ has_api_key: hasApiKey, ...model }) => {
      if (hasApiKey && !model.api_key.trim()) {
        const { api_key: _unchangedApiKey, ...modelWithoutApiKey } = model;
        return modelWithoutApiKey;
      }
      return model;
    }),
  };
}
